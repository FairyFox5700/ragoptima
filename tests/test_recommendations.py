"""Phase 7: grounded, deterministic, non-causal recommendation engine."""

from __future__ import annotations

import json

import pytest

from ragoptima.analytics.recommendations import (
    Recommendation,
    build_recommendations,
    check_non_causal,
    validate_grounding,
)
from ragoptima.analytics.trial_table import HoldoutLeakageError
from ragoptima.optimization.objectives import Direction, Objective, ObjectiveSet
from ragoptima.optimization.search_space import ParamRange, SearchSpace
from tests.landscapes import (
    REG,
    driver_landscape,
    interaction_landscape,
    make_trials,
    sample_configs,
)

OBJ = ObjectiveSet(objectives=[
    Objective(metric="quality", direction=Direction.MAXIMIZE, lower=0, upper=1),
    Objective(metric="cost", direction=Direction.MINIMIZE, lower=0, upper=0.015)])
SINGLE = ObjectiveSet(objectives=[OBJ.objectives[0]])
BASE = REG.defaults()


def kinds(rep):
    return [r.kind for r in rep.recommendations]


def by_kind(rep, kind):
    return [r for r in rep.recommendations if r.kind == kind]


@pytest.fixture(scope="module")
def trials():
    return make_trials(driver_landscape, n=160, seed=1, noise=0.01, objectives=OBJ)


@pytest.fixture(scope="module")
def report(trials):
    return build_recommendations(trials, [], REG, OBJ, baseline_config=BASE, seed=0,
                                 sampling="random")


# ------------------------------------------------------------------------------ grounding
def test_every_recommendation_links_to_existing_supporting_trials(report, trials):
    valid = {t["number"] for t in trials}
    assert report.recommendations
    for r in report.recommendations:
        ev = r.evidence
        assert ev.supporting_trial_ids, r.title
        assert set(ev.supporting_trial_ids) <= valid
        assert set(ev.comparison_trial_ids) <= valid
        assert ev.n_supporting >= len(ev.supporting_trial_ids) >= 1
    validate_grounding(report, valid)  # must not raise


def test_grounding_validation_rejects_a_recommendation_citing_unknown_trials(report, trials):
    valid = {t["number"] for t in trials}
    bad = report.recommendations[0].model_copy(deep=True)
    bad.evidence.supporting_trial_ids = [10_000]
    with pytest.raises(ValueError, match="unknown trial"):
        validate_grounding(report.model_copy(update={"recommendations": [bad]}), valid)
    empty = report.recommendations[0].model_copy(deep=True)
    empty.evidence.supporting_trial_ids = []
    with pytest.raises(ValueError, match="supporting"):
        validate_grounding(report.model_copy(update={"recommendations": [empty]}), valid)


def test_supporting_trials_really_have_the_claimed_property(report, trials):
    cfg = {t["number"]: t["config"] for t in trials}
    recs = [r for r in by_kind(report, "parameter_value")]
    assert recs, "expected at least one categorical parameter recommendation"
    for r in recs:
        param, level = r.evidence.param, r.evidence.level
        assert all(cfg[t][param] == level for t in r.evidence.supporting_trial_ids)
        assert all(cfg[t][param] != level for t in r.evidence.comparison_trial_ids)


# ------------------------------------------------------------------------------ non-causal language
def test_no_recommendation_makes_a_causal_claim(report):
    for r in report.recommendations:
        assert r.causal_claim is False
        for text in (r.title, r.statement, r.suggested_action):
            assert check_non_causal(text) == [], text
        assert any("association" in c.lower() or "not causal" in c.lower() for c in r.caveats)
    assert "not causal" in report.disclaimer.lower() and "hypothes" in report.disclaimer.lower()


@pytest.mark.parametrize("bad", [
    "Enabling the reranker improves answer quality.",
    "top_k causes higher cost",
    "Quality is higher because the reranker is on",
    "This leads to better results",
    "hybrid retrieval drives the gain",
    "Raising top_k will increase recall",
])
def test_non_causal_linter_catches_causal_phrasing(bad):
    assert check_non_causal(bad)


@pytest.mark.parametrize("good", [
    "Trials with the reranker enabled tended to have higher quality (association).",
    "Higher top_k was associated with higher cost in these trials.",
    "Consider testing hybrid retrieval in a follow-up study.",
])
def test_non_causal_linter_allows_associational_phrasing(good):
    assert check_non_causal(good) == []


def test_recommendation_model_refuses_causal_text_at_construction():
    with pytest.raises(ValueError, match="causal"):
        Recommendation.model_validate({
            "id": "x", "kind": "parameter_value", "title": "Reranker improves quality",
            "statement": "s", "suggested_action": "a", "confidence": "low",
            "evidence": {"supporting_trial_ids": [1], "n_supporting": 1}})


