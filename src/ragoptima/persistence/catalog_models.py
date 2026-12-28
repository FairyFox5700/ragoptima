"""SQLAlchemy models for the catalog domains (applications/connectors, custom parameters,
configuration metadata, search spaces, datasets, audit events).

Alembic boundary: these models register on the *same* ``Base`` as the experiment models, are
portable (JSON/String/Integer/Boolean/DateTime only), use explicit constraint/index names, and
are collected by :func:`ragoptima.persistence.metadata.import_all_models`. Migrations ``0003``
(frozen DDL) and ``0004`` (tenant ownership) own the schema; ``Database.create_all()`` only serves
fresh local SQLite files.

Tenancy: apps, datasets, search spaces, configuration metadata, custom parameters/constraints and
the catalog audit trail carry ``tenant_id``; names are unique *per tenant*.

Versioned rows (search-space versions, dataset version links) are immutable via ORM guards (see
``catalog_repo``); mutable parents only carry metadata and a ``current_version`` pointer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ragoptima.persistence.models import Base, _now, _uuid
from ragoptima.persistence.platform_models import DEFAULT_TENANT

# Catalog tenancy: every catalog row carries the tenant that owns it. Rows seeded by the platform
# itself (the simulated demo application / dataset / search space) belong to the reserved
# ``BUILTIN_TENANT``: every tenant can read them, nobody can modify them.
BUILTIN_TENANT = "_builtin"


def _tenant_column() -> Mapped[str]:
    return mapped_column(String(64), default=DEFAULT_TENANT,
                         server_default=text("'default'"))


class ApplicationRow(Base):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_applications_tenant_name"),
                      Index("ix_applications_type", "type"))
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    tenant_id: Mapped[str] = _tenant_column()
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text, default="")
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON)  # secret *references* only
    spec_hash: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    last_test_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)


class CustomParameterRow(Base):
    __tablename__ = "custom_parameters"
    __table_args__ = (PrimaryKeyConstraint("tenant_id", "id", name="pk_custom_parameters"),)
    tenant_id: Mapped[str] = _tenant_column()
    id: Mapped[str] = mapped_column(String(64))
    definition_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)


class ConfigurationMetaRow(Base):
    """Mutable labels for an immutable ``config_snapshots`` row."""

    __tablename__ = "configuration_meta"
    __table_args__ = (Index("ix_configuration_meta_application", "application_id"),
                      Index("ix_configuration_meta_tenant", "tenant_id"))
    tenant_id: Mapped[str] = _tenant_column()
    config_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("config_snapshots.config_id", name="fk_configuration_meta_config"),
        primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    application_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SearchSpaceRow(Base):
    __tablename__ = "search_spaces"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_search_spaces_tenant_name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    tenant_id: Mapped[str] = _tenant_column()
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    application_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)


class SearchSpaceVersionRow(Base):
    __tablename__ = "search_space_versions"
    __table_args__ = (UniqueConstraint("search_space_id", "version",
                                       name="uq_search_space_versions_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    search_space_id: Mapped[str] = mapped_column(
        ForeignKey("search_spaces.id", name="fk_search_space_versions_space"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    definition_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DatasetRow(Base):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_datasets_tenant_name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    tenant_id: Mapped[str] = _tenant_column()
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    source_dataset_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)


class DatasetVersionLinkRow(Base):
    """Binds (dataset, version number) to an immutable content row in ``dataset_versions``."""

    __tablename__ = "dataset_version_links"
    __table_args__ = (UniqueConstraint("dataset_id", "version", name="uq_dataset_version_links"),
                      Index("ix_dataset_version_links_hash", "content_hash"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    dataset_id: Mapped[str] = mapped_column(
        ForeignKey("datasets.id", name="fk_dataset_version_links_dataset"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.content_hash", name="fk_dataset_version_links_content"))
    note: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(32), default="api")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditEventRow(Base):
    """Append-only catalog audit trail (holdout reveals, destructive operations)."""

    __tablename__ = "catalog_audit_events"
    __table_args__ = (Index("ix_catalog_audit_events_subject", "subject_type", "subject_id"),
                      Index("ix_catalog_audit_events_tenant", "tenant_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    tenant_id: Mapped[str] = _tenant_column()
    kind: Mapped[str] = mapped_column(String(64), index=True)
    subject_type: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    detail_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CustomConstraintRow(Base):
    __tablename__ = "custom_constraints"
    __table_args__ = (PrimaryKeyConstraint("tenant_id", "id", name="pk_custom_constraints"),)
    tenant_id: Mapped[str] = _tenant_column()
    id: Mapped[str] = mapped_column(String(64))
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EvaluationMetaRow(Base):
    """Links an immutable ``evaluations`` row to the application/dataset it was run against."""

    __tablename__ = "evaluation_meta"
    __table_args__ = (Index("ix_evaluation_meta_application", "application_id"),
                      Index("ix_evaluation_meta_dataset", "dataset_id"))
    evaluation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("evaluations.id", name="fk_evaluation_meta_evaluation"),
        primary_key=True)
    application_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dataset_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    dataset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dataset_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evaluator_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    n_cases_requested: Mapped[int] = mapped_column(Integer, default=0)
    notes_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
