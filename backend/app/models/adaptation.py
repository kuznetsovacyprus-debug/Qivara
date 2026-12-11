"""Adaptation-First content strategy: content clusters (one per original work), their members across modules,
observed signals, cluster analytics and premiere preparation plans.

A content cluster's id is the shared work_id. Other modules (Drama, Website, News, Growth, Shop) reference it
and register their items as cluster members; metadata is not copied into each module. Unknown values stay NULL.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

# Kinds of things a cluster can hold. New modules add members of these kinds without schema changes.
MEMBER_KINDS = ("novel_original", "translation_en", "translation_ru", "drama_series", "short_drama", "film",
                "animation", "news", "article", "seo_page", "social_post", "product")
MEMBER_SYSTEMS = ("factory", "drama", "website", "news", "growth", "shop")
DRAMA_KINDS = ("series", "short", "film", "animation")
DRAMA_KIND_TO_MEMBER = {"series": "drama_series", "short": "short_drama", "film": "film", "animation": "animation"}
PRIORITY_QUEUES = ("adaptation", "general")
SIGNAL_SUBJECTS = ("drama", "cluster", "candidate")


class ContentCluster(Timestamps, Base):
    """Factory's working record for a work. Its id IS the canonical_work_id (core_works.id, owned by Core)."""
    __tablename__ = "content_clusters"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("core_works.id", ondelete="CASCADE"),
                                          primary_key=True)

    slug: Mapped[str] = mapped_column(String(200), unique=True)
    title_zh: Mapped[str | None] = mapped_column(String(500))
    author_zh: Mapped[str | None] = mapped_column(String(300))
    title_en: Mapped[str | None] = mapped_column(String(500))
    title_ru: Mapped[str | None] = mapped_column(String(500))
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="SET NULL"), unique=True)
    novel_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"), unique=True)
    # identified: original novel known (title + author) | unknown: not yet found | disputed: conflicting evidence
    original_status: Mapped[str] = mapped_column(String(20), default="unknown")
    has_confirmed_adaptation: Mapped[bool] = mapped_column(Boolean, default=False)
    availability: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"ru": {...}, "en": {...}} in Qivara
    priority: Mapped[float | None] = mapped_column(Float)  # 0..100 over the known components
    priority_coverage: Mapped[float | None] = mapped_column(Float)  # share of weight backed by data
    priority_effective: Mapped[float | None] = mapped_column(Float)  # ordering key (coverage and queue applied)
    priority_queue: Mapped[str] = mapped_column(String(20), default="general")
    priority_breakdown: Mapped[dict] = mapped_column(JSONB, default=dict)
    priority_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manual_priority: Mapped[float | None] = mapped_column(Float)  # owner override 0..100; wins over the computed value
    manual_priority_note: Mapped[str | None] = mapped_column(String(500))
    # owner's go-ahead for paid translation per locale: {"ru": {"approved_by": .., "max_chapters": n, "at": ..}}
    translation_approval: Mapped[dict] = mapped_column(JSONB, default=dict)
    notes: Mapped[str | None] = mapped_column(Text)


class ClusterMember(UUIDPk, Base):
    """Anything that belongs to a work: the original, a language edition, a drama, an article, a product."""
    __tablename__ = "cluster_members"
    __table_args__ = (UniqueConstraint("cluster_id", "kind", "system", "ref_id"),
                      Index("ix_cluster_members_ref", "system", "ref_type", "ref_id"))

    cluster_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))
    system: Mapped[str] = mapped_column(String(20))  # which module owns the item
    ref_type: Mapped[str] = mapped_column(String(40))  # e.g. novel, drama_adaptation, article, product
    ref_id: Mapped[str] = mapped_column(String(200))  # the owner's id (UUID or external id)
    locale: Mapped[str | None] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(30), default="active")
    url: Mapped[str | None] = mapped_column(String(1000))
    title: Mapped[str | None] = mapped_column(String(500))
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SignalObservation(UUIDPk, Base):
    """An observed metric with its source: drama popularity, search volume, ratings. Never estimated."""
    __tablename__ = "signal_observations"
    __table_args__ = (Index("ix_signal_subject", "subject_type", "subject_id", "metric", "observed_at"),)

    subject_type: Mapped[str] = mapped_column(String(20))
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    metric: Mapped[str] = mapped_column(String(60))  # e.g. douban_wish, mdl_watchers, search_volume
    value: Mapped[float] = mapped_column(Float)
    locale: Mapped[str | None] = mapped_column(String(5))  # for search demand per language
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_url: Mapped[str | None] = mapped_column(String(1000))
    origin: Mapped[str] = mapped_column(String(40), default="manual")  # manual | csv | api:<client>
    observed_by: Mapped[str | None] = mapped_column(String(320))


