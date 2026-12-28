"""Integrated analytics and catalog schema.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28

This revision is intentionally check-first so databases created by the pre-Alembic
catalog milestone can be stamped at 0001 and upgraded safely.
"""
from collections.abc import Sequence

from alembic import op
from sqlalchemy import inspect

from ragoptima.persistence.metadata import target_metadata

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADDED_TABLES = [
    "applications",
    "custom_parameters",
    "search_spaces",
    "datasets",
    "custom_constraints",
    "configuration_meta",
    "search_space_versions",
    "dataset_version_links",
    "catalog_audit_events",
    "evaluation_meta",
    "analysis_results",
    "comparisons",
]


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    tables = [target_metadata.tables[name] for name in ADDED_TABLES if name not in existing]
    if tables:
        target_metadata.create_all(bind=bind, tables=tables, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    tables = [target_metadata.tables[name] for name in ADDED_TABLES if name in existing]
    if tables:
        target_metadata.drop_all(bind=bind, tables=tables, checkfirst=True)
