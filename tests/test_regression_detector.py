"""Phase 7: configurable regression detector (per-metric rules, bootstrap confirmation, slices)."""

from __future__ import annotations

import numpy as np
import pytest

from ragoptima.analytics.comparison import RegressionThresholds
from ragoptima.analytics.regression import (
    MetricRule,
    RegressionConfig,
    RegressionDetector,
)
from ragoptima.evaluation.evaluators import CaseEvaluation


def mk(metric_values: dict[str, list[float]], prefix="c") -> list[CaseEvaluation]:
    n = len(next(iter(metric_values.values())))
    return [CaseEvaluation(case_id=f"{prefix}{i}", metrics={k: v[i] for k, v in metric_values.items()})
            for i in range(n)]


def quality_pair(n=100, drop=0.0, noise=0.05, seed=0):
    rng = np.random.default_rng(seed)
    base = rng.uniform(0.5, 0.9, n)
    cand = np.clip(base - drop + rng.normal(0, noise, n), 0, 1)
    return mk({"answer_correctness": list(base)}), mk({"answer_correctness": list(cand)})


RULE = MetricRule(metric="answer_correctness", direction="higher_is_better", max_abs_change=0.02)


def test_confirmed_regression_requires_the_ci_to_clear_the_tolerance():
    b, c = quality_pair(drop=0.10)
    res = RegressionDetector(RegressionConfig(rules=[RULE])).detect(b, c, seed=1)
    f = res.findings[0]
    assert f.status == "confirmed" and f.scope == "overall" and f.severity == "critical"
    assert f.ci[0] > 0.02  # the whole interval of the loss exceeds the tolerance
    assert res.has_regressions and not res.insufficient_data
    assert "answer_correctness" in res.summary


def test_point_estimate_beyond_tolerance_but_uncertain_is_only_suspected():
    b, c = quality_pair(n=40, drop=0.03, noise=0.25, seed=2)  # noisy: CI straddles the tolerance
    det = RegressionDetector(RegressionConfig(rules=[RULE], min_samples=30))
    res = det.detect(b, c, seed=1)
    f = res.findings[0]
    assert f.status == "suspected" and f.ci[0] < 0.02
    assert res.has_regressions  # default fail_on="suspected": conservative
    strict = RegressionDetector(RegressionConfig(rules=[RULE], min_samples=30, fail_on="confirmed"))
    assert not strict.detect(b, c, seed=1).has_regressions  # but configurable


def test_within_tolerance_changes_are_not_flagged():
    b, c = quality_pair(drop=0.005, noise=0.01)
    res = RegressionDetector(RegressionConfig(rules=[RULE])).detect(b, c, seed=1)
    assert res.findings == [] and not res.has_regressions
    assert "no regressions" in res.summary.lower()


def test_improvements_are_never_regressions_and_are_listed():
    b, c = quality_pair(drop=-0.1)
    res = RegressionDetector(RegressionConfig(rules=[RULE])).detect(b, c, seed=1)
    assert not res.has_regressions and res.improvements == ["answer_correctness"]


def test_relative_tolerance_absolute_limit_and_lower_is_better_metrics():
    rng = np.random.default_rng(1)
    lat_b = rng.normal(1000, 50, 100)
    lat_c = lat_b * 1.4
    b, c = mk({"latency_ms": list(lat_b)}), mk({"latency_ms": list(lat_c)})
    rel = MetricRule(metric="p95_latency_ms", direction="lower_is_better", max_rel_change=0.25)
    res = RegressionDetector(RegressionConfig(rules=[rel])).detect(b, c, seed=1)
    assert res.findings[0].status == "confirmed" and "40%" in res.findings[0].reason
    budget = MetricRule(metric="p95_latency_ms", direction="lower_is_better", absolute_limit=1300)
    res2 = RegressionDetector(RegressionConfig(rules=[budget])).detect(b, c, seed=1)
    assert res2.findings[0].status == "confirmed" and "budget" in res2.findings[0].reason
    ok = MetricRule(metric="p95_latency_ms", direction="lower_is_better", absolute_limit=9999)
    assert not RegressionDetector(RegressionConfig(rules=[ok])).detect(b, c, seed=1).has_regressions


