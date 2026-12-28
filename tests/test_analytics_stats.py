"""Phase 7 foundations: statistics helpers and the trial table (holdout guard, dedupe, encoding)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from ragoptima.analytics import stats
from ragoptima.analytics.trial_table import HoldoutLeakageError, build_trial_table
from tests.landscapes import REG, driver_landscape, make_trials

# ------------------------------------------------------------------------------ stats


def test_average_ranks_handle_ties():
    assert list(stats.rankdata([10, 20, 20, 30])) == [1.0, 2.5, 2.5, 4.0]


def test_spearman_known_values():
    x = np.arange(1, 21, dtype=float)
    assert stats.spearman(x, x**3) == pytest.approx(1.0)  # monotone, non-linear
    assert stats.spearman(x, -x) == pytest.approx(-1.0)
    assert stats.spearman(x, np.ones(20)) is None  # undefined for a constant


def test_spearman_ci_and_p_value_shrink_with_sample_size():
    rng = np.random.default_rng(0)
    for n, expect_wide in ((12, True), (400, False)):
        x = rng.normal(size=n)
        y = 0.5 * x + rng.normal(size=n)
        r = stats.spearman(x, y)
        lo, hi = stats.spearman_ci(r, n)
        assert lo < r < hi
        assert ((hi - lo) > 0.5) == expect_wide
    assert stats.spearman_p(0.9, 30) < 0.001
    assert stats.spearman_p(0.05, 30) > 0.5
    assert stats.spearman_p(0.9, 3) == 1.0  # n too small to test


def test_omega_squared_matches_a_hand_computed_case_and_is_bias_corrected():
    y = np.array([1.0, 1.1, 0.9, 3.0, 3.1, 2.9])
    g = np.array([0, 0, 0, 1, 1, 1])
    eta2, omega2 = stats.variance_explained(y, g)
    assert eta2 == pytest.approx(6 / 6.04, abs=1e-6)
    assert omega2 <= eta2
    rng = np.random.default_rng(1)
    noise_y, noise_g = rng.normal(size=40), rng.integers(0, 5, size=40)
    e, o = stats.variance_explained(noise_y, noise_g)
    assert o <= e and o < 0.1  # eta^2 alone would overstate noise; omega^2 does not


def test_permutation_p_value_is_deterministic_and_discriminates():
    rng = np.random.default_rng(2)
    g = rng.integers(0, 3, size=60)
    y = g * 1.0 + rng.normal(0, 0.3, size=60)
    p1 = stats.eta2_permutation_p(y, g, seed=5, n_perm=300)
    assert p1 == stats.eta2_permutation_p(y, g, seed=5, n_perm=300)
    assert p1 < 0.01
    assert stats.eta2_permutation_p(rng.normal(size=60), g, seed=5, n_perm=300) > 0.05


def test_holm_adjustment_is_monotone_and_never_below_raw():
    raw = [0.001, 0.04, 0.03, 0.5]
    adj = stats.holm(raw)
    assert all(a >= r for a, r in zip(adj, raw, strict=True))
    assert adj[0] == pytest.approx(0.004)
    assert max(adj) <= 1.0


def test_bootstrap_mean_diff_ci_is_deterministic_and_covers_truth():
    rng = np.random.default_rng(3)
    a, b = rng.normal(1.0, 0.2, 80), rng.normal(0.5, 0.2, 80)
    lo, hi = stats.bootstrap_mean_diff_ci(a, b, seed=9)
    assert (lo, hi) == stats.bootstrap_mean_diff_ci(a, b, seed=9)
    assert lo < 0.5 < hi and lo > 0


def test_quantile_bins_merge_ties_and_cap_bin_count():
    b = stats.quantile_bins(np.array([1, 1, 1, 1, 1, 2, 3, 4, 5, 6.0]), max_bins=4)
    assert b.min() == 0 and b.max() <= 3 and len(set(b.tolist())) >= 2
    assert set(stats.quantile_bins(np.ones(10), max_bins=4).tolist()) == {0}


# ------------------------------------------------------------------------------ trial table


def test_trial_table_uses_complete_unique_train_trials_only():
    trials = make_trials(driver_landscape, n=20, seed=1)
    trials.append({**trials[0], "number": 100, "cached": True})  # cached copy
    trials.append({**trials[1], "number": 101, "config_hash": trials[1]["config_hash"]})  # dup hash
    trials.append({**trials[2], "number": 102, "state": "failed", "score": None,
                   "config_hash": "x"})
    trials.append({**trials[3], "number": 103, "state": "partial", "config_hash": "y"})
    table = build_trial_table(trials, REG, target="quality")
    assert table.n == 20 and table.n_excluded["duplicate_config"] == 2
    assert table.n_excluded["not_complete"] == 2
    assert table.trial_ids == list(range(20))


def test_trial_table_refuses_holdout_rows():
    trials = make_trials(driver_landscape, n=10, seed=1)
    trials[4] = {**trials[4], "partition": "holdout"}
    with pytest.raises(HoldoutLeakageError, match="holdout"):
        build_trial_table(trials, REG, target="quality")


def test_trial_table_target_selection_and_missing_values():
    trials = make_trials(driver_landscape, n=10, seed=1)
    trials[0]["metrics"]["cost"] = None
    t = build_trial_table(trials, REG, target="cost")
    assert t.n == 9 and t.n_excluded["missing_target"] == 1
    assert build_trial_table(trials, REG, target="score").n == 10
    with pytest.raises(ValueError, match="unknown target"):
        build_trial_table(trials, REG, target="nope")


def test_trial_table_marks_conditional_parameters_inactive():
    trials = make_trials(driver_landscape, n=60, seed=2,
                         params=("retrieval_strategy", "bm25_weight", "top_k", "reranker_enabled"))
    t = build_trial_table(trials, REG, target="quality")
    col = t.column("bm25_weight")
    hybrid = [c["retrieval_strategy"] == "hybrid" for c in t.configs]
    assert [v is not None for v in col.values] == hybrid
    assert t.kind("bm25_weight") == "numeric" and t.kind("retrieval_strategy") == "categorical"
    assert t.kind("reranker_enabled") == "categorical" and t.levels("reranker_enabled") == [False, True]


def test_constant_parameters_are_reported_not_analysed():
    t = build_trial_table(make_trials(driver_landscape, n=30, seed=1), REG, target="quality")
    assert "chunk_overlap" in t.constant_params and "chunk_overlap" not in t.varied_params
    assert "top_k" in t.varied_params
    assert not any(math.isnan(v) for v in t.y)


def test_f_distribution_survival_matches_textbook_critical_values():
    assert stats.f_sf(4.9646, 1, 10) == pytest.approx(0.05, abs=2e-4)
    assert stats.f_sf(3.0984, 3, 20) == pytest.approx(0.05, abs=2e-4)
    assert stats.f_sf(2.8, 4, 40) == pytest.approx(0.0388, abs=2e-3)
    assert stats.f_sf(0.0, 3, 20) == 1.0 and stats.f_sf(1e6, 3, 20) < 1e-12


def test_anova_p_separates_signal_from_noise():
    rng = np.random.default_rng(4)
    g = rng.integers(0, 3, size=90)
    assert stats.anova_p(g * 1.0 + rng.normal(0, 0.5, 90), g) < 1e-6
    assert stats.anova_p(rng.normal(size=90), g) > 0.01
    assert stats.anova_p([1.0, 2.0], [0, 0]) == 1.0  # single group: undefined
