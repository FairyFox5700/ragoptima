"""Slice 1: pure retrieval / performance metric functions."""

import math

import pytest

from ragoptima.evaluation import metrics as m


def test_recall_at_k_counts_relevant_found_in_top_k():
    assert m.recall_at_k(["a", "b", "c"], {"a", "c", "z"}, k=2) == pytest.approx(1 / 3)
    assert m.recall_at_k(["a", "b", "c"], {"a", "c", "z"}, k=3) == pytest.approx(2 / 3)


def test_recall_is_none_without_ground_truth():
    assert m.recall_at_k(["a"], set(), k=5) is None


def test_precision_at_k_accounts_for_fewer_results_than_k():
    # 1 relevant of 2 returned: denominator is min(k, len(retrieved)) = 2, not 5
    assert m.precision_at_k(["a", "x"], {"a"}, k=5) == pytest.approx(0.5)
    assert m.precision_at_k([], {"a"}, k=5) == 0.0
    assert m.precision_at_k(["a", "x", "y", "z"], {"a"}, k=2) == pytest.approx(0.5)


def test_precision_ignores_duplicate_documents():
    assert m.precision_at_k(["a", "a", "x"], {"a"}, k=3) == pytest.approx(0.5)


def test_reciprocal_rank():
    assert m.reciprocal_rank(["x", "y", "a"], {"a"}) == pytest.approx(1 / 3)
    assert m.reciprocal_rank(["x"], {"a"}) == 0.0
    assert m.reciprocal_rank(["x"], set()) is None


def test_ndcg_perfect_and_degraded():
    assert m.ndcg_at_k(["a", "b"], {"a", "b"}, k=2) == pytest.approx(1.0)
    got = m.ndcg_at_k(["x", "a"], {"a"}, k=2)
    assert got == pytest.approx(1 / math.log2(3))
    assert m.ndcg_at_k(["x"], set(), k=2) is None


def test_hit_rate():
    assert m.hit_rate(["x", "a"], {"a"}, k=2) == 1.0
    assert m.hit_rate(["x", "a"], {"a"}, k=1) == 0.0


def test_context_precision_is_rank_aware():
    # relevant at rank 1 only: average of precision@1 = 1.0
    assert m.context_precision(["a", "x", "y"], {"a"}) == pytest.approx(1.0)
    # relevant at rank 3 only: precision@3 = 1/3
    assert m.context_precision(["x", "y", "a"], {"a"}) == pytest.approx(1 / 3)
    assert m.context_precision(["x"], {"a"}) == 0.0


def test_context_recall_uses_all_retrieved():
    assert m.context_recall(["a", "x"], {"a", "b"}) == pytest.approx(0.5)


def test_percentile_linear_interpolation():
    vals = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert m.percentile(vals, 50) == pytest.approx(30.0)
    assert m.percentile(vals, 95) == pytest.approx(48.0)
    assert m.percentile([], 95) is None


def test_mean_ignores_none_and_reports_sample_size():
    mean, n = m.mean_with_n([1.0, None, 3.0])
    assert mean == pytest.approx(2.0)
    assert n == 2
    assert m.mean_with_n([None]) == (None, 0)


# --- text-based (chunk-level) context metrics ---------------------------------------------


def test_context_precision_text_counts_chunks_containing_a_reference_context():
    chunks = ["intro Clause A is here outro", "irrelevant text", "Clause B applies"]
    refs = ["Clause A is here", "Clause B applies"]
    assert m.context_precision_text(chunks, refs) == pytest.approx(2 / 3)
    assert m.context_precision_text([], refs) == 0.0
    assert m.context_precision_text(chunks, []) is None


def test_context_recall_text_counts_reference_contexts_found_in_context():
    chunks = ["foo Clause A is here bar"]
    refs = ["Clause A is here", "Clause B applies"]
    assert m.context_recall_text(chunks, refs) == pytest.approx(0.5)
    assert m.context_recall_text(chunks, []) is None


def test_whitespace_is_normalised_when_matching_reference_text():
    assert m.context_recall_text(["Clause   A\nis here"], ["Clause A is here"]) == 1.0
