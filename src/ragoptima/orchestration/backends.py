"""Job delivery backends.

A backend only *delivers job ids* to an executor; all state lives in the job store. Three
implementations share one interface:

* :class:`InlineBackend` - synchronous local fallback: ``dispatch`` runs the job to a stop state
  in the caller's thread (no Redis, no worker, same code path and same guarantees).
* :class:`ThreadBackend` - bounded in-process thread pool (``max_concurrent_jobs`` workers);
  convenient for a single-node deployment without Redis. Queued work lives only in memory but
  the store is authoritative, so ``JobManager.recover`` re-dispatches after a restart.
* :class:`CeleryBackend` - production: publishes to Redis through Celery.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from ragoptima.orchestration.executor import JobExecutor, Outcome

log = logging.getLogger("ragoptima.backend")

MAX_INLINE_DEFERRALS = 3


class JobBackend(Protocol):
    name: str

    def dispatch(self, job_id: str, countdown: float = 0.0) -> None: ...

    def shutdown(self) -> None: ...


def run_to_completion(executor: JobExecutor, job_id: str,
                      sleep: Callable[[float], None] = time.sleep,
                      max_deferrals: int = MAX_INLINE_DEFERRALS) -> None:
    """Drive a job through retries/deferrals in the current thread."""
    deferrals = 0
    while True:
        report = executor.run(job_id)
        if report.outcome == Outcome.INTERRUPTED:
            return  # shutting down: the job is queued again; restart recovery re-delivers it
        if report.outcome == Outcome.RETRY:
            if report.countdown:
                sleep(report.countdown)
            continue
        if report.outcome == Outcome.DEFERRED:
            deferrals += 1
            if deferrals > max_deferrals:
                log.warning("job %s still deferred; leaving it queued for recovery", job_id)
                return
            sleep(report.countdown)
            continue
        return


class InlineBackend:
    name = "inline"

    def __init__(self, executor: JobExecutor, sleep: Callable[[float], None] = time.sleep) -> None:
        self.executor, self._sleep = executor, sleep

    def dispatch(self, job_id: str, countdown: float = 0.0) -> None:
        run_to_completion(self.executor, job_id, self._sleep)

    def shutdown(self) -> None:
        return None


class ThreadBackend:
    name = "thread"

    def __init__(self, executor: JobExecutor, workers: int,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.executor, self._sleep = executor, sleep
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ragoptima-job")
        self._timers: set[threading.Timer] = set()
        self._lock = threading.Lock()

    def dispatch(self, job_id: str, countdown: float = 0.0) -> None:
        if countdown > 0:
            t = threading.Timer(countdown, self._submit, args=(job_id,))
            t.daemon = True
            with self._lock:
                self._timers.add(t)
            t.start()
        else:
            self._submit(job_id)

    def _submit(self, job_id: str) -> None:
        self._pool.submit(self._run, job_id)

    def _run(self, job_id: str) -> None:
        try:
            run_to_completion(self.executor, job_id, self._sleep)
        except Exception:  # noqa: BLE001 - never kill the pool thread
            log.exception("job %s crashed the runner", job_id)

    def shutdown(self) -> None:
        with self._lock:
            for t in self._timers:
                t.cancel()
        self.executor.request_stop()          # running jobs stop after their current trial
        self._pool.shutdown(wait=True, cancel_futures=True)


class CeleryBackend:
    name = "celery"

    def __init__(self, celery_app: Any, queue: str) -> None:
        self.app, self.queue = celery_app, queue

    def dispatch(self, job_id: str, countdown: float = 0.0) -> None:
        self.app.send_task("ragoptima.run_job", args=[job_id], queue=self.queue,
                           countdown=countdown or None)

    def shutdown(self) -> None:
        return None
