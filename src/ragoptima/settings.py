"""Platform settings (orchestration, security, retention, observability).

Everything is configurable through ``RAGOPTIMA_*`` environment variables so the same image runs
as API, worker or beat. The defaults are the *local-development* defaults: synchronous inline
execution, no authentication required, SQLite - i.e. exactly the behaviour of milestone 1.
Production values are documented in ``docs/CONFIGURATION_GUIDE.md``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

ExecutionBackend = Literal["inline", "thread", "celery"]
AuthMode = Literal["disabled", "api_key"]


def _bool(v: str) -> bool:
    return v.strip().lower() in {"1", "true", "yes", "on"}


class PlatformSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # --- orchestration
    execution_backend: ExecutionBackend = "inline"
    redis_url: str | None = None
    celery_broker_url: str | None = None
    celery_queue: str = "ragoptima"
    max_concurrent_jobs: int = Field(default=2, ge=1, le=64)
    max_concurrent_jobs_per_tenant: int = Field(default=1, ge=1, le=64)
    max_queued_jobs_per_tenant: int = Field(default=20, ge=1)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_retry_backoff_seconds: float = Field(default=5.0, ge=0)
    job_lease_seconds: float = Field(default=120.0, gt=0)
    job_heartbeat_seconds: float = Field(default=15.0, gt=0)
    optuna_storage_url: str | None = None
    auto_create_schema: bool | None = None  # None: True for SQLite, False otherwise (Alembic)

    # --- security
    auth_mode: AuthMode = "disabled"
    bootstrap_admin_key: SecretStr | None = None
    key_hash_secret: SecretStr = SecretStr("dev-only-change-me")
    encryption_keys: SecretStr | None = None  # comma separated Fernet keys; first encrypts
    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = Field(default=100_000, ge=1)
    rate_limit_burst: int = Field(default=10_000, ge=1)
    trust_proxy_headers: bool = False

    # --- retention / privacy (None = keep forever)
    job_retention_days: int | None = Field(default=None, ge=1)
    case_retention_days: int | None = Field(default=None, ge=1)
    audit_retention_days: int | None = Field(default=None, ge=1)
    redact_pii: bool = True

    # --- observability
    otel_enabled: bool = False
    otel_service_name: str = "ragoptima"
    otel_exporter_otlp_endpoint: str | None = None
    otel_console_exporter: bool = False
    log_json: bool = False
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _check(self) -> PlatformSettings:
        if self.execution_backend == "celery" and not (self.celery_broker_url or self.redis_url):
            raise ValueError("execution_backend=celery needs RAGOPTIMA_REDIS_URL or "
                             "RAGOPTIMA_CELERY_BROKER_URL")
        if self.max_concurrent_jobs_per_tenant > self.max_concurrent_jobs:
            raise ValueError("max_concurrent_jobs_per_tenant must be <= max_concurrent_jobs")
        return self

    @property
    def broker_url(self) -> str | None:
        return self.celery_broker_url or self.redis_url

    def insecure_defaults(self) -> list[str]:
        """Placeholder secrets that must never reach a deployment with authentication on."""
        problems: list[str] = []
        if self.key_hash_secret.get_secret_value() == "dev-only-change-me" or \
                self.key_hash_secret.get_secret_value().startswith("CHANGE_ME"):
            problems.append("RAGOPTIMA_KEY_HASH_SECRET is unset or a placeholder")
        for name, val in (("RAGOPTIMA_BOOTSTRAP_ADMIN_KEY", self.bootstrap_admin_key),
                          ("RAGOPTIMA_ENCRYPTION_KEYS", self.encryption_keys)):
            if val is not None and "CHANGE_ME" in val.get_secret_value():
                problems.append(f"{name} is a placeholder")
        return problems

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PlatformSettings:
        e = os.environ if env is None else env
        data: dict[str, Any] = {}
        for name, field in cls.model_fields.items():
            raw = e.get(f"RAGOPTIMA_{name.upper()}")
            if raw is None or raw == "":
                continue
            ann = str(field.annotation)
            if "bool" in ann:
                data[name] = _bool(raw)
            elif "float" in ann:
                data[name] = float(raw)
            elif "int" in ann:
                data[name] = int(raw)
            else:
                data[name] = raw
        return cls.model_validate(data)
