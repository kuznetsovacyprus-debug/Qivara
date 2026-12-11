"""Transport for QIVARA_INTEGRATION_API.md: request signing, the Drama client (pull + push) and the inbox.

Signature: HMAC-SHA256(secret, "{timestamp}\\n{METHOD}\\n{path_with_query}\\n{sha256_hex(body)}") as hex in
X-Qivara-Signature, unix seconds in X-Qivara-Timestamp, bearer token in Authorization. Window 300 s.
"""
import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import FactoryError, ValidationFailed
from app.core.logging import get_logger
from app.models import InboundEvent
from app.models.base import utcnow
from app.services import outbox

log = get_logger(__name__)

WINDOW_SECONDS = 300
SCHEMA_VERSION = 1
INBOUND_TYPES = ("drama.upserted", "drama.archived", "drama.popularity.observed", "link.reviewed",
                 "analytics.daily", "edition.published", "edition.unpublished",
                 "media.asset.upserted", "media.asset.rights_changed", "media.asset.removed", "media.search.completed")
PUSH_TYPES = ("work.upserted", "work.link.updated", "work.availability.changed", "work.source_search.updated",
              "premiere.plan.updated", "media.asset.analyzed", "media.asset.contributed")


class AuthFailed(FactoryError):
    code = "auth_failed"


def body_hash(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def sign(secret: str, ts: str, method: str, path: str, body: bytes) -> str:
    msg = f"{ts}\n{method.upper()}\n{path}\n{body_hash(body)}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify(headers, method: str, path: str, body: bytes, *, token: str | None, secret: str | None,
           now: float | None = None) -> None:
    if not token or not secret:
        raise AuthFailed("integration is not configured")
    auth = headers.get("authorization") or ""
    if not hmac.compare_digest(auth, f"Bearer {token}"):
        raise AuthFailed("bad token")
    ts = headers.get("x-qivara-timestamp") or ""
    try:
        age = abs((now or time.time()) - int(ts))
    except ValueError:
        raise AuthFailed("bad timestamp") from None
    if age > WINDOW_SECONDS:
        raise AuthFailed("timestamp outside the 5 minute window")
    want = sign(secret, ts, method, path, body)
    if not hmac.compare_digest(want, headers.get("x-qivara-signature") or ""):
        raise AuthFailed("bad signature")


def envelope(event_type: str, payload: dict, *, event_id=None, occurred_at=None, correlation_id=None) -> dict:
    return {"schema_version": SCHEMA_VERSION, "event_id": str(event_id or uuid.uuid4()), "event_type": event_type,
            "source_system": "factory", "occurred_at": (occurred_at or utcnow()).isoformat(),
            "correlation_id": str(correlation_id or uuid.uuid4()), "payload": payload}


# ---------------------------------------------------------------- Drama client

