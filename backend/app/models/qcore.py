"""Qivara Core: registries shared by Factory (novels) and Drama (adaptations).

One row per original literary work (`works.id` is the permanent canonical_work_id). Factory's `novels` and
`discovery_candidates` and Drama's `dramas` keep their own tables and ids; Core links to them instead of copying
them. RU and EN translations are localizations of the same work, never separate works.

Statuses that must never be conflated are separate columns: discovery, matching, translation rights and
publication permission. A confirmed adaptation link says nothing about rights.
Unknown stays NULL / "unknown", never 0.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

WORK_TYPES = ("novel", "web_novel", "manhua", "other")
DISCOVERY_STATUSES = ("discovered", "candidate", "in_factory", "rejected")
PERMISSION_STATUSES = ("unknown", "pending", "granted", "denied")
LOCALIZATION_STATUSES = ("none", "planned", "in_progress", "completed", "published")
TITLE_KINDS = ("original", "zh_hans", "zh_hant", "pinyin", "en", "ru", "alias")
ENTITY_TYPES = ("work", "drama", "author")
ADAPTATION_TYPES = ("drama", "short_drama", "film", "animation", "other")
LINK_STATUSES = ("candidate", "pending", "confirmed", "rejected", "conflict")
RELEASE_STATUSES = ("unknown", "announced", "filming", "post_production", "scheduled", "airing", "aired", "cancelled")
IMPORT_CANDIDATE_STATUSES = ("new", "tracking", "imported", "rejected")


class Author(UUIDPk, Timestamps, Base):
    __tablename__ = "core_authors"
    __table_args__ = (UniqueConstraint("name_norm"),)
    name_original: Mapped[str] = mapped_column(String(300))
    name_norm: Mapped[str] = mapped_column(String(300))  # simplified, casefolded, punctuation-free
    name_pinyin: Mapped[str | None] = mapped_column(String(300))
    name_en: Mapped[str | None] = mapped_column(String(300))
    name_ru: Mapped[str | None] = mapped_column(String(300))
    aliases: Mapped[list] = mapped_column(JSONB, default=list)  # pen names as written
    aliases_norm: Mapped[list] = mapped_column(JSONB, default=list)
    metadata_sources: Mapped[list] = mapped_column(JSONB, default=list)


class Work(UUIDPk, Timestamps, Base):
    """`id` is the canonical_work_id."""

    __tablename__ = "core_works"
    __table_args__ = (UniqueConstraint("novel_id"), UniqueConstraint("candidate_id"),
                      Index("ix_core_works_priority", "priority_score"))
    work_type: Mapped[str] = mapped_column(String(20), default="novel")
    title_original: Mapped[str | None] = mapped_column(String(500))
    title_zh_hans: Mapped[str | None] = mapped_column(String(500))
    title_zh_hant: Mapped[str | None] = mapped_column(String(500))
    title_pinyin: Mapped[str | None] = mapped_column(String(800))
    title_en: Mapped[str | None] = mapped_column(String(500))
    title_ru: Mapped[str | None] = mapped_column(String(500))
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("core_authors.id", ondelete="SET NULL"))
    original_url: Mapped[str | None] = mapped_column(String(1000))
    origin_platform: Mapped[str | None] = mapped_column(String(100))  # jjwxc | qidian | ... as observed
    description: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"zh": .., "en": .., "ru": ..}
    genres: Mapped[list] = mapped_column(JSONB, default=list)
    character_names: Mapped[list] = mapped_column(JSONB, default=list)
    cover_url: Mapped[str | None] = mapped_column(String(1000))
    metadata_sources: Mapped[list] = mapped_column(JSONB, default=list)  # [{source, url, fields, observed_at}]
    conflicts: Mapped[list] = mapped_column(JSONB, default=list)  # [{field, existing, observed, source, at}]
    # Factory objects this work stands for (each at most once)
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="SET NULL"))
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # duplicate resolved into
    # independent statuses (spec §14)
    discovery_status: Mapped[str] = mapped_column(String(20), default="discovered")
    match_status: Mapped[str] = mapped_column(String(20), default="none")  # none | candidate | confirmed
    translation_rights_status: Mapped[str] = mapped_column(String(20), default="unknown")
    publication_permission_status: Mapped[str] = mapped_column(String(20), default="unknown")
    priority_score: Mapped[float | None] = mapped_column(Float)  # Translation Priority Score 0..100
    priority_breakdown: Mapped[dict] = mapped_column(JSONB, default=dict)
    priority_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)


class WorkLocalization(UUIDPk, Timestamps, Base):
    """RU / EN edition of one work: both point to the same canonical_work_id."""

    __tablename__ = "core_work_localizations"
    __table_args__ = (UniqueConstraint("work_id", "locale"),)
    work_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("core_works.id", ondelete="CASCADE"))
    locale: Mapped[str] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(20), default="none")
    chapters_total: Mapped[int | None] = mapped_column(Integer)
    chapters_done: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    public_url: Mapped[str | None] = mapped_column(String(1000))  # set only when published: no dead links
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RegistryTitle(UUIDPk, Base):
    """Title Registry: every known title of a work, drama or author with its normalized match key."""

    __tablename__ = "core_titles"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", "kind", "norm_key"),
                      Index("ix_core_titles_norm", "norm_key", "entity_type"))
    entity_type: Mapped[str] = mapped_column(String(10))
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(800))
    norm_key: Mapped[str] = mapped_column(String(800))
    source: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExternalId(UUIDPk, Base):
    """External ID Registry: one owner per (entity type, namespace, value)."""

    __tablename__ = "core_external_ids"
    __table_args__ = (UniqueConstraint("entity_type", "namespace", "value"),
                      Index("ix_core_external_ids_entity", "entity_type", "entity_id"))
    entity_type: Mapped[str] = mapped_column(String(10))
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    namespace: Mapped[str] = mapped_column(String(40))  # tmdb | wikidata | douban | baike | mdl | novelupdates ...
    value: Mapped[str] = mapped_column(String(300))
    url: Mapped[str | None] = mapped_column(String(1000))
    source: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdaptationLink(UUIDPk, Timestamps, Base):
    """Adaptation Registry: work ↔ screen adaptation. The adaptation is a Drama catalog entry (drama_id) or,
    while it is only announced, Factory's Drama Intelligence record (drama_adaptation_id)."""

    __tablename__ = "core_adaptation_links"
    __table_args__ = (UniqueConstraint("work_id", "drama_id"), UniqueConstraint("work_id", "drama_adaptation_id"),
                      Index("ix_core_links_status", "status", "confidence"))
    work_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("core_works.id", ondelete="CASCADE"))
    drama_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    drama_adaptation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drama_adaptations.id", ondelete="CASCADE"))
    adaptation_type: Mapped[str] = mapped_column(String(20), default="drama")
    status: Mapped[str] = mapped_column(String(20), default="candidate")
    confidence: Mapped[float | None] = mapped_column(Float)  # 0..1
    method: Mapped[str] = mapped_column(String(30), default="registry")  # registry|external_id|source|ai|manual
    signals: Mapped[dict] = mapped_column(JSONB, default=dict)  # per-signal scores (why)
    evidence: Mapped[list] = mapped_column(JSONB, default=list)  # [{kind, source, url, quote, observed_at}]
    sources: Mapped[list] = mapped_column(JSONB, default=list)  # adapter names / urls consulted
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history: Mapped[list] = mapped_column(JSONB, default=list)  # [{at, by, from, to, confidence, note}]
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_status: Mapped[str] = mapped_column(String(20), default="unknown")
    premiere_date: Mapped[date | None] = mapped_column(Date)


