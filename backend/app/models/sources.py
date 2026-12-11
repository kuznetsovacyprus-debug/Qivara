"""Phase 2: sources, adapters, novels, rights, chapters, revisions, health."""
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

SOURCE_STATUSES = ("active", "paused", "broken", "disabled")
ADAPTER_KINDS = ("declarative_html", "fixture", "file_import")
ADAPTER_STATUSES = ("draft", "validated", "active", "broken", "archived")
NOVEL_STATUSES = ("ongoing", "completed", "hiatus", "unknown")
CHAPTER_STATUSES = ("pending", "fetched", "missing", "incomplete", "error", "removed_at_source")


class Source(UUIDPk, Timestamps, Base):
    """A website (or file channel) that chapters can be collected from."""

    __tablename__ = "sources"
    name: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str] = mapped_column(String(255), unique=True)  # hostname allowlist entry
    extra_domains: Mapped[list] = mapped_column(JSONB, default=list)  # e.g. CDN hosts for covers / chapter pages
    base_url: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="paused")
    collection_allowed: Mapped[bool] = mapped_column(Boolean, default=False)  # explicit permission to collect
    permission_evidence: Mapped[str | None] = mapped_column(Text)
    respect_robots_txt: Mapped[bool] = mapped_column(Boolean, default=True)
    store_raw_html: Mapped[bool] = mapped_column(Boolean, default=True)
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, default=20)
    monitor_interval_minutes: Mapped[int] = mapped_column(Integer, default=360)
    monitor_jitter_minutes: Mapped[int] = mapped_column(Integer, default=30)
    request_headers: Mapped[dict] = mapped_column(JSONB, default=dict)  # non-secret headers e.g. Accept-Language
    active_adapter_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_adapters.id", ondelete="SET NULL", use_alter=True)
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    # --- Source Intelligence policy (migration 0003) ---
    source_kind: Mapped[str] = mapped_column(String(20), default="web", server_default="web")  # web|publisher_api|file|manual
    roles: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # text|metadata|drama_discovery|translation_discovery
    is_candidate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # listed, not reviewed
    allowed_paths: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # path prefixes; empty = any
    metadata_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    work_rights_required: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    terms_url: Mapped[str | None] = mapped_column(String(500))
    terms_reviewed_at: Mapped[date | None] = mapped_column(Date)
    contact: Mapped[str | None] = mapped_column(String(300))
    max_concurrency: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    health_status: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    circuit_opens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # consecutive openings


class SourceAdapter(UUIDPk, Timestamps, Base):
    """Versioned declarative parser configuration. Never executable code."""

    __tablename__ = "source_adapters"
    __table_args__ = (UniqueConstraint("source_id", "version"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30), default="declarative_html")
    config: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    origin: Mapped[str] = mapped_column(String(20), default="manual")  # manual | ai_suggested
    validation_report: Mapped[dict | None] = mapped_column(JSONB)
    structure_signature: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[str | None] = mapped_column(String(320))
    notes: Mapped[str | None] = mapped_column(Text)
    # version that was active before this one was activated (rollback target)
    previous_adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Novel(UUIDPk, Timestamps, Base):
    __tablename__ = "novels"
    __table_args__ = (UniqueConstraint("source_id", "source_url"),)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL"))
    source_url: Mapped[str | None] = mapped_column(String(1000))
    external_id: Mapped[str | None] = mapped_column(String(200))
    title_zh: Mapped[str | None] = mapped_column(String(500))
    author_zh: Mapped[str | None] = mapped_column(String(300))
    description_zh: Mapped[str | None] = mapped_column(Text)
    genres_zh: Mapped[list] = mapped_column(JSONB, default=list)
    tags_zh: Mapped[list] = mapped_column(JSONB, default=list)
    cover_url: Mapped[str | None] = mapped_column(String(1000))
    cover_sha256: Mapped[str | None] = mapped_column(String(64))
    publication_status: Mapped[str] = mapped_column(String(20), default="unknown")
    import_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|importing|ready|error
    monitoring_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    check_failures: Mapped[int] = mapped_column(Integer, default=0)
    chapter_count: Mapped[int] = mapped_column(Integer, default=0)
    metadata_revision: Mapped[int] = mapped_column(Integer, default=0)
    metadata_history: Mapped[list] = mapped_column(JSONB, default=list)
    added_by: Mapped[str | None] = mapped_column(String(320))
    notes: Mapped[str | None] = mapped_column(Text)
    aliases_zh: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    provenance: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class RightsRecord(UUIDPk, Timestamps, Base):
    """License for a work. A new version row is created for every change (incl. revocation)."""

    __tablename__ = "rights"
    __table_args__ = (UniqueConstraint("rights_id", "version"), Index("ix_rights_novel", "novel_id"))
    rights_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), default=uuid.uuid4)  # stable across versions
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|revoked|expired
    author: Mapped[str | None] = mapped_column(String(300))
    rights_holder: Mapped[str | None] = mapped_column(String(300))
    evidence_ref: Mapped[str | None] = mapped_column(Text)
    locales: Mapped[list] = mapped_column(JSONB, default=list)  # ["ru","en"]
    territories: Mapped[list] = mapped_column(JSONB, default=list)  # ISO codes or ["WORLD"]
    formats: Mapped[list] = mapped_column(JSONB, default=list)  # web|epub|audio|pdf|marketing
    commercial_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    translation_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    text_ingestion_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    media_allowed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    changed_by: Mapped[str | None] = mapped_column(String(320))
    expiry_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SourceChapter(UUIDPk, Timestamps, Base):
    __tablename__ = "source_chapters"
    __table_args__ = (
        UniqueConstraint("novel_id", "source_url"),
        Index("ix_source_chapters_novel_seq", "novel_id", "sequence"),
    )
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)  # reading order (1-based) as listed by source
    chapter_number: Mapped[int | None] = mapped_column(Integer)  # number parsed from title, if any
    external_id: Mapped[str | None] = mapped_column(String(200))
    source_url: Mapped[str] = mapped_column(String(1000))
    title_zh: Mapped[str | None] = mapped_column(String(500))
    volume_title_zh: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    current_revision: Mapped[int] = mapped_column(Integer, default=0)
    checksum: Mapped[str | None] = mapped_column(String(64))
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetch_attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    anomalies: Mapped[list] = mapped_column(JSONB, default=list)
    is_paid_or_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    order_key: Mapped[str | None] = mapped_column(String(40))  # sortable; supports prologue/extras
    validation_state: Mapped[str] = mapped_column(String(20), default="unvalidated", server_default="unvalidated")


