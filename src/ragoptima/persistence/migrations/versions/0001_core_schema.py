"""Core schema: config snapshots, datasets, studies, trials, evaluations, exports

Revision ID: 0001
Revises: None
Create Date: 2026-12-27
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('config_snapshots',
    sa.Column('config_id', sa.String(length=36), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('values_json', sa.JSON(), nullable=False),
    sa.Column('hash', sa.String(length=64), nullable=False),
    sa.Column('parent_id', sa.String(length=36), nullable=True),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['parent_id'], ['config_snapshots.config_id'], ),
    sa.PrimaryKeyConstraint('config_id')
    )
    op.create_index(op.f('ix_config_snapshots_hash'), 'config_snapshots', ['hash'], unique=False)
    op.create_table('dataset_versions',
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('cases_json', sa.JSON(), nullable=False),
    sa.Column('partitions_json', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('content_hash')
    )
    op.create_table('studies',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('algorithm', sa.String(length=32), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('spec_json', sa.JSON(), nullable=False),
    sa.Column('baseline_config_id', sa.String(length=36), nullable=False),
    sa.Column('dataset_key', sa.String(length=64), nullable=False),
    sa.Column('simulated', sa.Boolean(), nullable=False),
    sa.Column('stop_reason', sa.String(length=64), nullable=True),
    sa.Column('summary_json', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['baseline_config_id'], ['config_snapshots.config_id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_studies_status'), 'studies', ['status'], unique=False)
    op.create_table('evaluations',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('partition', sa.String(length=16), nullable=False),
    sa.Column('study_id', sa.String(length=36), nullable=True),
    sa.Column('config_id', sa.String(length=36), nullable=False),
    sa.Column('aggregate_json', sa.JSON(), nullable=False),
    sa.Column('cases_json', sa.JSON(), nullable=False),
    sa.Column('cost', sa.Float(), nullable=False),
    sa.Column('simulated', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['config_id'], ['config_snapshots.config_id'], ),
    sa.ForeignKeyConstraint(['study_id'], ['studies.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_evaluations_kind'), 'evaluations', ['kind'], unique=False)
    op.create_index(op.f('ix_evaluations_study_id'), 'evaluations', ['study_id'], unique=False)
    op.create_table('trials',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('study_id', sa.String(length=36), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('config_id', sa.String(length=36), nullable=True),
    sa.Column('config_json', sa.JSON(), nullable=False),
    sa.Column('config_hash', sa.String(length=64), nullable=False),
    sa.Column('partition', sa.String(length=16), nullable=False),
    sa.Column('metrics_json', sa.JSON(), nullable=False),
    sa.Column('score', sa.Float(), nullable=True),
    sa.Column('feasible', sa.Boolean(), nullable=False),
    sa.Column('violations_json', sa.JSON(), nullable=False),
    sa.Column('cost', sa.Float(), nullable=False),
    sa.Column('cached', sa.Boolean(), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['config_id'], ['config_snapshots.config_id'], ),
    sa.ForeignKeyConstraint(['study_id'], ['studies.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('study_id', 'number')
    )
    op.create_index(op.f('ix_trials_study_id'), 'trials', ['study_id'], unique=False)
    op.create_index('ix_trials_study_state', 'trials', ['study_id', 'state'], unique=False)
    op.create_table('exports',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('study_id', sa.String(length=36), nullable=False),
    sa.Column('config_id', sa.String(length=36), nullable=False),
    sa.Column('fmt', sa.String(length=8), nullable=False),
    sa.Column('approved_by', sa.String(length=200), nullable=False),
    sa.Column('holdout_evaluation_id', sa.String(length=36), nullable=True),
    sa.Column('payload', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['config_id'], ['config_snapshots.config_id'], ),
    sa.ForeignKeyConstraint(['holdout_evaluation_id'], ['evaluations.id'], ),
    sa.ForeignKeyConstraint(['study_id'], ['studies.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_exports_study_id'), 'exports', ['study_id'], unique=False)
    op.create_table('trial_cases',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('trial_id', sa.String(length=36), nullable=False),
    sa.Column('case_id', sa.String(length=64), nullable=False),
    sa.Column('result_json', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['trial_id'], ['trials.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_trial_cases_trial_id'), 'trial_cases', ['trial_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_trial_cases_trial_id'), table_name='trial_cases')
    op.drop_table('trial_cases')
    op.drop_index(op.f('ix_exports_study_id'), table_name='exports')
    op.drop_table('exports')
    op.drop_index('ix_trials_study_state', table_name='trials')
    op.drop_index(op.f('ix_trials_study_id'), table_name='trials')
    op.drop_table('trials')
    op.drop_index(op.f('ix_evaluations_study_id'), table_name='evaluations')
    op.drop_index(op.f('ix_evaluations_kind'), table_name='evaluations')
    op.drop_table('evaluations')
    op.drop_index(op.f('ix_studies_status'), table_name='studies')
    op.drop_table('studies')
    op.drop_table('dataset_versions')
    op.drop_index(op.f('ix_config_snapshots_hash'), table_name='config_snapshots')
    op.drop_table('config_snapshots')
