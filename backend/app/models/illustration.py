"""Illustration Engine (Drama Stills First).

Qivara Drama owns the media library of adaptations (discovery, storage, rights metadata). Factory keeps only
a reference per asset (`media_refs`: Drama's media_asset_id, a snapshot of its metadata and Factory's own
analysis) so that text matching can run locally; it never re-downloads or re-analyses an asset that Drama
already has. Until Drama's library is connected, assets added in Factory (manual / official gallery) are kept
as `origin="interim"` and offered to Drama (`media.asset.contributed`). AI illustrations Factory generates are
`origin="generated"` and stored in Factory's media storage.

Discovery of an image never means permission to publish it: placement needs `rights.status == "cleared"` with
the intended use in `rights.allowed_uses`.
"""
import uuid
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

MEDIA_KINDS = ("poster", "character_portrait", "character_pair", "romantic_scene", "dialogue_scene",
               "emotional_scene", "action_scene", "wedding_scene", "family_scene", "palace_scene", "interior",
               "landscape", "location", "costume", "behind_the_scenes", "promotional", "unknown")
MEDIA_ORIGINS = ("drama", "interim", "generated")
LIFECYCLE = ("discovered", "analyzed", "matched", "approved", "published", "rejected")
RIGHTS_STATUSES = ("discovered", "cleared", "restricted", "denied")
ILLUSTRATION_MODES = ("text_only", "stills_only", "stills_first", "ai_illustrated", "premium")
FREQUENCIES = ("key_events", "every_chapter", "every_3", "every_5", "every_10", "custom")
SLOT_PURPOSES = ("scene", "character", "location", "banner")
SLOT_STATUSES = ("planned", "searching", "matched", "needs_generation", "generating", "pending_review",
                 "approved", "rejected", "published", "skipped")
MATCH_TYPES = ("exact_scene", "atmospheric")
SEARCH_STATUSES = ("queued", "sent", "completed", "failed", "not_configured")


class MediaRef(UUIDPk, Timestamps, Base):
    __tablename__ = "media_refs"
    __table_args__ = (Index("ix_media_refs_cluster", "cluster_id", "lifecycle"), Index("ix_media_refs_sha", "sha256"),
                      Index("ix_media_refs_drama", "drama_id"))
    media_asset_id: Mapped[str] = mapped_column(String(100), unique=True)  # Drama's id, or fx-<uuid> for ours
    origin: Mapped[str] = mapped_column(String(12), default="drama")
    drama_id: Mapped[str | None] = mapped_column(String(100))  # Drama's drama_id
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id",
                                                                                        ondelete="SET NULL"))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(30), default="unknown")
    caption: Mapped[str | None] = mapped_column(Text)
    characters: Mapped[list] = mapped_column(JSONB, default=list)  # [{character_zh, actor}] from Drama metadata
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    bytes: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))
    phash: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[dict] = mapped_column(JSONB, default=dict)  # adapter, page_url, original_url, discovered_at
    rights: Mapped[dict] = mapped_column(JSONB, default=dict)  # status, holder, allowed_uses, attribution, ..
    watermark: Mapped[bool | None] = mapped_column(Boolean)
    lifecycle: Mapped[str] = mapped_column(String(12), default="discovered")
    quality: Mapped[dict] = mapped_column(JSONB, default=dict)  # {ok, reasons[]}
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    analysis: Mapped[dict | None] = mapped_column(JSONB)
    analysis_version: Mapped[int] = mapped_column(Integer, default=0)
    analysis_source: Mapped[str | None] = mapped_column(String(20))  # factory|drama
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    analysis_cost: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    embedding: Mapped[list | None] = mapped_column(Vector())
    embedding_model: Mapped[str | None] = mapped_column(String(200))
    storage_key: Mapped[str | None] = mapped_column(String(300))  # interim/generated files only
    preview_url: Mapped[str | None] = mapped_column(String(1000))
    snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)  # last Drama payload
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    contributed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[dict | None] = mapped_column(JSONB)  # generated: model, prompt hash, cost, style version
    variants: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # webp/avif/mobile/desktop/thumb
    lqip: Mapped[str | None] = mapped_column(Text)  # tiny blurred placeholder (data URL)
    error: Mapped[str | None] = mapped_column(Text)


