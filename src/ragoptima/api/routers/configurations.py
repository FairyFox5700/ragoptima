"""Parameters, constraints, configuration snapshots (validation, versions, import/export)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from ragoptima.api.deps import AuthDeps, Cat, Paging, export_response
from ragoptima.catalog.errors import NotFoundError
from ragoptima.catalog.pagination import PageParams

router = APIRouter(prefix="/api/configurations", tags=["configurations"], dependencies=AuthDeps)

Fmt = Literal["json", "yaml"]
ImportFmt = Literal["json", "yaml", "auto"]


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any]
    application_id: str | None = None
    baseline: dict[str, Any] | None = None
    baseline_config_id: str | None = None


class ConfigCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any]
    name: str | None = Field(default=None, max_length=200)
    description: str = Field(default="", max_length=2000)
    application_id: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=50)
    parent_id: str | None = None


class ConfigMetaUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=200)
    tags: list[str] | None = Field(default=None, max_length=50)


class DeriveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overrides: dict[str, Any]
    name: str | None = Field(default=None, max_length=200)
    description: str = ""
    tags: list[str] | None = None


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    format: ImportFmt = "auto"
    name: str | None = Field(default=None, max_length=200)
    application_id: str | None = None
    tags: list[str] = Field(default_factory=list)


class RegistryImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    format: ImportFmt = "auto"
    dry_run: bool = False


# --------------------------------------------------------------------- parameters
@router.get("/parameters")
def list_parameters(cat: Cat, page: Paging, category: str | None = None, type: str | None = None,
                    source: Literal["builtin", "custom"] | None = None,
                    tunable: bool | None = None, requires_reindex: bool | None = None,
                    q: str | None = None, application_id: str | None = None) -> Any:
    supported: set[str] | None = None
    if application_id:
        caps = cat.connectors.capabilities(application_id)["capabilities"]
        supported = set(caps["supported_parameters"])
    out = cat.params.list_parameters(
        page, category=category, type=type, source=source, tunable=tunable,
        requires_reindex=requires_reindex, q=q, supported=supported)
    return out


@router.post("/parameters", status_code=201)
def create_parameter(body: dict[str, Any], cat: Cat) -> dict[str, Any]:
    return cat.params.create(body)


@router.get("/parameters/{param_id}")
def get_parameter(param_id: str, cat: Cat) -> dict[str, Any]:
    return cat.params.get(param_id)


@router.put("/parameters/{param_id}")
def update_parameter(param_id: str, body: dict[str, Any], cat: Cat) -> dict[str, Any]:
    return cat.params.update(param_id, body)


@router.delete("/parameters/{param_id}", status_code=204)
def delete_parameter(param_id: str, cat: Cat) -> None:
    cat.params.delete(param_id)


# --------------------------------------------------------------------- constraints / registry
@router.get("/constraints")
def list_constraints(cat: Cat) -> dict[str, Any]:
    items = cat.params.list_constraints()
    return {"total": len(items), "items": items}


@router.post("/constraints", status_code=201)
def create_constraint(body: dict[str, Any], cat: Cat) -> dict[str, Any]:
    return cat.params.create_constraint(body)


@router.delete("/constraints/{constraint_id}", status_code=204)
def delete_constraint(constraint_id: str, cat: Cat) -> None:
    cat.params.delete_constraint(constraint_id)


@router.get("/registry/export", response_model=None)
def export_registry(cat: Cat, format: Fmt = "json", source: Literal["all", "custom"] = "all",
                    raw: bool = False) -> Response:
    return export_response(format, cat.params.export(format, source), raw, f"registry-{source}")


@router.post("/registry/import")
def import_registry(body: RegistryImport, cat: Cat) -> dict[str, Any]:
    return cat.params.import_definition(body.content, body.format, body.dry_run)


# --------------------------------------------------------------------- validation
@router.post("/validate")
def validate_config(body: ValidateRequest, cat: Cat) -> dict[str, Any]:
    rep = cat.configurations.validate(
        body.values, application_id=body.application_id, baseline=body.baseline,
        baseline_config_id=body.baseline_config_id)
    return rep.model_dump()


# --------------------------------------------------------------------- snapshots
@router.get("")
def list_configurations(cat: Cat, page: Paging, application_id: str | None = None,
                        name: str | None = None, hash: str | None = None,
                        parent_id: str | None = None, tag: str | None = None) -> dict[str, Any]:
    return cat.configurations.list_page(page, application_id=application_id, name=name,
                                   config_hash=hash, parent_id=parent_id, tag=tag)


@router.post("", status_code=201)
def create_configuration(body: ConfigCreate, cat: Cat) -> dict[str, Any]:
    return cat.configurations.create(body.values, name=body.name, description=body.description,
                                     application_id=body.application_id, tags=body.tags,
                                     parent_id=body.parent_id)


@router.post("/import", status_code=201)
def import_configuration(body: ImportRequest, cat: Cat) -> dict[str, Any]:
    return cat.configurations.import_(body.content, body.format, name=body.name,
                                      application_id=body.application_id, tags=body.tags)


@router.get("/{config_id}")
def get_configuration(config_id: str, cat: Cat) -> dict[str, Any]:
    return cat.configurations.get(config_id)


@router.patch("/{config_id}")
def update_configuration_meta(config_id: str, body: ConfigMetaUpdate, cat: Cat) -> dict[str, Any]:
    return cat.configurations.update_meta(config_id, name=body.name, tags=body.tags)


@router.get("/{config_id}/history")
def configuration_history(config_id: str, cat: Cat) -> dict[str, Any]:
    items = cat.configurations.history(config_id)
    return {"total": len(items), "items": items}


@router.post("/{config_id}/versions", status_code=201)
def derive_configuration(config_id: str, body: DeriveRequest, cat: Cat) -> dict[str, Any]:
    return cat.configurations.derive(config_id, body.overrides, name=body.name,
                                     description=body.description, tags=body.tags)


@router.get("/{config_id}/diff/{other_id}")
def diff_configurations(config_id: str, other_id: str, cat: Cat) -> dict[str, Any]:
    return cat.configurations.diff(config_id, other_id)


@router.get("/{config_id}/export", response_model=None)
def export_configuration(config_id: str, cat: Cat, format: Fmt = "json", raw: bool = False) -> Response:
    return export_response(format, cat.configurations.export(config_id, format), raw,
                           f"configuration-{config_id[:8]}")


_ = (NotFoundError, PageParams)  # re-exported for type checkers of downstream routers
