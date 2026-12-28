"""Settings, structured logging, telemetry wiring and the ops CLI."""

from __future__ import annotations

import json
import logging

import pytest
from cryptography.fernet import Fernet
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ragoptima.cli import main
from ragoptima.observability.logs import (
    ContextFilter,
    JsonFormatter,
    bind_request_context,
    clear_request_context,
    configure_logging,
)
from ragoptima.observability.telemetry import Telemetry, get_telemetry, set_telemetry
from ragoptima.security.pii import RegexRedactor
from ragoptima.settings import PlatformSettings


# ------------------------------------------------------------------ settings
def test_defaults_preserve_the_local_synchronous_workflow():
    s = PlatformSettings()
    assert (s.execution_backend, s.auth_mode, s.otel_enabled) == ("inline", "disabled", False)
    assert s.job_retention_days is s.case_retention_days is s.audit_retention_days is None
    assert s.redact_pii and s.rate_limit_enabled


def test_settings_parse_typed_env_vars():
    s = PlatformSettings.from_env({
        "RAGOPTIMA_EXECUTION_BACKEND": "celery", "RAGOPTIMA_REDIS_URL": "redis://r:6379/0",
        "RAGOPTIMA_MAX_CONCURRENT_JOBS": "4", "RAGOPTIMA_JOB_RETRY_BACKOFF_SECONDS": "2.5",
        "RAGOPTIMA_RATE_LIMIT_ENABLED": "false", "RAGOPTIMA_JOB_RETENTION_DAYS": "30",
        "RAGOPTIMA_AUTH_MODE": "api_key", "RAGOPTIMA_BOOTSTRAP_ADMIN_KEY": "s3cret",
        "RAGOPTIMA_AUTO_CREATE_SCHEMA": "0", "UNRELATED": "x"})
    assert s.execution_backend == "celery" and s.broker_url == "redis://r:6379/0"
    assert s.max_concurrent_jobs == 4 and s.job_retry_backoff_seconds == 2.5
    assert s.rate_limit_enabled is False and s.job_retention_days == 30
    assert s.auto_create_schema is False
    assert s.bootstrap_admin_key.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(s)                                   # SecretStr never leaks in repr


def test_invalid_settings_fail_fast():
    with pytest.raises(ValueError, match="REDIS_URL"):
        PlatformSettings(execution_backend="celery")
    with pytest.raises(ValueError, match="per_tenant"):
        PlatformSettings(max_concurrent_jobs=1, max_concurrent_jobs_per_tenant=2)
    with pytest.raises(ValueError):
        PlatformSettings.from_env({"RAGOPTIMA_EXECUTION_BACKEND": "carrier-pigeon"})
    with pytest.raises(ValueError):
        PlatformSettings(unknown_option=1)  # type: ignore[call-arg]


# ------------------------------------------------------------------ logging
def make_record(msg, *args):
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)


def test_log_filter_redacts_pii_and_adds_request_context():
    f = ContextFilter(RegexRedactor())
    bind_request_context(request_id="req-9")
    try:
        rec = make_record("user %s sent token Bearer abcdefghijklmnop", "jane@example.com")
        assert f.filter(rec)
        assert "jane@example.com" not in rec.getMessage() and "abcdefghijklmnop" not in rec.getMessage()
        assert rec.request_id == "req-9"
    finally:
        clear_request_context()
    rec2 = make_record("plain")
    f.filter(rec2)
    assert rec2.request_id == ""


def test_json_formatter_emits_one_parseable_object_per_record():
    rec = make_record("hello %s", "world")
    rec.request_id = "r1"
    out = json.loads(JsonFormatter().format(rec))
    assert out["message"] == "hello world" and out["level"] == "INFO" and out["request_id"] == "r1"
    assert out["ts"].endswith("+00:00")


