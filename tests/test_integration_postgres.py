"""Integration tests against a REAL PostgreSQL 16 (bundled by the ``pgserver`` wheel) and a REAL
Redis (``redislite``). Skipped automatically when those packages cannot start a server, so the
suite still runs on a bare machine; CI installs them (see requirements-dev.in)."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import select, text

from ragoptima.persistence import migrate
from ragoptima.persistence.db import Database
from ragoptima.persistence.models import StudyRow, TrialRow
from ragoptima.persistence.platform_models import AuditEventRow
from ragoptima.security.audit import AuditLog

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def pg_server(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver")
    try:
        srv = pgserver.get_server(tmp_path_factory.mktemp("pgdata"))
    except Exception as e:  # pragma: no cover - environment without usable PG binaries
        pytest.skip(f"cannot start PostgreSQL: {e}")
    yield srv
    srv.cleanup()


def _url(srv, dbname: str) -> str:
    base = srv.get_uri()  # postgresql://postgres:@/postgres?host=/dir
    return base.replace("/postgres?", f"/{dbname}?").replace("postgresql://", "postgresql+psycopg://")


@pytest.fixture(scope="module")
def pg_url(pg_server):
    pg_server.psql("CREATE DATABASE ragoptima_test;")
    pg_server.psql("CREATE DATABASE ragoptima_optuna;")
    url = _url(pg_server, "ragoptima_test")
    migrate.upgrade(url)
    return url


def test_alembic_upgrade_on_postgres_matches_the_models(pg_url):
    assert migrate.is_at_head(pg_url)
    assert migrate.schema_drift(pg_url) == []


def test_downgrade_and_reupgrade_on_postgres(pg_server):
    pg_server.psql("CREATE DATABASE ragoptima_roundtrip;")
    url = _url(pg_server, "ragoptima_roundtrip")
    migrate.upgrade(url)
    migrate.downgrade(url, "base")
    db = Database(url)
    with db.session() as ses:
        left = set(ses.scalars(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'")))
    assert left <= {"alembic_version"}
    migrate.upgrade(url)
    assert migrate.is_at_head(url)


def test_catalog_tenancy_migration_backfills_and_scopes_names_on_postgres(pg_server):
    """0003 is frozen DDL; 0004 adds tenant ownership to rows that already exist."""
    pg_server.psql("CREATE DATABASE ragoptima_tenancy;")
    url = _url(pg_server, "ragoptima_tenancy")
    migrate.upgrade(url, "0003")
    db = Database(url)
    now = "2026-12-28 00:00:00+00"
    with db.session() as ses:
        ses.execute(text(
            "INSERT INTO applications (id,name,type,description,spec_json,spec_hash,version,"
            "builtin,created_at,updated_at) VALUES "
            "('demo','demo-app','synthetic','','{}','h',1,true,:t,:t),"
            "('a1','mine','x','','{}','h',1,false,:t,:t)"), {"t": now})
        ses.execute(text("INSERT INTO custom_parameters (id,definition_json,created_at,updated_at)"
                         " VALUES ('p1','{}',:t,:t)"), {"t": now})
    migrate.upgrade(url)
    assert migrate.schema_drift(url) == []
    with db.session() as ses:
        owners = dict(ses.execute(text("SELECT id, tenant_id FROM applications")).all())
        params = dict(ses.execute(text("SELECT id, tenant_id FROM custom_parameters")).all())
    assert owners == {"demo": "_builtin", "a1": "default"} and params == {"p1": "default"}
    with db.session() as ses:  # the same name under another tenant is allowed now
        ses.execute(text(
            "INSERT INTO applications (id,tenant_id,name,type,description,spec_json,spec_hash,"
            "version,builtin,created_at,updated_at) VALUES "
            "('a2','globex','mine','x','','{}','h',1,false,:t,:t)"), {"t": now})
        ses.execute(text("DELETE FROM applications WHERE id = 'a2'"))  # downgrade needs unique names
    migrate.downgrade(url, "0003")
    assert migrate.current_revision(url) == "0003"


def test_claim_limits_hold_under_concurrent_claims_on_postgres(pg_url):
    from ragoptima.orchestration.jobs import JobStore

    db = Database(pg_url)
    store = JobStore(db)
    ids = [store.submit("acme", {"n": i}, f"k{i}")[0]["id"] for i in range(10)]
    results: list[str] = []
    barrier = threading.Barrier(10)

    def claim(i: int, jid: str) -> None:
        barrier.wait()
        results.append(store.claim(jid, f"w{i}", max_running=3, max_running_per_tenant=3).outcome)

    ts = [threading.Thread(target=claim, args=(i, j)) for i, j in enumerate(ids)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("claimed") == 3 and results.count("deferred") == 7
    assert store.counts_by_status()["running"] == 3


def test_idempotent_submit_race_on_postgres_creates_one_job(pg_url):
    from ragoptima.orchestration.jobs import JobStore

    store = JobStore(Database(pg_url))
    out: list[tuple[str, bool]] = []
    barrier = threading.Barrier(8)

    def submit() -> None:
        barrier.wait()
        job, created = store.submit("race", {"same": True}, "one-key")
        out.append((job["id"], created))

    ts = [threading.Thread(target=submit) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len({i for i, _ in out}) == 1 and [c for _, c in out].count(True) == 1


def test_concurrent_audit_writes_keep_a_valid_chain_on_postgres(pg_url):
    log = AuditLog(Database(pg_url))
    barrier = threading.Barrier(6)

    def write(i: int) -> None:
        barrier.wait()
        for j in range(5):
            log.record(tenant_id="race-audit", actor=f"u{i}", action=f"a{j}")

    ts = [threading.Thread(target=write, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    res = log.verify("race-audit")
    assert res.ok and res.checked == 30
    with Database(pg_url).session() as ses:
        seqs = sorted(ses.scalars(select(AuditEventRow.seq).where(
            AuditEventRow.tenant_id == "race-audit")))
    assert seqs == list(range(1, 31))


def test_real_study_job_on_postgres_with_dedicated_optuna_database(pg_server):
    """Application DB and Optuna storage are separate PostgreSQL databases (table names
    collide otherwise); a job runs, pauses at a checkpoint and resumes from PostgreSQL."""
    from ragoptima.observability.telemetry import Telemetry
    from ragoptima.optimization.engine import Algorithm
    from ragoptima.orchestration.backends import InlineBackend
    from ragoptima.orchestration.executor import JobExecutor
    from ragoptima.orchestration.jobs import JobStore
    from ragoptima.orchestration.manager import Actor, JobManager
    from ragoptima.orchestration.runtime import make_service_factory, spec_validator
    from ragoptima.settings import PlatformSettings
    from tests.fakes import job_spec

    pg_server.psql("CREATE DATABASE ragoptima_e2e;")
    pg_url = _url(pg_server, "ragoptima_e2e")
    migrate.upgrade(pg_url)
    db = Database(pg_url)
    store = JobStore(db)
    settings = PlatformSettings(job_retry_backoff_seconds=0)
    optuna_url = _url(pg_server, "ragoptima_optuna")
    factory = make_service_factory(db, "/tmp/unused", optuna_storage_url=optuna_url)  # noqa: S108
    box: dict[str, str] = {}
    hook = {"n": 0}

    def paused_factory():
        svc = factory()
        orig = svc.repo.add_trial

        def add_trial(*a, **kw):
            orig(*a, **kw)
            hook["n"] += 1
            if hook["n"] == 2 and "job" in box:
                mgr.pause(actor, box["job"])

        svc.repo.add_trial = add_trial  # type: ignore[method-assign]
        return svc

    ex = JobExecutor(store, paused_factory, settings, telemetry=Telemetry(), owner="pg-w")
    mgr = JobManager(store, InlineBackend(ex, sleep=lambda s: None), settings,
                     validate_spec=spec_validator, telemetry=Telemetry())
    actor = Actor(id="pg", tenant_id="pgt", role="operator")
    orig_set = store.set_study
    store.set_study = lambda j, s: (box.update(job=j), orig_set(j, s))[1]  # type: ignore[method-assign]
    job, _ = mgr.submit(actor, job_spec(Algorithm.RANDOM, 4), "pg-e2e")
    assert job["status"] == "paused", job
    done = mgr.resume(actor, job["id"])
    assert done["status"] == "succeeded", done
    with db.session() as ses:
        numbers = sorted(ses.scalars(select(TrialRow.number).where(
            TrialRow.study_id == done["study_id"])))
        assert numbers == [0, 1, 2, 3]
        assert ses.get(StudyRow, done["study_id"]).status == "completed"
