"""Transactional outbox (Source Intelligence spec §11).

`emit` writes the event in the caller's transaction, so an event exists if and only if the change it describes
was committed. `dispatch_pending` delivers events to registered in-process consumers; each consumer records a
receipt per event, so redelivery never repeats work. Failures retry with backoff and dead-letter after
MAX_ATTEMPTS with a critical alert. Payloads never contain chapter text.
"""
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import ConsumerReceipt, OutboxEvent
from app.models.base import utcnow

log = get_logger(__name__)

SCHEMA_VERSION = 1
MAX_ATTEMPTS = 6
EVENT_TYPES = ("novel.discovered", "novel.imported", "chapter.ingested", "chapter.revised", "source.blocked",
               "adapter.failed", "drama.updated", "rights.expiring", "knowledge.upsert", "knowledge.withdrawn",
               # Qivara Core: Factory <-> Drama integration (services/qcore/events.py)
               "novel.translation.started", "novel.translation.completed", "novel.published",
               "novel.metadata.updated", "drama.discovered", "drama.imported", "drama.metadata.updated",
               "drama.popularity.updated", "drama.release.announced", "adaptation.candidate.found",
               "adaptation.confirmed", "adaptation.rejected",
               # Adaptation-First / QIVARA_INTEGRATION_API.md (Factory -> Drama and other modules)
               "work.upserted", "work.link.updated", "work.availability.changed", "work.source_search.updated",
               "premiere.plan.updated",
               # Illustration Engine (QIVARA_INTEGRATION_API.md §9-10)
               "media.asset.analyzed", "media.asset.contributed", "chapter.illustrations.updated",
               # Immersive Reading / Collector's Edition (§11)
               "edition.manifest.upserted", "chapter.presentation.upserted", "quote.card.upserted")
FORBIDDEN_KEYS = {"content_text", "paragraphs", "text", "raw_html", "content"}
# secrets never travel through events (and so never reach consumers' logs)
SECRET_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "authorization", "credential", "cookie")


def _secret_keys(payload, path: str = "") -> list[str]:
    found = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            if any(part in str(k).lower() for part in SECRET_KEY_PARTS):
                found.append(path + str(k))
            found += _secret_keys(v, f"{path}{k}.")
    elif isinstance(payload, list):
        for v in payload:
            found += _secret_keys(v, path)
    return found


@dataclass
class Consumer:
    name: str
    event_types: tuple[str, ...]
    fn: Callable[[Session, OutboxEvent], None]


CONSUMERS: dict[str, Consumer] = {}


def consumer(name: str, *event_types: str):
    def deco(fn):
        CONSUMERS[name] = Consumer(name, tuple(event_types), fn)
        return fn
    return deco


def _ensure_consumers() -> None:
    from app.services import story_intake  # noqa: F401  (registers the Story Intelligence intake consumer)
    from app.services.adaptation import integration  # noqa: F401  (pushes work events to Qivara Drama)
    from app.services.qcore import events  # noqa: F401  (registers the Qivara Core consumers)


def emit(db: Session, event_type: str, aggregate_type: str, aggregate_id, payload: dict) -> OutboxEvent:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {event_type}")
    bad = FORBIDDEN_KEYS & set(payload)
    if bad:
        raise ValueError(f"event payload must not carry text fields: {sorted(bad)}")
    secret = _secret_keys(payload)
    if secret:
        raise ValueError(f"event payload must not carry secrets: {secret}")
    now = utcnow()
    eid = uuid.uuid4()
    body = {"event_id": str(eid), "event_type": event_type, "schema_version": SCHEMA_VERSION,
            "occurred_at": now.isoformat(), **payload}
    ev = OutboxEvent(event_id=eid, event_type=event_type, schema_version=SCHEMA_VERSION,
                     aggregate_type=aggregate_type, aggregate_id=str(aggregate_id), payload=body, created_at=now,
                     status="pending", attempts=0, next_attempt_at=now)
    db.add(ev)
    return ev


def _deliver(db: Session, ev: OutboxEvent) -> None:
    for c in CONSUMERS.values():
        if ev.event_type not in c.event_types:
            continue
        if db.get(ConsumerReceipt, (c.name, ev.event_id)) is not None:
            continue  # already processed (redelivery)
        with db.begin_nested():
            c.fn(db, ev)
            db.add(ConsumerReceipt(consumer=c.name, event_id=ev.event_id, processed_at=utcnow()))
            db.flush()


def dispatch_pending(db: Session, limit: int = 200) -> dict:
    """Deliver due events in creation order. Call inside a transaction (session_scope)."""
    from app.services import notify

    _ensure_consumers()
    now = utcnow()
    events = db.scalars(select(OutboxEvent).where(
        OutboxEvent.status == "pending",
        or_(OutboxEvent.next_attempt_at.is_(None), OutboxEvent.next_attempt_at <= now))
        .order_by(OutboxEvent.created_at).limit(limit).with_for_update(skip_locked=True)).all()
    out = {"delivered": 0, "failed": 0, "dead": 0}
    for ev in events:
        ev.attempts += 1
        try:
            _deliver(db, ev)
        except Exception as e:  # noqa: BLE001 - consumer failure must not stop the dispatcher
            ev.last_error = f"{type(e).__name__}: {e}"[:2000]
            if ev.attempts >= MAX_ATTEMPTS:
                ev.status = "dead"
                out["dead"] += 1
                notify.alert(db, "critical", "system", f"Event dead-lettered: {ev.event_type}",
                             f"event {ev.event_id} after {ev.attempts} attempts: {ev.last_error[:300]}",
                             dedup_key=f"outbox_dead:{ev.event_id}")
            else:
                delay = min(30 * 2 ** (ev.attempts - 1), 3600) * (0.8 + random.random() * 0.4)
                ev.next_attempt_at = utcnow() + timedelta(seconds=delay)
                out["failed"] += 1
            log.warning("outbox_delivery_failed", event_id=str(ev.event_id), error=ev.last_error)
            continue
        ev.status, ev.delivered_at, ev.last_error = "delivered", utcnow(), None
        out["delivered"] += 1
    return out


def redrive(db: Session, event_id) -> OutboxEvent:
    """Operator action: put a dead-lettered event back in the queue."""
    ev = db.get(OutboxEvent, event_id)
    if ev is None:
        raise LookupError("event not found")
    ev.status, ev.attempts, ev.next_attempt_at = "pending", 0, utcnow()
    return ev
