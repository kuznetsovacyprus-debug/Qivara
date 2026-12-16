"""Translation Engine stage 2: Model Capability Registry, translation jobs and chunk checkpoints.

Adds four tables (capabilities, jobs with a single-runner lease, chunk checkpoints, call journal); changes no existing table or value.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-16 10:30:00
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0021'
down_revision = '0020'
branch_labels = None
depends_on = None

J = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table('ai_model_capabilities',
    sa.Column('model_id', sa.UUID(), nullable=False),
    sa.Column('key', sa.String(length=40), nullable=False),
    sa.Column('value', J, nullable=False),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('source', sa.String(length=500), nullable=True),
    sa.Column('checked_on', sa.String(length=10), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('set_by', sa.String(length=320), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['model_id'], ['ai_models.id'], name=op.f('fk_ai_model_capabilities_model_id_ai_models'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_model_capabilities')),
    sa.UniqueConstraint('model_id', 'key', name=op.f('uq_ai_model_capabilities_model_id_key'))
    )
    op.create_table('translation_jobs',
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('domain', sa.String(length=20), nullable=False),
    sa.Column('source_lang', sa.String(length=10), nullable=False),
    sa.Column('target_lang', sa.String(length=10), nullable=False),
    sa.Column('ref_type', sa.String(length=30), nullable=True),
    sa.Column('ref_id', sa.String(length=80), nullable=True),
    sa.Column('novel_id', sa.UUID(), nullable=True),
    sa.Column('chapter_id', sa.UUID(), nullable=True),
    sa.Column('source_revision', sa.Integer(), nullable=True),
    sa.Column('source_sha256', sa.String(length=64), nullable=False),
    sa.Column('segments', J, nullable=False),
    sa.Column('config', J, nullable=False),
    sa.Column('config_sha256', sa.String(length=64), nullable=False),
    sa.Column('terminology', J, nullable=False),
    sa.Column('context', J, nullable=False),
    sa.Column('purpose', sa.String(length=20), nullable=False),
    sa.Column('output', J, nullable=False),
    sa.Column('findings', J, nullable=False),
    sa.Column('cost', sa.Float(), nullable=False),
    sa.Column('input_tokens', sa.Integer(), nullable=False),
    sa.Column('output_tokens', sa.Integer(), nullable=False),
    sa.Column('calls', sa.Integer(), nullable=False),
    sa.Column('latency_ms', sa.Integer(), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=320), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('translation_revision_id', sa.UUID(), nullable=True),
    sa.Column('identity_lock', J, nullable=False),
    sa.Column('lease_owner', sa.String(length=64), nullable=True),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_translation_jobs'))
    )
    op.create_index('ix_translation_jobs_ref', 'translation_jobs', ['ref_type', 'ref_id'], unique=False)
    op.create_table('translation_chunks',
    sa.Column('job_id', sa.UUID(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('segment_ids', J, nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('mode', sa.String(length=30), nullable=True),
    sa.Column('est_input_tokens', sa.Integer(), nullable=False),
    sa.Column('est_output_tokens', sa.Integer(), nullable=False),
    sa.Column('attempts', J, nullable=False),
    sa.Column('result', J, nullable=False),
    sa.Column('findings', J, nullable=False),
    sa.Column('model_name', sa.String(length=200), nullable=True),
    sa.Column('provider_name', sa.String(length=100), nullable=True),
    sa.Column('cost', sa.Float(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.ForeignKeyConstraint(['job_id'], ['translation_jobs.id'], name=op.f('fk_translation_chunks_job_id_translation_jobs'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_translation_chunks')),
    sa.UniqueConstraint('job_id', 'seq', name=op.f('uq_translation_chunks_job_id_seq'))
    )
    op.create_table('translation_calls',
    sa.Column('job_id', sa.UUID(), nullable=False),
    sa.Column('chunk_seq', sa.Integer(), nullable=False),
    sa.Column('call_key', sa.String(length=64), nullable=False),
    sa.Column('model_name', sa.String(length=200), nullable=False),
    sa.Column('request_sha256', sa.String(length=64), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('stop_reason', sa.String(length=40), nullable=True),
    sa.Column('ledger_id', sa.UUID(), nullable=True),
    sa.Column('input_tokens', sa.Integer(), nullable=False),
    sa.Column('output_tokens', sa.Integer(), nullable=False),
    sa.Column('cost', sa.Float(), nullable=False),
    sa.Column('is_mock', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.ForeignKeyConstraint(['job_id'], ['translation_jobs.id'], name=op.f('fk_translation_calls_job_id_translation_jobs'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_translation_calls')),
    sa.UniqueConstraint('call_key', name=op.f('uq_translation_calls_call_key'))
    )


def downgrade() -> None:
    op.drop_table('translation_calls')
    op.drop_table('translation_chunks')
    op.drop_index('ix_translation_jobs_ref', table_name='translation_jobs')
    op.drop_table('translation_jobs')
    op.drop_table('ai_model_capabilities')
