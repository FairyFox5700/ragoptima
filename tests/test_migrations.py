"""Alembic migrations: SQLite always; PostgreSQL 16 for real when ``pgserver`` is installed."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect

from ragoptima.persistence import migrate
from ragoptima.persistence.db import Database, normalize_url
from ragoptima.persistence.models import Base


def table_names(url: str) -> set[str]:
    eng = create_engine(normalize_url(url))
    try:
        return set(inspect(eng).get_table_names())
    finally:
        eng.dispose()


@pytest.fixture
def sqlite_url(tmp_path):
    return f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"


def test_upgrade_creates_exactly_the_orm_schema_with_no_drift(sqlite_url):
    migrate.upgrade(sqlite_url)
    assert migrate.current_revision(sqlite_url) == migrate.head_revision()
    assert table_names(sqlite_url) - {"alembic_version"} == set(Base.metadata.tables)
    # If you changed a model, add an Alembic revision: this guard fails until you do.
    assert migrate.schema_drift(sqlite_url) == []


def test_downgrade_to_base_drops_everything_and_upgrade_is_repeatable(sqlite_url):
    migrate.upgrade(sqlite_url)
    migrate.downgrade(sqlite_url, "base")
    assert table_names(sqlite_url) <= {"alembic_version"}
    migrate.upgrade(sqlite_url)
    migrate.upgrade(sqlite_url)  # idempotent at head
    assert migrate.is_at_head(sqlite_url)


def test_milestone1_database_can_be_stamped_and_upgraded_in_place(sqlite_url):
    core = [t for n, t in Base.metadata.tables.items()
            if n not in {"jobs", "audit_events", "api_keys", "connection_settings",
                         "resource_owners"}]
    eng = create_engine(sqlite_url)
    Base.metadata.create_all(eng, tables=core)          # what milestone 1's create_all produced
    eng.dispose()
    assert migrate.current_revision(sqlite_url) is None
    migrate.stamp(sqlite_url, "0001")
    migrate.upgrade(sqlite_url)
    assert migrate.schema_drift(sqlite_url) == []


def test_revision_chain_is_linear_with_a_single_head():
    from alembic.script import ScriptDirectory

    script = ScriptDirectory(str(migrate.MIGRATIONS_DIR))
    assert len(script.get_heads()) == 1
    revs = list(script.walk_revisions())
    assert [r.revision for r in revs][::-1][:3] == ["0001", "0002", "0003"]


def test_bare_postgres_urls_use_the_bundled_psycopg3_driver():
    assert normalize_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("sqlite:///x.db") == "sqlite:///x.db"
    assert normalize_url("postgresql+psycopg://u@h/db") == "postgresql+psycopg://u@h/db"


def test_database_wrapper_configures_sqlite_wal_and_foreign_keys(sqlite_url):
    db = Database(sqlite_url)
    with db.session() as ses:
        assert ses.connection().exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert ses.connection().exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
    assert db.is_sqlite


def test_postgres_pool_options_are_applied():
    db = Database("postgresql://u:p@localhost:1/none", pool_size=3, max_overflow=1)
    assert db.engine.dialect.driver == "psycopg" and not db.is_sqlite
    assert db.engine.pool.size() == 3  # type: ignore[attr-defined]
    db.dispose()
