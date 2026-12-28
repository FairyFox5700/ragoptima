"""Engine/session management.

SQLite for local use; PostgreSQL for production via ``postgresql+psycopg://...`` (psycopg 3,
shipped in the image). Plain ``postgresql://`` / ``postgres://`` URLs are normalised to the
psycopg 3 dialect. Production schemas are created by Alembic (``ragoptima db upgrade``);
``create_all`` is for SQLite/dev/tests only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import ragoptima.persistence.platform_models  # noqa: F401  (registers platform tables)


def normalize_url(url: str) -> str:
    """Map bare PostgreSQL URLs to the bundled psycopg 3 driver."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Database:
    def __init__(self, url: str, pool_size: int = 5, max_overflow: int = 10) -> None:
        url = normalize_url(url)
        self.url = url
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if ":memory:" in url or url.endswith("sqlite://"):
                kwargs["poolclass"] = StaticPool
        else:
            kwargs.update(pool_pre_ping=True, pool_size=pool_size, max_overflow=max_overflow,
                          pool_recycle=1800)
        self.engine: Engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn: Any, _rec: Any) -> None:
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                if ":memory:" not in url:
                    cur.execute("PRAGMA journal_mode=WAL")  # API readers + worker writers
                cur.close()
        self._sessionmaker = sessionmaker(self.engine, expire_on_commit=False)

    @property
    def is_sqlite(self) -> bool:
        return self.engine.dialect.name == "sqlite"

    def create_all(self) -> None:
        from ragoptima.persistence.metadata import import_all_models

        import_all_models().create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        ses = self._sessionmaker()
        try:
            yield ses
            ses.commit()
        except Exception:
            ses.rollback()
            raise
        finally:
            ses.close()

    def dispose(self) -> None:
        self.engine.dispose()
