"""HY-MT stage 1: model types (GENERAL_LLM / MACHINE_TRANSLATION), dynamic family registry, MT model specs.

Adds one table and three columns; changes no existing value except filling model_type = machine_translation,
spec_key and prompt_template_set for models whose provider id already names a Hy-MT model (none on prod today).
Families are seeded from data/ai_model_families.json by the application (first read or `seed-model-families`).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-16 09:30:00
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0020'
down_revision = '0019'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('ai_model_families',
    sa.Column('key', sa.String(length=40), nullable=False),
    sa.Column('title', sa.String(length=120), nullable=False),
    sa.Column('vendor', sa.String(length=120), nullable=True),
    sa.Column('patterns', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('mt_patterns', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('docs_url', sa.String(length=500), nullable=True),
    sa.Column('direct_api', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('source', sa.String(length=20), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_model_families')),
    sa.UniqueConstraint('key', name=op.f('uq_ai_model_families_key'))
    )
    op.add_column('ai_models', sa.Column('model_type', sa.String(length=30), server_default='general_llm', nullable=False))
    op.add_column('ai_models', sa.Column('spec_key', sa.String(length=100), nullable=True))
    op.add_column('ai_models', sa.Column('prompt_template_set', sa.String(length=40), nullable=True))
    keys = [("hy-mt1.5", s) for s in ("1.8b", "7b")] + [(v, s) for v in ("hy-mt2", "hy-mt3") for s in ("1.8b", "7b", "30b-a3b")]
    for ver, size in keys:
        if True:
            key = f"{ver}-{size}"
            op.execute(sa.text(
                "UPDATE ai_models SET model_type='machine_translation', spec_key=:k, prompt_template_set=:t, "
                "model_family=COALESCE(model_family, 'hy-mt') WHERE lower(model_name) LIKE :p"
            ).bindparams(k=key, t=ver, p=f"%{key}%"))


def downgrade() -> None:
    op.drop_column('ai_models', 'prompt_template_set')
    op.drop_column('ai_models', 'spec_key')
    op.drop_column('ai_models', 'model_type')
    op.drop_table('ai_model_families')
