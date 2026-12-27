"""Native adapter registry: which application types RAGOptima can connect to, and how.

Built-ins: ``synthetic`` (the simulated demo), ``blackbox_http`` (declarative HTTP connector),
and the optional ``langchain`` / ``llamaindex`` extension adapters. Extension adapters wrap
*operator-registered* factories (Python code registered at server start-up by the deployer);
the REST API can only reference a registered factory by name - it can never supply or import code.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ragoptima.adapters.base import AdapterError, RAGAdapter
from ragoptima.adapters.extensions.base import Factory, module_available
from ragoptima.adapters.extensions.langchain import LangChainRAGAdapter
from ragoptima.adapters.extensions.llamaindex import LlamaIndexRAGAdapter
from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.connectors.blackbox import BlackBoxHTTPAdapter
from ragoptima.connectors.secrets import EnvSecretResolver, SecretResolver
from ragoptima.connectors.spec import BlackBoxConnectorSpec
from ragoptima.connectors.ssrf import EgressPolicy, Resolver
from ragoptima.synthetic.corpus import SyntheticWorld


class ExtensionFactory(BaseModel):
    """An operator-registered pipeline factory (code supplied by the deployer, not the API)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    build: Factory
    parameters: list[str] = Field(default_factory=list)
    baseline: dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class ExtensionConnectorSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["langchain", "llamaindex"]
    factory: str
    parameters: list[str] | None = None
    description: str = ""


class AdapterTypeInfo(BaseModel):
    key: str
    display_name: str
    description: str
    native: bool
    configurable_via_api: bool
    extra: str | None = None
    available: bool = True
    unavailable_reason: str | None = None
    registered_factories: list[str] = Field(default_factory=list)


@dataclass
class BuildContext:
    world: SyntheticWorld | None = None
    policy: EgressPolicy = field(default_factory=EgressPolicy)
    secrets: SecretResolver = field(default_factory=EnvSecretResolver)
    resolver: Resolver | None = None
    transport: httpx.BaseTransport | None = None
    base_registry: ConfigurationRegistry = field(default_factory=default_registry)
    extension_factories: dict[str, ExtensionFactory] = field(default_factory=dict)


Builder = Callable[[Mapping[str, Any], BuildContext], RAGAdapter]


class UnknownAdapterType(KeyError):
    pass


class AdapterRegistry:
    def __init__(self) -> None:
        self._types: dict[str, tuple[AdapterTypeInfo, Builder]] = {}

    def register(self, info: AdapterTypeInfo, builder: Builder) -> None:
        if info.key in self._types:
            raise ValueError(f"adapter type {info.key!r} is already registered")
        self._types[info.key] = (info, builder)

    def get(self, key: str) -> AdapterTypeInfo:
        try:
            return self._types[key][0]
        except KeyError:
            raise UnknownAdapterType(key) from None

    def list(self, ctx: BuildContext | None = None) -> list[AdapterTypeInfo]:
        out = []
        for info, _ in self._types.values():
            item = info.model_copy()
            if item.key in ("langchain", "llamaindex"):
                module = LangChainRAGAdapter.module if item.key == "langchain" \
                    else LlamaIndexRAGAdapter.module
                item.available = module_available(module)
                item.unavailable_reason = None if item.available else (
                    f"optional package {module!r} is not installed: "
                    f"pip install 'ragoptima[{item.extra}]'")
                if ctx is not None:
                    item.registered_factories = sorted(ctx.extension_factories)
            out.append(item)
        return out

    def build(self, key: str, config: Mapping[str, Any], ctx: BuildContext) -> RAGAdapter:
        try:
            _, builder = self._types[key]
        except KeyError:
            raise UnknownAdapterType(key) from None
        return builder(config, ctx)


def _build_synthetic(_: Mapping[str, Any], ctx: BuildContext) -> RAGAdapter:
    if ctx.world is None:
        raise AdapterError("the synthetic adapter needs the demo world")
    a = SyntheticRAGAdapter(ctx.world)
    a.connect()
    return a


def _build_blackbox(config: Mapping[str, Any], ctx: BuildContext) -> RAGAdapter:
    spec = BlackBoxConnectorSpec.model_validate(dict(config))
    return BlackBoxHTTPAdapter(spec, policy=ctx.policy, secrets=ctx.secrets,
                               base_registry=ctx.base_registry, resolver=ctx.resolver,
                               transport=ctx.transport)


def _build_extension(cls: type[LangChainRAGAdapter] | type[LlamaIndexRAGAdapter]) -> Builder:
    def build(config: Mapping[str, Any], ctx: BuildContext) -> RAGAdapter:
        spec = ExtensionConnectorSpec.model_validate(dict(config))
        from ragoptima.adapters.extensions.base import require_module

        require_module(cls.module, cls.extra, cls.framework)  # clear error before anything else
        fac = ctx.extension_factories.get(spec.factory)
        if fac is None:
            raise AdapterError(
                f"no {cls.framework} factory named {spec.factory!r} is registered on this server; "
                f"registered: {sorted(ctx.extension_factories) or 'none'}. Factories are code "
                "registered by the operator at start-up - they cannot be supplied through the API")
        params = spec.parameters if spec.parameters is not None else (fac.parameters or None)
        if params is not None and fac.parameters:
            extra = [p for p in params if p not in fac.parameters]
            if extra:
                raise AdapterError(f"factory {fac.name!r} does not declare parameters {extra}")
        return cls(fac.build, params, baseline=fac.baseline, base_registry=ctx.base_registry,
                   name=fac.name)

    return build


def default_adapter_registry() -> AdapterRegistry:
    reg = AdapterRegistry()
    reg.register(AdapterTypeInfo(
        key="synthetic", display_name="Synthetic legal RAG (simulated)",
        description="Deterministic simulated pipeline used by the demo. All outputs are SIMULATED.",
        native=True, configurable_via_api=False), _build_synthetic)
    reg.register(AdapterTypeInfo(
        key="blackbox_http", display_name="Black-box HTTP API",
        description="Any HTTP RAG endpoint described by a declarative request/response mapping "
                    "(no code). SSRF-protected, with timeouts, retries and size limits.",
        native=True, configurable_via_api=True), _build_blackbox)
    reg.register(AdapterTypeInfo(
        key="langchain", display_name="LangChain pipeline (optional extra)",
        description="Wraps an operator-registered factory that returns a LangChain Runnable.",
        native=False, configurable_via_api=True, extra="langchain"),
        _build_extension(LangChainRAGAdapter))
    reg.register(AdapterTypeInfo(
        key="llamaindex", display_name="LlamaIndex query engine (optional extra)",
        description="Wraps an operator-registered factory that returns a LlamaIndex query engine.",
        native=False, configurable_via_api=True, extra="llamaindex"),
        _build_extension(LlamaIndexRAGAdapter))
    return reg
