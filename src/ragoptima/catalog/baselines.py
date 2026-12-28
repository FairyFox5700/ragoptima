"""Baseline evaluation service: evaluate an application's *current* configuration on the train or
validation partition of a stored dataset, with the registered deterministic evaluators.

The holdout partition is refused here: it is reserved for the single final validation of a winning
configuration (see ``OptimizationService``)."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ragoptima.adapters.base import AdapterError, RAGAdapter
from ragoptima.catalog.applications import DEMO_APPLICATION_ID, ConnectorService
from ragoptima.catalog.datasets import DEMO_DATASET_ID, DatasetService
from ragoptima.catalog.errors import (
    DomainError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)
from ragoptima.catalog.pagination import PageParams, paginate_list
from ragoptima.catalog.parameters import ParameterService
from ragoptima.config.snapshot import ConfigSnapshot
from ragoptima.evaluation.evaluators import (
    EvaluatorRegistry,
    PricingTable,
    default_evaluators,
)
from ragoptima.experiments.runner import ExperimentRunner
from ragoptima.persistence.catalog_repo import CatalogRepository
from ragoptima.persistence.repository import Repository

MAX_BASELINE_CASES = 500
DEFAULT_BASELINE_CASES = 100


class BaselineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: str = DEMO_APPLICATION_ID
    dataset_id: str = DEMO_DATASET_ID
    dataset_version: int | None = Field(default=None, ge=1)
    partition: Literal["train", "validation", "holdout"] = "train"
    config: dict[str, Any] | None = None
    config_id: str | None = None
    evaluator_ids: list[str] | None = None
    max_cases: int | None = Field(default=None, ge=1, le=MAX_BASELINE_CASES)
    max_cost: float | None = Field(default=None, gt=0)
    k: int = Field(default=5, ge=1, le=20)
    seed: int = 0


class BaselineService:
    def __init__(self, repo: Repository, catalog: CatalogRepository, connectors: ConnectorService,
                 datasets: DatasetService, params: ParameterService,
                 pricing: PricingTable | None = None) -> None:
        self.repo = repo
        self.catalog = catalog
        self.connectors = connectors
        self.datasets = datasets
        self.params = params
        self.pricing = pricing or PricingTable()

    def _evaluators(self, ids: list[str] | None) -> tuple[EvaluatorRegistry, list[str]]:
        full = default_evaluators()
        known = [e.evaluator_id for e in full.list()]
        if ids is None:
            return full, known
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ValidationFailedError(
                f"unknown or non-runnable evaluator(s) {unknown}", code="unknown_evaluator",
                details={"available": known})
        reg = EvaluatorRegistry()
        for i in dict.fromkeys(ids):
            reg.register(full.get(i))
        return reg, list(dict.fromkeys(ids))

    def run(self, req: BaselineRequest) -> dict[str, Any]:
        if req.partition == "holdout":
            raise ForbiddenError(
                "baselines cannot be run on the holdout partition: it is reserved for the single "
                "final validation of a selected configuration", code="holdout_protected")
        self.connectors.get(req.application_id)
        version = self.datasets.load_version(req.dataset_id, req.dataset_version)
        owner = version.partitions.get(req.partition, ())
        if not owner:
            raise ValidationFailedError(
                f"dataset {req.dataset_id!r} has no cases in the {req.partition} partition",
                code="empty_partition")
        by_id = version.case_map()
        cases = [by_id[i] for i in owner]
        notes: list[str] = []
        if req.max_cases is None and len(cases) > DEFAULT_BASELINE_CASES:
            req = req.model_copy(update={"max_cases": DEFAULT_BASELINE_CASES})
            notes.append(f"max_cases defaulted to {DEFAULT_BASELINE_CASES} to bound spend")
        if req.max_cases is not None and req.max_cases < len(cases):
            cases = sorted(cases, key=lambda c: hashlib.sha256(
                f"{req.seed}|{c.id}".encode()).hexdigest())[:req.max_cases]
            notes.append(f"deterministic sample of {len(cases)} of {len(owner)} {req.partition} "
                         f"cases (seed {req.seed})")
        evaluators, evaluator_ids = self._evaluators(req.evaluator_ids)

        adapter = self.connectors.build_adapter(req.application_id)
        try:
            adapter.connect()
        except AdapterError as e:
            raise DomainError(f"could not connect to the application: {e}", status=502,
                              code=getattr(e, "code", "connect_failed")) from None
        config = self._config(adapter, req)
        runner = ExperimentRunner(adapter, evaluators, self.pricing, k=req.k)
        try:
            res = runner.run(config, cases, cost_limit=req.max_cost)
        except AdapterError as e:
            raise ValidationFailedError(str(e), code="invalid_configuration") from None
        finally:
            closer = getattr(adapter, "close", None)
            if callable(closer):
                closer()
        if res.failed:
            raise DomainError(
                f"baseline run failed: {res.failure_reason}", status=502, code="baseline_failed",
                details={"n_cases": res.aggregate.n_cases, "n_errors": res.aggregate.n_errors,
                         "partial_metrics": res.aggregate.metrics,
                         "budget_aborted": res.budget_aborted})

        registry = getattr(adapter, "registry", None) or self.params.registry()
        snap = ConfigSnapshot.create(registry, res.config,
                                     description=f"baseline of application {req.application_id}")
        self.repo.save_snapshot(snap)
        self.catalog.add_configuration_meta(snap.config_id, name=None,
                                            application_id=req.application_id, tags=["baseline"])
        eid = self.repo.save_evaluation(
            kind="baseline", partition=req.partition, study_id=None, config_id=snap.config_id,
            aggregate=res.aggregate, case_evaluations=res.case_evaluations, cost=res.cost,
            simulated=res.simulated)
        self.catalog.claim_evaluation(eid)  # tenant ownership (also what the request guard reads)
        caps = adapter.get_capabilities()
        if not caps.simulated and req.application_id != DEMO_APPLICATION_ID:
            notes.append("the configuration is the application's declared baseline; RAGOptima "
                         "cannot verify what the application is actually running")
        if res.aggregate.metrics.get("cost_per_query") is None:
            notes.append("cost is undefined: the application does not report token usage"
                         + ("; max_cost could not be enforced" if req.max_cost else ""))
        if res.metadata.get("latency_source") == "client_measured":
            notes.append("latency is client-measured (the application did not report its own)")
        notes.extend(caps.notes)
        self.catalog.save_evaluation_meta(
            eid, application_id=req.application_id, dataset_id=req.dataset_id,
            dataset_version=version.version, dataset_hash=version.content_hash,
            evaluator_ids=evaluator_ids, n_cases_requested=len(cases), notes=notes)
        return self.get(eid)

    def _config(self, adapter: RAGAdapter, req: BaselineRequest) -> dict[str, Any]:
        if req.config_id and req.config is not None:
            raise ValidationFailedError("give either config or config_id, not both")
        if req.config_id:
            try:
                if not self.catalog.configuration_visible(req.config_id):
                    raise KeyError(req.config_id)
                return dict(self.repo.get_snapshot(req.config_id).values)
            except KeyError:
                raise NotFoundError(f"configuration {req.config_id!r} not found") from None
        if req.config is not None:
            out = adapter.validate_configuration(req.config)
            if not out.valid:
                raise ValidationFailedError("invalid configuration for this application: "
                                            + "; ".join(out.errors), code="invalid_configuration",
                                            details={"errors": out.errors})
            return dict(req.config)
        return {}  # the adapter's own baseline (defaults / declared / discovered)

    # ------------------------------------------------------------------ read
    def _view(self, e: dict[str, Any]) -> dict[str, Any]:
        meta = self.catalog.get_evaluation_meta(e["id"]) or {}
        cfg = self.repo.get_snapshot(e["config_id"])
        return {"id": e["id"], "kind": e["kind"], "partition": e["partition"],
                "config_id": e["config_id"], "configuration": dict(cfg.values),
                "metrics": e["aggregate"].metrics, "sample_sizes": e["aggregate"].sample_sizes,
                "n_cases": e["aggregate"].n_cases, "n_errors": e["aggregate"].n_errors,
                "cost": e["cost"], "simulated": e["simulated"], "created_at": e["created_at"],
                **{k: meta.get(k) for k in ("application_id", "dataset_id", "dataset_version",
                                            "dataset_hash", "evaluator_ids", "notes")}}

    def get(self, evaluation_id: str) -> dict[str, Any]:
        try:
            e = self.repo.get_evaluation(evaluation_id)
        except KeyError:
            raise NotFoundError(f"baseline {evaluation_id!r} not found") from None
        if e["kind"] != "baseline" or self.catalog.evaluation_tenant(evaluation_id) \
                != self.catalog.tenant_id:
            raise NotFoundError(f"baseline {evaluation_id!r} not found")
        return self._view(e)

    def list_page(self, params: PageParams, *, application_id: str | None = None,
             dataset_id: str | None = None, partition: str | None = None,
             simulated: bool | None = None) -> dict[str, Any]:
        evals = self.catalog.owned_evaluations(self.repo.list_evaluations(kind="baseline"))
        if application_id or dataset_id:
            ids = self.catalog.evaluation_ids_for(application_id=application_id, dataset_id=dataset_id)
            evals = [e for e in evals if e["id"] in ids]
        if partition:
            evals = [e for e in evals if e["partition"] == partition]
        if simulated is not None:
            evals = [e for e in evals if e["simulated"] == simulated]
        keys = {"created_at": lambda e: e["created_at"], "cost": lambda e: e["cost"],
                "n_cases": lambda e: e["aggregate"].n_cases,
                "answer_correctness": lambda e: e["aggregate"].metrics.get("answer_correctness") or -1.0,
                "recall@k": lambda e: e["aggregate"].metrics.get("recall@k") or -1.0,
                "p95_latency_ms": lambda e: e["aggregate"].metrics.get("p95_latency_ms") or -1.0}
        eff = params if params.sort else params.model_copy(update={"order": "desc"})
        try:
            page = paginate_list(evals, eff, sort_keys=keys, default_sort="created_at")
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_sort",
                                        details={"allowed": sorted(keys)}) from None
        page["items"] = [self._view(e) for e in page["items"]]
        return page

    def latest_for_application(self, application_id: str) -> dict[str, Any]:
        self.connectors.get(application_id)
        ids = self.catalog.evaluation_ids_for(application_id=application_id)
        evals = [e for e in self.catalog.owned_evaluations(
            self.repo.list_evaluations(kind="baseline")) if e["id"] in ids]
        if not evals:
            raise NotFoundError(f"application {application_id!r} has no baseline evaluation yet")
        return self._view(max(evals, key=lambda e: e["created_at"]))