class DramaClient:
    """Calls Qivara Drama's /internal/v1. `transport` lets tests use a mock Drama."""

    def __init__(self, base_url: str, token: str, secret: str, transport: httpx.BaseTransport | None = None):
        self.base = base_url.rstrip("/")
        self.token, self.secret = token, secret
        self.http = httpx.Client(timeout=30, transport=transport)

    @classmethod
    def from_settings(cls, transport=None) -> "DramaClient | None":
        s = get_settings()
        if not (s.drama_api_url and s.drama_api_token and s.drama_hmac_secret):
            return None
        return cls(s.drama_api_url, s.drama_api_token, s.drama_hmac_secret, transport or _TRANSPORT)

    def _req(self, method: str, path: str, body: dict | None = None, idem: str | None = None) -> httpx.Response:
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else b""
        ts = str(int(time.time()))
        headers = {"Authorization": f"Bearer {self.token}", "X-Qivara-Timestamp": ts,
                   "X-Qivara-Signature": sign(self.secret, ts, method, path, raw), "Content-Type": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        return self.http.request(method, self.base + path, content=raw or None, headers=headers)

    def list_dramas(self, updated_since: str | None = None, cursor: str | None = None, limit: int = 100) -> dict:
        q = f"/internal/v1/dramas?limit={limit}"
        if updated_since:
            q += f"&updated_since={updated_since}"
        if cursor:
            q += f"&cursor={cursor}"
        r = self._req("GET", q)
        r.raise_for_status()
        return r.json()

    def request_media_search(self, body: dict) -> int:
        r = self._req("POST", "/internal/v1/media/search-requests", body, idem=body["request_id"])
        if r.status_code in (200, 202):
            return r.status_code
        raise FactoryError(f"Drama answered {r.status_code}", code=f"http_{r.status_code}",
                           retryable=r.status_code in (429, 500, 502, 503, 504))

    def list_media(self, drama_id: str | None = None, work_id: str | None = None, updated_since: str | None = None,
                   cursor: str | None = None, limit: int = 100) -> dict:
        from urllib.parse import urlencode

        q = {k: v for k, v in {"drama_id": drama_id, "work_id": work_id, "updated_since": updated_since,
                               "cursor": cursor, "limit": limit}.items() if v}
        r = self._req("GET", "/internal/v1/media?" + urlencode(q))
        r.raise_for_status()
        return r.json()

    def media_download_url(self, media_asset_id: str) -> dict:
        r = self._req("GET", f"/internal/v1/media/{media_asset_id}/download-url")
        r.raise_for_status()
        return r.json()

    def send_event(self, env: dict) -> int:
        r = self._req("POST", "/internal/v1/events", env, idem=env["event_id"])
        if r.status_code in (200, 202):
            return r.status_code
        raise FactoryError(f"Drama answered {r.status_code}", code=f"http_{r.status_code}",
                           retryable=r.status_code in (429, 500, 502, 503, 504))


_TRANSPORT: httpx.BaseTransport | None = None  # tests install a mock Drama here


def set_transport(t: httpx.BaseTransport | None) -> None:
    global _TRANSPORT
    _TRANSPORT = t


# ---------------------------------------------------------------- inbox

def accept(db: Session, env: dict, source_system: str = "drama") -> tuple[InboundEvent, int]:
    """Store an inbound event. Returns (event, http status): 202 new, 200 duplicate. 409 / 400 raise."""
    if not isinstance(env, dict) or env.get("schema_version") != SCHEMA_VERSION:
        raise ValidationFailed("schema_version 1 expected", code="invalid_schema")
    et = env.get("event_type")
    if et not in INBOUND_TYPES:
        raise ValidationFailed(f"unknown event_type {et}", code="unknown_event_type")
    try:
        eid = uuid.UUID(str(env.get("event_id")))
    except ValueError:
        raise ValidationFailed("event_id must be a UUID", code="invalid_event_id") from None
    if not isinstance(env.get("payload"), dict):
        raise ValidationFailed("payload must be an object", code="invalid_payload")
    digest = hashlib.sha256(json.dumps(env["payload"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    old = db.get(InboundEvent, eid)
    if old is not None:
        if old.payload_sha256 != digest:
            raise ValidationFailed("same event_id with a different payload", code="conflict")
        return old, 200
    ev = InboundEvent(event_id=eid, source_system=env.get("source_system") or source_system, event_type=et,
                      payload=env["payload"], payload_sha256=digest, status="accepted", attempts=0,
                      received_at=utcnow())
    db.add(ev)
    db.flush()
    from app.services.jobs import engine

    engine.enqueue(db, "integration.process_inbound", {"event_id": str(eid)}, idempotency_key=f"inbound:{eid}",
                   priority=60, created_by=f"integration:{ev.source_system}")
    return ev, 202


def process(db: Session, event_id) -> str:
    from app.services.adaptation import handlers

    ev = db.get(InboundEvent, event_id)
    if ev is None or ev.status != "accepted":
        return "skipped"
    ev.attempts += 1
    try:
        handlers.HANDLERS[ev.event_type](db, ev.payload)
    except ValidationFailed as e:  # bad data: reject, do not retry
        ev.status, ev.error_code, ev.error, ev.processed_at = "rejected", e.code, str(e)[:1000], utcnow()
        return "rejected"
    ev.status, ev.processed_at = "processed", utcnow()
    return "processed"


def status(db: Session, event_id) -> dict | None:
    ev = db.get(InboundEvent, event_id)
    if ev is None:
        return None
    return {"event_id": str(ev.event_id), "status": ev.status, "error_code": ev.error_code,
            "retryable": False if ev.status == "rejected" else None,
            "updated_at": (ev.processed_at or ev.received_at).isoformat()}


# ---------------------------------------------------------------- push to Drama (outbox consumer)

@outbox.consumer("qivara_drama", *PUSH_TYPES)
def push_to_drama(db: Session, ev) -> None:
    client = DramaClient.from_settings()
    if client is None:
        return  # integration off: nothing to send ("Refresh All Adaptation Links" re-sends once configured)
    payload = {k: v for k, v in (ev.payload or {}).items()
               if k not in ("event_id", "event_type", "schema_version", "occurred_at")}
    occurred = datetime.fromisoformat(ev.payload["occurred_at"]) if ev.payload.get("occurred_at") else ev.created_at
    client.send_event(envelope(ev.event_type, payload, event_id=ev.event_id, occurred_at=occurred.astimezone(UTC)))


def recent_inbound(db: Session, limit: int = 50) -> list[dict]:
    rows = db.scalars(select(InboundEvent).order_by(InboundEvent.received_at.desc()).limit(limit)).all()
    return [{"event_id": str(r.event_id), "event_type": r.event_type, "status": r.status, "error": r.error,
             "received_at": r.received_at.isoformat()} for r in rows]
