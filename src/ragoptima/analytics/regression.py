"""Configurable regression detector.

A *rule* names a metric, its direction, and how much worsening is tolerated (absolute and/or
relative) and/or an absolute budget for the candidate. Rules are evaluated on *paired* per-case
data with a seeded bootstrap, which separates two situations the point-estimate detector in
``comparison.py`` cannot:

* ``confirmed`` - the CI of the loss lies entirely beyond the tolerance;
* ``suspected`` - the point estimate is beyond the tolerance but the CI still includes tolerable
  values (noise could explain it).

Which of the two fails a run is configurable (``fail_on``). Too few paired cases yields
``insufficient_data``, never a silent pass. Optionally the same rules run per slice (e.g. question
category) to expose regressions that a flat average hides; slice findings are informational unless
``slices_affect_verdict`` is set (many slices x many rules means many chances of a fluke).

The result converts to the legacy :class:`~ragoptima.analytics.comparison.RegressionReport` via
:meth:`RegressionDetection.to_report`, so the honest-verdict pipeline accepts either detector.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, model_validator

from ragoptima.analytics.comparison import (
    QUALITY_HIGHER_BETTER,
    Regression,
    RegressionReport,
    RegressionThresholds,
)
from ragoptima.evaluation.evaluators import CaseEvaluation

Direction = Literal["higher_is_better", "lower_is_better"]
Status = Literal["confirmed", "suspected", "within_tolerance", "insufficient_data"]
Statistic = Callable[[np.ndarray], np.ndarray]

# aggregate metric name -> (per-case metric, statistic over cases along the last axis)
_STATS: dict[str, tuple[str, Statistic]] = {
    "p50_latency_ms": ("latency_ms", lambda a: np.percentile(a, 50, axis=-1)),
    "p95_latency_ms": ("latency_ms", lambda a: np.percentile(a, 95, axis=-1)),
    "p99_latency_ms": ("latency_ms", lambda a: np.percentile(a, 99, axis=-1)),
    "avg_latency_ms": ("latency_ms", lambda a: a.mean(axis=-1)),
    "cost_per_query": ("cost", lambda a: a.mean(axis=-1)),
}


class MetricRule(BaseModel):
    metric: str
    direction: Direction
    max_abs_change: float | None = Field(default=None, ge=0)  # tolerated worsening, absolute
    max_rel_change: float | None = Field(default=None, ge=0)  # tolerated worsening, vs baseline
    absolute_limit: float | None = None  # budget: candidate must not exceed (lower) / fall below (higher)
    severity: Literal["critical", "warning"] = "critical"

    @model_validator(mode="after")
    def _needs_tolerance(self) -> MetricRule:
        if self.max_abs_change is None and self.max_rel_change is None \
                and self.absolute_limit is None:
            raise ValueError("a rule needs a tolerance (max_abs_change / max_rel_change) or an "
                             "absolute_limit")
        return self


class RegressionConfig(BaseModel):
    rules: list[MetricRule]
    min_samples: int = Field(default=30, ge=1)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    n_bootstrap: int = Field(default=1000, ge=100)
    fail_on: Literal["confirmed", "suspected"] = "suspected"
    check_slices: bool = False
    slices_affect_verdict: bool = False
    min_group_size: int = Field(default=10, ge=2)

    @classmethod
    def from_thresholds(cls, t: RegressionThresholds) -> RegressionConfig:
        rules = [MetricRule(metric=m, direction="higher_is_better", max_abs_change=t.max_quality_drop)
                 for m in QUALITY_HIGHER_BETTER]
        rules.append(MetricRule(metric="hallucination_rate", direction="lower_is_better",
                                max_abs_change=t.max_hallucination_increase))
        rules.append(MetricRule(metric="p95_latency_ms", direction="lower_is_better",
                                max_rel_change=t.max_latency_increase_ratio,
                                absolute_limit=t.max_p95_latency_ms))
        rules.append(MetricRule(metric="cost_per_query", direction="lower_is_better",
                                max_rel_change=t.max_cost_increase_ratio))
        return cls(rules=rules, min_samples=t.min_samples)

    @classmethod
    def default(cls) -> RegressionConfig:
        return cls.from_thresholds(RegressionThresholds())


class RegressionFinding(BaseModel):
    metric: str
    scope: str  # "overall" | "slice:<label>"
    status: Status
    severity: Literal["critical", "warning"]
    baseline: float | None
    candidate: float | None
    worse_by: float | None  # > 0 means the candidate is worse
    tolerance: float | None
    ci: tuple[float, float] | None  # CI of worse_by
    n: int
    reason: str


class RegressionDetection(BaseModel):
    has_regressions: bool
    has_critical: bool
    insufficient_data: bool
    findings: list[RegressionFinding] = Field(default_factory=list)
    slice_findings: list[RegressionFinding] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    not_checked: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    n_paired: int
    summary: str
    config: RegressionConfig

    def to_report(self) -> RegressionReport:
        regs = [Regression(metric=f.metric, baseline=f.baseline or 0.0, candidate=f.candidate or 0.0,
                           change=(f.candidate or 0.0) - (f.baseline or 0.0), reason=f.reason)
                for f in self.findings if f.status in ("confirmed", "suspected")
                and self._fails(f.status)]
        return RegressionReport(has_regressions=self.has_regressions,
                                insufficient_data=self.insufficient_data, regressions=regs,
                                improvements=self.improvements, summary=self.summary)

    def _fails(self, status: str) -> bool:
        return status == "confirmed" or (status == "suspected" and self.config.fail_on == "suspected")


def _series(cases: Mapping[str, CaseEvaluation], metric: str) -> dict[str, float]:
    per_case = _STATS.get(metric, (metric, None))[0]
    out: dict[str, float] = {}
    for cid, e in cases.items():
        v = e.metrics.get(per_case)
        if v is not None:
            out[cid] = float(v)
    return out


def _stat(metric: str) -> Statistic:
    return _STATS[metric][1] if metric in _STATS else (lambda a: a.mean(axis=-1))


def _fmt(metric: str, v: float) -> str:
    return f"{v:.0f}" if "latency" in metric else f"{v:.3g}"


class RegressionDetector:
    def __init__(self, config: RegressionConfig | None = None) -> None:
        self.config = config or RegressionConfig.default()

    # ------------------------------------------------------------------ one rule, one scope
    def _evaluate(self, rule: MetricRule, b: np.ndarray, c: np.ndarray, scope: str, seed: int,
                  enough: bool) -> list[RegressionFinding]:
        cfg = self.config
        stat = _stat(rule.metric)
        n = len(b)
        sign = 1.0 if rule.direction == "higher_is_better" else -1.0
        base_v, cand_v = float(stat(b)), float(stat(c))
        worse_by = sign * (base_v - cand_v)
        if not enough:
            return [RegressionFinding(
                metric=rule.metric, scope=scope, status="insufficient_data", severity=rule.severity,
                baseline=base_v, candidate=cand_v, worse_by=worse_by, tolerance=None, ci=None, n=n,
                reason=f"only {n} paired cases (< {cfg.min_samples}): not enough data to judge")]
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, n, size=(cfg.n_bootstrap, n))
        bs_b, bs_c = stat(b[idx]), stat(c[idx])
        w = sign * (bs_b - bs_c)
        alpha = (1 - cfg.confidence) / 2
        lo, hi = float(np.quantile(w, alpha)), float(np.quantile(w, 1 - alpha))
        findings: list[RegressionFinding] = []
        tols = []
        if rule.max_abs_change is not None:
            tols.append(rule.max_abs_change)
        if rule.max_rel_change is not None and abs(base_v) > 1e-12:
            tols.append(rule.max_rel_change * abs(base_v))
        tol = min(tols) if tols else None
        if tol is not None and worse_by > tol:
            status: Status = "confirmed" if lo > tol else "suspected"
            rel = f" ({worse_by / abs(base_v):.0%})" if abs(base_v) > 1e-12 else ""
            verb = "dropped" if rule.direction == "higher_is_better" else "increased"
            findings.append(RegressionFinding(
                metric=rule.metric, scope=scope, status=status, severity=rule.severity,
                baseline=base_v, candidate=cand_v, worse_by=worse_by, tolerance=tol, ci=(lo, hi),
                n=n, reason=(f"{verb} by {_fmt(rule.metric, worse_by)}{rel}, beyond the tolerated "
                             f"{_fmt(rule.metric, tol)}; {int(cfg.confidence * 100)}% bootstrap CI of "
                             f"the loss [{_fmt(rule.metric, lo)}, {_fmt(rule.metric, hi)}]"
                             + ("" if status == "confirmed" else " still includes tolerable values"))))
        if rule.absolute_limit is not None:
            lim = rule.absolute_limit
            breach = cand_v > lim if rule.direction == "lower_is_better" else cand_v < lim
            if breach:
                if rule.direction == "lower_is_better":
                    confirmed = float(np.quantile(bs_c, alpha)) > lim
                else:
                    confirmed = float(np.quantile(bs_c, 1 - alpha)) < lim
                findings.append(RegressionFinding(
                    metric=rule.metric, scope=scope, severity=rule.severity,
                    status="confirmed" if confirmed else "suspected", baseline=base_v,
                    candidate=cand_v, worse_by=worse_by, tolerance=lim, ci=(lo, hi), n=n,
                    reason=f"{rule.metric} {_fmt(rule.metric, cand_v)} breaches the budget of "
                           f"{_fmt(rule.metric, lim)}"))
        if not findings:
            findings.append(RegressionFinding(
                metric=rule.metric, scope=scope, status="within_tolerance", severity=rule.severity,
                baseline=base_v, candidate=cand_v, worse_by=worse_by, tolerance=tol, ci=(lo, hi),
                n=n, reason="within tolerance"))
        return findings

    @staticmethod
    def _paired(baseline: Sequence[CaseEvaluation], candidate: Sequence[CaseEvaluation],
                metric: str) -> tuple[list[str], np.ndarray, np.ndarray]:
        bm = {e.case_id: e for e in baseline if e.error is None}
        cm = {e.case_id: e for e in candidate if e.error is None}
        bs, cs = _series(bm, metric), _series(cm, metric)
        ids = sorted(set(bs) & set(cs))
        return ids, np.array([bs[i] for i in ids]), np.array([cs[i] for i in ids])

    # ------------------------------------------------------------------ public
    def detect(self, baseline: Sequence[CaseEvaluation], candidate: Sequence[CaseEvaluation],
               groups: Mapping[str, str] | None = None, seed: int = 0) -> RegressionDetection:
        cfg = self.config
        findings: list[RegressionFinding] = []
        slice_findings: list[RegressionFinding] = []
        improvements: list[str] = []
        not_checked: list[str] = []
        notes: list[str] = []
        n_paired = 0
        skipped_groups: set[str] = set()
        for k, rule in enumerate(cfg.rules):
            ids, b, c = self._paired(baseline, candidate, rule.metric)
            if len(ids) == 0:
                not_checked.append(rule.metric)
                continue
            n_paired = max(n_paired, len(ids))
            overall = self._evaluate(rule, b, c, "overall", seed + k, len(ids) >= cfg.min_samples)
            findings.extend(f for f in overall if f.status != "within_tolerance")
            top = overall[0]
            tols = [t for t in (rule.max_abs_change, rule.max_rel_change) if t is not None]
            if top.status != "insufficient_data" and top.worse_by is not None \
                    and -top.worse_by > (min(tols) if tols else 0.0) + 1e-9 and top.worse_by < 0:
                improvements.append(rule.metric)
            if cfg.check_slices and groups:
                labels = np.array([groups.get(i, "ungrouped") for i in ids])
                for label in sorted(set(labels.tolist())):
                    sel = labels == label
                    if int(sel.sum()) < cfg.min_group_size:
                        skipped_groups.add(label)
                        continue
                    sf = self._evaluate(rule, b[sel], c[sel], f"slice:{label}", seed + 1000 + k,
                                        True)
                    slice_findings.extend(f for f in sf if f.status != "within_tolerance")
        for label in sorted(skipped_groups):
            notes.append(f"slice '{label}' skipped: fewer than {cfg.min_group_size} paired cases")
        if cfg.check_slices and slice_findings:
            notes.append("Slice findings multiply the number of comparisons; treat 'suspected' slice "
                         "results as leads, not conclusions.")
        insufficient = bool(findings) and all(f.status == "insufficient_data" for f in findings) \
            or (n_paired > 0 and n_paired < cfg.min_samples)

        def fails(f: RegressionFinding) -> bool:
            return f.status == "confirmed" or (f.status == "suspected" and cfg.fail_on == "suspected")

        failing = [f for f in findings if fails(f)]
        slice_failing = [f for f in slice_findings if fails(f)] if cfg.slices_affect_verdict else []
        has = bool(failing or slice_failing)
        critical = any(f.severity == "critical" for f in failing + slice_failing)
        return RegressionDetection(
            has_regressions=has, has_critical=critical, insufficient_data=insufficient,
            findings=findings, slice_findings=slice_findings, improvements=improvements,
            not_checked=not_checked, notes=notes, n_paired=n_paired, config=cfg,
            summary=self._summary(failing + slice_failing, insufficient, n_paired, not_checked))

    def _summary(self, failing: Sequence[RegressionFinding], insufficient: bool, n: int,
                 not_checked: Sequence[str]) -> str:
        if insufficient:
            return (f"Only {n} paired cases (< {self.config.min_samples}); regression detection "
                    "skipped - not enough data to judge.")
        if not failing:
            tail = f" (not checked, metric absent: {', '.join(not_checked)})" if not_checked else ""
            return "No regressions detected against the configured rules." + tail
        parts = [f"{f.metric}{'' if f.scope == 'overall' else ' [' + f.scope + ']'}: {f.reason} "
                 f"[{f.status}]" for f in failing]
        return "Regressions: " + "; ".join(parts) + "."
