"""Phase 5 reliability tests for background orchestration, using scriptable fakes (no Redis, no
real optimization): idempotency, bounded concurrency, retries, cancel, pause/resume, crash
recovery, lease loss, holdout safety, grid non-resumability."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import pytest

from ragoptima.observability.telemetry import Telemetry
from ragoptima.optimization.engine import Algorithm
from ragoptima.orchestration.backends import InlineBackend, run_to_completion
from ragoptima.orchestration.executor import JobExecutor, Outcome
from ragoptima.orchestration.jobs import (
    IdempotencyConflict,
    InvalidTransition,
    JobNotFound,
    JobStatus,
    JobStore,
    LeaseLost,
    QueueFull,
    can_transition,
)
from ragoptima.orchestration.manager import Actor, JobManager
from ragoptima.persistence.db import Database
from ragoptima.security.audit import AuditLog
from ragoptima.settings import PlatformSettings
from tests.fakes import FakeClock, FakeService, FakeWorld, ProcessKilled, job_spec

ACTOR = Actor(id="tester", tenant_id="acme", role="operator")


class NullBackend:
    """Captures dispatches without running anything (a message sitting in a broker)."""

    name = "null"

    def __init__(self) -> None:
        self.dispatched: list[str] = []

    def dispatch(self, job_id: str, countdown: float = 0.0) -> None:
        self.dispatched.append(job_id)

    def shutdown(self) -> None:
        return None


@dataclass
class Rig:
    db: Database
    clock: FakeClock
    store: JobStore
    world: FakeWorld
    executor: JobExecutor
    manager: JobManager
    audit: AuditLog
    settings: PlatformSettings


def make_rig(tmp_path, backend_cls=None, **settings_kw) -> Rig:
    db = Database(f"sqlite:///{(tmp_path / 'jobs.db').as_posix()}")
    db.create_all()
    clock = FakeClock()
    store = JobStore(db, clock)
    world = FakeWorld()
    settings = PlatformSettings(job_retry_backoff_seconds=0, job_heartbeat_seconds=0.05,
                                job_lease_seconds=60, **settings_kw)
    audit = AuditLog(db, clock=clock)
    executor = JobExecutor(store, lambda: FakeService(world), settings, audit=audit,  # type: ignore[arg-type,return-value]
                           telemetry=Telemetry(), owner="worker-A")
    backend = backend_cls(executor) if backend_cls else InlineBackend(executor, sleep=lambda s: None)
    manager = JobManager(store, backend, settings, audit=audit, telemetry=Telemetry())
    return Rig(db, clock, store, world, executor, manager, audit, settings)


@pytest.fixture
def rig(tmp_path) -> Rig:
    return make_rig(tmp_path)


def trials_run(rig: Rig) -> list[int]:
    return [n for _, n in rig.world.trial_log]


# ---------------------------------------------------------------- state machine
def test_state_machine_forbids_leaving_terminal_states():
    for terminal in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        assert not any(can_transition(terminal, s) for s in JobStatus)
    assert can_transition(JobStatus.RUNNING, JobStatus.QUEUED)  # retry / recovery
    assert not can_transition(JobStatus.QUEUED, JobStatus.SUCCEEDED)


# ---------------------------------------------------------------- happy path + idempotency
def test_job_runs_to_success_and_records_progress_and_study(rig):
    job, created = rig.manager.submit(ACTOR, job_spec(), "k1")
    assert created and job["status"] == "succeeded"
    assert job["study_id"] and job["attempt"] == 1
    assert job["progress"]["last_trial"] == 4
    assert job["result"]["status"] == "completed"
    assert trials_run(rig) == [0, 1, 2, 3, 4]


def test_same_idempotency_key_returns_original_job_and_runs_once(rig):
    a, created_a = rig.manager.submit(ACTOR, job_spec(), "same")
    b, created_b = rig.manager.submit(ACTOR, job_spec(), "same")
    assert (created_a, created_b) == (True, False) and a["id"] == b["id"]
    assert trials_run(rig) == [0, 1, 2, 3, 4]  # not 10


def test_idempotency_key_reuse_with_different_request_is_a_conflict(rig):
    rig.manager.submit(ACTOR, job_spec(seed=1), "k")
    with pytest.raises(IdempotencyConflict):
        rig.manager.submit(ACTOR, job_spec(seed=2), "k")


def test_idempotency_keys_are_scoped_per_tenant(rig):
    a, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    b, created = rig.manager.submit(Actor(id="x", tenant_id="other"), job_spec(), "k")
    assert created and a["id"] != b["id"]


def test_duplicate_delivery_of_a_finished_job_is_a_noop(rig):
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    before = list(rig.world.trial_log)
    report = rig.executor.run(job["id"])
    assert report.outcome == Outcome.NOT_RUNNABLE
    assert rig.world.trial_log == before and rig.store.get(job["id"])["attempt"] == 1


def test_concurrent_duplicate_deliveries_claim_exactly_once(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    outcomes: list[Outcome] = []
    barrier = threading.Barrier(4)

    def deliver() -> None:
        barrier.wait()
        outcomes.append(rig.executor.run(job["id"]).outcome)

    threads = [threading.Thread(target=deliver) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert outcomes.count(Outcome.FINISHED) == 1
    assert trials_run(rig) == [0, 1, 2, 3, 4]


def test_unknown_job_delivery_is_ignored(rig):
    assert rig.executor.run("does-not-exist").outcome == Outcome.NOT_RUNNABLE


def test_tenant_cannot_read_other_tenants_job(rig):
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    with pytest.raises(JobNotFound):
        rig.manager.get(job["id"], "other")
    assert rig.manager.list_jobs("other")[0] == 0 and rig.manager.list_jobs("acme")[0] == 1


def test_queue_depth_is_bounded_per_tenant(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend(), max_queued_jobs_per_tenant=2)
    rig.manager.submit(ACTOR, job_spec(), "a")
    rig.manager.submit(ACTOR, job_spec(), "b")
    with pytest.raises(QueueFull):
        rig.manager.submit(ACTOR, job_spec(), "c")
    rig.manager.submit(Actor(id="x", tenant_id="other"), job_spec(), "c")  # other tenant ok


# ---------------------------------------------------------------- bounded concurrency
def test_global_and_per_tenant_concurrency_limits_defer_claims(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend(),
                   max_concurrent_jobs=2, max_concurrent_jobs_per_tenant=1)
    j1, _ = rig.manager.submit(ACTOR, job_spec(), "1")
    j2, _ = rig.manager.submit(ACTOR, job_spec(), "2")
    t1, _ = rig.manager.submit(Actor(id="b", tenant_id="t1"), job_spec(), "3")
    t2, _ = rig.manager.submit(Actor(id="c", tenant_id="t2"), job_spec(), "4")
    s = rig.store
    assert s.claim(j1["id"], "w1", 2, 1).outcome == "claimed"
    assert s.claim(j2["id"], "w2", 2, 1).outcome == "deferred"      # tenant limit
    assert s.claim(t1["id"], "w3", 2, 1).outcome == "claimed"
    assert s.claim(t2["id"], "w4", 2, 1).outcome == "deferred"      # global limit
    assert s.claim(j1["id"], "w9", 2, 1).outcome == "not_runnable"  # already running
    s.succeed(j1["id"], "w1", {})
    assert s.claim(j2["id"], "w2", 2, 1).outcome == "claimed"       # slot freed


def test_concurrency_limit_holds_under_simultaneous_claims_on_sqlite(tmp_path):
    """Regression (found by scripts/bench_platform.py): the limit check used to be a separate
    SELECT, so parallel claims could all pass it. It is now part of the UPDATE."""
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend(),
                   max_concurrent_jobs=2, max_concurrent_jobs_per_tenant=2)
    ids = [rig.manager.submit(ACTOR, job_spec(seed=i), f"k{i}")[0]["id"] for i in range(10)]
    barrier = threading.Barrier(len(ids))
    results: list[str] = []

    def claim(jid: str) -> None:
        barrier.wait()
        results.append(rig.store.claim(jid, f"w-{jid[:4]}", 2, 2).outcome)

    threads = [threading.Thread(target=claim, args=(i,)) for i in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("claimed") == 2 and results.count("deferred") == 8
    assert rig.store.counts_by_status().get("running") == 2


def test_deferred_job_stays_queued_and_executor_reports_deferral(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend(),
                   max_concurrent_jobs=1, max_concurrent_jobs_per_tenant=1)
    a, _ = rig.manager.submit(ACTOR, job_spec(), "1")
    b, _ = rig.manager.submit(ACTOR, job_spec(), "2")
    rig.store.claim(a["id"], "other-worker", 1, 1)
    report = rig.executor.run(b["id"])
    assert report.outcome == Outcome.DEFERRED and rig.store.get(b["id"])["status"] == "queued"


# ---------------------------------------------------------------- retries
def test_transient_failure_is_retried_and_resumes_without_repeating_trials(rig):
    rig.world.crash_queue = [2]
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "succeeded" and job["attempt"] == 2
    assert trials_run(rig) == [0, 1, 2, 3, 4]       # each trial exactly once
    assert len({s for s, _ in rig.world.trial_log}) == 1  # same study resumed


def test_retry_is_audited_and_error_kept_in_history(rig):
    rig.world.crash_queue = [1]
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    _, events = rig.audit.list_events("acme", limit=50)
    assert "job.retry" in [e["action"] for e in events]
    assert job["error"] is None  # cleared on the successful attempt


def test_retries_exhausted_fails_job_and_study(rig):
    rig.world.crash_queue = [1, 1, 1]
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "failed" and job["attempt"] == 3
    assert "worker exploded" in job["error"]
    assert rig.world.studies[job["study_id"]]["status"] == "failed"


def test_permanent_error_is_not_retried(rig):
    rig.world.permanent_error = ValueError("invalid search space: nope")
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "failed" and job["attempt"] == 1
    assert "invalid search space" in job["error"]


def test_exponential_backoff_countdown_is_reported(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    rig.settings.job_retry_backoff_seconds = 5
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    rig.world.crash_queue = [0, 0]
    r1 = rig.executor.run(job["id"])
    r2 = rig.executor.run(job["id"])
    assert (r1.outcome, r1.countdown) == (Outcome.RETRY, 5)
    assert (r2.outcome, r2.countdown) == (Outcome.RETRY, 10)


# ---------------------------------------------------------------- pause / resume / cancel
def test_pause_is_honoured_after_the_current_trial_and_resume_finishes(tmp_path):
    rig = make_rig(tmp_path)
    holder: dict[str, Any] = {}
    rig.world.after_trial[1] = lambda: rig.manager.pause(ACTOR, holder["id"])
    # the job id is only known after submit; capture it lazily through the store
    orig = rig.store.set_study

    def capture(job_id: str, study_id: str) -> None:
        holder["id"] = job_id
        orig(job_id, study_id)

    rig.store.set_study = capture  # type: ignore[method-assign]
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "paused"
    assert rig.world.studies[job["study_id"]]["status"] == "paused"
    assert trials_run(rig) == [0, 1]                       # stopped right after trial 1
    resumed = rig.manager.resume(ACTOR, job["id"])
    # a user resume starts a fresh retry budget (pausing must not consume retries)
    assert resumed["status"] == "succeeded" and resumed["attempt"] == 1
    assert trials_run(rig) == [0, 1, 2, 3, 4]              # continued, nothing repeated
    assert len({s for s, _ in rig.world.trial_log}) == 1


def test_cancel_running_job_stops_after_current_trial(rig):
    holder: dict[str, Any] = {}
    orig = rig.store.set_study
    rig.store.set_study = lambda j, s: (holder.update(id=j), orig(j, s))[1]  # type: ignore[method-assign]
    rig.world.after_trial[2] = lambda: rig.manager.cancel(ACTOR, holder["id"])
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "cancelled"
    assert trials_run(rig) == [0, 1, 2]
    assert rig.world.studies[job["study_id"]]["status"] == "cancelled"
    with pytest.raises(InvalidTransition):
        rig.manager.resume(ACTOR, job["id"])


def test_queued_job_can_be_paused_cancelled_and_resumed_without_running(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert rig.manager.pause(ACTOR, job["id"])["status"] == "paused"
    assert rig.executor.run(job["id"]).outcome == Outcome.NOT_RUNNABLE  # stale message ignored
    assert rig.manager.resume(ACTOR, job["id"])["status"] == "queued"
    assert rig.manager.backend.dispatched.count(job["id"]) == 2         # type: ignore[attr-defined]
    assert rig.manager.cancel(ACTOR, job["id"])["status"] == "cancelled"
    assert trials_run(rig) == []


def test_cancel_and_pause_are_idempotent_and_tenant_scoped(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    rig.manager.cancel(ACTOR, job["id"])
    assert rig.manager.cancel(ACTOR, job["id"])["status"] == "cancelled"
    with pytest.raises(InvalidTransition):
        rig.manager.pause(ACTOR, job["id"])
    with pytest.raises(JobNotFound):
        rig.manager.cancel(Actor(id="evil", tenant_id="other"), job["id"])


def test_grid_jobs_cannot_be_paused_because_they_have_no_checkpoint(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    job, _ = rig.manager.submit(ACTOR, job_spec(algorithm=Algorithm.GRID), "k")
    with pytest.raises(InvalidTransition, match="grid"):
        rig.manager.pause(ACTOR, job["id"])


def test_grid_retry_supersedes_the_partial_study_and_starts_fresh(rig):
    rig.world.crash_queue = [2]
    job, _ = rig.manager.submit(ACTOR, job_spec(algorithm=Algorithm.GRID), "k")
    assert job["status"] == "succeeded"
    studies = list(rig.world.studies)
    assert len(studies) == 2
    assert rig.world.studies[studies[0]]["status"] == "superseded"
    assert job["study_id"] == studies[1]


# ---------------------------------------------------------------- crash recovery
def test_killed_worker_job_is_recovered_and_resumed_from_checkpoint(rig):
    rig.world.kill_at = 2
    with pytest.raises(ProcessKilled):
        rig.manager.submit(ACTOR, job_spec(), "k")
    (jid,) = [j["id"] for j in rig.store.list_jobs("acme")[1]]
    assert rig.store.get(jid)["status"] == "running"        # nobody updated it: process died
    assert rig.manager.recover().requeued == []             # lease still fresh: not robbed
    rig.clock.advance(120)                                  # > job_lease_seconds
    report = rig.manager.recover()
    assert report.requeued == [jid]
    done = rig.store.get(jid)
    assert done["status"] == "succeeded" and done["attempt"] == 2  # recover() re-dispatched inline
    assert trials_run(rig) == [0, 1, 2, 3, 4]


def test_recovery_honours_pending_cancel_and_exhausted_attempts(rig):
    # pending cancel on a dead worker -> cancelled, not re-run
    rig.world.kill_at = 1
    with pytest.raises(ProcessKilled):
        rig.manager.submit(ACTOR, job_spec(), "a")
    (jid,) = [j["id"] for j in rig.store.list_jobs("acme")[1]]
    rig.store.request_cancel(jid, "acme")
    rig.clock.advance(120)
    assert rig.manager.recover().cancelled == [jid]
    assert rig.store.get(jid)["status"] == "cancelled"
    # attempts exhausted -> failed
    rig.world.kill_at = 1
    rig.settings.job_max_attempts = 1
    with pytest.raises(ProcessKilled):
        rig.manager.submit(ACTOR, job_spec(seed=9), "b")
    rig.clock.advance(120)
    rep = rig.manager.recover()
    assert len(rep.failed) == 1
    assert "attempts exhausted" in rig.store.get(rep.failed[0])["error"]


def test_worker_that_lost_its_lease_does_not_overwrite_the_new_owner(rig):
    rig.world.kill_at = 1
    with pytest.raises(ProcessKilled):
        rig.manager.submit(ACTOR, job_spec(), "k")
    (jid,) = [j["id"] for j in rig.store.list_jobs("acme")[1]]
    rig.clock.advance(120)
    rig.store.reclaim_if_stale(jid, 60, "test")          # now queued again
    rig.store.claim(jid, "worker-B", 5, 5)               # a different worker owns it
    with pytest.raises(LeaseLost):
        rig.store.heartbeat(jid, "worker-A")
    with pytest.raises(LeaseLost):
        rig.store.succeed(jid, "worker-A", {})
    assert rig.store.get(jid)["lease_owner"] == "worker-B"


def test_study_already_completed_before_crash_finishes_job_without_rerun(rig):
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    # simulate: worker finished the study but died before marking the job done
    from sqlalchemy import update  # noqa: PLC0415

    from ragoptima.orchestration.jobs import JobStatus as S  # noqa: PLC0415
    from ragoptima.persistence.platform_models import JobRow  # noqa: PLC0415

    with rig.db.session() as ses:
        ses.execute(update(JobRow).where(JobRow.id == job["id"]).values(
            status=S.QUEUED, finished_at=None, result_json=None))
    before = list(rig.world.trial_log)
    report = rig.executor.run(job["id"])
    assert report.outcome == Outcome.FINISHED
    assert rig.store.get(job["id"])["result"]["recovered"] is True
    assert rig.world.trial_log == before


def test_holdout_is_never_evaluated_twice_after_a_crash_during_finalisation(rig):
    rig.world.kill_at = 1
    with pytest.raises(ProcessKilled):
        rig.manager.submit(ACTOR, job_spec(), "k")
    (jid,) = [j["id"] for j in rig.store.list_jobs("acme")[1]]
    sid = rig.store.get(jid)["study_id"]
    rig.world.studies[sid]["holdout"] = True             # holdout was consumed before the crash
    rig.clock.advance(120)
    rig.manager.recover()
    job = rig.store.get(jid)
    assert job["status"] == "failed" and "holdout" in job["error"]
    assert rig.world.studies[sid]["status"] == "failed"


def test_recovery_redispatches_queued_jobs_whose_message_was_lost(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend())
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    rig.manager.backend.dispatched.clear()                  # type: ignore[attr-defined]
    assert rig.manager.recover(redispatch_queued_older_than=300).redispatched == []
    rig.clock.advance(400)
    assert rig.manager.recover(redispatch_queued_older_than=300).redispatched == [job["id"]]


def test_heartbeat_thread_keeps_a_long_trial_leased(tmp_path):
    rig = make_rig(tmp_path)
    seen: list[str] = []

    def slow_trial() -> None:
        import time
        t0 = [j for j in rig.store.list_jobs("acme")[1]][0]["heartbeat_at"]
        rig.clock.advance(30)
        time.sleep(0.3)  # several heartbeat intervals (0.05s)
        t1 = [j for j in rig.store.list_jobs("acme")[1]][0]["heartbeat_at"]
        seen.extend([t0, t1])

    rig.world.after_trial[0] = slow_trial
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "succeeded" and seen[0] != seen[1]


def test_graceful_shutdown_requeues_the_job_and_refunds_the_attempt_then_resumes(rig):
    rig.world.after_trial[1] = rig.executor.request_stop           # SIGTERM-like, mid-run
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")           # inline: returns when interrupted
    assert job["status"] == "queued" and job["attempt"] == 0       # not the job's fault: refunded
    assert "shutdown" in job["error"]
    assert rig.world.studies[job["study_id"]]["status"] == "paused"
    assert trials_run(rig) == [0, 1]                               # stopped after the current trial
    _, events = rig.audit.list_events("acme", limit=50)
    assert "job.interrupted" in [e["action"] for e in events]
    # a new process (fresh executor, not stopping) resumes from the checkpoint
    fresh = JobExecutor(rig.store, lambda: FakeService(rig.world), rig.settings,  # type: ignore[arg-type,return-value]
                        telemetry=Telemetry(), owner="worker-B")
    assert fresh.run(job["id"]).outcome == Outcome.FINISHED
    done = rig.store.get(job["id"])
    assert done["status"] == "succeeded" and done["attempt"] == 1
    assert trials_run(rig) == [0, 1, 2, 3, 4]


def test_user_cancel_wins_over_shutdown(rig):
    holder: dict[str, Any] = {}
    orig = rig.store.set_study
    rig.store.set_study = lambda j, s: (holder.update(id=j), orig(j, s))[1]  # type: ignore[method-assign]
    rig.world.after_trial[1] = lambda: (rig.manager.cancel(ACTOR, holder["id"]),
                                        rig.executor.request_stop())
    job, _ = rig.manager.submit(ACTOR, job_spec(), "k")
    assert job["status"] == "cancelled"


def test_thread_backend_shutdown_interrupts_running_jobs_without_blocking_exit(tmp_path):
    from ragoptima.orchestration.backends import ThreadBackend

    holder: dict[str, Any] = {}

    def factory(ex):
        holder["be"] = ThreadBackend(ex, workers=2, sleep=lambda s: None)
        return holder["be"]

    rig = make_rig(tmp_path, backend_cls=factory)
    rig.world.trial_delay = 0.1
    rig.world.total_trials = 50                                    # ~5 s if left alone
    job, _ = rig.manager.submit(ACTOR, job_spec(trials=50), "k")
    deadline = time.time() + 10
    while time.time() < deadline and not rig.world.trial_log:
        time.sleep(0.02)
    t0 = time.time()
    holder["be"].shutdown()                                        # waits for the current trial only
    assert time.time() - t0 < 2.0
    after = rig.store.get(job["id"])
    assert after["status"] == "queued" and len(rig.world.trial_log) < 50


def test_run_to_completion_gives_up_deferred_jobs_for_later_recovery(tmp_path):
    rig = make_rig(tmp_path, backend_cls=lambda ex: NullBackend(), max_concurrent_jobs=1,
                   max_concurrent_jobs_per_tenant=1)
    a, _ = rig.manager.submit(ACTOR, job_spec(), "1")
    b, _ = rig.manager.submit(ACTOR, job_spec(), "2")
    rig.store.claim(a["id"], "other", 1, 1)
    sleeps: list[float] = []
    run_to_completion(rig.executor, b["id"], sleep=sleeps.append, max_deferrals=2)
    assert len(sleeps) == 2 and rig.store.get(b["id"])["status"] == "queued"
