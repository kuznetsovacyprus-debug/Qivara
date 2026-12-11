"""Qivara Drama & Short Drama: catalog, video providers, embed sources, provider tester.

No video is stored or proxied: VideoSource only keeps an embed URL on an allowlisted host of a provider.
Unknown values stay unknown: NULL for scalars, the literal "unknown" inside language lists. Never 0 / [].
"""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

DRAMA_TYPES = ("long", "short")
DRAMA_STATUSES = ("unknown", "announced", "airing", "completed", "cancelled")
RIGHTS_STATUSES = ("assumed", "confirmed", "denied", "unknown")  # assumed = project assumption, not for production
PROVIDER_KINDS = ("video", "metadata")
CHECK_STATUSES = ("found", "not_found", "ambiguous", "blocked", "error", "timeout", "rate_limited",
                  "budget_exhausted", "skipped")
HEALTH_STATUSES = ("unknown", "ok", "degraded", "broken", "removed")
REVIEW_STATUSES = ("pending", "approved", "rejected")


class Drama(UUIDPk, Timestamps, Base):
    __tablename__ = "dramas"
    __table_args__ = (UniqueConstraint("import_key"), UniqueConstraint("tmdb_id"),
                      Index("ix_dramas_type_country_year", "drama_type", "country", "year"))
    # Deterministic identity for idempotent imports: country|type|normalized exact title|year. Exact, never fuzzy.
    import_key: Mapped[str] = mapped_column(String(600))
    drama_type: Mapped[str] = mapped_column(String(10), default="long")  # long | short
    country: Mapped[str] = mapped_column(String(2), default="CN")  # ISO 3166-1 alpha-2
    year: Mapped[int | None] = mapped_column(Integer)
    year_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="unknown")
    title_ru: Mapped[str | None] = mapped_column(String(500))
    title_en: Mapped[str | None] = mapped_column(String(500))
    title_original: Mapped[str | None] = mapped_column(String(500))
    alt_titles: Mapped[list] = mapped_column(JSONB, default=list)
    tmdb_id: Mapped[int | None] = mapped_column(Integer)
    external_ids: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"imdb": "tt..", "kinopoisk": "..", "mdl": ".."}
    synopsis: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"ru": "...", "en": "..."}
    genres: Mapped[list] = mapped_column(JSONB, default=list)
    episode_count: Mapped[int | None] = mapped_column(Integer)  # expected full episodes, NULL = unknown
    episode_count_source: Mapped[str | None] = mapped_column(String(50))  # tmdb | manual | import
    poster_url: Mapped[str | None] = mapped_column(String(1000))
    poster_provenance: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"source": "tmdb", "url": .., "licence": ..}
    origin: Mapped[str] = mapped_column(String(100), default="manual")
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    review_notes: Mapped[list] = mapped_column(JSONB, default=list)
    published: Mapped[bool] = mapped_column(Boolean, default=False)  # public catalog visibility (stage 3)
    # Qivara Core (0013): external popularity as observed (e.g. TMDB), NULL = unknown
    popularity: Mapped[float | None] = mapped_column(Float)
    popularity_source: Mapped[str | None] = mapped_column(String(50))
    popularity_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Episode(UUIDPk, Timestamps, Base):
    __tablename__ = "drama_episodes"
    __table_args__ = (UniqueConstraint("drama_id", "season", "number"),)
    drama_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    season: Mapped[int] = mapped_column(Integer, default=1)
    number: Mapped[int] = mapped_column(Integer)
    release_date: Mapped[date | None] = mapped_column(Date)
    title: Mapped[dict] = mapped_column(JSONB, default=dict)


class VideoProvider(UUIDPk, Timestamps, Base):
    __tablename__ = "video_providers"
    __table_args__ = (UniqueConstraint("slug"),)
    slug: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    adapter: Mapped[str] = mapped_column(String(50))  # key in the adapter registry
    kind: Mapped[str] = mapped_column(String(20), default="video")  # video | metadata
    segment: Mapped[str] = mapped_column(String(10), default="both")  # long | short | both
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)  # lower first; set from test results, not claims
    credential_env: Mapped[str | None] = mapped_column(String(100))  # name of env var with the key
    credential_enc: Mapped[str | None] = mapped_column(Text)  # or Fernet-encrypted key (write-only via API)
    rights_status: Mapped[str] = mapped_column(String(20), default="assumed")
    rights_evidence: Mapped[str | None] = mapped_column(Text)
    allowed_embed_hosts: Mapped[list] = mapped_column(JSONB, default=list)
    docs_url: Mapped[str | None] = mapped_column(String(1000))
    docs_status: Mapped[str] = mapped_column(String(20), default="missing")  # confirmed | unofficial | missing
    docs_checked_at: Mapped[date | None] = mapped_column(Date)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)  # adapter options (no secrets)
    daily_unit_budget: Mapped[int | None] = mapped_column(Integer)  # API units per UTC day, NULL = no limit set
    cost_per_unit: Mapped[float | None] = mapped_column(Float)  # money per unit, NULL = unknown / free tier
    cost_currency: Mapped[str | None] = mapped_column(String(3))
    paid_plan_allowed: Mapped[bool] = mapped_column(Boolean, default=False)  # owner must switch on explicitly
    notes: Mapped[str | None] = mapped_column(Text)


