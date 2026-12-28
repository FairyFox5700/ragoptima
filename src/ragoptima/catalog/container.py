"""Wires the catalog services together (one place, reused by the API and tests)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ragoptima.adapters.registry import BuildContext, ExtensionFactory
from ragoptima.catalog.applications import DEMO_APPLICATION_ID, ConnectorService
from ragoptima.catalog.baselines import BaselineService
from ragoptima.catalog.configurations import ConfigurationService
from ragoptima.catalog.datasets import DatasetService
from ragoptima.catalog.errors import ConflictError
from ragoptima.catalog.parameters import ParameterService
from ragoptima.catalog.search_spaces import SearchSpaceService
from ragoptima.connectors.secrets import EnvSecretResolver, SecretResolver
from ragoptima.connectors.ssrf import EgressPolicy, Resolver
from ragoptima.demo import demo_search_space
from ragoptima.persistence.catalog_repo import CatalogRepository
from ragoptima.service import OptimizationService

DEMO_SEARCH_SPACE_NAME = "demo-legal-rag"


@dataclass
class Catalog:
    repo: CatalogRepository
    params: ParameterService
    connectors: ConnectorService
    configurations: ConfigurationService
    search_spaces: SearchSpaceService
    datasets: DatasetService
    baselines: BaselineService


def build_catalog(
    service: OptimizationService,
    *,
    policy: EgressPolicy | None = None,
    secrets: SecretResolver | None = None,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
    extension_factories: dict[str, ExtensionFactory] | None = None,
) -> Catalog:
    repo = CatalogRepository(service.repo.db)
    params = ParameterService(repo, service.registry)
    ctx = BuildContext(world=service.world, policy=policy or EgressPolicy(),
                       secrets=secrets or EnvSecretResolver(), resolver=resolver,
                       transport=transport, base_registry=service.registry,
                       extension_factories=dict(extension_factories or {}))
    connectors = ConnectorService(repo, params, ctx)
    connectors.ensure_demo()
    datasets = DatasetService(service.repo, repo)
    datasets.ensure_demo(service.world.dataset, {d.doc_id for d in service.world.documents})
    cat = Catalog(
        repo=repo, params=params, connectors=connectors,
        configurations=ConfigurationService(service.repo, repo, params, connectors),
        search_spaces=SearchSpaceService(repo, params, connectors), datasets=datasets,
        baselines=BaselineService(service.repo, repo, connectors, datasets, params,
                                  pricing=service.pricing))
    try:
        cat.search_spaces.create(
            name=DEMO_SEARCH_SPACE_NAME, description="Search space of the simulated legal-RAG demo.",
            application_id=DEMO_APPLICATION_ID, definition=demo_search_space().model_dump(mode="json"),
            note="seeded")
    except ConflictError:
        pass  # already seeded
    return cat
