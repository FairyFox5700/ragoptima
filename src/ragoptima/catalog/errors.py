"""Domain errors carrying an HTTP-friendly status and a machine-readable code."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    status = 400
    code = "domain_error"

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.details = details or {}


class NotFoundError(DomainError):
    status, code = 404, "not_found"


class ConflictError(DomainError):
    status, code = 409, "conflict"


class ValidationFailedError(DomainError):
    status, code = 422, "validation_failed"


class ReadOnlyError(ConflictError):
    code = "read_only"


class InUseError(ConflictError):
    code = "in_use"


class LeakageDetectedError(ConflictError):
    code = "leakage_detected"


class ForbiddenError(DomainError):
    status, code = 403, "forbidden"
