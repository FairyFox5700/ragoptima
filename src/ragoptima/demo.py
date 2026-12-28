"""Shared demo definitions used by the CLI and the API (search space, spec building, wiring)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.analytics.regression import RegressionConfig
from ragoptima.optimization.budget import Budget
from ragoptima.optimization.engine import Algorithm
from ragoptima.optimization.objectives import ObjectiveSet, preset
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from ragoptima.persistence.db import Database
from ragoptima.persistence.repository import Repository
from ragoptima.service import OptimizationService, OptimizationSpec
from ragoptima.synthetic.corpus import SyntheticWorld, build_world
from ragoptima.targets import TargetSelection


def demo_search_space() -> SearchSpace:
    """Search space of the legal-RAG demo. Ranges are narrower than the registry's where the
    registry's full range is not interesting for the simulation."""
    return SearchSpace(
        parameters={
            "chunk_size": ParamRange(minimum=300, maximum=1200),
            "chunk_overlap": ParamRange(minimum=0, maximum=200),
            "chunking_strategy": None,
            "retrieval_strategy": None,
            "top_k": ParamRange(minimum=2, maximum=12),
            "bm25_weight": ParamRange(minimum=0.2, maximum=0.8),
            "reranker_enabled": None,
            "reranker_candidate_pool": ParamRange(minimum=10, maximum=30),
            "temperature": ParamRange(minimum=0.0, maximum=0.6),
            "max_output_tokens": ParamRange(minimum=128, maximum=512),
            "system_prompt_version": None,
            "abstention_threshold": ParamRange(minimum=0.0, maximum=0.8),
        },
        grid_points=3,
    )


def build_spec(
    *,
    name: str = "legal-rag-demo",
    algorithm: Algorithm = Algorithm.TPE,
    mode: str | None = "quality_first",
    objectives: ObjectiveSet | None = None,
    search_space: SearchSpace | None = None,
    max_trials: int | None = 30,
    max_seconds: float | None = None,
    max_cost: float | None = None,
    patience: int | None = None,
    seed: int = 0,
    top_n: int = 3,
    max_consecutive_failures: int | None = None,
    regression_config: RegressionConfig | None = None,
    target: TargetSelection | None = None,
) -> OptimizationSpec:
    objs = objectives if objectives is not None else preset(mode or "balanced")
    return OptimizationSpec(
        name=name, algorithm=algorithm, search_space=search_space or demo_search_space(),
        objectives=objs,
        budget=Budget(max_trials=max_trials, max_seconds=max_seconds, max_cost=max_cost,
                      patience=patience, max_consecutive_failures=max_consecutive_failures),
        seed=seed, top_n_for_validation=top_n, regression_config=regression_config,
        target=target,
    )


def make_service(world: SyntheticWorld, database_url: str, data_dir: str | Path,
                 optuna_storage_url: str | None = None,
                 create_schema: bool | None = None) -> OptimizationService:
    """Wire a service. ``create_schema=None`` means: create tables for SQLite (local/dev),
    never for other databases - those are managed by Alembic (``ragoptima db upgrade``)."""
    db = Database(database_url)
    if create_schema is None:
        create_schema = db.is_sqlite
    if create_schema:
        db.create_all()

    def factory(w: SyntheticWorld) -> SyntheticRAGAdapter:
        a = SyntheticRAGAdapter(w)
        a.connect()
        return a

    return OptimizationService(world=world, repo=Repository(db), adapter_factory=factory,
                               optuna_storage_dir=Path(data_dir) / "optuna",
                               optuna_storage_url=optuna_storage_url)


def default_world(seed: int = 7) -> SyntheticWorld:
    return build_world(seed=seed)


def algorithm_choices() -> list[str]:
    return [a.value for a in Algorithm]


__all__: list[str] = ["algorithm_choices", "build_spec", "default_world", "demo_search_space",
                      "make_service"]


def _unused(_: Any) -> None:  # keeps type-checkers quiet about re-exported names
    return None
