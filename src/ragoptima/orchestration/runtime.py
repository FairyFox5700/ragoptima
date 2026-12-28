"""Composition root for orchestration (API process and worker process share it)."""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ragoptima.adapters.synthetic import SyntheticRAGAdapter
from ragoptima.config.registry import default_registry
from ragoptima.observability.telemetry import Telemetry, get_telemetry
from ragoptima.orchestration.backends import (
    CeleryBackend,
    InlineBackend,
    JobBackend,
    ThreadBackend,
)
from ragoptima.orchestration.executor import JobExecutor, ServiceFactory
from ragoptima.orchestration.jobs import JobStore
from ragoptima.orchestration.manager import JobManager
from ragoptima.persistence.db import Database
from ragoptima.persistence.repository import Repository
from ragoptima.security.audit import AuditLog
from ragoptima.security.pii import Redactor, default_redactor
from ragoptima.service import OptimizationService, OptimizationSpec
from ragoptima.settings import PlatformSettings
from ragoptima.synthetic.corpus import SyntheticWorld, build_world


@dataclass
class Runtime:
    settings: PlatformSettings
    db: Database
    store: JobStore
    audit: AuditLog
    executor: JobExecutor
    backend: JobBackend
    manager: JobManager
    telemetry: Telemetry


@functools.lru_cache(maxsize=4)
def cached_world(seed: int) -> SyntheticWorld:
    return build_world(seed=seed)


def make_service_factory(db: Database, data_dir: str | Path, world_seed: int = 7,
                         optuna_storage_url: str | None = None) -> ServiceFactory:
    """Per-attempt service over the shared database. A fresh adapter per attempt matters: the
    adapter holds mutable configuration state and must never be shared across threads."""

    def factory() -> OptimizationService:
        world = cached_world(world_seed)

        def adapter_factory(w: SyntheticWorld) -> SyntheticRAGAdapter:
            a = SyntheticRAGAdapter(w)
            a.connect()
            return a

        return OptimizationService(
            world=world, repo=Repository(db), adapter_factory=adapter_factory,
            optuna_storage_dir=Path(data_dir) / "optuna", optuna_storage_url=optuna_storage_url)

    return factory


def spec_validator(spec: dict[str, Any]) -> None:
    """Fail fast at submit time: malformed spec or a search space the registry rejects."""
    parsed = OptimizationSpec.model_validate(spec)
    errors = parsed.search_space.validate(default_registry())
    if errors:
        raise ValueError("invalid search space: " + "; ".join(errors))


def make_backend(settings: PlatformSettings, executor: JobExecutor,
                 celery_app: Any | None = None) -> JobBackend:
    if settings.execution_backend == "celery":
        if celery_app is None:
            from ragoptima.orchestration.celery_app import get_celery_app

            celery_app = get_celery_app(settings)
        return CeleryBackend(celery_app, settings.celery_queue)
    if settings.execution_backend == "thread":
        return ThreadBackend(executor, workers=settings.max_concurrent_jobs)
    return InlineBackend(executor)


def build_runtime(settings: PlatformSettings, *, db: Database, data_dir: str | Path,
                  world_seed: int = 7, service_factory: ServiceFactory | None = None,
                  backend: JobBackend | None = None, telemetry: Telemetry | None = None,
                  redactor: Redactor | None = None, celery_app: Any | None = None) -> Runtime:
    telemetry = telemetry or get_telemetry()
    audit = AuditLog(db, redactor or default_redactor(settings.redact_pii))
    store = JobStore(db)
    factory = service_factory or make_service_factory(
        db, data_dir, world_seed, settings.optuna_storage_url)
    executor = JobExecutor(store, factory, settings, audit=audit, telemetry=telemetry)
    backend = backend or make_backend(settings, executor, celery_app)
    manager = JobManager(store, backend, settings, audit=audit, validate_spec=spec_validator,
                         telemetry=telemetry)
    return Runtime(settings, db, store, audit, executor, backend, manager, telemetry)


def runtime_from_env() -> Runtime:
    """Worker/beat entry: everything from ``RAGOPTIMA_*`` environment variables."""
    settings = PlatformSettings.from_env()
    data_dir = os.environ.get("RAGOPTIMA_DATA_DIR", "./data")
    db_url = os.environ.get("RAGOPTIMA_DATABASE_URL") or \
        f"sqlite:///{(Path(data_dir) / 'ragoptima.db').as_posix()}"
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    db = Database(db_url)
    if settings.auto_create_schema or (settings.auto_create_schema is None and db.is_sqlite):
        db.create_all()
    telemetry = Telemetry.configure(settings) if settings.otel_enabled else get_telemetry()
    return build_runtime(settings, db=db, data_dir=data_dir,
                         world_seed=int(os.environ.get("RAGOPTIMA_WORLD_SEED", "7")),
                         telemetry=telemetry)

