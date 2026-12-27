"""One-parameter-at-a-time sensitivity of a target to each parameter, read from trial data.

* **Profiles**: mean target per level (categorical) or per quantile bin / exact value (numeric),
  with standard errors, counts and the contributing trial ids.
* **Trend** (numeric): Spearman correlation (Holm-corrected across parameters) plus monotonicity of
  the binned means -> increasing / decreasing / non_monotonic / flat.
* **One-factor pairs**: pairs of trials whose normalized configurations differ in *exactly one*
  parameter. These are the closest thing to controlled comparisons the data contain; with
  random/TPE sampling they are rare, so their absence is reported, not hidden.

Everything is association within the sampled trials, not a causal effect.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from ragoptima.analytics import stats
from ragoptima.analytics.trial_table import TrialTable

HARD_MIN_TRIALS = 8
DEFAULT_MIN_SAMPLES = 30
MAX_PAIRS = 100

Trend = Literal["increasing", "decreasing", "non_monotonic", "flat", "not_applicable", "insufficient"]


class ProfilePoint(BaseModel):
    label: str
    low: float | None = None
    high: float | None = None
    n: int
    mean: float
    se: float | None = None
    trial_ids: list[int]


class ParamSensitivity(BaseModel):
    param: str
    kind: str
    n_active: int
    profile: list[ProfilePoint]
    effect_range: float
    normalized_effect: float  # effect_range / (max(y) - min(y))
    best_level: str | None = None
    trend: Trend
    spearman: float | None = None
    spearman_p_adjusted: float | None = None
    reliable: bool
    n_one_factor_pairs: int = 0
    mean_abs_one_factor_delta: float | None = None
    notes: list[str] = Field(default_factory=list)


class OneFactorPair(BaseModel):
    param: str
    trial_a: int
    trial_b: int
    from_value: Any
    to_value: Any
    delta: float  # target(b) - target(a)


class SensitivityReport(BaseModel):
    target: str
    higher_is_better: bool
    n_trials: int
    min_samples: int
    insufficient_data: bool = False
    parameters: list[ParamSensitivity] = Field(default_factory=list)
    one_factor: list[OneFactorPair] = Field(default_factory=list)
    local_to_best: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=lambda: [
        "Profiles are associations within the sampled trials, not causal effects.",
        "Other parameters vary between trials, so a profile mixes the parameter's own association "
        "with whatever else co-varied."])


def _fmt(v: float) -> str:
    return f"{v:g}"


def _profile(table: TrialTable, pid: str, mask: np.ndarray, max_bins: int) -> list[ProfilePoint]:
    ids = np.array(table.trial_ids)[mask]
    y = table.y[mask]
    pts: list[ProfilePoint] = []
    if table.kind(pid) == "categorical":
        codes = table.codes(pid)[mask]
        levels = table.levels(pid)
        for i, lv in enumerate(levels):
            sel = codes == i
            if not sel.any():
                continue
            m, se = stats.mean_and_se(y[sel])
            pts.append(ProfilePoint(label=str(lv), n=int(sel.sum()), mean=m,
                                    se=None if np.isnan(se) else se,
                                    trial_ids=[int(t) for t in ids[sel]]))
        return pts
    v = table.numeric(pid)[mask]
    uniq = np.unique(v)
    labels = np.searchsorted(uniq, v) if len(uniq) <= max_bins else stats.quantile_bins(v, max_bins)
    for b in sorted(set(labels.tolist())):
        sel = labels == b
        lo, hi = float(v[sel].min()), float(v[sel].max())
        m, se = stats.mean_and_se(y[sel])
        pts.append(ProfilePoint(
            label=_fmt(lo) if lo == hi else f"[{_fmt(lo)}, {_fmt(hi)}]", low=lo, high=hi,
            n=int(sel.sum()), mean=m, se=None if np.isnan(se) else se,
            trial_ids=[int(t) for t in ids[sel]]))
    return pts


def _trend(means: list[float], effect_range: float) -> Trend:
    if len(means) < 2:
        return "flat"
    tol = 0.15 * effect_range
    diffs = np.diff(means)
    if (diffs >= -tol).all() and means[-1] > means[0]:
        return "increasing"
    if (diffs <= tol).all() and means[-1] < means[0]:
        return "decreasing"
    return "non_monotonic"


def one_factor_pairs(table: TrialTable) -> list[OneFactorPair]:
    """Pairs of trials whose normalized configs differ in exactly one parameter (a < b by id)."""
    keys = sorted(table.norm_configs[0]) if table.norm_configs else []
    out: list[OneFactorPair] = []
    for pid in table.varied_params:
        buckets: dict[tuple[Any, ...], list[int]] = {}
        for i, cfg in enumerate(table.norm_configs):
            buckets.setdefault(tuple(cfg[k] for k in keys if k != pid), []).append(i)
        for rows in buckets.values():
            for x in range(len(rows)):
                for z in range(x + 1, len(rows)):
                    a, b = rows[x], rows[z]
                    if table.norm_configs[a][pid] == table.norm_configs[b][pid]:
                        continue
                    out.append(OneFactorPair(
                        param=pid, trial_a=table.trial_ids[a], trial_b=table.trial_ids[b],
                        from_value=table.norm_configs[a][pid], to_value=table.norm_configs[b][pid],
                        delta=float(table.y[b] - table.y[a])))
    return out


def sensitivity_analysis(table: TrialTable, seed: int = 0,
                         min_samples: int = DEFAULT_MIN_SAMPLES, max_bins: int = 5,
                         ) -> SensitivityReport:
    rep = SensitivityReport(target=table.target, higher_is_better=table.higher_is_better,
                            n_trials=table.n, min_samples=min_samples)
    too_few = table.n < HARD_MIN_TRIALS
    if too_few:
        rep.insufficient_data = True
        rep.warnings.append(f"Only {table.n} usable trial(s); at least {HARD_MIN_TRIALS} are "
                            "needed for sensitivity profiles - none is reported. Exact "
                            "one-factor trial pairs (below) do not depend on sample size.")
    elif table.n < min_samples:
        rep.warnings.append(f"{table.n} usable trials is below the recommended {min_samples}: "
                            "profiles are noisy and no parameter is marked reliable.")
    ptp = float(np.ptp(table.y))
    pairs = one_factor_pairs(table)
    by_param_pairs: dict[str, list[OneFactorPair]] = {}
    for pr in pairs:
        by_param_pairs.setdefault(pr.param, []).append(pr)

    rows: list[ParamSensitivity] = []
    numeric_p: dict[str, float] = {}
    for pid in ([] if too_few else table.varied_params):
        mask = table.active_mask(pid)
        n_act = int(mask.sum())
        prof = _profile(table, pid, mask, max_bins)
        means = [pt.mean for pt in prof]
        eff = float(max(means) - min(means)) if means else 0.0
        norm_eff = eff / ptp if ptp > 1e-12 else 0.0
        best = None
        if prof:
            pick = max(prof, key=lambda pt: pt.mean) if table.higher_is_better else min(
                prof, key=lambda pt: pt.mean)
            best = pick.label
        rho, p_raw = None, None
        if table.kind(pid) == "numeric" and n_act >= 5:
            xv = table.numeric(pid)[mask]
            rho = stats.spearman(xv, table.y[mask])
            if rho is not None:
                p_raw = stats.spearman_p(rho, n_act)
                numeric_p[pid] = p_raw
        reliable = n_act >= min_samples and bool(prof) and min(pt.n for pt in prof) >= 3
        notes = []
        if n_act < table.n:
            notes.append(f"conditional parameter: active in {n_act} of {table.n} trials")
        if prof and min(pt.n for pt in prof) < 3:
            notes.append("some levels/bins have fewer than 3 trials; their means are unreliable")
        op = by_param_pairs.get(pid, [])
        rows.append(ParamSensitivity(
            param=pid, kind=table.kind(pid), n_active=n_act, profile=prof, effect_range=eff,
            normalized_effect=norm_eff, best_level=best,
            trend="not_applicable" if table.kind(pid) == "categorical" else "insufficient",
            spearman=rho, spearman_p_adjusted=None, reliable=reliable,
            n_one_factor_pairs=len(op),
            mean_abs_one_factor_delta=float(np.mean([abs(x.delta) for x in op])) if op else None,
            notes=notes))
    adj = dict(zip(numeric_p, stats.holm(list(numeric_p.values())), strict=True))
    for r in rows:
        if r.kind != "numeric":
            continue
        if r.param in adj:
            r.spearman_p_adjusted = adj[r.param]
            r.trend = ("flat" if adj[r.param] > 0.05
                       else _trend([pt.mean for pt in r.profile], r.effect_range))
    rows.sort(key=lambda r: (-r.normalized_effect, r.param))
    rep.parameters = rows
    pairs.sort(key=lambda x: (-abs(x.delta), x.param, x.trial_a, x.trial_b))
    if len(pairs) > MAX_PAIRS:
        rep.warnings.append(f"{len(pairs)} one-factor pairs found; the {MAX_PAIRS} with the largest "
                            "absolute difference are listed.")
    rep.one_factor = pairs[:MAX_PAIRS]
    if not pairs:
        rep.warnings.append("No two trials differ in exactly one parameter: there are no "
                            "controlled single-parameter comparisons in this data.")
    # neighbours of the best feasible trial
    feas = [i for i, f in enumerate(table.feasible) if f]
    if feas:
        key = (lambda i: table.y[i]) if table.higher_is_better else (lambda i: -table.y[i])
        best_i = max(feas, key=key)
        bid = table.trial_ids[best_i]
        neigh = []
        for pr in pairs:
            if bid in (pr.trial_a, pr.trial_b):
                other = pr.trial_b if pr.trial_a == bid else pr.trial_a
                oi = table.trial_ids.index(other)
                neigh.append({"trial_id": other, "param": pr.param,
                              "from": table.norm_configs[best_i][pr.param],
                              "to": table.norm_configs[oi][pr.param],
                              "delta": float(table.y[oi] - table.y[best_i])})
        rep.local_to_best = {"best_trial": bid, "best_value": float(table.y[best_i]),
                             "neighbours": sorted(neigh, key=lambda n: n["trial_id"])}
    return rep
