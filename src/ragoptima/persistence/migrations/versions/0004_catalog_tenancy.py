"""Catalog tenancy: tenant ownership for applications, datasets, search spaces, configuration
metadata, custom parameters/constraints and the catalog audit trail.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28

* Adds ``tenant_id`` (NOT NULL, server default ``'default'``) - every pre-existing row is owned by
  the ``default`` tenant, which is where single-tenant deployments already live.
* Rows seeded by the platform itself (built-in demo application / dataset / search space) move to
  the reserved ``_builtin`` tenant: readable by every tenant, writable by none.
* Name uniqueness becomes per tenant (``uq_*_tenant_name``).
* ``custom_parameters`` / ``custom_constraints`` get a composite ``(tenant_id, id)`` primary key.

The revision is explicit (no import of the ORM models) and check-first, so a database whose
tables already have ``tenant_id`` is left alone. Downgrading drops the ownership information:
rows of tenants other than ``default`` are removed from the custom parameter/constraint tables,
and it fails (IntegrityError) if two tenants use the same application/dataset/search-space name.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BUILTIN = "_builtin"


def _tenant_col() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("tenant_id", sa.String(length=64), nullable=False,
                     server_default=sa.text("'default'"))


def _has_tenant(table: str) -> bool:
    insp = inspect(op.get_bind())
    return table in insp.get_table_names() and \
        "tenant_id" in {c["name"] for c in insp.get_columns(table)}


def _exists(table: str) -> bool:
    return table in inspect(op.get_bind()).get_table_names()


def _swap_unique(table: str, old: str, new: str) -> None:
    with op.batch_alter_table(table) as b:
        b.add_column(_tenant_col())
        b.drop_constraint(old, type_="unique")
        b.create_unique_constraint(new, ["tenant_id", "name"])


def _add_tenant(table: str, index: str | None = None) -> None:
    with op.batch_alter_table(table) as b:
        b.add_column(_tenant_col())
    if index:
        op.create_index(index, table, ["tenant_id"], unique=False)


def _rebuild_custom(table: str, pk_name: str, payload: list[sa.Column]) -> None:  # type: ignore[type-arg]
    tmp = f"{table}_new"
    op.create_table(
        tmp, _tenant_col(), sa.Column("id", sa.String(length=64), nullable=False), *payload,
        sa.PrimaryKeyConstraint("tenant_id", "id", name=pk_name))
    cols = ", ".join(c.name for c in payload)
    # Identifiers come only from the module's fixed table/column allowlists.
    op.execute(sa.text(f"INSERT INTO {tmp} (tenant_id, id, {cols}) "  # nosec B608
                       f"SELECT 'default', id, {cols} FROM {table}"))
    op.drop_table(table)
    op.rename_table(tmp, table)


def upgrade() -> None:
    if _exists("applications") and not _has_tenant("applications"):
        _swap_unique("applications", "uq_applications_name", "uq_applications_tenant_name")
        op.execute(sa.text("UPDATE applications SET tenant_id = :t WHERE builtin = :b")
                   .bindparams(sa.bindparam("t", BUILTIN), sa.bindparam("b", True)))
    if _exists("search_spaces") and not _has_tenant("search_spaces"):
        _swap_unique("search_spaces", "uq_search_spaces_name", "uq_search_spaces_tenant_name")
        op.execute(sa.text("UPDATE search_spaces SET tenant_id = :t "
                           "WHERE name = 'demo-legal-rag' AND application_id = 'demo'")
                   .bindparams(sa.bindparam("t", BUILTIN)))
    if _exists("datasets") and not _has_tenant("datasets"):
        _swap_unique("datasets", "uq_datasets_name", "uq_datasets_tenant_name")
        op.execute(sa.text("UPDATE datasets SET tenant_id = :t WHERE builtin = :b")
                   .bindparams(sa.bindparam("t", BUILTIN), sa.bindparam("b", True)))
    if _exists("configuration_meta") and not _has_tenant("configuration_meta"):
        _add_tenant("configuration_meta", "ix_configuration_meta_tenant")
    if _exists("catalog_audit_events") and not _has_tenant("catalog_audit_events"):
        _add_tenant("catalog_audit_events", "ix_catalog_audit_events_tenant")
    if _exists("custom_parameters") and not _has_tenant("custom_parameters"):
        _rebuild_custom("custom_parameters", "pk_custom_parameters", [
            sa.Column("definition_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)])
    if _exists("custom_constraints") and not _has_tenant("custom_constraints"):
        _rebuild_custom("custom_constraints", "pk_custom_constraints", [
            sa.Column("spec_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)])


def _restore_unique(table: str, old: str, new: str) -> None:
    with op.batch_alter_table(table) as b:
        b.drop_constraint(new, type_="unique")
        b.create_unique_constraint(old, ["name"])
        b.drop_column("tenant_id")


def _restore_custom(table: str, payload: list[sa.Column]) -> None:  # type: ignore[type-arg]
    tmp = f"{table}_old"
    op.create_table(tmp, sa.Column("id", sa.String(length=64), nullable=False), *payload,
                    sa.PrimaryKeyConstraint("id"))
    cols = ", ".join(c.name for c in payload)
    # Identifiers come only from the module's fixed table/column allowlists.
    op.execute(sa.text(f"INSERT INTO {tmp} (id, {cols}) "  # nosec B608
                       f"SELECT id, {cols} FROM {table} WHERE tenant_id = 'default'"))
    op.drop_table(table)
    op.rename_table(tmp, table)


def downgrade() -> None:
    if _has_tenant("custom_constraints"):
        _restore_custom("custom_constraints", [
            sa.Column("spec_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)])
    if _has_tenant("custom_parameters"):
        _restore_custom("custom_parameters", [
            sa.Column("definition_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)])
    if _has_tenant("catalog_audit_events"):
        op.drop_index("ix_catalog_audit_events_tenant", table_name="catalog_audit_events")
        with op.batch_alter_table("catalog_audit_events") as b:
            b.drop_column("tenant_id")
    if _has_tenant("configuration_meta"):
        op.drop_index("ix_configuration_meta_tenant", table_name="configuration_meta")
        with op.batch_alter_table("configuration_meta") as b:
            b.drop_column("tenant_id")
    if _has_tenant("datasets"):
        _restore_unique("datasets", "uq_datasets_name", "uq_datasets_tenant_name")
    if _has_tenant("search_spaces"):
        _restore_unique("search_spaces", "uq_search_spaces_name", "uq_search_spaces_tenant_name")
    if _has_tenant("applications"):
        _restore_unique("applications", "uq_applications_name", "uq_applications_tenant_name")
