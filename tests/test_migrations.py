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
    assert [r.revision for r in revs][::-1][:4] == ["0001", "0002", "0003", "0004"]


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


# --- 0003 is frozen DDL; 0004 adds catalog tenancy --------------------------------------------


def test_revision_0003_does_not_depend_on_live_orm_metadata():
    """Future model changes must not change what an old revision builds."""
    src = (migrate.MIGRATIONS_DIR / "versions" / "0003_integrated_schema.py").read_text()
    for forbidden in ("ragoptima.persistence", "target_metadata", "create_all", "drop_all"):
        assert forbidden not in src


def _columns(url: str, table: str) -> set[str]:
    eng = create_engine(normalize_url(url))
    try:
        return {c["name"] for c in inspect(eng).get_columns(table)}
    finally:
        eng.dispose()


TENANT_TABLES = ["applications", "datasets", "search_spaces", "configuration_meta",
                 "catalog_audit_events", "custom_parameters", "custom_constraints"]


def test_0003_alone_has_no_tenant_columns_and_0004_adds_them(sqlite_url):
    migrate.upgrade(sqlite_url, "0003")
    assert migrate.current_revision(sqlite_url) == "0003"
    for t in TENANT_TABLES:
        assert "tenant_id" not in _columns(sqlite_url, t), t
    migrate.upgrade(sqlite_url)
    for t in TENANT_TABLES:
        assert "tenant_id" in _columns(sqlite_url, t), t
    assert migrate.schema_drift(sqlite_url) == []


def test_0004_backfills_existing_rows_to_default_and_builtin_rows_to_builtin(sqlite_url):
    from sqlalchemy import text

    migrate.upgrade(sqlite_url, "0003")
    eng = create_engine(normalize_url(sqlite_url))
    now = "2026-12-28 00:00:00"
    with eng.begin() as c:
        for aid, name, builtin in (("demo", "synthetic-legal-demo", 1), ("a1", "mine", 0)):
            c.execute(text(
                "INSERT INTO applications (id,name,type,description,spec_json,spec_hash,version,"
                "builtin,created_at,updated_at) VALUES (:i,:n,'x','', '{}','h',1,:b,:t,:t)"),
                {"i": aid, "n": name, "b": builtin, "t": now})
        for sid, name, app in (("s1", "demo-legal-rag", "demo"), ("s2", "mine", None)):
            c.execute(text(
                "INSERT INTO search_spaces (id,name,description,application_id,current_version,"
                "created_at,updated_at) VALUES (:i,:n,'',:a,1,:t,:t)"),
                {"i": sid, "n": name, "a": app, "t": now})
        c.execute(text(
            "INSERT INTO datasets (id,name,description,tags_json,current_version,builtin,"
            "created_at,updated_at) VALUES ('demo','demo-ds','','[]',1,1,:t,:t),"
            "('d1','mine','','[]',1,0,:t,:t)"), {"t": now})
        c.execute(text("INSERT INTO custom_parameters (id,definition_json,created_at,updated_at) "
                       "VALUES ('p1','{}',:t,:t)"), {"t": now})
        c.execute(text("INSERT INTO custom_constraints (id,spec_json,created_at) "
                       "VALUES ('c1','{}',:t)"), {"t": now})
    migrate.upgrade(sqlite_url)
    with eng.connect() as c:
        owners = {t: dict(c.execute(text(f"SELECT id, tenant_id FROM {t}")).all())  # noqa: S608
                  for t in ("applications", "search_spaces", "datasets", "custom_parameters",
                            "custom_constraints")}
    eng.dispose()
    assert owners["applications"] == {"demo": "_builtin", "a1": "default"}
    assert owners["search_spaces"] == {"s1": "_builtin", "s2": "default"}
    assert owners["datasets"] == {"demo": "_builtin", "d1": "default"}
    assert owners["custom_parameters"] == {"p1": "default"}
    assert owners["custom_constraints"] == {"c1": "default"}


def test_0004_makes_names_unique_per_tenant_not_globally(sqlite_url):
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    migrate.upgrade(sqlite_url)
    eng = create_engine(normalize_url(sqlite_url))
    ins = ("INSERT INTO datasets (id,tenant_id,name,description,tags_json,current_version,builtin,"
           "created_at,updated_at) VALUES (:i,:t,'same','','[]',1,0,'2026-12-28','2026-12-28')")
    with eng.begin() as c:
        c.execute(text(ins), {"i": "x1", "t": "acme"})
        c.execute(text(ins), {"i": "x2", "t": "globex"})  # same name, other tenant: fine
    with pytest.raises(IntegrityError), eng.begin() as c:
        c.execute(text(ins), {"i": "x3", "t": "acme"})
    cp = ("INSERT INTO custom_parameters (tenant_id,id,definition_json,created_at,updated_at) "
          "VALUES (:t,'p','{}','2026-12-28','2026-12-28')")
    with eng.begin() as c:  # composite primary key: the same parameter id per tenant
        c.execute(text(cp), {"t": "acme"})
        c.execute(text(cp), {"t": "globex"})
    eng.dispose()


def test_0004_downgrade_restores_the_0003_shape(sqlite_url):
    migrate.upgrade(sqlite_url)
    migrate.downgrade(sqlite_url, "0003")
    for t in TENANT_TABLES:
        assert "tenant_id" not in _columns(sqlite_url, t), t
    migrate.upgrade(sqlite_url)
    assert migrate.schema_drift(sqlite_url) == []
