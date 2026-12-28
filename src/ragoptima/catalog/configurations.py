"""Configuration snapshots service: validation (dependency / re-index / capability aware),
versioned snapshots, diff and JSON/YAML import/export."""

from __future__ import annotations

from typing import Any, Literal

from ragoptima.adapters.base import Capabilities
from ragoptima.analytics.comparison import config_diff
from ragoptima.catalog.applications import ConnectorService
from ragoptima.catalog.errors import NotFoundError, ValidationFailedError
from ragoptima.catalog.pagination import PageParams, page_of
from ragoptima.catalog.parameters import ParameterService
from ragoptima.config.io import DocumentFormatError, import_configuration_values
from ragoptima.config.snapshot import ConfigSnapshot
from ragoptima.config.validation import ConfigValidationReport, validate_configuration
from ragoptima.persistence.catalog_repo import CatalogRepository, InvalidSortError
from ragoptima.persistence.repository import Repository


class ConfigurationService:
    def __init__(self, repo: Repository, catalog: CatalogRepository, params: ParameterService,
                 connectors: ConnectorService) -> None:
        self.repo = repo
        self.catalog = catalog
        self.params = params
        self.connectors = connectors

    # ------------------------------------------------------------------ validation
    def capabilities_for(self, application_id: str | None) -> Capabilities | None:
        if application_id is None:
            return None
        data = self.connectors.capabilities(application_id)
        return Capabilities.model_validate(data["capabilities"])

    def _baseline(self, baseline: dict[str, Any] | None, baseline_config_id: str | None) -> dict[str, Any] | None:
        if baseline_config_id:
            try:
                return dict(self._visible_snapshot(baseline_config_id).values)
            except KeyError:
                raise NotFoundError(f"baseline configuration {baseline_config_id!r} not found") from None
        return baseline

    def _visible_snapshot(self, config_id: str) -> ConfigSnapshot:
        """Snapshot by id, but only when the bound tenant owns it (``KeyError`` otherwise)."""
        if not self.catalog.configuration_visible(config_id):
            raise KeyError(config_id)
        return self.repo.get_snapshot(config_id)

    def validate(self, values: dict[str, Any], *, application_id: str | None = None,
                 baseline: dict[str, Any] | None = None,
                 baseline_config_id: str | None = None) -> ConfigValidationReport:
        caps = self.capabilities_for(application_id)
        scope = self.connectors.registry_for(application_id) if application_id else None
        return validate_configuration(self.params.registry(), values, caps,
                                      self._baseline(baseline, baseline_config_id), scope=scope)

    # ------------------------------------------------------------------ snapshots
    def _view(self, snap: ConfigSnapshot) -> dict[str, Any]:
        meta = self.catalog.get_configuration_meta(snap.config_id)
        return {"config_id": snap.config_id, "version": snap.version, "hash": snap.hash,
                "parent_id": snap.parent_id, "description": snap.description,
                "values": dict(snap.values), "created_at": snap.created_at.isoformat(), **meta}

    def create(self, values: dict[str, Any], *, name: str | None = None, description: str = "",
               application_id: str | None = None, tags: list[str] | None = None,
               parent_id: str | None = None) -> dict[str, Any]:
        report = self.validate(values, application_id=application_id)
        if not report.valid:
            raise ValidationFailedError("invalid configuration: " + "; ".join(report.errors),
                                        code="invalid_configuration",
                                        details={"report": report.model_dump()})
        parent: ConfigSnapshot | None = None
        if parent_id:
            try:
                parent = self._visible_snapshot(parent_id)
            except KeyError:
                raise NotFoundError(f"parent configuration {parent_id!r} not found") from None
        scope = self.connectors.registry_for(application_id)
        snap = ConfigSnapshot.create(scope, values, description=description, parent=parent)
        self.repo.save_snapshot(snap)
        self.catalog.add_configuration_meta(snap.config_id, name=name, application_id=application_id,
                                            tags=sorted(set(tags or [])))
        out = self._view(snap)
        out["warnings"] = report.warnings
        out["requires_reindex_vs_parent"] = False
        if parent is not None:
            out["requires_reindex_vs_parent"] = scope.requires_reindex(dict(parent.values),
                                                                         dict(snap.values))
        return out

    def derive(self, config_id: str, overrides: dict[str, Any], *, name: str | None = None,
               description: str = "", tags: list[str] | None = None) -> dict[str, Any]:
        parent = self.get_snapshot(config_id)
        meta = self.catalog.get_configuration_meta(config_id)
        return self.create({**parent.values, **overrides}, name=name, description=description,
                           application_id=meta["application_id"], tags=tags or meta["tags"],
                           parent_id=config_id)

    def get_snapshot(self, config_id: str) -> ConfigSnapshot:
        try:
            return self._visible_snapshot(config_id)
        except KeyError:
            raise NotFoundError(f"configuration {config_id!r} not found") from None

    def get(self, config_id: str) -> dict[str, Any]:
        return self._view(self.get_snapshot(config_id))

    def list_page(self, params: PageParams, *, application_id: str | None = None, name: str | None = None,
             config_hash: str | None = None, parent_id: str | None = None,
             tag: str | None = None) -> dict[str, Any]:
        try:
            items, total = self.catalog.list_configurations(
                application_id=application_id, name=name, config_hash=config_hash,
                parent_id=parent_id, tag=tag, sort=params.sort or "created_at",
                desc=(params.order == "desc") if params.sort else True,
                limit=params.limit, offset=params.offset)
        except InvalidSortError as e:
            raise ValidationFailedError(str(e), code="invalid_sort",
                                        details={"allowed": e.allowed}) from None
        return page_of(items, total, params, params.sort or "created_at")

    def update_meta(self, config_id: str, *, name: str | None, tags: list[str] | None) -> dict[str, Any]:
        self.get_snapshot(config_id)
        cur = self.catalog.get_configuration_meta(config_id)
        try:
            self.catalog.set_configuration_meta(
                config_id, name=name if name is not None else cur["name"],
                application_id=cur["application_id"],
                tags=sorted(set(tags)) if tags is not None else cur["tags"])
        except KeyError:
            raise NotFoundError(f"configuration {config_id!r} not found") from None
        return self.get(config_id)

    def history(self, config_id: str) -> list[dict[str, Any]]:
        self.get_snapshot(config_id)
        return [self._view(s) for s in self.repo.snapshot_history(config_id)
                if self.catalog.configuration_visible(s.config_id)]

    def diff(self, a_id: str, b_id: str) -> dict[str, Any]:
        a, b = self.get_snapshot(a_id), self.get_snapshot(b_id)
        reg = self.params.registry()
        return {"from": a_id, "to": b_id, "changes": config_diff(a.values, b.values),
                "requires_reindex": reg.requires_reindex(dict(a.values), dict(b.values)),
                "same_hash": a.hash == b.hash}

    # ------------------------------------------------------------------ import / export
    def export(self, config_id: str, fmt: Literal["json", "yaml"]) -> str:
        self.get_snapshot(config_id)
        return self.repo.export_snapshot(config_id, fmt)

    def import_(self, text: str, fmt: Literal["json", "yaml", "auto"] = "auto", *,
                name: str | None = None, application_id: str | None = None,
                tags: list[str] | None = None, description: str = "imported") -> dict[str, Any]:
        try:
            values = import_configuration_values(text, fmt)
        except DocumentFormatError as e:
            raise ValidationFailedError(str(e), code="invalid_document") from None
        return self.create(values, name=name, description=description,
                           application_id=application_id, tags=tags)
