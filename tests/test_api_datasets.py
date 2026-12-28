"""Phase 4 API: datasets - CRUD, import/export, versions, duplicate, statistics, quality, leakage and
holdout protection."""

from __future__ import annotations

import csv
import io
import json
import uuid

import pytest

from ragoptima.datasets.model import normalize_question


def uid() -> str:
    return uuid.uuid4().hex[:8]


def case(i: int, cat: str = "a", **kw) -> dict:
    d = {"id": f"c{i}", "question": f"what does clause number {i} say about subject {cat}{i} here?",
         "expected_answer": f"answer {i}", "expected_document_ids": [f"d{i % 4}"], "category": cat}
    d.update(kw)
    return d


def many(n: int, prefix: int = 0) -> list[dict]:
    return [case(prefix + i, "x" if i % 2 else "y") for i in range(n)]


def create(b, n: int = 40, name: str | None = None, **kw):
    body = {"name": name or f"ds-{uid()}", "cases": many(n), **kw}
    return b.client.post("/api/datasets", json=body)


# --- demo dataset ------------------------------------------------------------------------------


def test_demo_dataset_is_registered_read_only_and_keeps_the_legacy_statistics_contract(backend):
    c = backend.client
    ds = c.get("/api/datasets", params={"builtin": True}).json()
    assert [d["id"] for d in ds["items"]] == ["demo"]
    r = c.get("/api/datasets/demo/statistics")
    assert r.status_code == 200
    b = r.json()
    assert b["n_cases"] >= 100 and b["simulated"] is True
    assert set(b["partitions"]) == {"train", "validation", "holdout"}
    assert sum(b["partitions"].values()) == b["n_cases"]
    assert all(i["severity"] != "error" for i in b["quality"]["issues"])
    assert "cases" not in b and "holdout_cases" not in b
    assert b["label_coverage"]["expected_document_ids"] > 0.5 and b["n_documents"] > 0
    for r2 in (c.patch("/api/datasets/demo", json={"name": "x"}), c.delete("/api/datasets/demo"),
               c.post("/api/datasets/demo/versions", json={"remove_case_ids": ["x"]})):
        assert r2.status_code == 409 and r2.json()["error"]["code"] == "read_only"


# --- create / import -----------------------------------------------------------------------------


def test_create_dataset_auto_partitions_stratified_and_leak_free(backend):
    r = create(backend, 100, tags=["t1"], description="d")
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["current_version"] == 1 and b["tags"] == ["t1"]
    parts = b["summary"]["partitions"]
    assert sum(parts.values()) == 100 and set(parts) == {"train", "validation", "holdout"}
    assert abs(parts["train"] - 60) <= 4 and abs(parts["holdout"] - 25) <= 4
    q = backend.client.get(f"/api/datasets/{b['id']}/quality").json()
    assert q["n_errors"] == 0 and q["leakage"]["clean"] and q["holdout_ids_hidden"] is True


def test_custom_ratios_seed_and_determinism(backend):
    spec = {"ratios": {"train": 0.8, "validation": 0.0, "holdout": 0.2}, "seed": 5}
    a = create(backend, 50, partition_spec=spec).json()
    b = create(backend, 50, partition_spec=spec).json()
    assert a["summary"]["partitions"] == b["summary"]["partitions"] and "validation" not in a["summary"]["partitions"]
    ca = backend.client.get(f"/api/datasets/{a['id']}/cases", params={"limit": 200}).json()
    cb = backend.client.get(f"/api/datasets/{b['id']}/cases", params={"limit": 200}).json()
    assert [(x["id"], x["partition"]) for x in ca["items"]] == [(x["id"], x["partition"]) for x in cb["items"]]
    bad = create(backend, 10, partition_spec={"ratios": {"train": 0.5, "validation": 0.2, "holdout": 0.2}})
    assert bad.status_code == 422


