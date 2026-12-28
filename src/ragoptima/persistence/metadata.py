"""Single entry point for schema tooling (Alembic ``env.py``, ``create_all``).

``target_metadata`` is the full ``Base.metadata`` with every model module imported. Infrastructure
owns migration scripts; this module only guarantees that importing it registers all tables.
"""

from __future__ import annotations

from sqlalchemy import MetaData

from ragoptima.persistence.models import Base


def import_all_models() -> MetaData:
    import ragoptima.persistence.catalog_models  # noqa: F401
    import ragoptima.persistence.platform_models  # noqa: F401

    return Base.metadata


target_metadata: MetaData = import_all_models()
