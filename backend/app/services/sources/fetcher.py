"""Safe HTTP fetching for source websites.

Policy enforced here (never bypassed):
  * only http/https; host must belong to the registered source (domain, its subdomains, or extra_domains);
  * DNS is resolved and private/loopback/link-local/reserved addresses are refused (SSRF), also after every
    redirect (redirects are followed manually and re-validated);
  * robots.txt is honoured when the source says so;
  * per-source rate limit;
  * response size cap;
  * login walls, CAPTCHAs and paywalls (HTTP 401/402/403, configured markers) stop the task - no bypass.
"""
import gzip
import ipaddress
import socket
import time
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from charset_normalizer import from_bytes

from app.core.config import get_settings
from app.core.errors import FetchBlocked, FetchFailed
from app.core.ratelimit import host_slot, wait_for_slot

FIXTURES_ROOT = Path(__file__).resolve().parents[3] / "fixtures"
# Anti-bot / CAPTCHA markers: source-wide access restriction (the source is paused, never bypassed).
DEFAULT_BLOCK_MARKERS = ["验证码", "请输入验证码", "captcha", "g-recaptcha", "cf-challenge", "hcaptcha"]
# Access-denial codes that pause the whole source (as opposed to a per-chapter paywall marker).
SOURCE_ACCESS_DENIED_CODES = {"access_restricted_401", "access_restricted_403", "access_restricted_451",
                              "captcha_detected"}


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    text: str
    encoding: str
    latency_ms: int
    content_bytes: bytes = b""
    redirects: list[str] = field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None

    @property
    def not_modified(self) -> bool:
        return self.status == 304

    def gz(self) -> bytes:
        return gzip.compress(self.content_bytes)