def test_csv_import_with_partition_column_and_aliases(backend):
    rows = [["id", "query", "answer", "document_ids", "category", "split", "tags"]]
    for i in range(12):
        rows.append([f"q{i}", f"unique question {i} about things like topic{i}?", f"a{i}", f"doc{i % 3}|doc9",
                     "c1" if i % 2 else "c2", "train" if i < 8 else ("validation" if i < 10 else "holdout"),
                     "t1;t2"])
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    r = backend.client.post("/api/datasets/import", json={"name": f"csv-{uid()}", "format": "csv",
                                                           "content": buf.getvalue()})
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["partitions"] == {"train": 8, "validation": 2, "holdout": 2}
    ds = r.json()["id"]
    cases = backend.client.get(f"/api/datasets/{ds}/cases", params={"limit": 50}).json()
    first = next(c for c in cases["items"] if c["id"] == "q0")
    assert first["expected_document_ids"] == ["doc0", "doc9"] and first["tags"] == ["t1", "t2"]
    assert first["metadata"]["category"] == "c2" and first["partition"] == "train"


def test_jsonl_and_json_object_import(backend):
    lines = "\n".join(json.dumps({"question": f"jsonl question number {i} about widgets", "answer": "x"})
                      for i in range(30))
    r = backend.client.post("/api/datasets/import", json={"name": f"jl-{uid()}", "format": "jsonl", "content": lines})
    assert r.status_code == 201 and r.json()["summary"]["n_cases"] == 30
    doc = {"cases": [{"question": f"object style question {i} concerning gadgets"} for i in range(20)]}
    r2 = backend.client.post("/api/datasets/import", json={"name": f"js-{uid()}", "format": "json",
                                                            "content": json.dumps(doc)})
    assert r2.status_code == 201


def test_import_errors_are_reported_per_row_and_nothing_is_stored(backend):
    c = backend.client
    before = c.get("/api/datasets").json()["total"]
    content = json.dumps([{"question": "good question one about x"}, {"question": ""}, {"nope": 1},
                          {"question": "partition bad here", "partition": "weird"}])
    name = f"bad-{uid()}"
    r = c.post("/api/datasets/import", json={"name": name, "format": "json", "content": content})
    assert r.status_code == 422
    e = r.json()["error"]
    assert e["code"] == "import_failed" and e["details"]["total_errors"] == 3
    assert {x["row"] for x in e["details"]["errors"]} == {2, 3, 4}
    assert c.get("/api/datasets").json()["total"] == before
    skip = c.post("/api/datasets/import", json={"name": name, "format": "json", "content": content, "on_error": "skip"})
    assert skip.status_code == 201 and skip.json()["skipped_rows"] == 3 and skip.json()["summary"]["n_cases"] == 1


@pytest.mark.parametrize("payload,code", [
    ({"format": "json", "content": "{bad"}, "invalid_document"),
    ({"format": "csv", "content": "a,b\n1,2"}, "invalid_document"),
    ({"format": "json", "content": "[]"}, "import_failed"),
])
def test_unparseable_imports(backend, payload, code):
    r = backend.client.post("/api/datasets/import", json={"name": f"u-{uid()}", **payload})
    assert r.status_code == 422 and r.json()["error"]["code"] == code


def test_name_conflicts_and_body_validation(backend):
    n = f"same-{uid()}"
    assert create(backend, 10, name=n).status_code == 201
    r = create(backend, 10, name=n)
    assert r.status_code == 409 and r.json()["error"]["code"] == "duplicate_name"
    assert backend.client.post("/api/datasets", json={"name": "x", "cases": []}).status_code == 422
    assert backend.client.post("/api/datasets", json={"name": "x", "cases": [{"question": "q q q"}], "extra": 1}).status_code == 422
    assert backend.client.post("/api/datasets/import", json={"name": "x", "format": "xml", "content": ""}).status_code == 422


# --- leakage ---------------------------------------------------------------------------------------


def with_partitions(cases: list[dict], mapping: dict[str, str]) -> list[dict]:
    return [{**c, "partition": mapping[c["id"]]} for c in cases]


def test_exact_duplicate_across_partitions_is_rejected(backend):
    cases = with_partitions([case(1, question="Same question text here please?"),
                             case(2, question="same  question text HERE please?"), case(3), case(4)],
                            {"c1": "train", "c2": "holdout", "c3": "train", "c4": "validation"})
    r = backend.client.post("/api/datasets", json={"name": f"leak-{uid()}", "cases": cases})
    assert r.status_code == 409 and r.json()["error"]["code"] == "leakage_detected"
    assert backend.client.get("/api/datasets", params={"q": "leak-"}).json()["total"] == 0


