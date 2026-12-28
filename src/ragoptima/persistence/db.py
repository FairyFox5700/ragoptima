"""Engine/session management. SQLite for local use; any SQLAlchemy URL (e.g. PostgreSQL via
``postgresql+psycopg://...``) works because only portable types are used."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        kwargs: dict[str, Any] = {}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in url or url.endswith("sqlite://"):
                kwargs["poolclass"] = StaticPool
        self.engine: Engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn: Any, _rec: Any) -> None:
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        self._sessionmaker = sessionmaker(self.engine, expire_on_commit=False)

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
