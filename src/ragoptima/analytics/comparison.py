"""Paired comparison with bootstrap confidence intervals, and regression detection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from ragoptima.evaluation.evaluators import CaseEvaluation

N_BOOTSTRAP = 2000

QUALITY_HIGHER_BETTER = ("answer_correctness", "recall@k", "faithfulness", "citation_accuracy")
PREFERRED_DIRECTION = {  # metric -> +1 higher is better, -1 lower is better
    **dict.fromkeys(QUALITY_HIGHER_BETTER, 1),
    "context_precision": 1, "context_recall": 1, "mrr": 1, "ndcg@k": 1, "precision@k": 1,
    "hit_rate@k": 1, "abstention_accuracy": 1, "answer_relevance": 1,
    "hallucination_rate": -1, "p95_latency_ms": -1, "p50_latency_ms": -1,
    "avg_latency_ms": -1, "cost_per_query": -1, "error_rate": -1,
}


def config_diff(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k in sorted(set(baseline) | set(candidate)):
        a, b = baseline.get(k), candidate.get(k)
        if a != b:
            out[k] = {"baseline": a, "candidate": b}
    return out


class MetricComparison(BaseModel):
    metric: str
    baseline: float
    candidate: float
    delta: float
    ci_low: float
    ci_high: float
    n_pairs: int
    significant: bool
    note: str = ""


def compare_runs(baseline: Sequence[CaseEvaluation], candidate: Sequence[CaseEvaluation],
                 seed: int = 0, min_pairs: int = 20,
                 confidence: float = 0.95) -> dict[str, MetricComparison]:
    """Paired bootstrap on per-case differences, matched by ``case_id``. A difference is called
    significant only when the CI excludes zero AND there are at least ``min_pairs`` pairs. The
    CI treats cases as independent and ignores optimizer selection bias."""
    b_map = {e.case_id: e for e in baseline if e.error is None}
    c_map = {e.case_id: e for e in candidate if e.error is None}
    common = sorted(set(b_map) & set(c_map))
    names: list[str] = []
    for cid in common:
        for k in b_map[cid].metrics:
            if k not in names and k in c_map[cid].metrics:
                names.append(k)
    rng = np.random.default_rng(seed)
    out: dict[str, MetricComparison] = {}
    alpha = (1 - confidence) / 2
    for name in names:
        pairs = [(b_map[c].metrics[name], c_map[c].metrics[name]) for c in common
                 if b_map[c].metrics.get(name) is not None and c_map[c].metrics.get(name) is not None]
        if not pairs:
            continue
        b = np.array([p[0] for p in pairs], dtype=float)
        c = np.array([p[1] for p in pairs], dtype=float)
        diffs = c - b
        n = len(diffs)
        idx = rng.integers(0, n, size=(N_BOOTSTRAP, n))
        means = diffs[idx].mean(axis=1)
        lo, hi = float(np.quantile(means, alpha)), float(np.quantile(means, 1 - alpha))
        enough = n >= min_pairs
        sig = enough and (lo > 0 or hi < 0)
        out[name] = MetricComparison(
            metric=name, baseline=float(b.mean()), candidate=float(c.mean()),
            delta=float(diffs.mean()), ci_low=lo, ci_high=hi, n_pairs=n, significant=bool(sig),
            note="" if enough else f"sample too small ({n} < {min_pairs}): not tested for significance")
    return out


class RegressionThresholds(BaseModel):
    max_quality_drop: float = 0.02  # absolute, for higher-is-better quality metrics
    max_hallucination_increase: float = 0.02
    max_latency_increase_ratio: float = 0.25
    max_cost_increase_ratio: float = 0.25
    max_p95_latency_ms: float | None = None  # absolute budget
    min_samples: int = 30


class Regression(BaseModel):
    metric: str
    baseline: float
    candidate: float
    change: float
    reason: str


class RegressionReport(BaseModel):
    has_regressions: bool
    insufficient_data: bool = False
    regressions: list[Regression] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    summary: str


def detect_regressions(baseline: Mapping[str, float | None], candidate: Mapping[str, float | None],
                       thresholds: RegressionThresholds, n_samples: int) -> RegressionReport:
    if n_samples < thresholds.min_samples:
        return RegressionReport(
            has_regressions=False, insufficient_data=True,
            summary=f"Only {n_samples} samples (< {thresholds.min_samples}); regression "
                    "detection skipped - not enough data to judge.")
    regs: list[Regression] = []
    ups: list[str] = []
    t = thresholds
    for metric, direction in PREFERRED_DIRECTION.items():
        b, c = baseline.get(metric), candidate.get(metric)
        if b is None or c is None:
            continue
        change = c - b
        reason = None
        if metric in QUALITY_HIGHER_BETTER and change < -t.max_quality_drop:
            reason = f"dropped by {-change:.3f} (> allowed {t.max_quality_drop})"
        elif metric == "hallucination_rate" and change > t.max_hallucination_increase:
            reason = f"increased by {change:.3f} (> allowed {t.max_hallucination_increase})"
        elif metric == "p95_latency_ms":
            if t.max_p95_latency_ms is not None and c > t.max_p95_latency_ms:
                reason = f"{c:.0f} ms exceeds the latency budget of {t.max_p95_latency_ms:.0f} ms"
            elif b > 0 and change / b > t.max_latency_increase_ratio:
                reason = f"increased by {change / b:.0%} (> allowed {t.max_latency_increase_ratio:.0%})"
        elif metric == "cost_per_query" and b > 0 and change / b > t.max_cost_increase_ratio:
            reason = f"increased by {change / b:.0%} (> allowed {t.max_cost_increase_ratio:.0%})"
        if reason:
            regs.append(Regression(metric=metric, baseline=b, candidate=c, change=change, reason=reason))
        elif change * direction > 0 and abs(change) > 1e-9:
            ups.append(metric)
    if not regs:
        return RegressionReport(has_regressions=False, improvements=ups,
                                summary="No regressions detected against the configured thresholds.")
    sentence = ""
    gained = [f"{m} {'increased' if candidate[m] > baseline[m] else 'decreased'} "  # type: ignore[operator]
              f"({baseline[m]:.3g} -> {candidate[m]:.3g})"
              for m in ups if baseline.get(m) is not None and candidate.get(m) is not None]
    if gained:
        sentence = "Improved: " + ", ".join(gained) + ". "
    lost = "; ".join(f"{r.metric} {'decreased' if r.change < 0 else 'increased'} ({r.baseline:.3g} -> "
                     f"{r.candidate:.3g}): {r.reason}" for r in regs)
    verdict = f"{sentence}Regressions: {lost}. This configuration does not satisfy the quality constraints."
    return RegressionReport(has_regressions=True, regressions=regs, improvements=ups, summary=verdict)
