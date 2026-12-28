"""Phase 7: sensitivity, correlation and interaction analyses on known synthetic landscapes."""

from __future__ import annotations

import pytest

from ragoptima.analytics.correlation import correlation_analysis
from ragoptima.analytics.importance import parameter_importance
from ragoptima.analytics.interactions import interaction_analysis
from ragoptima.analytics.sensitivity import sensitivity_analysis
from ragoptima.analytics.trial_table import build_trial_table
from tests.landscapes import (
    REG,
    additive_landscape,
    driver_landscape,
    interaction_landscape,
    make_trials,
)


@pytest.fixture(scope="module")
def table():
    return build_trial_table(make_trials(driver_landscape, n=160, seed=1, noise=0.01), REG, "quality")


# ------------------------------------------------------------------------------ sensitivity
def test_sensitivity_recovers_direction_and_size_of_known_effects(table):
    rep = sensitivity_analysis(table, seed=0)
    bp = {p.param: p for p in rep.parameters}
    assert bp["top_k"].trend == "increasing" and bp["top_k"].spearman > 0.5
    assert bp["temperature"].trend == "flat" and bp["abstention_threshold"].trend == "flat"
    rs = bp["retrieval_strategy"]
    assert rs.trend == "not_applicable" and rs.best_level == "hybrid"
    means = {pt.label: pt.mean for pt in rs.profile}
    assert means["hybrid"] - means["sparse"] == pytest.approx(0.20, abs=0.06)  # true gap 0.20
    assert bp["top_k"].normalized_effect > bp["temperature"].normalized_effect * 3
    assert all(pt.n >= 1 for p in rep.parameters for pt in p.profile)
    assert {p.param for p in rep.parameters[:2]} == {"top_k", "retrieval_strategy"}
    rr = [pt for pt in bp["reranker_enabled"].profile]
    assert {pt.label: pt.mean for pt in rr}["True"] - {pt.label: pt.mean for pt in rr}["False"] \
        == pytest.approx(0.06, abs=0.04)  # true effect 0.06


def test_sensitivity_profile_levels_carry_trial_ids_for_grounding(table):
    rep = sensitivity_analysis(table, seed=0)
    rs = {p.param: p for p in rep.parameters}["reranker_enabled"]
    ids = {pt.label: set(pt.trial_ids) for pt in rs.profile}
    on = {tid for tid, c in zip(table.trial_ids, table.configs, strict=True) if c["reranker_enabled"]}
    assert ids["True"] == on


def test_one_factor_pairs_are_exact_natural_experiments():
    base = dict(REG.defaults(), retrieval_strategy="dense", top_k=4)
    configs = [base,
               {**base, "top_k": 8},
               {**base, "top_k": 12},
               {**base, "retrieval_strategy": "hybrid"},
               {**base, "top_k": 8, "retrieval_strategy": "hybrid"}]  # differs in two from base
    table = build_trial_table(make_trials(driver_landscape, configs=configs), REG, "quality")
    rep = sensitivity_analysis(table, seed=0)
    pairs = {(p.param, p.trial_a, p.trial_b): p for p in rep.one_factor}
    assert pairs[("top_k", 0, 1)].delta == pytest.approx(0.025 * 4)  # exact truth, no noise
    assert pairs[("retrieval_strategy", 0, 3)].delta == pytest.approx(0.12)  # dense -> hybrid
    assert ("top_k", 0, 4) not in pairs  # two parameters differ: not a one-factor pair
    assert rep.local_to_best is not None
    assert rep.local_to_best["best_trial"] == 4
    assert {n["trial_id"] for n in rep.local_to_best["neighbours"]} == {1, 3}


def test_sensitivity_with_too_few_trials_is_flagged():
    t = build_trial_table(make_trials(driver_landscape, n=6, seed=1), REG, "quality")
    rep = sensitivity_analysis(t)
    assert rep.insufficient_data and any("at least" in w for w in rep.warnings)


# ------------------------------------------------------------------------------ correlation
DIRS = {"quality": 1, "cost": -1, "latency": -1}


def test_correlations_recover_known_signs_and_hide_noise(table):
    rep = correlation_analysis(table, seed=0)
    pm = {(c.param, c.metric): c for c in rep.param_metric}
    c = pm[("top_k", "quality")]
    assert c.method == "spearman" and c.value > 0.4 and c.significant and c.reliable
    assert c.ci[0] < c.value < c.ci[1] and c.n == 160
    assert pm[("top_k", "cost")].value > 0.7
    assert pm[("retrieval_strategy", "quality")].method == "eta"
    assert pm[("retrieval_strategy", "quality")].significant
    assert not pm[("temperature", "quality")].significant  # Holm-corrected
    assert not pm[("system_prompt_version", "quality")].significant


