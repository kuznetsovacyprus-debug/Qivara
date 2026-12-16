"""Translation Lab (stage 3): versioned datasets, rubrics and experiments built on the Translation Engine.

Isolation: the Lab reads chapters, glossary and Story Intelligence and calls models through the Translation Engine
and the AI Router (purpose "benchmark": budgets, ledger, kill switch). It never writes production translations,
routes or profiles. Owner approvals of Lab results are records for the future Economy / Balanced / Premium
profiles; nothing is promoted automatically.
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

GENRES = ("xianxia", "xuanhuan", "wuxia", "historical_romance", "modern_romance", "urban_fantasy", "system")
TEXT_TYPES = ("narrative", "dialogue", "description", "idioms", "ensemble", "injection")  # ensemble: many characters
# and terms; injection: a source text carrying instructions aimed at the model (audit A8-inj)
# the four main configurations compared by the Lab
CONFIG_KINDS = ("general_llm", "machine_translation", "mt_llm_edit", "llm_llm_edit")
EXPERIMENT_STATUSES = ("draft", "approved", "running", "held", "completed", "cancelled")
PHASE_STATUSES = ("draft", "approved", "closed")
CALL_STATUSES = ("sending", "ok", "failed", "unknown", "released")
APPROVAL_STATUSES = ("active", "superseded", "revoked")
PROFILE_TIERS = ("economy", "balanced", "premium")


class LabDataset(UUIDPk, Timestamps, Base):
    """A frozen, versioned set of Chinese samples. A change makes a new version; results keep pointing to theirs."""

    __tablename__ = "lab_datasets"
    __table_args__ = (UniqueConstraint("key", "version"),)
    key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(20))  # reference | upload | catalog
    # [{key, title, genre, text_type, segments: [{id, text}], han, terms: [{source, target_ru, target_en}],
    #   identity_lock: [{block_id, surface, name_ru, name_en}], chapter_id, source_revision, notes}]
    samples: Mapped[list] = mapped_column(JSONB, default=list)
    sha256: Mapped[str] = mapped_column(String(64))
    han: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))


class LabRubric(UUIDPk, Base):
    """Versioned evaluation method: criteria weights, critical error types and the AI judge prompt."""

    __tablename__ = "lab_rubrics"
    version: Mapped[str] = mapped_column(String(40), unique=True)
    weights: Mapped[dict] = mapped_column(JSONB)  # criterion -> percent, sums to 100
    critical_types: Mapped[list] = mapped_column(JSONB)
    judge_prompt: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabCampaign(UUIDPk, Base):
    """A benchmark campaign (e.g. the real benchmark of 2026-12): the owner's overall limit. Only phases spend;
    what the phases do not allocate (the unallocated reserve) can never be spent automatically."""

    __tablename__ = "lab_campaigns"
    key: Mapped[str] = mapped_column(String(80), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabPhase(UUIDPk, Base):
    """One phase of a campaign (P1..P4) with its own limit, shared by all its experiments. Spends nothing until the
    owner approves it."""

    __tablename__ = "lab_phases"
    __table_args__ = (UniqueConstraint("campaign_id", "key"),)
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_campaigns.id"))
    key: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    status: Mapped[str] = mapped_column(String(12), default="draft")
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabExperiment(UUIDPk, Timestamps, Base):
    """One language, one dataset version, several configurations, N repeats. Frozen when created."""

    __tablename__ = "lab_experiments"
    title: Mapped[str] = mapped_column(String(200))
    target_lang: Mapped[str] = mapped_column(String(5))
    dataset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_datasets.id"))
    sample_keys: Mapped[list] = mapped_column(JSONB, default=list)
    # [{key, label, kind, translator_id, editor_id, params, chunk_tokens, use_glossary, use_context,
    #   use_identity_lock, translator/editor snapshot}]
    configs: Mapped[list] = mapped_column(JSONB, default=list)
    repeats: Mapped[int] = mapped_column(Integer, default=1)
    rubric_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_rubrics.id"))
    judge_ids: Mapped[list] = mapped_column(JSONB, default=list)  # independent AI judges (never a translator/editor)
    blind: Mapped[bool] = mapped_column(Boolean, default=True)
    revealed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revealed_by: Mapped[str | None] = mapped_column(String(320))
    status: Mapped[str] = mapped_column(String(12), default="draft")
    estimate: Mapped[dict] = mapped_column(JSONB, default=dict)  # forecast, kept apart from actual costs
    max_budget: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_sha256: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    # budget hierarchy (A5-budget): the phase whose shared limit this experiment spends; a cap per work unit
    phase_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_phases.id"))
    unit_max_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    # versions (A5): a new version copies the configuration; history is never overwritten
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_experiments.id"))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # exact prompt texts and SHA-256, template spec, engine version, prices, input hashes (A5)
    reproducibility: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # what was approved (A2): configuration hash and paid status at approval
    approved_sha256: Mapped[str | None] = mapped_column(String(64))
    approved_paid: Mapped[bool | None] = mapped_column(Boolean)
    # single runner (A4)
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabRun(UUIDPk, Timestamps, Base):
    """One configuration on one sample, one repeat. Every stage kept separately; nothing overwritten."""

    __tablename__ = "lab_runs"
    __table_args__ = (UniqueConstraint("experiment_id", "config_key", "sample_key", "repeat"),
                      UniqueConstraint("unit_key", name="uq_lab_runs_unit_key"),
                      Index("ix_lab_runs_experiment", "experiment_id"))
    experiment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_experiments.id", ondelete="CASCADE"))
    config_key: Mapped[str] = mapped_column(String(40))
    sample_key: Mapped[str] = mapped_column(String(80))
    repeat: Mapped[int] = mapped_column(Integer, default=1)
    blind_label: Mapped[str] = mapped_column(String(4))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | done | held | failed
    translation_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # Translation Engine job (raw)
    raw: Mapped[dict] = mapped_column(JSONB, default=dict)  # segment id -> raw translation (MT or LLM)
    edited: Mapped[dict] = mapped_column(JSONB, default=dict)  # segment id -> literary edit (if the config edits)
    final: Mapped[dict] = mapped_column(JSONB, default=dict)  # what is evaluated
    stages: Mapped[list] = mapped_column(JSONB, default=list)  # [{stage, model, prompt_version, cost, tokens, ms, ...}]
    auto_checks: Mapped[list] = mapped_column(JSONB, default=list)  # findings by segment (free, deterministic)
    judge_scores: Mapped[list] = mapped_column(JSONB, default=list)  # [{judge, scores, critical, weighted, cost}]
    human_scores: Mapped[dict] = mapped_column(JSONB, default=dict)  # criterion -> 0..10
    human_critical: Mapped[list] = mapped_column(JSONB, default=list)
    human_edit: Mapped[dict] = mapped_column(JSONB, default=dict)  # editor's corrected copy, segment id -> text
    human_note: Mapped[str | None] = mapped_column(Text)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    judge_score: Mapped[float | None] = mapped_column(Float)  # mean of the judges' weighted scores, 0..10
    human_score: Mapped[float | None] = mapped_column(Float)
    auto_score: Mapped[float | None] = mapped_column(Float)  # from the automatic checks, 0..10
    critical_count: Mapped[int] = mapped_column(Integer, default=0)
    costs: Mapped[dict] = mapped_column(JSONB, default=dict)  # translate, edit, judge, retries, total (actual)
    tokens: Mapped[dict] = mapped_column(JSONB, default=dict)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    han: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    # work unit identity and claim (A4): sha256(experiment|config|sample|repeat), one worker at a time
    unit_key: Mapped[str] = mapped_column(String(64))
    claim_owner: Mapped[str | None] = mapped_column(String(64))
    claim_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # human review (A7-review): the review chosen as final, or how the final score was formed
    final_review_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    final_basis: Mapped[str | None] = mapped_column(String(24))


class LabCall(UUIDPk, Base):
    """Journal of the Lab's own editor and judge requests (the translator's are in translation_calls). Written
    'sending' before the request and settled right after, each in its own transaction: an answer is replayed after
    a crash, never paid again; a request whose outcome is unknown is never re-sent automatically."""

    __tablename__ = "lab_calls"
    __table_args__ = (Index("ix_lab_calls_run", "run_id"),)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_runs.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(12))  # edit | judge
    call_key: Mapped[str] = mapped_column(String(64), unique=True)
    model_id: Mapped[str] = mapped_column(String(40))
    model_name: Mapped[str] = mapped_column(String(200))
    request_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10))
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    text: Mapped[str | None] = mapped_column(Text)
    ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    model_reported: Mapped[str | None] = mapped_column(String(200))
    error: Mapped[str | None] = mapped_column(Text)
    worker: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabReview(UUIDPk, Base):
    """One human review version. A new review never overwrites an earlier one; several reviewers per run."""

    __tablename__ = "lab_reviews"
    __table_args__ = (UniqueConstraint("run_id", "reviewer", "version"), Index("ix_lab_reviews_run", "run_id"))
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_runs.id", ondelete="CASCADE"))
    reviewer: Mapped[str] = mapped_column(String(320))
    version: Mapped[int] = mapped_column(Integer)
    scores: Mapped[dict] = mapped_column(JSONB, default=dict)
    critical: Mapped[list] = mapped_column(JSONB, default=list)
    note: Mapped[str | None] = mapped_column(Text)
    edit: Mapped[dict] = mapped_column(JSONB, default=dict)  # corrected copy, segment id -> text
    edit_volume: Mapped[float | None] = mapped_column(Float)
    weighted: Mapped[float | None] = mapped_column(Float)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabApproval(UUIDPk, Base):
    """The owner's decision on a Lab configuration. A record only: it does not change production."""

    __tablename__ = "lab_approvals"
    experiment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("lab_experiments.id", ondelete="CASCADE"))
    config_key: Mapped[str] = mapped_column(String(40))
    target_lang: Mapped[str] = mapped_column(String(5))
    genre: Mapped[str | None] = mapped_column(String(40))
    tier: Mapped[str] = mapped_column(String(12))  # economy | balanced | premium
    config: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # revocation and replacement keep history (A7-review)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    revoked_by: Mapped[str | None] = mapped_column(String(320))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(Text)
