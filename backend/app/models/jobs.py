import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

JOB_STATUSES = (
    "queued", "running", "retry_scheduled", "succeeded", "failed", "dead_letter", "cancelled", "paused",
)
ACTIVE_STATUSES = ("queued", "running", "retry_scheduled", "paused")
QUEUES = ("default", "parsing", "analysis", "translation", "qa", "export", "tts", "notifications")


class Job(UUIDPk, Timestamps, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_dispatch", "status", "next_run_at"),
        Index("ix_jobs_novel", "novel_id"),
    )
    job_type: Mapped[str] = mapped_column(String(80), index=True)
    queue: Mapped[str] = mapped_column(String(30), default="default")
    # Uniqueness key: e.g. novel/chapter revision/locale/stage/config version. Prevents duplicate processing.
    idempotency_key: Mapped[str | None] = mapped_column(String(300), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    priority: Mapped[int] = mapped_column(Integer, default=100)  # lower runs first
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict | None] = mapped_column(JSONB)
    checkpoint: Mapped[dict | None] = mapped_column(JSONB)  # saved partial results so paid stages are not repeated
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    backoff_base_seconds: Mapped[int] = mapped_column(Integer, default=30)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(String(200))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    control_request: Mapped[str | None] = mapped_column(String(20))  # pause|cancel requested while running
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL"))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[str | None] = mapped_column(String(320))


class JobEvent(UUIDPk, Base):
    __tablename__ = "job_events"
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    level: Mapped[str] = mapped_column(String(10), default="info")
    event: Mapped[str] = mapped_column(String(60))
    message: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
