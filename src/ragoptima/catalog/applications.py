"""Application (connector) service: registration, validation, capability discovery, connection tests.

Connector definitions are stored as validated *data*; secrets are references (``env:NAME``) that
are resolved just-in-time and never stored, logged or returned.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from ragoptima.adapters.base import AdapterError, RAGAdapter
from ragoptima.adapters.registry import (
    AdapterRegistry,
    BuildContext,
    UnknownAdapterType,
    default_adapter_registry,
)
from ragoptima.catalog.errors import (
    ConflictError,
    InUseError,
    NotFoundError,
    ReadOnlyError,
    ValidationFailedError,
)
from ragoptima.catalog.pagination import PageParams, page_of
from ragoptima.catalog.parameters import ParameterService
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.config.snapshot import hash_values
from ragoptima.connectors.blackbox import BlackBoxHTTPAdapter
from ragoptima.connectors.http import ConnectorError
from ragoptima.connectors.spec import BlackBoxConnectorSpec, SpecValidationError, build_registry
from ragoptima.connectors.ssrf import EgressPolicy, precheck_target
from ragoptima.persistence.catalog_repo import (
    CatalogRepository,
    DuplicateNameError,
    InvalidSortError,
)

DEMO_APPLICATION_ID = "demo"
DEMO_APPLICATION_NAME = "synthetic-legal-demo"
MAX_TEST_QUERY_CHARS = 2000


def _msg(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())


class ConnectorService:
    def __init__(
        self,
        repo: CatalogRepository,
        params: ParameterService,
        ctx: BuildContext,
        adapters: AdapterRegistry | None = None,
    ) -> None:
        self.repo = repo
        self.params = params
        self.ctx = ctx
        self.adapters = adapters or default_adapter_registry()

    # ------------------------------------------------------------------ helpers
    def _ctx(self) -> BuildContext:
        # always build adapters against the current effective registry (custom parameters)
        self.ctx.base_registry = self.params.registry()
        return self.ctx

    def adapter_types(self) -> list[dict[str, Any]]:
        return [t.model_dump() for t in self.adapters.list(self._ctx())]

    def ensure_demo(self) -> None:
        try:
            self.repo.get_application(DEMO_APPLICATION_ID)
        except KeyError:
            try:
                self.repo.create_application(
                    name=DEMO_APPLICATION_NAME, type="synthetic", app_id=DEMO_APPLICATION_ID,
                    description="Deterministic simulated legal RAG used by the demo (SIMULATED).",
                    spec={}, spec_hash=hash_values({}), builtin=True)
            except DuplicateNameError:
                pass  # another process seeded it first

    def _normalize(self, type_: str, spec: dict[str, Any]) -> dict[str, Any]:
        """Validate ``spec`` for ``type_`` and return its canonical dict form."""
        try:
            info = self.adapters.get(type_)
        except UnknownAdapterType:
            raise ValidationFailedError(
                f"unknown application type {type_!r}", code="unknown_type",
                details={"available": [t.key for t in self.adapters.list()]}) from None
        if not info.configurable_via_api:
            raise ValidationFailedError(f"application type {type_!r} cannot be created through "
                                        "the API", code="type_not_configurable")
        if "kind" in spec and spec["kind"] != type_:
            raise ValidationFailedError(f"spec.kind {spec['kind']!r} does not match type {type_!r}")
        spec = {**spec, "kind": type_}
        if type_ == "blackbox_http":
            try:
                parsed = BlackBoxConnectorSpec.model_validate(spec)
                build_registry(parsed, self.params.registry())
            except ValidationError as e:
                raise ValidationFailedError(_msg(e), code="invalid_connector_spec") from None
            except SpecValidationError as e:
                raise ValidationFailedError("; ".join(e.errors), code="invalid_connector_spec",
                                            details={"errors": e.errors}) from None
            problems = precheck_target(parsed.base_url + parsed.request.path, self.ctx.policy)
            if problems:
                raise ValidationFailedError(problems[0], code="egress_blocked",
                                            details={"errors": problems})
            return parsed.model_dump(mode="json")
        # extension adapters: structural validation only (extras may be absent on this server)
        from ragoptima.adapters.registry import ExtensionConnectorSpec

        try:
            return ExtensionConnectorSpec.model_validate(spec).model_dump(mode="json")
        except ValidationError as e:
            raise ValidationFailedError(_msg(e), code="invalid_connector_spec") from None

    def validate_spec(self, type_: str, spec: dict[str, Any]) -> dict[str, Any]:
        canon = self._normalize(type_, spec)
        out: dict[str, Any] = {"valid": True, "type": type_, "normalized": canon, "warnings": []}
        try:
            adapter = self.adapters.build(type_, canon, self._ctx())
            caps = adapter.get_capabilities()
            out["capabilities"] = caps.model_dump()
        except AdapterError as e:
            out["warnings"].append(str(e))
        if type_ == "blackbox_http" and not canon.get("health"):
            out["warnings"].append("no health endpoint configured: connection tests cannot verify "
                                   "reachability beyond a sample query")
        if type_ == "blackbox_http" and not canon.get("discovery"):
            out["warnings"].append("no capability discovery configured: supported parameters are "
                                   "exactly those mapped in the definition (declared, not verified)")
        return out

    # ------------------------------------------------------------------ CRUD
    def create(self, *, name: str, type: str, description: str, spec: dict[str, Any]) -> dict[str, Any]:
        canon = self._normalize(type, spec)
        try:
            row = self.repo.create_application(name=name, type=type, description=description,
                                               spec=canon, spec_hash=hash_values(canon))
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        return self.get(row["id"])

    def get(self, app_id: str) -> dict[str, Any]:
        try:
            return self.repo.get_application(app_id)
        except KeyError:
            raise NotFoundError(f"application {app_id!r} not found") from None

    def list_page(self, params: PageParams, *, type: str | None = None, q: str | None = None,
             builtin: bool | None = None) -> dict[str, Any]:
        try:
            items, total = self.repo.list_applications(
                type=type, q=q, builtin=builtin, sort=params.sort or "name",
                desc=params.order == "desc", limit=params.limit, offset=params.offset)
        except InvalidSortError as e:
            raise ValidationFailedError(str(e), code="invalid_sort",
                                        details={"allowed": e.allowed}) from None
        return page_of(items, total, params, params.sort or "name")

    def update(self, app_id: str, *, name: str | None = None, description: str | None = None,
               spec: dict[str, Any] | None = None) -> dict[str, Any]:
        cur = self.get(app_id)
        if cur["builtin"]:
            raise ReadOnlyError("the built-in demo application cannot be modified")
        canon = self._normalize(cur["type"], spec) if spec is not None else None
        try:
            self.repo.update_application(
                app_id, name=name, description=description, spec=canon,
                spec_hash=hash_values(canon) if canon is not None else None)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        out = self.get(app_id)
        warnings = self._stale_references(app_id) if canon is not None else []
        out["warnings"] = warnings
        return out

    def _stale_references(self, app_id: str) -> list[str]:
        """Search spaces linked to this application that reference parameters it no longer supports."""
        from ragoptima.optimization.search_space import SearchSpace
        from ragoptima.optimization.search_space_analysis import analyze_search_space

        out: list[str] = []
        try:
            caps = self.capabilities(app_id)["capabilities"]
        except (NotFoundError, ValidationFailedError, AdapterError):
            return out
        from ragoptima.adapters.base import Capabilities

        cap = Capabilities.model_validate(caps)
        items, _ = self.repo.list_search_spaces(application_id=app_id, limit=200)
        for s in items:
            a = analyze_search_space(SearchSpace.model_validate(s["definition"]),
                                     self.params.registry(), cap)
            if not a.valid:
                out.append(f"search space {s['name']!r} is no longer valid for this application: "
                           + "; ".join(a.errors[:3]))
        return out

    def delete(self, app_id: str) -> None:
        cur = self.get(app_id)
        if cur["builtin"]:
            raise ReadOnlyError("the built-in demo application cannot be deleted")
        refs = self.repo.application_references(app_id)
        if any(refs.values()):
            raise InUseError("application is still referenced", details={"references": refs})
        self.repo.delete_application(app_id)

    # ------------------------------------------------------------------ adapters
    def build_adapter(self, app_id: str) -> RAGAdapter:
        app = self.get(app_id)
        try:
            return self.adapters.build(app["type"], app["spec"], self._ctx())
        except AdapterError as e:
            raise ValidationFailedError(str(e), code=getattr(e, "code", "adapter_error")) from None

    def capabilities(self, app_id: str, live: bool = False) -> dict[str, Any]:
        adapter = self.build_adapter(app_id)
        if live or app_id == DEMO_APPLICATION_ID:
            try:
                adapter.connect()
            except AdapterError as e:
                raise ValidationFailedError(f"could not connect to discover capabilities: {e}",
                                            code=getattr(e, "code", "connect_failed")) from None
        caps = adapter.get_capabilities()
        return {"application_id": app_id, "live": live, "capabilities": caps.model_dump(),
                "registry_parameters": [p.id for p in getattr(adapter, "registry", self.params.registry()).parameters]}

    def registry_for(self, app_id: str | None) -> ConfigurationRegistry:
        """The parameters this application actually owns (the global registry when none given)."""
        if app_id is None:
            return self.params.registry()
        adapter = self.build_adapter(app_id)
        reg = getattr(adapter, "registry", None)
        return reg if isinstance(reg, ConfigurationRegistry) else self.params.registry()

    def preview_request(self, app_id: str, query: str, config: dict[str, Any] | None) -> dict[str, Any]:
        adapter = self.build_adapter(app_id)
        if not isinstance(adapter, BlackBoxHTTPAdapter):
            raise ValidationFailedError("request preview is only available for black-box HTTP "
                                        "applications", code="not_supported")
        if len(query) > MAX_TEST_QUERY_CHARS:
            raise ValidationFailedError(f"query longer than {MAX_TEST_QUERY_CHARS} characters")
        try:
            if config:
                adapter.apply_configuration(config)
            return {"sent": False, **adapter.masked_request_preview(query),
                    "configuration": adapter.get_configuration()}
        except AdapterError as e:
            raise ValidationFailedError(str(e), code="invalid_configuration") from None

    # ------------------------------------------------------------------ connection test
    def test_connection(self, app_id: str, query: str | None = None,
                        persist: bool = True) -> dict[str, Any]:
        if query is not None and len(query) > MAX_TEST_QUERY_CHARS:
            raise ValidationFailedError(f"query longer than {MAX_TEST_QUERY_CHARS} characters")
        steps: list[dict[str, Any]] = []
        started_all = time.perf_counter()

        def run(name: str, fn: Callable[[], str]) -> bool:
            t0 = time.perf_counter()
            try:
                detail = fn()
                steps.append({"step": name, "ok": True, "detail": detail,
                              "duration_ms": round((time.perf_counter() - t0) * 1000, 1)})
                return True
            except (AdapterError, ValidationFailedError, ConnectorError) as e:
                steps.append({"step": name, "ok": False, "detail": str(e),
                              "error_code": getattr(e, "code", "error"),
                              "retryable": bool(getattr(e, "retryable", False)),
                              "duration_ms": round((time.perf_counter() - t0) * 1000, 1)})
                return False

        holder: dict[str, RAGAdapter] = {}

        def build() -> str:
            holder["a"] = self.build_adapter(app_id)
            return "definition is valid"

        ok = run("definition", build)
        details: dict[str, Any] = {}
        if ok:
            a = holder["a"]
            if isinstance(a, BlackBoxHTTPAdapter):
                bb = a

                def egress() -> str:
                    bb.check_egress()
                    return "target passes the SSRF egress policy"

                def creds() -> str:
                    if bb.spec.auth.type == "none":
                        return "no authentication configured"
                    bb.resolve_credentials()
                    return "credentials resolved"

                def disc() -> str:
                    if bb.spec.discovery is None:
                        return "not configured (declared capabilities only)"
                    bb.discover()
                    return "capabilities discovered from the application"

                def health() -> str:
                    h = bb.health_check()
                    if not h.healthy:
                        raise AdapterError(h.detail)
                    return h.detail + ("" if h.verified else " (not verified)")

                ok = run("egress_policy", egress) and run("credentials", creds) \
                    and run("capability_discovery", disc)
                if ok:
                    bb.mark_connected()
                    ok = run("health", health)
            else:
                def connect() -> str:
                    a.connect()
                    return "connected"

                def generic_health() -> str:
                    h = a.health_check()
                    if not h.healthy:
                        raise AdapterError(h.detail)
                    return h.detail

                ok = run("connect", connect) and run("health", generic_health)
            if ok and query is not None:
                def sample() -> str:
                    r = a.execute_query(query)
                    details["sample"] = {
                        "answer_preview": r.answer[:300], "n_documents": len(r.retrieved_documents),
                        "n_citations": len(r.citations), "abstained": r.abstained,
                        "latency_ms": round(r.latency_ms, 2),
                        "latency_source": r.metadata.get("latency_source", "reported"),
                        "token_usage_reported": r.metadata.get("token_usage_reported"),
                        "warnings": r.metadata.get("warnings", []), "simulated": r.simulated}
                    return f"answer received ({len(r.retrieved_documents)} documents)"

                ok = run("sample_query", sample)
            if ok:
                details["capabilities"] = a.get_capabilities().model_dump()
        closer = getattr(holder.get("a"), "close", None)
        if callable(closer):
            closer()
        result = {"application_id": app_id, "ok": ok, "steps": steps,
                  "duration_ms": round((time.perf_counter() - started_all) * 1000, 1), **details}
        if persist:
            try:
                self.repo.save_test_result(app_id, {k: v for k, v in result.items() if k != "capabilities"})
            except KeyError:
                pass
        return result

    # ------------------------------------------------------------------ guards for tests
    def policy(self) -> EgressPolicy:
        return self.ctx.policy
