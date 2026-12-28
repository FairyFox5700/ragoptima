"""Platform layer for the FastAPI app: security, rate limiting, audit, jobs, health, telemetry.

Wired in with a handful of lines in :func:`ragoptima.api.app.create_app`:

``platform = Platform(cfg)`` -> ``FastAPI(dependencies=[Depends(platform.guard)])`` ->
``platform.install(app)`` -> ``platform.start(db, ...)`` / ``platform.stop()`` in the lifespan.

Request pipeline (outermost first): request-id + metrics + audit of mutations/denials ->
rate limiter -> ``guard`` dependency (authenticate -> RBAC -> tenant isolation) -> handler.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Match

from ragoptima import __version__
from ragoptima.analytics.regression import RegressionConfig
from ragoptima.catalog.container import Catalog
from ragoptima.catalog.targets import pin_selection
from ragoptima.observability.logs import bind_request_context, clear_request_context
from ragoptima.observability.telemetry import Telemetry, get_telemetry
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.objectives import ObjectiveSet
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.orchestration.jobs import JobError
from ragoptima.orchestration.manager import Actor
from ragoptima.orchestration.runtime import Runtime, build_runtime
from ragoptima.persistence import migrate
from ragoptima.persistence.platform_models import DEFAULT_TENANT
from ragoptima.security.auth import (
    ANONYMOUS,
    ApiKeyStore,
    Authenticator,
    AuthError,
    Permission,
    Principal,
    Role,
    extract_credential,
)
from ragoptima.security.pii import Redactor, RetentionPolicy, apply_retention
from ragoptima.security.ratelimit import (
    RateDecision,
    RateLimiter,
    RedisFixedWindowLimiter,
    TokenBucketLimiter,
)
from ragoptima.security.rbac import is_public, required_permission
from ragoptima.security.secrets import (
    ConnectionNotFound,
    ConnectionSettingsStore,
    SecretBox,
    SecretsError,
)
from ragoptima.security.tenancy import TenantGuard
from ragoptima.settings import PlatformSettings
from ragoptima.targets import TargetSelection

log = logging.getLogger("ragoptima.platform")

MAX_JOB_TRIALS = 5000
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
GENERIC_AUDIT_EXCLUDED = ("/api/jobs", "/api/admin", "/api/connection-settings")


def err(status: int, code: str, message: str, headers: dict[str, str] | None = None
        ) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}},
                        headers=headers)


# ------------------------------------------------------------------------- request models
class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "legal-rag-demo"
    algorithm: Algorithm = Algorithm.TPE
    mode: Literal["quality_first", "cost_efficiency", "balanced"] | None = "quality_first"
    objectives: ObjectiveSet | None = None
    search_space: SearchSpace | Literal["demo"] = "demo"
    max_trials: int | None = Field(default=30, ge=1, le=MAX_JOB_TRIALS)
    max_seconds: float | None = Field(default=None, gt=0, le=7 * 86400)
    max_cost: float | None = Field(default=None, gt=0)
    patience: int | None = Field(default=None, ge=1)
    seed: int = 0
    top_n_for_validation: int = Field(default=3, ge=1, le=10)
    max_consecutive_failures: int | None = Field(default=None, ge=1)
    regression_config: RegressionConfig | None = None
    # Optional: run against registered catalog records of the caller's tenant instead of the
    # built-in simulated demo. Omit all of them to keep the demo defaults.
    application_id: str | None = Field(default=None, max_length=64)
    dataset_id: str | None = Field(default=None, max_length=64)
    dataset_version: int | None = Field(default=None, ge=1)
    search_space_id: str | None = Field(default=None, max_length=64)
    search_space_version: int | None = Field(default=None, ge=1)

    def selection(self) -> TargetSelection | None:
        sel = TargetSelection.from_fields(
            application_id=self.application_id, dataset_id=self.dataset_id,
            dataset_version=self.dataset_version, search_space_id=self.search_space_id,
            search_space_version=self.search_space_version)
        if sel is not None and sel.search_space_id and self.search_space != "demo":
            raise ValueError("give either an inline search_space or search_space_id, not both")
        return sel

    def to_spec(self, selection: TargetSelection | None = None,
                saved_space: SearchSpace | None = None) -> dict[str, Any]:
        from ragoptima.demo import build_spec, demo_search_space

        space = saved_space or (demo_search_space() if self.search_space == "demo"
                                else self.search_space)
        spec = build_spec(
            name=self.name, algorithm=self.algorithm, mode=self.mode, objectives=self.objectives,
            search_space=space, max_trials=self.max_trials, max_seconds=self.max_seconds,
            max_cost=self.max_cost, patience=self.patience, seed=self.seed,
            top_n=self.top_n_for_validation,
            max_consecutive_failures=self.max_consecutive_failures,
            regression_config=self.regression_config, target=selection)
        return spec.model_dump(mode="json")


class ApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    role: Role = Role.VIEWER
    tenant_id: str | None = Field(default=None, min_length=1, max_length=64,
                                  pattern=r"^[A-Za-z0-9_.-]+$")
    ttl_days: int | None = Field(default=None, ge=1, le=3650)


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="generic", max_length=48)
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Any] = Field(default_factory=dict)


class RetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True


# ------------------------------------------------------------------------- the platform
class Platform:
    def __init__(self, settings: PlatformSettings, legacy_api_key: str | None = None,
                 redactor: Redactor | None = None, telemetry: Telemetry | None = None,
                 service_factory: Any | None = None, backend: Any | None = None,
                 redis_client: Any | None = None, celery_app: Any | None = None) -> None:
        self.settings = settings
        self.legacy_api_key = legacy_api_key
        self.redactor = redactor
        self.telemetry = telemetry or (Telemetry.configure(settings) if settings.otel_enabled
                                       else get_telemetry())
        self._service_factory = service_factory
        self._backend = backend
        self._celery_app = celery_app
        self.redis = redis_client
        if self.redis is None and settings.redis_url:
            import redis

            self.redis = redis.Redis.from_url(settings.redis_url, socket_timeout=0.5,
                                              socket_connect_timeout=0.5)
        local = TokenBucketLimiter(settings.rate_limit_per_minute, settings.rate_limit_burst)
        self.limiter: RateLimiter = (RedisFixedWindowLimiter(
            self.redis, settings.rate_limit_per_minute, local) if self.redis is not None else local)
        self.runtime: Runtime | None = None
        self.authenticator: Authenticator | None = None
        self.keys: ApiKeyStore | None = None
        self.tenants: TenantGuard | None = None
        self.connections: ConnectionSettingsStore | None = None
        self.catalog: Catalog | None = None
        self.schema_managed_by_alembic = False
        self._db_url = ""

    # ---------------------------------------------------------------- lifecycle
    def start(self, db: Any, data_dir: str | Path, world_seed: int, database_url: str) -> None:
        s = self.settings
        self._db_url = database_url
        self.runtime = build_runtime(
            s, db=db, data_dir=data_dir, world_seed=world_seed,
            service_factory=self._service_factory, backend=self._backend,
            telemetry=self.telemetry, redactor=self.redactor, celery_app=self._celery_app,
            catalog=self._catalog_or_lazy)
        self.keys = ApiKeyStore(db, s.key_hash_secret.get_secret_value())
        self.authenticator = Authenticator(s, self.keys, self.legacy_api_key)
        self.tenants = TenantGuard(db)
        box = SecretBox.from_setting(s.encryption_keys.get_secret_value()
                                     if s.encryption_keys else None)
        self.connections = ConnectionSettingsStore(db, box)
        if s.auth_mode == "api_key" and s.insecure_defaults():
            raise RuntimeError("refusing to start with authentication enabled: "
                               + "; ".join(s.insecure_defaults()))
        if s.execution_backend == "thread":
            self.runtime.manager.recover(redispatch_queued_older_than=0)  # restart recovery

    def attach_catalog(self, catalog: Catalog) -> None:
        """The API process shares its catalog (and therefore its connector overrides) with the
        in-process job backends; a separate worker process builds its own from settings."""
        self.catalog = catalog

    def _catalog_or_lazy(self) -> Catalog:
        if self.catalog is not None:
            return self.catalog
        from ragoptima.orchestration.runtime import lazy_catalog_for

        assert self.runtime is not None
        fallback = lazy_catalog_for(self.settings, self.runtime.db,
                                    self.runtime.executor.service_factory)
        self.catalog = fallback()
        return self.catalog

    def stop(self) -> None:
        if self.runtime is not None:
            self.runtime.backend.shutdown()
        if self.settings.otel_enabled:
            self.telemetry.shutdown()

    @property
    def started(self) -> Runtime:
        if self.runtime is None:
            raise AuthError(503, "not_ready", "platform is not initialised")
        return self.runtime

    # ---------------------------------------------------------------- guard dependency
    def guard(self, request: Request) -> None:
        path = request.url.path
        if is_public(path):
            return
        rt = self.started
        assert self.authenticator is not None and self.tenants is not None
        try:
            principal = self.authenticator.authenticate(request.headers)
            request.state.principal = principal
            needed = required_permission(request.method, path)
            if not principal.can(needed):
                raise AuthError(403, "forbidden",
                                f"role {principal.role.value!r} lacks permission {needed.value!r}")
            self.tenants.check_path_params(principal, request.path_params,
                                           dict(request.query_params))
        except AuthError as e:
            rt.telemetry.auth_failures.add(1, {"status": str(e.status)})
            raise

    def principal(self, request: Request) -> Principal:
        p = getattr(request.state, "principal", None)
        return p if isinstance(p, Principal) else ANONYMOUS

    def actor(self, request: Request) -> Actor:
        p = self.principal(request)
        return Actor(id=p.id, tenant_id=p.tenant_id, role=p.role.value,
                     request_id=getattr(request.state, "request_id", ""),
                     ip=self.client_ip(request))

    def client_ip(self, request: Request) -> str:
        if self.settings.trust_proxy_headers:
            fwd = request.headers.get("x-forwarded-for")
            if fwd:
                return fwd.split(",")[0].strip()
        return request.client.host if request.client else ""

    # ---------------------------------------------------------------- helpers for app.py
    def assign_owner(self, request: Request, resource_type: str, resource_id: str) -> None:
        if self.tenants is not None:
            self.tenants.assign(resource_type, resource_id, self.principal(request).tenant_id)

    def visible_evaluations(self, request: Request, items: list[dict[str, Any]]
                            ) -> list[dict[str, Any]]:
        p = self.principal(request)
        if p.platform_admin or self.tenants is None:
            return items
        return [e for e in items if self.tenants.owner_of("evaluation", e["id"]) == p.tenant_id]

    def require_evaluations(self, request: Request, *evaluation_ids: str) -> None:
        """404 (not 403) when an evaluation named in a request body belongs to another tenant."""
        p = self.principal(request)
        if p.platform_admin or self.tenants is None:
            return
        for eid in evaluation_ids:
            owner = self.tenants.owner_of("evaluation", eid)
            if owner is not None and owner != p.tenant_id:
                raise AuthError(404, "not_found", f"evaluation {eid!r} not found")

    def visible_comparisons(self, request: Request, items: list[dict[str, Any]]
                            ) -> list[dict[str, Any]]:
        p = self.principal(request)
        if p.platform_admin or self.tenants is None:
            return items
        return [c for c in items
                if self.tenants.owner_of("comparison", c["comparison_id"]) == p.tenant_id]

    # ---------------------------------------------------------------- installation
    def install(self, app: FastAPI) -> None:
        app.state.platform = self
        app.add_middleware(_RateLimitMiddleware, platform=self)
        app.add_middleware(_ContextMiddleware, platform=self)

        @app.exception_handler(AuthError)
        async def _auth_err(_: Request, exc: AuthError) -> JSONResponse:
            return err(exc.status, exc.code, exc.message, exc.headers)

        @app.exception_handler(JobError)
        async def _job_err(_: Request, exc: JobError) -> JSONResponse:
            return err(exc.status, exc.code, str(exc))

        @app.exception_handler(SecretsError)
        async def _secret_err(_: Request, exc: SecretsError) -> JSONResponse:
            return err(503, "secrets_unavailable", str(exc))

        app.include_router(self._health_router())
        app.include_router(self._api_router())
        if self.settings.otel_enabled:
            self.telemetry.instrument_fastapi(app)

    # ---------------------------------------------------------------- health
    def readiness(self) -> tuple[bool, dict[str, Any]]:
        checks: dict[str, Any] = {}
        ok = True
        rt = self.runtime
        if rt is None:
            return False, {"startup": "platform not initialised"}
        try:
            with rt.db.session() as ses:
                ses.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error: {type(e).__name__}"
            ok = False
        if ok:
            try:
                current = migrate.current_revision(self._db_url)
                head = migrate.head_revision()
                if current is None:
                    unmanaged = rt.db.is_sqlite or self.settings.auto_create_schema
                    checks["schema"] = "unmanaged (create_all)" if unmanaged else "not migrated"
                    ok = ok and bool(unmanaged)
                elif current != head:
                    checks["schema"] = f"behind: {current} != {head} (run `ragoptima db upgrade`)"
                    ok = False
                else:
                    checks["schema"] = f"ok ({current})"
            except Exception as e:  # noqa: BLE001
                checks["schema"] = f"error: {type(e).__name__}"
                ok = False
        if self.settings.execution_backend == "celery":
            try:
                if self.redis is None:
                    import redis

                    client = redis.Redis.from_url(self.settings.broker_url or "",
                                                  socket_timeout=0.5, socket_connect_timeout=0.5)
                else:
                    client = self.redis
                client.ping()
                checks["broker"] = "ok"
            except Exception as e:  # noqa: BLE001
                checks["broker"] = f"error: {type(e).__name__}"
                ok = False
        checks["execution_backend"] = self.settings.execution_backend
        return ok, checks

    def _health_router(self) -> APIRouter:
        r = APIRouter(tags=["health"])

        @r.get("/health/live")
        def live() -> dict[str, str]:
            return {"status": "alive", "version": __version__}

        @r.get("/health/ready")
        def ready(response: Response) -> dict[str, Any]:
            ok, checks = self.readiness()
            response.status_code = 200 if ok else 503
            return {"status": "ready" if ok else "not_ready", "checks": checks,
                    "version": __version__}

        return r

    # ---------------------------------------------------------------- API
    def _api_router(self) -> APIRouter:
        r = APIRouter(prefix="/api")
        pf = self

        def rt() -> Runtime:
            return pf.started

        # ---- jobs
        @r.post("/jobs/optimization", tags=["jobs"], status_code=202)
        def submit_job(body: JobRequest, request: Request, response: Response,
                       idempotency_key: Annotated[str | None, Header(
                           alias="Idempotency-Key", min_length=1, max_length=128)] = None
                       ) -> dict[str, Any]:
            try:
                selection, saved_space = body.selection(), None
                if selection is not None:
                    # tenant-scoped existence check + version pinning (no network call here)
                    cat = pf._catalog_or_lazy().for_tenant(pf.principal(request).tenant_id)
                    selection, saved_space = pin_selection(cat, selection)
                spec = body.to_spec(selection, saved_space)
                job, created = rt().manager.submit(pf.actor(request), spec, idempotency_key)
            except (ValueError, ValidationError) as e:
                return err(400, "invalid_request", str(e))  # type: ignore[return-value]
            if not created or job["status"] in ("succeeded", "failed", "cancelled", "paused"):
                response.status_code = 200
            return _with_links(job, created)

        @r.get("/jobs", tags=["jobs"])
        def list_jobs(request: Request, status: str | None = None,
                      limit: Annotated[int, Query(ge=1, le=200)] = 50,
                      offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
            total, items = rt().manager.list_jobs(pf.principal(request).tenant_id, status,
                                                  limit, offset)
            return {"total": total, "limit": limit, "offset": offset,
                    "items": [_with_links(j) for j in items]}

        @r.get("/jobs/{job_id}", tags=["jobs"])
        def get_job(job_id: str, request: Request) -> dict[str, Any]:
            return _with_links(rt().manager.get(job_id, pf.principal(request).tenant_id))

        for action in ("pause", "resume", "cancel"):
            def _make(act: str) -> Callable[[str, Request], dict[str, Any]]:
                def handler(job_id: str, request: Request) -> dict[str, Any]:
                    fn = getattr(rt().manager, act)
                    return _with_links(fn(pf.actor(request), job_id))
                handler.__name__ = f"{act}_job"
                return handler

            r.add_api_route(f"/jobs/{{job_id}}/{action}", _make(action), methods=["POST"],
                            tags=["jobs"])

        # ---- audit
        @r.get("/audit/events", tags=["audit"])
        def audit_events(request: Request, action: str | None = None, actor: str | None = None,
                         resource_id: str | None = None, tenant_id: str | None = None,
                         limit: Annotated[int, Query(ge=1, le=500)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
            tenant = _tenant_scope(request, tenant_id)
            total, items = rt().audit.list_events(tenant, action, actor, resource_id, limit, offset)
            return {"total": total, "limit": limit, "offset": offset, "items": items}

        @r.get("/audit/verify", tags=["audit"])
        def audit_verify(request: Request, tenant_id: str | None = None) -> dict[str, Any]:
            tenant = _tenant_scope(request, tenant_id) or pf.principal(request).tenant_id
            res = rt().audit.verify(tenant)
            return {"tenant_id": tenant, "ok": res.ok, "events_checked": res.checked,
                    "first_bad_seq": res.first_bad_seq, "reason": res.reason}

        def _tenant_scope(request: Request, requested: str | None) -> str | None:
            p = pf.principal(request)
            if requested and requested != p.tenant_id:
                if not p.platform_admin:
                    raise AuthError(403, "forbidden", "cannot read another tenant's data")
                return requested
            return p.tenant_id

        # ---- API keys
        @r.post("/admin/api-keys", tags=["admin"], status_code=201)
        def create_key(body: ApiKeyRequest, request: Request) -> dict[str, Any]:
            p = pf.principal(request)
            tenant = body.tenant_id or p.tenant_id
            if tenant != p.tenant_id and not p.platform_admin:
                raise AuthError(403, "forbidden", "only a platform admin can mint keys for "
                                                  "another tenant")
            assert pf.keys is not None
            rec, plaintext = pf.keys.create(tenant, body.name, body.role, created_by=p.id,
                                            ttl_days=body.ttl_days)
            rt().audit.safe_record(
                tenant_id=p.tenant_id, actor=p.id, role=p.role.value, action="api_key.create",
                resource_type="api_key", resource_id=rec["id"],
                request_id=getattr(request.state, "request_id", ""), ip=pf.client_ip(request),
                details={"name": body.name, "role": body.role.value, "for_tenant": tenant})
            return {**rec, "api_key": plaintext,
                    "notice": "store this key now; it cannot be shown again"}

        @r.get("/admin/api-keys", tags=["admin"])
        def list_keys(request: Request) -> dict[str, Any]:
            assert pf.keys is not None
            return {"items": pf.keys.list_keys(pf.principal(request).tenant_id)}

        @r.delete("/admin/api-keys/{key_id}", tags=["admin"])
        def revoke_key(key_id: str, request: Request) -> dict[str, Any]:
            assert pf.keys is not None
            p = pf.principal(request)
            rec = pf.keys.revoke(key_id, None if p.platform_admin else p.tenant_id)
            if rec is None:
                raise AuthError(404, "not_found", f"api key {key_id!r} not found")
            rt().audit.safe_record(
                tenant_id=p.tenant_id, actor=p.id, role=p.role.value, action="api_key.revoke",
                resource_type="api_key", resource_id=key_id,
                request_id=getattr(request.state, "request_id", ""), ip=pf.client_ip(request))
            return rec

        # ---- connection settings (encrypted secrets)
        @r.put("/connection-settings/{name}", tags=["connection-settings"])
        def put_connection(name: str, body: ConnectionRequest, request: Request) -> dict[str, Any]:
            assert pf.connections is not None
            p = pf.principal(request)
            res = pf.connections.put(p.tenant_id, name, body.kind, body.config, body.secrets)
            rt().audit.safe_record(
                tenant_id=p.tenant_id, actor=p.id, role=p.role.value,
                action="connection_settings.put", resource_type="connection_settings",
                resource_id=name, request_id=getattr(request.state, "request_id", ""),
                ip=pf.client_ip(request),
                details={"kind": body.kind, "secret_field_names": sorted(body.secrets)})
            return res

        @r.get("/connection-settings", tags=["connection-settings"])
        def list_connections(request: Request) -> dict[str, Any]:
            assert pf.connections is not None
            return {"items": pf.connections.list_all(pf.principal(request).tenant_id)}

        @r.get("/connection-settings/{name}", tags=["connection-settings"])
        def get_connection(name: str, request: Request) -> dict[str, Any]:
            assert pf.connections is not None
            try:
                return pf.connections.get(pf.principal(request).tenant_id, name)
            except ConnectionNotFound:
                raise AuthError(404, "not_found", f"connection settings {name!r} not found") from None

        @r.delete("/connection-settings/{name}", tags=["connection-settings"])
        def delete_connection(name: str, request: Request) -> dict[str, str]:
            assert pf.connections is not None
            p = pf.principal(request)
            try:
                pf.connections.delete(p.tenant_id, name)
            except ConnectionNotFound:
                raise AuthError(404, "not_found", f"connection settings {name!r} not found") from None
            rt().audit.safe_record(
                tenant_id=p.tenant_id, actor=p.id, role=p.role.value,
                action="connection_settings.delete", resource_type="connection_settings",
                resource_id=name, request_id=getattr(request.state, "request_id", ""),
                ip=pf.client_ip(request))
            return {"deleted": name}

        # ---- operations
        @r.post("/admin/jobs/recover", tags=["admin"])
        def recover(request: Request) -> dict[str, Any]:
            _require_platform_admin(request)
            rep = rt().manager.recover(redispatch_queued_older_than=300.0)
            return {"requeued": rep.requeued, "failed": rep.failed, "paused": rep.paused,
                    "cancelled": rep.cancelled, "redispatched": rep.redispatched}

        @r.post("/admin/retention/run", tags=["admin"])
        def retention(body: RetentionRequest, request: Request) -> dict[str, Any]:
            _require_platform_admin(request)
            s = pf.settings
            rep = apply_retention(rt().db, RetentionPolicy(
                s.job_retention_days, s.case_retention_days, s.audit_retention_days),
                dry_run=body.dry_run)
            return {"dry_run": rep.dry_run, "jobs_deleted": rep.jobs_deleted,
                    "case_rows_scrubbed": rep.case_rows_scrubbed,
                    "evaluation_rows_scrubbed": rep.evaluation_rows_scrubbed,
                    "audit_rows_deleted": rep.audit_rows_deleted}

        def _require_platform_admin(request: Request) -> None:
            if not pf.principal(request).platform_admin:
                raise AuthError(403, "forbidden", "platform admin only")

        return r

    # ---------------------------------------------------------------- rate limiting key
    def rate_key(self, request: Request) -> str:
        cred = extract_credential(request.headers)
        if cred:
            import hashlib

            return "k:" + hashlib.sha256(cred.encode()).hexdigest()[:16]
        return "ip:" + self.client_ip(request)


def _with_links(job: dict[str, Any], created: bool | None = None) -> dict[str, Any]:
    out = dict(job)
    out["links"] = {"self": f"/api/jobs/{job['id']}"}
    if job.get("study_id"):
        sid = job["study_id"]
        out["links"].update({"study": f"/api/optimization/{sid}",
                             "trials": f"/api/optimization/{sid}/trials",
                             "report": f"/api/reports/{sid}"})
    if created is not None:
        out["created"] = created
    out.pop("lease_owner", None)
    return out


# ------------------------------------------------------------------------- middleware
class _RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: Any, platform: Platform) -> None:
        super().__init__(app)
        self.pf = platform

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
                       ) -> Response:
        pf = self.pf
        if not pf.settings.rate_limit_enabled or is_public(request.url.path):
            return await call_next(request)
        decision: RateDecision = pf.limiter.check(pf.rate_key(request))
        if not decision.allowed:
            pf.telemetry.rate_limited.add(1)
            retry = max(1, int(decision.retry_after + 0.999))
            request.state.rate_limited = True
            return err(429, "rate_limited", f"rate limit of {decision.limit}/min exceeded; "
                       f"retry in {retry}s", {"Retry-After": str(retry),
                                              "X-RateLimit-Limit": str(decision.limit),
                                              "X-RateLimit-Remaining": "0"})
        resp = await call_next(request)
        resp.headers["X-RateLimit-Limit"] = str(decision.limit)
        resp.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        return resp


class _ContextMiddleware(BaseHTTPMiddleware):
    """Request id, structured-log context, HTTP metrics, audit of mutations and denials."""

    def __init__(self, app: Any, platform: Platform) -> None:
        super().__init__(app)
        self.pf = platform

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
                       ) -> Response:
        pf = self.pf
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex
        request.state.request_id = rid
        bind_request_context(request_id=rid)
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled error on %s %s", request.method, request.url.path)
                response = err(500, "internal_error", "internal server error")
            response.headers["X-Request-ID"] = rid
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Cache-Control", "no-store")
            route = self._route_template(request)
            labels = {"method": request.method, "route": route, "status": str(response.status_code)}
            pf.telemetry.http_requests.add(1, labels)
            pf.telemetry.http_duration.record(time.perf_counter() - started, labels)
            self._audit(request, response, route)
            return response
        finally:
            clear_request_context()

    def _route_template(self, request: Request) -> str:
        route = request.scope.get("route")
        if route is not None and hasattr(route, "path"):
            return str(route.path)
        for rt_ in request.app.router.routes:
            match, _ = rt_.matches(request.scope)
            if match == Match.FULL:
                return str(getattr(rt_, "path", request.url.path))
        return "unmatched"

    def _audit(self, request: Request, response: Response, route: str) -> None:
        pf = self.pf
        rt = pf.runtime
        path = request.url.path
        if rt is None or is_public(path):
            return
        status = response.status_code
        denied = status in (401, 403, 429)
        mutating = request.method not in SAFE_METHODS and status < 400 \
            and not path.startswith(GENERIC_AUDIT_EXCLUDED)
        if not (denied or mutating):
            return
        p = pf.principal(request)
        tenant = p.tenant_id if hasattr(request.state, "principal") else "_unauthenticated"
        rid = (request.path_params or {})
        rt.audit.safe_record(
            tenant_id=tenant, actor=p.id if hasattr(request.state, "principal") else "anonymous",
            role=p.role.value if hasattr(request.state, "principal") else "", action=
            f"http.{request.method} {route}", resource_type="http",
            resource_id=str(next(iter(rid.values()), "")), outcome="denied" if denied else "success",
            request_id=getattr(request.state, "request_id", ""), ip=pf.client_ip(request),
            details={"status": status})


_ = (DEFAULT_TENANT, Permission)
