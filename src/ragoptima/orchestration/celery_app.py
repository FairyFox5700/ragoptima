"""Celery application and tasks (Redis broker).

Delivery semantics: ``acks_late`` + ``reject_on_worker_lost`` mean a message is re-delivered if a
worker dies mid-task, and Redis' visibility timeout may re-deliver slow tasks; both are safe
because :meth:`JobExecutor.run` begins with an atomic claim and ignores non-queued jobs. Results
are *not* stored in Redis - job status lives in the database (``/api/jobs/{id}``).

Run a worker:   celery -A ragoptima.orchestration.celery_app worker -Q ragoptima -c 2
Run the beat:   celery -A ragoptima.orchestration.celery_app beat
(or the shipped Docker Compose ``worker`` / ``beat`` services).
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
from typing import Any

import billiard
from celery import Celery
from celery.signals import worker_process_init, worker_shutting_down

from ragoptima.orchestration.executor import Outcome
from ragoptima.settings import PlatformSettings

log = logging.getLogger("ragoptima.celery")

_runtime: Any | None = None


def set_runtime(rt: Any | None) -> None:
    """Inject a runtime (tests, embedded workers)."""
    global _runtime
    _runtime = rt


def get_runtime() -> Any:
    global _runtime
    if _runtime is None:
        from ragoptima.orchestration.runtime import runtime_from_env

        _runtime = runtime_from_env()
    return _runtime


def create_celery_app(settings: PlatformSettings) -> Celery:
    broker = settings.broker_url or "memory://"
    app = Celery("ragoptima", broker=broker)
    app.conf.update(
        task_default_queue=settings.celery_queue,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_ignore_result=True,
        worker_prefetch_multiplier=1,        # one long job per slot; no hoarding
        worker_concurrency=settings.max_concurrent_jobs,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 6 * 3600},
        task_serializer="json", accept_content=["json"],
        timezone="UTC", enable_utc=True,
        beat_schedule={
            "recover-stale-jobs": {"task": "ragoptima.recover_jobs", "schedule": 60.0},
            "apply-retention": {"task": "ragoptima.apply_retention", "schedule": 6 * 3600.0},
        },
    )

    @app.task(name="ragoptima.run_job", bind=True, acks_late=True)  # type: ignore[untyped-decorator]
    def run_job(self: Any, job_id: str) -> str:
        report = get_runtime().executor.run(job_id)
        if report.outcome in (Outcome.RETRY, Outcome.DEFERRED):
            # re-publish with a delay; the job row (not Celery) tracks attempts
            raise self.retry(countdown=report.countdown, max_retries=None)
        if report.outcome == Outcome.INTERRUPTED:
            # worker is shutting down: hand the job to whichever worker comes up next
            raise self.retry(countdown=3, max_retries=None)
        return str(report.outcome)

    @worker_process_init.connect(weak=False)  # type: ignore[untyped-decorator]
    def _child_init(**_: Any) -> None:
        # pool children run the jobs; SIGUSR2 from the parent = "stop after this trial"
        signal.signal(signal.SIGUSR2, lambda *_a: _runtime.executor.request_stop()
                      if _runtime is not None else None)

    @worker_shutting_down.connect(weak=False)  # type: ignore[untyped-decorator]
    def _graceful(**_: Any) -> None:
        # SIGTERM on the parent: tell the pool children to finish the current trial, re-queue
        # their job (checkpoint kept, attempt refunded) and exit, instead of running to the end
        for child in billiard.active_children():
            if child.pid:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child.pid, signal.SIGUSR2)
        if _runtime is not None:  # solo/threads pools run jobs in this very process
            _runtime.executor.request_stop()

    @app.task(name="ragoptima.recover_jobs")  # type: ignore[untyped-decorator]
    def recover_jobs() -> dict[str, int]:
        rep = get_runtime().manager.recover(
            redispatch_queued_older_than=max(300.0, settings.job_lease_seconds * 2))
        return {"requeued": len(rep.requeued), "failed": len(rep.failed),
                "redispatched": len(rep.redispatched)}

    @app.task(name="ragoptima.apply_retention")  # type: ignore[untyped-decorator]
    def apply_retention_task() -> dict[str, int]:
        from ragoptima.security.pii import RetentionPolicy, apply_retention

        rt = get_runtime()
        s = rt.settings
        rep = apply_retention(rt.db, RetentionPolicy(s.job_retention_days, s.case_retention_days,
                                                     s.audit_retention_days))
        return {"jobs": rep.jobs_deleted, "cases": rep.case_rows_scrubbed,
                "audit": rep.audit_rows_deleted}

    return app


_app: Celery | None = None


def get_celery_app(settings: PlatformSettings | None = None) -> Celery:
    global _app
    if _app is None or settings is not None:
        _app = create_celery_app(settings or PlatformSettings.from_env())
    return _app


# Module attribute used by `celery -A ragoptima.orchestration.celery_app`
celery_app = get_celery_app()
