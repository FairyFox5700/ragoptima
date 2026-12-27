"""Datasets: CRUD, import/export, versions, duplication, statistics, quality, case browsing."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from ragoptima.api.deps import AuthDeps, Cat, Paging, export_response
from ragoptima.catalog.datasets import LeakageOptions, VersionChanges
from ragoptima.datasets.partition import PartitionSpec

router = APIRouter(prefix="/api/datasets", tags=["datasets"], dependencies=AuthDeps)

Fmt = Literal["json", "jsonl", "csv"]
Partitioning = Literal["auto", "from_data"]


class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=50)
    cases: list[dict[str, Any]] = Field(min_length=1)
    partitioning: Partitioning | None = None
    partition_spec: PartitionSpec | None = None
    leakage: LeakageOptions = Field(default_factory=LeakageOptions)
    on_error: Literal["reject", "skip"] = "reject"


class DatasetImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=50)
    format: Fmt
    content: str
    partitioning: Partitioning | None = None
    partition_spec: PartitionSpec | None = None
    leakage: LeakageOptions = Field(default_factory=LeakageOptions)
    on_error: Literal["reject", "skip"] = "reject"


class DatasetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=50)


class DuplicateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    tags: list[str] | None = None
    version: int | None = Field(default=None, ge=1)


@router.get("")
def list_datasets(cat: Cat, page: Paging, q: str | None = None, tag: str | None = None,
                  builtin: bool | None = None) -> dict[str, Any]:
    return cat.datasets.list_page(page, q=q, tag=tag, builtin=builtin)


@router.post("", status_code=201)
def create_dataset(body: DatasetCreate, cat: Cat) -> dict[str, Any]:
    return cat.datasets.create(
        name=body.name, description=body.description, tags=body.tags, cases=body.cases,
        partitioning=body.partitioning, partition_spec=body.partition_spec, leakage=body.leakage,
        on_error=body.on_error)


@router.post("/import", status_code=201)
def import_dataset(body: DatasetImport, cat: Cat) -> dict[str, Any]:
    return cat.datasets.import_text(
        name=body.name, description=body.description, tags=body.tags, fmt=body.format,
        content=body.content, partitioning=body.partitioning, partition_spec=body.partition_spec,
        leakage=body.leakage, on_error=body.on_error)


@router.get("/{dataset_id}")
def get_dataset(dataset_id: str, cat: Cat) -> dict[str, Any]:
    return cat.datasets.get(dataset_id)


@router.patch("/{dataset_id}")
def update_dataset(dataset_id: str, body: DatasetUpdate, cat: Cat) -> dict[str, Any]:
    return cat.datasets.update_meta(dataset_id, name=body.name, description=body.description,
                                    tags=body.tags)


@router.delete("/{dataset_id}", status_code=204)
def delete_dataset(dataset_id: str, cat: Cat) -> None:
    cat.datasets.delete(dataset_id)


@router.get("/{dataset_id}/versions")
def dataset_versions(dataset_id: str, cat: Cat) -> dict[str, Any]:
    items = cat.datasets.versions(dataset_id)
    return {"total": len(items), "items": items}


@router.post("/{dataset_id}/versions", status_code=201)
def new_version(dataset_id: str, body: VersionChanges, cat: Cat) -> dict[str, Any]:
    return cat.datasets.new_version(dataset_id, body)


@router.get("/{dataset_id}/statistics")
def dataset_statistics(dataset_id: str, cat: Cat, version: int | None = None) -> dict[str, Any]:
    return cat.datasets.statistics(dataset_id, version)


@router.get("/{dataset_id}/quality")
def dataset_quality(dataset_id: str, cat: Cat, version: int | None = None,
                    near_threshold: float = 0.9, group_key: str | None = None) -> dict[str, Any]:
    return cat.datasets.quality(dataset_id, version, near_threshold=near_threshold,
                                group_key=group_key)


@router.get("/{dataset_id}/cases")
def list_cases(dataset_id: str, cat: Cat, page: Paging, version: int | None = None,
               partition: str | None = None, category: str | None = None, tag: str | None = None,
               q: str | None = None, has_expected_answer: bool | None = None,
               has_document_labels: bool | None = None, reveal_holdout: bool = False,
               reason: str | None = None) -> dict[str, Any]:
    return cat.datasets.list_cases(
        dataset_id, page, version=version, partition=partition, category=category, tag=tag, q=q,
        has_expected_answer=has_expected_answer, has_document_labels=has_document_labels,
        reveal_holdout=reveal_holdout, reason=reason)


@router.get("/{dataset_id}/cases/{case_id}")
def get_case(dataset_id: str, case_id: str, cat: Cat, version: int | None = None,
             reveal_holdout: bool = False, reason: str | None = None) -> dict[str, Any]:
    return cat.datasets.get_case(dataset_id, case_id, version=version,
                                 reveal_holdout=reveal_holdout, reason=reason)


@router.post("/{dataset_id}/duplicate", status_code=201)
def duplicate_dataset(dataset_id: str, body: DuplicateRequest, cat: Cat) -> dict[str, Any]:
    return cat.datasets.duplicate(dataset_id, name=body.name, description=body.description,
                                  tags=body.tags, version=body.version)


@router.get("/{dataset_id}/export", response_model=None)
def export_dataset(dataset_id: str, cat: Cat, format: Fmt = "json", version: int | None = None,
                   include_holdout: bool = False, reason: str | None = None,
                   raw: bool = False) -> Response:
    text = cat.datasets.export(dataset_id, format, version=version,
                               include_holdout=include_holdout, reason=reason)
    return export_response(format, text, raw, f"dataset-{dataset_id[:8]}")