class VisualSearchRequest(UUIDPk, Timestamps, Base):
    """Drama Visual Discovery: a request to Drama's media library (or a Factory interim adapter)."""

    __tablename__ = "visual_search_requests"
    __table_args__ = (Index("ix_vsr_cluster", "cluster_id", "status"),)
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id",
                                                                                        ondelete="CASCADE"))
    drama_id: Mapped[str | None] = mapped_column(String(100))
    slot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(20), default="collection")  # collection|scene|character|location
    adapter: Mapped[str] = mapped_column(String(30), default="drama_library")
    queries: Mapped[list] = mapped_column(JSONB, default=list)
    characters: Mapped[list] = mapped_column(JSONB, default=list)
    scene_description: Mapped[str | None] = mapped_column(Text)
    target_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    found: Mapped[int] = mapped_column(Integer, default=0)
    new_assets: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    created_by: Mapped[str | None] = mapped_column(String(320))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class IllustrationProfile(Timestamps, Base):
    """Per-novel illustration settings, Visual Style Bible and spend."""

    __tablename__ = "illustration_profiles"
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"),
                                                primary_key=True)
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    mode: Mapped[str] = mapped_column(String(20), default="stills_first")
    frequency: Mapped[str] = mapped_column(String(20), default="key_events")
    custom_chapters: Mapped[list] = mapped_column(JSONB, default=list)  # sequences for frequency=custom
    max_per_chapter: Mapped[int] = mapped_column(Integer, default=2)
    key_chapter_max: Mapped[int] = mapped_column(Integer, default=4)
    target_collection_size: Mapped[int] = mapped_column(Integer, default=200)
    budget_usd: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=0)  # paid generation/analysis cap
    style_bible: Mapped[dict] = mapped_column(JSONB, default=dict)
    style_bible_version: Mapped[int] = mapped_column(Integer, default=0)
    generation_model_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # admin choice; else route
    planned_through_sequence: Mapped[int] = mapped_column(Integer, default=0)
    updated_by: Mapped[str | None] = mapped_column(String(320))


class CharacterVisual(Timestamps, Base):
    """Visual side of a Story Intelligence character (entities row): no second character registry."""

    __tablename__ = "character_visuals"
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"),
                                                 primary_key=True)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"),
                                                index=True)
    drama_character_zh: Mapped[str | None] = mapped_column(String(200))
    actor: Mapped[str | None] = mapped_column(String(200))
    actor_likeness_permitted: Mapped[bool] = mapped_column(Boolean, default=False)
    portrait_media_ids: Mapped[list] = mapped_column(JSONB, default=list)  # media_refs ids (cleared only shown)
    appearance: Mapped[list] = mapped_column(JSONB, default=list)  # [{zh, from_sequence}] from the text
    consistency_prompt: Mapped[str | None] = mapped_column(Text)  # for AI art; never names an actor
    reference_media_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # approved generated ref
    updated_by: Mapped[str | None] = mapped_column(String(320))


class IllustrationSlot(UUIDPk, Timestamps, Base):
    """A place in a chapter that deserves an image (from the Illustration Planner, on the original text)."""

    __tablename__ = "illustration_slots"
    __table_args__ = (Index("ix_slots_chapter", "chapter_id"), Index("ix_slots_novel_status", "novel_id", "status"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id",
                                                                                  ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[int] = mapped_column(Integer, default=0)
    after_block_id: Mapped[str] = mapped_column(String(64))  # stable segment id; never inside a paragraph
    scene_id: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(String(15), default="scene")
    importance: Mapped[float] = mapped_column(Float, default=0.0)
    key_event: Mapped[bool] = mapped_column(Boolean, default=False)
    event_zh: Mapped[str | None] = mapped_column(Text)
    scene: Mapped[dict] = mapped_column(JSONB, default=dict)  # characters, location, emotion, actions, ..
    character_ids: Mapped[list] = mapped_column(JSONB, default=list)
    spoiler_unlock_chapter: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="planned")
    media_ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("media_refs.id",
                                                                                          ondelete="SET NULL"))
    match_type: Mapped[str | None] = mapped_column(String(15))
    match_score: Mapped[float | None] = mapped_column(Float)
    match_breakdown: Mapped[dict] = mapped_column(JSONB, default=dict)
    candidates: Mapped[list] = mapped_column(JSONB, default=list)
    targeted_search_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    alt_en: Mapped[str | None] = mapped_column(Text)
    alt_ru: Mapped[str | None] = mapped_column(Text)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reject_reason: Mapped[str | None] = mapped_column(Text)
    manual: Mapped[bool] = mapped_column(Boolean, default=False)  # editor replaced the image
    error: Mapped[str | None] = mapped_column(Text)
