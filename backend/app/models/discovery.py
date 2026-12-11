"""Source Intelligence milestone D: discovery candidates, drama intelligence, translation observations, scores.

Metadata only. No chapter text, no competitor translations, no posters or video. Unknown values stay NULL
(unknown), never 0.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

REVIEW_STATUSES = ("new", "approved", "rejected", "hold")
MATCH_STATUSES = ("unverified", "probable", "confirmed", "disputed")
RELATIONSHIPS = ("confirmed_adaptation", "loose_inspiration", "original_screenplay", "unknown")
PREMIERE_STATUSES = ("unknown", "announced", "filming", "post_production", "scheduled", "airing", "aired", "cancelled")


class DiscoveryCandidate(UUIDPk, Timestamps, Base):
    __tablename__ = "discovery_candidates"
    __table_args__ = (UniqueConstraint("dedup_key"), Index("ix_discovery_score", "review_status", "score"))
    dedup_key: Mapped[str] = mapped_column(String(300))  # normalized title|author (publisher id when known)
    title_zh: Mapped[str] = mapped_column(String(500))
    author_zh: Mapped[str | None] = mapped_column(String(300))
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL"))
    publisher_id: Mapped[str | None] = mapped_column(String(200))  # the platform's own work id
    source_url: Mapped[str | None] = mapped_column(String(1000))
    publication_status: Mapped[str] = mapped_column(String(20), default="unknown")
    chapter_count: Mapped[int | None] = mapped_column(Integer)  # NULL = unknown
    genres: Mapped[list] = mapped_column(JSONB, default=list)
    popularity: Mapped[dict] = mapped_column(JSONB, default=dict)  # observed metrics only, e.g. {"favorites": 1200}
    completeness_evidence: Mapped[dict] = mapped_column(JSONB, default=dict)
    estimated_cost: Mapped[dict | None] = mapped_column(JSONB)  # {"amount": .., "currency": .., "basis": ..}
    evidence: Mapped[list] = mapped_column(JSONB, default=list)  # [{field, value, url, observed_at, origin}]
    conflicts: Mapped[list] = mapped_column(JSONB, default=list)  # conflicting observations kept for review
    origin: Mapped[str] = mapped_column(String(30), default="manual")  # manual | csv | discovery:<list name>
    review_status: Mapped[str] = mapped_column(String(20), default="new")
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    cover_url: Mapped[str | None] = mapped_column(String(1000))
    score: Mapped[float | None] = mapped_column(Float)
    score_coverage: Mapped[float | None] = mapped_column(Float)  # share of score weight backed by evidence
    score_breakdown: Mapped[dict] = mapped_column(JSONB, default=dict)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DramaAdaptation(UUIDPk, Timestamps, Base):
    __tablename__ = "drama_adaptations"
    __table_args__ = (UniqueConstraint("dedup_key"),)
    dedup_key: Mapped[str] = mapped_column(String(300))
    title_zh: Mapped[str | None] = mapped_column(String(500))
    title_ru: Mapped[str | None] = mapped_column(String(500))
    title_en: Mapped[str | None] = mapped_column(String(500))
    alt_titles: Mapped[list] = mapped_column(JSONB, default=list)
    premiere_date: Mapped[date | None] = mapped_column(Date)
    premiere_status: Mapped[str] = mapped_column(String(20), default="unknown")
    official_url: Mapped[str | None] = mapped_column(String(1000))
    publisher_url: Mapped[str | None] = mapped_column(String(1000))
    source_novel_title_zh: Mapped[str | None] = mapped_column(String(500))
    source_novel_author_zh: Mapped[str | None] = mapped_column(String(300))
    relationship: Mapped[str] = mapped_column(String(30), default="unknown")
    match_status: Mapped[str] = mapped_column(String(20), default="unverified")
    evidence: Mapped[list] = mapped_column(JSONB, default=list)  # [{kind, url, credits_novel, credits_author, ...}]
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="SET NULL"))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    alerts_sent: Mapped[list] = mapped_column(JSONB, default=list)  # e.g. ["2027-03-01:30"]
    # Adaptation-First (migration 0012). Qivara Drama owns the drama catalog: this row is only the reference
    # Factory needs for matching and prioritising (ids, titles, dates); posters etc. stay in Drama (snapshot = cache).
    kind: Mapped[str] = mapped_column(String(20), default="series", server_default="series")  # series|short|film|animation
    end_date: Mapped[date | None] = mapped_column(Date)
    external_ref: Mapped[str | None] = mapped_column(String(200), unique=True)  # Qivara Drama's drama_id
    snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # cached display fields from Drama
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("content_clusters.id", ondelete="SET NULL"))
    # source search: pending | searching | found | not_found_yet | original_screenplay | needs_review
    search_status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    search_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_search_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_search_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_results: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # cached per resolver
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # last run, step by step
    history: Mapped[list] = mapped_column(JSONB, default=list)  # field changes with dates
    notes: Mapped[str | None] = mapped_column(Text)


class TranslationObservation(UUIDPk, Base):
    """An existing RU/EN translation seen somewhere. Metadata only: competitors' text is never ingested."""

    __tablename__ = "translation_observations"
    __table_args__ = (Index("ix_translation_obs_candidate", "candidate_id", "language"),)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="CASCADE"))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    language: Mapped[str] = mapped_column(String(5))  # ru | en
    url: Mapped[str | None] = mapped_column(String(1000))  # NULL with found=none: searched, nothing found
    site: Mapped[str | None] = mapped_column(String(200))
    found: Mapped[str] = mapped_column(String(10), default="yes")  # yes | none
    observed_chapters: Mapped[int | None] = mapped_column(Integer)
    last_update_at: Mapped[date | None] = mapped_column(Date)
    completeness: Mapped[float | None] = mapped_column(Float)  # 0..1, NULL = unknown
    confidence: Mapped[str] = mapped_column(String(10), default="low")  # low | medium | high
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_by: Mapped[str | None] = mapped_column(String(320))
    notes: Mapped[str | None] = mapped_column(Text)


class DiscoveryScore(UUIDPk, Base):
    """Score history: each recomputation is kept with its weights and breakdown (why ranked)."""

    __tablename__ = "discovery_scores"
    __table_args__ = (Index("ix_discovery_scores_candidate", "candidate_id", "computed_at"),)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="CASCADE"))
    score: Mapped[float | None] = mapped_column(Float)
    coverage: Mapped[float] = mapped_column(Float)
    weights: Mapped[dict] = mapped_column(JSONB)
    breakdown: Mapped[dict] = mapped_column(JSONB)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
