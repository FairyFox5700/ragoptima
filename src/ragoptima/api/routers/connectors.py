"""Applications and connectors."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from ragoptima.api.deps import AuthDeps, Cat, Paging

router = APIRouter(prefix="/api", tags=["applications"], dependencies=AuthDeps)


class ApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    type: str = "blackbox_http"
    description: str = Field(default="", max_length=2000)
    spec: dict[str, Any]


class ApplicationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    spec: dict[str, Any] | None = None


class SpecValidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "blackbox_http"
    spec: dict[str, Any]


class TestConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(default=None, max_length=2000)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=2000)
    config: dict[str, Any] | None = None


@router.get("/connectors/types")
def connector_types(cat: Cat) -> dict[str, Any]:
    return {"items": cat.connectors.adapter_types(),
            "egress_policy": {
                "allow_private_networks": cat.connectors.policy().allow_private_networks,
                "allow_insecure_http": cat.connectors.policy().allow_insecure_http,
                "allow_list_active": bool(cat.connectors.policy().allowed_hosts)},
            "note": "Egress policy is server configuration; a connector definition cannot loosen it."}


@router.post("/connectors/validate")
def validate_spec(body: SpecValidate, cat: Cat) -> dict[str, Any]:
    return cat.connectors.validate_spec(body.type, body.spec)


@router.get("/applications")
def list_applications(cat: Cat, page: Paging, type: str | None = None, q: str | None = None,
                      builtin: bool | None = None) -> dict[str, Any]:
    return cat.connectors.list_page(page, type=type, q=q, builtin=builtin)


@router.post("/applications", status_code=201)
def create_application(body: ApplicationCreate, cat: Cat) -> dict[str, Any]:
    return cat.connectors.create(name=body.name, type=body.type, description=body.description,
                                 spec=body.spec)


@router.get("/applications/{app_id}")
def get_application(app_id: str, cat: Cat) -> dict[str, Any]:
    return cat.connectors.get(app_id)


@router.put("/applications/{app_id}")
def update_application(app_id: str, body: ApplicationUpdate, cat: Cat) -> dict[str, Any]:
    return cat.connectors.update(app_id, name=body.name, description=body.description,
                                 spec=body.spec)


@router.delete("/applications/{app_id}", status_code=204)
def delete_application(app_id: str, cat: Cat) -> None:
    cat.connectors.delete(app_id)


@router.post("/applications/{app_id}/test-connection")
def test_connection(app_id: str, cat: Cat, body: TestConnection | None = None) -> dict[str, Any]:
    return cat.connectors.test_connection(app_id, body.query if body else None)


@router.get("/applications/{app_id}/capabilities")
def application_capabilities(app_id: str, cat: Cat, live: bool = False) -> dict[str, Any]:
    return cat.connectors.capabilities(app_id, live=live)


@router.post("/applications/{app_id}/preview-request")
def preview_request(app_id: str, body: PreviewRequest, cat: Cat) -> dict[str, Any]:
    return cat.connectors.preview_request(app_id, body.query, body.config)


@router.get("/applications/{app_id}/baseline")
def latest_baseline(app_id: str, cat: Cat) -> dict[str, Any]:
    return cat.baselines.latest_for_application(app_id)