# ------------------------------------------------------------------------------ content
def test_best_configuration_is_the_top_feasible_trial_and_says_it_is_unvalidated(report, trials):
    rec = by_kind(report, "best_configuration")[0]
    best = max(trials, key=lambda t: (t["score"], -t["number"]))
    assert rec.evidence.supporting_trial_ids == [best["number"]]
    assert "validat" in rec.suggested_action.lower() and "holdout" in rec.suggested_action.lower()
    assert rec.confidence != "high"  # selected on the same data it is scored on
    assert report.recommendations[0].kind == "best_configuration"


def test_categorical_recommendation_picks_the_truly_best_level_with_a_ci(report):
    rs = [r for r in by_kind(report, "parameter_value") if r.evidence.param == "retrieval_strategy"]
    assert rs and rs[0].evidence.level == "hybrid"
    lo, hi = rs[0].evidence.ci
    assert lo > 0 and rs[0].evidence.effect > 0  # clear advantage in these trials
    assert "bootstrap" in rs[0].statement.lower() and "other values" in rs[0].statement


def test_nuisance_parameters_are_reported_as_no_detectable_association(report):
    rec = by_kind(report, "no_detectable_effect")[0]
    for name in ("temperature", "system_prompt_version", "chunk_size"):
        assert name in rec.statement
    for driver in ("top_k", "retrieval_strategy"):
        assert driver not in rec.evidence.params
    assert "hidden" in " ".join(rec.caveats).lower()  # weak effects/interactions may hide


def test_parameter_recommendations_never_target_nuisance_parameters(report):
    nuisance = {"temperature", "system_prompt_version", "abstention_threshold", "chunk_size"}
    for r in report.recommendations:
        if r.kind in {"parameter_value", "numeric_region", "expand_range", "interaction"}:
            assert r.evidence.param not in nuisance, r.title


def test_expand_range_flags_best_trials_sitting_on_the_search_boundary():
    def steep(cfg):  # quality keeps rising with top_k across the whole searched range
        return {"quality": 0.2 + 0.05 * cfg["top_k"] + 0.05 * (cfg["retrieval_strategy"] == "hybrid")}
    cfgs = [c for c in sample_configs(900, seed=4) if c["top_k"] <= 12][:200]
    trials = make_trials(steep, configs=cfgs, noise=0.01, objectives=SINGLE)
    space = SearchSpace(parameters={"top_k": ParamRange(minimum=1, maximum=12),
                                    "retrieval_strategy": None, "reranker_enabled": None})
    rep = build_recommendations(trials, [], REG, SINGLE, space=space, baseline_config=BASE, seed=0)
    rec = [r for r in by_kind(rep, "expand_range") if r.evidence.param == "top_k"]
    assert rec, kinds(rep)
    assert "upper bound" in rec[0].statement and "12" in rec[0].statement
    assert "unknown" in rec[0].statement.lower()
    cfg = {t["number"]: t["config"] for t in trials}
    assert all(cfg[t]["top_k"] >= 11 for t in rec[0].evidence.supporting_trial_ids)
    assert check_non_causal(rec[0].statement) == []  # no claim about what lies beyond the bound
    # a space that already reaches the registry maximum cannot be "expanded"
    full = SearchSpace(parameters={"top_k": ParamRange(minimum=1, maximum=20)})
    none = build_recommendations(trials, [], REG, SINGLE, space=full, seed=0)
    assert not [r for r in by_kind(none, "expand_range") if r.evidence.param == "top_k"]


def test_pure_interaction_is_recommended_jointly_and_not_as_a_single_parameter():
    trials = make_trials(interaction_landscape, n=200, seed=5, noise=0.02,
                         params=("reranker_enabled", "retrieval_strategy", "top_k", "temperature"),
                         objectives=SINGLE)
    rep = build_recommendations(trials, [], REG, SINGLE, baseline_config=BASE, seed=0)
    inter = by_kind(rep, "interaction")
    assert inter and {inter[0].evidence.param, inter[0].evidence.param_b} == {
        "reranker_enabled", "retrieval_strategy"}
    assert not [r for r in by_kind(rep, "parameter_value")
                if r.evidence.param in {"reranker_enabled", "retrieval_strategy"}]
    cfg = {t["number"]: t["config"] for t in trials}
    for tid in inter[0].evidence.supporting_trial_ids:  # the genuinely good combination
        mixed = cfg[tid]["retrieval_strategy"] in ("hybrid", "multi_query")
        assert cfg[tid]["reranker_enabled"] == mixed
    ndr = by_kind(rep, "no_detectable_effect")
    if ndr:  # interacting parameters must not be declared irrelevant
        assert "reranker_enabled" not in ndr[0].evidence.params
        assert "retrieval_strategy" not in ndr[0].evidence.params


def test_tradeoff_recommendation_for_multi_objective_studies(report):
    rec = by_kind(report, "tradeoff")
    assert rec and len(rec[0].evidence.supporting_trial_ids) >= 2
    assert "knee" in rec[0].statement.lower() or "balanced" in rec[0].statement.lower()
    single = build_recommendations(
        make_trials(driver_landscape, n=60, seed=1, objectives=SINGLE), [], REG, SINGLE, seed=0)
    assert not by_kind(single, "tradeoff")


