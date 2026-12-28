"""Static validation of docker-compose.yml / Dockerfile / .env.stack.example (no Docker daemon
is needed or used): compose-spec JSON schema, profile layout, health checks, ordering, no inline
secrets, and that every env var in the example file maps to a real setting."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from ragoptima.settings import PlatformSettings

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]
LONG_RUNNING = {"api", "postgres", "redis", "stack-api", "worker", "beat"}
ONE_SHOT = {"migrate", "demo"}


def test_compose_validates_against_the_compose_spec_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "deploy" / "compose-spec.schema.json").read_text())
    jsonschema.validate(COMPOSE, schema)


def test_expected_services_and_profile_layout():
    assert set(SERVICES) == LONG_RUNNING | ONE_SHOT
    assert "profiles" not in SERVICES["api"]                           # `docker compose up` = local
    stack = {"postgres", "redis", "migrate", "stack-api", "worker", "beat"}
    for name in stack:
        assert "stack" in SERVICES[name]["profiles"], name
    assert "postgres" in SERVICES["postgres"]["profiles"] and "redis" in SERVICES["redis"]["profiles"]
    assert SERVICES["demo"]["profiles"] == ["demo"]


def test_every_long_running_service_has_a_healthcheck():
    for name in LONG_RUNNING:
        hc = SERVICES[name].get("healthcheck")
        assert hc and hc["test"] and hc.get("interval") and hc.get("retries"), name


def test_dependency_ordering_waits_for_health_and_migrations():
    for name in ("stack-api", "worker"):
        dep = SERVICES[name]["depends_on"]
        assert dep["migrate"]["condition"] == "service_completed_successfully", name
        assert dep["postgres"]["condition"] == "service_healthy", name
        assert dep["redis"]["condition"] == "service_healthy", name
    assert SERVICES["migrate"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert SERVICES["migrate"]["command"] == ["ragoptima", "db", "upgrade"]
    assert SERVICES["migrate"]["restart"] == "no"


def test_roles_run_the_right_commands_and_only_one_beat():
    assert SERVICES["worker"]["command"] == ["ragoptima", "worker"]
    assert SERVICES["beat"]["command"] == ["ragoptima", "beat"]
    assert SERVICES["beat"]["deploy"]["replicas"] == 1
    assert SERVICES["worker"]["stop_grace_period"]


def test_redis_is_configured_as_a_durable_non_evicting_authenticated_broker():
    cmd = " ".join(SERVICES["redis"]["command"])
    assert "--appendonly yes" in cmd and "noeviction" in cmd and "--requirepass" in cmd
    assert any("redis-data" in v for v in SERVICES["redis"]["volumes"])


def test_app_containers_are_hardened():
    for name in ("api", "stack-api", "worker", "beat"):
        s = SERVICES[name]
        assert s["init"] is True and "no-new-privileges:true" in s["security_opt"], name
        assert s["cap_drop"] == ["ALL"], name
    assert SERVICES["api"]["ports"] == ["127.0.0.1:8000:8000"]       # auth-less local mode: loopback only


def test_no_credentials_are_inlined_in_the_compose_file():
    text = (ROOT / "docker-compose.yml").read_text()
    assert not re.search(r"(PASSWORD|SECRET|API_KEY|ENCRYPTION_KEYS)\s*[:=]\s*[^\s$\"']", text)
    for name in ("postgres", "redis", "migrate", "stack-api", "worker", "beat"):
        assert SERVICES[name]["env_file"] in (".env.stack", [".env.stack"]), name
    assert ".env.stack" in (ROOT / ".gitignore").read_text()
    assert "!.env.stack.example" in (ROOT / ".gitignore").read_text()


def test_images_are_pinned_to_a_major_version_not_latest():
    for name in ("postgres", "redis"):
        assert not SERVICES[name]["image"].endswith(":latest") and ":" in SERVICES[name]["image"]


def test_postgres_init_creates_the_dedicated_optuna_database():
    sql = (ROOT / "deploy" / "postgres-init" / "01-optuna-database.sql").read_text()
    assert "CREATE DATABASE ragoptima_optuna" in sql
    assert any("postgres-init" in v for v in SERVICES["postgres"]["volumes"])


def example_env() -> dict[str, str]:
    out = {}
    for line in (ROOT / ".env.stack.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def test_env_example_maps_to_real_settings_and_is_rejected_while_placeholders_remain():
    env = example_env()
    fields = {f"RAGOPTIMA_{n.upper()}" for n in PlatformSettings.model_fields}
    app_level = {"RAGOPTIMA_DATABASE_URL", "RAGOPTIMA_DATA_DIR", "RAGOPTIMA_API_KEY",
                 "RAGOPTIMA_WORLD_SEED"}
    unknown = {k for k in env if k.startswith("RAGOPTIMA_")} - fields - app_level
    assert not unknown, f"example sets variables the app ignores: {unknown}"
    s = PlatformSettings.from_env(env)
    assert s.execution_backend == "celery" and s.auth_mode == "api_key"
    assert s.job_retention_days is None                                # empty means keep forever
    assert len(s.insecure_defaults()) == 3                             # CHANGE_ME is refused at startup
    assert env["REDIS_PASSWORD"] == env["REDISCLI_AUTH"]
    assert "CHANGE_ME" in env["POSTGRES_PASSWORD"]


def test_env_example_urls_point_at_compose_service_names_and_separate_optuna_db():
    env = example_env()
    assert "@postgres:5432/ragoptima" in env["RAGOPTIMA_DATABASE_URL"]
    assert env["RAGOPTIMA_OPTUNA_STORAGE_URL"].endswith("/ragoptima_optuna")
    assert "@redis:6379" in env["RAGOPTIMA_REDIS_URL"]


def test_dockerfile_is_multistage_nonroot_and_probes_liveness():
    d = (ROOT / "Dockerfile").read_text()
    assert d.count("FROM python:3.12-slim") == 2 and "USER ragoptima" in d
    assert "useradd --create-home --uid 10001" in d
    assert "/health/live" in d and "HEALTHCHECK" in d
    assert "requirements.txt" in d and "--no-deps ." in d
    assert not re.search(r"(PASSWORD|SECRET)=", d)
    ignore = (ROOT / ".dockerignore").read_text()
    for must in (".git", ".env", "tests", ".venv"):
        assert must in ignore.splitlines()
