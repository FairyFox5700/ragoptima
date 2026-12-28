"""SQLAlchemy 2 models.

Local default is SQLite; the schema uses only portable types (``JSON`` maps to JSONB-capable
``JSON`` on PostgreSQL via the generic type; swap to ``postgresql.JSONB`` when adding Alembic
migrations for the PostgreSQL target). Primary keys are UUID strings.

Immutability: config snapshots, dataset versions and trials are protected by ORM event
listeners that reject UPDATE and DELETE (see :mod:`ragoptima.persistence.repository`).
Studies and evaluations-in-progress are mutable only in their lifecycle fields.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class ConfigSnapshotRow(Base):
    __tablename__ = "config_snapshots"
    config_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    values_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    hash: Mapped[str] = mapped_column(String(64), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("config_snapshots.config_id"))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DatasetVersionRow(Base):
    __tablename__ = "dataset_versions"
    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(Integer)
    cases_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    partitions_json: Mapped[dict[str, list[str]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StudyRow(Base):
    __tablename__ = "studies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200))
    algorithm: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="created", index=True)
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    baseline_config_id: Mapped[str] = mapped_column(ForeignKey("config_snapshots.config_id"))
    dataset_key: Mapped[str] = mapped_column(String(64))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class TrialRow(Base):
    __tablename__ = "trials"
    __table_args__ = (UniqueConstraint("study_id", "number"), Index("ix_trials_study_state", "study_id", "state"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    study_id: Mapped[str] = mapped_column(ForeignKey("studies.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))  # complete | partial | failed
    config_id: Mapped[str | None] = mapped_column(ForeignKey("config_snapshots.config_id"))
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    config_hash: Mapped[str] = mapped_column(String(64), default="")
    partition: Mapped[str] = mapped_column(String(16), default="train")
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    score: Mapped[float | None] = mapped_column(Float)
    feasible: Mapped[bool] = mapped_column(Boolean, default=True)
    violations_json: Mapped[list[str]] = mapped_column(JSON)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EvaluationRow(Base):
    __tablename__ = "evaluations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    kind: Mapped[str] = mapped_column(String(32), index=True)  # baseline | validation | holdout
    partition: Mapped[str] = mapped_column(String(16))
    study_id: Mapped[str | None] = mapped_column(ForeignKey("studies.id"), index=True)
    config_id: Mapped[str] = mapped_column(ForeignKey("config_snapshots.config_id"))
    aggregate_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    cases_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TrialCaseRow(Base):
    """Per-case results of each trial (kept out of ``trials`` to keep listing cheap)."""

    __tablename__ = "trial_cases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    trial_id: Mapped[str] = mapped_column(ForeignKey("trials.id"), index=True)
    case_id: Mapped[str] = mapped_column(String(64))
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON)


class ExportRow(Base):
    __tablename__ = "exports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    study_id: Mapped[str] = mapped_column(ForeignKey("studies.id"), index=True)
    config_id: Mapped[str] = mapped_column(ForeignKey("config_snapshots.config_id"))
    fmt: Mapped[str] = mapped_column(String(8))
    approved_by: Mapped[str] = mapped_column(String(200))
    holdout_evaluation_id: Mapped[str | None] = mapped_column(ForeignKey("evaluations.id"))
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AnalysisRow(Base):
    """Stored analytics result for a study (importance, sensitivity, correlations, interactions,
    trade-offs, recommendations, composed report). Append-only; at most one row per
    (study, kind, input fingerprint), so identical requests are served from storage."""

    __tablename__ = "analysis_results"
    __table_args__ = (UniqueConstraint("study_id", "kind", "fingerprint"),
                      Index("ix_analysis_study_kind", "study_id", "kind"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    study_id: Mapped[str] = mapped_column(ForeignKey("studies.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(64))
    params_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ComparisonRow(Base):
    """Stored paired comparison of two evaluations. Append-only."""

    __tablename__ = "comparisons"
    __table_args__ = (UniqueConstraint("baseline_evaluation_id", "candidate_evaluation_id",
                                       "fingerprint"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    study_id: Mapped[str | None] = mapped_column(ForeignKey("studies.id"), index=True)
    baseline_evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id"))
    candidate_evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    params_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
