"""FastAPI application.

Scope: the simulated legal-RAG demo with synchronous optimization (no Celery/Redis worker), plus the
catalog domains - applications/connectors, parameters and configurations, search spaces, datasets,
evaluator metadata and baselines. ``POST /api/optimization/start`` stays synchronous as a local
fallback; background experiments, auth/RBAC/tenancy, rate limiting,
audit, health and telemetry come from :mod:`ragoptima.api.platform`. Errors share one structured
shape: ``{"error": {"code", "message", "details"?}}``.
"""

import threading
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from ragoptima import __version__
from ragoptima.adapters.base import AdapterError
from ragoptima.adapters.registry import ExtensionFactory
from ragoptima.analytics.regression import RegressionConfig
from ragoptima.analytics.study_analytics import ANALYSIS_KINDS, StudyNotAnalysable
from ragoptima.api.errors import (
    ApiError,
    error_response,
    handle_api_error,
    handle_domain_error,
)

__all__ = ["ApiError", "AppOverrides", "Settings", "create_app"]
from ragoptima.api.deps import request_tenant
from ragoptima.api.platform import Platform
from ragoptima.api.routers import configurations, connectors, datasets, evaluation, search_spaces
from ragoptima.catalog.container import build_catalog
from ragoptima.catalog.errors import DomainError
from ragoptima.catalog.targets import resolve_target
from ragoptima.connectors.secrets import SecretResolver
from ragoptima.connectors.ssrf import EgressPolicy, Resolver
from ragoptima.demo import build_spec, default_world, demo_search_space, make_service
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.objectives import ObjectiveSet, preset
from ragoptima.optimization.prompt_optimizer import (
    PromptOptimizerUnavailable,
    list_prompt_optimizers,
)
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.service import ExportRefused, OptimizationService
from ragoptima.settings import PlatformSettings
from ragoptima.targets import TargetSelection

MAX_API_TRIALS = 200  # the synchronous demo endpoint is deliberately bounded


class Settings(BaseModel):
    database_url: str = "sqlite:///./ragoptima.db"
    data_dir: str = "./data"
    world_seed: int = 7
    api_key: str | None = None  # legacy key bootstraps admin access for the default tenant
    # Outbound (connector) egress policy - server-side only; connector definitions cannot loosen it.
    egress_allow_private_networks: bool = False
    egress_allow_insecure_http: bool = False
    egress_allowed_hosts: list[str] = Field(default_factory=list)
    egress_trusted_internal_hosts: list[str] = Field(default_factory=list)
    egress_allowed_ports: list[int] | None = None
    max_body_bytes: int = 12 * 1024 * 1024
    platform: PlatformSettings = Field(default_factory=PlatformSettings.from_env)

    def egress_policy(self) -> EgressPolicy:
        """Server egress policy: these settings combined with ``RAGOPTIMA_EGRESS_*`` (the
        variables the worker processes read), so API and workers can never disagree by being
        configured through different channels - the more permissive flag of the two applies only
        if *either* source explicitly opted in."""
        env = self.platform.egress_policy()
        ports = self.egress_allowed_ports if self.egress_allowed_ports is not None \
            else env.allowed_ports
        return EgressPolicy(
            allow_private_networks=self.egress_allow_private_networks or env.allow_private_networks,
            allow_insecure_http=self.egress_allow_insecure_http or env.allow_insecure_http,
            allowed_hosts=list(dict.fromkeys([*self.egress_allowed_hosts, *env.allowed_hosts])),
            trusted_internal_hosts=list(dict.fromkeys(
                [*self.egress_trusted_internal_hosts, *env.trusted_internal_hosts])),
            allowed_ports=ports)


