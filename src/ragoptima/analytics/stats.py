"""Small, dependency-free (numpy only) statistics used by the analytics modules.

Everything is deterministic given a seed. Approximations are noted where they are used: p-values
for Spearman correlations are normal approximations, bootstrap/permutation procedures are
seeded Monte-Carlo.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import ArrayLike, NDArray

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]
_Z95 = 1.959963984540054


def rankdata(a: ArrayLike) -> FloatArray:
    """Average ranks (1-based; ties share the mean rank)."""
    x = np.asarray(a, dtype=float)
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x), dtype=float)
    sorted_x = x[order]
    i = 0
    while i < len(x):
        j = i
        while j + 1 < len(x) and sorted_x[j + 1] == sorted_x[i]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return ranks


def pearson(x: ArrayLike, y: ArrayLike) -> float | None:
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if len(a) < 3 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def spearman(x: ArrayLike, y: ArrayLike) -> float | None:
    """Spearman rank correlation; None when undefined (n < 3 or a constant input)."""
    return pearson(rankdata(x), rankdata(y))


def spearman_ci(r: float, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Fisher-z interval with the Bonett-Wright standard error ``sqrt((1 + r^2/2) / (n - 3))``."""
    if n <= 3:
        return -1.0, 1.0
    rc = min(max(r, -0.999999), 0.999999)
    z = math.atanh(rc)
    se = math.sqrt((1.0 + rc * rc / 2.0) / (n - 3))
    q = _normal_quantile(confidence)
    return math.tanh(z - q * se), math.tanh(z + q * se)


def spearman_p(r: float, n: int) -> float:
    """Two-sided normal-approximation p-value (Fieller: sd = sqrt(1.06 / (n - 3))). Returns 1.0
    when n is too small (< 5) to test."""
    if n < 5:
        return 1.0
    rc = min(max(r, -0.999999), 0.999999)
    z = math.atanh(rc) * math.sqrt((n - 3) / 1.06)
    return float(math.erfc(abs(z) / math.sqrt(2.0)))


def _normal_quantile(confidence: float) -> float:
    if abs(confidence - 0.95) < 1e-12:
        return _Z95
    from statistics import NormalDist

    return NormalDist().inv_cdf(0.5 + confidence / 2.0)


def variance_explained(y: ArrayLike, groups: ArrayLike) -> tuple[float, float]:
    """``(eta^2, omega^2)`` of a one-way grouping. omega^2 is the bias-corrected estimate
    (never negative) and is what the importance ranking uses: eta^2 alone overstates the effect
    of many-level or small-sample groupings."""
    yy = np.asarray(y, dtype=float)
    g = np.asarray(groups)
    n = len(yy)
    if n < 2:
        return 0.0, 0.0
    sst = float(((yy - yy.mean()) ** 2).sum())
    if sst <= 1e-15:
        return 0.0, 0.0
    _, inv = np.unique(g, return_inverse=True)
    k = int(inv.max()) + 1
    counts = np.bincount(inv, minlength=k).astype(float)
    sums = np.bincount(inv, weights=yy, minlength=k)
    means = sums / np.maximum(counts, 1.0)
    ssb = float((counts * (means - yy.mean()) ** 2).sum())
    ssw = max(sst - ssb, 0.0)
    eta2 = ssb / sst
    if n - k <= 0 or k < 2:
        return eta2, 0.0
    msw = ssw / (n - k)
    omega2 = max((ssb - (k - 1) * msw) / (sst + msw), 0.0)
    return eta2, min(omega2, eta2)


def eta2_permutation_p(y: ArrayLike, groups: ArrayLike, seed: int = 0, n_perm: int = 500) -> float:
    """Permutation p-value for "this grouping explains this much variance" (add-one smoothed)."""
    yy = np.asarray(y, dtype=float)
    obs = variance_explained(yy, groups)[0]
    rng = np.random.default_rng(seed)
    ge = 0
    for _ in range(n_perm):
        if variance_explained(rng.permutation(yy), groups)[0] >= obs - 1e-12:
            ge += 1
    return (1 + ge) / (n_perm + 1)


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values (family-wise error control)."""
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adj = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p_values[i]))
        adj[i] = running
    return adj


def bootstrap_mean_diff_ci(a: ArrayLike, b: ArrayLike, seed: int = 0, n_boot: int = 2000,
                           confidence: float = 0.95) -> tuple[float, float]:
    """Percentile bootstrap CI of ``mean(a) - mean(b)`` for two independent samples."""
    x, z = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    rng = np.random.default_rng(seed)
    ma = x[rng.integers(0, len(x), size=(n_boot, len(x)))].mean(axis=1)
    mb = z[rng.integers(0, len(z), size=(n_boot, len(z)))].mean(axis=1)
    d = ma - mb
    alpha = (1 - confidence) / 2
    return float(np.quantile(d, alpha)), float(np.quantile(d, 1 - alpha))


def quantile_bins(x: ArrayLike, max_bins: int = 4) -> IntArray:
    """Quantile bin index (0..k-1, contiguous). Tied values never straddle bins, so the number of
    bins can be smaller than ``max_bins`` (1 for a constant)."""
    v = np.asarray(x, dtype=float)
    if max_bins < 2 or np.ptp(v) == 0:
        return np.zeros(len(v), dtype=np.int64)
    edges = np.unique(np.quantile(v, np.linspace(0, 1, max_bins + 1)[1:-1]))
    raw = np.searchsorted(edges, v, side="left")
    _, inv = np.unique(raw, return_inverse=True)
    return inv.astype(np.int64)


def mean_and_se(v: ArrayLike) -> tuple[float, float]:
    a = np.asarray(v, dtype=float)
    if len(a) == 0:
        return float("nan"), float("nan")
    se = float(a.std(ddof=1) / math.sqrt(len(a))) if len(a) > 1 else float("nan")
    return float(a.mean()), se


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_front = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                + a * math.log(x) + b * math.log1p(-x))
    front = math.exp(ln_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def f_sf(f: float, d1: int, d2: int) -> float:
    """Survival function of the F distribution: P(F(d1, d2) >= f)."""
    if f <= 0 or d1 <= 0 or d2 <= 0:
        return 1.0
    return betainc(d2 / 2.0, d1 / 2.0, d2 / (d2 + d1 * f))


def anova_p(y: ArrayLike, groups: ArrayLike) -> float:
    """One-way ANOVA p-value (assumes roughly normal residuals; use ``eta2_permutation_p`` when that
    is doubtful). Returns 1.0 when the test is undefined."""
    yy = np.asarray(y, dtype=float)
    _, inv = np.unique(np.asarray(groups), return_inverse=True)
    k, n = int(inv.max()) + 1, len(yy)
    if k < 2 or n - k < 1:
        return 1.0
    eta2, _ = variance_explained(yy, groups)
    if eta2 >= 1.0 - 1e-12:
        return 0.0
    f = (eta2 / (k - 1)) / ((1.0 - eta2) / (n - k))
    return f_sf(f, k - 1, n - k)
