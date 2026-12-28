"""Celery delivery: an embedded real worker consumes jobs from (a) kombu's in-memory transport and
(b) a REAL Redis server (``redislite``; skipped if it cannot start). The optimization itself is
the scriptable fake so these tests exercise delivery semantics, not Optuna."""

from __future__ import annotations

import socket
import time

import pytest

from ragoptima.observability.telemetry import Telemetry
from ragoptima.orchestration import celery_app as celery_mod
from ragoptima.orchestration.backends import CeleryBackend
from ragoptima.orchestration.manager import Actor
from ragoptima.orchestration.runtime import build_runtime
from ragoptima.persistence.db import Database
from ragoptima.settings import PlatformSettings
from tests.fakes import FakeService, FakeWorld, job_spec

ACTOR = Actor(id="c", tenant_id="acme", role="operator")


def wait_for(pred, timeout=20.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def _start(tmp_path, broker_url: str, world: FakeWorld, **kw):
    from celery.contrib.testing.worker import start_worker

    settings = PlatformSettings(
        execution_backend="celery", celery_broker_url=broker_url, job_retry_backoff_seconds=0,
        celery_queue=f"q-{tmp_path.name}"[:40], **kw)
    db = Database(f"sqlite:///{(tmp_path / 'c.db').as_posix()}")
    db.create_all()
    app = celery_mod.create_celery_app(settings)
    rt = build_runtime(settings, db=db, data_dir=tmp_path, service_factory=lambda: FakeService(world),  # type: ignore[arg-type,return-value]
                       backend=CeleryBackend(app, settings.celery_queue), telemetry=Telemetry())
    celery_mod.set_runtime(rt)
    ctx = start_worker(app, pool="solo", concurrency=1, perform_ping_check=False,
                       queues=[settings.celery_queue], loglevel="WARNING", shutdown_timeout=15)
    ctx.__enter__()
    return rt, ctx


@pytest.fixture
def memory_stack(tmp_path):
    world = FakeWorld()
    rt, ctx = _start(tmp_path, "memory://", world)
    yield rt, world
    ctx.__exit__(None, None, None)
    celery_mod.set_runtime(None)


def test_celery_worker_executes_a_submitted_job_and_status_lives_in_the_db(memory_stack):
    rt, world = memory_stack
    job, created = rt.manager.submit(ACTOR, job_spec(), "k1")
    assert created and job["status"] in ("queued", "running", "succeeded")
    assert wait_for(lambda: rt.store.get(job["id"])["status"] == "succeeded")
    assert [n for _, n in world.trial_log] == [0, 1, 2, 3, 4]


def test_duplicate_messages_for_one_job_execute_it_once(memory_stack):
    rt, world = memory_stack
    job, _ = rt.manager.submit(ACTOR, job_spec(), "dup")
    for _ in range(4):                                   # redelivery / visibility-timeout replays
        rt.backend.dispatch(job["id"])
    assert wait_for(lambda: rt.store.get(job["id"])["status"] == "succeeded")
    time.sleep(0.5)
    assert [n for _, n in world.trial_log] == [0, 1, 2, 3, 4]
    assert rt.store.get(job["id"])["attempt"] == 1


def test_transient_failure_is_retried_through_celery_countdown(memory_stack):
    rt, world = memory_stack
    world.crash_queue = [2]
    job, _ = rt.manager.submit(ACTOR, job_spec(), "retry")
    assert wait_for(lambda: rt.store.get(job["id"])["status"] == "succeeded")
    done = rt.store.get(job["id"])
    assert done["attempt"] == 2 and [n for _, n in world.trial_log] == [0, 1, 2, 3, 4]


def test_recover_task_requeues_stale_jobs_via_celery(memory_stack):
    from sqlalchemy import update

    from ragoptima.persistence.platform_models import JobRow

    rt, world = memory_stack
    world.kill_at = None
    job, _ = rt.manager.submit(ACTOR, job_spec(trials=1), "stale")
    assert wait_for(lambda: rt.store.get(job["id"])["status"] == "succeeded")
    # forge "running with a dead worker"
    with rt.db.session() as ses:
        ses.execute(update(JobRow).where(JobRow.id == job["id"]).values(
            status="running", lease_owner="dead", heartbeat_at=None, finished_at=None,
            created_at=rt.store.clock().replace(year=2020)))
    world.studies[rt.store.get(job["id"])["study_id"]]["status"] = "running"
    celery_mod.get_celery_app()  # module-level app exists for `celery -A ...`
    task = celery_mod.create_celery_app(rt.settings).tasks["ragoptima.recover_jobs"]
    out = task.apply().get()
    assert out["requeued"] == 1


def test_celery_app_is_configured_for_safe_redelivery():
    app = celery_mod.create_celery_app(PlatformSettings(
        execution_backend="celery", redis_url="redis://localhost:6379/0", max_concurrent_jobs=3))
    c = app.conf
    assert c.task_acks_late and c.task_reject_on_worker_lost and c.worker_prefetch_multiplier == 1
    assert c.task_ignore_result and c.worker_concurrency == 3
    assert c.broker_url == "redis://localhost:6379/0"
    assert {"ragoptima.run_job", "ragoptima.recover_jobs", "ragoptima.apply_retention"} <= set(
        app.tasks)
    assert set(c.beat_schedule) == {"recover-stale-jobs", "apply-retention"}


# ------------------------------------------------------------------ real Redis
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def redis_url(tmp_path_factory):
    redislite = pytest.importorskip("redislite")
    port = _free_port()
    try:
        r = redislite.Redis(str(tmp_path_factory.mktemp("redis") / "r.db"),
                            serverconfig={"port": str(port), "bind": "127.0.0.1"})
        r.ping()
    except Exception as e:  # pragma: no cover
        pytest.skip(f"cannot start redis-server: {e}")
    yield f"redis://127.0.0.1:{port}/0"
    r.shutdown()


@pytest.mark.integration
def test_real_redis_broker_runs_jobs_and_ignores_duplicate_deliveries(tmp_path, redis_url):
    world = FakeWorld()
    rt, ctx = _start(tmp_path, redis_url, world)
    try:
        job, _ = rt.manager.submit(ACTOR, job_spec(), "redis-1")
        rt.backend.dispatch(job["id"])
        rt.backend.dispatch(job["id"])
        assert wait_for(lambda: rt.store.get(job["id"])["status"] == "succeeded", timeout=30)
        time.sleep(0.5)
        assert [n for _, n in world.trial_log] == [0, 1, 2, 3, 4]
        assert rt.store.get(job["id"])["attempt"] == 1
    finally:
        ctx.__exit__(None, None, None)
        celery_mod.set_runtime(None)


@pytest.mark.integration
def test_real_redis_rate_limiter_is_shared_between_limiters(redis_url):
    import redis

    from ragoptima.security.ratelimit import RedisFixedWindowLimiter, TokenBucketLimiter

    client = redis.Redis.from_url(redis_url)
    local = TokenBucketLimiter(1000, 1000)
    a = RedisFixedWindowLimiter(client, 3, local, prefix="t:rl")
    b = RedisFixedWindowLimiter(redis.Redis.from_url(redis_url), 3, local, prefix="t:rl")
    key = f"shared-{time.time()}"
    assert [a.check(key).allowed, b.check(key).allowed, a.check(key).allowed,
            b.check(key).allowed] == [True, True, True, False]