def test_failure_pattern_is_reported_with_the_failed_trial_ids():
    ok = make_trials(driver_landscape, n=60, seed=7, objectives=SINGLE,
                     configs=[c for c in sample_configs(300, seed=7) if c["top_k"] <= 12][:60])
    failed = []
    for i in range(6):
        cfg = dict(BASE, top_k=19 + (i % 2), retrieval_strategy="dense")
        failed.append({"number": 100 + i, "state": "failed", "config": cfg, "partition": "train",
                       "error": "timeout", "feasible": False, "metrics": {}, "score": None,
                       "cached": False, "config_hash": f"f{i}"})
    rep = build_recommendations(ok, failed, REG, SINGLE, baseline_config=BASE, seed=0)
    rec = by_kind(rep, "failure_pattern")
    assert rec and rec[0].evidence.param == "top_k"
    assert set(rec[0].evidence.supporting_trial_ids) == {t["number"] for t in failed}
    assert "6 of 6" in rec[0].statement and check_non_causal(rec[0].statement) == []


def test_infeasibility_pattern_is_reported_with_the_infeasible_trial_ids():
    trials = make_trials(driver_landscape, n=120, seed=8, objectives=SINGLE)
    infeasible = set()
    for t in trials:
        if not t["config"]["reranker_enabled"] and t["number"] % 3 != 0:
            t["feasible"] = False
            infeasible.add(t["number"])
    rep = build_recommendations(trials, [], REG, SINGLE, baseline_config=BASE, seed=0)
    rec = [r for r in by_kind(rep, "infeasibility_pattern") if r.evidence.param == "reranker_enabled"]
    assert rec and set(rec[0].evidence.supporting_trial_ids) <= infeasible
    assert rec[0].evidence.level is False


# ------------------------------------------------------------------------------ small data / honesty
def test_too_few_trials_yields_only_a_collect_more_data_recommendation():
    trials = make_trials(driver_landscape, n=6, seed=1, objectives=OBJ)
    rep = build_recommendations(trials, [], REG, OBJ, baseline_config=BASE, seed=0)
    assert kinds(rep) == ["collect_more_data"] and rep.insufficient_data
    assert rep.recommendations[0].evidence.supporting_trial_ids


def test_small_samples_are_never_high_confidence_and_say_so():
    trials = make_trials(driver_landscape, n=20, seed=2, noise=0.01, objectives=OBJ)
    rep = build_recommendations(trials, [], REG, OBJ, baseline_config=BASE, seed=0)
    assert not rep.insufficient_data
    assert all(r.confidence in {"low", "medium"} for r in rep.recommendations)
    assert all(r.confidence == "low" for r in rep.recommendations if r.kind != "collect_more_data")
    assert "collect_more_data" in kinds(rep)
    assert any("below the recommended" in w for w in rep.warnings)


def test_adaptive_sampling_is_disclosed():
    trials = make_trials(driver_landscape, n=60, seed=1, objectives=OBJ)
    rep = build_recommendations(trials, [], REG, OBJ, seed=0, sampling="adaptive")
    assert any("adaptive" in w.lower() for w in rep.warnings)
    assert all(any("adaptive" in c.lower() for c in r.caveats) for r in rep.recommendations
               if r.kind in {"parameter_value", "numeric_region", "no_detectable_effect"})


# ------------------------------------------------------------------------------ no holdout
def test_holdout_rows_are_refused_not_silently_used():
    trials = make_trials(driver_landscape, n=30, seed=1, objectives=OBJ)
    trials[3]["partition"] = "holdout"
    with pytest.raises(HoldoutLeakageError):
        build_recommendations(trials, [], REG, OBJ, seed=0)
    failed = [{"number": 99, "state": "failed", "config": dict(BASE), "partition": "holdout",
               "error": "x", "feasible": False, "metrics": {}, "score": None, "cached": False,
               "config_hash": "z"}]
    with pytest.raises(HoldoutLeakageError):
        build_recommendations(make_trials(driver_landscape, n=30, seed=1, objectives=OBJ),
                              failed, REG, OBJ, seed=0)


def test_report_declares_its_data_scope(report):
    assert report.data_scope == "train-partition trials only"
    assert report.uses_holdout is False


# ------------------------------------------------------------------------------ determinism
def test_report_is_deterministic_and_json_serialisable(trials):
    a = build_recommendations(trials, [], REG, OBJ, baseline_config=BASE, seed=3)
    b = build_recommendations(trials, [], REG, OBJ, baseline_config=BASE, seed=3)
    assert a.model_dump(mode="json") == b.model_dump(mode="json")
    json.dumps(a.model_dump(mode="json"))
    assert [r.id for r in a.recommendations] == [r.id for r in b.recommendations]
    assert len({r.id for r in a.recommendations}) == len(a.recommendations)
