"""Phase 6: optimizer interface edge cases - duplicate / invalid / partial trials, resume
semantics, and stopping / budget guarantees (including across restarts)."""

from __future__ import annotations

import math

import pytest

from ragoptima.optimization.budget import Budget, BudgetTracker, StopReason
from ragoptima.optimization.engine import (
    Algorithm,
    GridEngine,
    ResumeError,
    TrialStateError,
    create_engine,
)
from ragoptima.optimization.objectives import Direction, Objective, ObjectiveSet
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from tests.test_engines import BASE, MULTI, REG, SINGLE, SPACE, drive, landscape, make


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def url(tmp_path, name="o.db"):
    return f"sqlite:///{(tmp_path / name).as_posix()}"


# ------------------------------------------------------------------ trial state machine
def test_recording_an_unknown_trial_is_a_clear_error():
    e = make(Algorithm.RANDOM, trials=5)
    e.initialize()
    with pytest.raises(TrialStateError, match="not pending"):
        e.record_result(99, landscape(BASE), cost=0.0)
    with pytest.raises(TrialStateError, match="not pending"):
        e.record_failure(99, "boom")


def test_a_trial_cannot_be_recorded_twice():
    e = make(Algorithm.RANDOM, trials=5)
    e.initialize()
    s = e.suggest_trial()
    e.record_result(s.trial_id, landscape(s.config))
    with pytest.raises(TrialStateError):
        e.record_result(s.trial_id, landscape(s.config))
    with pytest.raises(TrialStateError):
        e.record_failure(s.trial_id, "late failure")
    assert e.get_optimization_state()["n_trials"] == 1


def test_engine_is_sequential_and_refuses_a_second_outstanding_suggestion():
    e = make(Algorithm.RANDOM, trials=5)
    e.initialize()
    first = e.suggest_trial()
    with pytest.raises(TrialStateError, match="outstanding"):
        e.suggest_trial()
    e.record_failure(first.trial_id, "x")
    assert e.suggest_trial() is not None


def test_abandon_pending_records_failures_so_the_loop_can_continue():
    e = make(Algorithm.TPE, trials=5)
    e.initialize()
    e.suggest_trial()
    assert e.abandon_pending("operator aborted") == 1
    assert e.get_optimization_state()["n_failed"] == 1
    assert e.suggest_trial() is not None


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf])
def test_invalid_cost_is_rejected_and_trial_stays_pending(bad):
    e = make(Algorithm.RANDOM, trials=5)
    e.initialize()
    s = e.suggest_trial()
    with pytest.raises(ValueError, match="cost"):
        e.record_result(s.trial_id, landscape(s.config), cost=bad)
    with pytest.raises(ValueError, match="cost"):
        e.record_failure(s.trial_id, "x", cost=bad)
    rec = e.record_result(s.trial_id, landscape(s.config), cost=0.01)  # caller may retry
    assert rec.cost == 0.01


def test_non_numeric_metric_value_is_rejected():
    e = make(Algorithm.RANDOM, trials=5)
    e.initialize()
    s = e.suggest_trial()
    with pytest.raises(ValueError, match="quality"):
        e.record_result(s.trial_id, {"quality": "high"}, cost=0)  # type: ignore[dict-item]


# ------------------------------------------------------------------ partial trials
@pytest.mark.parametrize("bad", [None, math.nan, math.inf, -math.inf])
def test_missing_or_non_finite_objective_makes_a_partial_trial(bad):
    e = make(Algorithm.TPE, MULTI, trials=10)
    e.initialize()
    s = e.suggest_trial()
    rec = e.record_result(s.trial_id, {"quality": bad, "cost": 0.004}, cost=0.02)
    assert rec.partial and not rec.feasible and rec.missing_metrics == ["quality"]
    assert rec.metrics["quality"] is None  # never stores NaN/inf
    assert any("quality" in v for v in rec.violations)
    st = e.get_optimization_state()
    assert st["n_partial"] == 1 and st["n_trials"] == 1
    assert st["spent_cost"] == pytest.approx(0.02)  # partial work still costs
    assert e.get_best_trials() == []  # never reported as a best/Pareto trial


