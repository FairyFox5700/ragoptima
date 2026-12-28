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
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from ragoptima.connectors.ssrf import EgressPolicy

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

    # --- browser access (CORS): OFF unless origins are listed; never a wildcard
    cors_allowed_origins: list[str] = Field(default_factory=list)
    cors_allow_credentials: bool = False
    cors_max_age_seconds: int = Field(default=600, ge=0, le=86400)

    # --- connector egress (outbound requests of black-box applications; server policy)
    egress_allow_private_networks: bool = False
    egress_allow_insecure_http: bool = False
    egress_allowed_hosts: list[str] = Field(default_factory=list)
    egress_trusted_internal_hosts: list[str] = Field(default_factory=list)
    egress_allowed_ports: list[int] | None = None
    # Which ``env:NAME`` references connectors may use (exact names or ``PREFIX*``). ``None`` =
    # any variable except the platform's own ``RAGOPTIMA_*`` secrets.
    connector_env_allowlist: list[str] | None = None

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

    @field_validator("cors_allowed_origins")
    @classmethod
    def _origins(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for raw in v:
            o = raw.strip().rstrip("/")
            if not o:
                continue
            parsed = urlsplit(o)
            if (o == "*" or "*" in o or parsed.scheme not in ("http", "https")
                    or not parsed.netloc or parsed.path or parsed.query or parsed.fragment):
                raise ValueError(
                    f"invalid CORS origin {raw!r}: list explicit origins such as "
                    "'https://app.example.com' (no wildcards, no paths)")
            out.append(f"{parsed.scheme}://{parsed.netloc}".lower())
        return list(dict.fromkeys(out))

    @model_validator(mode="after")
    def _check(self) -> PlatformSettings:
        if self.execution_backend == "celery" and not (self.celery_broker_url or self.redis_url):
            raise ValueError("execution_backend=celery needs RAGOPTIMA_REDIS_URL or "
                             "RAGOPTIMA_CELERY_BROKER_URL")
        if self.max_concurrent_jobs_per_tenant > self.max_concurrent_jobs:
            raise ValueError("max_concurrent_jobs_per_tenant must be <= max_concurrent_jobs")
        return self

    def egress_policy(self) -> EgressPolicy:
        return EgressPolicy(
            allow_private_networks=self.egress_allow_private_networks,
            allow_insecure_http=self.egress_allow_insecure_http,
            allowed_hosts=list(self.egress_allowed_hosts),
            trusted_internal_hosts=list(self.egress_trusted_internal_hosts),
            allowed_ports=list(self.egress_allowed_ports)
            if self.egress_allowed_ports is not None else None)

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
            if ann.startswith("list") or "list[" in ann:
                items = [x.strip() for x in raw.split(",") if x.strip()]
                data[name] = [int(x) for x in items] if "int" in ann else items
            elif "bool" in ann:
                data[name] = _bool(raw)
            elif "float" in ann:
                data[name] = float(raw)
            elif "int" in ann:
                data[name] = int(raw)
            else:
                data[name] = raw
        return cls.model_validate(data)
