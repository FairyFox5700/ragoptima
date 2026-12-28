"""Wires the catalog services together (one place, reused by the API, the workers and tests).

The catalog is **tenant scoped**: :func:`build_catalog` returns the *root* :class:`Catalog` (bound
to the reserved built-in tenant that owns the simulated demo records) and
:meth:`Catalog.for_tenant` returns the view of one tenant - every service in it reads that
tenant's rows plus the read-only built-ins and writes only the tenant's own rows. Connector
secret references are resolved against the same tenant (``conn:NAME#KEY``), never another's.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import httpx

from ragoptima.adapters.registry import BuildContext, ExtensionFactory
from ragoptima.catalog.applications import DEMO_APPLICATION_ID, ConnectorService
from ragoptima.catalog.baselines import BaselineService
from ragoptima.catalog.configurations import ConfigurationService
from ragoptima.catalog.datasets import DatasetService
from ragoptima.catalog.errors import ConflictError
from ragoptima.catalog.parameters import ParameterService
from ragoptima.catalog.search_spaces import SearchSpaceService
from ragoptima.connectors.secrets import (
    ConnectionSecretSource,
    EnvSecretResolver,
    SecretResolver,
    TenantSecretResolver,
)
from ragoptima.connectors.ssrf import EgressPolicy, Resolver
from ragoptima.demo import demo_search_space
from ragoptima.persistence.catalog_models import BUILTIN_TENANT
from ragoptima.persistence.catalog_repo import CatalogRepository
from ragoptima.service import OptimizationService

DEMO_SEARCH_SPACE_NAME = "demo-legal-rag"


@dataclass
class _Shared:
    """Process-wide inputs every tenant view is built from."""

    service: OptimizationService
    ctx: BuildContext
    env_secrets: SecretResolver
    connections: ConnectionSecretSource | None
    env_allowlist: Sequence[str] | None
    known_documents: dict[str, set[str]] = field(default_factory=dict)
    views: dict[str, Catalog] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class Catalog:
    tenant_id: str
    repo: CatalogRepository
    params: ParameterService
    connectors: ConnectorService
    configurations: ConfigurationService
    search_spaces: SearchSpaceService
    datasets: DatasetService
    baselines: BaselineService
    shared: _Shared = field(repr=False, default=None)  # type: ignore[assignment]

    def for_tenant(self, tenant_id: str) -> Catalog:
        """The catalog view of ``tenant_id`` (cached; cheap)."""
        with self.shared.lock:
            view = self.shared.views.get(tenant_id)
            if view is None:
                view = _build_view(self.shared, tenant_id)
                self.shared.views[tenant_id] = view
            return view


def _build_view(sh: _Shared, tenant_id: str) -> Catalog:
    service = sh.service
    repo = CatalogRepository(service.repo.db, tenant_id)
    params = ParameterService(repo, service.registry)
    ctx = replace(sh.ctx, secrets=TenantSecretResolver(
        tenant_id, env=sh.env_secrets, connections=sh.connections,
        env_allowlist=sh.env_allowlist), extension_factories=dict(sh.ctx.extension_factories))
    connectors = ConnectorService(repo, params, ctx)
    datasets = DatasetService(service.repo, repo, sh.known_documents)
    return Catalog(
        tenant_id=tenant_id, repo=repo, params=params, connectors=connectors,
        configurations=ConfigurationService(service.repo, repo, params, connectors),
        search_spaces=SearchSpaceService(repo, params, connectors), datasets=datasets,
        baselines=BaselineService(service.repo, repo, connectors, datasets, params,
                                  pricing=service.pricing),
        shared=sh)


def build_catalog(
    service: OptimizationService,
    *,
    policy: EgressPolicy | None = None,
    secrets: SecretResolver | None = None,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
    extension_factories: dict[str, ExtensionFactory] | None = None,
    connections: ConnectionSecretSource | None = None,
    env_allowlist: Sequence[str] | None = None,
) -> Catalog:
    """Build the root catalog and seed the built-in demo records (idempotent).

    ``secrets`` resolves ``env:`` references (default: the process environment);
    ``connections`` is the encrypted connection-settings store behind ``conn:`` references;
    ``env_allowlist`` optionally restricts which environment variables connectors may name.
    """
    env_secrets = secrets or EnvSecretResolver()
    ctx = BuildContext(world=service.world, policy=policy or EgressPolicy(),
                       secrets=env_secrets, resolver=resolver, transport=transport,
                       base_registry=service.registry,
                       extension_factories=dict(extension_factories or {}))
    sh = _Shared(service=service, ctx=ctx, env_secrets=env_secrets, connections=connections,
                 env_allowlist=env_allowlist)
    root = _build_view(sh, BUILTIN_TENANT)
    root.connectors.ensure_demo()
    root.datasets.ensure_demo(service.world.dataset, {d.doc_id for d in service.world.documents})
    sh.known_documents.update(root.datasets.known_documents)
    try:
        root.search_spaces.create(
            name=DEMO_SEARCH_SPACE_NAME,
            description="Search space of the simulated legal-RAG demo.",
            application_id=DEMO_APPLICATION_ID,
            definition=demo_search_space().model_dump(mode="json"), note="seeded")
    except ConflictError:
        pass  # already seeded
    sh.views[BUILTIN_TENANT] = root
    return root