def test_severity_is_configurable_per_rule_and_critical_flag_is_exposed():
    warn = RULE.model_copy(update={"severity": "warning"})
    b, c = quality_pair(drop=0.10)
    res = RegressionDetector(RegressionConfig(rules=[warn])).detect(b, c, seed=1)
    assert res.findings[0].severity == "warning" and res.has_regressions
    assert res.has_critical is False


def test_too_few_samples_is_insufficient_data_never_a_pass_or_a_fail():
    b, c = quality_pair(n=10, drop=0.3)
    res = RegressionDetector(RegressionConfig(rules=[RULE], min_samples=30)).detect(b, c, seed=1)
    assert res.insufficient_data and not res.has_regressions
    assert res.findings[0].status == "insufficient_data"
    assert "not enough data" in res.summary.lower()


def test_rules_for_metrics_the_run_does_not_report_are_listed_as_not_checked():
    b, c = quality_pair()
    extra = MetricRule(metric="faithfulness", direction="higher_is_better", max_abs_change=0.02)
    res = RegressionDetector(RegressionConfig(rules=[RULE, extra])).detect(b, c, seed=1)
    assert res.not_checked == ["faithfulness"]


def test_slice_regressions_hidden_by_a_flat_average_are_found_when_enabled():
    rng = np.random.default_rng(3)
    n = 120
    cat = ["contracts"] * 60 + ["statutes"] * 60
    base = rng.uniform(0.6, 0.8, n)
    cand = base.copy()
    cand[60:] -= 0.15  # statutes get much worse...
    cand[:60] += 0.15  # ...contracts get better: the average is flat
    b, c = mk({"answer_correctness": list(base)}), mk({"answer_correctness": list(cand)})
    groups = {f"c{i}": cat[i] for i in range(n)}
    plain = RegressionDetector(RegressionConfig(rules=[RULE])).detect(b, c, groups=groups, seed=1)
    assert not plain.has_regressions and plain.slice_findings == []
    sliced = RegressionDetector(RegressionConfig(rules=[RULE], check_slices=True)).detect(
        b, c, groups=groups, seed=1)
    assert not sliced.has_regressions  # informational by default: does not change the verdict
    assert [(f.scope, f.status) for f in sliced.slice_findings] == [("slice:statutes", "confirmed")]
    gated = RegressionDetector(RegressionConfig(
        rules=[RULE], check_slices=True, slices_affect_verdict=True)).detect(
        b, c, groups=groups, seed=1)
    assert gated.has_regressions


def test_small_slices_are_skipped_with_a_note():
    b, c = quality_pair(n=60, drop=0.0)
    groups = {f"c{i}": ("big" if i < 50 else "tiny") for i in range(60)}
    res = RegressionDetector(RegressionConfig(rules=[RULE], check_slices=True,
                                              min_group_size=15)).detect(b, c, groups=groups)
    assert any("tiny" in n and "skipped" in n for n in res.notes)


def test_default_config_mirrors_the_legacy_thresholds_and_is_serialisable():
    t = RegressionThresholds(max_quality_drop=0.05, max_latency_increase_ratio=0.5,
                             max_p95_latency_ms=2500, min_samples=40)
    cfg = RegressionConfig.from_thresholds(t)
    by = {r.metric: r for r in cfg.rules}
    assert by["answer_correctness"].max_abs_change == 0.05
    assert by["p95_latency_ms"].max_rel_change == 0.5 and by["p95_latency_ms"].absolute_limit == 2500
    assert by["hallucination_rate"].direction == "lower_is_better"
    assert cfg.min_samples == 40
    assert RegressionConfig.model_validate(cfg.model_dump(mode="json")) == cfg


def test_rule_validation_rejects_meaningless_rules():
    with pytest.raises(ValueError, match="tolerance"):
        MetricRule(metric="x", direction="higher_is_better")
    with pytest.raises(ValueError):
        MetricRule(metric="x", direction="higher_is_better", max_abs_change=-0.1)


def test_to_report_is_compatible_with_the_legacy_verdict_pipeline():
    from ragoptima.analytics.verdict import build_verdict
    b, c = quality_pair(drop=0.10)
    res = RegressionDetector(RegressionConfig(rules=[RULE])).detect(b, c, seed=1)
    report = res.to_report()
    assert report.has_regressions and report.regressions[0].metric == "answer_correctness"
    v = build_verdict(0.05, {}, report)
    assert v.level == "improved_with_regressions"
