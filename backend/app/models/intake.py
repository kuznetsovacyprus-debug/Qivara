"""Source Intelligence: import runs, transactional outbox, consumer receipts, Story Intelligence intake."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

IMPORT_MODES = ("metadata_only", "test_10", "all", "monitoring")
IMPORT_STATUSES = ("pending", "running", "completed", "failed", "paused", "cancelled", "blocked_rights",
                   "blocked_access", "dry_run_done")


class ImportRun(UUIDPk, Timestamps, Base):
    __tablename__ = "import_runs"
    __table_args__ = (Index("ix_import_runs_novel", "novel_id"),)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL"))
    mode: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    chapter_limit: Mapped[int | None] = mapped_column(Integer)
    requested_by: Mapped[str | None] = mapped_column(String(320))
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    estimate: Mapped[dict] = mapped_column(JSONB, default=dict)
    counts: Mapped[dict] = mapped_column(JSONB, default=dict)
    selected_chapter_ids: Mapped[list] = mapped_column(JSONB, default=list)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboxEvent(Base):
    """Transactional outbox: written in the same transaction as the change it describes."""

    __tablename__ = "outbox_events"
    __table_args__ = (Index("ix_outbox_pending", "status", "next_attempt_at"),)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    aggregate_type: Mapped[str] = mapped_column(String(40))
    aggregate_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|delivered|dead
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class ConsumerReceipt(Base):
    """Idempotent consumption: one row per (consumer, event)."""

    __tablename__ = "consumer_receipts"
    consumer: Mapped[str] = mapped_column(String(80), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StoryIntake(UUIDPk, Base):
    """Validated original chapter revisions handed over to Story Intelligence (Phase 3 consumes this queue)."""

    __tablename__ = "story_intake"
    __table_args__ = (UniqueConstraint("chapter_id", "revision"), Index("ix_story_intake_novel", "novel_id", "status"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    sequence: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # ready|needs_review|blocked_rights|superseded|consumed
    reason: Mapped[str | None] = mapped_column(Text)
    changed_block_ids: Mapped[list] = mapped_column(JSONB, default=list)
    removed_block_ids: Mapped[list] = mapped_column(JSONB, default=list)
    translation_ready: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"ru": bool, "en": bool} per rights
    # set when the chapter moved in reading order: Story Intelligence re-checks spoiler boundaries
    spoiler_review_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
