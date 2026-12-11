"""Embed URL checks: HTTPS only, provider allowlist, no credentials, no IP literals, no private hosts.

Used both for adapter output and for admin-entered URLs (SSRF guard: the server never fetches an embed URL,
but URLs entered by admins are still validated so they cannot point the public player at internal hosts)."""
import ipaddress
from urllib.parse import urlsplit

from app.core.errors import ValidationFailed


def host_in(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for d in allowed:
        d = d.lower().lstrip(".").rstrip(".")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def validate_embed_url(url: str, allowed_hosts: list[str]) -> str:
    if not url or len(url) > 1000:
        raise ValidationFailed("embed URL missing or too long", code="embed_url_invalid")
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise ValidationFailed("embed URL must use https", code="embed_url_scheme")
    if parts.username or parts.password:
        raise ValidationFailed("embed URL must not contain credentials", code="embed_url_credentials")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValidationFailed("embed URL has no host", code="embed_url_invalid")
    try:
        ipaddress.ip_address(host)
        raise ValidationFailed("embed URL must use a host name, not an IP address", code="embed_url_ip")
    except ValueError:
        pass
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        raise ValidationFailed("embed URL points to an internal host", code="embed_url_internal")
    if parts.port not in (None, 443):
        raise ValidationFailed("embed URL must use the default https port", code="embed_url_port")
    if not host_in(host, allowed_hosts):
        raise ValidationFailed(f"host {host} is not in the provider's embed allowlist", code="embed_host_not_allowed")
    return parts.geturl()


def frame_src_allowlist(providers) -> list[str]:
    """CSP frame-src entries for enabled providers (stage 3 public player)."""
    out: set[str] = set()
    for p in providers:
        if p.enabled:
            for h in p.allowed_embed_hosts or []:
                out.add(f"https://{h.lstrip('.')}")
    return sorted(out)
