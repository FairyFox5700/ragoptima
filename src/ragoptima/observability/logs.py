"""Structured logging with request correlation and PII redaction.

``configure_logging`` installs a root handler (JSON lines when ``RAGOPTIMA_LOG_JSON=true``,
human-readable otherwise). Every record carries ``request_id`` / ``job_id`` from context
variables and is passed through the configured redactor, so e-mail addresses, tokens and
credential-looking values do not reach log aggregation.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from ragoptima.security.pii import Redactor, default_redactor

_ctx: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "ragoptima_log_ctx", default=None)


def bind_request_context(**values: str) -> None:
    _ctx.set({**(_ctx.get() or {}), **values})


def clear_request_context() -> None:
    _ctx.set({})


class ContextFilter(logging.Filter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        for k, v in (_ctx.get() or {}).items():
            setattr(record, k, v)
        if not hasattr(record, "request_id"):
            record.request_id = ""
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging on a bad format string
            return True
        record.msg, record.args = self.redactor.redact_text(msg), None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname, "logger": record.name, "message": record.getMessage(),
            "request_id": getattr(record, "request_id", ""),
        }
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO", json_logs: bool = False, redact: bool = True) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_ragoptima", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(sys.stderr)
    handler._ragoptima = True  # type: ignore[attr-defined]
    handler.addFilter(ContextFilter(default_redactor(redact)))
    handler.setFormatter(JsonFormatter() if json_logs else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root.addHandler(handler)
    root.setLevel(level.upper())