def test_partial_trials_are_not_cached_and_do_not_poison_the_search():
    sp = SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "sparse"])})
    e = make(Algorithm.RANDOM, trials=20, space=sp)
    e.initialize()
    s = e.suggest_trial()
    e.record_result(s.trial_id, {"quality": None}, cost=0)
    executed_again = False
    for _ in range(8):  # the partial configuration is offered again and must be executed
        s2 = e.suggest_trial()
        if s2.config_hash == s.config_hash and not executed_again:
            assert s2.cached_metrics is None  # partial results are never served from cache
            executed_again = True
        e.record_result(s2.trial_id, s2.cached_metrics or landscape(s2.config), cost=0)
    assert executed_again
    assert e.get_best_trials()


def test_partial_trial_with_missing_constraint_metric_is_infeasible_not_partial():
    from ragoptima.optimization.objectives import Constraint
    objs = ObjectiveSet(
        objectives=[Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1)],
        constraints=[Constraint(metric="cost", op="<=", threshold=0.01)])
    e = make(Algorithm.RANDOM, objs, trials=5)
    e.initialize()
    s = e.suggest_trial()
    rec = e.record_result(s.trial_id, {"quality": 0.9, "cost": None}, cost=0)
    assert not rec.partial and not rec.feasible and "cost" in rec.violations[0]


def test_partial_trials_survive_restart_and_count_toward_the_budget(tmp_path):
    u = url(tmp_path)
    e1 = make(Algorithm.TPE, MULTI, trials=4, storage=u, name="p")
    e1.initialize()
    s = e1.suggest_trial()
    e1.record_result(s.trial_id, {"quality": None, "cost": 0.0}, cost=0.0)
    e2 = make(Algorithm.TPE, MULTI, trials=4, storage=u, name="p")
    e2.initialize()
    st = e2.get_optimization_state()
    assert st["n_partial"] == 1 and st["n_trials"] == 1 and st["n_failed"] == 0
    assert drive(e2) == 3  # 4 - 1


# ------------------------------------------------------------------ stopping / budget guarantees
def test_no_suggestion_is_ever_handed_out_after_a_stop_condition():
    e = make(Algorithm.RANDOM, trials=3)
    e.initialize()
    drive(e)
    assert e.should_stop() == StopReason.MAX_TRIALS
    assert e.suggest_trial() is None


def test_cancel_before_the_first_suggestion():
    e = make(Algorithm.TPE, trials=10)
    e.initialize()
    e.cancel()
    assert e.suggest_trial() is None
    assert e.should_stop() == StopReason.CANCELLED


def test_consecutive_failures_trip_a_circuit_breaker():
    e = make(Algorithm.RANDOM, trials=50, max_consecutive_failures=3)
    e.initialize()
    for i in range(3):
        assert e.should_stop() is None, i
        s = e.suggest_trial()
        e.record_failure(s.trial_id, "backend down")
    assert e.should_stop() == StopReason.TOO_MANY_FAILURES
    assert e.suggest_trial() is None


def test_a_success_resets_the_failure_streak():
    t = BudgetTracker(Budget(max_trials=50, max_consecutive_failures=2), clock=FakeClock())
    t.record_trial(0, None, failed=True)
    t.record_trial(0, 0.5)
    t.record_trial(0, None, failed=True)
    assert t.should_stop() is None
    t.record_trial(0, None, failed=True)
    assert t.should_stop() == StopReason.TOO_MANY_FAILURES


def test_budget_tracker_rejects_invalid_costs():
    t = BudgetTracker(Budget(max_trials=3), clock=FakeClock())
    for bad in (-1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match="cost"):
            t.record_trial(bad, 0.1)
        with pytest.raises(ValueError, match="cost"):
            t.charge(bad)


def test_seconds_budget_stops_the_engine_with_an_injected_clock():
    clock = FakeClock()
    e = create_engine(Algorithm.RANDOM, registry=REG, space=SPACE, base_config=BASE,
                      objectives=SINGLE, budget=Budget(max_seconds=10), seed=1, clock=clock)
    e.initialize()
    s = e.suggest_trial()
    e.record_result(s.trial_id, landscape(s.config))
    clock.t += 11
    assert e.should_stop() == StopReason.MAX_SECONDS
    assert e.suggest_trial() is None


