"""Parameter importance from trial data.

Two independent estimates are reported side by side:

1. **Variance explained** (model-free, primary ranking): the bias-corrected share of target
   variance (omega^2) explained by grouping trials on one parameter (categorical levels, or
   quantile bins for numeric parameters), with a bootstrap CI, a seeded permutation p-value and a
   Holm correction across parameters.
2. **Permutation importance** on a random-forest surrogate (out-of-bag): how much predictions of
   the target degrade when the parameter's values are shuffled. Reported with the surrogate's OOB
   R^2 so a poor surrogate is visible.

Both are *associations in the sampled trials*. They are not causal effects, and with an adaptive
optimizer (TPE/NSGA-II) the sampling is not uniform, which biases them toward the region the
optimizer found promising.

Permutation p-values have a floor of ``1 / (n_perm + 1)`` (Holm-adjusted values are floored higher).

Confidence labels (per parameter), deterministic:
``insufficient`` n_active < 8 | ``low`` not significant after Holm correction, or n_active < 30 |
``medium`` significant and n_active >= 30 | ``high`` additionally n_active >= 100 and the surrogate
corroborates (OOB R^2 >= 0.2 and permutation importance >= 0.02).
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from ragoptima.analytics import stats
from ragoptima.analytics.surrogate import ForestSurrogate, encode_features
from ragoptima.analytics.trial_table import TrialTable

HARD_MIN_TRIALS = 8
DEFAULT_MIN_SAMPLES = 30
MIN_ACTIVE = 8

Confidence = Literal["insufficient", "low", "medium", "high"]

NON_CAUSAL_CAVEATS = [
    "Importance is an association measured in the sampled trials; it is not causal evidence that "
    "changing a parameter will change the outcome by this amount.",
    "Values describe this study's search space and sampled region; they may not transfer to other "
    "datasets, search ranges or applications.",
]


class ParamImportance(BaseModel):
    param: str
    kind: str
    rank: int = 0
    n_active: int
    n_levels: int
    effect: float  # omega^2: bias-corrected share of target variance explained
    eta2: float
    effect_ci: tuple[float, float]
    p_value: float
    p_adjusted: float
    normalized: float = 0.0  # effect / sum(effects) - share of the *explained* importance
    permutation_importance: float | None = None
    permutation_se: float | None = None
    confidence: Confidence
    notes: list[str] = Field(default_factory=list)


class ImportanceReport(BaseModel):
    target: str
    higher_is_better: bool
    n_trials: int
    n_excluded: dict[str, int]
    min_samples: int
    insufficient_data: bool = False
    parameters: list[ParamImportance] = Field(default_factory=list)
    constant_params: list[str] = Field(default_factory=list)
    surrogate_oob_r2: float | None = None
    method_agreement: float | None = None
    sampling: str = "unknown"
    methods: list[str] = Field(default_factory=lambda: [
        "variance_explained (omega^2, permutation p-value, Holm-adjusted)",
        "random-forest permutation importance (out-of-bag)"])
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=lambda: list(NON_CAUSAL_CAVEATS))


def _group_labels(table: TrialTable, pid: str, mask: np.ndarray) -> np.ndarray:
    if table.kind(pid) == "categorical":
        codes: np.ndarray = table.codes(pid)[mask]
        return codes
    n_act = int(mask.sum())
    max_bins = max(2, min(5, n_act // 8))
    return stats.quantile_bins(table.numeric(pid)[mask], max_bins=max_bins)


def _omega_ci(y: np.ndarray, labels: np.ndarray, seed: int, n_boot: int = 200,
              ) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    n = len(y)
    vals = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        vals.append(stats.variance_explained(y[idx], labels[idx])[1])
    return float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975))


def _confidence(n_active: int, p_adj: float, corroborated: bool) -> Confidence:
    if n_active < MIN_ACTIVE:
        return "insufficient"
    if p_adj > 0.05 or n_active < 30:
        return "low"
    if n_active >= 100 and corroborated:
        return "high"
    return "medium"


def parameter_importance(table: TrialTable, seed: int = 0, min_samples: int = DEFAULT_MIN_SAMPLES,
                         sampling: str = "unknown", n_perm: int = 500) -> ImportanceReport:
    rep = ImportanceReport(
        target=table.target, higher_is_better=table.higher_is_better, n_trials=table.n,
        n_excluded=dict(table.n_excluded), min_samples=min_samples, sampling=sampling,
        constant_params=list(table.constant_params))
    if sum(table.n_excluded.values()):
        rep.warnings.append(f"{sum(table.n_excluded.values())} trial(s) excluded from the analysis "
                            f"({table.n_excluded}); only complete, unique, non-missing trials count.")
    if table.n < HARD_MIN_TRIALS:
        rep.insufficient_data = True
        rep.warnings.append(f"Only {table.n} usable trial(s); at least {HARD_MIN_TRIALS} are needed "
                            "before any importance ranking is attempted - none is reported.")
        return rep
    if float(np.ptp(table.y)) <= 1e-12:
        rep.warnings.append("The target has no variance across trials; importance is undefined.")
        return rep
    if table.n < min_samples:
        rep.warnings.append(f"{table.n} usable trials is below the recommended {min_samples}: "
                            "estimates are unstable and no parameter is rated above 'low' confidence.")
    if table.n < 5 * max(1, len(table.varied_params)):
        rep.warnings.append(f"Fewer than 5 trials per varied parameter ({table.n} trials, "
                            f"{len(table.varied_params)} parameters): effects are easily confounded.")
    if sampling == "adaptive":
        rep.warnings.append("Trials were drawn by an adaptive optimizer (TPE/NSGA-II), which "
                            "concentrates samples near promising regions: importance describes that "
                            "region, not the whole search space.")
    if not all(table.feasible):
        rep.warnings.append("Infeasible trials are included: importance describes the whole sampled "
                            "landscape, not only configurations that satisfy the constraints.")
    params = list(table.varied_params)
    if not params:
        rep.warnings.append("No parameter varies across the analysed trials.")
        return rep

    y = table.y
    rows: list[ParamImportance] = []
    for i, pid in enumerate(params):
        mask = table.active_mask(pid)
        n_act = int(mask.sum())
        notes: list[str] = []
        if n_act < table.n:
            notes.append(f"{pid} is conditional: active in {n_act} of {table.n} trials; its effect "
                         "is estimated on those trials only.")
        ya = y[mask]
        if n_act < MIN_ACTIVE or float(np.ptp(ya)) <= 1e-12:
            rows.append(ParamImportance(
                param=pid, kind=table.kind(pid), n_active=n_act, n_levels=0, effect=0.0, eta2=0.0,
                effect_ci=(0.0, 0.0), p_value=1.0, p_adjusted=1.0, confidence="insufficient",
                notes=notes + ["too few active trials (or constant target on them) to estimate"]))
            continue
        labels = _group_labels(table, pid, mask)
        eta2, omega2 = stats.variance_explained(ya, labels)
        p = stats.eta2_permutation_p(ya, labels, seed=seed + 101 * (i + 1), n_perm=n_perm)
        ci = _omega_ci(ya, labels, seed + 977 * (i + 1))
        rows.append(ParamImportance(
            param=pid, kind=table.kind(pid), n_active=n_act, n_levels=int(len(np.unique(labels))),
            effect=omega2, eta2=eta2, effect_ci=(min(ci[0], omega2), max(ci[1], omega2)),
            p_value=p, p_adjusted=p, confidence="low", notes=notes))
    adj = stats.holm([r.p_value for r in rows])
    for r, p_adj in zip(rows, adj, strict=True):
        r.p_adjusted = p_adj

    # --- second opinion: random-forest permutation importance
    X, groups = encode_features(table, params)
    forest = ForestSurrogate(seed=seed).fit(X, y)
    rep.surrogate_oob_r2 = forest.oob_r2(X, y)
    perm = forest.permutation_importance(X, y, groups)
    for r in rows:
        r.permutation_importance, r.permutation_se = perm[r.param]
    r2 = rep.surrogate_oob_r2
    if r2 is None or r2 < 0.2:
        rep.warnings.append("The forest surrogate explains little of the target variance (OOB R^2="
                            f"{'n/a' if r2 is None else f'{r2:.2f}'}): permutation importances are "
                            "unreliable here; rely on the variance-explained column.")
    corroborating_ok = r2 is not None and r2 >= 0.2
    for r in rows:
        corroborated = corroborating_ok and (r.permutation_importance or 0.0) >= 0.02
        base_conf = _confidence(r.n_active, r.p_adjusted, corroborated)
        r.confidence = "low" if (table.n < min_samples and base_conf != "insufficient") else base_conf
        if r.p_adjusted > 0.05 and r.confidence != "insufficient":
            r.notes.append("not distinguishable from noise after multiple-comparison correction")
    total = sum(r.effect for r in rows)
    for r in rows:
        r.normalized = (r.effect / total) if total > 0 else 1.0 / len(rows)
    rows.sort(key=lambda r: (-r.effect, -(r.permutation_importance or 0.0), r.param))
    for k, r in enumerate(rows, 1):
        r.rank = k
    rep.parameters = rows
    if len(rows) >= 4:
        a = [r.effect for r in rows]
        b = [r.permutation_importance or 0.0 for r in rows]
        agree = stats.spearman(a, b)
        rep.method_agreement = agree
        if agree is not None and agree < 0.6:
            rep.warnings.append(f"The two importance methods disagree (rank correlation "
                                f"{agree:.2f}); treat the ranking as uncertain.")
    return rep


def importance_to_dict(rep: ImportanceReport) -> dict[str, Any]:
    return rep.model_dump(mode="json")
