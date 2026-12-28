"""Job manager: the facade used by the API, the CLI and the Celery beat tasks."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ragoptima.observability.telemetry import Telemetry, get_telemetry
from ragoptima.orchestration.backends import JobBackend
from ragoptima.orchestration.jobs import JobStore
from ragoptima.persistence.platform_models import DEFAULT_TENANT
from ragoptima.security.audit import AuditLog
from ragoptima.settings import PlatformSettings

log = logging.getLogger("ragoptima.manager")

SpecValidator = Callable[[dict[str, Any]], None]


@dataclass
class Actor:
    id: str = "system"
    tenant_id: str = DEFAULT_TENANT
    role: str = "system"
    request_id: str = ""
    ip: str = ""


@dataclass
class RecoveryReport:
    requeued: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    paused: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    redispatched: list[str] = field(default_factory=list)


class JobManager:
    def __init__(self, store: JobStore, backend: JobBackend, settings: PlatformSettings,
                 audit: AuditLog | None = None, validate_spec: SpecValidator | None = None,
                 telemetry: Telemetry | None = None) -> None:
        self.store = store
        self.backend = backend
        self.settings = settings
        self.audit = audit
        self.validate_spec = validate_spec
        self.telemetry = telemetry or get_telemetry()

    def _audit(self, actor: Actor, action: str, job: dict[str, Any] | None = None,
               job_id: str = "", outcome: str = "success", details: dict[str, Any] | None = None
               ) -> None:
        if self.audit is None:
            return
        self.audit.safe_record(
            tenant_id=actor.tenant_id, actor=actor.id, role=actor.role, action=action,
            resource_type="job", resource_id=(job or {}).get("id", job_id), outcome=outcome,
            request_id=actor.request_id, ip=actor.ip, details=details or {})

    # ------------------------------------------------------------------ commands
    def submit(self, actor: Actor, spec: dict[str, Any], idempotency_key: str | None = None
               ) -> tuple[dict[str, Any], bool]:
        """Create (or return the existing) job and hand it to the backend.

        Without an ``idempotency_key`` every call is a new job. With one, repeating the same
        request returns the original job and does not enqueue anything."""
        if self.validate_spec is not None:
            self.validate_spec(spec)
        key = idempotency_key or f"auto-{uuid.uuid4().hex}"
        job, created = self.store.submit(
            actor.tenant_id, spec, key, submitted_by=actor.id,
            max_attempts=self.settings.job_max_attempts,
            max_queued=self.settings.max_queued_jobs_per_tenant)
        if created:
            self.telemetry.jobs_submitted.add(1, {"backend": self.backend.name})
            self._audit(actor, "job.submit", job, details={
                "idempotency_key": key, "algorithm": spec.get("algorithm"),
                "backend": self.backend.name})
            self.backend.dispatch(job["id"])
            job = self.store.get(job["id"])
        return job, created

    def pause(self, actor: Actor, job_id: str) -> dict[str, Any]:
        self._check_pausable(job_id, actor.tenant_id)
        job = self.store.request_pause(job_id, actor.tenant_id)
        self._audit(actor, "job.pause", job)
        return job

    def _check_pausable(self, job_id: str, tenant_id: str | None) -> None:
        from ragoptima.orchestration.jobs import InvalidTransition

        spec = self.store.spec(job_id)
        self.store.get(job_id, tenant_id)
        if spec.get("algorithm") == "grid":
            raise InvalidTransition(
                "grid searches keep no checkpoint and cannot be paused; cancel and resubmit, "
                "or use random/tpe/nsga2")

    def resume(self, actor: Actor, job_id: str) -> dict[str, Any]:
        before = self.store.get(job_id, actor.tenant_id)
        job = self.store.resume(job_id, actor.tenant_id)
        self._audit(actor, "job.resume", job)
        if before["status"] == "paused" and job["status"] == "queued":
            self.backend.dispatch(job["id"])
            job = self.store.get(job["id"])
        return job

    def cancel(self, actor: Actor, job_id: str) -> dict[str, Any]:
        job = self.store.request_cancel(job_id, actor.tenant_id)
        self._audit(actor, "job.cancel", job)
        return job

    # ------------------------------------------------------------------ queries
    def get(self, job_id: str, tenant_id: str | None) -> dict[str, Any]:
        return self.store.get(job_id, tenant_id)

    def list_jobs(self, tenant_id: str | None, status: str | None = None, limit: int = 50,
                  offset: int = 0) -> tuple[int, list[dict[str, Any]]]:
        return self.store.list_jobs(tenant_id, status, limit, offset)

    # ------------------------------------------------------------------ recovery
    def recover(self, redispatch_queued_older_than: float | None = None) -> RecoveryReport:
        """Reclaim jobs whose worker stopped heart-beating; optionally re-deliver queued jobs
        whose broker message may have been lost (duplicates are harmless: claims are atomic)."""
        rep = RecoveryReport()
        sys_actor = Actor(id="system:recovery")
        for job in self.store.stale_running(self.settings.job_lease_seconds):
            new = self.store.reclaim_if_stale(
                job["id"], self.settings.job_lease_seconds,
                f"worker {job['lease_owner']} stopped heart-beating (lease expired)")
            if new is None:
                continue
            bucket = {"queued": rep.requeued, "failed": rep.failed, "paused": rep.paused,
                      "cancelled": rep.cancelled}[new["status"]]
            bucket.append(new["id"])
            self.telemetry.job_recoveries.add(1, {"to": new["status"]})
            sys_actor.tenant_id = new["tenant_id"]
            self._audit(sys_actor, "job.recovered", new, details={"to": new["status"]})
            if new["status"] == "queued":
                self.backend.dispatch(new["id"])
        if redispatch_queued_older_than is not None:
            for jid in self.store.queued_ids(redispatch_queued_older_than):
                if jid not in rep.requeued:
                    self.backend.dispatch(jid)
                    rep.redispatched.append(jid)
        if rep.requeued or rep.failed or rep.redispatched:
            log.warning("recovery: %s", rep)
        return rep
