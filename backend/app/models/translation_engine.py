"""Translation Engine (stage 2): Model Capability Registry and reproducible translation jobs.

Universal, not tied to novels: a job translates ordered source segments (ids kept) into one target language with
one adapter (GENERAL_LLM or MACHINE_TRANSLATION). Domain-specific inputs (for LITERARY: the work's memory,
approved terminology, Character Identity Lock) arrive through a domain profile and are snapshotted on the job.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

# Characteristics of a concrete model on a concrete endpoint (one ai_models row = one model at one provider).
CAPABILITY_KEYS = (
    "source_languages", "target_languages", "context_window", "max_output_tokens", "terminology", "glossary",
    "context", "formatting_preservation", "system_prompt", "structured_output", "batch", "streaming", "reasoning",
    "embedding", "deployment_type", "license", "commercial_use", "data_retention", "sampling_params",
)
# confirmed: checked by us on this endpoint (provider API, our own test). declared: stated by the model author or
# the provider's documentation. unverified: assumed, to be checked.
CAPABILITY_STATUSES = ("confirmed", "declared", "unverified")
JOB_STATUSES = ("pending", "running", "held", "completed", "review_required", "failed", "cancelled")
CHUNK_STATUSES = ("pending", "done", "failed")


class AIModelCapability(UUIDPk, Timestamps, Base):
    __tablename__ = "ai_model_capabilities"
    __table_args__ = (UniqueConstraint("model_id", "key"),)
    model_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(40))
    value: Mapped[dict] = mapped_column(JSONB)  # {"v": <value>} so any JSON type fits
    status: Mapped[str] = mapped_column(String(12))
    source: Mapped[str | None] = mapped_column(String(500))
    checked_on: Mapped[str | None] = mapped_column(String(10))  # ISO date of the last check
    note: Mapped[str | None] = mapped_column(Text)
    set_by: Mapped[str | None] = mapped_column(String(320))


class TranslationJob(UUIDPk, Timestamps, Base):
    """One translation of one source document into one language. Its config is frozen at creation, so the same
    job can be re-run and compared (Translation Lab). Outputs are machine output only: literary editing is a
    separate, later revision."""

    __tablename__ = "translation_jobs"
    __table_args__ = (Index("ix_translation_jobs_ref", "ref_type", "ref_id"),
                      # one engine job per Lab work unit: a second worker cannot create (and pay for) another (A4)
                      Index("uq_translation_jobs_lab_unit", "ref_id", unique=True,
                            postgresql_where=text("ref_type = 'lab'")))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    domain: Mapped[str] = mapped_column(String(20), default="literary")
    source_lang: Mapped[str] = mapped_column(String(10), default="zh")
    target_lang: Mapped[str] = mapped_column(String(10))
    ref_type: Mapped[str | None] = mapped_column(String(30))  # e.g. chapter | lab_sample | text
    ref_id: Mapped[str | None] = mapped_column(String(80))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_revision: Mapped[int | None] = mapped_column(Integer)
    source_sha256: Mapped[str] = mapped_column(String(64))
    segments: Mapped[list] = mapped_column(JSONB)  # [{id, kind, text}] in order: the exact source translated
    # frozen configuration: adapter, models (id, name, provider, endpoint, type), template set + version, mode policy,
    # params sent and dropped, chunking budget, domain profile version, terminology / context snapshot hashes
    config: Mapped[dict] = mapped_column(JSONB)
    config_sha256: Mapped[str] = mapped_column(String(64))
    terminology: Mapped[list] = mapped_column(JSONB, default=list)  # [{source, target, kind, entity_id}] snapshot
    context: Mapped[dict] = mapped_column(JSONB, default=dict)  # background snapshot (domain profile output)
    purpose: Mapped[str] = mapped_column(String(20), default="test")  # production | benchmark | test
    output: Mapped[dict] = mapped_column(JSONB, default=dict)  # segment id -> machine translation (assembled)
    findings: Mapped[list] = mapped_column(JSONB, default=list)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    translation_revision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # draft made from it
    # Character Identity Lock snapshot (mentions: block_id, surface, name): checked on whole segments after assembly
    identity_lock: Mapped[list] = mapped_column(JSONB, default=list)
    # single runner: a worker claims the job for a while; a second delivery of the same job finds it claimed
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # explicit approval of a paid job (A3): {by, at, max_budget, config_sha256, via, revoked_at}
    approval: Mapped[dict | None] = mapped_column(JSONB)


class TranslationChunk(UUIDPk, Base):
    """Checkpoint unit: a run resumes at the first chunk that is not done. Keeps the exact request and answer."""

    __tablename__ = "translation_chunks"
    __table_args__ = (UniqueConstraint("job_id", "seq"),)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("translation_jobs.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    segment_ids: Mapped[list] = mapped_column(JSONB)  # ids of the (sub)segments in this chunk, in order
    status: Mapped[str] = mapped_column(String(10), default="pending")
    mode: Mapped[str | None] = mapped_column(String(30))  # template mode used (terminology, context, ...)
    est_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    est_output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[list] = mapped_column(JSONB, default=list)  # every try: model, ledger id, tokens, stop, error
    result: Mapped[dict] = mapped_column(JSONB, default=dict)  # segment id -> text
    findings: Mapped[list] = mapped_column(JSONB, default=list)
    model_name: Mapped[str | None] = mapped_column(String(200))
    provider_name: Mapped[str | None] = mapped_column(String(100))
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranslationCall(UUIDPk, Base):
    """Call journal: every answer received from a provider is written here at once, in its own transaction, before
    the chunk checkpoint. A worker that dies after the answer but before the checkpoint replays the answer from here
    on resume instead of sending (and paying for) the same request again. call_key = job + model + exact request +
    retry ordinal, so a deliberate fresh retry is a different key."""

    __tablename__ = "translation_calls"
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("translation_jobs.id", ondelete="CASCADE"))
    chunk_seq: Mapped[int] = mapped_column(Integer)
    call_key: Mapped[str] = mapped_column(String(64), unique=True)
    model_name: Mapped[str] = mapped_column(String(200))
    request_sha256: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    is_mock: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
