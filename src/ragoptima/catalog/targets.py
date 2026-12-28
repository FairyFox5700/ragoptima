"""Resolve the explicit ids of a study request into a ready-to-run target.

Everything here goes through the caller's *tenant view* of the catalog (:class:`Catalog`), so a
study can only use applications, datasets and search spaces its own tenant may read (the built-in
demo records included). Resolution is where a study is refused before any spend:

* unknown / foreign ids -> 404 (existence is never disclosed across tenants);
* the connector is built through the secure adapter path (egress policy, secret references
  resolved for the same tenant), connected, and its *discovered* capabilities are read;
* a saved search space linked to a different application is refused;
* the dataset version must exist (versions are immutable, so the study is reproducible).

The built-in demo is the default for every part left out of the selection.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from ragoptima.adapters.base import AdapterError
from ragoptima.catalog.applications import DEMO_APPLICATION_ID
from ragoptima.catalog.container import Catalog
from ragoptima.catalog.datasets import DEMO_DATASET_ID
from ragoptima.catalog.errors import NotFoundError, ValidationFailedError
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.service import OptimizationService
from ragoptima.targets import StudyTarget, TargetSelection


def _load_space(cat: Catalog, selection: TargetSelection,
                app_id: str) -> tuple[SearchSpace, dict[str, Any]] | None:
    if not selection.search_space_id:
        return None
    row = cat.search_spaces.get(selection.search_space_id, selection.search_space_version,
                                analyze=False)
    linked = row.get("application_id")
    if linked is not None and linked != app_id:
        raise ValidationFailedError(
            f"search space {selection.search_space_id!r} belongs to application {linked!r}, "
            f"not {app_id!r}; use a search space for this application",
            code="search_space_application_mismatch")
    return SearchSpace.model_validate(row["definition"]), row


def pin_selection(cat: Catalog, selection: TargetSelection
                  ) -> tuple[TargetSelection, SearchSpace | None]:
    """Check (without any network call) that every id is visible to the tenant and pin the
    dataset / search-space *versions*, so a queued job is reproducible even if the records are
    edited before it runs. Returns the pinned selection and the saved search space (if any)."""
    app_id = selection.application_id or DEMO_APPLICATION_ID
    cat.connectors.get(app_id)
    dataset = cat.datasets.load_version(selection.dataset_id or DEMO_DATASET_ID,
                                        selection.dataset_version)
    loaded = _load_space(cat, selection, app_id)
    pinned = selection.model_copy(update={
        "dataset_version": dataset.version if selection.dataset_id else None,
        "search_space_version": loaded[1]["version"] if loaded else None})
    return pinned, (loaded[0] if loaded else None)


def resolve_target(cat: Catalog, selection: TargetSelection) -> StudyTarget:
    app_id = selection.application_id or DEMO_APPLICATION_ID
    app = cat.connectors.get(app_id)  # NotFoundError for unknown / other tenants' applications
    dataset_id = selection.dataset_id or DEMO_DATASET_ID
    dataset = cat.datasets.load_version(dataset_id, selection.dataset_version)
    loaded = _load_space(cat, selection, app_id)
    space = loaded[0] if loaded else None
    space_row = loaded[1] if loaded else None

    adapter = cat.connectors.build_adapter(app_id)  # secure adapter path; may raise AdapterError
    try:
        adapter.connect()  # egress check, credentials, capability discovery
        health = adapter.health_check()
        if not health.healthy:
            raise AdapterError(f"application health check failed: {health.detail}")
    except Exception:
        closer = getattr(adapter, "close", None)
        if callable(closer):
            closer()
        raise
    reg = getattr(adapter, "registry", None)
    registry = reg if isinstance(reg, ConfigurationRegistry) else cat.params.registry()
    adapter.reset_configuration()
    return StudyTarget(
        application_id=app_id, application_type=app["type"], application_hash=app["spec_hash"],
        adapter=adapter, registry=registry, dataset=dataset, dataset_id=dataset_id,
        dataset_version=dataset.version,
        base_config=dict(adapter.get_configuration()), search_space=space,
        search_space_id=space_row["id"] if space_row else None,
        search_space_version=space_row["version"] if space_row else None,
        search_space_hash=space_row["content_hash"] if space_row else None)


def service_for_selection(cat: Catalog, base: OptimizationService,
                          selection: TargetSelection | None) -> OptimizationService:
    """``base`` itself for the demo default, else a service bound to the resolved target."""
    if selection is None or selection.is_empty():
        return base
    return base.for_target(resolve_target(cat, selection))


class CatalogTargetResolver:
    """Callable used by the job executor: ``(tenant, default service, selection) -> service``.

    ``catalog`` is evaluated lazily so a worker process builds its catalog on first use."""

    def __init__(self, catalog: Callable[[], Catalog]) -> None:
        self._catalog = catalog

    def __call__(self, tenant_id: str, base: OptimizationService,
                 selection: TargetSelection) -> OptimizationService:
        return service_for_selection(self._catalog().for_tenant(tenant_id), base, selection)


class LazyCatalog:
    """Builds the root catalog once, on first use (worker processes, which have no API app)."""

    def __init__(self, build: Callable[[], Catalog]) -> None:
        self._build = build
        self._catalog: Catalog | None = None
        self._lock = threading.Lock()

    def __call__(self) -> Catalog:
        with self._lock:
            if self._catalog is None:
                self._catalog = self._build()
            return self._catalog


__all__ = ["CatalogTargetResolver", "LazyCatalog", "NotFoundError", "pin_selection", "resolve_target", "service_for_selection"]
