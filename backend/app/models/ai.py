import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

PROVIDER_KINDS = ("openai_compatible", "anthropic", "gemini", "mock")
TASK_TYPES = (
    "analysis", "entity_extraction", "translation_en", "translation_ru", "edit_en", "edit_ru", "adaptation_matching",
    "qa", "summary", "parser_config", "dna", "glossary", "plot_analysis", "seo", "source_identification",
    "image_analysis", "illustration_planning", "image_generation", "embedding", "visual_bible",
    "book_design", "quote_selection",
)
REASONING_MODES = ("default", "off", "on")
AUTH_TYPES = ("bearer", "x-api-key", "x-goog-api-key", "none")
CONNECTION_STATUSES = ("unknown", "ok", "no_key", "key_rejected", "error", "disabled")
BUDGET_SCOPES = ("global", "provider", "model", "novel", "chapter", "locale", "task_type", "purpose")
BENCHMARK_STATUSES = ("untested", "testing", "passed", "failed")


class AIProvider(UUIDPk, Timestamps, Base):
    __tablename__ = "ai_providers"
    name: Mapped[str] = mapped_column(String(100), unique=True)
    kind: Mapped[str] = mapped_column(String(30))
    base_url: Mapped[str | None] = mapped_column(String(500))
    api_key_env: Mapped[str | None] = mapped_column(String(100))  # name of env var holding the key
    api_key_enc: Mapped[str | None] = mapped_column(Text)  # or encrypted key stored in DB
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    extra: Mapped[dict] = mapped_column(JSONB, default=dict)  # headers, org ids, etc. (non-secret)
    timeout_seconds: Mapped[int | None] = mapped_column(Integer)
    # Provider Registry (Translation Lab phase A)
    auth_type: Mapped[str] = mapped_column(String(20), default="bearer", server_default="bearer")  # AUTH_TYPES
    connection_status: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    connection_error: Mapped[str | None] = mapped_column(String(500))  # never contains the key
    last_connection_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remote_model_count: Mapped[int | None] = mapped_column(Integer)  # models the provider lists
    # {"requests_per_minute": n, "tokens_per_minute": n, "concurrency": n} - as published by the provider
    rate_limits: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # provider terms as checked by a person: {"stores_prompts": bool, "trains_on_prompts": bool,
    #  "commercial_output_ok": bool, "source": url, "checked_on": "YYYY-MM-DD", "note": "..."}
    data_policy: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class AIModel(UUIDPk, Timestamps, Base):
    __tablename__ = "ai_models"
    __table_args__ = (UniqueConstraint("provider_id", "model_name"),)
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_providers.id", ondelete="CASCADE"))
    model_name: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str | None] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    input_price_per_mtok: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    output_price_per_mtok: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    cached_input_price_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    context_window: Mapped[int] = mapped_column(Integer, default=128000)
    max_output_tokens: Mapped[int] = mapped_column(Integer, default=8192)
    default_params: Mapped[dict] = mapped_column(JSONB, default=dict)  # provider-specific body params
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # {"tiers": [{"max_input_tokens": N, "input": p, "output": p, "cached": p}],
    #  "peak": {"utc_windows": [["01:00", "04:00"]], "weekdays": [0, 1, 2, 3, 4], "multiplier": 2}}
    price_rules: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # body params that switch the model's reasoning: {"off": {"enable_thinking": false}, "on": {...}}; empty = no switch
    reasoning_params: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    price_source: Mapped[str | None] = mapped_column(String(500))  # where the prices were read
    price_checked_on: Mapped[str | None] = mapped_column(String(10))  # ISO date
    tier: Mapped[str | None] = mapped_column(String(20))  # economy | balanced | premium (label only)
    available: Mapped[bool | None] = mapped_column(Boolean)  # from the provider's model list; None = unchecked
    availability_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    availability_note: Mapped[str | None] = mapped_column(String(500))
    # Model Registry (Translation Lab phase B). Facts only from the provider or a person, never guessed.
    model_family: Mapped[str | None] = mapped_column(String(40))  # qwen, deepseek, glm, minimax, kimi, ...
    reasoning_price_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))  # None = billed as output
    supported_features: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    supported_languages: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    benchmark_status: Mapped[str] = mapped_column(String(15), default="untested", server_default="untested")


