"""Optimization engines behind one interface.

* :class:`OptunaEngine` - random (``RandomSampler``), TPE (``TPESampler``) and NSGA-II
  (``NSGAIISampler``) via Optuna, with optional persistent storage so studies resume after a
  restart.
* :class:`GridEngine` - deterministic enumeration of a bounded grid.

Contract (spec section 10): ``initialize / suggest_trial / record_result / update_study /
get_best_trials / get_optimization_state / should_stop``.

Behaviour worth knowing
-----------------------
* Suggestions are validated against the registry (cross-parameter constraints); invalid ones are
  recorded as *invalid* and re-drawn, never executed.
* A suggestion identical to an already evaluated configuration is returned with
  ``cached_metrics`` set: the caller must not re-execute it. It still counts toward ``max_trials``
  (guarantees termination) but costs nothing.
* Constraint-violating trials are fed to the sampler (Optuna ``constraints_func``) but never
  returned by :meth:`get_best_trials`.
* An Optuna trial that was asked but never told (crashed process) is *not* counted after restart.
* Parallel trials are not implemented; execution is sequential.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

import optuna
from pydantic import BaseModel, Field

from ragoptima.analytics.pareto import pareto_front
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.config.snapshot import hash_values
from ragoptima.optimization.budget import Budget, BudgetTracker, StopReason
from ragoptima.optimization.objectives import Direction, ObjectiveSet
from ragoptima.optimization.search_space import Domain, SearchSpace

optuna.logging.set_verbosity(optuna.logging.WARNING)

MAX_REDRAWS = 100
MAX_DUPLICATE_STREAK = 50  # consecutive already-evaluated draws => search space is exhausted
_BIG = 1e9


class Algorithm(StrEnum):
    RANDOM = "random"
    GRID = "grid"
    TPE = "tpe"
    NSGA2 = "nsga2"


class Suggestion(BaseModel):
    trial_id: int
    config: dict[str, Any]
    config_hash: str
    cached_metrics: dict[str, float | None] | None = None


class TrialRecord(BaseModel):
    trial_id: int
    config: dict[str, Any]
    config_hash: str
    metrics: dict[str, float | None]
    score: float
    feasible: bool
    violations: list[str] = Field(default_factory=list)
    margins: list[float] = Field(default_factory=list)
    cost: float = 0.0
    cached: bool = False


class OptimizationEngine(ABC):
    algorithm: Algorithm

    @property
    def pareto_mode(self) -> bool:
        """True only for NSGA-II: genuine multi-objective search returning a Pareto front.
        Other algorithms optimize the weighted, normalized scalar score of the objective set."""
        return self.algorithm == Algorithm.NSGA2

    def __init__(self, registry: ConfigurationRegistry, space: SearchSpace,
                 base_config: Mapping[str, Any], objectives: ObjectiveSet, budget: Budget,
                 seed: int = 0, storage_url: str | None = None, study_name: str = "ragoptima") -> None:
        errors = space.validate(registry)
        if errors:
            raise ValueError("invalid search space: " + "; ".join(errors))
        self.registry = registry
        self.space = space
        self.base = registry.normalize(base_config)
        self.objectives = objectives
        self.budget = budget
        self.seed = seed
        self.storage_url = storage_url
        self.study_name = study_name
        self.tracker = BudgetTracker(budget)
        self.records: list[TrialRecord] = []
        self.n_failed = 0
        self.n_invalid = 0
        self.resumed = False
        self._seen: dict[str, dict[str, float | None]] = {}
        self._pending: dict[int, Suggestion] = {}
        self._dup_streak = 0
        self._exhausted = False

    # ------------------------------------------------------------ interface
    @abstractmethod
    def initialize(self) -> None: ...

    @abstractmethod
    def _draw(self) -> tuple[int, dict[str, Any]] | None:
        """Return (trial_id, config) or None when no candidate remains. May raise on invalid."""

    def _reject(self, trial_id: int, reason: str) -> None:  # noqa: B027 - optional hook
        """Hook: an engine-drawn configuration was invalid."""

    def _on_record(self, rec: TrialRecord) -> None:  # noqa: B027 - optional hook
        """Hook: persist/forward a completed trial."""

    def _on_failure(self, trial_id: int, reason: str) -> None:  # noqa: B027 - optional hook
        """Hook: persist/forward a failed trial."""

    def suggest_trial(self) -> Suggestion | None:
        for _ in range(MAX_REDRAWS):
            drawn = self._draw()
            if drawn is None:
                return None
            trial_id, cfg = drawn
            cfg = self.registry.normalize(cfg)
            res = self.registry.validate(cfg)
            if not res.valid:
                self.n_invalid += 1
                self._reject(trial_id, "; ".join(res.errors))
                continue
            h = hash_values(cfg)
            cached = self._seen.get(h)
            self._dup_streak = self._dup_streak + 1 if cached is not None else 0
            if self._dup_streak > MAX_DUPLICATE_STREAK:
                self._exhausted = True  # every recent draw was already evaluated
                self._reject(trial_id, "search space exhausted (duplicate streak)")
                return None
            s = Suggestion(trial_id=trial_id, config=cfg, config_hash=h, cached_metrics=cached)
            self._pending[trial_id] = s
            return s
        raise RuntimeError(f"could not draw a valid configuration in {MAX_REDRAWS} attempts; "
                           "check the search space against the registry constraints")

    def record_result(self, trial_id: int, metrics: Mapping[str, float | None], cost: float = 0.0) -> TrialRecord:
        sugg = self._pending.pop(trial_id)
        cached = sugg.cached_metrics is not None
        cres = self.objectives.check_constraints(metrics)
        score = self.objectives.scalar_score(metrics)
        rec = TrialRecord(
            trial_id=trial_id, config=sugg.config, config_hash=sugg.config_hash,
            metrics=dict(metrics), score=score, feasible=cres.feasible,
            violations=cres.violations, margins=[min(m, _BIG) for m in cres.margins],
            cost=0.0 if cached else cost, cached=cached,
        )
        self._on_record(rec)
        self.records.append(rec)
        self._seen.setdefault(rec.config_hash, dict(metrics))
        self.tracker.record_trial(rec.cost, rec.score if rec.feasible else None)
        return rec

    def record_failure(self, trial_id: int, reason: str, cost: float = 0.0) -> None:
        self._pending.pop(trial_id, None)
        self.n_failed += 1
        self._on_failure(trial_id, reason)
        self.tracker.record_trial(cost, None)

    def update_study(self) -> None:  # noqa: B027 - optional hook
        """Flush any engine-side state (no-op for engines that persist eagerly)."""

    def get_best_trials(self, n: int = 5) -> list[TrialRecord]:
        feasible: list[TrialRecord] = []
        seen: set[str] = set()
        for r in self.records:
            if r.feasible and r.config_hash not in seen:
                seen.add(r.config_hash)
                feasible.append(r)
        if not self.pareto_mode:
            return sorted(feasible, key=lambda r: (-r.score, r.trial_id))[:n]
        vecs = [self.objectives.vector(r.metrics) for r in feasible]
        front = [feasible[i] for i in pareto_front(vecs, self.objectives.directions)]
        return sorted(front, key=lambda r: (-r.score, r.trial_id))

    def get_optimization_state(self) -> dict[str, Any]:
        return {
            "algorithm": self.algorithm.value, "study_name": self.study_name,
            "n_trials": len(self.records), "n_failed": self.n_failed,
            "n_invalid": self.n_invalid,
            "n_feasible": sum(1 for r in self.records if r.feasible),
            "n_cached": sum(1 for r in self.records if r.cached),
            "strategy": "pareto" if self.pareto_mode else "scalarized",
            "objectives": self.objectives.metrics,
            "spent_cost": self.tracker.spent_cost, "elapsed_seconds": self.tracker.elapsed,
            "best_score": self.tracker.best_score, "resumed": self.resumed,
            "stop_reason": (r.value if (r := self.should_stop()) else None),
        }

    def should_stop(self) -> StopReason | None:
        reason = self.tracker.should_stop()
        if reason is None and self._exhausted:
            return StopReason.SEARCH_SPACE_EXHAUSTED
        return reason

    def cancel(self) -> None:
        self.tracker.cancel()

    def estimated_trials(self) -> int | None:
        return self.budget.max_trials


class GridEngine(OptimizationEngine):
    algorithm = Algorithm.GRID

    def initialize(self) -> None:
        configs = self.space.enumerate_grid(self.registry, self.base)  # raises on explosion
        random.Random(self.seed).shuffle(configs)  # fair coverage when budget < grid size
        self._grid = configs
        self._next = 0
        self._ids = 0

    def estimated_trials(self) -> int | None:
        n = len(self._grid)
        return min(n, self.budget.max_trials) if self.budget.max_trials else n

    def _draw(self) -> tuple[int, dict[str, Any]] | None:
        if self._next >= len(self._grid):
            return None
        cfg = self._grid[self._next]
        self._next += 1
        self._ids += 1
        return self._ids - 1, cfg

    def should_stop(self) -> StopReason | None:
        reason = super().should_stop()
        if reason is None and self._next >= len(self._grid) and not self._pending:
            return StopReason.SEARCH_SPACE_EXHAUSTED
        return reason


class OptunaEngine(OptimizationEngine):
    def __init__(self, algorithm: Algorithm, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.algorithm = algorithm
        self._multi = algorithm == Algorithm.NSGA2
        if self._multi and len(self.objectives.objectives) < 2:
            raise ValueError("NSGA-II needs multiple objectives; use tpe or random for a "
                             "single-objective search")
        self._trials: dict[int, optuna.trial.Trial] = {}

    # --- sampler / study
    def _sampler(self, offset: int) -> optuna.samplers.BaseSampler:
        seed = self.seed + offset
        if self.algorithm == Algorithm.TPE:
            return optuna.samplers.TPESampler(seed=seed, n_startup_trials=8)
        if self.algorithm == Algorithm.NSGA2:
            return optuna.samplers.NSGAIISampler(seed=seed, population_size=16)
        return optuna.samplers.RandomSampler(seed=seed)

    def initialize(self) -> None:
        direction_map = {
            Direction.MAXIMIZE: optuna.study.StudyDirection.MAXIMIZE,
            Direction.MINIMIZE: optuna.study.StudyDirection.MINIMIZE,
        }
        directions = ([direction_map[d] for d in self.objectives.directions] if self._multi
                      else [optuna.study.StudyDirection.MAXIMIZE])
        existing = 0
        if self.storage_url:
            try:
                prior = optuna.load_study(study_name=self.study_name, storage=self.storage_url)
                existing = len(prior.get_trials(deepcopy=False))
            except KeyError:
                existing = 0
        self.study = optuna.create_study(
            study_name=self.study_name, storage=self.storage_url, directions=directions,
            sampler=self._sampler(existing), load_if_exists=bool(self.storage_url),
        )
        done = [t for t in self.study.get_trials(deepcopy=False)
                if t.state == optuna.trial.TrialState.COMPLETE]
        failed = [t for t in self.study.get_trials(deepcopy=False)
                  if t.state == optuna.trial.TrialState.FAIL and not t.user_attrs.get("invalid")]
        for t in done:
            ua = t.user_attrs
            rec = TrialRecord(
                trial_id=t.number, config=ua["config"], config_hash=ua["config_hash"],
                metrics=ua["metrics"], score=ua["score"], feasible=ua["feasible"],
                violations=ua.get("violations", []), margins=ua.get("margins", []),
                cost=ua.get("cost", 0.0), cached=ua.get("cached", False),
            )
            self.records.append(rec)
            self._seen.setdefault(rec.config_hash, rec.metrics)
        self.n_failed = len(failed)
        self.resumed = bool(done or failed)
        best = [r.score for r in self.records if r.feasible]
        self.tracker.restore(
            n_trials=len(done) + len(failed),
            spent_cost=sum(r.cost for r in self.records),
            elapsed=float(self.study.user_attrs.get("elapsed_seconds", 0.0)),
            best_score=max(best) if best else None,
        )

    # --- drawing
    def _suggest_param(self, trial: optuna.trial.Trial, dom: Domain) -> Any:
        pid = dom.param.id
        if dom.kind == "categorical":
            assert dom.choices is not None
            return trial.suggest_categorical(pid, list(dom.choices))
        assert dom.low is not None and dom.high is not None
        if dom.kind == "int":
            return trial.suggest_int(pid, int(dom.low), int(dom.high), step=int(dom.step or 1))
        v = trial.suggest_float(pid, dom.low, dom.high, step=dom.step)
        return round(v, 10)

    def _draw(self) -> tuple[int, dict[str, Any]] | None:
        trial = self.study.ask()
        cfg: dict[str, Any] = dict(self.base)
        for pid in self.space.ordered_parameters(self.registry):
            if not self.registry.is_active(pid, cfg):
                continue
            cfg[pid] = self._suggest_param(trial, self.space.domain(self.registry, pid))
        self._trials[trial.number] = trial
        return trial.number, cfg

    def _reject(self, trial_id: int, reason: str) -> None:
        trial = self._trials.pop(trial_id)
        trial.set_user_attr("invalid", True)
        trial.set_user_attr("reason", reason)
        self.study.tell(trial, state=optuna.trial.TrialState.FAIL)

    def _values(self, rec: TrialRecord) -> list[float]:
        if self._multi:
            return self.objectives.vector(rec.metrics)
        return [rec.score]

    def _on_record(self, rec: TrialRecord) -> None:
        trial = self._trials.pop(rec.trial_id)
        for k, v in {
            "config": rec.config, "config_hash": rec.config_hash, "metrics": rec.metrics,
            "score": rec.score, "feasible": rec.feasible, "violations": rec.violations,
            "margins": rec.margins, "cost": rec.cost, "cached": rec.cached,
        }.items():
            trial.set_user_attr(k, v)
        # Optuna >= 5 API: per-trial constraint values (<= 0 means feasible) steer the sampler.
        for i, margin in enumerate(rec.margins):
            trial.set_constraint(f"c{i}", margin)
        self.study.tell(trial, self._values(rec))
        self.update_study()

    def _on_failure(self, trial_id: int, reason: str) -> None:
        trial = self._trials.pop(trial_id, None)
        if trial is not None:
            trial.set_user_attr("reason", reason)
            self.study.tell(trial, state=optuna.trial.TrialState.FAIL)

    def update_study(self) -> None:
        self.study.set_user_attr("elapsed_seconds", self.tracker.elapsed)


def create_engine(algorithm: Algorithm, *, registry: ConfigurationRegistry, space: SearchSpace,
                  base_config: Mapping[str, Any], objectives: ObjectiveSet, budget: Budget,
                  seed: int = 0, storage_url: str | None = None,
                  study_name: str = "ragoptima") -> OptimizationEngine:
    if algorithm == Algorithm.GRID:
        return GridEngine(
            registry=registry,
            space=space,
            base_config=base_config,
            objectives=objectives,
            budget=budget,
            seed=seed,
            storage_url=storage_url,
            study_name=study_name,
        )
    return OptunaEngine(
        algorithm,
        registry=registry,
        space=space,
        base_config=base_config,
        objectives=objectives,
        budget=budget,
        seed=seed,
        storage_url=storage_url,
        study_name=study_name,
    )


__all__ = ["Algorithm", "Direction", "GridEngine", "OptimizationEngine", "OptunaEngine",
           "Suggestion", "TrialRecord", "create_engine"]
