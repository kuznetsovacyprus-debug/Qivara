"""Application settings. All secrets come from the environment; nothing is hardcoded."""
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="QF_", extra="ignore")

    env: str = Field("development", description="development | test | production")
    app_name: str = "Qivara Factory"
    public_base_url: str = "http://localhost:3000"

    database_url: str = "postgresql+psycopg://qivara:qivara@localhost:5432/qivara"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str | None = None
    celery_result_backend: str | None = None

    # Security
    secret_key: str = Field("", description="JWT signing key, min 32 chars. Required.")
    encryption_key: str = Field("", description="Fernet key for secrets stored in DB. Required.")
    access_token_minutes: int = 60 * 8
    cookie_secure: bool = True
    cookie_domain: str | None = None
    require_admin_mfa: bool = False
    login_rate_limit_per_minute: int = 10
    api_rate_limit_per_minute: int = 600
    cors_origins: list[str] = []

    # Bootstrap admin (only used by `python -m app.cli create-admin` when no users exist)
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    # Media files Factory itself produces (AI illustrations, interim assets until the Drama media library is
    # connected). Drama stills are never copied here.
    media_storage_dir: str = "/data/media"

    # AI
    ai_live_calls_enabled: bool = Field(
        False, description="Hard switch: real (paid) provider calls are refused unless true."
    )
    ai_default_timeout_seconds: float = 120.0

    # Telegram
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    # Qivara Drama integration (QIVARA_INTEGRATION_API.md). Unset = integration off (nothing is sent or pulled).
    drama_api_url: str | None = None  # e.g. https://drama.example/  (Drama's /internal/v1 lives under it)
    drama_api_token: str | None = None  # bearer token Factory presents to Drama
    drama_inbound_token: str | None = None  # bearer token Drama presents to Factory
    drama_hmac_secret: str | None = None  # shared HMAC-SHA256 secret, both directions
    website_inbound_token: str | None = None  # Qivara Website (Novels) -> Factory: edition.published, analytics
    website_hmac_secret: str | None = None
    telegram_api_base: str = "https://api.telegram.org"
    report_timezone: str = "Europe/Moscow"
    daily_report_hour: int = 9
    alert_dedup_minutes: int = 60

    # Fetching / SSRF
    fetch_user_agent: str = "QivaraFactoryBot/0.2 (+contact via site admin)"
    fetch_timeout_seconds: float = 30.0
    fetch_max_bytes: int = 5_000_000
    fetch_max_redirects: int = 5
    fetch_allow_private_hosts: bool = Field(
        False, description="Development only: allow fetching from private/loopback IPs."
    )
    monitor_tick_seconds: int = 300
    store_raw_html_default: bool = True

    log_level: str = "INFO"
    log_json: bool = True

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split(cls, v):
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @property
    def broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url

    def validate_for_runtime(self) -> None:
        problems = []
        if len(self.secret_key) < 32:
            problems.append("QF_SECRET_KEY must be at least 32 characters")
        if not self.encryption_key:
            problems.append("QF_ENCRYPTION_KEY is required (generate with `python -m app.cli gen-key`)")
        if self.env == "production":
            if self.fetch_allow_private_hosts:
                problems.append("QF_FETCH_ALLOW_PRIVATE_HOSTS must be false in production")
            if not self.cookie_secure:
                problems.append("QF_COOKIE_SECURE must be true in production")
        if problems:
            raise RuntimeError("Invalid configuration: " + "; ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return Settings()
