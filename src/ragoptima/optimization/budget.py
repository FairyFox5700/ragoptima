"""Hard budgets and stopping criteria for the optimization loop."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, PositiveFloat, PositiveInt, model_validator


class StopReason(StrEnum):
    MAX_TRIALS = "max_trials"
    MAX_SECONDS = "max_seconds"
    MAX_COST = "max_cost"
    NO_IMPROVEMENT = "no_improvement"
    TARGET_REACHED = "target_reached"
    CANCELLED = "cancelled"
    TOO_MANY_FAILURES = "too_many_failures"
    SEARCH_SPACE_EXHAUSTED = "search_space_exhausted"


class Budget(BaseModel):
    """At least one *hard* limit (trials, seconds or cost) is mandatory: loops are never
    unbounded. ``patience`` and ``target_score`` are soft early-stopping criteria."""

    model_config = ConfigDict(frozen=True)

    max_trials: PositiveInt | None = None
    max_seconds: PositiveFloat | None = None
    max_cost: PositiveFloat | None = None
    patience: PositiveInt | None = None
    min_delta: float = 0.0
    target_score: float | None = None
    # Circuit breaker: stop after this many consecutive failed/unusable trials (e.g. the target
    # application is down) instead of burning the remaining budget on failures.
    max_consecutive_failures: PositiveInt | None = None
    # NOTE: parallel trials are deliberately not modelled yet (sequential execution only).

    @model_validator(mode="after")
    def _needs_hard_limit(self) -> Budget:
        if self.max_trials is None and self.max_seconds is None and self.max_cost is None:
            raise ValueError("at least one hard budget (max_trials, max_seconds, max_cost) is required")
        return self


class BudgetTracker:
    def __init__(self, budget: Budget, clock: Callable[[], float] = time.monotonic) -> None:
        self.budget = budget
        self._clock = clock
        self._start = clock()
        self._restored_elapsed = 0.0
        self.n_trials = 0
        self.spent_cost = 0.0
        self.max_trial_cost = 0.0
        self.best_score: float | None = None
        self._since_improvement = 0
        self._failure_streak = 0
        self._cancelled = False

    @property
    def elapsed(self) -> float:
        return self._restored_elapsed + (self._clock() - self._start)

    def cancel(self) -> None:
        self._cancelled = True

    @staticmethod
    def _check_cost(cost: float) -> float:
        if not isinstance(cost, int | float) or isinstance(cost, bool) or not math.isfinite(cost) \
                or cost < 0:
            raise ValueError(f"cost must be a finite number >= 0, got {cost!r}")
        return float(cost)

    def charge(self, cost: float) -> None:
        """Account for spend outside the trial loop (e.g. the baseline evaluation)."""
        self.spent_cost += self._check_cost(cost)

    def record_trial(self, cost: float, score: float | None, failed: bool = False) -> None:
        """Account for one finished trial. ``score`` is the best-so-far candidate score (None for
        infeasible/failed/partial trials); ``failed`` marks trials that yielded no usable result."""
        cost = self._check_cost(cost)
        self.n_trials += 1
        self.spent_cost += cost
        self.max_trial_cost = max(self.max_trial_cost, cost)
        self._failure_streak = self._failure_streak + 1 if failed else 0
        if score is None:
            self._since_improvement += 1
            return
        if self.best_score is None or score > self.best_score + self.budget.min_delta:
            self._since_improvement = 0
        else:
            self._since_improvement += 1
        if self.best_score is None or score > self.best_score:
            self.best_score = score

    def restore(self, n_trials: int, spent_cost: float, elapsed: float,
                best_score: float | None) -> None:
        self.n_trials = n_trials
        self.spent_cost = spent_cost
        self._restored_elapsed = elapsed
        self.best_score = best_score

    def replay(self, events: Iterable[tuple[float, float | None, bool]]) -> None:
        """Rebuild counters (trials, spend, most expensive trial, patience and failure streaks)
        from persisted history, in trial order: ``(cost, score_or_None, failed)`` per trial.
        Guarantees survive a restart instead of silently resetting."""
        self.n_trials, self.spent_cost, self.max_trial_cost = 0, 0.0, 0.0
        self.best_score, self._since_improvement, self._failure_streak = None, 0, 0
        for cost, score, failed in events:
            self.record_trial(cost, score, failed=failed)

    def set_restored_elapsed(self, elapsed: float) -> None:
        self._restored_elapsed = max(0.0, float(elapsed))

    def should_stop(self) -> StopReason | None:
        b = self.budget
        if self._cancelled:
            return StopReason.CANCELLED
        if b.max_trials is not None and self.n_trials >= b.max_trials:
            return StopReason.MAX_TRIALS
        if b.max_seconds is not None and self.elapsed >= b.max_seconds:
            return StopReason.MAX_SECONDS
        if b.max_cost is not None and self.spent_cost + self.max_trial_cost > b.max_cost:
            # Pessimistic projection: the next trial is assumed to cost as much as the most
            # expensive one seen so far, so the cap is not silently exceeded.
            return StopReason.MAX_COST
        if b.max_consecutive_failures is not None \
                and self._failure_streak >= b.max_consecutive_failures:
            return StopReason.TOO_MANY_FAILURES
        if b.target_score is not None and self.best_score is not None \
                and self.best_score >= b.target_score:
            return StopReason.TARGET_REACHED
        if b.patience is not None and self._since_improvement >= b.patience:
            return StopReason.NO_IMPROVEMENT
        return None
