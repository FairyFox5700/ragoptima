"""Full-topology end-to-end test WITHOUT Docker: real PostgreSQL 16 (pgserver), real Redis
(redislite's redis-server), ``ragoptima db upgrade`` (Alembic), ``ragoptima serve`` (API) and
``ragoptima worker`` (Celery) as separate OS processes - the same topology docker-compose.yml
declares. Includes a SIGKILL of the worker mid-study and recovery to completion.

Skipped when pgserver/redislite are unavailable."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest

pytestmark = pytest.mark.integration

ADMIN = {"X-API-Key": "e2e-bootstrap-key"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for(pred, timeout=90.0, step=0.3, what="condition"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = pred()
            if last:
                return last
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {what}; last={last!r}")


@pytest.fixture(scope="module")
def topology(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver")
    redislite = pytest.importorskip("redislite")
    root = tmp_path_factory.mktemp("e2e")
    srv = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    srv.psql("CREATE DATABASE ragoptima;")
    srv.psql("CREATE DATABASE ragoptima_optuna;")
    base = srv.get_uri().replace("postgresql://", "postgresql+psycopg://")
    redis_port, api_port = free_port(), free_port()
    rds = redislite.Redis(str(root / "redis.db"),
                          serverconfig={"port": str(redis_port), "bind": "127.0.0.1"})
    env = {
        **os.environ,
        "RAGOPTIMA_DATABASE_URL": base.replace("/postgres?", "/ragoptima?"),
        "RAGOPTIMA_OPTUNA_STORAGE_URL": base.replace("/postgres?", "/ragoptima_optuna?"),
        "RAGOPTIMA_REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
        "RAGOPTIMA_EXECUTION_BACKEND": "celery", "RAGOPTIMA_AUTH_MODE": "api_key",
        "RAGOPTIMA_BOOTSTRAP_ADMIN_KEY": "e2e-bootstrap-key",
        "RAGOPTIMA_KEY_HASH_SECRET": "e2e-pepper", "RAGOPTIMA_DATA_DIR": str(root / "data"),
        "RAGOPTIMA_JOB_LEASE_SECONDS": "6", "RAGOPTIMA_JOB_HEARTBEAT_SECONDS": "1",
        "RAGOPTIMA_JOB_RETRY_BACKOFF_SECONDS": "1", "RAGOPTIMA_MAX_CONCURRENT_JOBS": "2",
        "RAGOPTIMA_LOG_LEVEL": "WARNING", "PYTHONUNBUFFERED": "1",
    }
    exe = [sys.executable, "-m", "ragoptima.cli"]
    subprocess.run([*exe, "db", "upgrade"], env=env, check=True, capture_output=True, timeout=120)
    procs: dict[str, subprocess.Popen[bytes]] = {}

    def start_worker() -> subprocess.Popen[bytes]:
        p = subprocess.Popen([*exe, "worker", "--concurrency", "1", "--loglevel", "WARNING"],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs["worker"] = p
        return p

    procs["api"] = subprocess.Popen(
        [*exe, "serve", "--host", "127.0.0.1", "--port", str(api_port)], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    start_worker()
    url = f"http://127.0.0.1:{api_port}"
    client = httpx.Client(base_url=url, timeout=20)
    wait_for(lambda: client.get("/health/ready").status_code == 200, what="API readiness")
    yield {"client": client, "start_worker": start_worker, "procs": procs, "env": env, "exe": exe}
    for p in procs.values():
        p.terminate()
    for p in procs.values():
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
    client.close()
    rds.shutdown()
    srv.cleanup()


def submit(client, key, **body):
    payload = {"name": "e2e", "algorithm": "random", "max_trials": 4, "seed": 1, **body}
    r = client.post("/api/jobs/optimization", json=payload, headers={"X-API-Key": key})
    assert r.status_code in (200, 202), r.text
    return r.json()


def job(client, key, job_id):
    return client.get(f"/api/jobs/{job_id}", headers={"X-API-Key": key}).json()


@pytest.fixture(scope="module")
def tenant_key(topology):
    c = topology["client"]
    r = c.post("/api/admin/api-keys", headers=ADMIN,
               json={"name": "e2e-op", "role": "operator", "tenant_id": "e2e"})
    assert r.status_code == 201, r.text
    return r.json()["api_key"]


def test_readiness_reports_postgres_at_alembic_head_and_redis_broker(topology):
    body = topology["client"].get("/health/ready").json()
    assert body["checks"]["database"] == "ok" and body["checks"]["broker"] == "ok"
    assert body["checks"]["schema"].startswith("ok (0004)")
    assert body["checks"]["execution_backend"] == "celery"


def test_job_runs_on_a_separate_celery_worker_against_postgres_and_redis(topology, tenant_key):
    c = topology["client"]
    assert c.get("/api/jobs").status_code == 401                      # auth enforced
    created = submit(c, tenant_key)
    done = wait_for(lambda: (j := job(c, tenant_key, created["id"]))["status"] == "succeeded" and j,
                    timeout=120, what="job success")
    assert done["attempt"] == 1 and done["result"]["n_trials"] == 4
    trials = c.get(f"/api/optimization/{done['study_id']}/trials",
                   headers={"X-API-Key": tenant_key}).json()
    assert trials["total"] == 4
    assert c.get(f"/api/reports/{done['study_id']}", headers=ADMIN).status_code == 200
    audit = c.get("/api/audit/events", params={"tenant_id": "e2e", "limit": 100},
                  headers=ADMIN).json()["items"]
    assert {"job.submit", "job.succeeded"} <= {e["action"] for e in audit}
    assert any(e["actor"] == "system:worker" for e in audit)


def test_sigkilled_worker_is_recovered_and_study_completes_without_duplicates(topology, tenant_key):
    c = topology["client"]
    created = submit(c, tenant_key, max_trials=14, seed=2, name="kill-me")
    jid = created["id"]
    wait_for(lambda: (job(c, tenant_key, jid)["progress"].get("last_trial") or -1) >= 2,
             timeout=120, what="2 trials done")
    topology["procs"]["worker"].send_signal(signal.SIGKILL)           # no cleanup, no goodbye
    topology["procs"]["worker"].wait(timeout=20)
    stuck = job(c, tenant_key, jid)
    assert stuck["status"] == "running"                               # nobody updated it
    time.sleep(8)                                                     # > lease (6s)
    topology["start_worker"]()                                        # replacement worker
    rec = c.post("/api/admin/jobs/recover", headers=ADMIN).json()
    assert jid in rec["requeued"], rec
    done = wait_for(lambda: (j := job(c, tenant_key, jid))["status"] == "succeeded" and j,
                    timeout=180, what="recovered job success")
    assert done["attempt"] == 2
    trials = c.get(f"/api/optimization/{done['study_id']}/trials", params={"limit": 100},
                   headers={"X-API-Key": tenant_key}).json()
    numbers = [t["number"] for t in trials["items"]]
    assert trials["total"] == 14 and len(set(numbers)) == 14          # none lost, none repeated
    actions = [e["action"] for e in c.get("/api/audit/events", params={"tenant_id": "e2e",
                                                                       "limit": 200},
                                          headers=ADMIN).json()["items"]]
    assert "job.recovered" in actions


def test_cancel_a_running_job_through_the_api(topology, tenant_key):
    c = topology["client"]
    created = submit(c, tenant_key, max_trials=40, seed=3, name="cancel-me")
    jid = created["id"]
    wait_for(lambda: job(c, tenant_key, jid)["progress"].get("last_trial") is not None,
             timeout=120, what="first trial")
    r = c.post(f"/api/jobs/{jid}/cancel", headers={"X-API-Key": tenant_key})
    assert r.status_code == 200
    done = wait_for(lambda: (j := job(c, tenant_key, jid))["status"] == "cancelled" and j,
                    timeout=120, what="cancelled")
    assert done["result"]["n_trials"] < 40


def test_sigterm_to_the_worker_interrupts_gracefully_and_the_job_resumes_elsewhere(topology, tenant_key):
    c = topology["client"]
    created = submit(c, tenant_key, max_trials=16, seed=4, name="sigterm")
    jid = created["id"]
    wait_for(lambda: (job(c, tenant_key, jid)["progress"].get("last_trial") or -1) >= 1,
             timeout=120, what="1 trial done")
    t0 = time.time()
    topology["procs"]["worker"].send_signal(signal.SIGTERM)           # docker stop / rolling deploy
    topology["procs"]["worker"].wait(timeout=60)
    exit_after = time.time() - t0
    mid = job(c, tenant_key, jid)
    assert mid["status"] == "queued" and "shutdown" in (mid["error"] or ""), mid
    assert mid["attempt"] == 0                                        # refunded
    topology["start_worker"]()
    done = wait_for(lambda: (j := job(c, tenant_key, jid))["status"] == "succeeded" and j,
                    timeout=240, what="resumed job success")
    trials = c.get(f"/api/optimization/{done['study_id']}/trials", params={"limit": 100},
                   headers={"X-API-Key": tenant_key}).json()
    numbers = [t["number"] for t in trials["items"]]
    assert trials["total"] == 16 and len(set(numbers)) == 16
    assert exit_after < 45                                            # stopped after a trial, not at the end
