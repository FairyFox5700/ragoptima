"""Evaluator registry metadata, baselines (against a real local black-box server and the demo) and
persistence boundaries."""

from __future__ import annotations

import uuid

import pytest

from tests.support.http_server import Reply
from tests.test_blackbox_adapter import OK_BODY, SECRET, ok_handler, spec_dict


def uid() -> str:
    return uuid.uuid4().hex[:8]


# --- evaluator / metric metadata -------------------------------------------------------------------


def test_evaluator_listing_describes_versions_metrics_and_label_needs(backend):
    r = backend.client.get("/api/evaluators")
    assert r.status_code == 200
    b = r.json()
    ev = {e["id"]: e for e in b["items"]}
    assert {"retrieval", "answer", "hallucination", "citation", "cost", "latency", "ragas"} <= set(ev)
    ret = ev["retrieval"]
    assert ret["status"] == "default" and ret["deterministic"] is True and ret["version"]
    assert "expected_document_ids" in ret["requires_labels"] and ret["runnable_via_api"] is True
    m = {x["name"]: x for x in ret["metrics"]}
    assert m["recall@k"]["direction"] == "higher_is_better" and m["recall@k"]["kind"] == "reference"
    assert m["recall@k"]["formula"] and m["recall@k"]["limitations"]
    assert ev["hallucination"]["metrics"][0]["direction"] in ("lower_is_better", "higher_is_better")
    lat = {x["name"]: x for x in ev["latency"]["metrics"]}["latency_ms"]
    assert lat["direction"] == "lower_is_better" and "p95_latency_ms" in lat["aggregated_names"]
    ragas = ev["ragas"]
    assert ragas["status"] == "optional" and ragas["deterministic"] is False and ragas["cost"] == "llm_calls"
    assert ragas["runnable_via_api"] is False and ragas["metrics"][0]["kind"] == "llm_judge"
    if not ragas["available"]:
        assert "ragoptima[ragas]" in ragas["unavailable_reason"]


def test_evaluator_filters_and_get(backend):
    c = backend.client
    assert {e["id"] for e in c.get("/api/evaluators", params={"status": "optional"}).json()["items"]} == {"ragas"}
    assert "ragas" not in {e["id"] for e in c.get("/api/evaluators", params={"status": "default"}).json()["items"]}
    assert [e["id"] for e in c.get("/api/evaluators", params={"metric": "cost"}).json()["items"]] == ["cost"]
    assert c.get("/api/evaluators/retrieval").json()["id"] == "retrieval"
    nf = c.get("/api/evaluators/nope")
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "not_found"
    assert c.get("/api/evaluators", params={"status": "weird"}).status_code == 422


def test_metric_catalog(backend):
    c = backend.client
    items = {m["name"]: m for m in c.get("/api/metrics").json()["items"]}
    assert items["hallucination_rate"]["direction"] == "lower_is_better" and items["cost"]["evaluators"] == ["cost"]
    assert items["faithfulness"]["limitations"] and items["total_tokens"]["direction"] == "informational"
    assert items["ragas_faithfulness"]["kind"] == "llm_judge"
    assert all(m["direction"] == "lower_is_better" for m in c.get("/api/metrics", params={"direction": "lower_is_better"}).json()["items"])
    assert {m["name"] for m in c.get("/api/metrics", params={"evaluator": "citation"}).json()["items"]} == {"citation_accuracy"}
    assert c.get("/api/metrics/recall@k").json()["name"] == "recall@k"
    assert c.get("/api/metrics/ragas_faithfulness").status_code == 200
    assert c.get("/api/metrics/not_a_metric").status_code == 404


# --- baselines against a real local black-box application ---------------------------------------------------


@pytest.fixture(scope="module")
def setup(backend):
    c = backend.client
    backend.server.handler = ok_handler
    app = c.post("/api/applications", json={"name": f"bl-{uid()}", "type": "blackbox_http",
                                            "spec": spec_dict(backend.server.url)}).json()
    cases = [{"id": f"q{i}", "question": f"baseline question number {i} about subject s{i}?",
              "expected_answer": "The notice period is 30 days.", "expected_document_ids": ["contract-1"],
              "category": "x" if i % 2 else "y"} for i in range(40)]
    ds = c.post("/api/datasets", json={"name": f"bl-ds-{uid()}", "cases": cases}).json()
    return app, ds