class VideoSource(UUIDPk, Timestamps, Base):
    __tablename__ = "video_sources"
    __table_args__ = (UniqueConstraint("episode_id", "provider_id", "external_id"),)
    episode_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("drama_episodes.id", ondelete="CASCADE"))
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("video_providers.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(300))
    embed_url: Mapped[str] = mapped_column(String(1000))
    official_url: Mapped[str | None] = mapped_column(String(1000))
    audio_languages: Mapped[list] = mapped_column(JSONB, default=lambda: ["unknown"])
    subtitle_languages: Mapped[list] = mapped_column(JSONB, default=lambda: ["unknown"])
    dubbing_studio: Mapped[str | None] = mapped_column(String(200))
    quality: Mapped[str | None] = mapped_column(String(50))
    region_rules: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"allowed": [..]} | {"blocked": [..]} | {}
    player_api: Mapped[str | None] = mapped_column(String(50))  # e.g. youtube_iframe (progress supported)
    health_status: Mapped[str] = mapped_column(String(20), default="unknown")
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)


class DramaNovelLink(UUIDPk, Timestamps, Base):
    __tablename__ = "drama_novel_links"
    __table_args__ = (UniqueConstraint("drama_id", "adaptation_id"),)
    drama_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    novel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="SET NULL"))
    adaptation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drama_adaptations.id", ondelete="SET NULL"))  # Drama Intelligence record
    novel_title_zh: Mapped[str | None] = mapped_column(String(500))
    evidence_urls: Mapped[list] = mapped_column(JSONB, default=list)
    confidence: Mapped[float | None] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(30), default="manual")  # manual | exact_title | ai_suggestion
    review_status: Mapped[str] = mapped_column(String(20), default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(String(320))


class DramaImportJob(UUIDPk, Timestamps, Base):
    __tablename__ = "drama_import_jobs"
    filename: Mapped[str | None] = mapped_column(String(300))
    file_format: Mapped[str] = mapped_column(String(10))  # txt | csv | json | manual
    content_sha256: Mapped[str] = mapped_column(String(64))
    defaults: Mapped[dict] = mapped_column(JSONB, default=dict)
    total: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    unchanged: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list] = mapped_column(JSONB, default=list)
    drama_ids: Mapped[list] = mapped_column(JSONB, default=list)
    created_by: Mapped[str | None] = mapped_column(String(320))


class ProviderCheckRun(UUIDPk, Timestamps, Base):
    __tablename__ = "provider_check_runs"
    name: Mapped[str | None] = mapped_column(String(200))
    provider_ids: Mapped[list] = mapped_column(JSONB, default=list)
    drama_ids: Mapped[list] = mapped_column(JSONB, default=list)
    segment: Mapped[str] = mapped_column(String(10), default="both")
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|partial|failed|cancelled
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    pairs_total: Mapped[int] = mapped_column(Integer, default=0)
    pairs_done: Mapped[int] = mapped_column(Integer, default=0)
    includes_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(String(320))
    error: Mapped[str | None] = mapped_column(Text)


class ProviderCheckResult(UUIDPk, Timestamps, Base):
    __tablename__ = "provider_check_results"
    __table_args__ = (UniqueConstraint("run_id", "drama_id", "provider_id"),
                      Index("ix_provider_check_results_provider_day", "provider_id", "created_at"))
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_check_runs.id", ondelete="CASCADE"))
    drama_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("video_providers.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20))
    exact_match: Mapped[bool | None] = mapped_column(Boolean)
    matched_external_id: Mapped[str | None] = mapped_column(String(300))
    matched_title: Mapped[str | None] = mapped_column(String(500))
    candidates: Mapped[list] = mapped_column(JSONB, default=list)  # ambiguous matches for manual review
    full_episodes: Mapped[int | None] = mapped_column(Integer)
    expected_episodes: Mapped[int | None] = mapped_column(Integer)
    audio_languages: Mapped[list] = mapped_column(JSONB, default=lambda: ["unknown"])
    subtitle_languages: Mapped[list] = mapped_column(JSONB, default=lambda: ["unknown"])
    dubbing_studios: Mapped[list] = mapped_column(JSONB, default=list)
    qualities: Mapped[list] = mapped_column(JSONB, default=list)
    geo_restrictions: Mapped[dict | None] = mapped_column(JSONB)  # NULL = unknown
    embed_available: Mapped[bool | None] = mapped_column(Boolean)
    official_links: Mapped[list] = mapped_column(JSONB, default=list)
    ads: Mapped[str] = mapped_column(String(20), default="unknown")  # checked manually: unknown|none|present
    mobile_playback: Mapped[str] = mapped_column(String(20), default="unknown")  # checked manually
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    api_calls: Mapped[int] = mapped_column(Integer, default=0)
    cost_units: Mapped[int] = mapped_column(Integer, default=0)
    cost_amount: Mapped[float | None] = mapped_column(Float)
    error_code: Mapped[str | None] = mapped_column(String(50))
    error_message: Mapped[str | None] = mapped_column(Text)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict)  # sanitized, never credentials


class ProviderReport(UUIDPk, Base):
    __tablename__ = "provider_reports"
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_check_runs.id", ondelete="CASCADE"))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)


class UserWatchState(UUIDPk, Timestamps, Base):
    """Stage 3. Progress is stored only when the source has a supported Player API; otherwise only the
    selected episode is remembered (no promise of an exact position in an arbitrary iframe)."""

    __tablename__ = "user_watch_states"
    __table_args__ = (UniqueConstraint("user_id", "drama_id"),)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    drama_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dramas.id", ondelete="CASCADE"))
    episode_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drama_episodes.id", ondelete="SET NULL"))
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    preferences: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"audio": "ru", "subtitles": "en", "studio": ..}
    position_seconds: Mapped[int | None] = mapped_column(Integer)  # only with a Player API
    position_supported: Mapped[bool] = mapped_column(Boolean, default=False)