def test_configure_logging_installs_a_single_redacting_handler(capsys):
    configure_logging("INFO", json_logs=True, redact=True)
    configure_logging("INFO", json_logs=True, redact=True)          # idempotent
    mine = [h for h in logging.getLogger().handlers if getattr(h, "_ragoptima", False)]
    assert len(mine) == 1
    logging.getLogger("ragoptima.test").info("contact bob@corp.io")
    err = capsys.readouterr().err
    line = json.loads(err.strip().splitlines()[-1])
    assert line["message"] == "contact [EMAIL]"
    logging.getLogger().removeHandler(mine[0])


# ------------------------------------------------------------------ telemetry
def test_unconfigured_telemetry_is_a_safe_noop():
    set_telemetry(None)
    t = get_telemetry()
    t.jobs_submitted.add(1)
    with t.span("x", a=1) as sp:
        assert sp is not None
    assert t.tracer_provider is None


def test_configured_telemetry_records_spans_errors_and_metrics_without_global_state():
    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    t = Telemetry.configure(PlatformSettings(otel_service_name="svc-x"),
                            span_exporters=[spans], metric_readers=[reader])
    t.jobs_submitted.add(2, {"backend": "inline"})
    with pytest.raises(RuntimeError):
        with t.span("boom", job_id="j1"):
            raise RuntimeError("bad")
    (span,) = spans.get_finished_spans()
    assert span.name == "boom" and span.attributes["job_id"] == "j1"
    assert span.status.status_code.name == "ERROR" and span.events[0].name == "exception"
    assert span.resource.attributes["service.name"] == "svc-x"
    pts = [m for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics
           for m in sm.metrics if m.name == "ragoptima.jobs.submitted"][0].data.data_points
    assert pts[0].value == 2
    t.shutdown()


# ------------------------------------------------------------------ CLI
@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    monkeypatch.setenv("RAGOPTIMA_DATABASE_URL", f"sqlite:///{(tmp_path / 'cli.db').as_posix()}")
    monkeypatch.setenv("RAGOPTIMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RAGOPTIMA_KEY_HASH_SECRET", "cli-test")
    return tmp_path


def test_cli_db_upgrade_current_and_check(cli_env, capsys):
    assert main(["db", "check"]) == 1                                # no schema yet: not at head
    capsys.readouterr()
    assert main(["db", "upgrade"]) == 0
    assert main(["db", "current"]) == 0
    out = capsys.readouterr().out
    assert "current=0003 head=0003" in out
    assert main(["db", "check"]) == 0
    assert main(["db", "downgrade", "0001"]) == 0
    assert main(["db", "check"]) == 1


def test_cli_secrets_generate_key_is_a_valid_fernet_key(capsys):
    assert main(["secrets", "generate-key"]) == 0
    Fernet(capsys.readouterr().out.strip().encode())


def test_cli_can_bootstrap_the_first_admin_key_and_it_authenticates(cli_env, capsys):
    from ragoptima.persistence.db import Database
    from ragoptima.security.auth import ApiKeyStore

    assert main(["db", "upgrade"]) == 0
    capsys.readouterr()
    assert main(["keys", "create", "--tenant", "acme", "--name", "first-admin"]) == 0
    created = json.loads(capsys.readouterr().out)
    p = ApiKeyStore(Database(f"sqlite:///{(cli_env / 'cli.db').as_posix()}"), "cli-test"
                    ).authenticate(created["api_key"])
    assert p is not None and p.tenant_id == "acme" and p.role.value == "admin"
    assert main(["keys", "list", "--tenant", "acme"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["name"] == "first-admin" and "api_key" not in listed[0]


def test_cli_retention_dry_run_and_jobs_list(cli_env, capsys):
    assert main(["db", "upgrade"]) == 0
    capsys.readouterr()
    assert main(["retention", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert main(["jobs", "list"]) == 0
    assert "0 job(s)" in capsys.readouterr().out


def test_cli_worker_requires_a_broker(monkeypatch, capsys):
    monkeypatch.delenv("RAGOPTIMA_REDIS_URL", raising=False)
    monkeypatch.delenv("RAGOPTIMA_CELERY_BROKER_URL", raising=False)
    assert main(["worker"]) == 1
    assert "RAGOPTIMA_REDIS_URL" in capsys.readouterr().err
