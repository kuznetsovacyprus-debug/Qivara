"""Translation Lab (stage 3): versioned datasets and rubrics, experiments, runs per configuration x sample x
repeat, owner approvals (records only, no production effect). Adds five tables; changes no existing table.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-16 12:40:00
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('lab_datasets',
    sa.Column('key', sa.String(length=80), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('origin', sa.String(length=20), nullable=False),
    sa.Column('samples', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('han', sa.Integer(), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=320), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lab_datasets')),
    sa.UniqueConstraint('key', 'version', name=op.f('uq_lab_datasets_key_version'))
    )
    op.create_table('lab_rubrics',
    sa.Column('version', sa.String(length=40), nullable=False),
    sa.Column('weights', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('critical_types', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('judge_prompt', sa.Text(), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=320), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lab_rubrics')),
    sa.UniqueConstraint('version', name=op.f('uq_lab_rubrics_version'))
    )
    op.create_table('lab_experiments',
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('target_lang', sa.String(length=5), nullable=False),
    sa.Column('dataset_id', sa.UUID(), nullable=False),
    sa.Column('sample_keys', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('configs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('repeats', sa.Integer(), nullable=False),
    sa.Column('rubric_id', sa.UUID(), nullable=False),
    sa.Column('judge_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('blind', sa.Boolean(), nullable=False),
    sa.Column('revealed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revealed_by', sa.String(length=320), nullable=True),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('estimate', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('max_budget', sa.Numeric(precision=14, scale=6), nullable=True),
    sa.Column('approved_by', sa.String(length=320), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('config_sha256', sa.String(length=64), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=320), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['dataset_id'], ['lab_datasets.id'], name=op.f('fk_lab_experiments_dataset_id_lab_datasets')),
    sa.ForeignKeyConstraint(['rubric_id'], ['lab_rubrics.id'], name=op.f('fk_lab_experiments_rubric_id_lab_rubrics')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lab_experiments'))
    )
    op.create_table('lab_approvals',
    sa.Column('experiment_id', sa.UUID(), nullable=False),
    sa.Column('config_key', sa.String(length=40), nullable=False),
    sa.Column('target_lang', sa.String(length=5), nullable=False),
    sa.Column('genre', sa.String(length=40), nullable=True),
    sa.Column('tier', sa.String(length=12), nullable=False),
    sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('approved_by', sa.String(length=320), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.ForeignKeyConstraint(['experiment_id'], ['lab_experiments.id'], name=op.f('fk_lab_approvals_experiment_id_lab_experiments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lab_approvals'))
    )
    op.create_table('lab_runs',
    sa.Column('experiment_id', sa.UUID(), nullable=False),
    sa.Column('config_key', sa.String(length=40), nullable=False),
    sa.Column('sample_key', sa.String(length=80), nullable=False),
    sa.Column('repeat', sa.Integer(), nullable=False),
    sa.Column('blind_label', sa.String(length=4), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('translation_job_id', sa.UUID(), nullable=True),
    sa.Column('raw', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('edited', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('final', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('stages', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('auto_checks', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('judge_scores', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('human_scores', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('human_critical', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('human_edit', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('human_note', sa.Text(), nullable=True),
    sa.Column('reviewed_by', sa.String(length=320), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('judge_score', sa.Float(), nullable=True),
    sa.Column('human_score', sa.Float(), nullable=True),
    sa.Column('auto_score', sa.Float(), nullable=True),
    sa.Column('critical_count', sa.Integer(), nullable=False),
    sa.Column('costs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('tokens', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('latency_ms', sa.Integer(), nullable=False),
    sa.Column('han', sa.Integer(), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['experiment_id'], ['lab_experiments.id'], name=op.f('fk_lab_runs_experiment_id_lab_experiments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lab_runs')),
    sa.UniqueConstraint('experiment_id', 'config_key', 'sample_key', 'repeat', name=op.f('uq_lab_runs_experiment_id_config_key_sample_key_repeat'))
    )
    op.create_index('ix_lab_runs_experiment', 'lab_runs', ['experiment_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_lab_runs_experiment', table_name='lab_runs')
    op.drop_table('lab_runs')
    op.drop_table('lab_approvals')
    op.drop_table('lab_experiments')
    op.drop_table('lab_rubrics')
    op.drop_table('lab_datasets')