def test_baseline_runs_evaluators_against_the_application_and_persists_everything(backend, setup):
    app, ds = setup
    backend.server.handler = ok_handler
    backend.server.requests.clear()
    r = backend.client.post("/api/baselines", json={"application_id": app["id"], "dataset_id": ds["id"], "max_cases": 12})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["kind"] == "baseline" and b["partition"] == "train" and b["n_cases"] == 12 and b["n_errors"] == 0
    assert b["application_id"] == app["id"] and b["dataset_id"] == ds["id"] and b["dataset_version"] == 1
    assert b["dataset_hash"] == ds["content_hash"] and b["simulated"] is False
    m = b["metrics"]
    assert m["recall@k"] == 1.0 and m["answer_correctness"] == 1.0 and m["p95_latency_ms"] == 123.5
    assert b["sample_sizes"]["recall@k"] == 12
    assert set(b["evaluator_ids"]) == {"retrieval", "answer", "hallucination", "citation", "cost", "latency"}
    assert b["configuration"] == {"top_k": 5, "retrieval_strategy": "dense", "bm25_weight": 0.5, "chunk_size": 1000}
    notes = " ".join(b["notes"])
    assert "deterministic sample of 12 of" in notes and "declared baseline" in notes and "cannot verify" in notes
    assert len([x for x in backend.server.requests if x.path == "/api/v1/query"]) == 12
    assert SECRET not in r.text
    got = backend.client.get(f"/api/baselines/{b['id']}").json()
    assert got["metrics"] == m and got["created_at"] == b["created_at"]
    # only train-partition cases were queried
    sent = {x.json["input"]["question"] for x in backend.server.requests if x.path == "/api/v1/query"}
    held = backend.client.get(f"/api/datasets/{ds['id']}/cases", params={
        "partition": "holdout", "reveal_holdout": True, "reason": "verify baseline never touched holdout", "limit": 200}).json()
    assert sent.isdisjoint({c["question"] for c in held["items"]})
    # legacy evaluation endpoints can also read it
    assert backend.client.get(f"/api/evaluations/{b['id']}").json()["kind"] == "baseline"


def test_baseline_with_explicit_config_evaluators_and_sampling_is_deterministic(backend, setup):
    app, ds = setup
    backend.server.handler = ok_handler
    body = {"application_id": app["id"], "dataset_id": ds["id"], "max_cases": 5, "seed": 3,
            "config": {"top_k": 9, "retrieval_strategy": "hybrid", "bm25_weight": 0.4},
            "evaluator_ids": ["retrieval", "latency"], "partition": "validation", "k": 3}
    backend.server.requests.clear()
    a = backend.client.post("/api/baselines", json=body).json()
    first = [x.json["input"]["question"] for x in backend.server.requests if x.path == "/api/v1/query"]
    backend.server.requests.clear()
    b = backend.client.post("/api/baselines", json=body).json()
    second = [x.json["input"]["question"] for x in backend.server.requests if x.path == "/api/v1/query"]
    assert first == second and len(first) == 5 and a["id"] != b["id"]
    assert a["evaluator_ids"] == ["retrieval", "latency"] and "answer_correctness" not in a["metrics"]
    assert a["configuration"]["top_k"] == 9 and a["configuration"]["retrieval_strategy"] == "hybrid"
    assert a["partition"] == "validation"
    q = backend.server.by_path("/api/v1/query")[0]
    assert q.json["options"]["mode"] == "mix" and q.query == {"alpha": ["0.4"]}


