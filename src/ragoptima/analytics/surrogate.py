"""A small deterministic random-forest regressor (numpy only) used as a *surrogate* for
permutation importance and as a cross-check on the model-free estimates.

It is intentionally modest: depth-limited CART trees, bootstrap rows, a random feature subset per
split, out-of-bag (OOB) predictions. It exists to describe the sampled trial data, not to
extrapolate beyond it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from ragoptima.analytics.trial_table import TrialTable


class _Tree:
    def __init__(self) -> None:
        self.feature: list[int] = []
        self.threshold: list[float] = []
        self.left: list[int] = []
        self.right: list[int] = []
        self.value: list[float] = []

    def _new(self, value: float) -> int:
        self.feature.append(-1)
        self.threshold.append(0.0)
        self.left.append(-1)
        self.right.append(-1)
        self.value.append(value)
        return len(self.value) - 1

    def build(self, X: np.ndarray, y: np.ndarray, idx: np.ndarray, depth: int, max_depth: int,
              min_leaf: int, mtry: int, rng: np.random.Generator) -> int:
        node = self._new(float(y[idx].mean()))
        if depth >= max_depth or len(idx) < 2 * min_leaf or np.ptp(y[idx]) == 0:
            return node
        best_gain, best_f, best_t = 1e-12, -1, 0.0
        total = float(y[idx].sum())
        n = len(idx)
        base = total * total / n
        feats = rng.choice(X.shape[1], size=min(mtry, X.shape[1]), replace=False)
        for f in feats:
            xv = X[idx, f]
            order = np.argsort(xv, kind="mergesort")
            xs, ys = xv[order], y[idx][order]
            csum = np.cumsum(ys)
            counts = np.arange(1, n + 1)
            valid = (xs[:-1] != xs[1:]) & (counts[:-1] >= min_leaf) & (n - counts[:-1] >= min_leaf)
            if not valid.any():
                continue
            left_sum, left_n = csum[:-1], counts[:-1]
            gain = left_sum**2 / left_n + (total - left_sum) ** 2 / (n - left_n) - base
            gain = np.where(valid, gain, -np.inf)
            k = int(np.argmax(gain))
            if gain[k] > best_gain:
                best_gain, best_f, best_t = float(gain[k]), int(f), float((xs[k] + xs[k + 1]) / 2)
        if best_f < 0:
            return node
        mask = X[idx, best_f] <= best_t
        self.feature[node], self.threshold[node] = best_f, best_t
        self.left[node] = self.build(X, y, idx[mask], depth + 1, max_depth, min_leaf, mtry, rng)
        self.right[node] = self.build(X, y, idx[~mask], depth + 1, max_depth, min_leaf, mtry, rng)
        return node

    def predict(self, X: np.ndarray) -> np.ndarray:
        feat, thr = np.array(self.feature), np.array(self.threshold)
        left, right, val = np.array(self.left), np.array(self.right), np.array(self.value)
        node = np.zeros(len(X), dtype=int)
        for _ in range(len(val)):
            f = feat[node]
            internal = f >= 0
            if not internal.any():
                break
            go_left = X[np.arange(len(X)), np.where(internal, f, 0)] <= thr[node]
            node = np.where(internal, np.where(go_left, left[node], right[node]), node)
        return np.asarray(val[node])


class ForestSurrogate:
    def __init__(self, n_trees: int = 60, max_depth: int = 6, min_leaf: int = 2, seed: int = 0):
        self.n_trees, self.max_depth, self.min_leaf, self.seed = n_trees, max_depth, min_leaf, seed
        self.trees: list[_Tree] = []
        self.oob: list[np.ndarray] = []

    def fit(self, X: np.ndarray, y: np.ndarray) -> ForestSurrogate:
        rng = np.random.default_rng(self.seed)
        n, d = X.shape
        mtry = max(1, d // 3)
        self.trees, self.oob = [], []
        for _ in range(self.n_trees):
            boot: np.ndarray = np.asarray(rng.integers(0, n, size=n))
            tree = _Tree()
            tree.build(X, y, boot, 0, self.max_depth, self.min_leaf, mtry, rng)
            self.trees.append(tree)
            self.oob.append(np.setdiff1d(np.arange(n), boot))
        return self

    def oob_r2(self, X: np.ndarray, y: np.ndarray) -> float | None:
        n = len(y)
        sums, cnt = np.zeros(n), np.zeros(n)
        for tree, oob in zip(self.trees, self.oob, strict=True):
            if len(oob):
                sums[oob] += tree.predict(X[oob])
                cnt[oob] += 1
        ok = cnt > 0
        if ok.sum() < 3:
            return None
        sst = float(((y[ok] - y[ok].mean()) ** 2).sum())
        if sst <= 0:
            return None
        sse = float(((y[ok] - sums[ok] / cnt[ok]) ** 2).sum())
        return 1.0 - sse / sst

    def permutation_importance(self, X: np.ndarray, y: np.ndarray,
                               groups: Mapping[str, Sequence[int]],
                               ) -> dict[str, tuple[float, float]]:
        """Mean OOB increase in squared error when a parameter's columns are jointly permuted,
        divided by Var(y) (so 1.0 ~ "as bad as predicting the mean"). Returns (mean, s.e.)."""
        rng = np.random.default_rng(self.seed + 1)
        var = float(y.var())
        deltas: dict[str, list[float]] = {g: [] for g in groups}
        for tree, oob in zip(self.trees, self.oob, strict=True):
            if len(oob) < 3:
                continue
            xo, yo = X[oob], y[oob]
            base = float(((tree.predict(xo) - yo) ** 2).mean())
            for g, cols in groups.items():
                perm = rng.permutation(len(oob))
                xp = xo.copy()
                xp[:, list(cols)] = xo[perm][:, list(cols)]
                deltas[g].append(float(((tree.predict(xp) - yo) ** 2).mean()) - base)
        out: dict[str, tuple[float, float]] = {}
        for g, ds in deltas.items():
            if not ds or var <= 0:
                out[g] = (0.0, 0.0)
                continue
            arr = np.array(ds) / var
            out[g] = (float(arr.mean()), float(arr.std(ddof=1) / np.sqrt(len(arr))) if len(arr) > 1 else 0.0)
        return out


def encode_features(table: TrialTable, params: Sequence[str],
                    ) -> tuple[np.ndarray, dict[str, list[int]]]:
    """Numeric: raw value (inactive -> value below the observed range, so a tree can isolate the
    inactive rows). Bool: 0/1. Categorical: one-hot (inactive -> all zeros). Returns the matrix and
    a ``param -> column indices`` map used to permute all of a parameter's columns jointly."""
    cols: list[np.ndarray] = []
    groups: dict[str, list[int]] = {}
    for pid in params:
        start = len(cols)
        if table.kind(pid) == "numeric":
            v = table.numeric(pid)
            act = ~np.isnan(v)
            if act.any():
                lo, hi = float(v[act].min()), float(v[act].max())
                v = np.where(act, v, lo - (hi - lo) * 0.1 - 1e-6)
            cols.append(v)
        else:
            lv = table.levels(pid)
            codes = table.codes(pid)
            if len(lv) == 2 and set(lv) == {False, True}:
                cols.append(np.where(codes < 0, 0.0, codes.astype(float)))
            else:
                for i in range(len(lv)):
                    cols.append((codes == i).astype(float))
        groups[pid] = list(range(start, len(cols)))
    X = np.column_stack(cols) if cols else np.zeros((table.n, 0))
    return X, groups
