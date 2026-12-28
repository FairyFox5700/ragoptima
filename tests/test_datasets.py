"""Slice 3: dataset model, partition isolation, quality checks, immutability."""

import pytest
from pydantic import ValidationError

from ragoptima.datasets.model import (
    Dataset,
    DatasetVersion,
    LeakageError,
    PartitionedDataset,
    TestCase,
    quality_report,
)


def _case(i: int, q: str | None = None, **kw) -> TestCase:
    return TestCase(
        id=f"t{i}",
        question=q or f"question number {i} about clause {i}?",
        expected_answer=kw.pop("expected_answer", "answer"),
        expected_document_ids=kw.pop("expected_document_ids", ["d1"]),
        metadata=kw.pop("metadata", {"category": "legal"}),
        **kw,
    )


def test_testcase_allows_missing_ground_truth():
    c = TestCase(id="x", question="Q?")
    assert c.expected_answer is None
    assert c.expected_document_ids == []
    assert not c.has_retrieval_ground_truth


def test_testcase_rejects_empty_question():
    with pytest.raises(ValueError):
        TestCase(id="x", question="   ")


def test_dataset_version_is_content_hashed_and_immutable():
    cases = [_case(i) for i in range(3)]
    v = DatasetVersion.create("legal", cases, partitions={"train": ["t0", "t1"], "holdout": ["t2"]})
    assert len(v.content_hash) == 64
    same = DatasetVersion.create("legal", cases, partitions={"train": ["t0", "t1"], "holdout": ["t2"]})
    assert same.content_hash == v.content_hash
    other = DatasetVersion.create("legal", cases, partitions={"train": ["t0"], "holdout": ["t1", "t2"]})
    assert other.content_hash != v.content_hash
    with pytest.raises(ValidationError):
        v.version = 9  # type: ignore[misc]
    with pytest.raises(AttributeError):
        v.cases.append(_case(9))  # type: ignore[attr-defined]  # tuple


def test_partitions_must_be_disjoint_and_cover_known_cases():
    cases = [_case(i) for i in range(3)]
    with pytest.raises(LeakageError, match="t1"):
        DatasetVersion.create("d", cases, partitions={"train": ["t0", "t1"], "holdout": ["t1", "t2"]})
    with pytest.raises(ValueError, match="unknown"):
        DatasetVersion.create("d", cases, partitions={"train": ["nope"]})


def test_duplicate_questions_across_partitions_are_leakage():
    cases = [_case(0, "Same question?"), _case(1, "  same   QUESTION? ")]
    with pytest.raises(LeakageError, match="duplicate"):
        DatasetVersion.create("d", cases, partitions={"train": ["t0"], "holdout": ["t1"]})


def test_optimization_view_never_exposes_holdout():
    cases = [_case(i) for i in range(6)]
    v = DatasetVersion.create(
        "d", cases, partitions={"train": ["t0", "t1", "t2"], "validation": ["t3"], "holdout": ["t4", "t5"]}
    )
    pd = PartitionedDataset(v)
    assert [c.id for c in pd.train()] == ["t0", "t1", "t2"]
    assert [c.id for c in pd.validation()] == ["t3"]
    assert not hasattr(pd.optimization_view(), "holdout")
    ids_visible = {c.id for c in pd.optimization_view().all_cases()}
    assert ids_visible == {"t0", "t1", "t2", "t3"}
    assert pd.holdout_access_count == 0
    holdout = pd.holdout(reason="final validation")
    assert [c.id for c in holdout] == ["t4", "t5"]
    assert pd.holdout_access_count == 1


def test_quality_report_flags_problems():
    cases = [
        _case(0, "Dup question?"),
        _case(1, "dup   question?"),
        TestCase(id="t2", question="No truth?"),
        _case(3, expected_document_ids=["ghost"]),
    ]
    ds = Dataset(name="d", cases=cases)
    rep = quality_report(ds, known_document_ids={"d1"})
    kinds = {i.kind for i in rep.issues}
    assert {"duplicate_question", "missing_ground_truth", "invalid_document_reference"} <= kinds
    assert rep.n_cases == 4
    assert rep.category_distribution["legal"] == 3


def test_quality_report_warns_on_category_imbalance():
    cases = [_case(i, metadata={"category": "a"}) for i in range(19)]
    cases.append(_case(99, metadata={"category": "b"}))
    rep = quality_report(Dataset(name="d", cases=cases), known_document_ids={"d1"})
    assert any(i.kind == "category_imbalance" for i in rep.issues)
