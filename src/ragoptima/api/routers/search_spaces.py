"""Search spaces: versioned CRUD, validation/analysis, JSON/YAML import/export."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from ragoptima.api.deps import AuthDeps, Cat, Paging, export_response

router = APIRouter(prefix="/api/search-spaces", tags=["search-spaces"], dependencies=AuthDeps)

Fmt = Literal["json", "yaml"]


class SpaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    application_id: str | None = None
    definition: dict[str, Any]
    note: str = Field(default="", max_length=1000)


class SpaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    application_id: str | None = None
    clear_application: bool = False
    definition: dict[str, Any] | None = None
    note: str = Field(default="", max_length=1000)


class SpaceValidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: dict[str, Any]
    application_id: str | None = None
    base: dict[str, Any] | None = None


class SpaceImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    format: Literal["json", "yaml", "auto"] = "auto"
    name: str | None = Field(default=None, max_length=200)
    application_id: str | None = None


@router.get("")
def list_spaces(cat: Cat, page: Paging, q: str | None = None,
                application_id: str | None = None) -> dict[str, Any]:
    return cat.search_spaces.list_page(page, q=q, application_id=application_id)


@router.post("", status_code=201)
def create_space(body: SpaceCreate, cat: Cat) -> dict[str, Any]:
    return cat.search_spaces.create(name=body.name, description=body.description,
                                    application_id=body.application_id,
                                    definition=body.definition, note=body.note)


@router.post("/validate")
def validate_space(body: SpaceValidate, cat: Cat) -> dict[str, Any]:
    return cat.search_spaces.validate(body.definition, body.application_id, body.base)


@router.post("/import", status_code=201)
def import_space(body: SpaceImport, cat: Cat) -> dict[str, Any]:
    return cat.search_spaces.import_(body.content, body.format, name=body.name,
                                     application_id=body.application_id)


@router.get("/{space_id}")
def get_space(space_id: str, cat: Cat, version: int | None = None) -> dict[str, Any]:
    return cat.search_spaces.get(space_id, version)


@router.put("/{space_id}")
def update_space(space_id: str, body: SpaceUpdate, cat: Cat) -> dict[str, Any]:
    return cat.search_spaces.update(
        space_id, name=body.name, description=body.description, application_id=body.application_id,
        clear_application=body.clear_application, definition=body.definition, note=body.note)


@router.delete("/{space_id}", status_code=204)
def delete_space(space_id: str, cat: Cat) -> None:
    cat.search_spaces.delete(space_id)


@router.get("/{space_id}/versions")
def space_versions(space_id: str, cat: Cat) -> dict[str, Any]:
    items = cat.search_spaces.versions(space_id)
    return {"total": len(items), "items": items}


@router.get("/{space_id}/export", response_model=None)
def export_space(space_id: str, cat: Cat, format: Fmt = "yaml", version: int | None = None,
                 raw: bool = False) -> Response:
    return export_response(format, cat.search_spaces.export(space_id, format, version), raw,
                           f"search-space-{space_id[:8]}")