@dataclass
class AppOverrides:
    """Dependency injection points for tests and embedding (all optional)."""

    resolver: Resolver | None = None
    transport: httpx.BaseTransport | None = None
    secrets: SecretResolver | None = None
    extension_factories: dict[str, ExtensionFactory] = field(default_factory=dict)


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "legal-rag-demo"
    algorithm: Algorithm = Algorithm.TPE
    mode: Literal["quality_first", "cost_efficiency", "balanced"] | None = "quality_first"
    objectives: ObjectiveSet | None = None
    search_space: SearchSpace | Literal["demo"] = "demo"
    max_trials: int | None = Field(default=30, ge=1, le=MAX_API_TRIALS)
    max_seconds: float | None = Field(default=None, gt=0, le=3600)
    max_cost: float | None = Field(default=None, gt=0)
    patience: int | None = Field(default=None, ge=1)
    max_consecutive_failures: int | None = Field(default=None, ge=1)
    seed: int = 0
    top_n_for_validation: int = Field(default=3, ge=1, le=10)
    regression_config: RegressionConfig | None = None
    # Optional ids of registered catalog records of the caller's tenant. Omit all of them for the
    # built-in simulated demo (application, dataset and `search_space`).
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


class ExportRequest(BaseModel):
    format: Literal["json", "yaml"] = "json"
    approved_by: str = ""


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_evaluation_id: str
    candidate_evaluation_id: str
    seed: int = Field(default=0, ge=0)
    min_pairs: int = Field(default=20, ge=2, le=10_000)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    by_category: bool = False
    regression_config: RegressionConfig | None = None


class PromptSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[str] = Field(min_length=1, max_length=10)
    optimizer: str = "versioned_selector"
    mode: Literal["quality_first", "cost_efficiency", "balanced"] = "balanced"
    top_n: int = Field(default=2, ge=1, le=5)


def _err(status: int, code: str, message: str) -> JSONResponse:
    return error_response(status, code, message)


