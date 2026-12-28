"""Phase 7 integration: analytics, recommendations, comparisons and prompt selection through the
service on a real (simulated) study - persistence, caching, determinism, and the no-holdout-feedback
guarantees."""

from __future__ import annotations

import pytest

from ragoptima.analytics.regression import MetricRule, RegressionConfig
from ragoptima.analytics.study_analytics import ANALYSIS_KINDS, StudyNotAnalysable
from ragoptima.optimization.budget import Budget
from ragoptima.optimization.objectives import Direction, Objective, ObjectiveSet
from ragoptima.optimization.prompt_optimizer import PartitionViolation
from tests.test_service import make_service, spec

MULTI = ObjectiveSet(objectives=[
    Objective(metric="answer_correctness", direction=Direction.MAXIMIZE, lower=0, upper=1),
    Objective(metric="cost_per_query", direction=Direction.MINIMIZE, lower=0, upper=0.01)])


@pytest.fixture(scope="module")
def study(world, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("analytics")
    svc, log = make_service(world, tmp)
    res = svc.run_optimization(spec(objectives=MULTI, budget=Budget(max_trials=16), seed=5))
    return svc, log, res.study_id


@pytest.mark.parametrize("kind", ANALYSIS_KINDS)
def test_every_analysis_runs_on_a_real_study_and_is_labelled_train_only(study, kind):
    svc, _, sid = study
    out = svc.analyze(sid, kind)
    assert out["kind"] == kind and out["study_id"] == sid and out["analysis_id"]
    meta = out["result"]["meta"]
    assert meta["data_scope"] == "train-partition trials only" and meta["n_trials_total"] >= 16
    assert meta["sampling"] == "random" or meta["sampling"] == "adaptive"


def test_results_are_persisted_and_served_from_storage_on_repeat(study):
    svc, _, sid = study
    first = svc.analyze(sid, "importance", seed=1)
    again = svc.analyze(sid, "importance", seed=1)
    assert again["cached"] is True and again["analysis_id"] == first["analysis_id"]
    assert again["result"] == first["result"]
    refreshed = svc.analyze(sid, "importance", seed=1, refresh=True)
    assert refreshed["cached"] is False and refreshed["analysis_id"] == first["analysis_id"]
    assert refreshed["result"] == first["result"]  # deterministic: same inputs, same output
    other_seed = svc.analyze(sid, "importance", seed=2)
    assert other_seed["analysis_id"] != first["analysis_id"]
    stored = svc.analytics.list_analyses(sid, "importance")
    assert {first["analysis_id"], other_seed["analysis_id"]} <= {a["analysis_id"] for a in stored}


def test_results_survive_a_restart(study, world, tmp_path):
    svc, _, sid = study
    first = svc.analyze(sid, "recommendations")
    svc2, _ = make_service(world, svc.optuna_storage_dir, name="svc")  # same DB file, new process
    again = svc2.analyze(sid, "recommendations")
    assert again["cached"] is True and again["analysis_id"] == first["analysis_id"]


def test_recommendations_on_a_real_study_are_grounded_and_non_causal(study):
    svc, _, sid = study
    rep = svc.analyze(sid, "recommendations")["result"]
    trials = {t["number"] for t in svc.repo.list_trials(sid)}
    assert rep["recommendations"] and rep["uses_holdout"] is False
    assert rep["recommendations"][0]["kind"] == "best_configuration"
    from ragoptima.analytics.recommendations import check_non_causal
    for r in rep["recommendations"]:
        assert r["evidence"]["supporting_trial_ids"]
        assert set(r["evidence"]["supporting_trial_ids"]) <= trials
        assert r["causal_claim"] is False
        assert check_non_causal(r["title"] + " " + r["statement"] + " " + r["suggested_action"]) == []
    assert any(r["kind"] == "tradeoff" for r in rep["recommendations"])


def test_unknown_study_and_unknown_analysis_and_missing_spec_fail_clearly(study, world, tmp_path):
    svc, _, sid = study
    with pytest.raises(KeyError):
        svc.analyze("nope", "importance")
    with pytest.raises(ValueError, match="unknown analysis"):
        svc.analyze(sid, "magic")
    with pytest.raises(ValueError, match="unknown target"):
        svc.analyze(sid, "importance", target="not_a_metric")
    snap = svc.baseline_snapshot()
    bare = svc.repo.create_study("bare", "tpe", {}, snap.config_id, world.dataset.content_hash, True)
    with pytest.raises(StudyNotAnalysable):
        svc.analyze(bare, "importance")


# ------------------------------------------------------------------------------ no holdout feedback
def test_analytics_never_touch_the_adapter_or_the_holdout(study):
    svc, log, sid = study
    before_calls, before_holdout = len(log), svc.partitioned.holdout_access_count
    for kind in ANALYSIS_KINDS:
        svc.analyze(sid, kind, seed=9)
    svc.analytics_report(sid, seed=9)
    assert len(log) == before_calls  # not a single RAG query was executed
    assert svc.partitioned.holdout_access_count == before_holdout == 1  # only the final validation


def test_poisoned_holdout_does_not_change_any_analysis_or_recommendation(world, tmp_path):
    from ragoptima.datasets.model import DatasetVersion, TestCase
    hold = set(world.dataset.partitions["holdout"])
    cases = [TestCase(id=c.id, question=c.question, expected_answer="poison " + c.id,
                      expected_document_ids=["doc_000"], reference_contexts=["poison"],
                      expected_citations=["doc_000"], metadata=c.metadata, tags=c.tags)
             if c.id in hold else c for c in world.dataset.cases]
    poisoned = type(world)(seed=world.seed, documents=world.documents,
                           dataset=DatasetVersion.create(world.dataset.name, cases,
                                                         world.dataset.partitions))
    a, _ = make_service(world, tmp_path, name="clean")
    b, _ = make_service(poisoned, tmp_path, name="poison")
    sa = a.run_optimization(spec(budget=Budget(max_trials=10), seed=2)).study_id
    sb = b.run_optimization(spec(budget=Budget(max_trials=10), seed=2)).study_id
    for kind in ANALYSIS_KINDS:
        ra, rb = a.analyze(sa, kind)["result"], b.analyze(sb, kind)["result"]
        for r in (ra, rb):
            r["meta"].pop("study_id"), r["meta"].pop("fingerprint")
        assert ra == rb, kind  # holdout labels cannot influence anything the analytics report
    ha = a.repo.list_evaluations(study_id=sa, kind="holdout")[0]["aggregate"].metrics
    hb = b.repo.list_evaluations(study_id=sb, kind="holdout")[0]["aggregate"].metrics
    assert ha["answer_correctness"] != hb["answer_correctness"]  # the poison was really there


def test_analytics_inputs_contain_only_train_partition_trials(study):
    svc, _, sid = study
    assert {t["partition"] for t in svc.repo.list_trials(sid)} == {"train"}
    inputs = svc.analytics._inputs(sid)
    assert all(t["partition"] == "train" for t in inputs["trials"])


# ------------------------------------------------------------------------------ report
def test_composed_report_is_persisted_and_retrievable(study):
    svc, _, sid = study
    rep = svc.analytics_report(sid)
    assert set(rep["result"]["analytics"]) == set(ANALYSIS_KINDS)
    assert rep["result"]["study_report"]["study_id"] == sid
    assert set(rep["result"]["analysis_ids"]) == set(ANALYSIS_KINDS)
    assert "train-partition" in rep["result"]["data_scopes"]["analytics"]
    assert any("not causal" in lim.lower() or "associations" in lim.lower()
               for lim in rep["result"]["limitations"])
    assert svc.analytics_report(sid)["analysis_id"] == rep["analysis_id"]  # idempotent
    assert svc.analytics.latest_report(sid)["analysis_id"] == rep["analysis_id"]


# ------------------------------------------------------------------------------ comparisons
def test_compare_two_stored_evaluations_with_paired_bootstrap_and_persist(study):
    svc, _, sid = study
    evals = {e["kind"]: e for e in svc.repo.list_evaluations(study_id=sid)}
    out = svc.compare_evaluations(evals["baseline_validation"]["id"], evals["validation"]["id"],
                                  seed=1, by_category=True)
    assert out["partition"] == "validation" and out["n_paired"] > 10
    assert out["config_diff"] and out["metrics"]["answer_correctness"]["n_pairs"] > 10
    assert {"ci_low", "ci_high", "p_adjusted", "outcome"} <= set(out["metrics"]["answer_correctness"])
    assert out["cached"] is False and out["comparison_id"]
    again = svc.compare_evaluations(evals["baseline_validation"]["id"], evals["validation"]["id"],
                                    seed=1, by_category=True)
    assert again["cached"] is True and again["comparison_id"] == out["comparison_id"]
    assert svc.analytics.get_comparison(out["comparison_id"])["summary"] == out["summary"]
    assert out["comparison_id"] in {c["comparison_id"] for c in svc.analytics.list_comparisons(sid)}
    # a different seed is a different (stored) comparison
    other = svc.compare_evaluations(evals["baseline_validation"]["id"], evals["validation"]["id"],
                                    seed=2, by_category=True)
    assert other["comparison_id"] != out["comparison_id"]


def test_comparing_across_partitions_is_refused_and_reading_holdout_results_runs_nothing(study):
    svc, log, sid = study
    evals = {e["kind"]: e for e in svc.repo.list_evaluations(study_id=sid)}
    with pytest.raises(ValueError, match="partition"):
        svc.compare_evaluations(evals["baseline"]["id"], evals["holdout"]["id"])
    calls, count = len(log), svc.partitioned.holdout_access_count
    out = svc.compare_evaluations(evals["baseline_holdout"]["id"], evals["holdout"]["id"])
    assert out["partition"] == "holdout" and any("descriptive" in w for w in out["warnings"])
    assert len(log) == calls and svc.partitioned.holdout_access_count == count
    with pytest.raises(KeyError):
        svc.compare_evaluations("missing", evals["holdout"]["id"])


def test_configured_regression_detector_is_used_for_the_holdout_check(world, tmp_path):
    svc, _ = make_service(world, tmp_path)
    cfg = RegressionConfig(
        rules=[MetricRule(metric="answer_correctness", direction="higher_is_better",
                          max_abs_change=0.0),
               MetricRule(metric="p95_latency_ms", direction="lower_is_better", max_rel_change=0.0)],
        check_slices=True, min_samples=10)
    res = svc.run_optimization(spec(budget=Budget(max_trials=5), regression_config=cfg))
    summary = svc.repo.get_study(res.study_id)["summary"]
    det = summary["regression_detection"]
    assert det is not None and det["config"]["check_slices"] is True
    assert summary["regressions"]["summary"] == det["summary"]
    assert "holdout" in summary["verdict"]["text"].lower() or summary["verdict"]["level"]


# ------------------------------------------------------------------------------ prompt seam
def test_prompt_selection_uses_train_and_validation_only(world, tmp_path):
    svc, log = make_service(world, tmp_path)
    holdout_q = {c.question for c in svc.partitioned.holdout(reason="test setup")}
    svc.partitioned.holdout_access_count = 0
    svc.partitioned.holdout_access_log.clear()
    log.clear()
    res = svc.select_prompt(["v1", "v2", "v3"], top_n=2)
    assert res.selected_candidate_id in {"v1", "v2", "v3"} and res.selected_on == "validation"
    assert not [1 for _c, q in log if q in holdout_q]
    assert svc.partitioned.holdout_access_count == 0
    assert {e.partition for e in res.evaluations} == {"train", "validation"}
    with pytest.raises(ValueError, match="system_prompt_version"):
        svc.select_prompt(["v1", "v9"])


def test_dspy_optimizer_is_honestly_unavailable_through_the_service(world, tmp_path):
    from ragoptima.optimization.prompt_optimizer import PromptOptimizerUnavailable
    svc, _ = make_service(world, tmp_path)
    try:
        import dspy  # noqa: F401
        pytest.skip("dspy is installed in this environment")
    except ImportError:
        pass
    with pytest.raises(PromptOptimizerUnavailable, match="dspy"):
        svc.select_prompt(["v1", "v2"], optimizer="dspy")
    assert PartitionViolation  # re-exported guard type exists
