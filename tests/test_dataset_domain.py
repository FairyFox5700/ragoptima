"""Phase 4: dataset partitioning, leakage detection, import/export, statistics, quality."""

from __future__ import annotations

import json

import pytest

from ragoptima.datasets.analysis import analyze_dataset, compute_statistics, redact_holdout
from ragoptima.datasets.formats import (
    ImportFormatError,
    export_dataset,
    parse_dataset,
)
from ragoptima.datasets.leakage import detect_leakage
from ragoptima.datasets.model import DatasetVersion, LeakageError, TestCase
from ragoptima.datasets.partition import PartitionRatios, PartitionSpec, auto_partition
from ragoptima.synthetic.corpus import build_world


def mk(i: int, q: str | None = None, cat: str = "a", **kw) -> TestCase:
    return TestCase(id=f"c{i}", question=q or f"what is clause number {i} about topic {cat}{i}?",
                    expected_answer=kw.pop("expected_answer", "ans"),
                    expected_document_ids=kw.pop("expected_document_ids", [f"d{i % 5}"]),
                    metadata={"category": cat, **kw.pop("metadata", {})}, **kw)


# --- partitioning -----------------------------------------------------------------------


def test_auto_partition_covers_every_case_once_and_respects_ratios():
    cases = [mk(i, cat="x" if i % 2 else "y") for i in range(200)]
    parts = auto_partition(cases, PartitionSpec(seed=1))
    ids = [i for v in parts.values() for i in v]
    assert sorted(ids) == sorted(c.id for c in cases) and len(set(ids)) == 200
    assert abs(len(parts["train"]) - 120) <= 4
    assert abs(len(parts["validation"]) - 30) <= 4
    assert abs(len(parts["holdout"]) - 50) <= 4


def test_auto_partition_is_deterministic_and_seed_sensitive():
    cases = [mk(i) for i in range(60)]
    a = auto_partition(cases, PartitionSpec(seed=5))
    assert a == auto_partition(cases, PartitionSpec(seed=5))
    assert a != auto_partition(cases, PartitionSpec(seed=6))


def test_auto_partition_is_stratified_by_category():
    cases = [mk(i, cat="big") for i in range(80)] + [mk(100 + i, cat="small") for i in range(20)]
    parts = auto_partition(cases, PartitionSpec(seed=0))
    by_id = {c.id: c for c in cases}
    for p in ("train", "validation", "holdout"):
        n_small = sum(1 for i in parts[p] if by_id[i].category == "small")
        assert n_small >= 1, p
    assert sum(1 for i in parts["holdout"] if by_id[i].category == "small") in range(3, 8)


def test_auto_partition_never_splits_duplicate_questions_or_groups():
    cases = []
    for i in range(40):
        cases.append(mk(i, q=f"unique question {i} about things", metadata={"doc": f"G{i % 8}"}))
    cases += [mk(100 + k, q="Duplicate   question here?") for k in range(6)]
    cases += [mk(200 + k, q="duplicate question here?") for k in range(2)]
    parts = auto_partition(cases, PartitionSpec(seed=3, group_key="doc"))
    owner = {i: p for p, ids in parts.items() for i in ids}
    assert len({owner[f"c{100 + k}"] for k in range(6)} | {owner[f"c{200 + k}"] for k in range(2)}) == 1
    for g in range(8):
        assert len({owner[f"c{i}"] for i in range(40) if i % 8 == g}) == 1
    dv = DatasetVersion.create("x", cases, parts)  # exact-duplicate leakage check passes
    assert detect_leakage(dv.cases, dv.partitions, group_key="doc").clean


def test_auto_partition_small_datasets_still_fill_partitions():
    parts = auto_partition([mk(i) for i in range(6)], PartitionSpec(seed=0))
    assert set(parts) == {"train", "validation", "holdout"}


def test_ratios_validation():
    with pytest.raises(ValueError, match="sum to 1"):
        PartitionRatios(train=0.5, validation=0.2, holdout=0.2)
    with pytest.raises(ValueError, match="train"):
        PartitionRatios(train=0.0, validation=0.5, holdout=0.5)
    r = PartitionRatios(train=0.8, validation=0.0, holdout=0.2)
    parts = auto_partition([mk(i) for i in range(50)], PartitionSpec(ratios=r))
    assert "validation" not in parts


# --- leakage ----------------------------------------------------------------------------