def create_app(settings: Settings | None = None,
               overrides: AppOverrides | Platform | None = None,
               platform: Platform | None = None) -> FastAPI:
    cfg = settings or Settings()
    if isinstance(overrides, Platform):
        platform, overrides = overrides, None
    ov = overrides or AppOverrides()
    lock = threading.Lock()  # one optimization at a time: the adapter holds mutable state
    pf = platform or Platform(cfg.platform, legacy_api_key=cfg.api_key)  # injectable for tests

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        world = default_world(cfg.world_seed)
        app.state.service = make_service(
            world, cfg.database_url, cfg.data_dir,
            optuna_storage_url=cfg.platform.optuna_storage_url,
            create_schema=cfg.platform.auto_create_schema)
        pf.start(app.state.service.repo.db, cfg.data_dir, cfg.world_seed, cfg.database_url)
        app.state.catalog = build_catalog(
            app.state.service, policy=cfg.egress_policy(), secrets=ov.secrets,
            resolver=ov.resolver, transport=ov.transport,
            extension_factories=ov.extension_factories,
            connections=pf.connections if pf.connections is not None and pf.connections.box
            is not None else None,
            env_allowlist=pf.settings.connector_env_allowlist)
        pf.attach_catalog(app.state.catalog)
        yield
        pf.stop()
        app.state.service.repo.db.dispose()

    app = FastAPI(title="RAGOptima", version=__version__,
                  description="Autonomous RAG optimization platform. "
                              "All demo results are SIMULATED.", lifespan=lifespan,
                  dependencies=[Depends(pf.guard)])
    app.state.settings = cfg
    app.add_exception_handler(ApiError, handle_api_error)  # type: ignore[arg-type]
    app.add_exception_handler(DomainError, handle_domain_error)  # type: ignore[arg-type]
    pf.install(app)

    @app.middleware("http")
    async def _limit_body(request: Request,
                          call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > cfg.max_body_bytes:
            return error_response(413, "payload_too_large",
                                  f"request body exceeds {cfg.max_body_bytes} bytes")
        return await call_next(request)

    if pf.settings.cors_allowed_origins:  # off by default; explicit origins only (no wildcard)
        app.add_middleware(
            CORSMiddleware, allow_origins=list(pf.settings.cors_allowed_origins),
            allow_credentials=pf.settings.cors_allow_credentials,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-API-Key", "Idempotency-Key",
                           "X-Request-ID"],
            expose_headers=["X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining",
                            "Retry-After"],
            max_age=pf.settings.cors_max_age_seconds)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        import logging

        logging.getLogger("ragoptima.api").exception("unhandled error", exc_info=exc)
        return _err(500, "internal_error", "an internal error occurred")

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        msg = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        return _err(422, "validation_error", msg)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
                413: "payload_too_large"}.get(exc.status_code, "http_error")
        return _err(exc.status_code, code, str(exc.detail))

    def service(request: Request) -> OptimizationService:
        return request.app.state.service  # type: ignore[no-any-return]

    Svc = Annotated[OptimizationService, Depends(service)]

    def require_key(request: Request) -> None:
        if getattr(request.app.state, "platform", None) is not None:
            return  # authentication/RBAC is enforced globally by the platform guard
        if cfg.api_key and request.headers.get("X-API-Key") != cfg.api_key:
            raise HTTPException(status_code=401, detail="missing or invalid X-API-Key")

    Auth = [Depends(require_key)]

    def get_study(svc: OptimizationService, study_id: str) -> dict[str, Any]:
        try:
            return svc.repo.get_study(study_id)
        except KeyError:
            raise ApiError(404, "not_found", f"study {study_id!r} not found") from None

    # ----------------------------------------------------------------- health
    @app.get("/health")
    def health(svc: Svc) -> dict[str, Any]:
        try:
            with svc.repo.db.session() as ses:
                ses.execute(text("SELECT 1"))
            db = "ok"
        except Exception as e:  # noqa: BLE001
            db = f"error: {e}"
        return {"status": "ok" if db == "ok" else "degraded", "database": db,
                "version": __version__, "simulated": svc.simulated,
                "adapter": svc.adapter.health_check().model_dump()}

    # ----------------------------------------------------------------- application / config
    @app.get("/api/application/capabilities", dependencies=Auth)
    def capabilities(svc: Svc) -> dict[str, Any]:
        return svc.adapter.get_capabilities().model_dump()

    # parameters / configurations / datasets / search spaces / applications: see api/routers/*

    # ----------------------------------------------------------------- evaluations
    def _eval_json(e: dict[str, Any]) -> dict[str, Any]:
        return {"id": e["id"], "kind": e["kind"], "partition": e["partition"],
                "study_id": e["study_id"], "config_id": e["config_id"],
                "metrics": e["aggregate"].metrics, "sample_sizes": e["aggregate"].sample_sizes,
                "n_cases": e["aggregate"].n_cases, "n_errors": e["aggregate"].n_errors,
                "cost": e["cost"], "simulated": e["simulated"], "created_at": e["created_at"]}

    @app.post("/api/evaluations/baseline", dependencies=Auth)
    def run_baseline(svc: Svc, request: Request) -> dict[str, Any]:
        with lock:
            out = _eval_json(svc.run_baseline())
        pf.assign_owner(request, "evaluation", out["id"])
        return out

    @app.get("/api/evaluations", dependencies=Auth)
    def list_evaluations(svc: Svc, request: Request, kind: str | None = None,
                         study_id: str | None = None,
                         limit: Annotated[int, Query(ge=1, le=200)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
        items = pf.visible_evaluations(
            request, svc.repo.list_evaluations(study_id=study_id, kind=kind))
        return {"total": len(items), "items": [_eval_json(e) for e in items[offset:offset + limit]]}

    @app.get("/api/evaluations/{evaluation_id}", dependencies=Auth)
    def get_evaluation(evaluation_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return _eval_json(svc.repo.get_evaluation(evaluation_id))
        except KeyError:
            raise ApiError(404, "not_found", f"evaluation {evaluation_id!r} not found") from None

    # ----------------------------------------------------------------- optimization
    @app.post("/api/optimization/start", dependencies=Auth)
    def start(body: StartRequest, svc: Svc, request: Request) -> dict[str, Any]:
        run_svc = svc
        try:
            selection = body.selection()
            saved_space = None
            if selection is not None:
                # registered application / dataset / search space of the caller's own tenant
                cat = request.app.state.catalog.for_tenant(request_tenant(request))
                target = resolve_target(cat, selection)
                selection = selection.model_copy(update={
                    "dataset_version": target.dataset_version if selection.dataset_id else None,
                    "search_space_version": target.search_space_version})
                run_svc = svc.for_target(target)
                saved_space = target.search_space
            space = saved_space or (demo_search_space() if body.search_space == "demo"
                                    else body.search_space)
            spec = build_spec(
                name=body.name, algorithm=body.algorithm, mode=body.mode,
                objectives=body.objectives, search_space=space, max_trials=body.max_trials,
                max_seconds=body.max_seconds, max_cost=body.max_cost, patience=body.patience,
                seed=body.seed, top_n=body.top_n_for_validation,
                max_consecutive_failures=body.max_consecutive_failures,
                regression_config=body.regression_config, target=selection)
            def own(study_id: str) -> None:  # the tenant owns the study from its first moment,
                pf.assign_owner(request, "study", study_id)  # even if the run later fails

            if run_svc is svc:
                with lock:  # synchronous: blocks until the study finishes
                    res = svc.run_optimization(spec, on_study_created=own)
            else:  # own adapter instance: nothing shared, no lock needed
                res = run_svc.run_optimization(spec, on_study_created=own)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        except AdapterError as e:
            raise ApiError(502, "application_unreachable",
                           f"the application could not be used: {e}") from None
        finally:
            if run_svc is not svc:
                run_svc.close()
        out = res.model_dump(mode="json")
        out["notice"] = (run_svc.world.notice if run_svc.simulated else "Live measurements.")
        return out

    @app.get("/api/studies", dependencies=Auth, include_in_schema=False)
    @app.get("/api/optimization", dependencies=Auth)
    def list_studies(
        svc: Svc, request: Request, status: str | None = None, algorithm: str | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        sort: Literal["created_at", "updated_at", "name", "status"] = "created_at",
        order: Literal["asc", "desc"] = "desc",
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        """The caller's studies (own tenant only; a platform admin sees every tenant's)."""
        principal = pf.principal(request)
        items, total = svc.repo.list_studies_page(
            tenant_id=None if principal.platform_admin else principal.tenant_id,
            status=status, algorithm=algorithm, q=q, sort=sort, descending=order == "desc",
            limit=limit, offset=offset)
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    @app.get("/api/optimization/{study_id}", dependencies=Auth)
    def get_optimization(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        study["n_trials"] = svc.repo.count_trials(study_id)
        return study

    @app.get("/api/optimization/{study_id}/trials", dependencies=Auth)
    def trials(study_id: str, svc: Svc, limit: Annotated[int, Query(ge=1, le=500)] = 50,
               offset: Annotated[int, Query(ge=0)] = 0, sort: str = "number",
               order: Literal["asc", "desc"] = "asc",
               state: Literal["complete", "partial", "failed"] | None = None) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            items = svc.repo.list_trials(study_id, state=state, sort=sort,
                                         descending=order == "desc", limit=limit, offset=offset)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        return {"total": svc.repo.count_trials(study_id, state=state), "limit": limit,
                "offset": offset, "items": items}

    @app.get("/api/optimization/{study_id}/best-trials", dependencies=Auth)
    def best(study_id: str, svc: Svc, n: Annotated[int, Query(ge=1, le=50)] = 5) -> dict[str, Any]:
        get_study(svc, study_id)
        feas = [t for t in svc.repo.list_trials(study_id, state="complete", sort="score",
                                                descending=True) if t["feasible"]]
        seen: set[str] = set()
        out = []
        for t in feas:
            if t["config_hash"] not in seen:
                seen.add(t["config_hash"])
                out.append(t)
        return {"items": out[:n], "ranked_by": "weighted normalized score (feasible trials only)"}

    @app.get("/api/optimization/{study_id}/pareto-frontier", dependencies=Auth)
    def pareto(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        objectives = ObjectiveSet.model_validate(study["spec"]["objectives"])
        strategy = (study.get("summary") or {}).get("strategy", "scalarized")
        return {"metrics": objectives.metrics,
                "directions": [d.value for d in objectives.directions], "strategy": strategy,
                "note": ("Non-dominated feasible trials over the raw objective values."
                         if len(objectives.objectives) > 1 else
                         "Single objective: the front is the single best trial(s)."),
                "items": svc.pareto_front(study_id)}

    @app.get("/api/optimization/{study_id}/comparison", dependencies=Auth)
    def comparison(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        summary = study.get("summary") or {}
        if not summary.get("comparison"):
            raise ApiError(404, "not_found", "no holdout comparison exists for this study")
        return {"partition": "holdout", "config_diff": summary["config_diff"],
                "metrics": summary["comparison"], "regressions": summary["regressions"],
                "n_cases": summary["n_holdout_cases"], "simulated": study["simulated"]}

    # ----------------------------------------------------------------- reports / export
    @app.get("/api/reports/{study_id}", dependencies=Auth)
    def report(study_id: str, svc: Svc) -> dict[str, Any]:
        get_study(svc, study_id)
        return svc.report(study_id)

    @app.post("/api/optimization/{study_id}/export", dependencies=Auth, response_model=None)
    def export(study_id: str, body: ExportRequest, svc: Svc) -> JSONResponse | dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.export_configuration(study_id, fmt=body.format, approved_by=body.approved_by)
        except ExportRefused as e:
            return _err(403, "export_refused", str(e))

    for module in (connectors, configurations, search_spaces, datasets, evaluation):
        app.include_router(module.router)

    # ----------------------------------------------------------------- analytics (train data only)
    Target = Annotated[str, Query(description="'score' or a metric name reported by the trials")]
    MinSamples = Annotated[int, Query(ge=5, le=1000)]
    Seed = Annotated[int, Query(ge=0)]

    def analysis(svc: OptimizationService, study_id: str, kind: str, target: str,
                 min_samples: int, seed: int, refresh: bool) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.analyze(study_id, kind, target=target, min_samples=min_samples, seed=seed,
                               refresh=refresh)
        except (StudyNotAnalysable, ValueError) as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    def _analysis_route(path: str, kind: str, doc: str) -> None:
        def handler(study_id: str, svc: Svc, target: Target = "score",
                    min_samples: MinSamples = 30, seed: Seed = 0,
                    refresh: bool = False) -> dict[str, Any]:
            return analysis(svc, study_id, kind, target, min_samples, seed, refresh)

        handler.__doc__ = doc
        handler.__name__ = f"analysis_{kind}"
        app.get(f"/api/optimization/{{study_id}}/{path}", dependencies=Auth)(handler)

    _analysis_route("parameter-importance", "importance",
                    "Parameter importance (variance explained + permutation importance).")
    _analysis_route("sensitivity", "sensitivity", "Per-parameter sensitivity profiles.")
    _analysis_route("correlations", "correlations", "Parameter/metric correlations and trade-offs.")
    _analysis_route("interactions", "interactions", "Pairwise parameter interactions.")
    _analysis_route("tradeoffs", "tradeoffs", "Pareto front with deterministic explanations.")
    _analysis_route("recommendations", "recommendations",
                    "Grounded, non-causal recommendations linked to supporting trial ids.")

    @app.get("/api/optimization/{study_id}/analyses", dependencies=Auth)
    def list_analyses(study_id: str, svc: Svc, kind: str | None = None) -> dict[str, Any]:
        get_study(svc, study_id)
        items = svc.analytics.list_analyses(study_id, kind)
        return {"total": len(items), "kinds": list(ANALYSIS_KINDS) + ["report"], "items": items}

    @app.get("/api/analyses/{analysis_id}", dependencies=Auth)
    def get_analysis(analysis_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return svc.analytics.get_analysis(analysis_id)
        except KeyError:
            raise ApiError(404, "not_found", f"analysis {analysis_id!r} not found") from None

    @app.post("/api/reports/{study_id}/analytics", dependencies=Auth)
    def generate_analytics_report(study_id: str, svc: Svc, min_samples: MinSamples = 30,
                                  seed: Seed = 0, refresh: bool = False) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.analytics_report(study_id, min_samples=min_samples, seed=seed,
                                        refresh=refresh)
        except (StudyNotAnalysable, ValueError) as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    @app.get("/api/reports/{study_id}/analytics", dependencies=Auth)
    def latest_analytics_report(study_id: str, svc: Svc) -> dict[str, Any]:
        get_study(svc, study_id)
        rep = svc.analytics.latest_report(study_id)
        if rep is None:
            raise ApiError(404, "not_found", "no analytics report has been generated for this "
                                              "study; POST to this path to create one")
        return rep

    # ----------------------------------------------------------------- experiment comparisons
    @app.post("/api/comparisons", dependencies=Auth)
    def create_comparison(body: CompareRequest, svc: Svc, request: Request) -> dict[str, Any]:
        pf.require_evaluations(request, body.baseline_evaluation_id,
                               body.candidate_evaluation_id)
        try:
            return svc.compare_evaluations(
                body.baseline_evaluation_id, body.candidate_evaluation_id, seed=body.seed,
                min_pairs=body.min_pairs, confidence=body.confidence,
                regression=body.regression_config, by_category=body.by_category)
        except KeyError as e:
            raise ApiError(404, "not_found", f"evaluation {e.args[0]!r} not found") from None
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    @app.get("/api/comparisons", dependencies=Auth)
    def list_comparisons(svc: Svc, request: Request, study_id: str | None = None,
                         limit: Annotated[int, Query(ge=1, le=200)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
        items = pf.visible_comparisons(request, svc.analytics.list_comparisons(study_id))
        return {"total": len(items), "items": items[offset:offset + limit]}

    @app.get("/api/comparisons/{comparison_id}", dependencies=Auth)
    def get_comparison(comparison_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return svc.analytics.get_comparison(comparison_id)
        except KeyError:
            raise ApiError(404, "not_found", f"comparison {comparison_id!r} not found") from None

    # ----------------------------------------------------------------- prompt optimization seam
    @app.get("/api/prompt-optimizers", dependencies=Auth)
    def prompt_optimizers() -> dict[str, Any]:
        return {"items": list_prompt_optimizers(),
                "note": "Optimizers evaluate on train/validation only; the holdout is not "
                        "reachable. 'dspy' is an optional extra and a seam only in this milestone."}

    @app.post("/api/prompt-optimizers/select", dependencies=Auth, response_model=None)
    def select_prompt(body: PromptSelectionRequest, svc: Svc) -> JSONResponse | dict[str, Any]:
        try:
            with lock:
                res = svc.select_prompt(body.candidates, optimizer=body.optimizer,
                                        objectives=preset(body.mode), top_n=body.top_n)
        except PromptOptimizerUnavailable as e:
            return _err(501, "optimizer_unavailable", str(e))
        except (ValueError, KeyError) as e:
            raise ApiError(400, "invalid_request", str(e.args[0] if e.args else e)) from None
        return {**res.model_dump(mode="json"),
                "notice": svc.world.notice if svc.simulated else "Live measurements."}

    return app
