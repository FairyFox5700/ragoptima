"""Slice 14: FastAPI layer (health, baseline, synchronous demo optimization, trials, best,
Pareto, comparison, report, export, auth)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ragoptima.api.app import Settings, create_app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    d = tmp_path_factory.mktemp("api")
    app = create_app(Settings(database_url=f"sqlite:///{(d / 'api.db').as_posix()}",
                              data_dir=str(d), world_seed=7))
    with TestClient(app) as c:
        yield c


START = {"name": "api-demo", "algorithm": "tpe", "mode": "quality_first", "max_trials": 8,
         "seed": 3, "search_space": "demo"}


@pytest.fixture(scope="module")
def study(client):
    r = client.post("/api/optimization/start", json=START)
    assert r.status_code == 200, r.text
    return r.json()


def test_health_reports_ok_and_simulation_mode(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["database"] == "ok" and body["simulated"] is True
    assert body["version"]


def test_capabilities_declare_supported_and_unsupported_parameters(client):
    r = client.get("/api/application/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert body["simulated"] is True
    assert "chunk_size" in body["supported_parameters"]
    assert "parent_chunk_size" in body["unsupported_parameters"]


def test_validate_configuration_endpoint(client):
    ok = client.post("/api/configurations/validate", json={"values": {"top_k": 8}})
    assert ok.status_code == 200 and ok.json()["valid"] is True
    bad = client.post("/api/configurations/validate",
                      json={"values": {"chunk_size": 200, "chunk_overlap": 250}})
    assert bad.json()["valid"] is False and bad.json()["errors"]


def test_dataset_statistics_endpoint_reports_partitions_and_quality(client):
    r = client.get("/api/datasets/demo/statistics")
    assert r.status_code == 200
    b = r.json()
    assert b["n_cases"] >= 100
    assert set(b["partitions"]) == {"train", "validation", "holdout"}
    assert sum(b["partitions"].values()) == b["n_cases"]
    assert b["quality"]["issues"] == [] or all(i["severity"] != "error" for i in b["quality"]["issues"])
    assert "holdout_cases" not in b and "cases" not in b  # no per-case holdout content leaks


def test_baseline_endpoint_returns_metrics_and_is_persisted(client):
    r = client.post("/api/evaluations/baseline")
    assert r.status_code == 200
    body = r.json()
    m = body["metrics"]
    for key in ("answer_correctness", "recall@k", "faithfulness", "hallucination_rate",
                "p95_latency_ms", "cost_per_query"):
        assert key in m
    assert body["simulated"] is True and body["partition"] == "train"
    got = client.get(f"/api/evaluations/{body['id']}")
    assert got.status_code == 200 and got.json()["metrics"] == m
    listing = client.get("/api/evaluations", params={"kind": "baseline"})
    assert body["id"] in [e["id"] for e in listing.json()["items"]]


def test_unknown_evaluation_is_a_structured_404(client):
    r = client.get("/api/evaluations/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_synchronous_optimization_improves_and_validates_on_holdout(study):
    assert study["status"] == "completed" and study["n_trials"] == 8
    assert study["stop_reason"] == "max_trials"
    assert study["best_score"] > study["baseline_score"]
    assert study["holdout_improvement"] is not None
    assert study["simulated"] is True and "SIMULATED" in study["notice"]
    assert study["winner_config"] and study["winner_config"] != study["baseline_config"]


def test_optimization_start_rejects_unbounded_or_invalid_requests(client):
    r = client.post("/api/optimization/start", json={**START, "max_trials": 0})
    assert r.status_code == 422
    r = client.post("/api/optimization/start", json={**START, "algorithm": "magic"})
    assert r.status_code == 422
    r = client.post("/api/optimization/start", json={**START, "max_trials": 100000})
    assert r.status_code == 422  # demo endpoint is capped
    r = client.post("/api/optimization/start",
                    json={**START, "search_space": {"parameters": {"warp_drive": None}}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_get_study_trials_with_pagination_sorting_and_filtering(client, study):
    sid = study["study_id"]
    s = client.get(f"/api/optimization/{sid}")
    assert s.status_code == 200 and s.json()["status"] == "completed"
    r = client.get(f"/api/optimization/{sid}/trials", params={"limit": 3, "offset": 2})
    body = r.json()
    assert body["total"] == 8 and len(body["items"]) == 3
    assert [t["number"] for t in body["items"]] == [2, 3, 4]
    r = client.get(f"/api/optimization/{sid}/trials", params={"sort": "score", "order": "desc"})
    scores = [t["score"] for t in r.json()["items"]]
    assert scores == sorted(scores, reverse=True)
    r = client.get(f"/api/optimization/{sid}/trials", params={"state": "failed"})
    assert r.json()["total"] == 0
    assert client.get(f"/api/optimization/{sid}/trials", params={"sort": "bogus"}).status_code == 400


def test_best_trials_are_feasible_and_ranked(client, study):
    r = client.get(f"/api/optimization/{study['study_id']}/best-trials", params={"n": 3})
    items = r.json()["items"]
    assert 1 <= len(items) <= 3
    assert all(t["feasible"] for t in items)
    assert [t["score"] for t in items] == sorted((t["score"] for t in items), reverse=True)


def test_pareto_frontier_for_a_multi_objective_study(client):
    r = client.post("/api/optimization/start", json={
        **START, "algorithm": "nsga2", "max_trials": 18, "mode": None,
        "objectives": {"objectives": [
            {"metric": "answer_correctness", "direction": "maximize", "lower": 0, "upper": 1},
            {"metric": "cost_per_query", "direction": "minimize", "lower": 0, "upper": 0.01}]}})
    assert r.status_code == 200, r.text
    sid = r.json()["study_id"]
    f = client.get(f"/api/optimization/{sid}/pareto-frontier")
    assert f.status_code == 200
    body = f.json()
    assert body["metrics"] == ["answer_correctness", "cost_per_query"]
    assert len(body["items"]) >= 2
    assert body["strategy"] == "pareto"


def test_comparison_endpoint_returns_diff_deltas_and_intervals(client, study):
    r = client.get(f"/api/optimization/{study['study_id']}/comparison")
    assert r.status_code == 200
    body = r.json()
    assert body["config_diff"]
    m = body["metrics"]["answer_correctness"]
    assert {"baseline", "candidate", "delta", "ci_low", "ci_high", "n_pairs",
            "significant"} <= set(m)
    assert m["n_pairs"] > 10
    assert body["regressions"]["summary"]
    assert body["partition"] == "holdout"


def test_report_endpoint(client, study):
    r = client.get(f"/api/reports/{study['study_id']}")
    assert r.status_code == 200
    body = r.json()
    assert body["simulated"] is True and body["limitations"] and body["holdout"]


def test_export_requires_approval_then_returns_config_without_applying_it(client, study):
    sid = study["study_id"]
    r = client.post(f"/api/optimization/{sid}/export", json={"format": "json", "approved_by": ""})
    assert r.status_code == 403 and r.json()["error"]["code"] == "export_refused"
    r = client.post(f"/api/optimization/{sid}/export", json={"format": "yaml", "approved_by": "ira"})
    assert r.status_code == 200
    body = r.json()
    assert "top_k" in body["content"] and body["approved_by"] == "ira"
    assert "not applied" in body["notice"].lower()
    assert client.post(f"/api/optimization/{sid}/export",
                       json={"format": "xml", "approved_by": "ira"}).status_code == 422


def test_unknown_study_is_404(client):
    for path in ("", "/trials", "/best-trials", "/pareto-frontier", "/comparison"):
        r = client.get(f"/api/optimization/missing{path}")
        assert r.status_code == 404, path


def test_api_key_auth_when_configured(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{(tmp_path / 'a.db').as_posix()}",
                              data_dir=str(tmp_path), world_seed=7, api_key="s3cret"))
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200  # health stays open for orchestrators
        assert c.get("/api/evaluations").status_code == 401
        assert c.get("/api/evaluations", headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get("/api/evaluations", headers={"X-API-Key": "s3cret"}).status_code == 200


def test_state_survives_app_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'r.db').as_posix()}"
    s = Settings(database_url=url, data_dir=str(tmp_path), world_seed=7)
    with TestClient(create_app(s)) as c1:
        sid = c1.post("/api/optimization/start", json={**START, "max_trials": 4}).json()["study_id"]
    with TestClient(create_app(s)) as c2:  # new process, same database
        assert c2.get(f"/api/optimization/{sid}").json()["status"] == "completed"
        assert c2.get(f"/api/optimization/{sid}/trials").json()["total"] == 4
