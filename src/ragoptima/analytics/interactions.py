"""Pairwise parameter interactions.

For a pair of parameters (numeric ones binned into at most 3 quantile bins, categorical ones at
their levels) the *interaction share* is the extra fraction of target variance explained by the
full cell-means model over the best additive (main-effects-only) model:

    share = (RSS_additive - RSS_full) / TSS

Because the full model always fits at least as well, the raw share is positively biased; it is
reported after subtracting its mean under a seeded permutation null (``interaction_share``) with a
permutation p-value, Holm-corrected across the pairs examined. The cell table (with trial ids and
means) lets a reader inspect the combination that drives the interaction.

Limits: only pairs, only the first ``max_params`` parameters (ranked by marginal importance) are
examined - a *pure* interaction between parameters with no marginal effect can be missed when the
space is larger than the cap, and the report says so. Associations only; not causal.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field

from ragoptima.analytics import stats
from ragoptima.analytics.importance import Confidence
from ragoptima.analytics.trial_table import TrialTable

HARD_MIN_TRIALS = 8
DEFAULT_MIN_SAMPLES = 30
MAX_NUMERIC_BINS = 3


class Cell(BaseModel):
    a_label: str
    b_label: str
    n: int
    mean: float
    trial_ids: list[int]


class InteractionPair(BaseModel):
    param_a: str
    param_b: str
    n: int
    n_cells: int
    min_cell_n: int
    raw_share: float
    interaction_share: float  # bias-corrected (null mean subtracted), >= 0
    p_value: float
    p_adjusted: float = 1.0
    significant: bool = False
    confidence: Confidence = "low"
    cells: list[Cell]
    best_cell: Cell
    notes: list[str] = Field(default_factory=list)


class InteractionReport(BaseModel):
    target: str
    higher_is_better: bool
    n_trials: int
    min_samples: int
    insufficient_data: bool = False
    pairs: list[InteractionPair] = Field(default_factory=list)
    examined_params: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=lambda: [
        "Interaction shares are associations within the sampled trials, not causal effects.",
        "Only pairwise interactions are examined; higher-order interactions are not."])


def _labels(table: TrialTable, pid: str, mask: np.ndarray) -> tuple[np.ndarray, list[str]]:
    if table.kind(pid) == "categorical":
        lv = table.levels(pid)
        codes = table.codes(pid)[mask]
        return codes, [str(x) for x in lv]
    v = table.numeric(pid)[mask]
    uniq = np.unique(v)
    lab = np.searchsorted(uniq, v) if len(uniq) <= MAX_NUMERIC_BINS else stats.quantile_bins(
        v, MAX_NUMERIC_BINS)
    names = []
    for b in range(int(lab.max()) + 1):
        sel = v[lab == b]
        lo, hi = float(sel.min()), float(sel.max())
        names.append(f"{lo:g}" if lo == hi else f"[{lo:g}, {hi:g}]")
    return lab, names


def _dummies(lab: np.ndarray) -> np.ndarray:
    levels = np.unique(lab)
    return np.column_stack([(lab == lv).astype(float) for lv in levels[1:]]) if len(levels) > 1 \
        else np.zeros((len(lab), 0))


def _share(y: np.ndarray, a: np.ndarray, b: np.ndarray, cell: np.ndarray, design: np.ndarray,
           n_cells: int) -> float:
    tss = float(((y - y.mean()) ** 2).sum())
    if tss <= 1e-15:
        return 0.0
    counts = np.bincount(cell, minlength=n_cells).astype(float)
    sums = np.bincount(cell, weights=y, minlength=n_cells)
    means = np.divide(sums, counts, out=np.zeros(n_cells), where=counts > 0)
    rss_full = float(((y - means[cell]) ** 2).sum())
    coef, *_ = np.linalg.lstsq(design, y, rcond=None)
    rss_add = float(((y - design @ coef) ** 2).sum())
    return max(0.0, (rss_add - rss_full) / tss)


def _confidence(n: int, min_cell: int, significant: bool, min_samples: int) -> Confidence:
    if n < HARD_MIN_TRIALS or min_cell < 2:
        return "insufficient"
    if not significant or n < min_samples:
        return "low"
    if n >= 100 and min_cell >= 5:
        return "high"
    return "medium" if min_cell >= 3 else "low"


def interaction_analysis(table: TrialTable, seed: int = 0, min_samples: int = DEFAULT_MIN_SAMPLES,
                         max_params: int = 8, n_perm: int = 150) -> InteractionReport:
    rep = InteractionReport(target=table.target, higher_is_better=table.higher_is_better,
                            n_trials=table.n, min_samples=min_samples)
    if table.n < HARD_MIN_TRIALS:
        rep.insufficient_data = True
        rep.warnings.append(f"Only {table.n} usable trial(s); at least {HARD_MIN_TRIALS} are "
                            "needed before interactions are examined - none is reported.")
        return rep
    if table.n < min_samples:
        rep.warnings.append(f"{table.n} usable trials is below the recommended {min_samples}: "
                            "interaction estimates are unstable and rated at most 'low' confidence.")
    params = list(table.varied_params)
    if len(params) > max_params:
        from ragoptima.analytics.importance import parameter_importance

        ranked = [p.param for p in parameter_importance(table, seed=seed, n_perm=100).parameters]
        params = ranked[:max_params]
        rep.warnings.append(
            f"{len(table.varied_params)} parameters vary; only the {max_params} with the largest "
            "marginal importance were examined for interactions, so pure interactions between "
            "parameters with no marginal effect may be missed.")
    rep.examined_params = params
    rng = np.random.default_rng(seed)
    pairs: list[InteractionPair] = []
    for x in range(len(params)):
        for z in range(x + 1, len(params)):
            pa, pb = params[x], params[z]
            mask = table.active_mask(pa) & table.active_mask(pb)
            n = int(mask.sum())
            if n < HARD_MIN_TRIALS:
                continue
            la_full, na = _labels(table, pa, mask)
            lb_full, nb = _labels(table, pb, mask)
            _, la = np.unique(la_full, return_inverse=True)
            _, lb = np.unique(lb_full, return_inverse=True)
            ka, kb = int(la.max()) + 1, int(lb.max()) + 1
            if ka < 2 or kb < 2:
                continue
            y = table.y[mask]
            cell = la * kb + lb
            n_cells = ka * kb
            counts = np.bincount(cell, minlength=n_cells)
            nonempty = counts[counts > 0]
            notes: list[str] = []
            if len(nonempty) and nonempty.mean() < 3:
                rep.warnings.append(f"{pa} x {pb}: sparse cells (mean {nonempty.mean():.1f} "
                                    "trials per cell); interaction estimate unreliable.")
                notes.append("sparse cells")
            design = np.column_stack([np.ones(n), _dummies(la), _dummies(lb)])
            raw = _share(y, la, lb, cell, design, n_cells)
            null = np.array([_share(rng.permutation(y), la, lb, cell, design, n_cells)
                             for _ in range(n_perm)])
            p = (1 + int((null >= raw - 1e-12).sum())) / (n_perm + 1)
            adj_share = max(0.0, raw - float(null.mean()))
            ids = np.array(table.trial_ids)[mask]
            names_a = [na[i] for i in np.unique(la_full)]
            names_b = [nb[i] for i in np.unique(lb_full)]
            cells = []
            for c in range(n_cells):
                sel = cell == c
                if not sel.any():
                    continue
                cells.append(Cell(a_label=names_a[c // kb], b_label=names_b[c % kb],
                                  n=int(sel.sum()), mean=float(y[sel].mean()),
                                  trial_ids=[int(t) for t in ids[sel]]))
            pool = [c for c in cells if c.n >= 2] or cells
            best = max(pool, key=lambda c: c.mean) if table.higher_is_better else min(
                pool, key=lambda c: c.mean)
            pairs.append(InteractionPair(
                param_a=pa, param_b=pb, n=n, n_cells=len(cells), min_cell_n=int(nonempty.min()),
                raw_share=raw, interaction_share=adj_share, p_value=p, cells=cells,
                best_cell=best, notes=notes))
    adj = stats.holm([p.p_value for p in pairs])
    for pr, a in zip(pairs, adj, strict=True):
        pr.p_adjusted = a
        pr.significant = a < 0.05 and pr.interaction_share > 0.0
        pr.confidence = _confidence(pr.n, pr.min_cell_n, pr.significant, min_samples)
    pairs.sort(key=lambda p: (-p.interaction_share, p.param_a, p.param_b))
    rep.pairs = pairs
    return rep
