"""Translation Lab audit remediation (stage 3, A1-A11): experiment lease and work-unit claim, Lab call journal,
benchmark campaigns and phases (budget hierarchy), cost scopes on the ledger, explicit approval of paid engine
jobs, experiment versions and reproducibility record, human review history, revocable approvals.

Adds columns and tables only; existing rows keep their values (unit keys are derived from existing columns).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-16 17:30:00
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    # cost scopes on the ledger (campaign / phase / experiment / unit / engine job limits)
    op.add_column('usage_ledger', sa.Column('scopes', JSONB, nullable=True))
    op.create_index('ix_usage_ledger_scopes', 'usage_ledger', ['scopes'], postgresql_using='gin')

    # paid engine jobs need an explicit approval (A3); one engine job per Lab unit (A4)
    op.add_column('translation_jobs', sa.Column('approval', JSONB, nullable=True))
    op.create_index('uq_translation_jobs_lab_unit', 'translation_jobs', ['ref_id'], unique=True,
                    postgresql_where=sa.text("ref_type = 'lab'"))

    op.create_table('lab_campaigns',
                    sa.Column('id', sa.UUID(), nullable=False),
                    sa.Column('key', sa.String(length=80), nullable=False),
                    sa.Column('title', sa.String(length=200), nullable=False),
                    sa.Column('limit_amount', sa.Numeric(14, 6), nullable=False),
                    sa.Column('currency', sa.String(length=3), nullable=False),
                    sa.Column('note', sa.Text(), nullable=True),
                    sa.Column('created_by', sa.String(length=320), nullable=True),
                    sa.Column('created_at', TS, nullable=False),
                    sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('key'))
    op.create_table('lab_phases',
                    sa.Column('id', sa.UUID(), nullable=False),
                    sa.Column('campaign_id', sa.UUID(), nullable=False),
                    sa.Column('key', sa.String(length=20), nullable=False),
                    sa.Column('title', sa.String(length=200), nullable=False),
                    sa.Column('limit_amount', sa.Numeric(14, 6), nullable=False),
                    sa.Column('status', sa.String(length=12), nullable=False),
                    sa.Column('approved_by', sa.String(length=320), nullable=True),
                    sa.Column('approved_at', TS, nullable=True),
                    sa.Column('note', sa.Text(), nullable=True),
                    sa.Column('created_at', TS, nullable=False),
                    sa.ForeignKeyConstraint(['campaign_id'], ['lab_campaigns.id']),
                    sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('campaign_id', 'key'))

    for name, col in (('phase_id', sa.Column('phase_id', sa.UUID(), nullable=True)),
                      ('unit_max_cost', sa.Column('unit_max_cost', sa.Numeric(14, 6), nullable=True)),
                      ('parent_id', sa.Column('parent_id', sa.UUID(), nullable=True)),
                      ('version', sa.Column('version', sa.Integer(), server_default='1', nullable=False)),
                      ('reproducibility', sa.Column('reproducibility', JSONB, server_default='{}', nullable=False)),
                      ('approved_sha256', sa.Column('approved_sha256', sa.String(length=64), nullable=True)),
                      ('approved_paid', sa.Column('approved_paid', sa.Boolean(), nullable=True)),
                      ('lease_owner', sa.Column('lease_owner', sa.String(length=64), nullable=True)),
                      ('lease_until', sa.Column('lease_until', TS, nullable=True)),
                      ('heartbeat_at', sa.Column('heartbeat_at', TS, nullable=True))):
        op.add_column('lab_experiments', col)
    op.create_foreign_key('fk_lab_experiments_phase', 'lab_experiments', 'lab_phases', ['phase_id'], ['id'])
    op.create_foreign_key('fk_lab_experiments_parent', 'lab_experiments', 'lab_experiments', ['parent_id'], ['id'])

    op.add_column('lab_runs', sa.Column('unit_key', sa.String(length=64), nullable=True))
    op.execute("UPDATE lab_runs SET unit_key = encode(sha256(convert_to(experiment_id::text || '|' || config_key "
               "|| '|' || sample_key || '|' || repeat::text, 'UTF8')), 'hex')")
    op.alter_column('lab_runs', 'unit_key', nullable=False)
    op.create_unique_constraint('uq_lab_runs_unit_key', 'lab_runs', ['unit_key'])
    op.add_column('lab_runs', sa.Column('claim_owner', sa.String(length=64), nullable=True))
    op.add_column('lab_runs', sa.Column('claim_until', TS, nullable=True))
    op.add_column('lab_runs', sa.Column('final_review_id', sa.UUID(), nullable=True))
    op.add_column('lab_runs', sa.Column('final_basis', sa.String(length=24), nullable=True))

    op.create_table('lab_calls',
                    sa.Column('id', sa.UUID(), nullable=False),
                    sa.Column('run_id', sa.UUID(), nullable=False),
                    sa.Column('stage', sa.String(length=12), nullable=False),
                    sa.Column('call_key', sa.String(length=64), nullable=False),
                    sa.Column('model_id', sa.String(length=40), nullable=False),
                    sa.Column('model_name', sa.String(length=200), nullable=False),
                    sa.Column('request_sha256', sa.String(length=64), nullable=False),
                    sa.Column('status', sa.String(length=10), nullable=False),
                    sa.Column('is_mock', sa.Boolean(), nullable=False),
                    sa.Column('text', sa.Text(), nullable=True),
                    sa.Column('ledger_id', sa.UUID(), nullable=True),
                    sa.Column('input_tokens', sa.Integer(), nullable=False),
                    sa.Column('output_tokens', sa.Integer(), nullable=False),
                    sa.Column('cost', sa.Float(), nullable=False),
                    sa.Column('ms', sa.Integer(), nullable=False),
                    sa.Column('model_reported', sa.String(length=200), nullable=True),
                    sa.Column('error', sa.Text(), nullable=True),
                    sa.Column('worker', sa.String(length=64), nullable=True),
                    sa.Column('created_at', TS, nullable=False),
                    sa.Column('finished_at', TS, nullable=True),
                    sa.ForeignKeyConstraint(['run_id'], ['lab_runs.id'], ondelete='CASCADE'),
                    sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('call_key'))
    op.create_index('ix_lab_calls_run', 'lab_calls', ['run_id'])

    op.create_table('lab_reviews',
                    sa.Column('id', sa.UUID(), nullable=False),
                    sa.Column('run_id', sa.UUID(), nullable=False),
                    sa.Column('reviewer', sa.String(length=320), nullable=False),
                    sa.Column('version', sa.Integer(), nullable=False),
                    sa.Column('scores', JSONB, nullable=False),
                    sa.Column('critical', JSONB, nullable=False),
                    sa.Column('note', sa.Text(), nullable=True),
                    sa.Column('edit', JSONB, nullable=False),
                    sa.Column('edit_volume', sa.Float(), nullable=True),
                    sa.Column('weighted', sa.Float(), nullable=True),
                    sa.Column('supersedes_id', sa.UUID(), nullable=True),
                    sa.Column('created_at', TS, nullable=False),
                    sa.ForeignKeyConstraint(['run_id'], ['lab_runs.id'], ondelete='CASCADE'),
                    sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('run_id', 'reviewer', 'version'))
    op.create_index('ix_lab_reviews_run', 'lab_reviews', ['run_id'])
    # reviews made before this migration become version 1 of their reviewer (nothing is lost)
    op.execute("INSERT INTO lab_reviews (id, run_id, reviewer, version, scores, critical, note, edit, weighted, "
               "created_at) SELECT gen_random_uuid(), id, coalesce(reviewed_by, 'unknown'), 1, human_scores, "
               "human_critical, human_note, human_edit, human_score, coalesce(reviewed_at, now()) FROM lab_runs "
               "WHERE reviewed_at IS NOT NULL")

    op.add_column('lab_approvals', sa.Column('status', sa.String(length=12), server_default='active', nullable=False))
    op.add_column('lab_approvals', sa.Column('supersedes_id', sa.UUID(), nullable=True))
    op.add_column('lab_approvals', sa.Column('superseded_by_id', sa.UUID(), nullable=True))
    op.add_column('lab_approvals', sa.Column('revoked_by', sa.String(length=320), nullable=True))
    op.add_column('lab_approvals', sa.Column('revoked_at', TS, nullable=True))
    op.add_column('lab_approvals', sa.Column('revoke_reason', sa.Text(), nullable=True))


def downgrade() -> None:
    for c in ('revoke_reason', 'revoked_at', 'revoked_by', 'superseded_by_id', 'supersedes_id', 'status'):
        op.drop_column('lab_approvals', c)
    op.drop_index('ix_lab_reviews_run', table_name='lab_reviews')
    op.drop_table('lab_reviews')
    op.drop_index('ix_lab_calls_run', table_name='lab_calls')
    op.drop_table('lab_calls')
    for c in ('final_basis', 'final_review_id', 'claim_until', 'claim_owner'):
        op.drop_column('lab_runs', c)
    op.drop_constraint('uq_lab_runs_unit_key', 'lab_runs', type_='unique')
    op.drop_column('lab_runs', 'unit_key')
    op.drop_constraint('fk_lab_experiments_parent', 'lab_experiments', type_='foreignkey')
    op.drop_constraint('fk_lab_experiments_phase', 'lab_experiments', type_='foreignkey')
    for c in ('heartbeat_at', 'lease_until', 'lease_owner', 'approved_paid', 'approved_sha256', 'reproducibility',
              'version', 'parent_id', 'unit_max_cost', 'phase_id'):
        op.drop_column('lab_experiments', c)
    op.drop_table('lab_phases')
    op.drop_table('lab_campaigns')
    op.drop_index('uq_translation_jobs_lab_unit', table_name='translation_jobs')
    op.drop_column('translation_jobs', 'approval')
    op.drop_index('ix_usage_ledger_scopes', table_name='usage_ledger')
    op.drop_column('usage_ledger', 'scopes')
