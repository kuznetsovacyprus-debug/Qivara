"""Qivara Core event integration (spec §11).

Events go through the existing transactional outbox (services/outbox.py): written in the same transaction as the
change, delivered with retries and dead-lettering, one receipt per (consumer, event) so redelivery never repeats
work. Consumers here only translate events into jobs (services/jobs) with idempotency keys; the heavy work runs in
jobs with their own retries, so a failure in Drama processing never blocks Factory and vice versa.

Loop protection: every Core event carries `hops`; an event caused by another event carries hops + 1, and events
with hops >= MAX_HOPS are recorded but trigger nothing. Match jobs are keyed by a fingerprint of the data they
read, so the same data never re-runs the same match.
"""
import hashlib
import json

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import OutboxEvent
from app.services import outbox
from app.services.outbox import consumer

log = get_logger(__name__)
MAX_HOPS = 4
CONSUMER = "qivara_core.integration"


def emit(db: Session, event_type: str, aggregate_type: str, aggregate_id, payload: dict, hops: int = 0):
    return outbox.emit(db, event_type, aggregate_type, aggregate_id, {**payload, "hops": hops})


def fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _enqueue(db: Session, job_type: str, payload: dict, key: str, priority: int = 120) -> None:
    from app.services.jobs import engine

    job, created = engine.enqueue(db, job_type, payload, idempotency_key=key[:300], priority=priority,
                                  created_by="event")
    if created:
        db.flush()


@consumer(CONSUMER, "novel.discovered", "novel.imported", "novel.metadata.updated", "novel.translation.started",
          "novel.translation.completed", "novel.published", "drama.updated", "drama.discovered", "drama.imported",
          "drama.metadata.updated", "drama.popularity.updated", "drama.release.announced",
          "adaptation.candidate.found", "adaptation.confirmed", "adaptation.rejected")
def handle(db: Session, ev: OutboxEvent) -> None:
    p = ev.payload or {}
    hops = int(p.get("hops") or 0)
    if hops >= MAX_HOPS:
        log.warning("core_event_hop_limit", event_type=ev.event_type, event_id=str(ev.event_id), hops=hops)
        return
    nxt = hops + 1
    t = ev.event_type
    if t == "novel.discovered" and p.get("candidate_id"):
        _enqueue(db, "core.sync_factory_object", {"candidate_id": p["candidate_id"], "hops": nxt},
                 f"core.sync:candidate:{p['candidate_id']}:{ev.event_id}")
    elif t == "novel.imported" and p.get("novel_id"):
        _enqueue(db, "core.sync_factory_object", {"novel_id": p["novel_id"], "hops": nxt},
                 f"core.sync:novel:{p['novel_id']}:{ev.event_id}")
    elif t == "novel.metadata.updated" and p.get("work_id"):
        _enqueue(db, "core.match_work", {"work_id": p["work_id"], "hops": nxt, "reason": t},
                 f"core.match_work:{p['work_id']}:meta:{ev.event_id}")
    elif t in ("novel.translation.started", "novel.translation.completed", "novel.published") and p.get("work_id"):
        _enqueue(db, "core.refresh_work", {"work_id": p["work_id"], "event": t, "locale": p.get("locale"), "hops": nxt},
                 f"core.refresh_work:{p['work_id']}:{ev.event_id}", priority=110)
    elif t in ("drama.imported", "drama.metadata.updated") and p.get("drama_id"):
        _enqueue(db, "core.match_drama", {"drama_id": p["drama_id"], "hops": nxt, "reason": t},
                 f"core.match_drama:{p['drama_id']}:{ev.event_id}")
    elif t == "drama.updated" and p.get("drama_id"):  # Factory drama intelligence record (announced adaptations)
        _enqueue(db, "core.match_announcement", {"drama_adaptation_id": p["drama_id"], "hops": nxt},
                 f"core.match_announcement:{p['drama_id']}:{ev.event_id}")
    elif t in ("drama.popularity.updated", "drama.release.announced", "adaptation.confirmed",
               "adaptation.rejected") and (p.get("work_ids") or p.get("work_id")):
        for wid in p.get("work_ids") or [p["work_id"]]:
            _enqueue(db, "core.priority", {"work_id": wid, "hops": nxt},
                     f"core.priority:{wid}:{ev.event_id}", priority=150)
    # drama.discovered / adaptation.candidate.found: informational (queues are read from the registry)