def test_near_duplicates_warn_by_default_and_can_be_rejected(backend):
    a = case(1, question="what is the notice period for terminating the alder agreement early now")
    b = case(2, question="what is the notice period for terminating the alder agreement early today")
    cases = with_partitions([a, b, case(3), case(4)], {"c1": "train", "c2": "holdout", "c3": "train", "c4": "validation"})
    warn = backend.client.post("/api/datasets", json={"name": f"nd-{uid()}", "cases": cases,
                                                       "leakage": {"near_duplicate_threshold": 0.8}})
    assert warn.status_code == 201 and any("near-duplicate" in w for w in warn.json()["warnings"])
    rej = backend.client.post("/api/datasets", json={"name": f"nd-{uid()}", "cases": cases, "leakage": {
        "near_duplicate_policy": "reject", "near_duplicate_threshold": 0.8}})
    assert rej.status_code == 409 and rej.json()["error"]["details"]["findings"][0]["kind"] == "near_duplicate"
    ign = backend.client.post("/api/datasets", json={"name": f"nd-{uid()}", "cases": cases, "leakage": {
        "near_duplicate_policy": "ignore", "near_duplicate_threshold": 0.8}})
    assert ign.status_code == 201 and ign.json()["warnings"] == []


def test_group_leakage_rejected_with_explicit_partitions_and_prevented_by_auto_partitioning(backend):
    cases = [case(i, doc=f"G{i % 5}") for i in range(30)]
    explicit = with_partitions(cases, {c["id"]: ("holdout" if int(c["id"][1:]) % 3 == 0 else "train") for c in cases})
    r = backend.client.post("/api/datasets", json={"name": f"gl-{uid()}", "cases": explicit,
                                                    "leakage": {"group_key": "doc"}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "leakage_detected"
    auto = backend.client.post("/api/datasets", json={"name": f"gl-{uid()}", "cases": cases,
                                                       "leakage": {"group_key": "doc"}})
    assert auto.status_code == 201, auto.text
    listing = backend.client.get(f"/api/datasets/{auto.json()['id']}/cases", params={
        "limit": 200, "partition": "holdout", "reveal_holdout": True, "reason": "group leakage check"}).json()
    held = {it["metadata"]["doc"] for it in listing["items"]}
    visible = backend.client.get(f"/api/datasets/{auto.json()['id']}/cases", params={"limit": 200}).json()
    assert held.isdisjoint({it["metadata"]["doc"] for it in visible["items"]})  # groups never straddle
    full = backend.client.get(f"/api/datasets/{auto.json()['id']}/quality", params={"group_key": "doc"}).json()
    assert full["leakage"]["clean"] is True


def test_auto_partitioning_keeps_duplicate_questions_together(backend):
    cases = many(30) + [case(100 + k, question="A deliberately duplicated question about warranty terms?") for k in range(5)]
    r = backend.client.post("/api/datasets", json={"name": f"dq-{uid()}", "cases": cases})
    assert r.status_code == 201
    q = backend.client.get(f"/api/datasets/{r.json()['id']}/quality").json()
    assert q["leakage"]["clean"] and any(i["kind"] == "duplicate_question" for i in q["issues"])  # flagged, not leaked


# --- holdout protection -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ds(backend):
    return create(backend, 60, name=f"hold-{uid()}").json()


def test_holdout_cases_are_hidden_by_default(backend, ds):
    c = backend.client
    r = c.get(f"/api/datasets/{ds['id']}/cases", params={"limit": 200}).json()
    assert {x["partition"] for x in r["items"]} <= {"train", "validation"}
    n_hold = ds["summary"]["partitions"]["holdout"]
    assert r["holdout_hidden"] is True and r["n_holdout_cases_hidden"] == n_hold
    assert r["total"] == 60 - n_hold


def test_holdout_requires_explicit_reveal_and_reason_and_is_audited(backend, ds):
    c = backend.client
    url = f"/api/datasets/{ds['id']}/cases"
    for params in ({"partition": "holdout"}, {"partition": "holdout", "reveal_holdout": True},
                   {"partition": "holdout", "reveal_holdout": True, "reason": "x"}):
        r = c.get(url, params=params)
        assert r.status_code == 403 and r.json()["error"]["code"] == "holdout_protected", params
    ok = c.get(url, params={"partition": "holdout", "reveal_holdout": True, "reason": "final audit of labels", "limit": 5})
    assert ok.status_code == 200 and {x["partition"] for x in ok.json()["items"]} == {"holdout"}
    audit = c.get("/api/audit", params={"kind": "dataset.holdout_revealed", "subject_id": ds["id"]}).json()
    assert audit["total"] == 1 and audit["items"][0]["reason"] == "final audit of labels"
    hold_id = ok.json()["items"][0]["id"]
    assert c.get(f"{url}/{hold_id}").status_code == 403
    one = c.get(f"{url}/{hold_id}", params={"reveal_holdout": True, "reason": "inspecting one case"})
    assert one.status_code == 200 and one.json()["partition"] == "holdout"
    assert c.get("/api/audit", params={"subject_id": ds["id"]}).json()["total"] == 2
    assert c.get(f"{url}/nope").status_code == 404


def test_quality_and_statistics_never_expose_holdout_ids(backend):
    cases = with_partitions([case(1, question="what is the notice period for terminating the alder agreement early now"),
                             case(2, question="what is the notice period for terminating the alder agreement early today")]
                            + [case(i) for i in range(3, 25)],
                            {**{"c1": "train", "c2": "holdout"}, **{f"c{i}": "train" for i in range(3, 25)}})
    r = backend.client.post("/api/datasets", json={"name": f"red-{uid()}", "cases": cases, "leakage": {"near_duplicate_threshold": 0.8}})
    assert r.status_code == 201, r.text
    q = backend.client.get(f"/api/datasets/{r.json()['id']}/quality", params={"near_threshold": 0.8})
    assert q.status_code == 200 and '"c2"' not in q.text and '"c1"' in q.text
    assert '"c2"' not in backend.client.get(f"/api/datasets/{r.json()['id']}/statistics").text


def test_export_excludes_holdout_unless_revealed_with_reason(backend, ds):
    c = backend.client
    base = f"/api/datasets/{ds['id']}/export"
    out = json.loads(c.get(base).json()["content"])
    assert "holdout" not in out["partitions"] and len(out["cases"]) == 60 - ds["summary"]["partitions"]["holdout"]
    assert c.get(base, params={"include_holdout": True}).status_code == 403
    full = c.get(base, params={"include_holdout": True, "reason": "backup before migration"})
    assert full.status_code == 200 and len(json.loads(full.json()["content"])["cases"]) == 60
    assert c.get("/api/audit", params={"kind": "dataset.holdout_revealed", "subject_id": ds["id"]}).json()["total"] >= 1


# --- export formats / roundtrip ----------------------------------------------------------------------


@pytest.mark.parametrize("fmt,ctype", [("json", "application/json"), ("jsonl", "application/x-ndjson"), ("csv", "text/csv")])
def test_export_formats_roundtrip_through_import(backend, fmt, ctype):
    c = backend.client
    src = create(backend, 30, name=f"exp-{uid()}", partitioning="auto").json()
    ex = c.get(f"/api/datasets/{src['id']}/export", params={"format": fmt, "include_holdout": True,
                                                              "reason": "roundtrip test export"}).json()
    raw = c.get(f"/api/datasets/{src['id']}/export", params={"format": fmt, "include_holdout": True,
                                                               "reason": "roundtrip raw export", "raw": True})
    assert raw.headers["content-type"].startswith(ctype) and "attachment" in raw.headers["content-disposition"]
    back = c.post("/api/datasets/import", json={"name": f"back-{uid()}", "format": fmt, "content": ex["content"]})
    assert back.status_code == 201, back.text
    assert back.json()["summary"]["partitions"] == src["summary"]["partitions"]
    assert back.json()["content_hash"] != src["content_hash"]  # different name -> different content row


# --- versions ------------------------------------------------------------------------------------------


def test_new_versions_add_update_remove_move_and_keep_history(backend):
    c = backend.client
    d = create(backend, 40, name=f"ver-{uid()}").json()
    did = d["id"]
    r = c.post(f"/api/datasets/{did}/versions", json={
        "add_cases": [{"id": "n1", "question": "a brand new question about subrogation rights", "expected_answer": "n"}],
        "update_cases": [{"id": "c1", "expected_answer": "updated answer", "tags": ["edited"]}],
        "remove_case_ids": ["c2"], "note": "first edit"})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["version"] == 2 and b["current_version"] == 2 and b["diff"] == {"added": 1, "removed": 1, "base_version": 1}
    assert b["summary"]["n_cases"] == 40
    vs = c.get(f"/api/datasets/{did}/versions").json()
    assert [v["version"] for v in vs["items"]] == [1, 2] and vs["items"][1]["note"] == "first edit"
    assert vs["items"][0]["content_hash"] != vs["items"][1]["content_hash"]
    v1 = c.get(f"/api/datasets/{did}/statistics", params={"version": 1}).json()
    v2 = c.get(f"/api/datasets/{did}/statistics").json()
    assert v1["version"] == 1 and v2["version"] == 2 and v1["content_hash"] != v2["content_hash"]
    cur = c.get(f"/api/datasets/{did}/cases", params={"limit": 200}).json()
    old = c.get(f"/api/datasets/{did}/cases", params={"version": 1, "limit": 200}).json()
    assert cur["version"] == 2 and old["version"] == 1
    assert "n1" in {x["id"] for x in cur["items"]} | set() or cur["n_holdout_cases_hidden"] > 0
    assert "n1" not in {x["id"] for x in old["items"]}
    edited = [x for x in cur["items"] if x["id"] == "c1"]
    assert all(x["expected_answer"] == "updated answer" and x["tags"] == ["edited"] for x in edited)
    assert all(x["expected_answer"] == "answer 1" for x in old["items"] if x["id"] == "c1")
    assert "c2" not in {x["id"] for x in cur["items"]}
    mv = c.post(f"/api/datasets/{did}/versions", json={"move_cases": {"c3": "holdout"}, "note": "moved"})
    assert mv.status_code == 201 and mv.json()["version"] == 3
    nochange = c.post(f"/api/datasets/{did}/versions", json={"move_cases": {"c3": "holdout"}})
    assert nochange.status_code == 409 and nochange.json()["error"]["code"] == "no_change"
    assert c.get(f"/api/datasets/{did}").json()["current_version"] == 3


def test_added_cases_inherit_the_partition_of_duplicates_and_near_duplicates(backend):
    c = backend.client
    cases = with_partitions(
        [case(1, question="what is the notice period for terminating the alder agreement early now")]
        + [case(i) for i in range(2, 25)],
        {**{"c1": "holdout"}, **{f"c{i}": "train" for i in range(2, 25)}})
    d = c.post("/api/datasets", json={"name": f"inh-{uid()}", "cases": cases}).json()
    r = c.post(f"/api/datasets/{d['id']}/versions", json={"add_cases": [
        {"id": "dup", "question": "What is the NOTICE period for terminating the Alder agreement early now"},
        {"id": "near", "question": "what is the notice period for terminating the alder agreement early today"}],
        "leakage": {"near_duplicate_threshold": 0.8}})
    assert r.status_code == 201, r.text
    got = c.get(f"/api/datasets/{d['id']}/cases", params={"partition": "holdout", "reveal_holdout": True,
                                                            "reason": "inherit check ok", "limit": 50}).json()
    assert {x["id"] for x in got["items"]} == {"c1", "dup", "near"}


def test_edits_that_create_leakage_are_rejected(backend):
    c = backend.client
    cases = with_partitions([case(i) for i in range(1, 21)],
                            {f"c{i}": ("holdout" if i > 15 else "train") for i in range(1, 21)})
    d = c.post("/api/datasets", json={"name": f"edl-{uid()}", "cases": cases}).json()
    did = d["id"]
    # update a holdout question to equal a train question
    q1 = c.get(f"/api/datasets/{did}/cases/c1").json()["question"]
    r = c.post(f"/api/datasets/{did}/versions", json={"update_cases": [{"id": "c17", "question": q1}]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "leakage_detected"
    r2 = c.post(f"/api/datasets/{did}/versions", json={"update_cases": [{"id": "c1", "question": q1.upper()}],
                                                      "move_cases": {"c17": "train"}})
    assert r2.status_code == 201 and r2.json()["version"] == 2
    assert c.get(f"/api/datasets/{did}").json()["current_version"] == 2
    # explicit partition on an added case that duplicates a train case
    r3 = c.post(f"/api/datasets/{did}/versions", json={"add_cases": [{"id": "x", "question": q1, "partition": "holdout"}]})
    assert r3.status_code == 409


def test_invalid_changes_are_reported_together(backend):
    c = backend.client
    d = create(backend, 20, name=f"inv-{uid()}").json()
    r = c.post(f"/api/datasets/{d['id']}/versions", json={
        "remove_case_ids": ["ghost"], "update_cases": [{"id": "ghost2", "question": "x y z"}],
        "move_cases": {"c1": "nowhere"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_changes"
    assert len(r.json()["error"]["details"]["errors"]) == 3
    assert c.post(f"/api/datasets/{d['id']}/versions", json={"add_cases": [{"id": "c1", "question": "dup id here ok"}]}).status_code == 422
    assert c.post(f"/api/datasets/{d['id']}/versions", json={"remove_case_ids": [f"c{i}" for i in range(20)]}).status_code == 422
    assert c.post(f"/api/datasets/{d['id']}/versions", json={"bogus": 1}).status_code == 422
    assert c.post("/api/datasets/nope/versions", json={}).status_code == 404


def test_repartition_is_explicit_and_audited(backend):
    c = backend.client
    d = create(backend, 40, name=f"rep-{uid()}").json()
    r = c.post(f"/api/datasets/{d['id']}/versions", json={
        "repartition": {"seed": 99, "ratios": {"train": 0.5, "validation": 0.25, "holdout": 0.25}},
        "note": "re-split after fixing labels"})
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["partitions"]["train"] < d["summary"]["partitions"]["train"]
    audit = c.get("/api/audit", params={"kind": "dataset.repartitioned", "subject_id": d["id"]}).json()
    assert audit["total"] == 1 and audit["items"][0]["reason"] == "re-split after fixing labels"


# --- duplicate / update / delete ---------------------------------------------------------------------------


def test_duplicate_creates_an_independent_copy_with_lineage(backend):
    c = backend.client
    src = create(backend, 30, name=f"src-{uid()}", tags=["orig"]).json()
    r = c.post(f"/api/datasets/{src['id']}/duplicate", json={"name": f"copy-{uid()}"})
    assert r.status_code == 201, r.text
    cp = r.json()
    assert cp["id"] != src["id"] and cp["source_dataset_id"] == src["id"] and cp["source_version"] == 1
    assert cp["summary"]["partitions"] == src["summary"]["partitions"] and cp["tags"] == ["orig"]
    assert c.post(f"/api/datasets/{cp['id']}/versions", json={"remove_case_ids": ["c0"]}).status_code == 201
    assert c.get(f"/api/datasets/{src['id']}").json()["current_version"] == 1  # source untouched
    dup_name = c.post(f"/api/datasets/{src['id']}/duplicate", json={"name": cp["name"]})
    assert dup_name.status_code == 409
    demo_copy = c.post("/api/datasets/demo/duplicate", json={"name": f"demo-copy-{uid()}"})
    assert demo_copy.status_code == 201 and demo_copy.json()["builtin"] is False
    assert c.post(f"/api/datasets/{demo_copy.json()['id']}/versions", json={"remove_case_ids": ["nope"]}).status_code == 422
    assert c.post("/api/datasets/nope/duplicate", json={"name": "z"}).status_code == 404


def test_metadata_update_and_delete(backend):
    c = backend.client
    d = create(backend, 15, name=f"upd-{uid()}").json()
    r = c.patch(f"/api/datasets/{d['id']}", json={"name": f"renamed-{uid()}", "tags": ["a"], "description": "new"})
    assert r.status_code == 200 and r.json()["tags"] == ["a"] and r.json()["current_version"] == 1
    assert c.patch(f"/api/datasets/{d['id']}", json={"unknown": 1}).status_code == 422
    other = create(backend, 15, name=f"o-{uid()}").json()
    clash = c.patch(f"/api/datasets/{d['id']}", json={"name": other["name"]})
    assert clash.status_code == 409
    assert c.delete(f"/api/datasets/{d['id']}").status_code == 204
    assert c.get(f"/api/datasets/{d['id']}").status_code == 404
    assert c.get("/api/audit", params={"kind": "dataset.deleted", "subject_id": d["id"]}).json()["total"] == 1


def test_dataset_used_by_a_study_cannot_be_deleted(backend):
    c = backend.client
    d = create(backend, 15, name=f"used-{uid()}").json()
    svc = c.app.state.service
    snap = svc.baseline_snapshot()
    svc.repo.create_study("s", "random", {}, snap.config_id, d["content_hash"], False)
    r = c.delete(f"/api/datasets/{d['id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "in_use" and r.json()["error"]["details"]["n_studies"] == 1


# --- listing, filtering, sorting, pagination -------------------------------------------------------------------


def test_dataset_listing_filter_sort_pagination(backend):
    c = backend.client
    names = [f"zz-list-{i}" for i in range(4)]
    for i, n in enumerate(names):
        create(backend, 10, name=n, tags=["even"] if i % 2 == 0 else ["odd"])
    page = c.get("/api/datasets", params={"q": "zz-list", "sort": "name", "limit": 2, "offset": 1}).json()
    assert page["total"] == 4 and [d["name"] for d in page["items"]] == names[1:3]
    assert c.get("/api/datasets", params={"tag": "even", "q": "zz-list"}).json()["total"] == 2
    assert c.get("/api/datasets", params={"q": "zz-list", "sort": "name", "order": "desc"}).json()["items"][0]["name"] == names[-1]
    bad = c.get("/api/datasets", params={"sort": "cases"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_sort"


def test_case_listing_filters_sort_and_pagination(backend):
    c = backend.client
    cases = [case(i, "x" if i % 2 else "y", tags=["hard"] if i % 3 == 0 else []) for i in range(30)]
    cases[0]["expected_answer"] = None
    d = c.post("/api/datasets", json={"name": f"cl-{uid()}", "cases": cases}).json()
    url = f"/api/datasets/{d['id']}/cases"
    allc = c.get(url, params={"limit": 200}).json()
    n = allc["total"]
    assert c.get(url, params={"category": "x", "limit": 200}).json()["total"] == sum(1 for i in allc["items"] if i["metadata"]["category"] == "x")
    assert c.get(url, params={"tag": "hard"}).json()["total"] == sum(1 for i in allc["items"] if "hard" in i["tags"])
    assert c.get(url, params={"has_expected_answer": False}).json()["total"] == sum(
        1 for i in allc["items"] if not i["expected_answer"])
    assert c.get(url, params={"has_expected_answer": True}).json()["total"] == sum(
        1 for i in allc["items"] if i["expected_answer"])
    assert c.get(url, params={"q": "clause number 7 "}).json()["total"] == sum(
        1 for i in allc["items"] if "clause number 7 " in i["question"])
    p = c.get(url, params={"sort": "id", "order": "desc", "limit": 3, "offset": 1}).json()
    ids = [i["id"] for i in p["items"]]
    assert len(ids) == 3 and ids == sorted(ids, reverse=True) and p["total"] == n
    by_part = c.get(url, params={"sort": "partition", "limit": 200}).json()["items"]
    assert [i["partition"] for i in by_part] == sorted(i["partition"] for i in by_part)
    assert c.get(url, params={"sort": "metadata"}).status_code == 422
    assert c.get(url, params={"partition": "nowhere"}).status_code == 422
    assert c.get(url, params={"partition": "train", "limit": 200}).json()["total"] == d["summary"]["partitions"]["train"]


def test_statistics_endpoint_content(backend):
    c = backend.client
    cases = [case(i, "x" if i < 15 else "y", metadata={"answerable": i != 3}, tags=["t"]) for i in range(30)]
    d = c.post("/api/datasets", json={"name": f"st-{uid()}", "cases": cases}).json()
    s = c.get(f"/api/datasets/{d['id']}/statistics").json()
    assert s["n_cases"] == 30 and s["category_distribution"] == {"x": 15, "y": 15} and s["tag_counts"] == {"t": 30}
    assert s["label_coverage"]["expected_answer"] == 1.0 and s["label_coverage"]["answerable_flag"] in (0.0, 1.0)
    assert s["question_length"]["min_words"] >= 5 and s["unassigned"] == 0
    assert set(s["category_by_partition"]) == {"train", "validation", "holdout"}
    assert c.get(f"/api/datasets/{d['id']}/statistics", params={"version": 7}).status_code == 404
    assert c.get("/api/datasets/nope/statistics").status_code == 404
    assert normalize_question("  A  b ") == "a b"
