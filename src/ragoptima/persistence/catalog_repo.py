"""Repository for the catalog domains. Returns plain dicts (JSON-ready), raises ``KeyError`` for
missing rows, :class:`DuplicateNameError` for unique-name collisions and :class:`InvalidSortError`
for non-whitelisted sort keys.

Tenancy: a repository is bound to one tenant (``CatalogRepository(db, tenant_id)`` or
:meth:`for_tenant`). Every read is restricted to the tenant's own rows plus the read-only rows of
the reserved ``_builtin`` tenant (the simulated demo); every write only touches the tenant's own
rows. A row of another tenant is indistinguishable from a missing row (``KeyError`` -> 404), so
existence is never disclosed. Content tables shared by hash (``dataset_versions``) and the
immutable ``config_snapshots`` are only reachable through an owned catalog row."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Select, delete, event, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ragoptima.persistence.catalog_models import (
    BUILTIN_TENANT,
    ApplicationRow,
    AuditEventRow,
    ConfigurationMetaRow,
    CustomConstraintRow,
    CustomParameterRow,
    DatasetRow,
    DatasetVersionLinkRow,
    EvaluationMetaRow,
    SearchSpaceRow,
    SearchSpaceVersionRow,
)
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import (
    ConfigSnapshotRow,
    EvaluationRow,
    StudyRow,
    TrialRow,
)
from ragoptima.persistence.platform_models import DEFAULT_TENANT, ResourceOwnerRow
from ragoptima.persistence.repository import ImmutableRecordError


class DuplicateNameError(ValueError):
    """A unique name is already taken."""


class InvalidSortError(ValueError):
    def __init__(self, key: str, allowed: Sequence[str]) -> None:
        super().__init__(f"cannot sort by {key!r}; choose from {sorted(allowed)}")
        self.allowed = sorted(allowed)


def _no_update(_m: Any, _c: Any, target: Any) -> None:
    raise ImmutableRecordError(f"{type(target).__name__} rows are immutable")


for _model in (SearchSpaceVersionRow, DatasetVersionLinkRow, AuditEventRow):
    event.listen(_model, "before_update", _no_update)
event.listen(AuditEventRow, "before_delete", _no_update)  # versions may only go with their parent


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _sorted(q: Select[Any], cols: Mapping[str, Any], sort: str, desc: bool, tiebreak: Any) -> Select[Any]:
    if sort not in cols:
        raise InvalidSortError(sort, list(cols))
    col = cols[sort]
    return q.order_by(col.desc() if desc else col.asc(), tiebreak)


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class CatalogRepository:
    def __init__(self, db: Database, tenant_id: str = DEFAULT_TENANT) -> None:
        self.db = db
        self.tenant_id = tenant_id

    def for_tenant(self, tenant_id: str) -> CatalogRepository:
        return CatalogRepository(self.db, tenant_id)

    # --- tenancy helpers
    def _readable(self, col: Any) -> Any:
        """SQL condition: rows the tenant may read (own + built-in)."""
        return col.in_((self.tenant_id, BUILTIN_TENANT))

    def _can_read(self, row_tenant: str) -> bool:
        return row_tenant in (self.tenant_id, BUILTIN_TENANT)

    def _study_tenant(self, ses: Session, study_id: str) -> str:
        row = ses.get(ResourceOwnerRow, ("study", study_id))
        return row.tenant_id if row else DEFAULT_TENANT

    def _evaluation_tenant(self, ses: Session, evaluation_id: str) -> str | None:
        """Owner of an evaluation (same rules as ``security.tenancy.TenantGuard``)."""
        direct = ses.get(ResourceOwnerRow, ("evaluation", evaluation_id))
        if direct is not None:
            return direct.tenant_id
        ev = ses.get(EvaluationRow, evaluation_id)
        if ev is None:
            return None
        return DEFAULT_TENANT if ev.study_id is None else self._study_tenant(ses, ev.study_id)

    def evaluation_tenant(self, evaluation_id: str) -> str | None:
        with self.db.session() as ses:
            return self._evaluation_tenant(ses, evaluation_id)

    def owned_evaluations(self, evals: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """The evaluations (dicts with ``id`` / ``study_id``) that the bound tenant owns."""
        with self.db.session() as ses:
            direct = {rid: t for rid, t in ses.execute(select(
                ResourceOwnerRow.resource_id, ResourceOwnerRow.tenant_id).where(
                ResourceOwnerRow.resource_type == "evaluation"))}
            studies = {rid: t for rid, t in ses.execute(select(
                ResourceOwnerRow.resource_id, ResourceOwnerRow.tenant_id).where(
                ResourceOwnerRow.resource_type == "study"))}
        out = []
        for e in evals:
            owner = direct.get(e["id"]) or (
                studies.get(e["study_id"], DEFAULT_TENANT) if e.get("study_id") else DEFAULT_TENANT)
            if owner == self.tenant_id:
                out.append(dict(e))
        return out

    def claim_evaluation(self, evaluation_id: str) -> None:
        """Record the bound tenant as owner of a freshly created evaluation."""
        with self.db.session() as ses:
            if ses.get(ResourceOwnerRow, ("evaluation", evaluation_id)) is None:
                ses.add(ResourceOwnerRow(resource_type="evaluation", resource_id=evaluation_id,
                                         tenant_id=self.tenant_id))

    def _config_tenant(self, ses: Session, config_id: str) -> str | None:
        """Owner of a configuration snapshot: its catalog metadata row, else the study or
        evaluation it was created for, else the ``default`` tenant (legacy orphan)."""
        if ses.get(ConfigSnapshotRow, config_id) is None:
            return None
        meta = ses.get(ConfigurationMetaRow, config_id)
        if meta is not None:
            return meta.tenant_id
        study_id = (ses.scalar(select(StudyRow.id).where(StudyRow.baseline_config_id == config_id)
                               .limit(1))
                    or ses.scalar(select(TrialRow.study_id).where(TrialRow.config_id == config_id)
                                  .limit(1))
                    or ses.scalar(select(EvaluationRow.study_id).where(
                        EvaluationRow.config_id == config_id,
                        EvaluationRow.study_id.is_not(None)).limit(1)))
        if study_id is not None:
            return self._study_tenant(ses, study_id)
        for eid in ses.scalars(select(EvaluationRow.id).where(
                EvaluationRow.config_id == config_id).limit(5)):
            owner = self._evaluation_tenant(ses, eid)
            if owner is not None:
                return owner
        return DEFAULT_TENANT

    def configuration_visible(self, config_id: str) -> bool:
        with self.db.session() as ses:
            owner = self._config_tenant(ses, config_id)
            return owner is not None and self._can_read(owner)

    def owned_configuration_ids(self, ses: Session) -> set[str]:
        """Every snapshot id the bound tenant owns (used for usage scans)."""
        owner: dict[str, str] = {}
        study_owner = {rid: t for rid, t in ses.execute(select(
            ResourceOwnerRow.resource_id, ResourceOwnerRow.tenant_id).where(
            ResourceOwnerRow.resource_type == "study"))}
        eval_owner = {rid: t for rid, t in ses.execute(select(
            ResourceOwnerRow.resource_id, ResourceOwnerRow.tenant_id).where(
            ResourceOwnerRow.resource_type == "evaluation"))}
        for cid in ses.scalars(select(ConfigSnapshotRow.config_id)):
            owner[cid] = DEFAULT_TENANT
        for sid, cid in ses.execute(select(StudyRow.id, StudyRow.baseline_config_id)):
            owner[cid] = study_owner.get(sid, DEFAULT_TENANT)
        for tr_study, tr_cid in ses.execute(select(TrialRow.study_id, TrialRow.config_id).where(
                TrialRow.config_id.is_not(None))):
            owner[str(tr_cid)] = study_owner.get(tr_study, DEFAULT_TENANT)
        for eid, ev_study, ev_cid in ses.execute(select(
                EvaluationRow.id, EvaluationRow.study_id, EvaluationRow.config_id)):
            owner[ev_cid] = (study_owner.get(ev_study, DEFAULT_TENANT) if ev_study
                             else eval_owner.get(eid, DEFAULT_TENANT))
        for cid, t in ses.execute(select(ConfigurationMetaRow.config_id,
                                         ConfigurationMetaRow.tenant_id)):
            owner[cid] = t
        return {cid for cid, t in owner.items() if t == self.tenant_id}

    def _count(self, ses: Session, q: Select[Any]) -> int:
        return int(ses.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0)

    # ------------------------------------------------------------------ applications
    @staticmethod
    def _app(r: ApplicationRow) -> dict[str, Any]:
        return {"id": r.id, "tenant_id": r.tenant_id, "name": r.name, "type": r.type,
                "description": r.description, "spec": r.spec_json, "spec_hash": r.spec_hash, "version": r.version,
                "builtin": r.builtin, "last_test": r.last_test_json,
                "last_test_at": _iso(r.last_test_at), "created_at": _iso(r.created_at),
                "updated_at": _iso(r.updated_at)}

    def create_application(self, *, name: str, type: str, description: str, spec: dict[str, Any],
                           spec_hash: str, builtin: bool = False,
                           app_id: str | None = None) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                row = ApplicationRow(id=app_id or str(uuid.uuid4()), tenant_id=self.tenant_id,
                                     name=name, type=type, description=description,
                                     spec_json=spec, spec_hash=spec_hash, builtin=builtin)
                ses.add(row)
                ses.flush()
                return self._app(row)
        except IntegrityError:
            raise DuplicateNameError(f"an application named {name!r} already exists") from None

    def _app_row(self, ses: Session, app_id: str, *, write: bool = False) -> ApplicationRow:
        r = ses.get(ApplicationRow, app_id)
        ok = r is not None and (r.tenant_id == self.tenant_id if write
                                else self._can_read(r.tenant_id))
        if r is None or not ok:
            raise KeyError(app_id)
        return r

    def get_application(self, app_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            return self._app(self._app_row(ses, app_id))

    def list_applications(self, *, type: str | None = None, q: str | None = None,
                          builtin: bool | None = None, sort: str = "name", desc: bool = False,
                          limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        cols = {"name": ApplicationRow.name, "type": ApplicationRow.type,
                "created_at": ApplicationRow.created_at, "updated_at": ApplicationRow.updated_at}
        stmt = select(ApplicationRow).where(self._readable(ApplicationRow.tenant_id))
        if type:
            stmt = stmt.where(ApplicationRow.type == type)
        if builtin is not None:
            stmt = stmt.where(ApplicationRow.builtin == builtin)
        if q:
            stmt = stmt.where(or_(ApplicationRow.name.ilike(_like(q), escape="\\"),
                                  ApplicationRow.description.ilike(_like(q), escape="\\")))
        stmt = _sorted(stmt, cols, sort, desc, ApplicationRow.id)
        with self.db.session() as ses:
            total = self._count(ses, stmt)
            return [self._app(r) for r in ses.scalars(stmt.limit(limit).offset(offset))], total

    def update_application(self, app_id: str, *, name: str | None = None,
                           description: str | None = None, spec: dict[str, Any] | None = None,
                           spec_hash: str | None = None) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                r = self._app_row(ses, app_id, write=True)
                if name is not None:
                    r.name = name
                if description is not None:
                    r.description = description
                if spec is not None and spec_hash != r.spec_hash:
                    r.spec_json, r.spec_hash = spec, spec_hash or ""
                    r.version += 1
                    r.last_test_json, r.last_test_at = None, None  # stale after a change
                ses.flush()
                return self._app(r)
        except IntegrityError:
            raise DuplicateNameError(f"an application named {name!r} already exists") from None

    def save_test_result(self, app_id: str, result: dict[str, Any]) -> None:
        with self.db.session() as ses:
            r = self._app_row(ses, app_id, write=True)
            r.last_test_json, r.last_test_at = result, datetime.now(UTC)

    def delete_application(self, app_id: str) -> None:
        with self.db.session() as ses:
            ses.delete(self._app_row(ses, app_id, write=True))

    def application_references(self, app_id: str) -> dict[str, int]:
        with self.db.session() as ses:
            spaces = ses.scalar(select(func.count()).select_from(SearchSpaceRow).where(
                SearchSpaceRow.application_id == app_id,
                SearchSpaceRow.tenant_id == self.tenant_id)) or 0
            configs = ses.scalar(select(func.count()).select_from(ConfigurationMetaRow).where(
                ConfigurationMetaRow.application_id == app_id,
                ConfigurationMetaRow.tenant_id == self.tenant_id)) or 0
        return {"search_spaces": int(spaces), "configurations": int(configs)}

    # ------------------------------------------------------------------ custom parameters
    @staticmethod
    def _param(r: CustomParameterRow) -> dict[str, Any]:
        return {**r.definition_json, "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at)}

    def create_custom_parameter(self, param_id: str, definition: dict[str, Any]) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                row = CustomParameterRow(tenant_id=self.tenant_id, id=param_id,
                                         definition_json=definition)
                ses.add(row)
                ses.flush()
                return self._param(row)
        except IntegrityError:
            raise DuplicateNameError(f"parameter {param_id!r} already exists") from None

    def get_custom_parameter(self, param_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            r = ses.get(CustomParameterRow, (self.tenant_id, param_id))
            if r is None:
                raise KeyError(param_id)
            return self._param(r)

    def list_custom_parameter_definitions(self) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            return [dict(r.definition_json) for r in
                    ses.scalars(select(CustomParameterRow).where(
                        CustomParameterRow.tenant_id == self.tenant_id).order_by(
                        CustomParameterRow.created_at, CustomParameterRow.id))]

    def update_custom_parameter(self, param_id: str, definition: dict[str, Any]) -> dict[str, Any]:
        with self.db.session() as ses:
            r = ses.get(CustomParameterRow, (self.tenant_id, param_id))
            if r is None:
                raise KeyError(param_id)
            r.definition_json = definition
            ses.flush()
            return self._param(r)

    def delete_custom_parameter(self, param_id: str) -> None:
        with self.db.session() as ses:
            r = ses.get(CustomParameterRow, (self.tenant_id, param_id))
            if r is None:
                raise KeyError(param_id)
            ses.delete(r)

    def parameter_usage(self, param_id: str, default: Any = None) -> dict[str, list[str]]:
        """Where a parameter id is referenced (snapshots, search spaces, applications).

        Snapshots are normalized (every registry parameter is present), so a snapshot only counts
        as *using* the parameter when it holds a value different from ``default``."""
        used: dict[str, list[str]] = {"configurations": [], "search_spaces": [], "applications": []}
        with self.db.session() as ses:
            owned = self.owned_configuration_ids(ses)
            for cid, values in ses.execute(select(ConfigSnapshotRow.config_id,
                                                  ConfigSnapshotRow.values_json)):
                if cid in owned and param_id in values and values[param_id] != default:
                    used["configurations"].append(cid)
            for sid, d in ses.execute(
                    select(SearchSpaceVersionRow.search_space_id,
                           SearchSpaceVersionRow.definition_json)
                    .join(SearchSpaceRow, SearchSpaceRow.id == SearchSpaceVersionRow.search_space_id)
                    .where(SearchSpaceRow.tenant_id == self.tenant_id)):
                if param_id in (d.get("parameters") or {}) and sid not in used["search_spaces"]:
                    used["search_spaces"].append(sid)
            for aid, spec in ses.execute(select(ApplicationRow.id, ApplicationRow.spec_json).where(
                    ApplicationRow.tenant_id == self.tenant_id)):
                if param_id in (spec.get("parameters") or {}) or any(
                        isinstance(p, dict) and p.get("id") == param_id
                        for p in spec.get("custom_parameters") or []):
                    used["applications"].append(aid)
        return {k: v for k, v in used.items() if v}

    # ------------------------------------------------------------------ configurations
    def add_configuration_meta(self, config_id: str, *, name: str | None,
                               application_id: str | None, tags: list[str]) -> None:
        """Claim a snapshot that was *just created* for the bound tenant."""
        with self.db.session() as ses:
            if ses.get(ConfigSnapshotRow, config_id) is None:
                raise KeyError(config_id)
            if ses.get(ConfigurationMetaRow, config_id) is not None:
                raise KeyError(config_id)  # already owned: never re-claim
            ses.add(ConfigurationMetaRow(config_id=config_id, tenant_id=self.tenant_id, name=name,
                                         application_id=application_id, tags_json=tags))

    def set_configuration_meta(self, config_id: str, *, name: str | None,
                               application_id: str | None, tags: list[str]) -> None:
        """Update the labels of a snapshot the bound tenant owns (``KeyError`` otherwise)."""
        with self.db.session() as ses:
            owner = self._config_tenant(ses, config_id)
            if owner != self.tenant_id:
                raise KeyError(config_id)
            row = ses.get(ConfigurationMetaRow, config_id)
            if row is None:  # an owned snapshot without labels yet (e.g. a study's winner)
                ses.add(ConfigurationMetaRow(config_id=config_id, tenant_id=self.tenant_id,
                                             name=name, application_id=application_id,
                                             tags_json=tags))
            else:
                row.name, row.application_id, row.tags_json = name, application_id, tags

    def get_configuration_meta(self, config_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            r = ses.get(ConfigurationMetaRow, config_id)
            if r is not None and not self._can_read(r.tenant_id):
                raise KeyError(config_id)
            return ({"name": r.name, "application_id": r.application_id, "tags": list(r.tags_json)}
                    if r else {"name": None, "application_id": None, "tags": []})

    def list_configurations(self, *, application_id: str | None = None, name: str | None = None,
                            config_hash: str | None = None, parent_id: str | None = None,
                            tag: str | None = None, sort: str = "created_at", desc: bool = True,
                            limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        cols = {"created_at": ConfigSnapshotRow.created_at, "version": ConfigSnapshotRow.version,
                "name": ConfigurationMetaRow.name}
        # only snapshots registered through the catalog (configuration API, baselines) of this
        # tenant are listed; a study's internal trial snapshots are reachable by id only.
        stmt = cast("Select[Any]", select(ConfigSnapshotRow, ConfigurationMetaRow).join(
            ConfigurationMetaRow, ConfigurationMetaRow.config_id == ConfigSnapshotRow.config_id)
            .where(ConfigurationMetaRow.tenant_id == self.tenant_id))
        if application_id:
            stmt = stmt.where(ConfigurationMetaRow.application_id == application_id)
        if name:
            stmt = stmt.where(ConfigurationMetaRow.name.ilike(_like(name), escape="\\"))
        if config_hash:
            stmt = stmt.where(ConfigSnapshotRow.hash == config_hash)
        if parent_id:
            stmt = stmt.where(ConfigSnapshotRow.parent_id == parent_id)
        stmt = _sorted(stmt, cols, sort, desc, ConfigSnapshotRow.config_id)
        with self.db.session() as ses:
            rows = ses.execute(stmt).all()
            out: list[dict[str, Any]] = []
            for snap, meta in rows:
                tags = list(meta.tags_json) if meta else []
                if tag and tag not in tags:
                    continue
                out.append({
                    "config_id": snap.config_id, "version": snap.version, "hash": snap.hash,
                    "parent_id": snap.parent_id, "description": snap.description,
                    "values": snap.values_json, "created_at": _iso(snap.created_at),
                    "name": meta.name if meta else None,
                    "application_id": meta.application_id if meta else None, "tags": tags})
            return out[offset:offset + limit], len(out)

    # ------------------------------------------------------------------ search spaces
    def _space(self, ses: Session, r: SearchSpaceRow, version: int | None = None) -> dict[str, Any]:
        v = ses.scalar(select(SearchSpaceVersionRow).where(
            SearchSpaceVersionRow.search_space_id == r.id,
            SearchSpaceVersionRow.version == (version or r.current_version)))
        if v is None:
            raise KeyError(f"{r.id}@{version}")
        return {"id": r.id, "tenant_id": r.tenant_id, "builtin": r.tenant_id == BUILTIN_TENANT,
                "name": r.name, "description": r.description,
                "application_id": r.application_id, "current_version": r.current_version,
                "version": v.version, "definition": v.definition_json,
                "content_hash": v.content_hash, "note": v.note,
                "version_created_at": _iso(v.created_at), "created_at": _iso(r.created_at),
                "updated_at": _iso(r.updated_at)}

    def create_search_space(self, *, name: str, description: str, application_id: str | None,
                            definition: dict[str, Any], content_hash: str,
                            note: str = "") -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                row = SearchSpaceRow(tenant_id=self.tenant_id, name=name, description=description,
                                     application_id=application_id, current_version=1)
                ses.add(row)
                ses.flush()
                ses.add(SearchSpaceVersionRow(search_space_id=row.id, version=1,
                                              definition_json=definition,
                                              content_hash=content_hash, note=note))
                ses.flush()
                return self._space(ses, row)
        except IntegrityError:
            raise DuplicateNameError(f"a search space named {name!r} already exists") from None

    def _space_row(self, ses: Session, space_id: str, *, write: bool = False) -> SearchSpaceRow:
        r = ses.get(SearchSpaceRow, space_id)
        if r is None or not (r.tenant_id == self.tenant_id if write
                             else self._can_read(r.tenant_id)):
            raise KeyError(space_id)
        return r

    def get_search_space(self, space_id: str, version: int | None = None) -> dict[str, Any]:
        with self.db.session() as ses:
            return self._space(ses, self._space_row(ses, space_id), version)

    def list_search_space_versions(self, space_id: str) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            self._space_row(ses, space_id)
            return [{"version": v.version, "content_hash": v.content_hash, "note": v.note,
                     "created_at": _iso(v.created_at)} for v in ses.scalars(
                select(SearchSpaceVersionRow).where(SearchSpaceVersionRow.search_space_id == space_id)
                .order_by(SearchSpaceVersionRow.version))]

    def add_search_space_version(self, space_id: str, *, definition: dict[str, Any],
                                 content_hash: str, note: str = "") -> dict[str, Any]:
        with self.db.session() as ses:
            r = self._space_row(ses, space_id, write=True)
            r.current_version += 1
            ses.add(SearchSpaceVersionRow(search_space_id=r.id, version=r.current_version,
                                          definition_json=definition, content_hash=content_hash,
                                          note=note))
            ses.flush()
            return self._space(ses, r)

    def update_search_space_meta(self, space_id: str, *, name: str | None = None,
                                 description: str | None = None,
                                 application_id: str | None = None,
                                 clear_application: bool = False) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                r = self._space_row(ses, space_id, write=True)
                if name is not None:
                    r.name = name
                if description is not None:
                    r.description = description
                if application_id is not None:
                    r.application_id = application_id
                if clear_application:
                    r.application_id = None
                ses.flush()
                return self._space(ses, r)
        except IntegrityError:
            raise DuplicateNameError(f"a search space named {name!r} already exists") from None

    def list_search_spaces(self, *, q: str | None = None, application_id: str | None = None,
                           sort: str = "updated_at", desc: bool = True, limit: int = 50,
                           offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        cols = {"name": SearchSpaceRow.name, "created_at": SearchSpaceRow.created_at,
                "updated_at": SearchSpaceRow.updated_at,
                "current_version": SearchSpaceRow.current_version}
        stmt = select(SearchSpaceRow).where(self._readable(SearchSpaceRow.tenant_id))
        if q:
            stmt = stmt.where(or_(SearchSpaceRow.name.ilike(_like(q), escape="\\"),
                                  SearchSpaceRow.description.ilike(_like(q), escape="\\")))
        if application_id:
            stmt = stmt.where(SearchSpaceRow.application_id == application_id)
        stmt = _sorted(stmt, cols, sort, desc, SearchSpaceRow.id)
        with self.db.session() as ses:
            total = self._count(ses, stmt)
            return [self._space(ses, r) for r in ses.scalars(stmt.limit(limit).offset(offset))], total

    def delete_search_space(self, space_id: str) -> None:
        with self.db.session() as ses:
            r = self._space_row(ses, space_id, write=True)
            ses.execute(delete(SearchSpaceVersionRow).where(
                SearchSpaceVersionRow.search_space_id == space_id))
            ses.delete(r)

    # ------------------------------------------------------------------ datasets
    def _dataset(self, ses: Session, r: DatasetRow) -> dict[str, Any]:
        link = ses.scalar(select(DatasetVersionLinkRow).where(
            DatasetVersionLinkRow.dataset_id == r.id,
            DatasetVersionLinkRow.version == r.current_version))
        n = ses.scalar(select(func.count()).select_from(DatasetVersionLinkRow).where(
            DatasetVersionLinkRow.dataset_id == r.id)) or 0
        return {"id": r.id, "tenant_id": r.tenant_id, "name": r.name,
                "description": r.description,
                "tags": list(r.tags_json), "current_version": r.current_version,
                "n_versions": int(n), "builtin": r.builtin,
                "content_hash": link.content_hash if link else None,
                "source_dataset_id": r.source_dataset_id, "source_version": r.source_version,
                "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at)}

    def create_dataset(self, *, name: str, description: str, tags: list[str], content_hash: str,
                       source: str, note: str = "", builtin: bool = False,
                       dataset_id: str | None = None, source_dataset_id: str | None = None,
                       source_version: int | None = None) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                row = DatasetRow(id=dataset_id or str(uuid.uuid4()), tenant_id=self.tenant_id,
                                 name=name,
                                 description=description, tags_json=tags, current_version=1,
                                 builtin=builtin, source_dataset_id=source_dataset_id,
                                 source_version=source_version)
                ses.add(row)
                ses.flush()
                ses.add(DatasetVersionLinkRow(dataset_id=row.id, version=1,
                                              content_hash=content_hash, note=note, source=source))
                ses.flush()
                return self._dataset(ses, row)
        except IntegrityError:
            raise DuplicateNameError(f"a dataset named {name!r} already exists") from None

    def _dataset_row(self, ses: Session, dataset_id: str, *, write: bool = False) -> DatasetRow:
        r = ses.get(DatasetRow, dataset_id)
        if r is None or not (r.tenant_id == self.tenant_id if write
                             else self._can_read(r.tenant_id)):
            raise KeyError(dataset_id)
        return r

    def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            return self._dataset(ses, self._dataset_row(ses, dataset_id))

    def list_datasets(self, *, q: str | None = None, tag: str | None = None,
                      builtin: bool | None = None, sort: str = "updated_at", desc: bool = True,
                      limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        cols = {"name": DatasetRow.name, "created_at": DatasetRow.created_at,
                "updated_at": DatasetRow.updated_at, "current_version": DatasetRow.current_version}
        stmt = select(DatasetRow).where(self._readable(DatasetRow.tenant_id))
        if q:
            stmt = stmt.where(or_(DatasetRow.name.ilike(_like(q), escape="\\"),
                                  DatasetRow.description.ilike(_like(q), escape="\\")))
        if builtin is not None:
            stmt = stmt.where(DatasetRow.builtin == builtin)
        stmt = _sorted(stmt, cols, sort, desc, DatasetRow.id)
        with self.db.session() as ses:
            rows = list(ses.scalars(stmt))
            if tag:
                rows = [r for r in rows if tag in (r.tags_json or [])]
            return [self._dataset(ses, r) for r in rows[offset:offset + limit]], len(rows)

    def update_dataset_meta(self, dataset_id: str, *, name: str | None = None,
                            description: str | None = None,
                            tags: list[str] | None = None) -> dict[str, Any]:
        try:
            with self.db.session() as ses:
                r = self._dataset_row(ses, dataset_id, write=True)
                if name is not None:
                    r.name = name
                if description is not None:
                    r.description = description
                if tags is not None:
                    r.tags_json = tags
                ses.flush()
                return self._dataset(ses, r)
        except IntegrityError:
            raise DuplicateNameError(f"a dataset named {name!r} already exists") from None

    def add_dataset_version(self, dataset_id: str, *, content_hash: str, source: str,
                            note: str = "") -> int:
        with self.db.session() as ses:
            r = self._dataset_row(ses, dataset_id, write=True)
            r.current_version += 1
            ses.add(DatasetVersionLinkRow(dataset_id=r.id, version=r.current_version,
                                          content_hash=content_hash, note=note, source=source))
            ses.flush()
            return r.current_version

    def list_dataset_versions(self, dataset_id: str) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            self._dataset_row(ses, dataset_id)
            return [{"version": v.version, "content_hash": v.content_hash, "note": v.note,
                     "source": v.source, "created_at": _iso(v.created_at)} for v in ses.scalars(
                select(DatasetVersionLinkRow).where(DatasetVersionLinkRow.dataset_id == dataset_id)
                .order_by(DatasetVersionLinkRow.version))]

    def get_dataset_version_key(self, dataset_id: str, version: int | None = None) -> tuple[int, str]:
        with self.db.session() as ses:
            r = self._dataset_row(ses, dataset_id)
            v = version or r.current_version
            link = ses.scalar(select(DatasetVersionLinkRow).where(
                DatasetVersionLinkRow.dataset_id == dataset_id, DatasetVersionLinkRow.version == v))
            if link is None:
                raise KeyError(f"{dataset_id}@{v}")
            return v, link.content_hash

    def dataset_studies(self, dataset_id: str) -> list[str]:
        """Ids of the bound tenant's studies that ran against any version of this dataset.
        (Content is shared by hash across tenants, so other tenants' studies are filtered out.)"""
        with self.db.session() as ses:
            self._dataset_row(ses, dataset_id)
            hashes = list(ses.scalars(select(DatasetVersionLinkRow.content_hash).where(
                DatasetVersionLinkRow.dataset_id == dataset_id)))
            if not hashes:
                return []
            ids = list(ses.scalars(select(StudyRow.id).where(StudyRow.dataset_key.in_(hashes))))
            return [i for i in ids if self._study_tenant(ses, i) == self.tenant_id]

    def delete_dataset(self, dataset_id: str) -> None:
        with self.db.session() as ses:
            r = self._dataset_row(ses, dataset_id, write=True)
            ses.execute(delete(DatasetVersionLinkRow).where(
                DatasetVersionLinkRow.dataset_id == dataset_id))
            ses.delete(r)

    # ------------------------------------------------------------------ audit
    def record_audit(self, kind: str, subject_type: str, subject_id: str, reason: str = "",
                     detail: dict[str, Any] | None = None) -> str:
        with self.db.session() as ses:
            row = AuditEventRow(tenant_id=self.tenant_id, kind=kind, subject_type=subject_type,
                                subject_id=subject_id, reason=reason, detail_json=detail or {})
            ses.add(row)
            ses.flush()
            return row.id

    def list_audit(self, *, kind: str | None = None, subject_id: str | None = None,
                   limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        stmt = select(AuditEventRow).where(AuditEventRow.tenant_id == self.tenant_id)
        if kind:
            stmt = stmt.where(AuditEventRow.kind == kind)
        if subject_id:
            stmt = stmt.where(AuditEventRow.subject_id == subject_id)
        stmt = stmt.order_by(AuditEventRow.created_at.desc(), AuditEventRow.id)
        with self.db.session() as ses:
            total = self._count(ses, stmt)
            return ([{"id": a.id, "kind": a.kind, "subject_type": a.subject_type,
                      "subject_id": a.subject_id, "reason": a.reason, "detail": a.detail_json,
                      "created_at": _iso(a.created_at)}
                     for a in ses.scalars(stmt.limit(limit).offset(offset))], total)

    # ------------------------------------------------------------------ custom constraints
    def create_custom_constraint(self, cid: str, spec: dict[str, Any]) -> None:
        try:
            with self.db.session() as ses:
                ses.add(CustomConstraintRow(tenant_id=self.tenant_id, id=cid, spec_json=spec))
        except IntegrityError:
            raise DuplicateNameError(f"constraint {cid!r} already exists") from None

    def list_custom_constraint_specs(self) -> list[dict[str, Any]]:
        with self.db.session() as ses:
            return [dict(r.spec_json) for r in ses.scalars(
                select(CustomConstraintRow).where(CustomConstraintRow.tenant_id == self.tenant_id)
                .order_by(CustomConstraintRow.created_at, CustomConstraintRow.id))]

    def delete_custom_constraint(self, cid: str) -> None:
        with self.db.session() as ses:
            r = ses.get(CustomConstraintRow, (self.tenant_id, cid))
            if r is None:
                raise KeyError(cid)
            ses.delete(r)

    # ------------------------------------------------------------------ evaluation meta
    def save_evaluation_meta(self, evaluation_id: str, *, application_id: str | None,
                             dataset_id: str | None, dataset_version: int | None,
                             dataset_hash: str | None, evaluator_ids: list[str],
                             n_cases_requested: int, notes: list[str]) -> None:
        with self.db.session() as ses:
            ses.add(EvaluationMetaRow(
                evaluation_id=evaluation_id, application_id=application_id, dataset_id=dataset_id,
                dataset_version=dataset_version, dataset_hash=dataset_hash,
                evaluator_ids_json=evaluator_ids, n_cases_requested=n_cases_requested,
                notes_json=notes))

    def get_evaluation_meta(self, evaluation_id: str) -> dict[str, Any] | None:
        with self.db.session() as ses:
            r = ses.get(EvaluationMetaRow, evaluation_id)
            if r is None:
                return None
            return {"application_id": r.application_id, "dataset_id": r.dataset_id,
                    "dataset_version": r.dataset_version, "dataset_hash": r.dataset_hash,
                    "evaluator_ids": list(r.evaluator_ids_json),
                    "n_cases_requested": r.n_cases_requested, "notes": list(r.notes_json)}

    def evaluation_ids_for(self, *, application_id: str | None = None,
                           dataset_id: str | None = None) -> set[str]:
        stmt = select(EvaluationMetaRow.evaluation_id)
        if application_id:
            stmt = stmt.where(EvaluationMetaRow.application_id == application_id)
        if dataset_id:
            stmt = stmt.where(EvaluationMetaRow.dataset_id == dataset_id)
        with self.db.session() as ses:
            return set(ses.scalars(stmt))
