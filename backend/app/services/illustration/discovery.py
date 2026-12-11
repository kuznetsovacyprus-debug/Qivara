"""Drama Visual Discovery: after a novel <-> adaptation link is confirmed, ask Drama's media library for the
adaptation's stills (剧照 queries by Chinese titles, characters, actors) and pull what it already has."""
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CharacterVisual, ContentCluster, DramaAdaptation, IllustrationSlot, VisualSearchRequest
from app.models.base import utcnow
from app.services import settings_store
from app.services.illustration import media, sources


def _titles(d: DramaAdaptation) -> list[str]:
    return [t for t in [d.title_zh, *((d.alt_titles or []) if isinstance(d.alt_titles, list) else [])] if t]


def _send(db: Session, r: VisualSearchRequest, d: DramaAdaptation | None) -> VisualSearchRequest:
    from app.services.adaptation.integration import DramaClient

    src = sources.source(db, "drama_library")
    client = DramaClient.from_settings()
    if client is None or not src["usable"]:
        r.status = "not_configured"
        return r
    body = {"request_id": str(r.id), "drama_id": r.drama_id, "work_id": str(r.cluster_id) if r.cluster_id else None,
            "purpose": "scene" if r.purpose == "scene" else r.purpose, "queries": r.queries,
            "characters": r.characters, "scene_description": r.scene_description, "target_count": r.target_count}
    try:
        client.request_media_search(body)
        r.status, r.sent_at = "sent", utcnow()
        r.cost = src.get("cost_per_request") or 0
    except Exception as e:  # noqa: BLE001 - recorded; retried by the scheduler
        r.status, r.error = "failed", str(e)[:500]
    return r


def start(db: Session, c: ContentCluster, d: DramaAdaptation, *, by: str, force: bool = False) -> dict:
    """Collection-wide discovery for one confirmed adaptation (idempotent within the cache window)."""
    src = sources.source(db, "drama_library")
    window = utcnow() - timedelta(hours=float(src.get("cache_hours") or 168))
    recent = db.scalar(select(VisualSearchRequest).where(
        VisualSearchRequest.cluster_id == c.id, VisualSearchRequest.drama_id == d.external_ref,
        VisualSearchRequest.purpose == "collection", VisualSearchRequest.adapter == "drama_library",
        VisualSearchRequest.status.in_(("sent", "completed")), VisualSearchRequest.created_at >= window))
    if recent is not None and not force:
        return {"request_id": str(recent.id), "status": recent.status, "reused": True}
    cast = [x for x in (d.snapshot or {}).get("cast") or [] if isinstance(x, dict)]
    chars = [x.get("character_zh") for x in cast if x.get("character_zh")][:12]
    actors = [x.get("actor") for x in cast if x.get("actor")][:12]
    r = VisualSearchRequest(id=uuid.uuid4(), cluster_id=c.id, drama_id=d.external_ref, purpose="collection",
                            adapter="drama_library", queries=sources.queries(_titles(d), chars, actors),
                            characters=cast[:12],
                            target_count=int(settings_store.get(db, "illustration_target_images_per_drama") or 200),
                            status="queued", created_by=by, found=0, new_assets=0, cost=0)
    db.add(r)
    _send(db, r, d)
    pulled = media.pull(db, c, drama_id=d.external_ref) if r.status == "sent" else {"status": r.status}
    db.flush()
    return {"request_id": str(r.id), "status": r.status, "queries": len(r.queries), "pulled": pulled}


def targeted(db: Session, slot: IllustrationSlot, *, by: str) -> VisualSearchRequest | None:
    """One extra search for a place nothing fitted: characters of the scene + its description."""
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == slot.novel_id))
    d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.cluster_id == c.id,
                                                DramaAdaptation.match_status == "confirmed")) if c else None
    if d is None:
        return None
    names = []
    for cid in slot.character_ids or []:
        cv = db.get(CharacterVisual, uuid.UUID(cid))
        if cv and cv.drama_character_zh:
            names.append(cv.drama_character_zh)
    scene = (slot.scene or {}).get("visual_zh") or slot.event_zh
    r = VisualSearchRequest(id=uuid.uuid4(), cluster_id=c.id, drama_id=d.external_ref, slot_id=slot.id,
                            purpose="scene", adapter="drama_library",
                            queries=sources.queries(_titles(d)[:1], names, None, (scene or "")[:30])[-(len(names) + 3):],
                            characters=[{"character_zh": n} for n in names], scene_description=scene,
                            target_count=20, status="queued", created_by=by, found=0, new_assets=0, cost=0)
    db.add(r)
    slot.targeted_search_id = r.id
    _send(db, r, d)
    return r


def retry_failed(db: Session, limit: int = 10) -> int:
    n = 0
    for r in db.scalars(select(VisualSearchRequest).where(VisualSearchRequest.status.in_(("failed", "not_configured")),
                                                          VisualSearchRequest.adapter == "drama_library")
                        .order_by(VisualSearchRequest.created_at).limit(limit)).all():
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == r.drama_id))
        before = r.status
        _send(db, r, d)
        n += int(r.status == "sent" and before != "sent")
    return n