class ClusterAnalyticsDaily(UUIDPk, Base):
    """Aggregates per cluster, day, locale and metric, reported by the Website/Drama (no PII) or computed here
    (translation spend). Revenue metrics carry their currency; sums are never mixed across currencies."""
    __tablename__ = "cluster_analytics_daily"
    __table_args__ = (UniqueConstraint("cluster_id", "day", "locale", "metric", "currency"),)

    cluster_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    locale: Mapped[str] = mapped_column(String(5), default="")  # "" = all languages
    metric: Mapped[str] = mapped_column(String(40))
    value: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="")
    source: Mapped[str] = mapped_column(String(40), default="website")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PremierePlan(UUIDPk, Base):
    __tablename__ = "premiere_plans"

    drama_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drama_adaptations.id", ondelete="CASCADE"), unique=True)
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id", ondelete="SET NULL"))
    premiere_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(30))  # see services.adaptation.premiere.STATUSES
    recommended_start: Mapped[date | None] = mapped_column(Date)
    plan: Mapped[dict] = mapped_column(JSONB, default=dict)
    history: Mapped[list] = mapped_column(JSONB, default=list)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Collection(UUIDPk, Timestamps, Base):
    """A curated set of works, e.g. "Chinese Drama Adaptations 2026". Members get a priority boost."""
    __tablename__ = "collections"

    slug: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    priority_boost: Mapped[float] = mapped_column(Float, default=0.0)  # added to the effective priority (points)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class CollectionItem(UUIDPk, Base):
    __tablename__ = "collection_items"
    __table_args__ = (UniqueConstraint("collection_id", "cluster_id"),)

    collection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("collections.id", ondelete="CASCADE"))
    cluster_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id", ondelete="CASCADE"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    added_by: Mapped[str | None] = mapped_column(String(320))


BATCH_KINDS = ("find_originals", "match_existing", "add_missing", "calculate_costs", "start_translations",
               "retry_failed", "refresh_links")
BATCH_STATUSES = ("queued", "running", "paused", "cancelled", "completed", "stopped_budget", "failed")


class BatchOperation(UUIDPk, Timestamps, Base):
    """A bulk action over many dramas/works, processed in small steps so it can be paused, resumed or
    cancelled, with a spending cap for paid steps. Per-item results are cached in `items`."""
    __tablename__ = "batch_operations"

    kind: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    scope: Mapped[dict] = mapped_column(JSONB, default=dict)  # e.g. {"collection": "...", "drama_ids": [...]}
    targets: Mapped[list] = mapped_column(JSONB, default=list)  # ids to process, in order
    cursor: Mapped[int] = mapped_column(default=0)
    items: Mapped[dict] = mapped_column(JSONB, default=dict)  # {id: {"status": .., "result": .., "error": ..}}
    max_cost: Mapped[float | None] = mapped_column(Float)  # USD; NULL only for free operations
    spent: Mapped[float] = mapped_column(Float, default=0.0)
    created_by: Mapped[str | None] = mapped_column(String(320))
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InboundEvent(Base):
    """Inbox for events from other Qivara modules (QIVARA_INTEGRATION_API.md): stored before processing,
    idempotent by event_id; the same id with a different payload is a conflict."""
    __tablename__ = "inbound_events"
    __table_args__ = (Index("ix_inbound_status", "status", "received_at"),)

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    source_system: Mapped[str] = mapped_column(String(20))
    event_type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSONB)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="accepted")  # accepted | processed | rejected
    error_code: Mapped[str | None] = mapped_column(String(60))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(default=0)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
