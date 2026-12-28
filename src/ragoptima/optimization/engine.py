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
* Trial lifecycle is strict: a suggestion is *pending* until exactly one ``record_result`` /
  ``record_failure``; unknown, repeated or concurrent (second outstanding) calls raise
  :class:`TrialStateError`. Execution is sequential (``max_pending = 1``); parallel trials are
  not implemented.
* *Partial* results (an objective metric missing or non-finite) are recorded - cost counted,
  persisted, flagged ``partial`` - but never reported as best, never cached, and not fed to the
  sampler as an observation. Non-finite metrics are stored as ``None``, never NaN/inf.
* No suggestion is handed out once a stop condition holds (``suggest_trial`` returns ``None``).
* An Optuna trial that was asked but never told (crashed process) is closed on resume, reported
  as ``n_interrupted`` and *not* counted toward the budget (its spend is unknown).
* Resume restores trial counts, spend (including failed trials), the most expensive trial (cost
  projection), patience/failure streaks and elapsed time. Resuming with a different algorithm or
  objective set is refused (:class:`ResumeError`) because stored scores would be inconsistent.
  Engines without native storage (grid) or without a persisted study restore from the system of
  record via :meth:`OptimizationEngine.restore_history`.
"""

from __future__ import annotations

import math
import random
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from typing import Any, ClassVar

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


class TrialStateError(RuntimeError):
    """A trial was recorded/suggested in a state the lifecycle does not allow."""


class ResumeError(RuntimeError):
    """A persisted study cannot be resumed with the given algorithm/objectives."""


def _objectives_fingerprint(objectives: ObjectiveSet) -> str:
    return hash_values(objectives.model_dump(mode="json"))


def _clean_metrics(metrics: Mapping[str, float | None]) -> dict[str, float | None]:
    """Non-finite values become None (missing); non-numeric values are a caller bug."""
    out: dict[str, float | None] = {}
    for k, v in metrics.items():
        if v is None:
            out[k] = None
        elif isinstance(v, bool) or not isinstance(v, int | float):
            raise ValueError(f"metric {k!r} must be a number or None, got {v!r}")
        else:
            out[k] = float(v) if math.isfinite(v) else None
    return out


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
    partial: bool = False
    missing_metrics: list[str] = Field(default_factory=list)


class OptimizationEngine(ABC):
    algorithm: Algorithm
    max_pending: ClassVar[int] = 1  # sequential execution; raise when parallel trials land

    @property
    def pareto_mode(self) -> bool:
        """True only for NSGA-II: genuine multi-objective search returning a Pareto front.
        Other algorithms optimize the weighted, normalized scalar score of the objective set."""
        return self.algorithm == Algorithm.NSGA2

    def __init__(self, registry: ConfigurationRegistry, space: SearchSpace,
                 base_config: Mapping[str, Any], objectives: ObjectiveSet, budget: Budget,
                 seed: int = 0, storage_url: str | None = None, study_name: str = "ragoptima",
                 clock: Callable[[], float] | None = None) -> None:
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
        self.tracker = BudgetTracker(budget) if clock is None else BudgetTracker(budget, clock)
        self.records: list[TrialRecord] = []
        self.n_failed = 0
        self.n_invalid = 0
        self.n_partial = 0
        self.n_interrupted = 0
        self.n_unreadable = 0
        self.warnings: list[str] = []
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

    def _on_failure(self, trial_id: int, reason: str, cost: float) -> None:  # noqa: B027 - optional hook
        """Hook: persist/forward a failed trial."""

    # ------------------------------------------------------------ history / resume
    def restore_history(self, records: Sequence[TrialRecord],
                        failed: Sequence[tuple[int, str, float]] = (),
                        elapsed: float = 0.0) -> None:
        """Rebuild engine state from the system of record (e.g. the repository) when the engine
        has no native persistence. ``failed`` is ``(trial_id, config_hash, cost)`` per failed
        trial. Completed configurations are never re-suggested as new work, trial ids continue
        after the highest id seen, and budget counters are replayed in trial order."""
        events: list[tuple[int, float, float | None, bool]] = []
        for r in records:
            self.records.append(r)
            if r.partial:
                self.n_partial += 1
            else:
                self._seen.setdefault(r.config_hash, dict(r.metrics))
            events.append((r.trial_id, r.cost, r.score if r.feasible else None,
                           r.partial))
        for tid, _h, cost in failed:
            events.append((tid, cost, None, True))
            self.n_failed += 1
        events.sort(key=lambda e: e[0])
        self.tracker.replay((c, sc, f) for _t, c, sc, f in events)
        self.tracker.set_restored_elapsed(elapsed)
        self._after_restore([e[0] for e in events], [h for _t, h, _c in failed])
        self.resumed = bool(events)

    def _after_restore(self, trial_ids: Sequence[int], failed_hashes: Sequence[str]) -> None:  # noqa: B027
        """Hook: engine-specific continuation state after :meth:`restore_history`."""

    def abandon_pending(self, reason: str) -> int:
        """Record every outstanding suggestion as failed (zero cost); returns how many."""
        ids = list(self._pending)
        for tid in ids:
            self.record_failure(tid, reason)
        return len(ids)

    def suggest_trial(self) -> Suggestion | None:
        if len(self._pending) >= self.max_pending:
            raise TrialStateError(
                f"trial(s) {sorted(self._pending)} outstanding: record a result or failure "
                f"first (engine is sequential, max_pending={self.max_pending})")
        if self.should_stop() is not None:
            return None  # budget guarantee: nothing is handed out past a stop condition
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

    def _pending_suggestion(self, trial_id: int) -> Suggestion:
        sugg = self._pending.get(trial_id)
        if sugg is None:
            raise TrialStateError(f"trial {trial_id} is not pending (unknown, already recorded "
                                  "or already failed)")
        return sugg

    def record_result(self, trial_id: int, metrics: Mapping[str, float | None],
                      cost: float = 0.0) -> TrialRecord:
        """Record the outcome of a pending trial. Validation happens before any state changes, so
        a ``ValueError`` (bad cost / non-numeric metric) leaves the trial pending and retryable.
        For a cached suggestion the cached metrics win and the cost is zero."""
        sugg = self._pending_suggestion(trial_id)
        cached = sugg.cached_metrics is not None
        clean = dict(sugg.cached_metrics) if sugg.cached_metrics is not None \
            else _clean_metrics(metrics)
        cost = 0.0 if cached else BudgetTracker._check_cost(cost)
        missing = [o.metric for o in self.objectives.objectives if clean.get(o.metric) is None]
        cres = self.objectives.check_constraints(clean)
        violations = list(cres.violations)
        margins = [min(m, _BIG) for m in cres.margins]
        partial = bool(missing) and not cached
        feasible = cres.feasible
        if partial:
            feasible = False
            violations.insert(0, "partial result: missing objective metric(s) "
                                 + ", ".join(missing))
        rec = TrialRecord(
            trial_id=trial_id, config=sugg.config, config_hash=sugg.config_hash,
            metrics=clean, score=self.objectives.scalar_score(clean), feasible=feasible,
            violations=violations, margins=margins, cost=cost, cached=cached,
            partial=partial, missing_metrics=missing if partial else [],
        )
        self._pending.pop(trial_id)
        self._on_record(rec)
        self.records.append(rec)
        if partial:
            self.n_partial += 1  # not cached: the configuration may be executed again
        else:
            self._seen.setdefault(rec.config_hash, dict(clean))
        self.tracker.record_trial(rec.cost, rec.score if rec.feasible else None, failed=partial)
        return rec

    def record_failure(self, trial_id: int, reason: str, cost: float = 0.0) -> None:
        self._pending_suggestion(trial_id)
        cost = BudgetTracker._check_cost(cost)
        self._pending.pop(trial_id)
        self.n_failed += 1
        self._on_failure(trial_id, reason, cost)
        self.tracker.record_trial(cost, None, failed=True)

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
            "n_invalid": self.n_invalid, "n_partial": self.n_partial,
            "n_interrupted": self.n_interrupted, "n_unreadable": self.n_unreadable,
            "warnings": list(self.warnings),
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
    """Deterministic, shuffled enumeration of a bounded grid. Has no native storage: resume via
    :meth:`restore_history` (the service does this from the repository)."""

    algorithm = Algorithm.GRID

    def initialize(self) -> None:
        configs = self.space.enumerate_grid(self.registry, self.base)  # raises on explosion
        random.Random(self.seed).shuffle(configs)  # fair coverage when budget < grid size
        self._grid = configs
        self._next = 0
        self._ids = 0

    def _after_restore(self, trial_ids: Sequence[int], failed_hashes: Sequence[str]) -> None:
        done = {r.config_hash for r in self.records} | set(failed_hashes)  # attempted == done
        self._grid = [c for c in self._grid if hash_values(c) not in done]
        self._next = 0
        self._ids = max(self._ids, (max(trial_ids) + 1) if trial_ids else 0)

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
        self._next_id = 0  # external trial ids: independent of Optuna's per-study numbers

    # --- sampler / study
    def _sampler(self, offset: int) -> optuna.samplers.BaseSampler:
        seed = self.seed + offset
        if self.algorithm == Algorithm.TPE:
            return optuna.samplers.TPESampler(seed=seed, n_startup_trials=8)
        if self.algorithm == Algorithm.NSGA2:
            return optuna.samplers.NSGAIISampler(seed=seed, population_size=16)
        return optuna.samplers.RandomSampler(seed=seed)

    def _check_resumable(self) -> None:
        attrs = self.study.user_attrs
        algo, fp = attrs.get("ragoptima_algorithm"), attrs.get("ragoptima_objectives")
        if algo is not None and algo != self.algorithm.value:
            raise ResumeError(f"study {self.study_name!r} was created with algorithm {algo!r}; "
                              f"cannot resume it as {self.algorithm.value!r}")
        if fp is not None and fp != _objectives_fingerprint(self.objectives):
            raise ResumeError(f"study {self.study_name!r} was created with a different objective "
                              "set (metrics, directions, bounds, weights or constraints); "
                              "stored trial scores would be inconsistent - start a new study")
        self.study.set_user_attr("ragoptima_algorithm", self.algorithm.value)
        self.study.set_user_attr("ragoptima_objectives", _objectives_fingerprint(self.objectives))

    @staticmethod
    def _record_from_attrs(ext_id: int, ua: Mapping[str, Any]) -> TrialRecord:
        try:
            return TrialRecord(
                trial_id=ext_id, config=ua["config"], config_hash=ua["config_hash"],
                metrics=ua["metrics"], score=ua["score"], feasible=ua["feasible"],
                violations=ua.get("violations", []), margins=ua.get("margins", []),
                cost=ua.get("cost", 0.0), cached=ua.get("cached", False),
                partial=ua.get("partial", False), missing_metrics=ua.get("missing_metrics", []))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"unreadable trial attributes: {e!r}") from e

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
        self._check_resumable()
        interrupted: set[int] = {int(x) for x in self.study.user_attrs.get("interrupted_trials", [])}
        events: list[tuple[int, float, float | None, bool]] = []
        max_id = -1
        for t in sorted(self.study.get_trials(deepcopy=False), key=lambda x: x.number):
            ua = t.user_attrs
            ext = int(ua.get("trial_id", t.number))
            max_id = max(max_id, ext, t.number)
            if t.state == optuna.trial.TrialState.RUNNING:
                # asked but never told: the process died. Close it; its spend is unknown.
                self.study.tell(t.number, state=optuna.trial.TrialState.FAIL)
                interrupted.add(ext)
            elif t.state == optuna.trial.TrialState.COMPLETE:
                try:
                    rec = self._record_from_attrs(ext, ua)
                except ValueError as e:
                    self.n_unreadable += 1
                    self.warnings.append(f"optuna trial {t.number} unreadable ({e}); skipped but "
                                         "counted toward the budget")
                    events.append((ext, 0.0, None, False))
                    continue
                self.records.append(rec)
                self._seen.setdefault(rec.config_hash, rec.metrics)
                events.append((ext, rec.cost, rec.score if rec.feasible else None, False))
            elif t.state == optuna.trial.TrialState.FAIL:
                if ua.get("invalid"):
                    self.n_invalid += 1
                elif ua.get("partial"):
                    try:
                        rec = self._record_from_attrs(ext, ua)
                    except ValueError:
                        self.n_unreadable += 1
                        continue
                    self.records.append(rec)
                    self.n_partial += 1
                    events.append((ext, rec.cost, None, True))
                elif ext not in interrupted:
                    self.n_failed += 1
                    events.append((ext, float(ua.get("cost", 0.0)), None, True))
        self.n_interrupted = len(interrupted)
        if interrupted:
            self.study.set_user_attr("interrupted_trials", sorted(interrupted))
            self.warnings.append(f"{len(interrupted)} trial(s) were interrupted by a crash/restart "
                                 "and are not counted toward the budget")
        self._next_id = max_id + 1
        self.resumed = bool(events or interrupted or self.n_invalid)
        self.tracker.replay(events_to_tuples(events))
        self.tracker.set_restored_elapsed(float(self.study.user_attrs.get("elapsed_seconds", 0.0)))

    def _after_restore(self, trial_ids: Sequence[int], failed_hashes: Sequence[str]) -> None:
        if trial_ids:
            self._next_id = max(self._next_id, max(trial_ids) + 1)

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
        ext = self._next_id
        self._next_id += 1
        trial.set_user_attr("trial_id", ext)
        cfg: dict[str, Any] = dict(self.base)
        for pid in self.space.ordered_parameters(self.registry):
            if not self.registry.is_active(pid, cfg):
                continue
            cfg[pid] = self._suggest_param(trial, self.space.domain(self.registry, pid))
        self._trials[ext] = trial
        return ext, cfg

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
            "partial": rec.partial, "missing_metrics": rec.missing_metrics,
        }.items():
            trial.set_user_attr(k, v)
        if rec.partial:
            # no usable observation: persisted for audit/budget, invisible to the sampler
            self.study.tell(trial, state=optuna.trial.TrialState.FAIL)
        else:
            # Optuna >= 5 API: per-trial constraint values (<= 0 means feasible) steer the sampler.
            for i, margin in enumerate(rec.margins):
                trial.set_constraint(f"c{i}", margin)
            self.study.tell(trial, self._values(rec))
        self.update_study()

    def _on_failure(self, trial_id: int, reason: str, cost: float) -> None:
        trial = self._trials.pop(trial_id, None)
        if trial is not None:
            trial.set_user_attr("reason", reason)
            trial.set_user_attr("cost", cost)
            self.study.tell(trial, state=optuna.trial.TrialState.FAIL)
        self.update_study()

    def update_study(self) -> None:
        self.study.set_user_attr("elapsed_seconds", self.tracker.elapsed)


def events_to_tuples(
        events: Sequence[tuple[int, float, float | None, bool]]
) -> list[tuple[float, float | None, bool]]:
    return [(c, sc, f) for _t, c, sc, f in sorted(events, key=lambda e: e[0])]


def create_engine(algorithm: Algorithm, *, registry: ConfigurationRegistry, space: SearchSpace,
                  base_config: Mapping[str, Any], objectives: ObjectiveSet, budget: Budget,
                  seed: int = 0, storage_url: str | None = None,
                  study_name: str = "ragoptima",
                  clock: Callable[[], float] | None = None) -> OptimizationEngine:
    common: dict[str, Any] = {
        "registry": registry, "space": space, "base_config": base_config,
        "objectives": objectives, "budget": budget, "seed": seed,
        "storage_url": storage_url, "study_name": study_name, "clock": clock,
    }
    if algorithm == Algorithm.GRID:
        return GridEngine(**common)
    return OptunaEngine(algorithm, **common)


__all__ = ["Algorithm", "Direction", "GridEngine", "OptimizationEngine", "OptunaEngine",
           "ResumeError", "Suggestion", "TrialRecord", "TrialStateError", "create_engine"]
