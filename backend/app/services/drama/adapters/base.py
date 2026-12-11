"""Adapter interface for video and metadata providers.

An adapter only talks to documented API endpoints with fixed hosts (no URL comes from user input), never
downloads video, never extracts hidden streams, and never works around DRM, geo-blocking, auth or anti-bot
protection. Credentials are passed in memory and scrubbed from every error message and evidence record.
"""
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.errors import FactoryError

UNKNOWN = "unknown"


@dataclass
class DramaQuery:
    drama_id: str
    drama_type: str
    country: str
    year: int | None
    title_ru: str | None
    title_en: str | None
    title_original: str | None
    alt_titles: list[str]
    tmdb_id: int | None
    external_ids: dict
    expected_episodes: int | None

    def titles(self) -> list[str]:
        seen, out = set(), []
        for t in [self.title_original, self.title_en, self.title_ru, *self.alt_titles]:
            if t and t not in seen:
                seen.add(t)
                out.append(t)
        return out


@dataclass
class EpisodeSource:
    season: int
    number: int
    external_id: str
    embed_url: str
    audio_languages: list[str] = field(default_factory=lambda: [UNKNOWN])
    subtitle_languages: list[str] = field(default_factory=lambda: [UNKNOWN])
    dubbing_studio: str | None = None
    quality: str | None = None
    region_rules: dict = field(default_factory=dict)
    official_url: str | None = None
    player_api: str | None = None


@dataclass
class CheckOutcome:
    status: str  # found | not_found | ambiguous | blocked | error
    exact_match: bool | None = None
    matched_external_id: str | None = None
    matched_title: str | None = None
    candidates: list[dict] = field(default_factory=list)
    full_episodes: int | None = None
    expected_episodes: int | None = None
    audio_languages: list[str] = field(default_factory=lambda: [UNKNOWN])
    subtitle_languages: list[str] = field(default_factory=lambda: [UNKNOWN])
    dubbing_studios: list[str] = field(default_factory=list)
    qualities: list[str] = field(default_factory=list)
    geo_restrictions: dict | None = None
    embed_available: bool | None = None
    official_links: list[dict] = field(default_factory=list)
    episodes: list[EpisodeSource] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    evidence: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)  # metadata providers: tmdb_id, episode_count, titles, ...


class ProviderBlocked(FactoryError):
    """Provider cannot be used yet: missing docs, key, permission, or an access restriction was hit."""

    code = "provider_blocked"


class ProviderRateLimited(FactoryError):
    code = "rate_limited"
    retryable = True

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderTimeout(FactoryError):
    code = "timeout"
    retryable = True


class ProviderHTTPError(FactoryError):
    code = "provider_http_error"


class Meter:
    """Counts API calls, quota units and wall time for one check."""

    def __init__(self):
        self.calls = 0
        self.units = 0
        self.t0 = time.monotonic()

    @property
    def latency_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)


def scrub(text: str, secrets: list[str | None]) -> str:
    out = text or ""
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    return re.sub(r"(?i)(key|token|api_key|access_token)=[^&\s\"']+", r"\1=***", out)[:2000]


class HttpApi:
    """Small JSON client bound to one fixed base URL. Redirects are not followed."""

    def __init__(self, base_url: str, *, secret: str | None, timeout: float = 15.0,
                 transport: httpx.BaseTransport | None = None, headers: dict | None = None):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False,
                                   headers={"Accept": "application/json", "User-Agent": "QivaraDramaTester/1.0",
                                            **(headers or {})})

    def get_json(self, path: str, params: dict, meter: Meter, units: int = 1) -> Any:
        meter.calls += 1
        meter.units += units
        try:
            r = self.client.get(f"{self.base_url}{path}", params=params)
        except httpx.TimeoutException as e:
            raise ProviderTimeout(scrub(f"timeout calling {path}", [self.secret])) from e
        except httpx.HTTPError as e:
            raise ProviderHTTPError(scrub(f"network error calling {path}: {e}", [self.secret]),
                                    retryable=True) from e
        if r.status_code == 429:
            ra = r.headers.get("retry-after")
            raise ProviderRateLimited(f"HTTP 429 from {path}", retry_after=int(ra) if ra and ra.isdigit() else None)
        if r.status_code in (401, 403):
            body = scrub(r.text[:500], [self.secret])
            if "quota" in body.lower() or "ratelimit" in body.lower():
                raise ProviderRateLimited(f"quota exceeded on {path}: {body}")
            raise ProviderBlocked(f"HTTP {r.status_code} from {path}: {body}", code=f"http_{r.status_code}")
        if r.status_code >= 500:
            raise ProviderHTTPError(f"HTTP {r.status_code} from {path}", retryable=True)
        if r.status_code >= 400:
            raise ProviderHTTPError(scrub(f"HTTP {r.status_code} from {path}: {r.text[:300]}", [self.secret]),
                                    code=f"http_{r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise ProviderHTTPError(f"invalid JSON from {path}", code="invalid_json") from e

    def close(self) -> None:
        self.client.close()


class Adapter:
    """Base adapter. Subclasses set the class attributes and implement check()."""

    key: str = ""
    kind: str = "video"  # video | metadata
    requires_credential: bool = True
    docs_status: str = "missing"  # confirmed | unofficial | missing
    docs_url: str | None = None
    default_embed_hosts: list[str] = []
    setup_fields: list[dict] = []  # fields the admin form shows for this adapter
    blocked_reason: str | None = None  # set for adapters without a verified contract

    def __init__(self, provider, credential: str | None, transport: httpx.BaseTransport | None = None):
        self.provider = provider
        self.credential = credential
        self.transport = transport
        self.config = dict(provider.config or {})

    def readiness(self) -> tuple[bool, str | None]:
        """(ready, reason). Not ready → every check of this provider is reported as BLOCKED."""
        if self.blocked_reason:
            return False, self.blocked_reason
        if self.requires_credential and not self.credential:
            return False, "API key is not configured (set it in Provider Manager or via the env variable)"
        if self.provider.rights_status == "denied":
            return False, "rights_status is 'denied' for this provider"
        return True, None

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:  # pragma: no cover - interface
        raise NotImplementedError
