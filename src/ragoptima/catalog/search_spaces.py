"""Search-space service: versioned persistence, capability/dependency-aware validation, JSON/YAML
import/export."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import ValidationError

from ragoptima.adapters.base import Capabilities
from ragoptima.catalog.applications import ConnectorService
from ragoptima.catalog.errors import (
    ConflictError,
    NotFoundError,
    ReadOnlyError,
    ValidationFailedError,
)
from ragoptima.catalog.pagination import PageParams, page_of
from ragoptima.catalog.parameters import ParameterService
from ragoptima.config.io import (
    DocumentFormatError,
    export_search_space,
    import_search_space,
)
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.optimization.search_space_analysis import SearchSpaceAnalysis, analyze_search_space
from ragoptima.persistence.catalog_repo import (
    CatalogRepository,
    DuplicateNameError,
    InvalidSortError,
)

_RANGE_FIELDS = {"minimum", "maximum", "choices"}


def parse_search_space(definition: dict[str, Any]) -> SearchSpace:
    """Strict: unknown fields are errors, not silently dropped."""
    unknown = set(definition) - set(SearchSpace.model_fields)
    if unknown:
        raise ValidationFailedError(f"unknown search space fields: {sorted(unknown)}",
                                    code="invalid_search_space")
    for pid, rng in (definition.get("parameters") or {}).items():
        if isinstance(rng, dict) and set(rng) - _RANGE_FIELDS:
            raise ValidationFailedError(f"{pid}: unknown range fields {sorted(set(rng) - _RANGE_FIELDS)}",
                                        code="invalid_search_space")
    try:
        return SearchSpace.model_validate(definition)
    except ValidationError as e:
        msg = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
        raise ValidationFailedError(msg, code="invalid_search_space") from None


def definition_hash(space: SearchSpace) -> str:
    return hashlib.sha256(json.dumps(space.model_dump(mode="json"), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class SearchSpaceService:
    def __init__(self, catalog: CatalogRepository, params: ParameterService,
                 connectors: ConnectorService) -> None:
        self.catalog = catalog
        self.params = params
        self.connectors = connectors

    def _caps(self, application_id: str | None) -> Capabilities | None:
        if application_id is None:
            return None
        data = self.connectors.capabilities(application_id)
        return Capabilities.model_validate(data["capabilities"])

    def analyze(self, space: SearchSpace, application_id: str | None = None,
                base: dict[str, Any] | None = None) -> SearchSpaceAnalysis:
        return analyze_search_space(space, self.params.registry(), self._caps(application_id), base)

    def validate(self, definition: dict[str, Any], application_id: str | None = None,
                 base: dict[str, Any] | None = None) -> dict[str, Any]:
        space = parse_search_space(definition)
        return self.analyze(space, application_id, base).model_dump()

    def _require_valid(self, space: SearchSpace, application_id: str | None) -> SearchSpaceAnalysis:
        analysis = self.analyze(space, application_id)
        if not analysis.valid:
            raise ValidationFailedError("invalid search space: " + "; ".join(analysis.errors),
                                        code="invalid_search_space",
                                        details={"analysis": analysis.model_dump()})
        return analysis

    def _check_application(self, application_id: str | None) -> None:
        if application_id is not None:
            self.connectors.get(application_id)

    # ------------------------------------------------------------------ CRUD
    def create(self, *, name: str, description: str, application_id: str | None,
               definition: dict[str, Any], note: str = "") -> dict[str, Any]:
        space = parse_search_space(definition)
        self._check_application(application_id)
        analysis = self._require_valid(space, application_id)
        try:
            row = self.catalog.create_search_space(
                name=name, description=description, application_id=application_id,
                definition=space.model_dump(mode="json"), content_hash=definition_hash(space),
                note=note)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        return {**row, "analysis": analysis.model_dump()}

    def get(self, space_id: str, version: int | None = None, analyze: bool = True) -> dict[str, Any]:
        try:
            row = self.catalog.get_search_space(space_id, version)
        except KeyError:
            raise NotFoundError(f"search space {space_id!r}"
                                + (f" version {version}" if version else "") + " not found") from None
        if analyze:
            space = SearchSpace.model_validate(row["definition"])
            try:
                row["analysis"] = self.analyze(space, row["application_id"]).model_dump()
            except (NotFoundError, ValidationFailedError) as e:
                row["analysis"] = {"valid": False, "errors": [e.message]}
        return row

    def versions(self, space_id: str) -> list[dict[str, Any]]:
        try:
            return self.catalog.list_search_space_versions(space_id)
        except KeyError:
            raise NotFoundError(f"search space {space_id!r} not found") from None

    def list_page(self, params: PageParams, *, q: str | None = None,
             application_id: str | None = None) -> dict[str, Any]:
        try:
            items, total = self.catalog.list_search_spaces(
                q=q, application_id=application_id, sort=params.sort or "updated_at",
                desc=(params.order == "desc") if params.sort else True, limit=params.limit,
                offset=params.offset)
        except InvalidSortError as e:
            raise ValidationFailedError(str(e), code="invalid_sort",
                                        details={"allowed": e.allowed}) from None
        return page_of(items, total, params, params.sort or "updated_at")

    def update(self, space_id: str, *, name: str | None = None, description: str | None = None,
               application_id: str | None = None, clear_application: bool = False,
               definition: dict[str, Any] | None = None, note: str = "") -> dict[str, Any]:
        cur = self.get(space_id, analyze=False)
        if cur.get("builtin"):
            raise ReadOnlyError("the built-in demo search space cannot be modified; "
                                "create your own search space")
        new_app = None if clear_application else (application_id or cur["application_id"])
        if application_id:
            self._check_application(application_id)
        try:
            self.catalog.update_search_space_meta(
                space_id, name=name, description=description, application_id=application_id,
                clear_application=clear_application)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        if definition is not None:
            space = parse_search_space(definition)
            self._require_valid(space, new_app)
            h = definition_hash(space)
            if h != cur["content_hash"]:
                self.catalog.add_search_space_version(
                    space_id, definition=space.model_dump(mode="json"), content_hash=h, note=note)
        return self.get(space_id)

    def delete(self, space_id: str) -> None:
        if self.get(space_id, analyze=False).get("builtin"):
            raise ReadOnlyError("the built-in demo search space cannot be deleted")
        try:
            self.catalog.delete_search_space(space_id)
        except KeyError:
            raise NotFoundError(f"search space {space_id!r} not found") from None

    # ------------------------------------------------------------------ import / export
    def export(self, space_id: str, fmt: Literal["json", "yaml"], version: int | None = None) -> str:
        row = self.get(space_id, version, analyze=False)
        space = SearchSpace.model_validate(row["definition"])
        return export_search_space(space, fmt, name=row["name"], description=row["description"])

    def import_(self, text: str, fmt: Literal["json", "yaml", "auto"] = "auto", *,
                name: str | None = None, application_id: str | None = None) -> dict[str, Any]:
        try:
            doc_name, doc_desc, space = import_search_space(text, fmt)
        except DocumentFormatError as e:
            raise ValidationFailedError(str(e), code="invalid_document") from None
        final = name or doc_name
        if not final:
            raise ValidationFailedError("a name is required (not present in the document)",
                                        code="name_required")
        return self.create(name=final, description=doc_desc, application_id=application_id,
                           definition=space.model_dump(mode="json"), note="imported")
