"""Qivara Digital Collector's Edition (Immersive Reading Standard).

One edition per work (content cluster), shared by EN and RU. It is assembled from what Factory already has:
Story Intelligence (characters, facts, places), translations, the Illustration Engine (approved images,
Style Bible) and the work's rights. New here: the per-book design system, edition assets (cover, banners),
chapter presentation packages, quote cards, the manifest and readiness scores.
"""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

EDITION_STATES = ("translation_in_progress", "editorial_review", "published", "visual_enhancement_in_progress",
                  "illustrated_edition", "collector_complete")
ASSET_ROLES = ("cover", "banner", "chapter_banner")
QUOTE_CATEGORIES = ("romantic", "philosophical", "dramatic", "humorous", "character", "iconic")
QUOTE_LAYOUTS = ("horizontal", "square", "9:16", "4:5")


class DesignTemplate(Timestamps, Base):
    """Publishing template (Imperial Romance, Wuxia, ...): a starting point, adapted per book."""

    __tablename__ = "design_templates"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    genre_tags: Mapped[list] = mapped_column(JSONB, default=list)
    base: Mapped[dict] = mapped_column(JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    origin: Mapped[str] = mapped_column(String(10), default="builtin")  # builtin|custom
    updated_by: Mapped[str | None] = mapped_column(String(320))


class BookDesignSystem(UUIDPk, Timestamps, Base):
    __tablename__ = "book_design_systems"
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"),
                                                unique=True)
    template_key: Mapped[str] = mapped_column(String(60))
    version: Mapped[int] = mapped_column(Integer, default=1)
    design: Mapped[dict] = mapped_column(JSONB, default=dict)
    readability: Mapped[dict] = mapped_column(JSONB, default=dict)  # contrast checks per theme
    status: Mapped[str] = mapped_column(String(10), default="draft")  # draft|approved
    origin: Mapped[str] = mapped_column(String(20), default="template")  # template|ai_adapted|editor
    approved_by: Mapped[str | None] = mapped_column(String(320))
    updated_by: Mapped[str | None] = mapped_column(String(320))


class Edition(UUIDPk, Timestamps, Base):
    __tablename__ = "editions"
    cluster_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("content_clusters.id",
                                                                                 ondelete="CASCADE"), unique=True)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    edition_version: Mapped[int] = mapped_column(Integer, default=0)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    manifest: Mapped[dict] = mapped_column(JSONB, default=dict)
    state: Mapped[str] = mapped_column(String(40), default="translation_in_progress")
    state_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    readiness: Mapped[dict] = mapped_column(JSONB, default=dict)
    readiness_score: Mapped[float | None] = mapped_column(Float)
    editorial_quality_score: Mapped[float | None] = mapped_column(Float)
    visual_quality_score: Mapped[float | None] = mapped_column(Float)
    rights_status: Mapped[str] = mapped_column(String(20), default="unknown")  # cleared|blocked|unknown
    production_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    publication_status: Mapped[str] = mapped_column(String(20), default="unpublished")
    reading_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    pilot: Mapped[bool] = mapped_column(Boolean, default=False)
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str | None] = mapped_column(String(320))


class EditionAsset(UUIDPk, Timestamps, Base):
    __tablename__ = "edition_assets"
    __table_args__ = (Index("ix_edition_assets", "edition_id", "role"),)
    edition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("editions.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(20))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    media_ref_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("media_refs.id", ondelete="CASCADE"))
    crops: Mapped[dict] = mapped_column(JSONB, default=dict)  # {mobile: [x,y,w,h], desktop: [...]} in source pixels
    status: Mapped[str] = mapped_column(String(10), default="proposed")  # proposed|approved|rejected
    alt_en: Mapped[str | None] = mapped_column(Text)
    alt_ru: Mapped[str | None] = mapped_column(Text)
    approved_by: Mapped[str | None] = mapped_column(String(320))


class ChapterPresentation(Timestamps, Base):
    __tablename__ = "chapter_presentations"
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id",
                                                                                 ondelete="CASCADE"), primary_key=True)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"),
                                                index=True)
    source_revision: Mapped[int] = mapped_column(Integer, default=0)
    separators: Mapped[list] = mapped_column(JSONB, default=list)  # [{after_block_id, kind: scene|time|place}]
    package: Mapped[dict] = mapped_column(JSONB, default=dict)
    package_sha256: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=0)
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuoteCard(UUIDPk, Timestamps, Base):
    __tablename__ = "quote_cards"
    __table_args__ = (UniqueConstraint("chapter_id", "block_id"), Index("ix_quotes_novel", "novel_id", "status"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id",
                                                                                 ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)
    block_id: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(20), default="iconic")
    speaker_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(Text)
    text_en: Mapped[str | None] = mapped_column(Text)
    text_ru: Mapped[str | None] = mapped_column(Text)
    background_media_ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    spoiler_unlock_chapter: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="proposed")  # proposed|approved|rejected
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
