"""Slice 6: budgets and stopping criteria."""

import pytest
from pydantic import ValidationError

from ragoptima.optimization.budget import Budget, BudgetTracker, StopReason


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_budget_requires_at_least_one_hard_limit():
    with pytest.raises(ValidationError):
        Budget()  # an optimization loop must never be unbounded
    Budget(max_trials=3)


def test_budget_rejects_non_positive_limits():
    with pytest.raises(ValidationError):
        Budget(max_trials=0)
    with pytest.raises(ValidationError):
        Budget(max_trials=5, max_seconds=-1)


def test_stops_at_max_trials():
    t = BudgetTracker(Budget(max_trials=3), clock=FakeClock())
    for _ in range(3):
        assert t.should_stop() is None
        t.record_trial(cost=0.0, score=1.0)
    assert t.should_stop() == StopReason.MAX_TRIALS


def test_stops_at_max_seconds():
    clock = FakeClock()
    t = BudgetTracker(Budget(max_trials=100, max_seconds=60), clock=clock)
    assert t.should_stop() is None
    clock.t += 59.9
    assert t.should_stop() is None
    clock.t += 0.2
    assert t.should_stop() == StopReason.MAX_SECONDS


def test_cost_budget_is_never_exceeded_projected_with_largest_trial_cost():
    t = BudgetTracker(Budget(max_cost=1.0), clock=FakeClock())
    assert t.should_stop() is None  # nothing observed yet: first trial may run
    t.record_trial(cost=0.4, score=0.1)
    assert t.should_stop() is None  # 0.4 spent + 0.4 projected <= 1.0
    t.record_trial(cost=0.4, score=0.2)
    # 0.8 spent + 0.4 projected = 1.2 > 1.0 -> must stop *before* running a trial that may overshoot
    assert t.should_stop() == StopReason.MAX_COST
    assert t.spent_cost == pytest.approx(0.8)


def test_initial_spend_such_as_baseline_counts_against_cost_budget():
    t = BudgetTracker(Budget(max_cost=1.0), clock=FakeClock())
    t.charge(0.95)
    t.record_trial(cost=0.03, score=0.0)  # 0.98 spent + 0.03 projected > 1.0
    assert t.should_stop() == StopReason.MAX_COST


def test_no_improvement_patience():
    t = BudgetTracker(Budget(max_trials=100, patience=3, min_delta=0.01), clock=FakeClock())
    t.record_trial(cost=0, score=0.5)
    t.record_trial(cost=0, score=0.505)  # < min_delta improvement
    t.record_trial(cost=0, score=0.4)
    assert t.should_stop() is None
    t.record_trial(cost=0, score=0.3)
    assert t.should_stop() == StopReason.NO_IMPROVEMENT


def test_improvement_resets_patience():
    t = BudgetTracker(Budget(max_trials=100, patience=2, min_delta=0.01), clock=FakeClock())
    t.record_trial(cost=0, score=0.5)
    t.record_trial(cost=0, score=0.4)
    t.record_trial(cost=0, score=0.6)
    t.record_trial(cost=0, score=0.4)
    assert t.should_stop() is None


def test_target_score_reached():
    t = BudgetTracker(Budget(max_trials=100, target_score=0.9), clock=FakeClock())
    t.record_trial(cost=0, score=0.8)
    assert t.should_stop() is None
    t.record_trial(cost=0, score=0.91)
    assert t.should_stop() == StopReason.TARGET_REACHED


def test_cancellation_takes_priority():
    t = BudgetTracker(Budget(max_trials=100), clock=FakeClock())
    t.cancel()
    assert t.should_stop() == StopReason.CANCELLED


def test_restore_from_previous_run_continues_counts():
    t = BudgetTracker(Budget(max_trials=5), clock=FakeClock())
    t.restore(n_trials=4, spent_cost=0.2, elapsed=10.0, best_score=0.7)
    assert t.should_stop() is None
    t.record_trial(cost=0.1, score=0.6)
    assert t.should_stop() == StopReason.MAX_TRIALS
    assert t.best_score == 0.7


def test_elapsed_includes_restored_time():
    clock = FakeClock()
    t = BudgetTracker(Budget(max_seconds=30), clock=clock)
    t.restore(n_trials=0, spent_cost=0, elapsed=29.0, best_score=None)
    clock.t += 2
    assert t.should_stop() == StopReason.MAX_SECONDS
