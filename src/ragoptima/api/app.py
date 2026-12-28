"""FastAPI application.

Scope of this milestone: a single registered application (the simulated legal RAG), synchronous
optimization (the request returns when the study is finished; there is no Celery/Redis worker),
optional API-key auth. Errors share one structured shape: ``{"error": {"code", "message"}}``.
"""

import threading
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from ragoptima import __version__
from ragoptima.analytics.regression import RegressionConfig
from ragoptima.analytics.study_analytics import ANALYSIS_KINDS, StudyNotAnalysable
from ragoptima.config.registry import default_registry
from ragoptima.datasets.model import Dataset, quality_report
from ragoptima.demo import build_spec, default_world, demo_search_space, make_service
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.objectives import ObjectiveSet, preset
from ragoptima.optimization.prompt_optimizer import (
    PromptOptimizerUnavailable,
    list_prompt_optimizers,
)
from ragoptima.optimization.search_space import SearchSpace
from ragoptima.service import ExportRefused, OptimizationService

MAX_API_TRIALS = 200  # the synchronous demo endpoint is deliberately bounded


class Settings(BaseModel):
    database_url: str = "sqlite:///./ragoptima.db"
    data_dir: str = "./data"
    world_seed: int = 7
    api_key: str | None = None


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "legal-rag-demo"
    algorithm: Algorithm = Algorithm.TPE
    mode: Literal["quality_first", "cost_efficiency", "balanced"] | None = "quality_first"
    objectives: ObjectiveSet | None = None
    search_space: SearchSpace | Literal["demo"] = "demo"
    max_trials: int | None = Field(default=30, ge=1, le=MAX_API_TRIALS)
    max_seconds: float | None = Field(default=None, gt=0, le=3600)
    max_cost: float | None = Field(default=None, gt=0)
    patience: int | None = Field(default=None, ge=1)
    max_consecutive_failures: int | None = Field(default=None, ge=1)
    seed: int = 0
    top_n_for_validation: int = Field(default=3, ge=1, le=10)
    regression_config: RegressionConfig | None = None


class ValidateRequest(BaseModel):
    values: dict[str, Any]


class ExportRequest(BaseModel):
    format: Literal["json", "yaml"] = "json"
    approved_by: str = ""


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_evaluation_id: str
    candidate_evaluation_id: str
    seed: int = Field(default=0, ge=0)
    min_pairs: int = Field(default=20, ge=2, le=10_000)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    by_category: bool = False
    regression_config: RegressionConfig | None = None


class PromptSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[str] = Field(min_length=1, max_length=10)
    optimizer: str = "versioned_selector"
    mode: Literal["quality_first", "cost_efficiency", "balanced"] = "balanced"
    top_n: int = Field(default=2, ge=1, le=5)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    lock = threading.Lock()  # one optimization at a time: the adapter holds mutable state

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        world = default_world(cfg.world_seed)
        app.state.service = make_service(world, cfg.database_url, cfg.data_dir)
        yield
        app.state.service.repo.db.dispose()

    app = FastAPI(title="RAGOptima", version=__version__,
                  description="Autonomous RAG optimization platform - backend milestone 1. "
                              "All demo results are SIMULATED.", lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _err(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        msg = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        return _err(422, "validation_error", msg)

    @app.exception_handler(HTTPException)
    async def _http(_: Request, exc: HTTPException) -> JSONResponse:
        code = {401: "unauthorized", 404: "not_found"}.get(exc.status_code, "http_error")
        return _err(exc.status_code, code, str(exc.detail))

    def service(request: Request) -> OptimizationService:
        return request.app.state.service  # type: ignore[no-any-return]

    Svc = Annotated[OptimizationService, Depends(service)]

    def require_key(request: Request) -> None:
        if cfg.api_key and request.headers.get("X-API-Key") != cfg.api_key:
            raise HTTPException(status_code=401, detail="missing or invalid X-API-Key")

    Auth = [Depends(require_key)]

    def get_study(svc: OptimizationService, study_id: str) -> dict[str, Any]:
        try:
            return svc.repo.get_study(study_id)
        except KeyError:
            raise ApiError(404, "not_found", f"study {study_id!r} not found") from None

    # ----------------------------------------------------------------- health
    @app.get("/health")
    def health(svc: Svc) -> dict[str, Any]:
        try:
            with svc.repo.db.session() as ses:
                ses.execute(text("SELECT 1"))
            db = "ok"
        except Exception as e:  # noqa: BLE001
            db = f"error: {e}"
        return {"status": "ok" if db == "ok" else "degraded", "database": db,
                "version": __version__, "simulated": svc.simulated,
                "adapter": svc.adapter.health_check().model_dump()}

    # ----------------------------------------------------------------- application / config
    @app.get("/api/application/capabilities", dependencies=Auth)
    def capabilities(svc: Svc) -> dict[str, Any]:
        return svc.adapter.get_capabilities().model_dump()

    @app.get("/api/configurations/parameters", dependencies=Auth)
    def parameters() -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in default_registry().parameters]

    @app.post("/api/configurations/validate", dependencies=Auth)
    def validate_config(body: ValidateRequest, svc: Svc) -> dict[str, Any]:
        res = svc.registry.validate(body.values)
        return {"valid": res.valid, "errors": res.errors,
                "requires_reindex": res.valid and svc.registry.requires_reindex(
                    svc.registry.defaults(), body.values)}

    # ----------------------------------------------------------------- datasets
    @app.get("/api/datasets/demo/statistics", dependencies=Auth)
    def dataset_statistics(svc: Svc) -> dict[str, Any]:
        dv = svc.world.dataset
        rep = quality_report(Dataset(name=dv.name, cases=list(dv.cases)),
                             known_document_ids={d.doc_id for d in svc.world.documents})
        return {
            "name": dv.name, "version": dv.version, "content_hash": dv.content_hash,
            "n_cases": len(dv.cases), "n_documents": len(svc.world.documents),
            "partitions": {k: len(v) for k, v in dv.partitions.items()},
            "category_distribution": rep.category_distribution, "quality": rep.model_dump(),
            "simulated": True, "notice": svc.world.notice,
        }

    # ----------------------------------------------------------------- evaluations
    def _eval_json(e: dict[str, Any]) -> dict[str, Any]:
        return {"id": e["id"], "kind": e["kind"], "partition": e["partition"],
                "study_id": e["study_id"], "config_id": e["config_id"],
                "metrics": e["aggregate"].metrics, "sample_sizes": e["aggregate"].sample_sizes,
                "n_cases": e["aggregate"].n_cases, "n_errors": e["aggregate"].n_errors,
                "cost": e["cost"], "simulated": e["simulated"], "created_at": e["created_at"]}

    @app.post("/api/evaluations/baseline", dependencies=Auth)
    def run_baseline(svc: Svc) -> dict[str, Any]:
        with lock:
            return _eval_json(svc.run_baseline())

    @app.get("/api/evaluations", dependencies=Auth)
    def list_evaluations(svc: Svc, kind: str | None = None, study_id: str | None = None,
                         limit: Annotated[int, Query(ge=1, le=200)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
        items = svc.repo.list_evaluations(study_id=study_id, kind=kind)
        return {"total": len(items), "items": [_eval_json(e) for e in items[offset:offset + limit]]}

    @app.get("/api/evaluations/{evaluation_id}", dependencies=Auth)
    def get_evaluation(evaluation_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return _eval_json(svc.repo.get_evaluation(evaluation_id))
        except KeyError:
            raise ApiError(404, "not_found", f"evaluation {evaluation_id!r} not found") from None

    # ----------------------------------------------------------------- optimization
    @app.post("/api/optimization/start", dependencies=Auth)
    def start(body: StartRequest, svc: Svc) -> dict[str, Any]:
        space = demo_search_space() if body.search_space == "demo" else body.search_space
        try:
            spec = build_spec(
                name=body.name, algorithm=body.algorithm, mode=body.mode,
                objectives=body.objectives, search_space=space, max_trials=body.max_trials,
                max_seconds=body.max_seconds, max_cost=body.max_cost, patience=body.patience,
                seed=body.seed, top_n=body.top_n_for_validation,
                max_consecutive_failures=body.max_consecutive_failures,
                regression_config=body.regression_config)
            with lock:  # synchronous: blocks until the study finishes
                res = svc.run_optimization(spec)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        out = res.model_dump(mode="json")
        out["notice"] = (svc.world.notice if svc.simulated else "Live measurements.")
        return out

    @app.get("/api/optimization/{study_id}", dependencies=Auth)
    def get_optimization(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        study["n_trials"] = svc.repo.count_trials(study_id)
        return study

    @app.get("/api/optimization/{study_id}/trials", dependencies=Auth)
    def trials(study_id: str, svc: Svc, limit: Annotated[int, Query(ge=1, le=500)] = 50,
               offset: Annotated[int, Query(ge=0)] = 0, sort: str = "number",
               order: Literal["asc", "desc"] = "asc",
               state: Literal["complete", "partial", "failed"] | None = None) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            items = svc.repo.list_trials(study_id, state=state, sort=sort,
                                         descending=order == "desc", limit=limit, offset=offset)
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None
        return {"total": svc.repo.count_trials(study_id, state=state), "limit": limit,
                "offset": offset, "items": items}

    @app.get("/api/optimization/{study_id}/best-trials", dependencies=Auth)
    def best(study_id: str, svc: Svc, n: Annotated[int, Query(ge=1, le=50)] = 5) -> dict[str, Any]:
        get_study(svc, study_id)
        feas = [t for t in svc.repo.list_trials(study_id, state="complete", sort="score",
                                                descending=True) if t["feasible"]]
        seen: set[str] = set()
        out = []
        for t in feas:
            if t["config_hash"] not in seen:
                seen.add(t["config_hash"])
                out.append(t)
        return {"items": out[:n], "ranked_by": "weighted normalized score (feasible trials only)"}

    @app.get("/api/optimization/{study_id}/pareto-frontier", dependencies=Auth)
    def pareto(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        objectives = ObjectiveSet.model_validate(study["spec"]["objectives"])
        strategy = (study.get("summary") or {}).get("strategy", "scalarized")
        return {"metrics": objectives.metrics,
                "directions": [d.value for d in objectives.directions], "strategy": strategy,
                "note": ("Non-dominated feasible trials over the raw objective values."
                         if len(objectives.objectives) > 1 else
                         "Single objective: the front is the single best trial(s)."),
                "items": svc.pareto_front(study_id)}

    @app.get("/api/optimization/{study_id}/comparison", dependencies=Auth)
    def comparison(study_id: str, svc: Svc) -> dict[str, Any]:
        study = get_study(svc, study_id)
        summary = study.get("summary") or {}
        if not summary.get("comparison"):
            raise ApiError(404, "not_found", "no holdout comparison exists for this study")
        return {"partition": "holdout", "config_diff": summary["config_diff"],
                "metrics": summary["comparison"], "regressions": summary["regressions"],
                "n_cases": summary["n_holdout_cases"], "simulated": study["simulated"]}

    # ----------------------------------------------------------------- reports / export
    @app.get("/api/reports/{study_id}", dependencies=Auth)
    def report(study_id: str, svc: Svc) -> dict[str, Any]:
        get_study(svc, study_id)
        return svc.report(study_id)

    @app.post("/api/optimization/{study_id}/export", dependencies=Auth, response_model=None)
    def export(study_id: str, body: ExportRequest, svc: Svc) -> JSONResponse | dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.export_configuration(study_id, fmt=body.format, approved_by=body.approved_by)
        except ExportRefused as e:
            return _err(403, "export_refused", str(e))

    # ----------------------------------------------------------------- analytics (train data only)
    Target = Annotated[str, Query(description="'score' or a metric name reported by the trials")]
    MinSamples = Annotated[int, Query(ge=5, le=1000)]
    Seed = Annotated[int, Query(ge=0)]

    def analysis(svc: OptimizationService, study_id: str, kind: str, target: str,
                 min_samples: int, seed: int, refresh: bool) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.analyze(study_id, kind, target=target, min_samples=min_samples, seed=seed,
                               refresh=refresh)
        except (StudyNotAnalysable, ValueError) as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    def _analysis_route(path: str, kind: str, doc: str) -> None:
        def handler(study_id: str, svc: Svc, target: Target = "score",
                    min_samples: MinSamples = 30, seed: Seed = 0,
                    refresh: bool = False) -> dict[str, Any]:
            return analysis(svc, study_id, kind, target, min_samples, seed, refresh)

        handler.__doc__ = doc
        handler.__name__ = f"analysis_{kind}"
        app.get(f"/api/optimization/{{study_id}}/{path}", dependencies=Auth)(handler)

    _analysis_route("parameter-importance", "importance",
                    "Parameter importance (variance explained + permutation importance).")
    _analysis_route("sensitivity", "sensitivity", "Per-parameter sensitivity profiles.")
    _analysis_route("correlations", "correlations", "Parameter/metric correlations and trade-offs.")
    _analysis_route("interactions", "interactions", "Pairwise parameter interactions.")
    _analysis_route("tradeoffs", "tradeoffs", "Pareto front with deterministic explanations.")
    _analysis_route("recommendations", "recommendations",
                    "Grounded, non-causal recommendations linked to supporting trial ids.")

    @app.get("/api/optimization/{study_id}/analyses", dependencies=Auth)
    def list_analyses(study_id: str, svc: Svc, kind: str | None = None) -> dict[str, Any]:
        get_study(svc, study_id)
        items = svc.analytics.list_analyses(study_id, kind)
        return {"total": len(items), "kinds": list(ANALYSIS_KINDS) + ["report"], "items": items}

    @app.get("/api/analyses/{analysis_id}", dependencies=Auth)
    def get_analysis(analysis_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return svc.analytics.get_analysis(analysis_id)
        except KeyError:
            raise ApiError(404, "not_found", f"analysis {analysis_id!r} not found") from None

    @app.post("/api/reports/{study_id}/analytics", dependencies=Auth)
    def generate_analytics_report(study_id: str, svc: Svc, min_samples: MinSamples = 30,
                                  seed: Seed = 0, refresh: bool = False) -> dict[str, Any]:
        get_study(svc, study_id)
        try:
            return svc.analytics_report(study_id, min_samples=min_samples, seed=seed,
                                        refresh=refresh)
        except (StudyNotAnalysable, ValueError) as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    @app.get("/api/reports/{study_id}/analytics", dependencies=Auth)
    def latest_analytics_report(study_id: str, svc: Svc) -> dict[str, Any]:
        get_study(svc, study_id)
        rep = svc.analytics.latest_report(study_id)
        if rep is None:
            raise ApiError(404, "not_found", "no analytics report has been generated for this "
                                              "study; POST to this path to create one")
        return rep

    # ----------------------------------------------------------------- experiment comparisons
    @app.post("/api/comparisons", dependencies=Auth)
    def create_comparison(body: CompareRequest, svc: Svc) -> dict[str, Any]:
        try:
            return svc.compare_evaluations(
                body.baseline_evaluation_id, body.candidate_evaluation_id, seed=body.seed,
                min_pairs=body.min_pairs, confidence=body.confidence,
                regression=body.regression_config, by_category=body.by_category)
        except KeyError as e:
            raise ApiError(404, "not_found", f"evaluation {e.args[0]!r} not found") from None
        except ValueError as e:
            raise ApiError(400, "invalid_request", str(e)) from None

    @app.get("/api/comparisons", dependencies=Auth)
    def list_comparisons(svc: Svc, study_id: str | None = None,
                         limit: Annotated[int, Query(ge=1, le=200)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
        items = svc.analytics.list_comparisons(study_id)
        return {"total": len(items), "items": items[offset:offset + limit]}

    @app.get("/api/comparisons/{comparison_id}", dependencies=Auth)
    def get_comparison(comparison_id: str, svc: Svc) -> dict[str, Any]:
        try:
            return svc.analytics.get_comparison(comparison_id)
        except KeyError:
            raise ApiError(404, "not_found", f"comparison {comparison_id!r} not found") from None

    # ----------------------------------------------------------------- prompt optimization seam
    @app.get("/api/prompt-optimizers", dependencies=Auth)
    def prompt_optimizers() -> dict[str, Any]:
        return {"items": list_prompt_optimizers(),
                "note": "Optimizers evaluate on train/validation only; the holdout is not "
                        "reachable. 'dspy' is an optional extra and a seam only in this milestone."}

    @app.post("/api/prompt-optimizers/select", dependencies=Auth, response_model=None)
    def select_prompt(body: PromptSelectionRequest, svc: Svc) -> JSONResponse | dict[str, Any]:
        try:
            with lock:
                res = svc.select_prompt(body.candidates, optimizer=body.optimizer,
                                        objectives=preset(body.mode), top_n=body.top_n)
        except PromptOptimizerUnavailable as e:
            return _err(501, "optimizer_unavailable", str(e))
        except (ValueError, KeyError) as e:
            raise ApiError(400, "invalid_request", str(e.args[0] if e.args else e)) from None
        return {**res.model_dump(mode="json"),
                "notice": svc.world.notice if svc.simulated else "Live measurements."}

    return app