def test_detect_exact_near_and_group_leakage():
    cases = [
        mk(1, q="What is the notice period for terminating the Alder agreement?", metadata={"doc": "A"}),
        mk(2, q="what is the notice period  for terminating the alder agreement?", metadata={"doc": "B"}),
        mk(3, q="What is the notice period for terminating the Alder agreement early?", metadata={"doc": "A"}),
        mk(4, q="How are invoices paid under the Birch contract?", metadata={"doc": "A"}),
        mk(5, q="Completely different matter about jurisdiction and venue", metadata={"doc": "C"}),
    ]
    parts = {"train": ["c1", "c4"], "holdout": ["c2", "c3"], "validation": ["c5"]}
    rep = detect_leakage(cases, parts, group_key="doc")
    kinds = {(f.kind, tuple(f.case_ids)) for f in rep.findings}
    assert ("exact_duplicate", ("c1", "c2")) in kinds
    assert any(f.kind == "near_duplicate" and set(f.case_ids) == {"c1", "c3"} for f in rep.findings)
    assert any(f.kind == "group_overlap" and "A" in f.detail for f in rep.findings)
    assert not any("c5" in f.case_ids for f in rep.findings)


def test_near_duplicates_within_one_partition_are_not_leakage():
    cases = [mk(1, q="alpha beta gamma delta epsilon zeta"),
             mk(2, q="alpha beta gamma delta epsilon zeta eta")]
    assert detect_leakage(cases, {"train": ["c1", "c2"]}, near_threshold=0.8).clean


def test_dataset_version_still_rejects_exact_cross_partition_duplicates():
    cases = [mk(1, q="same question text here"), mk(2, q="Same question  text here")]
    with pytest.raises(LeakageError):
        DatasetVersion.create("x", cases, {"train": ["c1"], "holdout": ["c2"]})


# --- import / export --------------------------------------------------------------------


CSV = (
    "id,question,expected_answer,expected_document_ids,category,tags,partition,difficulty\n"
    "q1,What is the notice period?,30 days,doc1|doc2,termination,a;b,train,easy\n"
    "q2,How is late payment handled?,Interest applies,\"[\"\"doc3\"\"]\",payment,,holdout,hard\n"
)


def test_csv_import_maps_aliases_lists_metadata_and_partitions():
    r = parse_dataset(CSV, "csv")
    assert not r.errors and r.n_rows == 2
    c1, c2 = r.cases
    assert c1.expected_document_ids == ["doc1", "doc2"] and c1.tags == ["a", "b"]
    assert c2.expected_document_ids == ["doc3"]
    assert c1.metadata == {"difficulty": "easy", "category": "termination"}
    assert r.partitions == {"train": ["q1"], "holdout": ["q2"]}


def test_json_and_jsonl_import_and_generated_ids():
    j = parse_dataset(json.dumps([{"query": "A question?", "answer": "x"},
                                  {"question": "Another one?", "category": "c"}]), "json")
    assert [c.question for c in j.cases] == ["A question?", "Another one?"]
    assert all(c.id.startswith("c_") for c in j.cases) and j.cases[0].expected_answer == "x"
    jl = parse_dataset('{"question": "Q1 here"}\n\n{"question": "Q2 here"}\n', "jsonl")
    assert len(jl.cases) == 2 and jl.partitions is None
    again = parse_dataset(json.dumps([{"question": "A question?"}]), "json")
    assert again.cases[0].id == j.cases[0].id  # ids are content-derived and stable


def test_import_reports_row_level_errors_without_aborting():
    payload = json.dumps([{"question": "ok one?"}, {"question": ""}, "not an object",
                          {"question": "ok", "partition": "weird"}, {"question": "dup", "id": "x"},
                          {"question": "dup2", "id": "x"}, {"question": "q", "expected_document_ids": 5}])
    r = parse_dataset(payload, "json")
    assert len(r.cases) == 2
    rows = {e.row: e for e in r.errors}
    assert set(rows) == {2, 3, 4, 6, 7}
    assert rows[2].field == "question" and "duplicate id" in rows[6].message
    assert rows[4].field == "partition"


def test_import_rejects_partial_partition_assignment():
    r = parse_dataset(json.dumps([{"question": "a b c", "partition": "train"}, {"question": "d e f"}]), "json")
    assert any(e.field == "partition" and "no partition" in e.message for e in r.errors)


@pytest.mark.parametrize("payload,fmt,match", [
    ("not json", "json", "invalid JSON"),
    ('{"cases": 5}', "json", "list of cases"),
    ("a,b\n1,2", "csv", "question"),
    ("", "csv", "header"),
    ("x", "yaml", "unsupported"),
])
def test_unparseable_payloads(payload, fmt, match):
    with pytest.raises(ImportFormatError, match=match):
        parse_dataset(payload, fmt)


def test_import_limits():
    with pytest.raises(ImportFormatError, match="byte"):
        parse_dataset("x" * 200, "json", max_bytes=100)
    rows = json.dumps([{"question": f"question number {i}"} for i in range(10)])
    with pytest.raises(ImportFormatError, match="row"):
        parse_dataset(rows, "json", max_rows=5)
    r = parse_dataset(json.dumps([{"question": "x" * 6000}]), "json")
    assert r.errors and "longer than" in r.errors[0].message
    with pytest.raises(ImportFormatError, match="UTF-8"):
        parse_dataset(b"\xff\xfe\x00", "json")