def test_cached_duplicates_count_toward_max_trials_but_cost_nothing():
    sp = SearchSpace(parameters={"retrieval_strategy": ParamRange(choices=["dense", "sparse"])})
    e = make(Algorithm.RANDOM, trials=12, space=sp)
    e.initialize()
    while e.should_stop() is None:
        s = e.suggest_trial()
        if s is None:
            break
        e.record_result(s.trial_id, s.cached_metrics or landscape(s.config), cost=0.5)
    st = e.get_optimization_state()
    assert st["n_trials"] <= 12 and st["n_cached"] >= 1
    assert st["spent_cost"] == pytest.approx(0.5 * (st["n_trials"] - st["n_cached"]))


def test_cost_cap_holds_across_a_restart_including_failed_trial_spend(tmp_path):
    u = url(tmp_path)
    b = Budget(max_cost=0.10)

    def mk():
        return create_engine(Algorithm.RANDOM, registry=REG, space=SPACE, base_config=BASE,
                             objectives=SINGLE, budget=b, seed=2, storage_url=u, study_name="c")
    e1 = mk()
    e1.initialize()
    s = e1.suggest_trial()
    e1.record_failure(s.trial_id, "timeout", cost=0.04)
    s = e1.suggest_trial()
    e1.record_result(s.trial_id, landscape(s.config), cost=0.03)
    e2 = mk()
    e2.initialize()
    st = e2.get_optimization_state()
    assert st["spent_cost"] == pytest.approx(0.07)  # failed spend is not forgotten
    # most expensive trial so far (0.04) is projected: 0.07 + 0.04 > 0.10 -> stop
    assert e2.should_stop() == StopReason.MAX_COST
    assert e2.suggest_trial() is None


def test_patience_state_survives_a_restart(tmp_path):
    u = url(tmp_path)
    b = Budget(max_trials=50, patience=3)

    def mk():
        return create_engine(Algorithm.RANDOM, registry=REG, space=SPACE, base_config=BASE,
                             objectives=SINGLE, budget=b, seed=2, storage_url=u, study_name="pat")
    e1 = mk()
    e1.initialize()
    scores = iter([0.9, 0.5, 0.5, 0.5])
    for _ in range(4):
        s = e1.suggest_trial()
        e1.record_result(s.trial_id, {"quality": next(scores)})
    assert e1.should_stop() == StopReason.NO_IMPROVEMENT
    e2 = mk()
    e2.initialize()
    assert e2.should_stop() == StopReason.NO_IMPROVEMENT


def test_elapsed_time_survives_a_restart(tmp_path):
    u = url(tmp_path)
    clock = FakeClock()

    def mk():
        return create_engine(Algorithm.RANDOM, registry=REG, space=SPACE, base_config=BASE,
                             objectives=SINGLE, budget=Budget(max_seconds=30), seed=2,
                             storage_url=u, study_name="el", clock=clock)
    e1 = mk()
    e1.initialize()
    clock.t += 25
    s = e1.suggest_trial()
    e1.record_result(s.trial_id, landscape(s.config))  # persists elapsed
    e2 = mk()
    e2.initialize()
    clock.t += 6
    assert e2.should_stop() == StopReason.MAX_SECONDS


# ------------------------------------------------------------------ resume semantics
def test_interrupted_trial_is_closed_reported_and_ids_never_collide(tmp_path):
    u = url(tmp_path)
    e1 = make(Algorithm.TPE, trials=6, storage=u, name="i")
    e1.initialize()
    first = e1.suggest_trial()  # crash: never told
    e2 = make(Algorithm.TPE, trials=6, storage=u, name="i")
    e2.initialize()
    st = e2.get_optimization_state()
    assert st["n_interrupted"] == 1 and st["n_trials"] == 0 and st["resumed"] is True
    s = e2.suggest_trial()
    assert s.trial_id != first.trial_id
    e2.record_result(s.trial_id, landscape(s.config))
    e3 = make(Algorithm.TPE, trials=6, storage=u, name="i")
    e3.initialize()
    assert e3.get_optimization_state()["n_interrupted"] == 1  # still reported, not double counted


def test_resuming_with_a_different_algorithm_is_refused(tmp_path):
    u = url(tmp_path)
    e1 = make(Algorithm.TPE, trials=3, storage=u, name="a")
    e1.initialize()
    drive(e1)
    with pytest.raises(ResumeError, match="algorithm"):
        e2 = make(Algorithm.RANDOM, trials=6, storage=u, name="a")
        e2.initialize()


