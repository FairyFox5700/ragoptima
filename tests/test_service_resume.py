"""Phase 6: service-level resume robustness (crash reconciliation, engines without native
storage) and single-use holdout across resumed/finalized studies."""

from __future__ import annotations

import pytest

from ragoptima.optimization.budget import Budget
from ragoptima.optimization.engine import Algorithm, TrialRecord
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from ragoptima.service import ExportRefused
from tests.test_service import make_service, spec, world  # noqa: F401  (fixture re-export)

GRID_SPACE = SearchSpace(parameters={
    "top_k": ParamRange(choices=[3, 5, 8]),
    "reranker_enabled": None,
}, grid_points=3)


def test_resume_reconciles_a_trial_the_optimizer_recorded_but_the_repository_lost(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    original = svc.repo.add_trial
    calls = {"n": 0}

    def crashing_add_trial(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("process killed between optimizer tell and DB write")
        return original(*a, **kw)

    svc.repo.add_trial = crashing_add_trial  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="killed"):
        svc.run_optimization(spec(budget=Budget(max_trials=4)))
    study_id = svc.repo.list_studies()[0]["id"]
    assert svc.repo.count_trials(study_id) == 2  # third trial is in Optuna storage only

    svc2, _ = make_service(world, tmp_path)  # restarted process
    svc2.resume_study(study_id, budget=Budget(max_trials=6))
    numbers = [t["number"] for t in svc2.repo.list_trials(study_id)]
    assert len(numbers) == len(set(numbers)) == 6  # reconciled, no gaps, no duplicates
    assert numbers == sorted(numbers)


def test_grid_study_resumes_without_repeating_configurations_or_colliding_ids(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec(algorithm=Algorithm.GRID, search_space=GRID_SPACE,
                                    budget=Budget(max_trials=3)))
    assert svc.repo.count_trials(res.study_id) == 3
    svc2, _ = make_service(world, tmp_path)
    res2 = svc2.resume_study(res.study_id, budget=Budget(max_trials=50))
    trials = svc2.repo.list_trials(res.study_id)
    assert len(trials) == 6  # 3 top_k x 2 reranker states: the whole grid, each exactly once
    assert len({t["config_hash"] for t in trials}) == 6
    assert len({t["number"] for t in trials}) == 6
    assert res2.stop_reason == "search_space_exhausted"


def test_resuming_a_finalized_study_never_touches_the_holdout_again(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec(budget=Budget(max_trials=4)))
    first = svc.repo.get_study(res.study_id)["summary"]
    assert first["holdout_evaluation_id"]
    svc2, log2 = make_service(world, tmp_path)
    holdout_q = {c.question for c in svc2.partitioned.holdout(reason="test setup")}
    svc2.partitioned.holdout_access_count = 0
    svc2.partitioned.holdout_access_log.clear()
    log2.clear()
    svc2.resume_study(res.study_id, budget=Budget(max_trials=8))
    assert svc2.partitioned.holdout_access_count == 0
    assert not [1 for _c, q in log2 if q in holdout_q]  # not a single holdout question executed
    holdouts = svc2.repo.list_evaluations(study_id=res.study_id, kind="holdout")
    assert len(holdouts) == 1  # the one original holdout evaluation, never a second look


def test_new_winner_after_resume_is_not_holdout_validated_and_cannot_be_exported(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    res = svc.run_optimization(spec(budget=Budget(max_trials=4)))
    first = svc.repo.get_study(res.study_id)["summary"]
    svc2, _ = make_service(world, tmp_path)
    res2 = svc2.resume_study(res.study_id, budget=Budget(max_trials=14))
    summary = svc2.repo.get_study(res.study_id)["summary"]
    if res2.winner_config_id == first["winner_config_id"]:
        # same winner: the earlier (single) holdout evaluation still applies and is reused
        assert summary["holdout_evaluation_id"] == first["holdout_evaluation_id"]
        assert summary.get("holdout_reused") is True
    else:
        assert summary["holdout_consumed"] is True
        assert summary["holdout_evaluation_id"] is None
        assert summary["verdict"]["level"] == "holdout_consumed"
        with pytest.raises(ExportRefused, match="holdout"):
            svc2.export_configuration(res.study_id, fmt="json", approved_by="ira")
        rep = svc2.report(res.study_id)
        assert rep["holdout"] is None  # never show the old winner's holdout as the new winner's


def test_partial_trial_is_persisted_with_its_own_state(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    snap = svc.baseline_snapshot()
    sid = svc.repo.create_study("p", "tpe", {}, snap.config_id, world.dataset.content_hash, True)
    rec = TrialRecord(trial_id=0, config=dict(snap.values), config_hash="h", metrics={"x": None},
                      score=0.0, feasible=False, violations=["partial result"], partial=True,
                      missing_metrics=["x"])
    svc.repo.add_trial(sid, rec, "train", snap.config_id, [])
    t = svc.repo.list_trials(sid)[0]
    assert t["state"] == "partial" and t["feasible"] is False
    assert svc.repo.count_trials(sid, state="partial") == 1