class AITaskRoute(UUIDPk, Timestamps, Base):
    """Which model handles which task type, with ordered fallbacks."""

    __tablename__ = "ai_task_routes"
    task_type: Mapped[str] = mapped_column(String(40), unique=True)
    primary_model_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="RESTRICT"))
    fallback_model_ids: Mapped[list] = mapped_column(JSONB, default=list)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    prompt_version: Mapped[str] = mapped_column(String(40), default="v1")
    reasoning: Mapped[str] = mapped_column(String(10), default="default", server_default="default")  # default|off|on
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Budget(UUIDPk, Timestamps, Base):
    """Spending limit. scope: global | provider | novel | locale | task_type. period: day | month | total.
    provider budgets name the provider (ai_providers.name) in scope_value."""

    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("scope", "scope_value", "period", "currency"),)
    scope: Mapped[str] = mapped_column(String(20))
    scope_value: Mapped[str | None] = mapped_column(String(100))
    period: Mapped[str] = mapped_column(String(10))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, default=80)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class UsageLedger(UUIDPk, Base):
    """One row per AI call: reserved estimate first, then settled with actual usage."""

    __tablename__ = "usage_ledger"
    __table_args__ = (
        Index("ix_usage_created", "created_at"),
        Index("ix_usage_novel", "novel_id"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="reserved")  # reserved|settled|released|failed
    provider_name: Mapped[str] = mapped_column(String(100))
    model_name: Mapped[str] = mapped_column(String(200))
    model_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    task_type: Mapped[str] = mapped_column(String(40))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    locale: Mapped[str | None] = mapped_column(String(5))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    estimated_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    actual_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)
    fallback_index: Mapped[int | None] = mapped_column(Integer)  # 0 = primary model of the route
    purpose: Mapped[str | None] = mapped_column(String(20))  # production | benchmark | test
    error: Mapped[str | None] = mapped_column(Text)
    # phase B: price in force for this call, attempts, error class, outcome, duplicate protection
    price_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # ai_model_prices row in force
    price_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 0 = first try of this model
    first_attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # retries point at the first row
    error_type: Mapped[str | None] = mapped_column(String(40))
    # provider_usage = confirmed by the provider's usage report; estimate = no usage reported (cost is our estimate)
    cost_basis: Mapped[str | None] = mapped_column(String(20))
    idempotency_key: Mapped[str | None] = mapped_column(String(64), index=True)
    resolved_by: Mapped[str | None] = mapped_column(String(320))  # who settled an "unknown" outcome


class Notification(UUIDPk, Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_dedup", "dedup_key", "created_at"),)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    severity: Mapped[str] = mapped_column(String(10))  # info|warning|critical
    category: Mapped[str] = mapped_column(String(40))  # rights|parser|api|budget|export|jobs|report
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    dedup_key: Mapped[str | None] = mapped_column(String(200))
    link: Mapped[str | None] = mapped_column(String(500))
    channel: Mapped[str] = mapped_column(String(20), default="telegram")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|sent|failed|suppressed|disabled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AIProfile(UUIDPk, Timestamps, Base):
    """A production profile (Economy / Balanced / Premium): a full route set that can be applied at once."""

    __tablename__ = "ai_profiles"
    name: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    # {task_type: {"primary": model_id, "fallbacks": [model_id], "params": {}, "max_output_tokens": n}}
    routes: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_by: Mapped[str | None] = mapped_column(String(320))


class AIPromptVersion(UUIDPk, Base):
    """Every distinct system prompt seen per task and version (recorded on use; text kept for audit)."""

    __tablename__ = "ai_prompt_versions"
    __table_args__ = (UniqueConstraint("task_type", "prompt_version", "system_sha256"),)
    task_type: Mapped[str] = mapped_column(String(40))
    prompt_version: Mapped[str] = mapped_column(String(60))
    system_sha256: Mapped[str] = mapped_column(String(64))
    system_text: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    uses: Mapped[int] = mapped_column(Integer, default=0)


class BenchmarkRun(UUIDPk, Timestamps, Base):
    """AI Benchmark Lab: the same source text through several models. Paid runs wait for owner approval."""

    __tablename__ = "ai_benchmark_runs"
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="awaiting_approval")
    # awaiting_approval | approved | running | completed | failed | cancelled
    locales: Mapped[list] = mapped_column(JSONB, default=list)
    chapter_ids: Mapped[list] = mapped_column(JSONB, default=list)
    custom_text: Mapped[str | None] = mapped_column(Text)  # instead of chapters: pasted authorized text
    model_ids: Mapped[list] = mapped_column(JSONB, default=list)
    include_edit: Mapped[bool] = mapped_column(Boolean, default=True)  # full chapter processing = draft + edit
    reasoning: Mapped[str] = mapped_column(String(10), default="off", server_default="off")  # default|off|on
    judge_model_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    estimated_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    actual_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    estimate_details: Mapped[dict] = mapped_column(JSONB, default=dict)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(320))
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    # Translation Lab (phase C): an experiment is a run with variants (model / prompt / pipeline / context)
    experiment_type: Mapped[str] = mapped_column(String(20), default="model", server_default="model")
    genre: Mapped[str | None] = mapped_column(String(60))
    # [{"key", "label", "stages": [{"stage": translate|fidelity|edit, "model_id", "prompt"}], "context", "reasoning"}]
    variants: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # {"novel_id", "chapters": [{"chapter_id", "block_ids"}], "fragments": [...], "custom_text", "filename",
    #  "snapshot": [samples frozen at creation: key, label, chapter_id, revision, blocks]}
    source_spec: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    options: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # generation params etc.
    max_budget: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    blind: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    revealed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revealed_by: Mapped[str | None] = mapped_column(String(320))
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    template_key: Mapped[str | None] = mapped_column(String(40))
    cloned_from_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    progress: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # job ids, stop reason, spent