def test_baseline_refuses_holdout_unknown_things_and_unsupported_config(backend, setup):
    app, ds = setup
    c = backend.client
    base = {"application_id": app["id"], "dataset_id": ds["id"], "max_cases": 3}
    h = c.post("/api/baselines", json={**base, "partition": "holdout"})
    assert h.status_code == 403 and h.json()["error"]["code"] == "holdout_protected"
    u = c.post("/api/baselines", json={**base, "evaluator_ids": ["ragas"]})
    assert u.status_code == 422 and u.json()["error"]["code"] == "unknown_evaluator"
    assert "retrieval" in u.json()["error"]["details"]["available"]
    cfg = c.post("/api/baselines", json={**base, "config": {"temperature": 0.9}})
    assert cfg.status_code == 422 and "temperature" in cfg.json()["error"]["message"]
    both = c.post("/api/baselines", json={**base, "config": {}, "config_id": "x"})
    assert both.status_code == 422
    assert c.post("/api/baselines", json={**base, "application_id": "nope"}).status_code == 404
    assert c.post("/api/baselines", json={**base, "dataset_id": "nope"}).status_code == 404
    assert c.post("/api/baselines", json={**base, "dataset_version": 9}).status_code == 404
    assert c.post("/api/baselines", json={**base, "config_id": "nope"}).status_code == 404
    assert c.post("/api/baselines", json={**base, "max_cases": 100000}).status_code == 422
    assert c.post("/api/baselines", json={**base, "bogus": 1}).status_code == 422


def test_baseline_from_a_stored_configuration_snapshot(backend, setup):
    app, ds = setup
    c = backend.client
    backend.server.handler = ok_handler
    cfg = c.post("/api/configurations", json={"values": {"top_k": 7}, "application_id": app["id"]}).json()
    assert set(cfg["values"]) == {"top_k", "retrieval_strategy", "bm25_weight", "chunk_size"}  # app-scoped
    r = c.post("/api/baselines", json={"application_id": app["id"], "dataset_id": ds["id"], "max_cases": 3,
                                        "config_id": cfg["config_id"]})
    assert r.status_code == 201 and r.json()["configuration"]["top_k"] == 7


def test_failing_application_gives_a_502_and_stores_nothing(backend, setup):
    app, ds = setup
    c = backend.client
    before = c.get("/api/baselines", params={"application_id": app["id"]}).json()["total"]
    backend.server.handler = lambda rec: Reply(status=500, body={"e": "down"}) if rec.path != "/api/health" else Reply(body={})
    spec = spec_dict(backend.server.url, retries={"max_retries": 0})
    app2 = c.post("/api/applications", json={"name": f"fail-{uid()}", "type": "blackbox_http", "spec": spec}).json()
    r = c.post("/api/baselines", json={"application_id": app2["id"], "dataset_id": ds["id"], "max_cases": 5})
    assert r.status_code == 502 and r.json()["error"]["code"] == "baseline_failed"
    assert r.json()["error"]["details"]["n_errors"] == 5
    assert c.get("/api/baselines", params={"application_id": app2["id"]}).json()["total"] == 0
    assert c.get("/api/baselines", params={"application_id": app["id"]}).json()["total"] == before
    backend.server.handler = ok_handler


def test_demo_baseline_needs_no_egress_even_under_the_strict_policy(strict_backend):
    r = strict_backend.client.post("/api/baselines", json={"application_id": "demo", "dataset_id": "demo",
                                                           "max_cases": 3})
    assert r.status_code == 201 and r.json()["simulated"] is True


def test_application_that_reports_no_usage_has_undefined_cost_not_zero(backend, setup):
    app, ds = setup
    c = backend.client
    body = {"data": {"answer": "The notice period is 30 days.", "sources": [
        {"doc": "contract-1", "chunk": "c", "content": "t", "sim": 0.9}]}}
    backend.server.handler = lambda rec: Reply(body=body)
    spec = spec_dict(backend.server.url)
    spec["response"] = {k: v for k, v in spec["response"].items()
                        if k not in ("input_tokens_path", "output_tokens_path", "latency_ms_path")}
    a = c.post("/api/applications", json={"name": f"nousage-{uid()}", "type": "blackbox_http", "spec": spec}).json()
    r = c.post("/api/baselines", json={"application_id": a["id"], "dataset_id": ds["id"], "max_cases": 4,
                                        "max_cost": 1.0})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["metrics"]["cost_per_query"] is None and b["metrics"]["total_cost"] is None
    assert b["sample_sizes"]["cost_per_query"] == 0 and b["cost"] == 0.0
    notes = " ".join(b["notes"])
    assert "cost is undefined" in notes and "max_cost could not be enforced" in notes
    assert "latency is client-measured" in notes
    assert b["metrics"]["recall@k"] == 1.0
    backend.server.handler = ok_handler


