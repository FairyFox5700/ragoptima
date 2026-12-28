"""Programmatic Alembic helpers (used by ``ragoptima db ...``, the API readiness probe and tests).

The migration scripts ship inside the package, so no ``alembic.ini`` is needed at runtime.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, pool

import ragoptima.persistence.platform_models  # noqa: F401
from ragoptima.persistence.db import normalize_url
from ragoptima.persistence.models import Base

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", normalize_url(url).replace("%", "%%"))
    return cfg


def head_revision() -> str:
    head = ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()
    assert head is not None
    return head


def current_revision(url: str) -> str | None:
    engine = create_engine(normalize_url(url), poolclass=pool.NullPool)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(_config(url), revision)


def downgrade(url: str, revision: str) -> None:
    command.downgrade(_config(url), revision)


def stamp(url: str, revision: str = "head") -> None:
    """Mark an existing ``create_all`` database (milestone 1) as being at ``revision``."""
    command.stamp(_config(url), revision)


def is_at_head(url: str) -> bool:
    return current_revision(url) == head_revision()


def schema_drift(url: str) -> list[str]:
    """Differences between the live schema and the ORM models (empty = in sync)."""
    engine = create_engine(normalize_url(url), poolclass=pool.NullPool)
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}),
                                    Base.metadata)
    finally:
        engine.dispose()
    return [repr(d) for d in diff]