def parse_retry_after(value: str | None, default: int = 300, cap: int = 24 * 3600) -> int:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date)."""
    if not value:
        return default
    value = value.strip()
    if value.isdigit():
        return min(int(value), cap)
    try:
        from datetime import UTC, datetime
        from email.utils import parsedate_to_datetime

        delta = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        return int(min(max(delta, 1), cap))
    except (TypeError, ValueError):
        return default


def host_allowed(host: str, domain: str, extra: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for d in [domain, *extra]:
        d = d.lower().lstrip(".")
        if host == d or host.endswith("." + d):
            return True
    return False


def ip_is_public(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved
                or a.is_unspecified or (a.version == 6 and a.ipv4_mapped and not ip_is_public(str(a.ipv4_mapped))))


def default_resolver(host: str) -> list[str]:
    try:
        return list({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except socket.gaierror as e:
        raise FetchFailed(f"DNS resolution failed for {host}", code="dns") from e


class FixtureTransport(httpx.BaseTransport):
    """Serves files from backend/fixtures/<root>/ for a fixture source: offline, deterministic, test-only."""

    def __init__(self, root: str):
        base = (FIXTURES_ROOT / root).resolve()
        if FIXTURES_ROOT.resolve() not in base.parents and base != FIXTURES_ROOT.resolve():
            raise FetchBlocked("Fixture root must be inside the fixtures directory", code="fixture_path")
        self.base = base

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/") or "index.html"
        if path.endswith("/"):
            path += "index.html"
        if request.url.query:  # dynamic pages are stored as "<path>@<query>" (e.g. onebook.php@novelid=1)
            q = f"{path}@{request.url.query.decode()}"
            if (self.base / q).is_file():
                path = q
        status_map = self.base / "_status.json"
        if status_map.is_file():  # simulated server responses (403, 429 ...) for policy tests
            import json

            rule = json.loads(status_map.read_text()).get(path)
            if rule:
                return httpx.Response(rule["status"], headers=rule.get("headers", {}), text=rule.get("text", ""))
        f = (self.base / path).resolve()
        if self.base not in f.parents or not f.is_file():
            return httpx.Response(404, text="not found")
        data = f.read_bytes()
        import hashlib

        etag = '"' + hashlib.sha256(data).hexdigest()[:32] + '"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        ctype = "text/plain" if f.suffix == ".txt" else "text/html"
        if f.suffix in (".jpg", ".png"):
            ctype = "image/" + f.suffix[1:]
        return httpx.Response(200, content=data, headers={"content-type": ctype, "etag": etag})


class SafeFetcher:
    def __init__(self, *, domain: str, extra_domains: list[str] | None = None, rate_limit_per_minute: int = 20,
                 respect_robots: bool = True, headers: dict | None = None, encoding: str | None = None,
                 block_markers: list[str] | None = None, fixture_root: str | None = None,
                 transport: httpx.BaseTransport | None = None, resolver: Callable[[str], list[str]] | None = None,
                 rate_key: str | None = None, allowed_paths: list[str] | None = None, max_concurrency: int = 1,
                 force_https: bool = False):
        s = get_settings()
        self.force_https = force_https
        self.max_concurrency = max_concurrency
        self.allowed_paths = list(allowed_paths or [])
        self.domain, self.extra = domain, extra_domains or []
        self.rate = rate_limit_per_minute
        self.rate_key = rate_key or domain
        self.respect_robots = respect_robots
        self.encoding = encoding
        self.captcha_markers = list(DEFAULT_BLOCK_MARKERS)
        self.block_markers = list(block_markers or [])  # adapter-configured per-chapter paywall/login markers
        self.fixture = fixture_root is not None
        self.transport = FixtureTransport(fixture_root) if fixture_root else transport
        self.resolver = resolver or default_resolver
        self.headers = {"User-Agent": s.fetch_user_agent, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                        **(headers or {})}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.client = httpx.Client(timeout=s.fetch_timeout_seconds, follow_redirects=False, transport=self.transport,
                                   headers=self.headers)

    @classmethod
    def for_source(cls, source, adapter_config: dict | None = None, **kw) -> "SafeFetcher":
        cfg = adapter_config or {}
        return cls(domain=source.domain, extra_domains=list(source.extra_domains or []),
                   rate_limit_per_minute=source.rate_limit_per_minute, respect_robots=source.respect_robots_txt,
                   headers=dict(source.request_headers or {}), encoding=cfg.get("encoding"),
                   block_markers=cfg.get("blocked_markers"), fixture_root=cfg.get("fixture_root"),
                   force_https=bool(cfg.get("force_https", False)),
                   rate_key=str(source.id), allowed_paths=list(getattr(source, "allowed_paths", None) or []),
                   max_concurrency=int(getattr(source, "max_concurrency", 1) or 1), **kw)

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # -- validation --
    def validate_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise FetchBlocked(f"Scheme not allowed: {parts.scheme}", code="ssrf_scheme")
        host = parts.hostname or ""
        if parts.username or parts.password:
            raise FetchBlocked("Credentials in URL are not allowed", code="ssrf_userinfo")
        if not host_allowed(host, self.domain, self.extra):
            raise FetchBlocked(f"Host {host} is not registered for this source", code="host_not_allowed")
        path = parts.path or "/"
        # robots.txt is always readable: the robots check itself must not be blocked by the path allowlist
        if self.allowed_paths and path != "/robots.txt" and not any(path.startswith(p) for p in self.allowed_paths):
            raise FetchBlocked(f"Path {path} is outside the permitted paths", code="path_not_allowed")
        if self.fixture:
            return
        try:
            ipaddress.ip_address(host)
            ips = [host]
        except ValueError:
            ips = self.resolver(host)
        if not get_settings().fetch_allow_private_hosts:
            bad = [ip for ip in ips if not ip_is_public(ip)]
            if bad:
                raise FetchBlocked(f"Host {host} resolves to non-public address", code="ssrf_private_ip",
                                   details={"ips": bad})

    def robots_allows(self, url: str) -> bool:
        if not self.respect_robots or self.fixture:
            return True
        p = urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                res = self._get(origin + "/robots.txt", check_robots=False, allow_status={404, 410, 401, 403})
                if res.status in (401, 403):
                    rp.disallow_all = True
                elif res.status in (404, 410):
                    rp.allow_all = True
                else:
                    rp.parse(res.text.splitlines())
                self._robots[origin] = rp
            except FetchFailed:
                self._robots[origin] = None  # unreachable robots.txt: treat as no restrictions (RFC 9309)
        rp = self._robots[origin]
        return True if rp is None else rp.can_fetch(self.headers["User-Agent"], url)

    # -- fetching --
    def get(self, url: str, validators: dict | None = None) -> FetchResult:
        """GET with policy checks. `validators` ({"etag", "last_modified"}) makes it a conditional request:
        an unchanged page returns status 304 (FetchResult.not_modified) with no body."""
        return self._get(url, check_robots=True, validators=validators)

    def _get(self, url: str, *, check_robots: bool, allow_status: set[int] | None = None,
             validators: dict | None = None) -> FetchResult:
        s = get_settings()
        if check_robots and not self.robots_allows(url):
            raise FetchBlocked(f"robots.txt disallows {url}", code="robots_disallowed")
        redirects: list[str] = []
        if self.force_https and url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        current = url
        for _ in range(s.fetch_max_redirects + 1):
            self.validate_url(current)
            if not self.fixture:
                wait_for_slot(self.rate_key, self.rate)
            t0 = time.monotonic()
            cond = {}
            if validators and current == url:
                if validators.get("etag"):
                    cond["If-None-Match"] = validators["etag"]
                if validators.get("last_modified"):
                    cond["If-Modified-Since"] = validators["last_modified"]
            try:
                with host_slot(self.rate_key, self.max_concurrency), \
                        self.client.stream("GET", current, headers=cond) as r:
                    if r.is_redirect and r.status_code != 304:
                        loc = r.headers.get("location")
                        if not loc:
                            raise FetchFailed("Redirect without location", code="bad_redirect", retryable=False)
                        redirects.append(current)
                        current = urljoin(current, loc)
                        continue
                    body = b""
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > s.fetch_max_bytes:
                            raise FetchFailed(f"Response exceeds {s.fetch_max_bytes} bytes", code="too_large",
                                              retryable=False)
                    status, headers = r.status_code, r.headers
            except httpx.TimeoutException as e:
                raise FetchFailed(f"Timeout fetching {current}", code="timeout") from e
            except httpx.HTTPError as e:
                raise FetchFailed(f"Network error fetching {current}: {e}", code="network") from e
            latency = int((time.monotonic() - t0) * 1000)
            if status == 304 and cond:
                return FetchResult(url, current, 304, "", "", latency, b"", redirects,
                                   etag=headers.get("etag") or validators.get("etag"),
                                   last_modified=headers.get("last-modified") or validators.get("last_modified"))
            if allow_status and status in allow_status:
                return FetchResult(url, current, status, "", "", latency, b"", redirects)
            if status in (401, 402, 403, 451):
                raise FetchBlocked(f"Access restricted (HTTP {status}) at {current}; not bypassing",
                                   code=f"access_restricted_{status}")
            if status == 429:
                raise FetchFailed(f"HTTP 429 (rate limited) at {current}", code="http_429", retryable=True,
                                  details={"retry_after": parse_retry_after(headers.get("retry-after"))})
            if status >= 500:
                raise FetchFailed(f"HTTP {status} at {current}", code=f"http_{status}", retryable=True)
            if status == 404:
                raise FetchFailed(f"HTTP 404 at {current}", code="http_404", retryable=False)
            if status != 200:
                raise FetchFailed(f"HTTP {status} at {current}", code=f"http_{status}", retryable=False)
            text, enc = self._decode(body, headers.get("content-type", ""))
            low = text[:20000].lower()
            for m in self.captcha_markers:
                if m.lower() in low:
                    raise FetchBlocked(f"CAPTCHA/anti-bot marker '{m}' found at {current}; source paused, "
                                       "no bypass attempted", code="captcha_detected")
            for m in self.block_markers:
                if m.lower() in low:
                    # the page itself is kept (in memory only) so navigation links can still be read
                    raise FetchBlocked(f"Blocking marker '{m}' found at {current} (captcha/login/paywall); "
                                       "task stopped", code="blocked_marker",
                                       details={"final_url": current, "html": text[:300000]})
            return FetchResult(url, current, status, text, enc, latency, body, redirects,
                               etag=headers.get("etag"), last_modified=headers.get("last-modified"))
        raise FetchFailed("Too many redirects", code="too_many_redirects", retryable=False)

    def _decode(self, body: bytes, content_type: str) -> tuple[str, str]:
        if self.encoding:
            return body.decode(self.encoding, errors="replace"), self.encoding
        if "charset=" in content_type.lower():
            enc = content_type.lower().split("charset=")[-1].split(";")[0].strip()
            try:
                return body.decode(enc), enc
            except (LookupError, UnicodeDecodeError):
                pass
        head = body[:2048].lower()
        for enc in ("gbk", "gb2312", "gb18030", "big5", "utf-8"):
            if f"charset={enc}".encode() in head or f'charset="{enc}"'.encode() in head:
                e = "gb18030" if enc in ("gbk", "gb2312") else enc
                return body.decode(e, errors="replace"), e
        try:
            return body.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            best = from_bytes(body).best()
            enc = best.encoding if best else "gb18030"
            return body.decode(enc, errors="replace"), enc