def test_baseline_listing_filter_sort_pagination_and_latest(backend, setup):
    app, ds = setup
    c = backend.client
    backend.server.handler = ok_handler
    for n in (2, 4):
        assert c.post("/api/baselines", json={"application_id": app["id"], "dataset_id": ds["id"],
                                              "max_cases": n}).status_code == 201
    page = c.get("/api/baselines", params={"application_id": app["id"], "sort": "n_cases", "order": "asc"}).json()
    sizes = [i["n_cases"] for i in page["items"]]
    assert sizes == sorted(sizes) and page["total"] >= 4 and page["sort"] == "n_cases"
    assert all(i["application_id"] == app["id"] for i in page["items"])
    newest = c.get("/api/baselines", params={"application_id": app["id"]}).json()
    assert newest["sort"] == "created_at" and newest["items"][0]["created_at"] >= newest["items"][-1]["created_at"]
    small = c.get("/api/baselines", params={"application_id": app["id"], "limit": 1, "offset": 1}).json()
    assert len(small["items"]) == 1 and small["total"] == page["total"]
    assert c.get("/api/baselines", params={"dataset_id": ds["id"], "partition": "validation"}).json()["total"] >= 1
    assert c.get("/api/baselines", params={"simulated": True, "application_id": app["id"]}).json()["total"] == 0
    assert c.get("/api/baselines", params={"sort": "password"}).status_code == 422
    assert c.get("/api/baselines", params={"partition": "holdout"}).status_code == 422
    latest = c.get(f"/api/applications/{app['id']}/baseline").json()
    assert latest["id"] == newest["items"][0]["id"]
    assert c.get("/api/baselines/nope").status_code == 404
    ev = c.get("/api/evaluations", params={"kind": "baseline"}).json()  # legacy list also sees them
    assert ev["total"] >= page["total"]


def test_application_without_baseline_has_a_clear_404(backend):
    backend.server.handler = ok_handler
    app = backend.client.post("/api/applications", json={"name": f"nb-{uid()}", "type": "blackbox_http",
                                                         "spec": spec_dict(backend.server.url)}).json()
    r = backend.client.get(f"/api/applications/{app['id']}/baseline")
    assert r.status_code == 404 and "no baseline" in r.json()["error"]["message"]


def test_demo_baseline_through_the_generic_endpoint_is_labelled_simulated(backend):
    r = backend.client.post("/api/baselines", json={"application_id": "demo", "dataset_id": "demo", "max_cases": 10})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["simulated"] is True and b["n_cases"] == 10 and b["metrics"]["recall@k"] is not None
    assert b["dataset_id"] == "demo" and len(b["configuration"]) == 13
    assert not any("declared baseline" in n for n in b["notes"])
    legacy = backend.client.post("/api/evaluations/baseline")  # untouched legacy endpoint
    assert legacy.status_code == 200 and legacy.json()["partition"] == "train"


def test_baseline_default_case_cap_bounds_spend(backend, setup):
    app, _ = setup
    cases = [{"id": f"b{i}", "question": f"bulk question {i} regarding item {i * 7}"} for i in range(250)]
    ds = backend.client.post("/api/datasets", json={"name": f"bulk-{uid()}", "cases": cases}).json()
    backend.server.handler = ok_handler
    r = backend.client.post("/api/baselines", json={"application_id": app["id"], "dataset_id": ds["id"]})
    assert r.status_code == 201
    train = ds["summary"]["partitions"]["train"]
    assert train == 150 and r.json()["n_cases"] == 100
    assert any("max_cases defaulted to 100" in n for n in r.json()["notes"])
    assert OK_BODY["data"]["answer"]
