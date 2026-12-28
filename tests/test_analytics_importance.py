"""Phase 7: parameter importance on known synthetic landscapes (true drivers are known)."""

from __future__ import annotations

import json

import pytest

from ragoptima.analytics.importance import parameter_importance
from ragoptima.analytics.trial_table import build_trial_table
from tests.landscapes import (
    REG,
    constant_landscape,
    driver_landscape,
    make_trials,
)

DRIVERS = ["top_k", "retrieval_strategy", "reranker_enabled"]
NUISANCE = ["chunk_size", "temperature", "system_prompt_version", "abstention_threshold"]


@pytest.fixture(scope="module")
def report():
    trials = make_trials(driver_landscape, n=160, seed=1, noise=0.01)
    return parameter_importance(build_trial_table(trials, REG, "quality"), seed=0)


def by_param(rep):
    return {p.param: p for p in rep.parameters}


def test_true_drivers_rank_first_in_the_known_order(report):
    assert [p.param for p in report.parameters[:3]] == DRIVERS
    assert [p.rank for p in report.parameters] == list(range(1, len(report.parameters) + 1))


def test_nuisance_parameters_are_indistinguishable_from_noise(report):
    bp = by_param(report)
    for name in NUISANCE:
        assert bp[name].effect < 0.04, name
        assert bp[name].p_adjusted > 0.05, name  # family-wise corrected: no false discoveries
        assert bp[name].confidence in {"low", "insufficient"}
        assert (bp[name].permutation_importance or 0.0) < 0.03


def test_importance_magnitudes_track_the_true_variance_shares(report):
    bp = by_param(report)
    # true shares of target variance: top_k ~0.6, retrieval ~0.3, reranker ~0.06
    assert 0.40 < bp["top_k"].effect < 0.80
    assert 0.15 < bp["retrieval_strategy"].effect < 0.45
    assert 0.0 < bp["reranker_enabled"].effect < 0.15
    assert bp["top_k"].p_adjusted < 0.05 and bp["retrieval_strategy"].p_adjusted < 0.05
    lo, hi = bp["top_k"].effect_ci
    assert lo <= bp["top_k"].effect <= hi + 1e-9


def test_normalized_importance_is_a_share_that_sums_to_one(report):
    assert sum(p.normalized for p in report.parameters) == pytest.approx(1.0)
    assert all(0 <= p.normalized <= 1 for p in report.parameters)


def test_second_method_permutation_importance_agrees_and_surrogate_fit_is_reported(report):
    bp = by_param(report)
    assert report.surrogate_oob_r2 is not None and report.surrogate_oob_r2 > 0.7
    assert bp["top_k"].permutation_importance > bp["retrieval_strategy"].permutation_importance
    assert bp["retrieval_strategy"].permutation_importance > 0.1
    assert report.method_agreement is not None and report.method_agreement > 0.6
    perm_rank = sorted(bp, key=lambda k: -(bp[k].permutation_importance or 0))
    assert set(perm_rank[:3]) == set(DRIVERS)


def test_strong_evidence_is_labelled_with_confidence(report):
    bp = by_param(report)
    assert bp["top_k"].confidence in {"medium", "high"}
    assert bp["top_k"].n_active == 160


def test_cost_target_has_a_different_driver_set():
    trials = make_trials(driver_landscape, n=160, seed=1)
    rep = parameter_importance(build_trial_table(trials, REG, "cost"), seed=0)
    bp = by_param(rep)
    assert [p.param for p in rep.parameters[:2]] == ["top_k", "reranker_enabled"]
    assert bp["retrieval_strategy"].effect < 0.04  # retrieval strategy does not move cost


def test_too_few_trials_refuses_to_rank():
    rep = parameter_importance(
        build_trial_table(make_trials(driver_landscape, n=6, seed=1), REG, "quality"))
    assert rep.insufficient_data is True and rep.parameters == []
    assert any("at least" in w for w in rep.warnings)


def test_small_samples_are_ranked_but_flagged_and_never_high_confidence():
    rep = parameter_importance(
        build_trial_table(make_trials(driver_landscape, n=14, seed=3), REG, "quality"))
    assert not rep.insufficient_data and rep.parameters
    assert any("below the recommended" in w for w in rep.warnings)
    assert all(p.confidence in {"insufficient", "low"} for p in rep.parameters)


def test_constant_target_has_no_meaningful_importance():
    rep = parameter_importance(
        build_trial_table(make_trials(constant_landscape, n=40, seed=1), REG, "quality"))
    assert rep.parameters == [] and any("no variance" in w for w in rep.warnings)


def test_adaptive_sampling_and_non_causal_caveats_are_always_stated():
    rep = parameter_importance(
        build_trial_table(make_trials(driver_landscape, n=60, seed=1), REG, "quality"),
        sampling="adaptive")
    text = " ".join(rep.warnings + rep.caveats).lower()
    assert "adaptive" in text and "not causal" in text and "association" in text


def test_conditional_parameters_report_their_active_sample_size():
    trials = make_trials(driver_landscape, n=120, seed=2,
                         params=("retrieval_strategy", "bm25_weight", "top_k"))
    rep = parameter_importance(build_trial_table(trials, REG, "quality"))
    bp = by_param(rep)
    n_hybrid = sum(c["retrieval_strategy"] == "hybrid"
                   for c in build_trial_table(trials, REG, "quality").configs)
    assert bp["bm25_weight"].n_active == n_hybrid < 120
    assert any("bm25_weight" in n for n in bp["bm25_weight"].notes) or n_hybrid >= 30


def test_report_is_deterministic_and_json_serialisable():
    table = build_trial_table(make_trials(driver_landscape, n=60, seed=4, noise=0.02), REG, "quality")
    a = parameter_importance(table, seed=3).model_dump(mode="json")
    b = parameter_importance(table, seed=3).model_dump(mode="json")
    assert a == b
    json.dumps(a)