@pytest.mark.parametrize("fmt", ["json", "jsonl", "csv"])
def test_export_import_roundtrip(fmt):
    cases = [mk(1, q='Quoted, "tricky" question\nwith newline?', expected_document_ids=["a", "b"],
                reference_contexts=["ctx, one"], tags=["t1", "t2"],
                metadata={"difficulty": "hard", "answerable": True}),
             mk(2, expected_answer=None, expected_document_ids=[])]
    dv = DatasetVersion.create("rt", cases, {"train": ["c1"], "holdout": ["c2"]})
    back = parse_dataset(export_dataset(dv, fmt), fmt)
    assert not back.errors
    if fmt == "csv":  # CSV stringifies metadata booleans; compare the typed fields
        assert back.cases[0].metadata["answerable"] in (True, "true", "True")
        back.cases[0].metadata["answerable"] = True
    assert [c.model_dump() for c in back.cases] == [c.model_dump() for c in cases]
    assert back.partitions == {"train": ["c1"], "holdout": ["c2"]}


def test_export_can_exclude_partitions():
    dv = DatasetVersion.create("x", [mk(1), mk(2, q="other question about something")],
                               {"train": ["c1"], "holdout": ["c2"]})
    out = json.loads(export_dataset(dv, "json", partitions=["train"]))
    assert [c["id"] for c in out["cases"]] == ["c1"] and "holdout" not in out["partitions"]


def test_csv_export_neutralizes_formula_injection_and_roundtrips():
    dv = DatasetVersion.create("x", [mk(1, q="=HYPERLINK(\"http://evil\")"), mk(2, q="-5 days notice?")],
                               {"train": ["c1", "c2"]})
    text = export_dataset(dv, "csv")
    assert "'=HYPERLINK" in text and "'-5 days" in text
    back = parse_dataset(text, "csv")
    assert [c.question for c in back.cases] == ['=HYPERLINK("http://evil")', "-5 days notice?"]


# --- statistics & quality ---------------------------------------------------------------


def test_statistics_are_aggregate_and_accurate():
    cases = [mk(i, cat="x" if i < 6 else "y", tags=["t"] if i % 2 else [],
                metadata={"answerable": i != 3}, expected_answer="a" if i % 2 else None)
             for i in range(10)]
    dv = DatasetVersion.create("s", cases, {"train": [f"c{i}" for i in range(6)],
                                            "holdout": [f"c{i}" for i in range(6, 10)]})
    st = compute_statistics(dv)
    assert st.n_cases == 10 and st.partitions == {"train": 6, "validation": 0, "holdout": 4}
    assert st.category_distribution == {"x": 6, "y": 4} and st.tag_counts == {"t": 5}
    assert st.label_coverage.expected_answer == 0.5 and st.label_coverage.unanswerable_share == 0.1
    assert st.label_coverage.expected_document_ids == 1.0 and st.n_referenced_documents == 5
    assert st.unassigned == 0 and st.question_length.min_words >= 3


def test_quality_flags_leakage_small_and_missing_partitions():
    cases = [mk(1, q="the same question appears twice here"), mk(2, q="the same question appears twice here"),
             mk(3), mk(4, q="x")]
    dv = DatasetVersion.create("q", cases, {"train": ["c1", "c2", "c3"]})
    q = analyze_dataset(dv).quality
    kinds = {i.kind for i in q.issues}
    assert {"duplicate_question", "missing_partition", "small_partition", "short_question"} <= kinds
    miss = [i for i in q.issues if i.kind == "missing_partition"]
    assert any("holdout" in i.message for i in miss) and any("not assigned" in i.message for i in miss)


def test_quality_surfaces_cross_partition_near_duplicates_as_warnings():
    a = mk(1, q="what is the notice period for terminating the alder agreement early now")
    b = mk(2, q="what is the notice period for terminating the alder agreement early today")
    dv = DatasetVersion.create("n", [a, b], {"train": ["c1"], "holdout": ["c2"]})
    q = analyze_dataset(dv, near_threshold=0.8).quality
    assert any(i.kind == "near_duplicate_question" and i.severity == "warning" for i in q.issues)


def test_redact_holdout_hides_holdout_ids():
    a = mk(1, q="what is the notice period for terminating the alder agreement early now")
    b = mk(2, q="what is the notice period for terminating the alder agreement early today")
    dv = DatasetVersion.create("n", [a, b], {"train": ["c1"], "holdout": ["c2"]})
    red = redact_holdout(analyze_dataset(dv, near_threshold=0.8), dv)
    blob = red.model_dump_json()
    assert "c2" not in blob and "c1" in blob


def test_demo_dataset_is_clean_under_the_new_analysis():
    world = build_world(seed=7)
    a = analyze_dataset(world.dataset, known_document_ids={d.doc_id for d in world.documents})
    errors = [i for i in a.quality.issues if i.severity == "error"]
    assert errors == []
    assert a.statistics.partitions["holdout"] > 0
