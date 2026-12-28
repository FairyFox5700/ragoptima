"""Correlations between parameters, metrics and the target, with sample-size honesty.

* parameter x metric: Spearman rho for numeric parameters (Bonett-Wright Fisher-z CI, normal
  approximation p-value) and the correlation ratio eta (sqrt of eta^2, one-way ANOVA F-test p-value) for
  categorical parameters. p-values are Holm-corrected across *all* parameter x metric tests.
* metric x metric: Spearman, with trade-offs derived from the sign and each metric's preferred
  direction ("better" for quality, "better" for lower cost...). Unknown directions are not guessed.
* parameter x parameter (numeric): large |rho| means the sampling design confounded two parameters,
  so their separate effects cannot be told apart from this data.

A correlation is an association in the sampled trials, never evidence of cause.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from ragoptima.analytics import stats
from ragoptima.analytics.comparison import PREFERRED_DIRECTION
from ragoptima.analytics.trial_table import TrialTable

HARD_MIN_TRIALS = 8
DEFAULT_MIN_SAMPLES = 30
CONFOUND_THRESHOLD = 0.7
TRADEOFF_THRESHOLD = 0.3


class ParamMetricCorrelation(BaseModel):
    param: str
    metric: str
    method: Literal["spearman", "eta"]
    value: float
    ci: tuple[float, float] | None = None
    p_value: float
    p_adjusted: float = 1.0
    n: int
    significant: bool = False  # Holm-adjusted p < 0.05
    reliable: bool = False  # n >= min_samples
    interpretation: str = ""


class MetricPair(BaseModel):
    a: str
    b: str
    value: float
    n: int
    tradeoff: bool | None = None  # None: direction of a metric unknown


class ParamPair(BaseModel):
    a: str
    b: str
    value: float
    n: int


class CorrelationReport(BaseModel):
    target: str
    n_trials: int
    min_samples: int
    insufficient_data: bool = False
    param_metric: list[ParamMetricCorrelation] = Field(default_factory=list)
    metric_metric: list[MetricPair] = Field(default_factory=list)
    param_param: list[ParamPair] = Field(default_factory=list)
    tradeoffs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=lambda: [
        "Correlation is association within the sampled trials, not causation.",
        "p-values for Spearman use a normal approximation and categorical ones a one-way ANOVA "
        "F-test (assumes roughly normal residuals). All are Holm-corrected across "
        "parameter x metric tests."])


def _preferred(direction: int) -> str:
    return "higher" if direction > 0 else "lower"


def _metric_columns(table: TrialTable, only: Sequence[str] | None = None) -> dict[str, np.ndarray]:
    cols: dict[str, np.ndarray] = {}
    for name in table.metric_names():
        if only is not None and name not in only:
            continue
        v = table.metric_values(name)
        ok = ~np.isnan(v)
        if ok.sum() >= HARD_MIN_TRIALS and np.ptp(v[ok]) > 1e-12:
            cols[name] = v
    if table.target not in cols and np.ptp(table.y) > 1e-12:
        cols[table.target] = table.y.copy()
    return cols


def correlation_analysis(table: TrialTable, seed: int = 0, min_samples: int = DEFAULT_MIN_SAMPLES,
                         directions: Mapping[str, int] | None = None,
                         metrics: Sequence[str] | None = None) -> CorrelationReport:
    """``seed`` is accepted for interface symmetry with the other analyses; every test used here
    is deterministic. ``metrics`` restricts the metrics examined (default: all reported ones);
    restricting it to the metrics you care about keeps the Holm correction from drowning the
    signal in dozens of irrelevant parameter x metric tests."""
    del seed
    rep = CorrelationReport(target=table.target, n_trials=table.n, min_samples=min_samples)
    if table.n < HARD_MIN_TRIALS:
        rep.insufficient_data = True
        rep.warnings.append(f"Only {table.n} usable trial(s); at least {HARD_MIN_TRIALS} are "
                            "needed before correlations are computed - none is reported.")
        return rep
    if table.n < min_samples:
        rep.warnings.append(f"{table.n} usable trials is below the recommended {min_samples}: "
                            "correlations are unstable and none is marked reliable.")
    dirs = {**PREFERRED_DIRECTION, **(directions or {})}
    cols = _metric_columns(table, metrics)

    tests: list[ParamMetricCorrelation] = []
    for pid in table.varied_params:
        mask = table.active_mask(pid)
        for mname, mv in cols.items():
            ok = mask & ~np.isnan(mv)
            n = int(ok.sum())
            if n < HARD_MIN_TRIALS:
                continue
            if table.kind(pid) == "numeric":
                rho = stats.spearman(table.numeric(pid)[ok], mv[ok])
                if rho is None:
                    continue
                tests.append(ParamMetricCorrelation(
                    param=pid, metric=mname, method="spearman", value=rho,
                    ci=stats.spearman_ci(rho, n), p_value=stats.spearman_p(rho, n), n=n))
            else:
                codes = table.codes(pid)[ok]
                if len(set(codes.tolist())) < 2 or np.ptp(mv[ok]) <= 1e-12:
                    continue
                eta2 = stats.variance_explained(mv[ok], codes)[0]
                p = stats.anova_p(mv[ok], codes)
                tests.append(ParamMetricCorrelation(
                    param=pid, metric=mname, method="eta", value=float(np.sqrt(eta2)),
                    p_value=p, n=n))
    adj = stats.holm([t.p_value for t in tests])
    for t, p_adj in zip(tests, adj, strict=True):
        t.p_adjusted = p_adj
        t.significant = p_adj < 0.05
        t.reliable = t.n >= min_samples
        if t.method == "spearman":
            direction = "higher" if t.value > 0 else "lower"
            t.interpretation = (f"Trials with larger {t.param} tended to have {direction} {t.metric} "
                                f"(rho={t.value:+.2f}, n={t.n})" + ("" if t.significant else
                                "; not distinguishable from noise after correction"))
        else:
            t.interpretation = (f"{t.param} levels are associated with differences in {t.metric} "
                                f"(eta={t.value:.2f}, n={t.n})" + ("" if t.significant else
                                "; not distinguishable from noise after correction"))
    tests.sort(key=lambda t: (-abs(t.value) if t.significant else 1.0, t.param, t.metric))
    rep.param_metric = tests

    names = list(cols)
    for x in range(len(names)):
        for z in range(x + 1, len(names)):
            a, b = names[x], names[z]
            ok = ~np.isnan(cols[a]) & ~np.isnan(cols[b])
            rho = stats.spearman(cols[a][ok], cols[b][ok]) if ok.sum() >= HARD_MIN_TRIALS else None
            if rho is None:
                continue
            da, db = dirs.get(a), dirs.get(b)
            trade: bool | None = None
            if da and db:
                trade = rho * da * db < -TRADEOFF_THRESHOLD
                if trade:
                    direction = "higher" if rho > 0 else "lower"
                    rep.tradeoffs.append(
                        f"Trials with higher {a} tended to have {direction} {b} (rho={rho:+.2f}, "
                        f"n={int(ok.sum())}); since {_preferred(da)} {a} and {_preferred(db)} {b} "
                        "are preferred, being better on one went with being worse on the other "
                        "in these trials.")
            rep.metric_metric.append(MetricPair(a=a, b=b, value=rho, n=int(ok.sum()),
                                                tradeoff=trade))

    numeric = [p for p in table.varied_params if table.kind(p) == "numeric"]
    for x in range(len(numeric)):
        for z in range(x + 1, len(numeric)):
            a, b = numeric[x], numeric[z]
            ok = table.active_mask(a) & table.active_mask(b)
            if ok.sum() < HARD_MIN_TRIALS:
                continue
            rho = stats.spearman(table.numeric(a)[ok], table.numeric(b)[ok])
            if rho is not None and abs(rho) >= 0.5:
                rep.param_param.append(ParamPair(a=a, b=b, value=rho, n=int(ok.sum())))
    strong = [p for p in rep.param_param if abs(p.value) >= CONFOUND_THRESHOLD]
    if strong:
        rep.warnings.append(
            "Confounded sampling: " + ", ".join(f"{p.a}~{p.b} (rho={p.value:+.2f})" for p in strong)
            + ". Their separate associations with metrics cannot be distinguished in this data.")
    return rep
