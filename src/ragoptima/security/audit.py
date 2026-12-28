"""Append-only, hash-chained audit trail (one chain per tenant).

Each event stores ``prev_hash`` and ``hash = sha256(canonical(event) + prev_hash)``; changing or
removing a middle row breaks verification (:meth:`AuditLog.verify`). The ORM refuses UPDATE and
DELETE of audit rows; the only sanctioned removal is the retention purge, after which the oldest
surviving row's ``prev_hash`` is taken as the chain anchor.

Honest limits: the chain detects tampering by someone who can write to the database but cannot
recompute the whole chain *and* re-anchor it; it does not stop a DB superuser from rewriting
everything. Ship events to an external append-only store (WORM bucket/SIEM) for that guarantee.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from ragoptima.clock import Clock, utcnow
from ragoptima.persistence.db import Database
from ragoptima.persistence.platform_models import AuditEventRow
from ragoptima.security.pii import Redactor, default_redactor

log = logging.getLogger("ragoptima.audit")


def canonical_ts(dt: datetime) -> str:
    dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds")


def _digest(r: AuditEventRow) -> str:
    body = json.dumps({
        "tenant": r.tenant_id, "seq": r.seq, "ts": canonical_ts(r.ts), "actor": r.actor,
        "role": r.role, "action": r.action, "rtype": r.resource_type, "rid": r.resource_id,
        "outcome": r.outcome, "request_id": r.request_id, "ip": r.ip, "details": r.details_json,
        "prev": r.prev_hash}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def event_dict(r: AuditEventRow) -> dict[str, Any]:
    return {"id": r.id, "tenant_id": r.tenant_id, "seq": r.seq, "ts": canonical_ts(r.ts) + "Z",
            "actor": r.actor, "role": r.role, "action": r.action,
            "resource_type": r.resource_type, "resource_id": r.resource_id,
            "outcome": r.outcome, "request_id": r.request_id, "ip": r.ip,
            "details": r.details_json, "hash": r.hash}


@dataclass
class VerifyResult:
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


class AuditLog:
    def __init__(self, db: Database, redactor: Redactor | None = None,
                 clock: Clock = utcnow) -> None:
        self.db = db
        self.redactor = redactor or default_redactor(True)
        self.clock = clock

    def record(self, *, tenant_id: str, actor: str, action: str, role: str = "",
               resource_type: str = "", resource_id: str = "", outcome: str = "success",
               request_id: str = "", ip: str = "", details: dict[str, Any] | None = None
               ) -> dict[str, Any]:
        safe = self.redactor.redact(details or {})
        for attempt in range(12):
            try:
                with self.db.session() as ses:
                    if not self.db.is_sqlite:
                        # serialise appends per tenant chain (released at commit/rollback)
                        ses.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                                    {"k": f"audit:{tenant_id}"})
                    last = ses.scalar(select(AuditEventRow).where(
                        AuditEventRow.tenant_id == tenant_id).order_by(
                        AuditEventRow.seq.desc()).limit(1))
                    row = AuditEventRow(
                        tenant_id=tenant_id, seq=(last.seq + 1) if last else 1, ts=self.clock(),
                        actor=actor, role=role, action=action, resource_type=resource_type,
                        resource_id=resource_id, outcome=outcome, request_id=request_id,
                        ip=ip, details_json=safe, prev_hash=last.hash if last else "")
                    row.hash = _digest(row)
                    ses.add(row)
                    ses.flush()
                    return event_dict(row)
            except IntegrityError:  # concurrent writer took this seq: re-read the tail, retry
                if attempt == 11:
                    raise
                time.sleep(random.uniform(0.001, 0.02) * (attempt + 1))
        raise RuntimeError("unreachable")  # pragma: no cover

    def safe_record(self, **kw: Any) -> None:
        """Record without ever failing the caller; failures are logged loudly."""
        try:
            self.record(**kw)
        except Exception:  # noqa: BLE001
            log.exception("AUDIT WRITE FAILED action=%s tenant=%s", kw.get("action"),
                          kw.get("tenant_id"))

    def list_events(self, tenant_id: str | None, action: str | None = None,
                    actor: str | None = None, resource_id: str | None = None, limit: int = 50,
                    offset: int = 0) -> tuple[int, list[dict[str, Any]]]:
        q = select(AuditEventRow)
        cq = select(func.count()).select_from(AuditEventRow)
        for col, val in ((AuditEventRow.tenant_id, tenant_id), (AuditEventRow.action, action),
                         (AuditEventRow.actor, actor), (AuditEventRow.resource_id, resource_id)):
            if val is not None:
                q, cq = q.where(col == val), cq.where(col == val)
        q = q.order_by(AuditEventRow.ts.desc(), AuditEventRow.seq.desc()).limit(limit).offset(offset)
        with self.db.session() as ses:
            return int(ses.scalar(cq) or 0), [event_dict(r) for r in ses.scalars(q).all()]

    def verify(self, tenant_id: str) -> VerifyResult:
        with self.db.session() as ses:
            rows = ses.scalars(select(AuditEventRow).where(
                AuditEventRow.tenant_id == tenant_id).order_by(AuditEventRow.seq)).all()
            prev: AuditEventRow | None = None
            for r in rows:
                if _digest(r) != r.hash:
                    return VerifyResult(False, 0, r.seq, "event content does not match its hash")
                if prev is not None and (r.prev_hash != prev.hash or r.seq != prev.seq + 1):
                    return VerifyResult(False, 0, r.seq, "chain link broken (row removed or reordered)")
                prev = r
            return VerifyResult(True, len(rows))
