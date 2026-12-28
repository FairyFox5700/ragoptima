"""Evaluator/metric registry metadata, baselines and the audit trail."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter

from ragoptima.api.deps import AuthDeps, Cat, Paging
from ragoptima.catalog.baselines import BaselineRequest
from ragoptima.catalog.errors import NotFoundError
from ragoptima.catalog.pagination import page_of
from ragoptima.evaluation.metadata import describe_evaluators, describe_metrics

router = APIRouter(prefix="/api", tags=["evaluation"], dependencies=AuthDeps)


@router.get("/evaluators")
def list_evaluators(status: Literal["default", "optional"] | None = None,
                    available: bool | None = None, metric: str | None = None) -> dict[str, Any]:
    items = describe_evaluators()
    if status:
        items = [e for e in items if e.status == status]
    if available is not None:
        items = [e for e in items if e.available == available]
    if metric:
        items = [e for e in items if any(m.name == metric for m in e.metrics)]
    return {"total": len(items), "items": [e.model_dump() for e in items]}


@router.get("/evaluators/{evaluator_id}")
def get_evaluator(evaluator_id: str) -> dict[str, Any]:
    for e in describe_evaluators():
        if e.id == evaluator_id:
            return e.model_dump()
    raise NotFoundError(f"evaluator {evaluator_id!r} not found")


@router.get("/metrics")
def list_metrics(direction: Literal["higher_is_better", "lower_is_better", "informational"] | None = None,
                 kind: str | None = None, evaluator: str | None = None) -> dict[str, Any]:
    items = describe_metrics()
    if direction:
        items = [m for m in items if m["direction"] == direction]
    if kind:
        items = [m for m in items if m["kind"] == kind]
    if evaluator:
        items = [m for m in items if evaluator in m["evaluators"]]
    return {"total": len(items), "items": items}


@router.get("/metrics/{name:path}")
def get_metric(name: str) -> dict[str, Any]:
    for m in describe_metrics():
        if m["name"] == name:
            return m
    raise NotFoundError(f"metric {name!r} not found")


@router.post("/baselines", status_code=201)
def run_baseline(body: BaselineRequest, cat: Cat) -> dict[str, Any]:
    return cat.baselines.run(body)


@router.get("/baselines")
def list_baselines(cat: Cat, page: Paging, application_id: str | None = None,
                   dataset_id: str | None = None, partition: Literal["train", "validation"] | None = None,
                   simulated: bool | None = None) -> dict[str, Any]:
    return cat.baselines.list_page(page, application_id=application_id, dataset_id=dataset_id,
                              partition=partition, simulated=simulated)


@router.get("/baselines/{evaluation_id}")
def get_baseline(evaluation_id: str, cat: Cat) -> dict[str, Any]:
    return cat.baselines.get(evaluation_id)


@router.get("/audit")
def list_audit(cat: Cat, page: Paging, kind: str | None = None,
               subject_id: str | None = None) -> dict[str, Any]:
    items, total = cat.repo.list_audit(kind=kind, subject_id=subject_id, limit=page.limit,
                                       offset=page.offset)
    return page_of(items, total, page)
