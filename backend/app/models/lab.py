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
TEXT_TYPES = ("narrative", "dialogue", "description", "idioms", "ensemble")  # ensemble: many characters and terms
# the four main configurations compared by the Lab
CONFIG_KINDS = ("general_llm", "machine_translation", "mt_llm_edit", "llm_llm_edit")
EXPERIMENT_STATUSES = ("draft", "approved", "running", "held", "completed", "cancelled")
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


class LabRun(UUIDPk, Timestamps, Base):
    """One configuration on one sample, one repeat. Every stage kept separately; nothing overwritten."""

    __tablename__ = "lab_runs"
    __table_args__ = (UniqueConstraint("experiment_id", "config_key", "sample_key", "repeat"),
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