def test_metric_tradeoffs_are_derived_from_signs_and_preferred_directions(table):
    rep = correlation_analysis(table, seed=0, directions=DIRS)
    pair = {(m.a, m.b): m for m in rep.metric_metric}[("quality", "cost")]
    assert pair.value > 0.3
    assert pair.tradeoff is True  # higher quality goes with higher (worse) cost
    assert any("quality" in t and "cost" in t for t in rep.tradeoffs)


def test_metric_scope_can_be_restricted_to_the_metrics_of_interest(table):
    rep = correlation_analysis(table, seed=0, metrics=["quality"])
    assert {c.metric for c in rep.param_metric} == {"quality"}
    assert rep.metric_metric == []  # a single metric has no pairs


def test_confounded_sampling_design_is_flagged():
    configs = [dict(REG.defaults(), top_k=k, chunk_size=100 * (k + 1)) for k in range(1, 19)] * 2
    configs = [dict(c, temperature=round(0.1 * (i % 5), 1)) for i, c in enumerate(configs)]
    uniq = {tuple(sorted(c.items())): c for c in configs}
    t = build_trial_table(make_trials(driver_landscape, configs=list(uniq.values()) * 1), REG, "quality")
    rep = correlation_analysis(t)
    assert any({p.a, p.b} == {"top_k", "chunk_size"} and abs(p.value) > 0.95
               for p in rep.param_param)
    assert any("confound" in w.lower() for w in rep.warnings)


def test_correlations_refuse_tiny_samples_and_flag_small_ones():
    tiny = correlation_analysis(build_trial_table(make_trials(driver_landscape, n=6, seed=1), REG, "quality"))
    assert tiny.insufficient_data and tiny.param_metric == []
    small = correlation_analysis(build_trial_table(make_trials(driver_landscape, n=15, seed=1), REG, "quality"))
    assert small.param_metric and all(not c.reliable for c in small.param_metric)
    assert any("below the recommended" in w for w in small.warnings)


# ------------------------------------------------------------------------------ interactions
@pytest.fixture(scope="module")
def xor_table():
    return build_trial_table(
        make_trials(interaction_landscape, n=200, seed=5, noise=0.02,
                    params=("reranker_enabled", "retrieval_strategy", "top_k", "temperature")),
        REG, "quality")


def test_pure_interaction_is_invisible_to_main_effects_but_found_by_interaction_analysis(xor_table):
    marginal = {p.param: p for p in parameter_importance(xor_table, seed=0).parameters}
    assert marginal["reranker_enabled"].effect < 0.05 and marginal["retrieval_strategy"].effect < 0.05
    rep = interaction_analysis(xor_table, seed=0)
    top = rep.pairs[0]
    assert {top.param_a, top.param_b} == {"reranker_enabled", "retrieval_strategy"}
    assert top.interaction_share > 0.5 and top.p_adjusted < 0.05 and top.significant
    assert top.confidence in {"medium", "high"}
    others = [p for p in rep.pairs[1:] if p.significant]
    assert others == []


def test_interaction_cells_carry_trial_ids_and_identify_the_best_combination(xor_table):
    top = interaction_analysis(xor_table, seed=0).pairs[0]
    assert sum(c.n for c in top.cells) == xor_table.n
    best = top.best_cell
    assert best.mean > 0.8
    for tid in best.trial_ids:
        cfg = xor_table.configs[xor_table.trial_ids.index(tid)]
        on = cfg["reranker_enabled"]
        mixed = cfg["retrieval_strategy"] in ("hybrid", "multi_query")
        assert on == mixed


def test_additive_landscape_produces_no_false_interactions():
    t = build_trial_table(
        make_trials(additive_landscape, n=200, seed=5, noise=0.02,
                    params=("reranker_enabled", "retrieval_strategy", "top_k", "temperature")),
        REG, "quality")
    rep = interaction_analysis(t, seed=0)
    assert rep.pairs and not any(p.significant for p in rep.pairs)
    assert max(p.interaction_share for p in rep.pairs) < 0.06


def test_interactions_need_enough_data_and_say_so():
    t = build_trial_table(make_trials(interaction_landscape, n=6, seed=1), REG, "quality")
    assert interaction_analysis(t).insufficient_data
    small = interaction_analysis(build_trial_table(
        make_trials(interaction_landscape, n=24, seed=1, params=("reranker_enabled", "retrieval_strategy")),
        REG, "quality"))
    assert any("sparse" in w or "below the recommended" in w for w in small.warnings)
    assert all(p.confidence in {"insufficient", "low"} for p in small.pairs)


def test_large_spaces_are_capped_with_an_explicit_warning(table):
    rep = interaction_analysis(table, seed=0, max_params=3)
    assert len(rep.pairs) <= 3
    assert any("pure interactions" in w for w in rep.warnings)  # cap could hide them: say so