class DramaImportCandidate(UUIDPk, Timestamps, Base):
    """Missing Dramas: an adaptation of a known work that the Drama catalog does not have yet."""

    __tablename__ = "core_drama_import_candidates"
    __table_args__ = (UniqueConstraint("dedup_key"),)
    dedup_key: Mapped[str] = mapped_column(String(300))
    work_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("core_works.id", ondelete="CASCADE"))
    title_zh: Mapped[str | None] = mapped_column(String(500))
    title_en: Mapped[str | None] = mapped_column(String(500))
    title_ru: Mapped[str | None] = mapped_column(String(500))
    adaptation_type: Mapped[str] = mapped_column(String(20), default="drama")
    year: Mapped[int | None] = mapped_column(Integer)
    tmdb_id: Mapped[int | None] = mapped_column(Integer)
    external_ids: Mapped[dict] = mapped_column(JSONB, default=dict)
    release_status: Mapped[str] = mapped_column(String(20), default="unknown")
    premiere_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="new")
    drama_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="SET NULL"))
    evidence: Mapped[list] = mapped_column(JSONB, default=list)
    origin: Mapped[str] = mapped_column(String(60), default="matching")


class DramaDemandDaily(UUIDPk, Base):
    """Demand signals from the Drama site, aggregated per day (no personal data)."""

    __tablename__ = "core_drama_demand_daily"
    __table_args__ = (UniqueConstraint("drama_id", "day"),)
    drama_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    card_views: Mapped[int] = mapped_column(Integer, default=0)
    searches: Mapped[int] = mapped_column(Integer, default=0)
    favorites: Mapped[int] = mapped_column(Integer, default=0)
    novel_clicks: Mapped[int] = mapped_column(Integer, default=0)
    external_popularity: Mapped[float | None] = mapped_column(Float)  # e.g. TMDB popularity, NULL = unknown


class MetadataCache(UUIDPk, Base):
    """Answers of metadata adapters, so the same question is not asked (or paid for) twice."""

    __tablename__ = "core_metadata_cache"
    __table_args__ = (UniqueConstraint("adapter", "query_key"),)
    adapter: Mapped[str] = mapped_column(String(40))
    query_key: Mapped[str] = mapped_column(String(64))  # sha256 of the normalized query
    query: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20))  # ok | empty | error
    result: Mapped[list] = mapped_column(JSONB, default=list)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MatchingUsage(UUIDPk, Base):
    """Cost control counters per UTC day: search queries, AI calls, cost, errors, confirmations."""

    __tablename__ = "core_matching_usage"
    __table_args__ = (UniqueConstraint("day", "metric", "adapter"),)
    day: Mapped[date] = mapped_column(Date)
    metric: Mapped[str] = mapped_column(String(30))
    adapter: Mapped[str] = mapped_column(String(40), default="-")
    count: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)


class WorkSubscription(UUIDPk, Base):
    """"Coming Soon" notification request for one localization of a work."""

    __tablename__ = "core_work_subscriptions"
    __table_args__ = (UniqueConstraint("work_id", "locale", "contact"),)
    work_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("core_works.id", ondelete="CASCADE"))
    locale: Mapped[str] = mapped_column(String(5))
    contact: Mapped[str] = mapped_column(String(320))  # email or site user id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
