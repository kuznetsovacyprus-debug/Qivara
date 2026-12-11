"""provider registry: connection status, auth type, rate limits, data policy

Translation Lab & Multi-Model AI Engine, phase A. Only adds columns to ai_providers; existing providers keep
working unchanged (auth_type defaults to bearer, status to unknown until the first free connection check).
Provider budgets need no schema change: budgets.scope gains the value "provider".

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-11 21:20:00
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('ai_providers', sa.Column('auth_type', sa.String(length=20), server_default='bearer', nullable=False))
    op.add_column('ai_providers', sa.Column('connection_status', sa.String(length=20), server_default='unknown',
                                            nullable=False))
    op.add_column('ai_providers', sa.Column('connection_error', sa.String(length=500), nullable=True))
    op.add_column('ai_providers', sa.Column('last_connection_check', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ai_providers', sa.Column('remote_model_count', sa.Integer(), nullable=True))
    op.add_column('ai_providers', sa.Column('rate_limits', postgresql.JSONB(astext_type=sa.Text()), server_default='{}',
                                            nullable=False))
    op.add_column('ai_providers', sa.Column('data_policy', postgresql.JSONB(astext_type=sa.Text()), server_default='{}',
                                            nullable=False))


def downgrade() -> None:
    for c in ('data_policy', 'rate_limits', 'remote_model_count', 'last_connection_check', 'connection_error',
              'connection_status', 'auth_type'):
        op.drop_column('ai_providers', c)
