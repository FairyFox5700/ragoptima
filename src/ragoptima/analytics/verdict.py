"""Honest verdict on a holdout result: never claims more than the evidence supports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel

from ragoptima.analytics.comparison import MetricComparison, RegressionReport

Level = Literal["confirmed", "directional", "improved_with_regressions", "not_confirmed",
               "holdout_consumed"]


class Verdict(BaseModel):
    level: Level
    text: str


def build_verdict(holdout_improvement: float, comparison: Mapping[str, MetricComparison],
                  regressions: RegressionReport,
                  primary_metrics: tuple[str, ...] = ("answer_correctness", "faithfulness",
                                                      "hallucination_rate")) -> Verdict:
    if holdout_improvement <= 0:
        return Verdict(level="not_confirmed",
                       text=f"Improvement not confirmed on the holdout set (scalar score change "
                            f"{holdout_improvement:+.4f}). Do not deploy on this evidence.")
    if regressions.has_regressions:
        names = ", ".join(r.metric for r in regressions.regressions)
        return Verdict(level="improved_with_regressions",
                       text=f"The holdout score improved ({holdout_improvement:+.4f}) but "
                            f"regressions were detected in: {names}. Do not deploy without "
                            "reviewing these trade-offs.")
    if regressions.insufficient_data:
        return Verdict(level="directional",
                       text=f"The holdout score improved ({holdout_improvement:+.4f}) but there is "
                            "insufficient data for regression and significance checks; treat as "
                            "directional only.")
    sig = [m for m in primary_metrics if m in comparison and comparison[m].significant
           and ((comparison[m].delta < 0) if m == "hallucination_rate" else (comparison[m].delta > 0))]
    if sig:
        return Verdict(level="confirmed",
                       text=f"Improvement confirmed on the holdout set ({holdout_improvement:+.4f}); "
                            f"statistically significant gains (95% bootstrap CI excludes 0) in: "
                            f"{', '.join(sig)}; no regressions against configured thresholds.")
    return Verdict(level="directional",
                   text=f"The holdout score improved ({holdout_improvement:+.4f}) with no "
                        "threshold regressions, but the difference is not statistically "
                        "significant on any primary metric: the 95% bootstrap CI includes 0. "
                        "Treat as directional, not established.")
