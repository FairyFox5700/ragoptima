"""Slice 12: paired comparison (bootstrap CIs), config diff, regression detection."""

import pytest

from ragoptima.analytics.comparison import (
    RegressionThresholds,
    compare_runs,
    config_diff,
    detect_regressions,
)
from ragoptima.evaluation.evaluators import CaseEvaluation


def ces(values: dict[str, list[float | None]]) -> list[CaseEvaluation]:
    n = len(next(iter(values.values())))
    return [CaseEvaluation(case_id=f"c{i}", metrics={k: v[i] for k, v in values.items()})
            for i in range(n)]


def test_config_diff_lists_only_changed_parameters():
    d = config_diff({"a": 1, "b": 2, "c": 3}, {"a": 1, "b": 5, "c": 3, "d": 9})
    assert d == {"b": {"baseline": 2, "candidate": 5}, "d": {"baseline": None, "candidate": 9}}


def test_paired_comparison_reports_delta_ci_and_sample_size():
    base = ces({"answer_correctness": [0.5] * 40})
    cand = ces({"answer_correctness": [0.9] * 40})
    r = compare_runs(base, cand, seed=1)
    m = r["answer_correctness"]
    assert m.baseline == pytest.approx(0.5) and m.candidate == pytest.approx(0.9)
    assert m.delta == pytest.approx(0.4)
    assert m.ci_low == pytest.approx(0.4) and m.ci_high == pytest.approx(0.4)
    assert m.n_pairs == 40
    assert m.significant is True


def test_noisy_small_difference_is_not_called_significant():
    base = ces({"x": [0.0, 1.0] * 20})
    cand = ces({"x": [1.0, 0.0] * 19 + [1.0, 1.0]})  # tiny net change, large variance
    m = compare_runs(base, cand, seed=1)["x"]
    assert m.ci_low < 0 < m.ci_high
    assert m.significant is False


def test_small_samples_are_never_called_significant():
    base = ces({"x": [0.0, 0.0, 0.0]})
    cand = ces({"x": [1.0, 1.0, 1.0]})
    m = compare_runs(base, cand, seed=1, min_pairs=10)["x"]
    assert m.delta == 1.0 and m.n_pairs == 3
    assert m.significant is False and "sample" in m.note


def test_pairs_are_matched_by_case_id_and_missing_metrics_skipped():
    base = [CaseEvaluation(case_id="a", metrics={"x": 0.0}),
            CaseEvaluation(case_id="b", metrics={"x": None}),
            CaseEvaluation(case_id="only_base", metrics={"x": 1.0})]
    cand = [CaseEvaluation(case_id="a", metrics={"x": 1.0}),
            CaseEvaluation(case_id="b", metrics={"x": 1.0}),
            CaseEvaluation(case_id="only_cand", metrics={"x": 1.0})]
    m = compare_runs(base, cand, seed=1, min_pairs=1)["x"]
    assert m.n_pairs == 1 and m.delta == 1.0


def test_comparison_is_deterministic_for_a_seed():
    base = ces({"x": [0.1 * (i % 7) for i in range(50)]})
    cand = ces({"x": [0.1 * (i % 5) for i in range(50)]})
    a, b = compare_runs(base, cand, seed=3)["x"], compare_runs(base, cand, seed=3)["x"]
    assert (a.ci_low, a.ci_high) == (b.ci_low, b.ci_high)


# ---- regressions -------------------------------------------------------------------------


def agg(**kw):
    return kw


def test_no_regression_when_everything_improves():
    t = RegressionThresholds()
    rep = detect_regressions(
        {"answer_correctness": 0.7, "recall@k": 0.9, "hallucination_rate": 0.2,
         "citation_accuracy": 0.5, "p95_latency_ms": 2000, "cost_per_query": 0.003, "faithfulness": 0.9},
        {"answer_correctness": 0.8, "recall@k": 0.95, "hallucination_rate": 0.1,
         "citation_accuracy": 0.6, "p95_latency_ms": 1500, "cost_per_query": 0.002, "faithfulness": 0.95},
        t, n_samples=100)
    assert not rep.has_regressions and rep.regressions == []
    assert "no regressions" in rep.summary.lower()


@pytest.mark.parametrize("metric,base,cand", [
    ("answer_correctness", 0.8, 0.7),
    ("recall@k", 0.9, 0.8),
    ("faithfulness", 0.95, 0.85),
    ("citation_accuracy", 0.6, 0.4),
    ("hallucination_rate", 0.1, 0.2),
    ("p95_latency_ms", 2000, 3500),
    ("cost_per_query", 0.002, 0.004),
])
def test_each_degradation_class_is_flagged(metric, base, cand):
    rep = detect_regressions({metric: base}, {metric: cand}, RegressionThresholds(), n_samples=100)
    assert rep.has_regressions
    assert rep.regressions[0].metric == metric
    assert metric in rep.summary


def test_thresholds_are_configurable_and_small_changes_tolerated():
    base, cand = {"answer_correctness": 0.80}, {"answer_correctness": 0.79}
    assert not detect_regressions(base, cand, RegressionThresholds(max_quality_drop=0.02), 100).has_regressions
    assert detect_regressions(base, cand, RegressionThresholds(max_quality_drop=0.005), 100).has_regressions


def test_mixed_outcome_message_names_both_directions():
    rep = detect_regressions({"recall@k": 0.80, "faithfulness": 0.95},
                             {"recall@k": 0.88, "faithfulness": 0.89}, RegressionThresholds(), 100)
    assert rep.has_regressions
    assert "recall@k" in rep.summary and "faithfulness" in rep.summary
    assert "increased" in rep.summary and "decreased" in rep.summary


def test_regression_detection_requires_minimum_sample_size():
    rep = detect_regressions({"answer_correctness": 0.9}, {"answer_correctness": 0.1},
                             RegressionThresholds(min_samples=30), n_samples=5)
    assert not rep.has_regressions
    assert rep.insufficient_data is True


def test_latency_budget_is_an_absolute_limit():
    rep = detect_regressions({"p95_latency_ms": 1000}, {"p95_latency_ms": 2900},
                             RegressionThresholds(max_p95_latency_ms=2500), n_samples=100)
    assert rep.has_regressions and "budget" in rep.regressions[0].reason
