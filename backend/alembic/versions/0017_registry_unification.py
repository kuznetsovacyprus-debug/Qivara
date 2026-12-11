"""registry unification: every content cluster is a canonical work (core_works)

QIVARA MASTER V3, stage 00 plan (M3). Core owns the work registry, so content_clusters.id must be a
core_works.id (canonical_work_id). Illustration, Edition, premiere plans and collections already key on the
cluster id, so they switch to canonical_work_id with no change of their own rows.

Backfill, for each cluster that has no core_works row with the same id:
- if a core work already stands for the cluster's novel or candidate, a new work row is still created with the
  cluster's id (so no id changes anywhere) and marked merged_into the existing work, the same way the registry
  records any resolved duplicate. The old id keeps working through merged_into.
- otherwise a work row is created from the cluster's titles.
Then a foreign key content_clusters.id -> core_works.id is added. Nothing is deleted.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-11 20:00:00
"""

from alembic import op

revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None

_INSERT = """
INSERT INTO core_works (id, work_type, title_original, title_zh_hans, title_en, title_ru, description, genres,
    character_names, metadata_sources, conflicts, novel_id, candidate_id, merged_into_id, discovery_status,
    match_status, translation_rights_status, publication_permission_status, priority_breakdown, notes)
SELECT c.id, 'novel', c.title_zh, c.title_zh, c.title_en, c.title_ru, '{}'::jsonb, '[]'::jsonb, '[]'::jsonb,
    jsonb_build_array(jsonb_build_object('source', 'factory:content_cluster', 'url', NULL,
                                         'fields', jsonb_build_array('title_original', 'title_en', 'title_ru'),
                                         'observed_at', now())),
    '[]'::jsonb,
    CASE WHEN ex.id IS NULL THEN c.novel_id END,
    CASE WHEN ex.id IS NULL THEN c.candidate_id END,
    ex.id,
    'discovered',
    CASE WHEN c.has_confirmed_adaptation THEN 'confirmed' ELSE 'none' END,
    'unknown', 'unknown', '{}'::jsonb,
    CASE WHEN ex.id IS NULL THEN 'created from Factory content cluster (migration 0017)'
         ELSE 'Factory content cluster id, merged into the existing work (migration 0017)' END
FROM content_clusters c
LEFT JOIN LATERAL (
    SELECT w.id FROM core_works w
    WHERE (c.novel_id IS NOT NULL AND w.novel_id = c.novel_id)
       OR (c.candidate_id IS NOT NULL AND w.candidate_id = c.candidate_id)
    ORDER BY w.created_at LIMIT 1
) ex ON true
WHERE NOT EXISTS (SELECT 1 FROM core_works w2 WHERE w2.id = c.id)
"""


def upgrade() -> None:
    op.execute(_INSERT)
    op.create_foreign_key(op.f('fk_content_clusters_id_core_works'), 'content_clusters', 'core_works',
                          ['id'], ['id'], ondelete='CASCADE')


def downgrade() -> None:
    # The work rows stay: they are registry data now and other modules may reference them.
    op.drop_constraint(op.f('fk_content_clusters_id_core_works'), 'content_clusters', type_='foreignkey')
