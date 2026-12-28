"""PII / secret redaction and retention seams.

Two seams, both pluggable:

* :class:`Redactor` - applied to audit details and log records (and available to connectors /
  persistence hooks). The default :class:`RegexRedactor` masks e-mail addresses, phone numbers,
  US SSNs, payment-card numbers (Luhn-checked), IPv4 addresses and bearer/API-key looking
  tokens, and masks the *value* of any key that looks like a credential. It is a pragmatic
  baseline, NOT a compliance-grade DLP engine: swap in a real one (Presidio, a cloud DLP API)
  by passing ``redactor=`` to :func:`ragoptima.api.platform.install_platform`.
* :class:`RetentionPolicy` / :func:`apply_retention` - delete old terminal jobs, *scrub* the
  free-text payload of old per-case results (immutable rows are rewritten through Core SQL,
  keeping ids and numeric metrics so aggregates stay reproducible) and optionally purge old
  audit rows. Every knob defaults to "keep forever".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import delete, select, update

from ragoptima.persistence.db import Database
from ragoptima.persistence.models import EvaluationRow, TrialCaseRow, TrialRow
from ragoptima.persistence.platform_models import AuditEventRow, JobRow

MASK = "[REDACTED]"
SCRUBBED = "[scrubbed]"
_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[-_]?key|authorization|credential|private[-_]?key|"
    r"cookie|bearer|connection[-_]?string|dsn)", re.IGNORECASE)


_NAME_LIST_KEY = re.compile(r"_(names|fields)$", re.IGNORECASE)


class Redactor(Protocol):
    def redact_text(self, text: str) -> str: ...

    def redact(self, obj: Any) -> Any: ...


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])\d{3,4}[ .-]\d{3,4}\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TOKEN = re.compile(r"\b(?:sk|pk|rk|ghp|xox[bap])[-_][A-Za-z0-9_-]{16,}\b|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")


class RegexRedactor:
    @staticmethod
    def _is_secret_key(key: Any) -> bool:
        # `secret_field_names: ["api_key"]` lists *names* (metadata), not secret values
        return (isinstance(key, str) and bool(_SENSITIVE_KEY.search(key))
                and not _NAME_LIST_KEY.search(key))

    def redact_text(self, text: str) -> str:
        out = _EMAIL.sub("[EMAIL]", text)
        out = _TOKEN.sub("[TOKEN]", out)
        out = _SSN.sub("[SSN]", out)
        out = _CARD.sub(lambda m: "[CARD]" if _luhn(re.sub(r"\D", "", m.group())) else m.group(), out)
        out = _PHONE.sub("[PHONE]", out)
        return _IPV4.sub("[IP]", out)

    def redact(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, Mapping):
            return {k: (MASK if self._is_secret_key(k) and v not in (None, "")
                        else self.redact(v)) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.redact(v) for v in obj]
        return obj


class NullRedactor:
    def redact_text(self, text: str) -> str:
        return text

    def redact(self, obj: Any) -> Any:
        return obj


def default_redactor(enabled: bool = True) -> Redactor:
    return RegexRedactor() if enabled else NullRedactor()


# ---------------------------------------------------------------------------- retention
@dataclass
class RetentionPolicy:
    job_days: int | None = None
    case_days: int | None = None
    audit_days: int | None = None


@dataclass
class RetentionReport:
    jobs_deleted: int = 0
    case_rows_scrubbed: int = 0
    evaluation_rows_scrubbed: int = 0
    audit_rows_deleted: int = 0
    dry_run: bool = False
    details: dict[str, Any] = field(default_factory=dict)


_KEEP_STR_KEYS = {"case_id", "id", "category", "partition"}


def scrub_payload(obj: Any, key: str | None = None) -> Any:
    """Keep ids and numbers/booleans, replace every other string. Marks the result."""
    if isinstance(obj, dict):
        out = {k: scrub_payload(v, k) for k, v in obj.items()}
        out["_retention_scrubbed"] = True
        return out
    if isinstance(obj, list):
        return [scrub_payload(v, key) for v in obj]
    if isinstance(obj, str):
        return obj if key in _KEEP_STR_KEYS else SCRUBBED
    return obj


def apply_retention(db: Database, policy: RetentionPolicy, now: datetime | None = None,
                    dry_run: bool = False) -> RetentionReport:
    now = now or datetime.now(UTC)
    rep = RetentionReport(dry_run=dry_run)
    with db.session() as ses:
        if policy.job_days:
            cutoff = now - timedelta(days=policy.job_days)
            ids = ses.scalars(select(JobRow.id).where(
                JobRow.status.in_(["succeeded", "failed", "cancelled"]),
                JobRow.finished_at < cutoff)).all()
            rep.jobs_deleted = len(ids)
            if ids and not dry_run:
                ses.execute(delete(JobRow).where(JobRow.id.in_(ids)))
        if policy.case_days:
            cutoff = now - timedelta(days=policy.case_days)
            trial_ids = ses.scalars(select(TrialRow.id).where(TrialRow.created_at < cutoff)).all()
            if trial_ids:
                rows = ses.execute(select(TrialCaseRow.id, TrialCaseRow.result_json).where(
                    TrialCaseRow.trial_id.in_(trial_ids))).all()
                for rid, payload in rows:
                    if isinstance(payload, dict) and payload.get("_retention_scrubbed"):
                        continue
                    rep.case_rows_scrubbed += 1
                    if not dry_run:
                        ses.execute(update(TrialCaseRow).where(TrialCaseRow.id == rid)
                                    .values(result_json=scrub_payload(payload)))
            erows = ses.execute(select(EvaluationRow.id, EvaluationRow.cases_json).where(
                EvaluationRow.created_at < cutoff)).all()
            for rid, cases in erows:
                if cases and not (isinstance(cases, list) and isinstance(cases[0], dict)
                                  and cases[0].get("_retention_scrubbed")):
                    rep.evaluation_rows_scrubbed += 1
                    if not dry_run:
                        ses.execute(update(EvaluationRow).where(EvaluationRow.id == rid)
                                    .values(cases_json=scrub_payload(cases)))
        if policy.audit_days:
            cutoff = now - timedelta(days=policy.audit_days)
            n = ses.scalars(select(AuditEventRow.id).where(AuditEventRow.ts < cutoff)).all()
            rep.audit_rows_deleted = len(n)
            if n and not dry_run:
                # Core DELETE bypasses the ORM append-only guard on purpose: this is the one
                # sanctioned way to drop audit rows. verify() treats the oldest survivor's
                # prev_hash as the new anchor.
                ses.execute(delete(AuditEventRow).where(AuditEventRow.id.in_(n)))
    return rep