class SourceRevision(UUIDPk, Base):
    """Immutable copy of a chapter's original text. Changes create a new revision."""

    __tablename__ = "source_revisions"
    __table_args__ = (UniqueConstraint("chapter_id", "revision"),)
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    title_zh: Mapped[str | None] = mapped_column(String(500))
    content_text: Mapped[str] = mapped_column(Text)
    paragraphs: Mapped[list] = mapped_column(JSONB, default=list)
    checksum: Mapped[str] = mapped_column(String(64))
    char_count: Mapped[int] = mapped_column(Integer)
    raw_html_gz: Mapped[bytes | None] = mapped_column(LargeBinary)  # only when source permits snapshots
    source_urls: Mapped[list] = mapped_column(JSONB, default=list)  # all pages of a multi-page chapter
    adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    adapter_version: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(30), default="initial")  # initial|source_modified|manual_import
    diff_summary: Mapped[dict | None] = mapped_column(JSONB)
    raw_sha256: Mapped[str | None] = mapped_column(String(64))
    blocks: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # [{block_id, sha256}] by paragraph
    changed_block_ids: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    removed_block_ids: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class SourceHealthCheck(UUIDPk, Base):
    __tablename__ = "source_health_checks"
    __table_args__ = (Index("ix_health_source_time", "source_id", "checked_at"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean)
    kind: Mapped[str] = mapped_column(String(30))  # fetch|structure|monitor|test
    http_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    url: Mapped[str | None] = mapped_column(String(1000))
    error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class ParserReport(UUIDPk, Base):
    """Parser error report: structure changes, empty selectors, blocked access, anomalies."""

    __tablename__ = "parser_reports"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    severity: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(1000))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    resolved_by: Mapped[str | None] = mapped_column(String(320))


class FetchValidator(UUIDPk, Base):
    """HTTP cache validators per fetched URL, for conditional re-checks (ETag / Last-Modified)."""

    __tablename__ = "fetch_validators"
    __table_args__ = (UniqueConstraint("source_id", "url_sha256"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    url_sha256: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(String(1000))
    etag: Mapped[str | None] = mapped_column(String(300))
    last_modified: Mapped[str | None] = mapped_column(String(100))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    adapter_version: Mapped[int | None] = mapped_column(Integer)  # validators are only reused by the same rules
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    not_modified_count: Mapped[int] = mapped_column(Integer, default=0)


class AdapterTest(UUIDPk, Base):
    """Every adapter test run: manual test, periodic health check, healing candidate, post-activation check."""

    __tablename__ = "adapter_tests"
    __table_args__ = (Index("ix_adapter_tests_adapter", "adapter_id", "created_at"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True),
                                                         ForeignKey("source_adapters.id", ondelete="CASCADE"))
    heal_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(30))  # manual | health | heal_candidate | post_activation
    ok: Mapped[bool] = mapped_column(Boolean)
    classification: Mapped[str] = mapped_column(String(20))  # ok | drift | access | transient | error
    novel_url: Mapped[str | None] = mapped_column(String(1000))
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    regression: Mapped[dict] = mapped_column(JSONB, default=dict)
    errors: Mapped[list] = mapped_column(JSONB, default=list)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdapterHeal(UUIDPk, Timestamps, Base):
    """One self-healing attempt after selector drift: samples, candidates, outcome, rollback."""

    __tablename__ = "adapter_heals"
    __table_args__ = (Index("ix_adapter_heals_source", "source_id", "created_at"),)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE"))
    failed_adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    new_adapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # running | awaiting_review | auto_activated | confirmed | rolled_back | failed | superseded
    status: Mapped[str] = mapped_column(String(20), default="running")
    reason: Mapped[str | None] = mapped_column(Text)
    novel_url: Mapped[str | None] = mapped_column(String(1000))
    samples: Mapped[dict | None] = mapped_column(JSONB)  # sanitized DOM skeletons only (no scripts, truncated)
    samples_expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    candidates: Mapped[list] = mapped_column(JSONB, default=list)
    baseline: Mapped[dict] = mapped_column(JSONB, default=dict)
    ai_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
