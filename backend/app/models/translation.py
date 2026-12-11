"""Phase 4: RU/EN translation pipeline (FACTORY_SPEC §6, §5 Character Identity Lock, §11.1 block alignment).

Each language is independent. A chapter has one `ChapterTranslation` row per locale with its pipeline status.
Every machine or human output is a new immutable `TranslationRevision` whose text lives block by block in
`paragraph_alignments` (one row per source block_id; ids never change and none may be missing). A revision
records exactly what it was made from: source revision, memory snapshot, glossary and knowledge versions,
prompt version, model and cost.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

TRANSLATION_STATUSES = ("source_pending", "parsed", "analyzed", "translating", "editing", "qa", "approved",
                        "exported", "failed", "review_required", "paused")
STAGES = ("draft", "edit", "manual")


class ChapterTranslation(UUIDPk, Timestamps, Base):
    __tablename__ = "chapter_translations"
    __table_args__ = (UniqueConstraint("chapter_id", "locale"), Index("ix_chapter_translations_novel", "novel_id", "locale", "status"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)
    locale: Mapped[str] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(20), default="source_pending")
    source_revision: Mapped[int] = mapped_column(Integer, default=0)  # the source revision the current text is for
    current_revision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(Text)
    blockers: Mapped[list] = mapped_column(JSONB, default=list)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranslationRevision(UUIDPk, Base):
    __tablename__ = "translation_revisions"
    __table_args__ = (Index("ix_translation_revisions_chapter", "chapter_id", "locale", "version"),)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    locale: Mapped[str] = mapped_column(String(5))
    version: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(10))  # draft | edit | manual
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(15), default="valid")  # valid | invalid | stale
    source_revision: Mapped[int] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(500))
    memory_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    glossary_version: Mapped[int] = mapped_column(Integer, default=0)
    knowledge_revision: Mapped[int] = mapped_column(Integer, default=0)
    names: Mapped[dict] = mapped_column(JSONB, default=dict)  # entity_id -> locked name used
    config_key: Mapped[str | None] = mapped_column(String(200))  # idempotency: chapter rev / locale / stage / config
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(200))
    provider: Mapped[str | None] = mapped_column(String(100))
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    findings: Mapped[list] = mapped_column(JSONB, default=list)  # validation findings [{block_id, code, ..}]
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ParagraphAlignment(UUIDPk, Base):
    """One translated source block. Several paragraphs per block are allowed; a missing block is not."""

    __tablename__ = "paragraph_alignments"
    __table_args__ = (UniqueConstraint("revision_id", "block_id"),)
    revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("translation_revisions.id", ondelete="CASCADE"))
    block_id: Mapped[str] = mapped_column(String(64))
    block_order: Mapped[int] = mapped_column(Integer)
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(10), default="model")  # model | repair | manual | carried
