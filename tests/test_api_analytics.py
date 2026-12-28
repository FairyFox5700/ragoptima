"""Phase 7 REST: analytics, recommendations, comparisons, reports, prompt optimizers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ragoptima.api.app import Settings, create_app

START = {"name": "analytics-api", "algorithm": "tpe", "mode": "balanced", "max_trials": 14,
         "seed": 4, "search_space": "demo"}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    d = tmp_path_factory.mktemp("api_analytics")
    app = create_app(Settings(database_url=f"sqlite:///{(d / 'a.db').as_posix()}",
                              data_dir=str(d), world_seed=7))
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def sid(client):
    r = client.post("/api/optimization/start", json=START)
    assert r.status_code == 200, r.text
    return r.json()["study_id"]


ENDPOINTS = {
    "parameter-importance": "importance", "sensitivity": "sensitivity",
    "correlations": "correlations", "interactions": "interactions", "tradeoffs": "tradeoffs",
    "recommendations": "recommendations"}


@pytest.mark.parametrize("path,kind", ENDPOINTS.items())
def test_analysis_endpoints_return_stored_labelled_results(client, sid, path, kind):
    r = client.get(f"/api/optimization/{sid}/{path}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == kind and body["study_id"] == sid and body["analysis_id"]
    assert body["result"]["meta"]["data_scope"] == "train-partition trials only"
    again = client.get(f"/api/optimization/{sid}/{path}").json()
    assert again["cached"] is True and again["analysis_id"] == body["analysis_id"]
    fetched = client.get(f"/api/analyses/{body['analysis_id']}")
    assert fetched.status_code == 200 and fetched.json()["result"] == body["result"]


def test_importance_endpoint_options_and_validation(client, sid):
    base = f"/api/optimization/{sid}/parameter-importance"
    r = client.get(base, params={"target": "cost_per_query", "min_samples": 10, "seed": 3})
    assert r.status_code == 200
    assert r.json()["result"]["target"] == "cost_per_query"
    assert r.json()["params"] == {"target": "cost_per_query", "min_samples": 10, "seed": 3}
    bad = client.get(base, params={"target": "nope"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_request"
    assert client.get(base, params={"min_samples": 1}).status_code == 422
    assert client.get(base, params={"seed": -1}).status_code == 422
    fresh = client.get(base, params={"refresh": "true"})
    assert fresh.status_code == 200 and fresh.json()["cached"] is False


def test_recommendation_endpoint_links_every_item_to_real_trials(client, sid):
    body = client.get(f"/api/optimization/{sid}/recommendations").json()["result"]
    trials = client.get(f"/api/optimization/{sid}/trials", params={"limit": 500}).json()["items"]
    numbers = {t["number"] for t in trials}
    assert body["recommendations"] and body["uses_holdout"] is False and body["disclaimer"]
    for rec in body["recommendations"]:
        assert rec["evidence"]["supporting_trial_ids"]
        assert set(rec["evidence"]["supporting_trial_ids"]) <= numbers
        assert rec["causal_claim"] is False


def test_analyses_listing_and_unknown_ids(client, sid):
    client.get(f"/api/optimization/{sid}/sensitivity")
    r = client.get(f"/api/optimization/{sid}/analyses")
    assert r.status_code == 200 and r.json()["total"] >= 1
    only = client.get(f"/api/optimization/{sid}/analyses", params={"kind": "sensitivity"}).json()
    assert only["total"] >= 1 and all(i["kind"] == "sensitivity" for i in only["items"])
    assert client.get("/api/analyses/nope").status_code == 404
    for path in list(ENDPOINTS) + ["analyses"]:
        r = client.get(f"/api/optimization/missing/{path}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", path


def test_analytics_do_not_run_new_evaluations_or_touch_the_holdout(client, sid):
    before = client.get("/api/evaluations", params={"study_id": sid}).json()["total"]
    for path in ENDPOINTS:
        client.get(f"/api/optimization/{sid}/{path}", params={"seed": 8})
    after = client.get("/api/evaluations", params={"study_id": sid}).json()["total"]
    assert after == before  # analytics only read persisted trials


def test_analytics_report_post_then_get(client, sid):
    assert client.get(f"/api/reports/{sid}/analytics").status_code == 404
    n_evals = client.get("/api/evaluations", params={"study_id": sid}).json()["total"]
    r = client.post(f"/api/reports/{sid}/analytics")
    assert r.status_code == 200
    assert client.get("/api/evaluations", params={"study_id": sid}).json()["total"] == n_evals
    body = r.json()
    assert set(body["result"]["analytics"]) == {
        "importance", "sensitivity", "correlations", "interactions", "tradeoffs",
        "recommendations"}
    assert body["result"]["study_report"]["study_id"] == sid
    assert body["result"]["data_scopes"]["analytics"] == "train-partition trials only"
    got = client.get(f"/api/reports/{sid}/analytics")
    assert got.status_code == 200 and got.json()["analysis_id"] == body["analysis_id"]
    assert client.post("/api/reports/missing/analytics").status_code == 404


def test_comparison_lifecycle(client, sid):
    evals = {e["kind"]: e for e in client.get("/api/evaluations",
                                              params={"study_id": sid}).json()["items"]}
    req = {"baseline_evaluation_id": evals["baseline_validation"]["id"],
           "candidate_evaluation_id": evals["validation"]["id"], "seed": 2, "by_category": True}
    r = client.post("/api/comparisons", json=req)
    assert r.status_code == 200, r.text
    body = r.json()
    m = body["metrics"]["answer_correctness"]
    assert {"delta", "ci_low", "ci_high", "p_value", "p_adjusted", "significant_adjusted",
            "effect_size", "outcome"} <= set(m)
    assert body["regression"]["config"]["rules"] and body["config_diff"] is not None
    assert body["caveats"] and body["partition"] == "validation"
    cid = body["comparison_id"]
    assert client.post("/api/comparisons", json=req).json()["cached"] is True
    assert client.get(f"/api/comparisons/{cid}").json()["summary"] == body["summary"]
    listing = client.get("/api/comparisons", params={"study_id": sid}).json()
    assert cid in [c["comparison_id"] for c in listing["items"]]
    assert client.get("/api/comparisons/nope").status_code == 404


def test_comparison_errors_are_structured(client, sid):
    evals = {e["kind"]: e for e in client.get("/api/evaluations",
                                              params={"study_id": sid}).json()["items"]}
    same = {"baseline_evaluation_id": evals["validation"]["id"],
            "candidate_evaluation_id": evals["validation"]["id"]}
    r = client.post("/api/comparisons", json=same)
    assert r.status_code == 400 and "same evaluation" in r.json()["error"]["message"]
    cross = {"baseline_evaluation_id": evals["baseline"]["id"],
             "candidate_evaluation_id": evals["holdout"]["id"]}
    assert client.post("/api/comparisons", json=cross).status_code == 400
    missing = {"baseline_evaluation_id": "x", "candidate_evaluation_id": evals["holdout"]["id"]}
    assert client.post("/api/comparisons", json=missing).status_code == 404
    assert client.post("/api/comparisons", json={**same, "confidence": 2}).status_code == 422
    assert client.post("/api/comparisons", json={**same, "bogus": 1}).status_code == 422


def test_custom_regression_rules_via_the_api(client, sid):
    evals = {e["kind"]: e for e in client.get("/api/evaluations",
                                              params={"study_id": sid}).json()["items"]}
    rules = {"rules": [{"metric": "answer_correctness", "direction": "higher_is_better",
                        "max_abs_change": 0.0, "severity": "warning"}], "min_samples": 5}
    r = client.post("/api/comparisons", json={
        "baseline_evaluation_id": evals["baseline_validation"]["id"],
        "candidate_evaluation_id": evals["validation"]["id"], "seed": 11,
        "regression_config": rules})
    assert r.status_code == 200
    assert [x["metric"] for x in r.json()["regression"]["config"]["rules"]] == ["answer_correctness"]
    bad = client.post("/api/comparisons", json={
        "baseline_evaluation_id": "a", "candidate_evaluation_id": "b",
        "regression_config": {"rules": [{"metric": "x", "direction": "higher_is_better"}]}})
    assert bad.status_code == 422  # a rule without a tolerance or limit is meaningless


def test_prompt_optimizer_listing_and_selection(client):
    listing = client.get("/api/prompt-optimizers").json()
    names = {o["name"]: o for o in listing["items"]}
    assert names["versioned_selector"]["available"] is True
    assert names["dspy"]["requires_extra"] == "dspy"
    if not names["dspy"]["available"]:
        r = client.post("/api/prompt-optimizers/select",
                        json={"candidates": ["v1", "v2"], "optimizer": "dspy"})
        assert r.status_code == 501 and r.json()["error"]["code"] == "optimizer_unavailable"
    ok = client.post("/api/prompt-optimizers/select", json={"candidates": ["v1", "v2", "v3"]})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["selected_candidate_id"] in {"v1", "v2", "v3"} and body["selected_on"] == "validation"
    assert {e["partition"] for e in body["evaluations"]} <= {"train", "validation"}
    assert "SIMULATED" in body["notice"]
    assert client.post("/api/prompt-optimizers/select",
                       json={"candidates": ["v9"]}).status_code == 400
    assert client.post("/api/prompt-optimizers/select",
                       json={"candidates": ["v1"], "optimizer": "magic"}).status_code == 400
    assert client.post("/api/prompt-optimizers/select", json={"candidates": []}).status_code == 422


def test_auth_is_enforced_on_every_new_endpoint(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{(tmp_path / 'k.db').as_posix()}",
                              data_dir=str(tmp_path), world_seed=7, api_key="s3cret"))
    with TestClient(app) as c:
        gets = ["/api/optimization/x/parameter-importance", "/api/optimization/x/sensitivity",
                "/api/optimization/x/correlations", "/api/optimization/x/interactions",
                "/api/optimization/x/tradeoffs", "/api/optimization/x/recommendations",
                "/api/optimization/x/analyses", "/api/analyses/x", "/api/reports/x/analytics",
                "/api/comparisons", "/api/comparisons/x", "/api/prompt-optimizers"]
        for path in gets:
            assert c.get(path).status_code == 401, path
        assert c.post("/api/comparisons", json={}).status_code == 401
        assert c.post("/api/reports/x/analytics").status_code == 401
        assert c.post("/api/prompt-optimizers/select", json={}).status_code == 401
        assert c.get("/api/prompt-optimizers", headers={"X-API-Key": "s3cret"}).status_code == 200


def test_new_trial_states_are_accepted_by_the_trials_filter(client, sid):
    r = client.get(f"/api/optimization/{sid}/trials", params={"state": "partial"})
    assert r.status_code == 200 and r.json()["total"] == 0
