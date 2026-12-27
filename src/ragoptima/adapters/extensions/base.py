"""Shared machinery for framework adapters."""

from __future__ import annotations

import importlib
import sys
import time
from abc import abstractmethod
from collections.abc import Callable, Mapping
from typing import Any

from ragoptima.adapters.base import (
    AdapterError,
    ApplyResult,
    Capabilities,
    HealthStatus,
    RAGAdapter,
    RAGResponse,
    RetrievedDocument,
    TokenUsage,
    UnsupportedParameterError,
    ValidationOutcome,
)
from ragoptima.config.catalog import SPEC_PARAMETERS_NOT_MODELLED
from ragoptima.config.registry import ConfigurationRegistry, default_registry

Factory = Callable[[Mapping[str, Any]], Any]


class ExtensionNotAvailableError(AdapterError):
    """An optional extra (framework package) is not installed."""

    def __init__(self, framework: str, extra: str, module: str) -> None:
        super().__init__(
            f"the {framework} adapter needs the optional {module!r} package, which is not "
            f"installed. Install it with: pip install 'ragoptima[{extra}]'")
        self.framework, self.extra, self.module = framework, extra, module


def module_available(module: str) -> bool:
    if module in sys.modules:
        return sys.modules[module] is not None
    try:
        importlib.import_module(module)
    except ImportError:
        return False
    return True


def require_module(module: str, extra: str, framework: str) -> Any:
    if module in sys.modules and sys.modules[module] is None:
        raise ExtensionNotAvailableError(framework, extra, module)
    try:
        return importlib.import_module(module)
    except ImportError:
        raise ExtensionNotAvailableError(framework, extra, module) from None


class FrameworkAdapter(RAGAdapter):
    """A RAG pipeline built in-process by an operator-supplied ``factory(config) -> pipeline``.

    ``parameters`` (a registry subset) declares what the factory honours. Changing a parameter
    rebuilds the pipeline through the factory; parameters flagged ``requires_reindex`` are
    reported as such (the factory owns re-indexing). Everything the registry knows but the
    adapter does not declare is reported unsupported - never ignored.
    """

    framework: str
    extra: str
    module: str

    def __init__(
        self,
        factory: Factory,
        parameters: list[str] | None = None,
        *,
        baseline: Mapping[str, Any] | None = None,
        base_registry: ConfigurationRegistry | None = None,
        name: str = "",
    ) -> None:
        base = base_registry or default_registry()
        ids = parameters if parameters is not None else [p.id for p in base.parameters]
        self.registry = base.subset(ids)
        self._factory = factory
        self._name = name
        self._baseline = dict(self.registry.normalize(dict(baseline or {})))
        self._config: dict[str, Any] = dict(self._baseline)
        self._pipeline: Any = None
        self._dirty = True
        self._last_meta: dict[str, Any] = {}

    # --- lifecycle
    def connect(self) -> None:
        require_module(self.module, self.extra, self.framework)
        self._pipeline = self._factory(dict(self._config))
        self._dirty = False

    def health_check(self) -> HealthStatus:
        try:
            require_module(self.module, self.extra, self.framework)
        except ExtensionNotAvailableError as e:
            return HealthStatus(healthy=False, detail=str(e))
        ok = self._pipeline is not None
        return HealthStatus(
            healthy=ok, verified=False,
            detail=("pipeline built in-process; no remote reachability to verify" if ok
                    else "not connected"))

    def get_capabilities(self) -> Capabilities:
        ids = [p.id for p in self.registry.parameters]
        return Capabilities(
            supported_parameters=ids,
            unsupported_parameters=[u for u in
                                    [*(p.id for p in default_registry().parameters),
                                     *SPEC_PARAMETERS_NOT_MODELLED] if u not in ids],
            requires_reindex=[i for i in ids if self.registry.get(i).requires_reindex],
            per_request=[i for i in ids if not self.registry.get(i).requires_reindex],
            unsupported_reasons={},
            notes=[f"{self.framework} pipeline built in-process via an operator-registered factory; "
                   "latency is client-measured; token usage is only reported if the pipeline "
                   "exposes it"],
        )

    # --- configuration
    def get_configuration(self) -> dict[str, Any]:
        return dict(self._config)

    def validate_configuration(self, values: Mapping[str, Any]) -> ValidationOutcome:
        known = {p.id for p in self.registry.parameters}
        bad = [k for k in values if k not in known]
        if bad:
            return ValidationOutcome(valid=False,
                                     errors=[f"{k}: not supported by this adapter" for k in sorted(bad)])
        res = self.registry.validate({**self._config, **values})
        return ValidationOutcome(valid=res.valid, errors=res.errors)

    def apply_configuration(self, values: Mapping[str, Any]) -> ApplyResult:
        known = {p.id for p in self.registry.parameters}
        bad = sorted(k for k in values if k not in known)
        if bad:
            raise UnsupportedParameterError(f"parameters not supported by this adapter: {bad}")
        merged = {**self._config, **values}
        res = self.registry.validate(merged)
        if not res.valid:
            raise AdapterError("invalid configuration: " + "; ".join(res.errors))
        new = dict(self.registry.normalize(merged))
        reindex = self.registry.requires_reindex(self._config, new)
        if new != self._config:
            self._config = new
            self._dirty = True
        return ApplyResult(applied=dict(values), requires_reindex=reindex)

    def reset_configuration(self) -> None:
        if self._config != self._baseline:
            self._config = dict(self._baseline)
            self._dirty = True

    # --- execution
    @abstractmethod
    def _invoke(self, pipeline: Any, query: str) -> tuple[str, list[RetrievedDocument], list[str],
                                                          TokenUsage | None]:
        """Run the framework object; return ``(answer, documents, citations, usage)``."""

    def execute_query(self, query: str) -> RAGResponse:
        if self._pipeline is None:
            raise AdapterError("adapter is not connected; call connect() first")
        if self._dirty:
            try:
                self._pipeline = self._factory(dict(self._config))
            except Exception as e:  # noqa: BLE001 - factory is operator code
                raise AdapterError(f"pipeline factory failed: {type(e).__name__}: {e}") from None
            self._dirty = False
        started = time.perf_counter()
        try:
            answer, docs, citations, usage = self._invoke(self._pipeline, query)
        except AdapterError:
            raise
        except Exception as e:  # noqa: BLE001 - framework errors vary widely
            raise AdapterError(f"{self.framework} pipeline raised {type(e).__name__}: {e}") from None
        latency = (time.perf_counter() - started) * 1000
        self._last_meta = {"framework": self.framework, "latency_source": "client_measured",
                           "token_usage_reported": usage is not None}
        return RAGResponse(
            answer=answer, retrieved_documents=docs, citations=citations,
            latency_ms=latency, latency_breakdown={"total": latency},
            token_usage=usage or TokenUsage(), metadata=dict(self._last_meta))

    def get_execution_metadata(self) -> dict[str, Any]:
        return dict(self._last_meta)


def first_present(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return mapping[k]
    return None


def doc_identity(metadata: Mapping[str, Any], fallback: str) -> tuple[str, str]:
    doc_id = first_present(metadata, ("doc_id", "document_id", "source", "file_name", "id"))
    chunk_id = first_present(metadata, ("chunk_id", "node_id", "id"))
    d = str(doc_id) if doc_id is not None else fallback
    return d, str(chunk_id) if chunk_id is not None else fallback


def score_of(value: Any) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0