class BenchmarkResult(UUIDPk, Base):
    __tablename__ = "ai_benchmark_results"
    __table_args__ = (Index("ix_benchmark_results_run", "run_id"),)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_benchmark_runs.id", ondelete="CASCADE"))
    model_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    model_name: Mapped[str] = mapped_column(String(200))
    provider_name: Mapped[str] = mapped_column(String(100))
    locale: Mapped[str] = mapped_column(String(5))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(15), default="pending")  # pending | done | failed
    draft_blocks: Mapped[dict] = mapped_column(JSONB, default=dict)  # block_id -> text
    final_blocks: Mapped[dict] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)  # automatic: completeness, names, cost, speed ..
    judge_scores: Mapped[dict] = mapped_column(JSONB, default=dict)  # criterion -> {score, note}
    manual_scores: Mapped[dict] = mapped_column(JSONB, default=dict)  # criterion -> score, by a person
    manual_by: Mapped[str | None] = mapped_column(String(320))
    cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Translation Lab (phase C)
    variant_key: Mapped[str | None] = mapped_column(String(40))
    sample_key: Mapped[str | None] = mapped_column(String(80))
    # raw, never edited: [{"stage", "model_id", "model_name", "provider", "prompt", "prompt_sha", "blocks", "ledger_ids",
    #  "cost", "estimated_cost", "tokens": {...}, "ms", "status", "error", "issues"}]
    stages: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    blind_label: Mapped[str | None] = mapped_column(String(3))
    human_scores: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # criterion -> 0..10
    critical_errors: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    human_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))  # weighted, 0..10
    quality_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    estimated_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0, server_default="0")
    context_config: Mapped[str | None] = mapped_column(String(40))


class AIPromptTemplate(UUIDPk, Base):
    """Versioned prompts. Lab experiments pick a version; production prompts are recorded as their own versions
    (read-only). Phase E grows this into the full Prompt Library."""

    __tablename__ = "ai_prompt_templates"
    __table_args__ = (UniqueConstraint("stage", "version"),)
    stage: Mapped[str] = mapped_column(String(20))  # translate | fidelity | edit | repair
    version: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    system_text: Mapped[str] = mapped_column(Text)  # may contain {style}; locale style text is filled in
    notes: Mapped[str | None] = mapped_column(Text)
    is_production: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabEdit(UUIDPk, Base):
    """An editor's corrected copy of a Lab result; the model's raw answer stays untouched."""

    __tablename__ = "ai_lab_edits"
    __table_args__ = (UniqueConstraint("result_id", "version"),)
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_benchmark_results.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    blocks: Mapped[dict] = mapped_column(JSONB, default=dict)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabComment(UUIDPk, Base):
    __tablename__ = "ai_lab_comments"
    __table_args__ = (Index("ix_ai_lab_comments_result", "result_id"),)
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_benchmark_results.id", ondelete="CASCADE"))
    block_id: Mapped[str | None] = mapped_column(String(80))
    text: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AIModelPrice(UUIDPk, Base):
    """Price history: one row per change of a model's tariff. Calls record the row in force (usage_ledger.price_id)."""

    __tablename__ = "ai_model_prices"
    __table_args__ = (Index("ix_ai_model_prices_model", "model_id", "recorded_at"),)
    model_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="CASCADE"))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    input_price_per_mtok: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    output_price_per_mtok: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    cached_input_price_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    reasoning_price_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    price_rules: Mapped[dict] = mapped_column(JSONB, default=dict)
    source: Mapped[str | None] = mapped_column(String(500))  # provider list URL, catalog file or "manual"
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_by: Mapped[str | None] = mapped_column(String(320))


class AICircuit(Base):
    """Circuit breaker per provider ("provider:<name>") and per model ("model:<id>"), shared by all workers."""

    __tablename__ = "ai_circuits"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), default="closed")  # closed | open | half_open
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AIEvent(UUIDPk, Base):
    """AI error and stop journal: retries, fallbacks, circuit changes, holds (pause / kill switch), budget refusals,
    unknown outcomes, duplicate blocks. Never contains keys or prompt text."""

    __tablename__ = "ai_events"
    __table_args__ = (Index("ix_ai_events_created", "created_at"),)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(10), default="info")  # info | warning | critical
    provider_name: Mapped[str | None] = mapped_column(String(100))
    model_name: Mapped[str | None] = mapped_column(String(200))
    task_type: Mapped[str | None] = mapped_column(String(40))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    locale: Mapped[str | None] = mapped_column(String(5))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class AIResponseCache(Base):
    """Result of a settled paid call, keyed by its idempotency key: a repeat of exactly the same request (e.g. a job
    restarted after the call but before its result was saved) gets the stored answer instead of a second payment."""

    __tablename__ = "ai_response_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    model_name: Mapped[str] = mapped_column(String(200))
    provider_name: Mapped[str] = mapped_column(String(100))
    text: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)  # tokens, stop_reason
