"""Phase 5/9 HTTP surface: jobs API, auth/RBAC, tenant isolation, audit, connection settings,
API keys, rate limiting, health/readiness, telemetry - through the real FastAPI app with a
scriptable fake optimization service (so the suite stays fast)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text

from ragoptima.api.app import Settings, create_app
from ragoptima.api.platform import Platform
from ragoptima.observability.telemetry import Telemetry
from ragoptima.orchestration.backends import run_to_completion
from ragoptima.settings import PlatformSettings
from tests.fakes import FakeService, FakeWorld

JOB = {"name": "api-job", "algorithm": "random", "max_trials": 5, "seed": 1}


class ToggleBackend:
    """Runs jobs inline, or holds them 'in the broker' so queued-state APIs can be tested."""

    name = "toggle"

    def __init__(self, get_executor):
        self.get_executor, self.hold, self.dispatched = get_executor, False, []

    def dispatch(self, job_id, countdown=0.0):
        self.dispatched.append(job_id)
        if not self.hold:
            run_to_completion(self.get_executor(), job_id, sleep=lambda s: None)

    def shutdown(self):
        return None


def headers(key):
    return {"X-API-Key": key}


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    d = tmp_path_factory.mktemp("platform-api")
    world = FakeWorld()
    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    ps = PlatformSettings(
        auth_mode="api_key", bootstrap_admin_key="boot-key", key_hash_secret="test-pepper",
        encryption_keys=Fernet.generate_key().decode(), otel_enabled=True,
        job_retry_backoff_seconds=0, rate_limit_per_minute=100000, rate_limit_burst=100000,
        max_concurrent_jobs=4, max_concurrent_jobs_per_tenant=4)
    telemetry = Telemetry.configure(ps, span_exporters=[spans], metric_readers=[reader])
    holder: dict[str, Platform] = {}
    backend = ToggleBackend(lambda: holder["pf"].runtime.executor)
    pf = Platform(ps, service_factory=lambda: FakeService(world), backend=backend,
                  telemetry=telemetry)
    holder["pf"] = pf
    app = create_app(Settings(database_url=f"sqlite:///{(d / 'api.db').as_posix()}",
                              data_dir=str(d), world_seed=7, platform=ps), platform=pf)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, pf=pf, world=world, spans=spans, reader=reader,
                              backend=backend, app=app)


def mint(stack, role, tenant):
    r = stack.client.post("/api/admin/api-keys", headers=headers("boot-key"),
                          json={"name": f"{role}-{tenant}", "role": role, "tenant_id": tenant})
    assert r.status_code == 201, r.text
    return r.json()["api_key"]


@pytest.fixture(scope="module")
def keys(stack):
    return SimpleNamespace(
        admin_a=mint(stack, "admin", "acme"), op_a=mint(stack, "operator", "acme"),
        viewer_a=mint(stack, "viewer", "acme"), approver_a=mint(stack, "approver", "acme"),
        op_b=mint(stack, "operator", "globex"), admin_b=mint(stack, "admin", "globex"))


# ------------------------------------------------------------------ health
def test_liveness_and_readiness_are_public_and_report_checks(stack):
    assert stack.client.get("/health/live").json()["status"] == "alive"
    r = stack.client.get("/health/ready")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ready"
    assert body["checks"]["database"] == "ok" and body["checks"]["execution_backend"] == "inline"
    assert stack.client.get("/health").status_code == 200       # legacy endpoint, still public


def test_readiness_returns_503_when_the_database_is_down(stack, monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(stack.pf.runtime.db, "session", boom)
    r = stack.client.get("/health/ready")
    assert r.status_code == 503 and r.json()["status"] == "not_ready"
    assert r.json()["checks"]["database"].startswith("error")
    assert stack.client.get("/health/live").status_code == 200   # liveness unaffected


def test_readiness_flags_an_unmigrated_database_that_alembic_should_manage(stack):
    from sqlalchemy import create_engine

    from ragoptima.persistence import migrate

    # real alembic state on the test database: milestone-1 style, unmanaged -> still ready on sqlite
    ok, checks = stack.pf.readiness()
    assert ok and checks["schema"].startswith("unmanaged")
    migrate.stamp(stack.pf._db_url, "0001")                      # behind head
    try:
        ok, checks = stack.pf.readiness()
        assert not ok and "behind" in checks["schema"]
    finally:
        eng = create_engine(stack.pf._db_url)
        with eng.begin() as c:
            c.execute(text("DROP TABLE alembic_version"))
        eng.dispose()


# ------------------------------------------------------------------ authn / authz
def test_requests_without_valid_key_get_401_in_the_standard_error_shape(stack):
    for h in ({}, headers("nope")):
        r = stack.client.get("/api/jobs", headers=h)
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    assert stack.client.get("/api/configurations/parameters").status_code == 401


def test_roles_enforce_least_privilege_on_jobs_export_audit_and_admin(stack, keys):
    c = stack.client
    assert c.get("/api/jobs", headers=headers(keys.viewer_a)).status_code == 200
    r = c.post("/api/jobs/optimization", json=JOB, headers=headers(keys.viewer_a))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert c.post("/api/jobs/optimization", json=JOB, headers=headers(keys.op_a)).status_code in (200, 202)
    assert c.get("/api/audit/events", headers=headers(keys.op_a)).status_code == 403
    assert c.post("/api/admin/api-keys", json={"name": "x"}, headers=headers(keys.op_a)).status_code == 403
    # approver may export (the handler then answers on the merits, not 403)
    r = c.post("/api/optimization/nope/export", json={"format": "json", "approved_by": "me"},
               headers=headers(keys.approver_a))
    assert r.status_code == 404
    r = c.post("/api/optimization/nope/export", json={"format": "json", "approved_by": "me"},
               headers=headers(keys.op_a))
    assert r.status_code == 403


def test_bearer_token_is_accepted_like_x_api_key(stack, keys):
    r = stack.client.get("/api/jobs", headers={"Authorization": f"Bearer {keys.viewer_a}"})
    assert r.status_code == 200


# ------------------------------------------------------------------ jobs API
def test_job_lifecycle_via_api_with_status_progress_and_links(stack, keys):
    r = stack.client.post("/api/jobs/optimization", json=JOB, headers=headers(keys.op_a))
    job = r.json()
    assert r.status_code == 200 and job["status"] == "succeeded"       # inline backend finished it
    assert job["links"]["trials"].endswith("/trials") and job["study_id"]
    got = stack.client.get(f"/api/jobs/{job['id']}", headers=headers(keys.viewer_a)).json()
    assert got["progress"]["last_trial"] == 4 and got["result"]["n_trials"] == 5
    assert "lease_owner" not in got
    listing = stack.client.get("/api/jobs?status=succeeded&limit=1", headers=headers(keys.viewer_a)).json()
    assert listing["limit"] == 1 and listing["total"] >= 1 and len(listing["items"]) == 1


def test_idempotency_key_header_deduplicates_and_conflicts_are_409(stack, keys):
    h = {**headers(keys.op_a), "Idempotency-Key": "client-key-1"}
    first = stack.client.post("/api/jobs/optimization", json=JOB, headers=h)
    second = stack.client.post("/api/jobs/optimization", json=JOB, headers=h)
    assert first.json()["id"] == second.json()["id"] and second.json()["created"] is False
    assert second.status_code == 200
    clash = stack.client.post("/api/jobs/optimization", json={**JOB, "seed": 99}, headers=h)
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "idempotency_conflict"
    ran = [s for s, n in stack.world.trial_log if n == 0]
    assert len(set(ran)) == len(ran)                                   # no duplicate execution


def test_invalid_job_requests_are_rejected_with_400_or_422(stack, keys):
    h = headers(keys.op_a)
    assert stack.client.post("/api/jobs/optimization", json={**JOB, "max_trials": 0}, headers=h).status_code == 422
    assert stack.client.post("/api/jobs/optimization", json={**JOB, "bogus": 1}, headers=h).status_code == 422
    bad_space = {**JOB, "search_space": {"parameters": {"nope": None}}}
    r = stack.client.post("/api/jobs/optimization", json=bad_space, headers=h)
    assert r.status_code == 400 and "invalid search space" in r.json()["error"]["message"]


def test_pause_resume_cancel_endpoints_on_a_queued_job(stack, keys):
    stack.backend.hold = True
    try:
        h = headers(keys.op_a)
        job = stack.client.post("/api/jobs/optimization", json={**JOB, "seed": 5}, headers=h).json()
        assert job["status"] == "queued"
        assert stack.client.post(f"/api/jobs/{job['id']}/pause", headers=h).json()["status"] == "paused"
        assert stack.client.post(f"/api/jobs/{job['id']}/resume", headers=h).json()["status"] == "queued"
        assert stack.client.post(f"/api/jobs/{job['id']}/cancel", headers=h).json()["status"] == "cancelled"
        r = stack.client.post(f"/api/jobs/{job['id']}/resume", headers=h)
        assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
        assert stack.client.post(f"/api/jobs/{job['id']}/pause",
                                 headers=headers(keys.viewer_a)).status_code == 403
    finally:
        stack.backend.hold = False


def test_grid_pause_is_refused_with_409(stack, keys):
    stack.backend.hold = True
    try:
        h = headers(keys.op_a)
        job = stack.client.post("/api/jobs/optimization", json={**JOB, "algorithm": "grid", "seed": 6},
                                headers=h).json()
        r = stack.client.post(f"/api/jobs/{job['id']}/pause", headers=h)
        assert r.status_code == 409 and "grid" in r.json()["error"]["message"]
    finally:
        stack.backend.hold = False


def test_queue_limit_returns_429(stack, keys):
    stack.pf.settings.max_queued_jobs_per_tenant = 2
    stack.backend.hold = True
    try:
        h = headers(keys.op_b)
        codes = [stack.client.post("/api/jobs/optimization", json={**JOB, "seed": 100 + i},
                                   headers=h).status_code for i in range(4)]
        assert codes[:2] == [202, 202] and codes[2:] == [429, 429]
    finally:
        stack.backend.hold = False
        stack.pf.settings.max_queued_jobs_per_tenant = 20


# ------------------------------------------------------------------ tenant isolation
def test_tenants_cannot_see_or_control_each_others_jobs(stack, keys):
    job = stack.client.post("/api/jobs/optimization", json={**JOB, "seed": 7},
                            headers=headers(keys.op_a)).json()
    h_b = headers(keys.admin_b)
    for method, path in (("get", f"/api/jobs/{job['id']}"), ("post", f"/api/jobs/{job['id']}/cancel")):
        r = getattr(stack.client, method)(path, headers=h_b)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    ids_b = {j["id"] for j in stack.client.get("/api/jobs?limit=200", headers=h_b).json()["items"]}
    assert job["id"] not in ids_b
    # the study created by the job is owned by tenant A as well
    sid = job["study_id"]
    assert stack.client.get(f"/api/optimization/{sid}/trials", headers=h_b).status_code == 404
    assert stack.client.get(f"/api/reports/{sid}", headers=h_b).status_code == 404
    assert stack.client.get("/api/evaluations", params={"study_id": sid}, headers=h_b).status_code == 404


def test_legacy_synchronous_evaluations_are_tenant_scoped(stack, keys):
    r = stack.client.post("/api/evaluations/baseline", headers=headers(keys.op_a))
    assert r.status_code == 200, r.text
    eid = r.json()["id"]
    assert stack.client.get(f"/api/evaluations/{eid}", headers=headers(keys.viewer_a)).status_code == 200
    assert stack.client.get(f"/api/evaluations/{eid}", headers=headers(keys.admin_b)).status_code == 404
    ids_b = {e["id"] for e in stack.client.get("/api/evaluations", headers=headers(keys.admin_b)).json()["items"]}
    ids_a = {e["id"] for e in stack.client.get("/api/evaluations", headers=headers(keys.viewer_a)).json()["items"]}
    assert eid in ids_a and eid not in ids_b
    # platform admin (bootstrap key) sees across tenants
    ids_all = {e["id"] for e in stack.client.get("/api/evaluations", headers=headers("boot-key")).json()["items"]}
    assert eid in ids_all


def test_admin_of_one_tenant_cannot_mint_keys_for_or_list_another(stack, keys):
    r = stack.client.post("/api/admin/api-keys", headers=headers(keys.admin_a),
                          json={"name": "sneaky", "role": "admin", "tenant_id": "globex"})
    assert r.status_code == 403
    names = {k["name"] for k in stack.client.get("/api/admin/api-keys", headers=headers(keys.admin_a)).json()["items"]}
    assert "operator-globex" not in names and "operator-acme" in names


# ------------------------------------------------------------------ API keys
def test_api_key_is_shown_once_stored_hashed_and_revocable(stack, keys):
    r = stack.client.post("/api/admin/api-keys", headers=headers(keys.admin_a),
                          json={"name": "temp", "role": "viewer", "ttl_days": 7})
    body = r.json()
    plaintext = body["api_key"]
    assert r.status_code == 201 and body["expires_at"] and "cannot be shown again" in body["notice"]
    assert stack.client.get("/api/jobs", headers=headers(plaintext)).status_code == 200
    listed = stack.client.get("/api/admin/api-keys", headers=headers(keys.admin_a)).json()["items"]
    assert all("api_key" not in k and "key_hash" not in k for k in listed)
    with stack.pf.runtime.db.session() as ses:
        assert plaintext not in str(ses.execute(text("SELECT key_hash, key_prefix FROM api_keys")).all())
    assert stack.client.delete(f"/api/admin/api-keys/{body['id']}", headers=headers(keys.admin_a)).status_code == 200
    assert stack.client.get("/api/jobs", headers=headers(plaintext)).status_code == 401
    assert stack.client.delete(f"/api/admin/api-keys/{body['id']}", headers=headers(keys.admin_b)).status_code == 404


# ------------------------------------------------------------------ connection settings
def test_connection_settings_api_encrypts_secrets_and_never_returns_them(stack, keys):
    h = headers(keys.admin_a)
    r = stack.client.put("/api/connection-settings/prod-rag", headers=h, json={
        "kind": "http", "config": {"url": "https://rag.example/query"},
        "secrets": {"api_key": "sk-live-ABCDEFGHIJKLMNOP", "password": "hunter2"}})
    assert r.status_code == 200 and r.json()["secret_keys"] == ["api_key", "password"]
    for resp in (r, stack.client.get("/api/connection-settings/prod-rag", headers=h),
                 stack.client.get("/api/connection-settings", headers=h)):
        assert "ABCDEFGHIJKLMNOP" not in resp.text and "hunter2" not in resp.text
    with stack.pf.runtime.db.session() as ses:
        blob = str(ses.execute(text("SELECT secrets_enc, config_json FROM connection_settings")).all())
        assert "ABCDEFGHIJKLMNOP" not in blob and "hunter2" not in blob
    assert stack.client.get("/api/connection-settings/prod-rag", headers=headers(keys.admin_b)).status_code == 404
    assert stack.client.get("/api/connection-settings/prod-rag", headers=headers(keys.op_a)).status_code == 403
    assert stack.pf.connections.reveal("acme", "prod-rag")["password"] == "hunter2"
    assert stack.client.delete("/api/connection-settings/prod-rag", headers=h).status_code == 200


def test_secrets_endpoint_reports_503_when_no_encryption_key_is_configured(stack, keys, monkeypatch):
    monkeypatch.setattr(stack.pf.connections, "box", None)
    r = stack.client.put("/api/connection-settings/x", headers=headers(keys.admin_a),
                         json={"secrets": {"k": "v"}})
    assert r.status_code == 503 and r.json()["error"]["code"] == "secrets_unavailable"


# ------------------------------------------------------------------ audit
def test_audit_trail_records_actions_denials_and_is_tenant_scoped_and_verifiable(stack, keys):
    c = stack.client
    c.post("/api/jobs/optimization", json={**JOB, "seed": 21}, headers=headers(keys.op_a))
    c.post("/api/jobs/optimization", json=JOB, headers=headers(keys.viewer_a))          # denied
    c.get("/api/jobs", headers={"X-API-Key": "bad-key"})                                # 401
    ev = c.get("/api/audit/events?limit=200", headers=headers(keys.admin_a)).json()
    actions = {(e["action"], e["outcome"]) for e in ev["items"]}
    assert ("job.submit", "success") in actions and ("job.succeeded", "success") in actions
    assert any(a.startswith("http.POST /api/jobs/optimization") and o == "denied" for a, o in actions)
    assert any(e["actor"].startswith("key:") for e in ev["items"])
    assert all(e["tenant_id"] == "acme" for e in ev["items"])
    ev_b = c.get("/api/audit/events?limit=200", headers=headers(keys.admin_b)).json()
    assert all(e["tenant_id"] == "globex" for e in ev_b["items"])
    r = c.get("/api/audit/events?tenant_id=acme", headers=headers(keys.admin_b))
    assert r.status_code == 403
    assert c.get("/api/audit/verify", headers=headers(keys.admin_a)).json()["ok"] is True
    unauth = c.get("/api/audit/events?tenant_id=_unauthenticated", headers=headers("boot-key")).json()
    assert any(e["outcome"] == "denied" and e["details"]["status"] == 401 for e in unauth["items"])


def test_audit_never_contains_submitted_secrets(stack, keys):
    stack.client.put("/api/connection-settings/audit-check", headers=headers(keys.admin_a),
                     json={"secrets": {"api_key": "sk-should-never-appear-1234567890"}})
    ev = stack.client.get("/api/audit/events?limit=500", headers=headers(keys.admin_a))
    assert "sk-should-never-appear" not in ev.text
    put = [e for e in ev.json()["items"] if e["action"] == "connection_settings.put"]
    assert put and put[0]["details"]["secret_field_names"] == ["api_key"]   # names kept, values never


# ------------------------------------------------------------------ operations
def test_recover_and_retention_endpoints_are_platform_admin_only(stack, keys):
    assert stack.client.post("/api/admin/jobs/recover", headers=headers(keys.admin_a)).status_code == 403
    assert stack.client.post("/api/admin/retention/run", json={}, headers=headers(keys.admin_a)).status_code == 403
    r = stack.client.post("/api/admin/jobs/recover", headers=headers("boot-key"))
    assert r.status_code == 200 and set(r.json()) >= {"requeued", "failed", "redispatched"}
    r = stack.client.post("/api/admin/retention/run", json={"dry_run": True}, headers=headers("boot-key"))
    assert r.json()["dry_run"] is True and r.json()["jobs_deleted"] == 0   # default policy: keep


# ------------------------------------------------------------------ headers / telemetry
def test_response_headers_carry_request_id_and_hardening(stack, keys):
    r = stack.client.get("/api/jobs", headers={**headers(keys.viewer_a), "X-Request-ID": "req-123"})
    assert r.headers["x-request-id"] == "req-123"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    assert r.headers["x-ratelimit-limit"]
    assert stack.client.get("/health/live").headers["x-request-id"]


def test_traces_and_metrics_are_emitted_for_jobs_and_http(stack, keys):
    stack.spans.clear()
    stack.client.post("/api/jobs/optimization", json={**JOB, "seed": 31}, headers=headers(keys.op_a))
    time.sleep(0.1)
    names = {s.name for s in stack.spans.get_finished_spans()}
    assert "job.run" in names
    assert any("POST" in n and "jobs" in n for n in names)              # FastAPI server span
    job_span = next(s for s in stack.spans.get_finished_spans() if s.name == "job.run")
    assert job_span.attributes["tenant_id"] == "acme" and job_span.attributes["attempt"] == 1
    data = stack.reader.get_metrics_data()
    metrics = {m.name: m for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
    for expected in ("ragoptima.jobs.submitted", "ragoptima.jobs.finished", "ragoptima.trials.completed",
                     "ragoptima.job.duration", "ragoptima.http.requests", "ragoptima.http.duration",
                     "ragoptima.auth.failures"):
        assert expected in metrics, sorted(metrics)
    finished = metrics["ragoptima.jobs.finished"].data.data_points
    assert any(dict(p.attributes)["status"] == "succeeded" and p.value >= 1 for p in finished)


# ------------------------------------------------------------------ rate limiting
def test_rate_limit_returns_429_with_retry_after_and_exempts_health(tmp_path):
    ps = PlatformSettings(auth_mode="api_key", bootstrap_admin_key="k", rate_limit_per_minute=60,
                          rate_limit_burst=4, key_hash_secret="rl-test-secret")
    pf = Platform(ps, service_factory=lambda: FakeService(FakeWorld()))
    app = create_app(Settings(database_url=f"sqlite:///{(tmp_path / 'rl.db').as_posix()}",
                              data_dir=str(tmp_path), world_seed=7, platform=ps), platform=pf)
    with TestClient(app) as c:
        codes = [c.get("/api/jobs", headers=headers("k")).status_code for _ in range(6)]
        assert codes[:4] == [200] * 4 and codes[4:] == [429, 429]
        r = c.get("/api/jobs", headers=headers("k"))
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        assert r.json()["error"]["code"] == "rate_limited"
        assert c.get("/health/live").status_code == 200 and c.get("/health/ready").status_code == 200
        # limits are per credential: another key is not throttled by the first one's traffic
        assert c.get("/api/jobs", headers=headers("other-bad-key")).status_code == 401
