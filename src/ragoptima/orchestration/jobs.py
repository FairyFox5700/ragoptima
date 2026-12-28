r"""Job state machine and persistent job store.

Status machine (``control`` carries a *requested* transition for a running job)::

    queued --claim--> running --> succeeded | failed | cancelled | paused
       ^                 |  \--retry/recover--> queued
       |                 `-- control=pause|cancel (cooperative, honoured after the current trial)
    paused --resume--> queued
    queued|paused --cancel--> cancelled

The store is the single source of truth. Celery/Redis (or a thread) only *delivers* job ids; a
delivered id whose job is no longer ``queued`` is a no-op, so broker redelivery, duplicate sends
and visibility-timeout replays cannot run an experiment twice.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from ragoptima.clock import Clock, aware, utcnow
from ragoptima.persistence.db import Database
from ragoptima.persistence.platform_models import DEFAULT_TENANT, JobRow, ResourceOwnerRow


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
ALLOWED: dict[JobStatus, set[JobStatus]] = {
    JobStatus.QUEUED: {JobStatus.RUNNING, JobStatus.PAUSED, JobStatus.CANCELLED},
    JobStatus.RUNNING: {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED,
                        JobStatus.PAUSED, JobStatus.QUEUED},
    JobStatus.PAUSED: {JobStatus.QUEUED, JobStatus.CANCELLED},
    JobStatus.SUCCEEDED: set(), JobStatus.FAILED: set(), JobStatus.CANCELLED: set(),
}


def can_transition(a: JobStatus, b: JobStatus) -> bool:
    return b in ALLOWED[a]


class JobError(Exception):
    """Base class; ``status``/``code`` map directly to the API error shape."""

    status = 400
    code = "job_error"


class JobNotFound(JobError):
    status, code = 404, "not_found"


class InvalidTransition(JobError):
    status, code = 409, "invalid_transition"


class IdempotencyConflict(JobError):
    status, code = 409, "idempotency_conflict"


class QueueFull(JobError):
    status, code = 429, "queue_full"


class LeaseLost(JobError):
    """The worker no longer owns the job (it was recovered/reassigned): stop immediately."""

    status, code = 409, "lease_lost"


def spec_fingerprint(spec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()


def job_dict(r: JobRow) -> dict[str, Any]:
    status = r.status
    display = status
    if status == JobStatus.RUNNING and r.control == "pause":
        display = "pausing"
    elif status == JobStatus.RUNNING and r.control == "cancel":
        display = "cancelling"

    def iso(d: datetime | None) -> str | None:
        d = aware(d)
        return d.isoformat() if d else None

    return {
        "id": r.id, "tenant_id": r.tenant_id, "kind": r.kind, "status": status,
        "display_status": display, "control": r.control, "study_id": r.study_id,
        "attempt": r.attempt, "max_attempts": r.max_attempts, "progress": r.progress_json or {},
        "result": r.result_json, "error": r.error, "idempotency_key": r.idempotency_key,
        "submitted_by": r.submitted_by, "lease_owner": r.lease_owner,
        "created_at": iso(r.created_at), "updated_at": iso(r.updated_at),
        "started_at": iso(r.started_at), "finished_at": iso(r.finished_at),
        "heartbeat_at": iso(r.heartbeat_at),
    }


@dataclass
class ClaimResult:
    outcome: str  # claimed | not_runnable | deferred | missing
    job: dict[str, Any] | None = None


class JobStore:
    def __init__(self, db: Database, clock: Clock = utcnow) -> None:
        self.db = db
        self.clock = clock

    # ------------------------------------------------------------ create / read
    def submit(self, tenant_id: str, spec: dict[str, Any], idempotency_key: str,
               submitted_by: str = "", max_attempts: int = 3,
               max_queued: int | None = None) -> tuple[dict[str, Any], bool]:
        """Insert a job. Returns ``(job, created)``; a repeated key returns the original job
        (``created=False``) unless the spec differs, which is a conflict."""
        fp = spec_fingerprint(spec)
        existing = self._by_key(tenant_id, idempotency_key)
        if existing is not None:
            return self._same_or_conflict(existing, fp), False
        if max_queued is not None:
            with self.db.session() as ses:
                queued = ses.scalar(select(func.count()).select_from(JobRow).where(
                    JobRow.tenant_id == tenant_id, JobRow.status == JobStatus.QUEUED)) or 0
            if queued >= max_queued:
                raise QueueFull(f"tenant {tenant_id!r} already has {queued} queued jobs "
                                f"(limit {max_queued})")
        now = self.clock()
        try:
            with self.db.session() as ses:
                row = JobRow(tenant_id=tenant_id, idempotency_key=idempotency_key,
                             spec_json={**spec, "_fingerprint": fp}, status=JobStatus.QUEUED,
                             max_attempts=max_attempts, submitted_by=submitted_by,
                             created_at=now, updated_at=now, progress_json={})
                ses.add(row)
                ses.flush()
                return job_dict(row), True
        except IntegrityError:  # lost a race with an identical submit
            existing = self._by_key(tenant_id, idempotency_key)
            if existing is None:
                raise
            return self._same_or_conflict(existing, fp), False

    @staticmethod
    def _same_or_conflict(existing: dict[str, Any], fp: str) -> dict[str, Any]:
        if existing["_fp"] != fp:
            raise IdempotencyConflict("idempotency key was already used with a different request")
        existing.pop("_fp")
        return existing

    def _by_key(self, tenant_id: str, key: str) -> dict[str, Any] | None:
        with self.db.session() as ses:
            row = ses.scalar(select(JobRow).where(JobRow.tenant_id == tenant_id,
                                                  JobRow.idempotency_key == key))
            if row is None:
                return None
            d = job_dict(row)
            d["_fp"] = (row.spec_json or {}).get("_fingerprint")
            return d

    def get(self, job_id: str, tenant_id: str | None = None) -> dict[str, Any]:
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None or (tenant_id is not None and row.tenant_id != tenant_id):
                raise JobNotFound(f"job {job_id!r} not found")
            return job_dict(row)

    def spec(self, job_id: str) -> dict[str, Any]:
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None:
                raise JobNotFound(f"job {job_id!r} not found")
            return {k: v for k, v in row.spec_json.items() if not k.startswith("_")}

    def list_jobs(self, tenant_id: str | None = None, status: str | None = None, limit: int = 50,
             offset: int = 0) -> tuple[int, list[dict[str, Any]]]:
        q = select(JobRow)
        cq = select(func.count()).select_from(JobRow)
        if tenant_id is not None:
            q, cq = q.where(JobRow.tenant_id == tenant_id), cq.where(JobRow.tenant_id == tenant_id)
        if status:
            q, cq = q.where(JobRow.status == status), cq.where(JobRow.status == status)
        q = q.order_by(JobRow.created_at.desc(), JobRow.id).limit(limit).offset(offset)
        with self.db.session() as ses:
            return int(ses.scalar(cq) or 0), [job_dict(r) for r in ses.scalars(q).all()]

    def counts_by_status(self) -> dict[str, int]:
        with self.db.session() as ses:
            rows = ses.execute(select(JobRow.status, func.count()).group_by(JobRow.status)).all()
        return {s: int(n) for s, n in rows}

    # ------------------------------------------------------------ claim / run
    def claim(self, job_id: str, owner: str, max_running: int,
              max_running_per_tenant: int) -> ClaimResult:
        """Atomically move ``queued -> running`` if the concurrency limits allow it.

        ``not_runnable``: the job is not queued (already running/finished/paused) - drop the
        message. ``deferred``: limits reached - the caller should retry later.
        """
        now = self.clock()
        with self.db.session() as ses:
            if ses.bind is not None and ses.bind.dialect.name == "postgresql":
                # serialise claim decisions so the limits cannot be raced past
                ses.execute(text("SELECT pg_advisory_xact_lock(727001)"))
            row = ses.get(JobRow, job_id)
            if row is None:
                return ClaimResult("missing")
            if row.status != JobStatus.QUEUED:
                return ClaimResult("not_runnable", job_dict(row))
            # The limit check lives *inside* the UPDATE so it is one atomic statement even on
            # SQLite (no advisory locks there); PostgreSQL additionally serialises via the lock.
            running_sq = select(func.count()).select_from(JobRow).where(
                JobRow.status == JobStatus.RUNNING).scalar_subquery()
            running_t_sq = select(func.count()).select_from(JobRow).where(
                JobRow.status == JobStatus.RUNNING,
                JobRow.tenant_id == row.tenant_id).scalar_subquery()
            res = ses.execute(update(JobRow).where(
                JobRow.id == job_id, JobRow.status == JobStatus.QUEUED,
                running_sq < max_running, running_t_sq < max_running_per_tenant).values(
                status=JobStatus.RUNNING, attempt=JobRow.attempt + 1, lease_owner=owner,
                heartbeat_at=now, updated_at=now, started_at=func.coalesce(JobRow.started_at, now),
                control="none", error=None))
            if res.rowcount != 1:  # type: ignore[attr-defined]
                ses.refresh(row)
                if row.status != JobStatus.QUEUED:
                    return ClaimResult("not_runnable", job_dict(row))
                return ClaimResult("deferred", job_dict(row))
            ses.flush()
            ses.refresh(row)
            return ClaimResult("claimed", job_dict(row))

    def heartbeat(self, job_id: str, owner: str, progress: dict[str, Any] | None = None,
                  study_id: str | None = None) -> str:
        """Renew the lease and return the pending ``control`` request. Raises
        :class:`LeaseLost` when the job was taken away from this worker."""
        now = self.clock()
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None or row.status != JobStatus.RUNNING or row.lease_owner != owner:
                raise LeaseLost(f"job {job_id} is no longer leased to {owner}")
            # Only write what the caller supplied: the background heartbeat thread must never
            # overwrite progress/study written concurrently by the trial callback.
            vals: dict[str, Any] = {"heartbeat_at": now, "updated_at": now}
            if progress is not None:
                vals["progress_json"] = progress
            if study_id:
                vals["study_id"] = study_id
            ses.execute(update(JobRow).where(JobRow.id == job_id, JobRow.lease_owner == owner)
                        .values(**vals))
            return str(row.control)

    def set_study(self, job_id: str, study_id: str) -> None:
        """Record the job's study and make the job's tenant its owner (tenant isolation)."""
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None:
                raise JobNotFound(f"job {job_id!r} not found")
            row.study_id = study_id
            if ses.get(ResourceOwnerRow, ("study", study_id)) is None:
                ses.add(ResourceOwnerRow(resource_type="study", resource_id=study_id,
                                         tenant_id=row.tenant_id))

    def _finish(self, job_id: str, owner: str | None, to: JobStatus, *, result: dict[str, Any] | None,
                error: str | None, clear_lease: bool = True, **extra: Any) -> dict[str, Any]:
        now = self.clock()
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None:
                raise JobNotFound(f"job {job_id!r} not found")
            if owner is not None and row.lease_owner != owner:
                raise LeaseLost(f"job {job_id} is no longer leased to {owner}")
            if not can_transition(JobStatus(row.status), to):
                raise InvalidTransition(f"cannot move job from {row.status} to {to.value}")
            vals: dict[str, Any] = {"status": to, "updated_at": now, "control": "none",
                                    "error": error, **extra}
            if result is not None:
                vals["result_json"] = result
            if to in TERMINAL:
                vals["finished_at"] = now
            if clear_lease:
                vals["lease_owner"] = None
            ses.execute(update(JobRow).where(JobRow.id == job_id).values(**vals))
            ses.flush()
            ses.refresh(row)
            return job_dict(row)

    def succeed(self, job_id: str, owner: str, result: dict[str, Any]) -> dict[str, Any]:
        return self._finish(job_id, owner, JobStatus.SUCCEEDED, result=result, error=None)

    def fail(self, job_id: str, owner: str | None, error: str) -> dict[str, Any]:
        return self._finish(job_id, owner, JobStatus.FAILED, result=None, error=error[:4000])

    def mark_cancelled(self, job_id: str, owner: str | None, result: dict[str, Any] | None = None
                       ) -> dict[str, Any]:
        return self._finish(job_id, owner, JobStatus.CANCELLED, result=result, error=None)

    def mark_paused(self, job_id: str, owner: str | None) -> dict[str, Any]:
        return self._finish(job_id, owner, JobStatus.PAUSED, result=None, error=None)

    def requeue(self, job_id: str, owner: str | None, error: str | None,
                refund_attempt: bool = False) -> dict[str, Any]:
        """Back to ``queued`` for a retry (the study checkpoint is kept). ``refund_attempt``
        gives the attempt back (graceful shutdown is not the job's fault)."""
        extra: dict[str, Any] = {"attempt": JobRow.attempt - 1} if refund_attempt else {}
        return self._finish(job_id, owner, JobStatus.QUEUED, result=None,
                            error=error[:4000] if error else None, **extra)

    # ------------------------------------------------------------ user control
    def request_pause(self, job_id: str, tenant_id: str | None) -> dict[str, Any]:
        return self._control(job_id, tenant_id, "pause")

    def request_cancel(self, job_id: str, tenant_id: str | None) -> dict[str, Any]:
        return self._control(job_id, tenant_id, "cancel")

    def _control(self, job_id: str, tenant_id: str | None, action: str) -> dict[str, Any]:
        cur = self.get(job_id, tenant_id)
        st = JobStatus(cur["status"])
        if st == JobStatus.RUNNING:
            if cur["control"] == "cancel" or (action == "pause" and cur["control"] == "pause"):
                return cur  # already requested
            with self.db.session() as ses:
                ses.execute(update(JobRow).where(JobRow.id == job_id,
                                                 JobRow.status == JobStatus.RUNNING)
                            .values(control=action, updated_at=self.clock()))
            return self.get(job_id)
        target = JobStatus.PAUSED if action == "pause" else JobStatus.CANCELLED
        if st == target:
            return cur
        if not can_transition(st, target):
            raise InvalidTransition(f"cannot {action} a job that is {st.value}")
        return self._finish(job_id, None, target, result=None, error=None)

    def resume(self, job_id: str, tenant_id: str | None) -> dict[str, Any]:
        cur = self.get(job_id, tenant_id)
        if cur["status"] == JobStatus.RUNNING and cur["control"] == "pause":
            # pause not yet honoured: just withdraw the request
            with self.db.session() as ses:
                ses.execute(update(JobRow).where(JobRow.id == job_id).values(control="none"))
            return self.get(job_id)
        if cur["status"] == JobStatus.QUEUED:
            return cur
        if cur["status"] != JobStatus.PAUSED:
            raise InvalidTransition(f"cannot resume a job that is {cur['status']}")
        # a user-initiated resume starts a fresh retry budget: pausing must not eat into
        # the attempts reserved for transient failures
        return self._finish(job_id, None, JobStatus.QUEUED, result=None, error=None, attempt=0)

    # ------------------------------------------------------------ recovery / retention
    def stale_running(self, lease_seconds: float) -> list[dict[str, Any]]:
        cutoff = self.clock() - timedelta(seconds=lease_seconds)
        with self.db.session() as ses:
            rows = ses.scalars(select(JobRow).where(JobRow.status == JobStatus.RUNNING)).all()
            return [job_dict(r) for r in rows
                    if (aware(r.heartbeat_at) or aware(r.created_at)) < cutoff]  # type: ignore[operator]

    def queued_ids(self, older_than_seconds: float | None = None) -> list[str]:
        q = select(JobRow.id, JobRow.updated_at).where(JobRow.status == JobStatus.QUEUED)
        with self.db.session() as ses:
            rows = ses.execute(q.order_by(JobRow.created_at)).all()
        if older_than_seconds is None:
            return [str(i) for i, _ in rows]
        cutoff = self.clock() - timedelta(seconds=older_than_seconds)
        return [str(i) for i, u in rows if (aware(u) or cutoff) <= cutoff]

    def reclaim_if_stale(self, job_id: str, lease_seconds: float, reason: str
                         ) -> dict[str, Any] | None:
        """Take a running job away from a dead worker - atomically re-checking staleness so a
        worker that just heartbeated is never robbed. Honours a pending pause/cancel."""
        now = self.clock()
        with self.db.session() as ses:
            row = ses.get(JobRow, job_id)
            if row is None or row.status != JobStatus.RUNNING:
                return None
            hb = aware(row.heartbeat_at) or aware(row.created_at)
            if hb is not None and hb >= now - timedelta(seconds=lease_seconds):
                return None
            if row.control == "cancel":
                to, err = JobStatus.CANCELLED, None
            elif row.control == "pause":
                to, err = JobStatus.PAUSED, None
            elif row.attempt >= row.max_attempts:
                to, err = JobStatus.FAILED, f"{reason}; attempts exhausted ({row.attempt})"
            else:
                to, err = JobStatus.QUEUED, reason
            vals: dict[str, Any] = {"status": to, "updated_at": now, "control": "none",
                                    "lease_owner": None, "error": err}
            if to in TERMINAL:
                vals["finished_at"] = now
            ses.execute(update(JobRow).where(JobRow.id == job_id,
                                             JobRow.status == JobStatus.RUNNING).values(**vals))
            ses.flush()
            ses.refresh(row)
            return job_dict(row)

    def purge_finished(self, older_than: datetime) -> int:
        with self.db.session() as ses:
            res = ses.execute(delete(JobRow).where(
                JobRow.status.in_([s.value for s in TERMINAL]),
                JobRow.finished_at < older_than))
            return int(getattr(res, "rowcount", 0) or 0)


_ = DEFAULT_TENANT
