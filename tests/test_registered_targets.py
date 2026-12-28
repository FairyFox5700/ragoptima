"""Optimization studies and background jobs against REGISTERED catalog records.

A real local HTTP server plays the customer's black-box RAG application; everything between the
API and that server is the production path (secure connector adapter, egress policy, encrypted
connection settings for the credential, tenant-scoped catalog, train/validation/holdout
protocol). Each test builds its own tenant state, so tests stay independent.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from tests.support.fake_rag import SECRET, connector_spec, dataset_cases, start_server
from tests.support.stack import h, running_stack

QUERY = "/api/v1/query"


@pytest.fixture
def env(tmp_path):
    server = start_server()
    try:
        with running_stack(tmp_path) as st:
            yield SimpleNamespace(**vars(st), server=server)
    finally:
        server.stop()


def uid() -> str:
    return uuid.uuid4().hex[:8]


def setup_tenant(env, admin_key: str, *, report_tokens: bool = True, **spec_kw):
    """Connection settings + application + dataset + saved search space for one tenant."""
    c = env.c
    r = c.put("/api/connection-settings/rag-prod", headers=h(admin_key),
              json={"kind": "http", "config": {}, "secrets": {"api_key": SECRET}})
    assert r.status_code == 200, r.text
    spec = connector_spec(env.server.url, report_tokens=report_tokens, **spec_kw)
    app = c.post("/api/applications", headers=h(admin_key),
                 json={"name": f"rag-{uid()}", "type": "blackbox_http", "spec": spec})
    assert app.status_code == 201, app.text
    ds = c.post("/api/datasets", headers=h(admin_key),
                json={"name": f"ds-{uid()}", "cases": dataset_cases()})
    assert ds.status_code == 201, ds.text
    space = c.post("/api/search-spaces", headers=h(admin_key), json={
        "name": f"space-{uid()}", "application_id": app.json()["id"],
        "definition": {"parameters": {"top_k": {"minimum": 1, "maximum": 8}}}})
    assert space.status_code == 201, space.text
    return SimpleNamespace(app=app.json(), ds=ds.json(), space=space.json())


def ids(t) -> dict:
    return {"application_id": t.app["id"], "dataset_id": t.ds["id"],
            "search_space_id": t.space["id"]}


START = {"name": "reg-e2e", "algorithm": "random", "mode": "quality_first", "max_trials": 8,
         "seed": 5, "top_n_for_validation": 2}


def queries(server):
    return [r for r in server.requests if r.path == QUERY]


def partition_of_question(app, study_id) -> dict[str, str]:
    svc = app.state.service
    study = svc.repo.get_study(study_id)
    dv = svc.repo.get_dataset_version(study["dataset_key"])
    by_id = {c.id: c.question for c in dv.cases}
    return {by_id[cid]: part for part, cids in dv.partitions.items() for cid in cids}


# ----------------------------------------------------------------------------- end to end
def test_registered_blackbox_study_end_to_end_respects_the_partition_protocol(env):
    t = setup_tenant(env, env.keys.admin_a)
    env.server.requests.clear()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={**START, **ids(t)})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["simulated"] is False and "Live measurements" in res["notice"]
    assert res["selected_on"] == "validation" and res["holdout_improvement"] is not None
    assert res["winner_config"]["top_k"] > 1, "the optimizer found a better top_k than baseline"

    # 1. every wire request went through the connector with the DECRYPTED credential
    qs = queries(env.server)
    assert qs and all(q.headers["authorization"] == f"Bearer {SECRET}" for q in qs)
    # 2. train for optimizer feedback, validation for selection, holdout once at the end
    part = partition_of_question(env.app, res["study_id"])
    seq = [part[q.json["input"]["question"]] for q in qs]
    firsts = {p: seq.index(p) for p in ("train", "validation", "holdout")}
    lasts = {p: len(seq) - 1 - seq[::-1].index(p) for p in firsts}
    assert lasts["train"] < firsts["validation"] <= lasts["validation"] < firsts["holdout"]
    n_hold = seq.count("holdout")
    holdout_cases = {q.json["input"]["question"] for q in qs if
                     part[q.json["input"]["question"]] == "holdout"}
    assert n_hold == 2 * len(holdout_cases), "winner and baseline once each, nothing more"
    # 3. every stored trial was measured on train only
    trials = env.c.get(f"/api/optimization/{res['study_id']}/trials", headers=h(env.keys.op_a),
                       params={"limit": 200}).json()["items"]
    assert trials and {t_["partition"] for t_ in trials} == {"train"}
    # 4. the study records what it ran against, and never leaks the secret
    study = env.c.get(f"/api/optimization/{res['study_id']}", headers=h(env.keys.op_a)).json()
    resolved = study["spec"]["resolved"]
    assert resolved["application_id"] == t.app["id"] and resolved["dataset_id"] == t.ds["id"]
    assert resolved["search_space_id"] == t.space["id"] and resolved["dataset_version"] == 1
    assert "top_k" in resolved["capabilities"]["supported_parameters"]
    rep = env.c.get(f"/api/reports/{res['study_id']}", headers=h(env.keys.op_a))
    assert rep.status_code == 200 and rep.json()["simulated"] is False
    blob = json.dumps([study, rep.json(), trials])
    assert SECRET not in blob and "conn:rag-prod#api_key" not in json.dumps(res)
    # 5. analytics work with the application's own registry
    imp = env.c.get(f"/api/optimization/{res['study_id']}/parameter-importance",
                    headers=h(env.keys.op_a), params={"min_samples": 5})
    assert imp.status_code == 200, imp.text


def test_background_job_runs_against_registered_targets(env):
    t = setup_tenant(env, env.keys.admin_a)
    env.server.requests.clear()
    r = env.c.post("/api/jobs/optimization", headers={**h(env.keys.op_a), "Idempotency-Key": "k1"},
                   json={**START, "max_trials": 5, **ids(t)})
    assert r.status_code in (200, 202), r.text
    job = env.c.get(f"/api/jobs/{r.json()['id']}", headers=h(env.keys.op_a)).json()
    assert job["status"] == "succeeded", job
    assert job["result"]["simulated"] is False and job["study_id"]
    assert queries(env.server)
    # the stored job spec pins the versions it will use
    spec = env.app.state.platform.runtime.store.spec(job["id"])
    assert spec["target"] == {"application_id": t.app["id"], "dataset_id": t.ds["id"],
                              "dataset_version": 1, "search_space_id": t.space["id"],
                              "search_space_version": 1}
    study = env.c.get(f"/api/optimization/{job['study_id']}", headers=h(env.keys.op_a)).json()
    assert study["spec"]["resolved"]["application_id"] == t.app["id"]


def test_studies_listing_shows_registered_target_and_is_tenant_scoped(env):
    t = setup_tenant(env, env.keys.admin_a)
    sid = env.c.post("/api/optimization/start", headers=h(env.keys.op_a),
                     json={**START, "max_trials": 3, **ids(t)}).json()["study_id"]
    mine = env.c.get("/api/optimization", headers=h(env.keys.op_a)).json()
    item = next(i for i in mine["items"] if i["id"] == sid)
    assert item["application_id"] == t.app["id"] and item["dataset_id"] == t.ds["id"]
    other = env.c.get("/api/optimization", headers=h(env.keys.op_b)).json()
    assert sid not in {i["id"] for i in other["items"]}


# ----------------------------------------------------------------------------- refusals
def test_unsupported_parameter_is_refused_before_any_query_is_sent(env):
    t = setup_tenant(env, env.keys.admin_a)
    env.server.requests.clear()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "application_id": t.app["id"], "dataset_id": t.ds["id"],
        "search_space": {"parameters": {"top_k": {"minimum": 1, "maximum": 8},
                                        "temperature": {"minimum": 0.0, "maximum": 0.5}}}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    assert "temperature" in r.json()["error"]["message"]
    assert "not supported" in r.json()["error"]["message"]
    assert queries(env.server) == [], "nothing may be paid for an unsupported search space"
    jr = env.c.post("/api/jobs/optimization", headers=h(env.keys.op_a), json={
        **START, "application_id": t.app["id"], "dataset_id": t.ds["id"],
        "search_space": {"parameters": {"temperature": {"minimum": 0.0, "maximum": 0.5}}}})
    job = env.c.get(f"/api/jobs/{jr.json()['id']}", headers=h(env.keys.op_a)).json()
    assert job["status"] == "failed" and "temperature" in job["error"]  # permanent, not retried
    assert job["attempt"] == 1 and queries(env.server) == []


def test_reindex_parameter_is_allowed_but_the_limitation_is_recorded(env):
    t = setup_tenant(env, env.keys.admin_a)
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "max_trials": 3, "application_id": t.app["id"], "dataset_id": t.ds["id"],
        "search_space": {"parameters": {"top_k": {"minimum": 1, "maximum": 6},
                                        "chunk_size": {"minimum": 300, "maximum": 900}}}})
    assert r.status_code == 200, r.text
    study = env.c.get(f"/api/optimization/{r.json()['study_id']}", headers=h(env.keys.op_a)).json()
    warnings = " ".join(study["spec"]["resolved"]["warnings"])
    assert "re-index" in warnings or "index" in warnings


def test_saved_space_of_another_application_is_refused(env):
    t = setup_tenant(env, env.keys.admin_a)
    other = env.c.post("/api/applications", headers=h(env.keys.admin_a), json={
        "name": f"rag2-{uid()}", "type": "blackbox_http",
        "spec": connector_spec(env.server.url)}).json()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "application_id": other["id"], "dataset_id": t.ds["id"],
        "search_space_id": t.space["id"]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "search_space_application_mismatch"


def test_inline_space_and_saved_space_together_is_a_400(env):
    t = setup_tenant(env, env.keys.admin_a)
    body = {**START, **ids(t), "search_space": {"parameters": {"top_k": None}}}
    assert env.c.post("/api/optimization/start", headers=h(env.keys.op_a),
                      json=body).status_code == 400
    assert env.c.post("/api/jobs/optimization", headers=h(env.keys.op_a),
                      json=body).status_code == 400


def test_versions_need_their_ids(env):
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a),
                   json={**START, "dataset_version": 2})
    assert r.status_code == 400 and "dataset_version needs dataset_id" in r.text


def test_dataset_without_a_validation_partition_is_refused(env):
    t = setup_tenant(env, env.keys.admin_a)
    cases = [{**c, "partition": "train" if i % 5 else "holdout"}
             for i, c in enumerate(dataset_cases())]
    ds = env.c.post("/api/datasets", headers=h(env.keys.admin_a), json={
        "name": f"nov-{uid()}", "cases": cases, "partitioning": "from_data"})
    assert ds.status_code == 201, ds.text
    env.server.requests.clear()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "application_id": t.app["id"], "dataset_id": ds.json()["id"],
        "search_space_id": t.space["id"]})
    assert r.status_code == 400 and "validation" in r.json()["error"]["message"]
    assert queries(env.server) == []


def test_cost_budget_alone_is_refused_when_the_app_reports_no_token_usage(env):
    t = setup_tenant(env, env.keys.admin_a, report_tokens=False)
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "max_trials": None, "max_cost": 1.0, **ids(t)})
    assert r.status_code == 400 and "max_cost cannot be enforced" in r.json()["error"]["message"]
    ok = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "max_trials": 3, "max_cost": 1.0, **ids(t)})
    assert ok.status_code == 200  # another hard limit exists: allowed (cost stays undefined)


def test_unreachable_application_is_a_502_not_a_crash(env):
    t = setup_tenant(env, env.keys.admin_a)
    env.server.stop()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={**START, **ids(t)})
    assert r.status_code == 502 and r.json()["error"]["code"] == "application_unreachable"
    assert "health check failed" in r.json()["error"]["message"]


def test_application_without_health_endpoint_that_cannot_answer_fails_the_study_early(env):
    """No health endpoint -> reachability is only proven by the baseline; a baseline that fails
    must stop the study before any trial is run (and say so honestly)."""
    c, A = env.c, h(env.keys.admin_a)
    env.c.put("/api/connection-settings/rag-prod", headers=A,
              json={"kind": "http", "secrets": {"api_key": "wrong-key"}})  # server answers 401
    app = c.post("/api/applications", headers=A, json={
        "name": f"nohealth-{uid()}", "type": "blackbox_http",
        "spec": connector_spec(env.server.url, health=False)}).json()
    ds = c.post("/api/datasets", headers=A,
                json={"name": f"ds-{uid()}", "cases": dataset_cases()}).json()
    space = c.post("/api/search-spaces", headers=A, json={
        "name": f"sp-{uid()}", "application_id": app["id"],
        "definition": {"parameters": {"top_k": {"minimum": 1, "maximum": 5}}}}).json()
    env.server.requests.clear()
    r = c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        **START, "application_id": app["id"], "dataset_id": ds["id"],
        "search_space_id": space["id"]})
    assert r.status_code == 502 and "baseline evaluation failed" in r.json()["error"]["message"]
    studies = c.get("/api/optimization", headers=h(env.keys.op_a)).json()["items"]
    assert studies[0]["status"] == "failed" and studies[0]["n_trials"] == 0


# ----------------------------------------------------------------------------- tenancy
@pytest.mark.parametrize("field", ["application_id", "dataset_id", "search_space_id"])
def test_another_tenants_records_cannot_be_used_as_a_target(env, field):
    t = setup_tenant(env, env.keys.admin_a)
    mine = setup_tenant(env, env.keys.admin_b)
    body = {**START, **ids(mine), field: ids(t)[field]}
    env.server.requests.clear()
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_b), json=body)
    assert r.status_code == 404, r.text
    jr = env.c.post("/api/jobs/optimization", headers=h(env.keys.op_b), json=body)
    assert jr.status_code == 404, jr.text
    assert queries(env.server) == []


def test_demo_defaults_are_unchanged_and_record_no_target(env):
    r = env.c.post("/api/optimization/start", headers=h(env.keys.op_a),
                   json={"name": "demo", "algorithm": "random", "max_trials": 3, "seed": 1})
    assert r.status_code == 200 and r.json()["simulated"] is True
    study = env.c.get(f"/api/optimization/{r.json()['study_id']}", headers=h(env.keys.op_a)).json()
    assert study["spec"]["target"] is None and study["spec"]["resolved"] is None
    # naming the built-in records explicitly is the same thing, still simulated
    r2 = env.c.post("/api/optimization/start", headers=h(env.keys.op_a), json={
        "name": "demo2", "algorithm": "random", "max_trials": 3, "seed": 1,
        "application_id": "demo", "dataset_id": "demo", "search_space_id":
        next(s["id"] for s in env.c.get("/api/search-spaces", headers=h(env.keys.op_a)).json()
             ["items"] if s["name"] == "demo-legal-rag")})
    assert r2.status_code == 200, r2.text
    assert r2.json()["simulated"] is True


# ----------------------------------------------------------------------------- worker process
def test_worker_process_resolves_targets_from_settings_and_database_alone(tmp_path):
    """A Celery worker has no API app and no overrides: its egress policy comes from
    ``RAGOPTIMA_EGRESS_*``, its credential from the encrypted store, its tenancy from the job."""
    from cryptography.fernet import Fernet

    from ragoptima.api.platform import JobRequest
    from ragoptima.optimization.search_space import SearchSpace
    from ragoptima.orchestration.manager import Actor
    from ragoptima.orchestration.runtime import build_runtime
    from ragoptima.settings import PlatformSettings
    from ragoptima.targets import TargetSelection

    server = start_server()
    key = Fernet.generate_key().decode()
    egress = {"egress_allow_private_networks": True, "egress_allow_insecure_http": True}
    try:
        with running_stack(tmp_path, platform={"encryption_keys": key, **egress}) as st:
            env = SimpleNamespace(**vars(st), server=server)
            t = setup_tenant(env, env.keys.admin_a)
            ps = PlatformSettings(execution_backend="inline", encryption_keys=key,
                                  job_retry_backoff_seconds=0, **egress)
            worker = build_runtime(ps, db=st.app.state.service.repo.db, data_dir=tmp_path)
            sel = TargetSelection(**ids(t), dataset_version=1, search_space_version=1)
            spec = JobRequest(**{**START, "max_trials": 4}, **ids(t)).to_spec(
                sel, SearchSpace.model_validate(t.space["definition"]))
            env.server.requests.clear()
            job, _ = worker.manager.submit(Actor(id="w", tenant_id="acme"), spec, None)
            done = worker.store.get(job["id"])
            assert done["status"] == "succeeded", done
            assert done["result"]["simulated"] is False and queries(env.server)
            # the same job for another tenant: the ids simply do not exist there (permanent)
            env.server.requests.clear()
            spec_b = JobRequest(**START, **ids(t)).to_spec(
                sel, SearchSpace.model_validate(t.space["definition"]))
            job_b, _ = worker.manager.submit(Actor(id="w", tenant_id="globex"), spec_b, None)
            failed = worker.store.get(job_b["id"])
            assert failed["status"] == "failed" and failed["attempt"] == 1, failed
            assert "not found" in failed["error"] and queries(env.server) == []
    finally:
        server.stop()
