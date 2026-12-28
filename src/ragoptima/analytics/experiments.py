"""Experiment comparison: two stored evaluations, paired by case, with bootstrap CIs.

Pure functions over evaluation records (as returned by ``Repository.get_evaluation``): they read
nothing else, so a comparison can never reach the holdout or feed back into an optimizer. What a
comparison *says* is limited to: on these paired cases, the per-case metric difference was X with a
Y% bootstrap CI. It does not generalize beyond the case set, ignores any optimizer selection bias,
and treats cases as independent.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field

from ragoptima.analytics.comparison import (
    MetricComparison,
    compare_runs,
    config_diff,
)
from ragoptima.analytics.regression import RegressionConfig, RegressionDetection, RegressionDetector
from ragoptima.evaluation.evaluators import CaseEvaluation

MIN_PAIRS = 20

Confidence = Literal["insufficient", "low", "medium", "high"]


class ExperimentComparison(BaseModel):
    baseline_evaluation_id: str
    candidate_evaluation_id: str
    baseline_config_id: str | None = None
    candidate_config_id: str | None = None
    partition: str
    config_diff: dict[str, dict[str, Any]]
    n_paired: int
    n_unpaired_baseline: int
    n_unpaired_candidate: int
    seed: int
    confidence_level: float
    metrics: dict[str, MetricComparison]
    aggregate_delta: dict[str, dict[str, float | None]]
    regression: RegressionDetection
    confidence: Confidence
    summary: str
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


def _confidence(n_paired: int, min_pairs: int, n_adjusted_hits: int) -> Confidence:
    if n_paired < min_pairs // 2:
        return "insufficient"
    if n_paired < min_pairs:
        return "low"
    if n_paired >= 100 and n_adjusted_hits:
        return "high"
    return "medium"


def compare_experiments(
        baseline: Mapping[str, Any], candidate: Mapping[str, Any], *,
        baseline_config: Mapping[str, Any] | None = None,
        candidate_config: Mapping[str, Any] | None = None, seed: int = 0,
        min_pairs: int = MIN_PAIRS, confidence: float = 0.95,
        regression: RegressionConfig | None = None,
        groups: Mapping[str, str] | None = None) -> ExperimentComparison:
    if baseline["id"] == candidate["id"]:
        raise ValueError("baseline and candidate are the same evaluation; nothing to compare")
    if baseline["partition"] != candidate["partition"]:
        raise ValueError(
            f"evaluations are on different partitions ({baseline['partition']!r} vs "
            f"{candidate['partition']!r}); paired comparison needs the same case set")
    b_cases: list[CaseEvaluation] = list(baseline["case_evaluations"])
    c_cases: list[CaseEvaluation] = list(candidate["case_evaluations"])
    b_ids = {e.case_id for e in b_cases if e.error is None}
    c_ids = {e.case_id for e in c_cases if e.error is None}
    paired = sorted(b_ids & c_ids)
    if not paired:
        raise ValueError("no paired cases: the two evaluations share no successfully evaluated "
                         "case ids")
    metrics = compare_runs(b_cases, c_cases, seed=seed, min_pairs=min_pairs, confidence=confidence)
    detector = RegressionDetector(regression or RegressionConfig.default())
    reg = detector.detect(b_cases, c_cases, groups=groups, seed=seed)

    ba, ca = baseline["aggregate"].metrics, candidate["aggregate"].metrics
    agg: dict[str, dict[str, float | None]] = {}
    for k in sorted(set(ba) | set(ca)):
        x, y = ba.get(k), ca.get(k)
        agg[k] = {"baseline": x, "candidate": y,
                  "delta": (y - x) if x is not None and y is not None else None}

    warnings: list[str] = []
    un_b, un_c = len(b_ids - c_ids), len(c_ids - b_ids)
    if un_b or un_c:
        warnings.append(f"{un_b} baseline-only and {un_c} candidate-only case(s) are unpaired and "
                        "were left out of the paired comparison.")
    if len(paired) < min_pairs:
        warnings.append(f"Only {len(paired)} paired cases (fewer than {min_pairs}): differences "
                        "are not tested for significance.")
    hits = [m for m, v in metrics.items() if v.significant_adjusted]
    better = [m for m in hits if metrics[m].outcome == "better"]
    worse = [m for m in hits if metrics[m].outcome == "worse"]
    different = [m for m in hits if metrics[m].outcome == "different"]
    bits = [f"Paired comparison on {len(paired)} {baseline['partition']} cases "
            f"({int(confidence * 100)}% bootstrap CIs, Holm-adjusted)."]
    if better:
        bits.append("Clearly better: " + ", ".join(better) + ".")
    if worse:
        bits.append("Clearly worse: " + ", ".join(worse) + ".")
    if different:
        bits.append("Different (no preferred direction known): " + ", ".join(different) + ".")
    if not hits:
        bits.append("No metric differs clearly from zero after correction for multiple metrics.")
    bits.append(reg.summary)
    return ExperimentComparison(
        baseline_evaluation_id=str(baseline["id"]), candidate_evaluation_id=str(candidate["id"]),
        baseline_config_id=baseline.get("config_id"), candidate_config_id=candidate.get("config_id"),
        partition=str(baseline["partition"]),
        config_diff=config_diff(baseline_config or {}, candidate_config or {}),
        n_paired=len(paired), n_unpaired_baseline=un_b, n_unpaired_candidate=un_c, seed=seed,
        confidence_level=confidence, metrics=metrics, aggregate_delta=agg, regression=reg,
        confidence=_confidence(len(paired), min_pairs, len(hits)),
        summary=" ".join(bits), warnings=warnings,
        caveats=[
            "Cases are treated as independent; correlated cases make the intervals too narrow.",
            "Intervals describe this case set only and ignore selection bias if either "
            "configuration was chosen by an optimizer on related data.",
            "A comparison is descriptive; it does not establish why the configurations differ.",
        ])