def test_resuming_with_different_objectives_is_refused(tmp_path):
    u = url(tmp_path)
    e1 = make(Algorithm.TPE, SINGLE, trials=3, storage=u, name="o")
    e1.initialize()
    drive(e1)
    other = ObjectiveSet(objectives=[
        Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=2)])
    with pytest.raises(ResumeError, match="objective"):
        make(Algorithm.TPE, other, trials=6, storage=u, name="o").initialize()
    with pytest.raises(ResumeError):  # single -> multi objective changes the study directions
        make(Algorithm.TPE, MULTI, trials=6, storage=u, name="o").initialize()


def test_unreadable_completed_trial_is_skipped_but_still_counts_toward_the_budget(tmp_path):
    import optuna
    u = url(tmp_path)
    e1 = make(Algorithm.TPE, trials=6, storage=u, name="bad")
    e1.initialize()
    drive(e1)
    foreign = optuna.load_study(study_name="bad", storage=u)
    foreign.add_trial(optuna.trial.create_trial(value=0.5))  # no ragoptima attributes
    e2 = make(Algorithm.TPE, trials=8, storage=u, name="bad")
    e2.initialize()
    st = e2.get_optimization_state()
    assert st["n_unreadable"] == 1 and len(e2.records) == 6
    assert any("unreadable" in w for w in st["warnings"])
    assert drive(e2) == 1  # 8 - 6 records - 1 unreadable


def test_invalid_draw_count_is_restored(tmp_path):
    u = url(tmp_path)
    sp = SearchSpace(parameters={"chunk_size": ParamRange(minimum=200, maximum=300),
                                 "chunk_overlap": ParamRange(minimum=0, maximum=300)})
    e1 = make(Algorithm.RANDOM, trials=6, storage=u, name="inv", space=sp)
    e1.initialize()
    drive(e1)
    n_inv = e1.get_optimization_state()["n_invalid"]
    assert n_inv > 0  # overlap >= chunk_size is rejected by the registry, never executed
    e2 = make(Algorithm.RANDOM, trials=7, storage=u, name="inv", space=sp)
    e2.initialize()
    assert e2.get_optimization_state()["n_invalid"] == n_inv


# ------------------------------------------------------------------ grid resume (no native storage)
def test_grid_engine_resumes_from_history_without_repeating_or_colliding_ids():
    sp = SearchSpace(parameters={"top_k": ParamRange(minimum=1, maximum=3),
                                 "retrieval_strategy": ParamRange(choices=["dense", "hybrid"])})
    e1 = make(Algorithm.GRID, trials=100, space=sp, seed=4)
    e1.initialize()
    for _ in range(3):
        s = e1.suggest_trial()
        e1.record_result(s.trial_id, landscape(s.config), cost=0.01)
    e2 = make(Algorithm.GRID, trials=100, space=sp, seed=4)
    assert isinstance(e2, GridEngine)
    e2.initialize()
    e2.restore_history(e1.records)
    assert e2.resumed and e2.get_optimization_state()["n_trials"] == 3
    new = []
    while e2.should_stop() is None:
        s = e2.suggest_trial()
        if s is None:
            break
        new.append(s)
        e2.record_result(s.trial_id, landscape(s.config))
    old_hashes = {r.config_hash for r in e1.records}
    assert len(new) == 3 and not ({s.config_hash for s in new} & old_hashes)
    assert {s.trial_id for s in new}.isdisjoint({r.trial_id for r in e1.records})
    assert e2.should_stop() == StopReason.SEARCH_SPACE_EXHAUSTED


def test_optuna_engine_restore_history_offsets_trial_ids_and_dedups():
    e1 = make(Algorithm.RANDOM, trials=10, seed=1)
    e1.initialize()
    drive(e1)
    e2 = make(Algorithm.RANDOM, trials=14, seed=1, name="fresh")
    e2.initialize()
    e2.restore_history(e1.records)
    s = e2.suggest_trial()
    assert s.trial_id >= 10  # does not reuse ids already in the system of record
    e2.record_result(s.trial_id, s.cached_metrics or landscape(s.config))
    assert e2.get_optimization_state()["n_trials"] == 11
    assert drive(e2) == 3
