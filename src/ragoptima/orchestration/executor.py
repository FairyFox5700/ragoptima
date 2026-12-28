"""Job executor: runs one attempt of one job, safely.

Guarantees
----------
* **Idempotent**: the first thing it does is an atomic ``queued -> running`` claim; a duplicate
  delivery of the same job id (broker redelivery, double send) finds a non-queued job and
  returns ``NOT_RUNNABLE`` without touching anything.
* **Bounded**: the claim also enforces the global and per-tenant concurrent-job limits
  (``DEFERRED`` -> try again later).
* **Checkpointed**: every trial is persisted by the optimization service (application DB +
  Optuna storage) before the next one starts, so a pause, retry or crash resumes with
  ``OptimizationService.resume_study`` and never re-runs completed trials.
* **Cooperative control**: after each trial the worker renews its lease and reads the requested
  ``control`` (pause/cancel). A trial in flight is allowed to finish.
* **Recoverable**: a heartbeat thread keeps the lease alive during long trials; if the process
  dies the lease expires and :class:`~ragoptima.orchestration.manager.JobManager.recover`
  re-queues the job.
* **Holdout safety**: a study whose holdout evaluation already exists is never re-finalised
  (that would be a second look at the holdout); the job fails with an explanatory error.
* **Grid search is not resumable** (the grid engine keeps no state); a retried grid job starts a
  fresh study and marks the partial one ``superseded``.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import ValidationError

from ragoptima.catalog.errors import DomainError
from ragoptima.observability.telemetry import Telemetry, get_telemetry
from ragoptima.optimization.engine import Algorithm
from ragoptima.orchestration.jobs import JobStatus, JobStore, LeaseLost
from ragoptima.security.audit import AuditLog
from ragoptima.service import OptimizationService, OptimizationSpec
from ragoptima.settings import PlatformSettings
from ragoptima.targets import TargetSelection

log = logging.getLogger("ragoptima.executor")

ServiceFactory = Callable[[], OptimizationService]
# (tenant id, default service, selection) -> service bound to the registered application /
# dataset / search space named by the job's spec
TargetResolver = Callable[[str, OptimizationService, TargetSelection], OptimizationService]


class Outcome(StrEnum):
    FINISHED = "finished"        # reached succeeded/failed/cancelled/paused
    NOT_RUNNABLE = "not_runnable"  # duplicate/stale delivery: nothing done
    DEFERRED = "deferred"        # concurrency limit: redeliver later
    RETRY = "retry"              # transient failure, job re-queued: redeliver after countdown
    LOST = "lost"                # lease taken over by another worker
    INTERRUPTED = "interrupted"  # process is shutting down: job re-queued, resumes elsewhere/later


@dataclass
class RunReport:
    outcome: Outcome
    job: dict[str, Any] | None = None
    countdown: float = 0.0


def default_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class JobExecutor:
    def __init__(self, store: JobStore, service_factory: ServiceFactory,
                 settings: PlatformSettings, audit: AuditLog | None = None,
                 telemetry: Telemetry | None = None, owner: str | None = None,
                 target_resolver: TargetResolver | None = None) -> None:
        self.store = store
        self.target_resolver = target_resolver
        self.service_factory = service_factory
        self.settings = settings
        self.audit = audit
        self.telemetry = telemetry or get_telemetry()
        self.owner = owner or default_owner()
        self._stop = threading.Event()

    def request_stop(self) -> None:
        """Graceful shutdown: running jobs stop after their current trial and are re-queued
        (their checkpoint is kept, the attempt is refunded) instead of blocking process exit."""
        self._stop.set()

    # ------------------------------------------------------------------ public
    def run(self, job_id: str) -> RunReport:
        claim = self.store.claim(job_id, self.owner, self.settings.max_concurrent_jobs,
                                 self.settings.max_concurrent_jobs_per_tenant)
        if claim.outcome in ("missing", "not_runnable"):
            log.info("job %s: delivery ignored (%s)", job_id, claim.outcome)
            return RunReport(Outcome.NOT_RUNNABLE, claim.job)
        if claim.outcome == "deferred":
            return RunReport(Outcome.DEFERRED, claim.job, countdown=5.0)
        job = claim.job
        assert job is not None
        started = time.monotonic()
        stop_hb = threading.Event()
        lost = threading.Event()
        hb = threading.Thread(target=self._heartbeat_loop, args=(job_id, stop_hb, lost),
                              name=f"hb-{job_id[:8]}", daemon=True)
        hb.start()
        try:
            with self.telemetry.span("job.run", job_id=job_id, tenant_id=job["tenant_id"],
                                     attempt=job["attempt"]):
                report = self._execute(job, lost)
        except LeaseLost:
            log.warning("job %s: lease lost, abandoning this attempt", job_id)
            report = RunReport(Outcome.LOST)
        except Exception as e:  # noqa: BLE001 - classification below
            report = self._handle_failure(job, e)
        finally:
            stop_hb.set()
            hb.join(timeout=5)
            self.telemetry.job_duration.record(time.monotonic() - started,
                                               {"kind": job["kind"]})
        return report

    # ------------------------------------------------------------------ internals
    def _heartbeat_loop(self, job_id: str, stop: threading.Event, lost: threading.Event) -> None:
        while not stop.wait(self.settings.job_heartbeat_seconds):
            try:
                self.store.heartbeat(job_id, self.owner)
            except LeaseLost:
                lost.set()
                return
            except Exception:  # noqa: BLE001 - transient DB hiccup; the lease is long enough
                log.warning("heartbeat for %s failed", job_id, exc_info=True)

    def _execute(self, job: dict[str, Any], lost: threading.Event) -> RunReport:
        job_id = job["id"]
        spec = OptimizationSpec.model_validate(self.store.spec(job_id))
        svc = self.service_factory()
        try:
            if spec.target is not None and not spec.target.is_empty():
                if self.target_resolver is None:
                    raise ValueError("this worker cannot resolve registered applications, "
                                     "datasets or search spaces (no catalog configured)")
                # a fresh adapter per attempt, built for the job's own tenant
                svc = self.target_resolver(job["tenant_id"], svc, spec.target)
            return self._execute_with(job, lost, spec, svc)
        finally:
            closer = getattr(svc, "close", None)
            if callable(closer):
                closer()

    def _execute_with(self, job: dict[str, Any], lost: threading.Event,
                      spec: OptimizationSpec, svc: OptimizationService) -> RunReport:
        job_id = job["id"]
        state: dict[str, Any] = {"paused": False, "cancelled": False, "n": 0, "best": None}

        def on_trial(ev: dict[str, Any]) -> None:
            state["n"] += 1
            score = ev.get("score")
            if isinstance(score, (int, float)) and (state["best"] is None or score > state["best"]):
                state["best"] = score
            self.telemetry.trials.add(1, {"state": ev.get("state", "unknown")})
            progress = {"trials_this_attempt": state["n"], "last_trial": ev.get("number"),
                        "last_state": ev.get("state"), "best_score_this_attempt": state["best"]}
            if lost.is_set():
                svc.cancel()
                raise LeaseLost("heartbeat reported the lease was lost")
            control = self.store.heartbeat(job_id, self.owner, progress=progress)
            if control == "cancel":
                state["cancelled"] = True
                svc.cancel()
            elif control == "pause":
                state["paused"] = True
                svc.cancel()
            if self._stop.is_set():
                state["interrupted"] = True
                svc.cancel()

        def on_study(study_id: str) -> None:
            self.store.set_study(job_id, study_id)

        study_id = job["study_id"]
        done = self._already_done(svc, job) if study_id else None
        if done is not None:
            return done
        resume_id = self._resumable_study(svc, job) if study_id else None
        if study_id and resume_id is None:
            # not resumable (grid / no baseline): previous partial study is superseded
            svc.repo.set_study_status(study_id, "superseded", stop_reason="superseded_by_retry")
            log.info("job %s: study %s superseded; starting a fresh study", job_id, study_id)
        if resume_id:
            result = svc.resume_study(resume_id, on_trial=on_trial)
        else:
            result = svc.run_optimization(spec, on_trial=on_trial, on_study_created=on_study)

        out = result.model_dump(mode="json")
        sid = result.study_id
        if result.status == "cancelled" and state["paused"] and not state["cancelled"]:
            svc.repo.set_study_status(sid, "paused", stop_reason="paused")
            final = self.store.mark_paused(job_id, self.owner)
            self._audit(final, "job.paused")
        elif result.status == "cancelled" and state.get("interrupted") and not state["cancelled"]:
            svc.repo.set_study_status(sid, "paused", stop_reason="interrupted")
            final = self.store.requeue(job_id, self.owner, "interrupted by worker shutdown",
                                       refund_attempt=True)
            self._audit(final, "job.interrupted")
            return RunReport(Outcome.INTERRUPTED, final)
        elif result.status == "cancelled":
            final = self.store.mark_cancelled(job_id, self.owner, result=out)
            self._finished(final, "cancelled")
        else:
            final = self.store.succeed(job_id, self.owner, out)
            self._finished(final, "succeeded")
        return RunReport(Outcome.FINISHED, final)

    def _resumable_study(self, svc: OptimizationService, job: dict[str, Any]) -> str | None:
        study_id: str = job["study_id"]
        try:
            study = svc.repo.get_study(study_id)
        except KeyError:
            return None
        if study["algorithm"] == Algorithm.GRID.value:
            return None  # the grid engine keeps no state; resuming would repeat trials
        if not svc.repo.list_evaluations(study_id=study_id, kind="baseline"):
            return None
        return study_id

    def _already_done(self, svc: OptimizationService, job: dict[str, Any]) -> RunReport | None:
        """Handle the crash-after-completion / holdout-consumed corner cases."""
        study_id: str = job["study_id"]
        try:
            study = svc.repo.get_study(study_id)
        except KeyError:
            return None
        if study["status"] == "completed":
            summary = study.get("summary") or {}
            final = self.store.succeed(job["id"], self.owner, {
                "study_id": study_id, "status": "completed", "recovered": True,
                "stop_reason": study.get("stop_reason"),
                "holdout_improvement": summary.get("holdout_improvement")})
            self._finished(final, "succeeded")
            return RunReport(Outcome.FINISHED, final)
        if svc.repo.list_evaluations(study_id=study_id, kind="holdout"):
            msg = (f"study {study_id} already consumed its holdout evaluation but did not finish; "
                   "refusing to re-evaluate the holdout. Review the study manually.")
            svc.repo.set_study_status(study_id, "failed", stop_reason="holdout_consumed")
            final = self.store.fail(job["id"], self.owner, msg)
            self._finished(final, "failed")
            return RunReport(Outcome.FINISHED, final)
        return None

    def _handle_failure(self, job: dict[str, Any], exc: Exception) -> RunReport:
        job_id = job["id"]
        permanent = isinstance(exc, (ValueError, ValidationError, DomainError))
        msg = f"{type(exc).__name__}: {exc}"
        log.warning("job %s attempt %s failed (%s): %s", job_id, job["attempt"],
                    "permanent" if permanent else "transient", msg)
        try:
            if not permanent and job["attempt"] < job["max_attempts"]:
                countdown = self.settings.job_retry_backoff_seconds * 2 ** (job["attempt"] - 1)
                final = self.store.requeue(job_id, self.owner, msg)
                self.telemetry.job_retries.add(1)
                self._audit(final, "job.retry", {"attempt": job["attempt"], "error": msg})
                return RunReport(Outcome.RETRY, final, countdown=countdown)
            final = self.store.fail(job_id, self.owner, msg)
            if job.get("study_id"):
                self._mark_study_failed(job["study_id"])
            self._finished(final, "failed")
            return RunReport(Outcome.FINISHED, final)
        except LeaseLost:
            return RunReport(Outcome.LOST)

    def _mark_study_failed(self, study_id: str) -> None:
        try:
            svc = self.service_factory()
            svc.repo.set_study_status(study_id, "failed", stop_reason="job_failed")
        except Exception:  # noqa: BLE001
            log.warning("could not mark study %s failed", study_id, exc_info=True)

    def _finished(self, job: dict[str, Any], status: str) -> None:
        self.telemetry.jobs_finished.add(1, {"status": status})
        self._audit(job, f"job.{status}")

    def _audit(self, job: dict[str, Any], action: str, details: dict[str, Any] | None = None) -> None:
        if self.audit is not None:
            self.audit.safe_record(tenant_id=job["tenant_id"], actor="system:worker",
                                   role="system", action=action, resource_type="job",
                                   resource_id=job["id"],
                                   details={"study_id": job.get("study_id"), **(details or {})})


_ = JobStatus
