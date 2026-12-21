"""Slice 16: honest verdict wording (never over-claim a holdout result)."""

from ragoptima.analytics.comparison import MetricComparison, Regression, RegressionReport
from ragoptima.analytics.verdict import build_verdict


def mc(metric, delta, significant, n=40):
    return MetricComparison(metric=metric, baseline=0.5, candidate=0.5 + delta, delta=delta,
                            ci_low=delta - 0.05, ci_high=delta + 0.05, n_pairs=n,
                            significant=significant)


def clean() -> RegressionReport:
    return RegressionReport(has_regressions=False, summary="none")


def regressed() -> RegressionReport:
    r = Regression(metric="recall@k", baseline=0.9, candidate=0.8, change=-0.1, reason="dropped")
    return RegressionReport(has_regressions=True, regressions=[r], summary="x")


def test_confirmed_requires_positive_holdout_no_regressions_and_a_significant_gain():
    v = build_verdict(0.1, {"answer_correctness": mc("answer_correctness", 0.1, True)}, clean())
    assert v.level == "confirmed"


def test_improvement_without_significance_is_only_directional():
    v = build_verdict(0.1, {"answer_correctness": mc("answer_correctness", 0.1, False)}, clean())
    assert v.level == "directional"
    assert "not statistically significant" in v.text.lower()


def test_regressions_downgrade_the_verdict_and_are_named():
    v = build_verdict(0.1, {"answer_correctness": mc("answer_correctness", 0.1, True)}, regressed())
    assert v.level == "improved_with_regressions"
    assert "recall@k" in v.text and "do not deploy" in v.text.lower()


def test_no_holdout_gain_is_not_confirmed():
    v = build_verdict(-0.02, {}, clean())
    assert v.level == "not_confirmed"
    assert "not confirmed" in v.text.lower()


def test_insufficient_data_is_reported_as_such():
    rep = RegressionReport(has_regressions=False, insufficient_data=True, summary="few")
    v = build_verdict(0.1, {}, rep)
    assert v.level == "directional" and "insufficient" in v.text.lower()
