"""Integrated analytics and catalog schema (explicit, frozen DDL).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28

This revision defines every table it creates *explicitly*: it deliberately does not import the
live ORM models or ``MetaData``. An ORM model can therefore change in a later revision (e.g. the
tenant columns added by ``0004``) without silently changing what ``0003`` builds.
Do not edit the table definitions below; add a new revision instead.

It is check-first so databases created by the pre-Alembic catalog milestone (built without Alembic and
stamped at 0001) can still be upgraded: a table that already exists is left alone.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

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


def _existing() -> set[str]:
    return set(inspect(op.get_bind()).get_table_names())


def _create_applications() -> None:
    op.create_table('applications',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('type', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('spec_json', sa.JSON(), nullable=False),
        sa.Column('spec_hash', sa.String(length=64), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('builtin', sa.Boolean(), nullable=False),
        sa.Column('last_test_json', sa.JSON(), nullable=True),
        sa.Column('last_test_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name', name='uq_applications_name')
    )
    op.create_index('ix_applications_type', 'applications', ['type'], unique=False)


def _create_custom_parameters() -> None:
    op.create_table('custom_parameters',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('definition_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )


def _create_search_spaces() -> None:
    op.create_table('search_spaces',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('application_id', sa.String(length=64), nullable=True),
        sa.Column('current_version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name', name='uq_search_spaces_name')
    )


def _create_datasets() -> None:
    op.create_table('datasets',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('tags_json', sa.JSON(), nullable=False),
        sa.Column('current_version', sa.Integer(), nullable=False),
        sa.Column('builtin', sa.Boolean(), nullable=False),
        sa.Column('source_dataset_id', sa.String(length=36), nullable=True),
        sa.Column('source_version', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name', name='uq_datasets_name')
    )


def _create_custom_constraints() -> None:
    op.create_table('custom_constraints',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('spec_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )


def _create_configuration_meta() -> None:
    op.create_table('configuration_meta',
        sa.Column('config_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=True),
        sa.Column('application_id', sa.String(length=64), nullable=True),
        sa.Column('tags_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['config_id'], ['config_snapshots.config_id'], name='fk_configuration_meta_config'),
        sa.PrimaryKeyConstraint('config_id')
    )
    op.create_index('ix_configuration_meta_application', 'configuration_meta', ['application_id'], unique=False)


def _create_search_space_versions() -> None:
    op.create_table('search_space_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('search_space_id', sa.String(length=36), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('definition_json', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['search_space_id'], ['search_spaces.id'], name='fk_search_space_versions_space'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('search_space_id', 'version', name='uq_search_space_versions_version')
    )
    op.create_index(op.f('ix_search_space_versions_search_space_id'), 'search_space_versions', ['search_space_id'], unique=False)


def _create_dataset_version_links() -> None:
    op.create_table('dataset_version_links',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['content_hash'], ['dataset_versions.content_hash'], name='fk_dataset_version_links_content'),
        sa.ForeignKeyConstraint(['dataset_id'], ['datasets.id'], name='fk_dataset_version_links_dataset'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dataset_id', 'version', name='uq_dataset_version_links')
    )
    op.create_index(op.f('ix_dataset_version_links_dataset_id'), 'dataset_version_links', ['dataset_id'], unique=False)
    op.create_index('ix_dataset_version_links_hash', 'dataset_version_links', ['content_hash'], unique=False)


def _create_catalog_audit_events() -> None:
    op.create_table('catalog_audit_events',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('subject_type', sa.String(length=32), nullable=False),
        sa.Column('subject_id', sa.String(length=64), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('detail_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_catalog_audit_events_kind'), 'catalog_audit_events', ['kind'], unique=False)
    op.create_index('ix_catalog_audit_events_subject', 'catalog_audit_events', ['subject_type', 'subject_id'], unique=False)


def _create_evaluation_meta() -> None:
    op.create_table('evaluation_meta',
        sa.Column('evaluation_id', sa.String(length=36), nullable=False),
        sa.Column('application_id', sa.String(length=64), nullable=True),
        sa.Column('dataset_id', sa.String(length=36), nullable=True),
        sa.Column('dataset_version', sa.Integer(), nullable=True),
        sa.Column('dataset_hash', sa.String(length=64), nullable=True),
        sa.Column('evaluator_ids_json', sa.JSON(), nullable=False),
        sa.Column('n_cases_requested', sa.Integer(), nullable=False),
        sa.Column('notes_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['evaluation_id'], ['evaluations.id'], name='fk_evaluation_meta_evaluation'),
        sa.PrimaryKeyConstraint('evaluation_id')
    )
    op.create_index('ix_evaluation_meta_application', 'evaluation_meta', ['application_id'], unique=False)
    op.create_index('ix_evaluation_meta_dataset', 'evaluation_meta', ['dataset_id'], unique=False)


def _create_analysis_results() -> None:
    op.create_table('analysis_results',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('study_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('params_json', sa.JSON(), nullable=False),
        sa.Column('payload_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['study_id'], ['studies.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('study_id', 'kind', 'fingerprint')
    )
    op.create_index(op.f('ix_analysis_results_study_id'), 'analysis_results', ['study_id'], unique=False)
    op.create_index('ix_analysis_study_kind', 'analysis_results', ['study_id', 'kind'], unique=False)


def _create_comparisons() -> None:
    op.create_table('comparisons',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('study_id', sa.String(length=36), nullable=True),
        sa.Column('baseline_evaluation_id', sa.String(length=36), nullable=False),
        sa.Column('candidate_evaluation_id', sa.String(length=36), nullable=False),
        sa.Column('fingerprint', sa.String(length=64), nullable=False),
        sa.Column('params_json', sa.JSON(), nullable=False),
        sa.Column('payload_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['baseline_evaluation_id'], ['evaluations.id'], ),
        sa.ForeignKeyConstraint(['candidate_evaluation_id'], ['evaluations.id'], ),
        sa.ForeignKeyConstraint(['study_id'], ['studies.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('baseline_evaluation_id', 'candidate_evaluation_id', 'fingerprint')
    )
    op.create_index(op.f('ix_comparisons_study_id'), 'comparisons', ['study_id'], unique=False)


def upgrade() -> None:
    existing = _existing()
    if "applications" not in existing:
        _create_applications()
    if "custom_parameters" not in existing:
        _create_custom_parameters()
    if "search_spaces" not in existing:
        _create_search_spaces()
    if "datasets" not in existing:
        _create_datasets()
    if "custom_constraints" not in existing:
        _create_custom_constraints()
    if "configuration_meta" not in existing:
        _create_configuration_meta()
    if "search_space_versions" not in existing:
        _create_search_space_versions()
    if "dataset_version_links" not in existing:
        _create_dataset_version_links()
    if "catalog_audit_events" not in existing:
        _create_catalog_audit_events()
    if "evaluation_meta" not in existing:
        _create_evaluation_meta()
    if "analysis_results" not in existing:
        _create_analysis_results()
    if "comparisons" not in existing:
        _create_comparisons()


def downgrade() -> None:
    existing = _existing()
    for name in reversed(ADDED_TABLES):
        if name in existing:
            op.drop_table(name)
