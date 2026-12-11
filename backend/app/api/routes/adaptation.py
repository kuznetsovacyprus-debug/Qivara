"""Adaptation-First admin API (/api/v1/adaptation) and the internal integration API for Qivara Drama and the
Website (/internal/v1, bearer token + HMAC signature, see QIVARA_INTEGRATION_API.md)."""
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import (
    BatchOperation,
    ClusterMember,
    Collection,
    CollectionItem,
    ContentCluster,
    DramaAdaptation,
    OutboxEvent,
    PremierePlan,
    SignalObservation,
)
from app.models.base import utcnow
from app.services import audit, settings_store
from app.services.adaptation import batch, clusters, integration, premiere, priority, source_search, views
from app.services.adaptation import pipeline as ap
from app.services.audit import Actor

router = APIRouter(prefix="/api/v1/adaptation", tags=["adaptation"])
internal = APIRouter(prefix="/internal/v1", tags=["integration"])

SETTING_KEYS = ("adaptation_first_enabled", "adaptation_priority_weights", "adaptation_queue_match_statuses",
                "general_queue_factor", "priority_coverage_floor", "priority_recompute_hours", "trending_window_days",
                "recent_release_days", "classic_min_age_days", "source_search_retry_hours",
                "source_search_ai_enabled", "source_search_ai_max_cost_per_drama", "prep_chapters_per_day",
                "prep_qa_buffer_days", "prep_publish_lead_days", "batch_items_per_step", "website_base_url",
                "drama_base_url")


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if isinstance(e, NotFound) else 409 if e.code == "conflict" else 400,
                         {"code": e.code, "message": str(e)})


def _work(db: Session, wid) -> ContentCluster:
    c = db.get(ContentCluster, wid)
    if c is None:
        raise HTTPException(404, "work not found")
    return c


def _drama(db: Session, did) -> DramaAdaptation:
    d = db.get(DramaAdaptation, did)
    if d is None:
        raise HTTPException(404, "drama not found")
    return d


def work_out(db: Session, c: ContentCluster, full: bool = False) -> dict:
    o = {**clusters.public(db, c), "priority_computed": c.priority, "priority_coverage": c.priority_coverage,
         "priority_effective": c.priority_effective, "manual_priority": c.manual_priority,
         "manual_priority_note": c.manual_priority_note, "translation_approval": c.translation_approval,
         "collections": [x.slug for x in clusters.collections_of(db, c)],
         "candidate_id": str(c.candidate_id) if c.candidate_id else None}
    if full:
        o["priority_breakdown"] = c.priority_breakdown
        o["members"] = [{"kind": m.kind, "system": m.system, "ref_type": m.ref_type, "ref_id": m.ref_id,
                         "locale": m.locale, "status": m.status, "url": m.url, "title": m.title, "meta": m.meta}
                        for m in db.scalars(select(ClusterMember).where(ClusterMember.cluster_id == c.id)).all()]
        o["premiere_plans"] = [{"drama_id": str(p.drama_id), "status": p.status, "plan": p.plan, "history": p.history}
                               for p in db.scalars(select(PremierePlan).where(PremierePlan.cluster_id == c.id)).all()]
        o["seo"] = views.seo(db, c)
        o["analytics"] = views.analytics(db, c)
    return o


# ---------------------------------------------------------------- settings

@router.get("/settings")
def get_settings_(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    s = get_settings()
    return {"settings": {k: settings_store.get(db, k) for k in SETTING_KEYS},
            "integration": {"drama_configured": bool(s.drama_api_url and s.drama_api_token and s.drama_hmac_secret),
                            "drama_inbound_configured": bool(s.drama_inbound_token and s.drama_hmac_secret),
                            "website_inbound_configured": bool(s.website_inbound_token and s.website_hmac_secret)}}


@router.put("/settings")
def put_settings(body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    bad = [k for k in body if k not in SETTING_KEYS]
    if bad:
        raise HTTPException(400, f"unknown settings: {', '.join(bad)}")
    if "adaptation_priority_weights" in body:
        w = body["adaptation_priority_weights"]
        if set(w) != set(priority.DEFAULT_WEIGHTS) or any(float(v) < 0 for v in w.values()):
            raise HTTPException(400, f"weights need exactly {', '.join(priority.DEFAULT_WEIGHTS)} (>= 0)")
    for k, v in body.items():
        settings_store.set_value(db, k, v, by=actor.label)
    audit.record(db, actor, "adaptation.settings", None, None, body)
    priority.recompute_all(db)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- pipeline / discovery

@router.get("/pipeline")
def pipeline_table(collection: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return views.pipeline_table(db, collection)


@router.get("/sections")
def section_counts(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return views.counts(db)


@router.get("/sections/{name}")
def section(name: str, limit: int = 100, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    try:
        return views.section(db, name, min(limit, 500))
    except FactoryError as e:
        raise _err(e) from e


@router.get("/works")
def works(queue: str | None = None, collection: str | None = None, limit: int = 200, actor: Actor = Depends(viewer),
          db: Session = Depends(get_db)):
    rows = db.scalars(select(ContentCluster)).all()
    if queue:
        rows = [c for c in rows if c.priority_queue == queue]
    if collection:
        col = db.scalar(select(Collection).where(Collection.slug == collection))
        ids = set(db.scalars(select(CollectionItem.cluster_id).where(CollectionItem.collection_id == col.id)).all()) if col else set()
        rows = [c for c in rows if c.id in ids]
    rows.sort(key=lambda c: (c.manual_priority is None, -(clusters.effective_priority(c) or -1)))
    return [work_out(db, c) for c in rows[:min(limit, 1000)]]


@router.get("/works/{wid}")
def work(wid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return work_out(db, _work(db, wid), full=True)


class PriorityIn(BaseModel):
    manual_priority: float | None = None
    note: str | None = None


@router.put("/works/{wid}/priority")
def set_priority(wid: uuid.UUID, body: PriorityIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    c = _work(db, wid)
    try:
        priority.set_manual(db, c, body.manual_priority, body.note, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "work.priority", "content_cluster", c.id, body.model_dump())
    clusters.refresh(db, c, reason="manual priority")
    db.commit()
    return work_out(db, c)


class ApprovalIn(BaseModel):
    locale: str
    max_chapters: int | None = Field(None, ge=0)  # None or 0 withdraws the approval


@router.put("/works/{wid}/translation-approval")
def translation_approval(wid: uuid.UUID, body: ApprovalIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Owner's go-ahead for paid translation of this work in one locale, up to max_chapters.
    'Start Approved Translations' queues only what is approved here, within rights and spend caps."""
    c = _work(db, wid)
    if body.locale not in clusters.LOCALES:
        raise HTTPException(400, "locale must be en or ru")
    appr = dict(c.translation_approval or {})
    if body.max_chapters:
        appr[body.locale] = {"max_chapters": body.max_chapters, "approved_by": actor.label, "at": utcnow().isoformat()}
    else:
        appr.pop(body.locale, None)
    c.translation_approval = appr
    audit.record(db, actor, "work.translation_approval", "content_cluster", c.id, body.model_dump())
    db.commit()
    return work_out(db, c)


class MemberIn(BaseModel):
    kind: str
    system: str
    ref_type: str
    ref_id: str
    locale: str | None = None
    status: str = "active"
    url: str | None = None
    title: str | None = None
    meta: dict = {}


@router.post("/works/{wid}/members")
def add_member(wid: uuid.UUID, body: MemberIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    c = _work(db, wid)
    try:
        m = clusters.add_member(db, c, body.kind, body.system, body.ref_type, body.ref_id, locale=body.locale,
                                status=body.status, url=body.url, title=body.title, meta=body.meta)
    except FactoryError as e:
        raise _err(e) from e
    clusters.refresh(db, c, reason=f"member {body.kind}")
    db.commit()
    return {"id": str(m.id)}


@router.get("/works/{wid}/seo")
def seo(wid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return views.seo(db, _work(db, wid))


@router.get("/works/{wid}/crosslinks")
def crosslinks(wid: uuid.UUID, locale: str = "en", actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return views.crosslinks(db, _work(db, wid), locale)


@router.get("/works/{wid}/estimate")
def estimate(wid: uuid.UUID, chapters: int | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return premiere.estimate(db, _work(db, wid), chapters)


@router.post("/dramas/{did}/process")
def process(did: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    d = _drama(db, did)
    if d.search_status in ("not_found_yet", "needs_review"):
        d.next_search_at = None
    steps = ap.process_drama(db, d, actor.label)
    db.commit()
    return steps


class SourceIn(BaseModel):
    original_screenplay: bool = False
    novel_title_zh: str | None = None
    author_zh: str | None = None
    url: str | None = None
    credits_checked: bool = False  # the editor checked official credits naming the novel and author


@router.post("/dramas/{did}/source")
def set_source(did: uuid.UUID, body: SourceIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    d = _drama(db, did)
    try:
        source_search.set_manual(db, d, body.model_dump(), actor.label)
        steps = ap.process_drama(db, d, actor.label, search=False)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "drama.source_set", "drama_adaptation", d.id, body.model_dump())
    db.commit()
    return steps


@router.get("/premieres")
def premieres(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(PremierePlan).order_by(PremierePlan.premiere_date.nulls_last())).all()
    return [{"drama_id": str(p.drama_id), "work_id": str(p.cluster_id) if p.cluster_id else None, "status": p.status,
             "premiere_date": str(p.premiere_date) if p.premiere_date else None,
             "recommended_start": str(p.recommended_start) if p.recommended_start else None, "plan": p.plan}
            for p in rows]


class SignalIn(BaseModel):
    subject_type: str  # drama | cluster
    subject_id: uuid.UUID
    metric: str
    value: float
    locale: str | None = None
    observed_at: str | None = None
    source_url: str | None = None


@router.post("/signals")
def add_signal(body: SignalIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Record an observed metric (e.g. search volume from a keyword tool, a ranking). Never estimated values."""
    if body.subject_type not in ("drama", "cluster"):
        raise HTTPException(400, "subject_type must be drama or cluster")
    from datetime import datetime

    db.add(SignalObservation(subject_type=body.subject_type, subject_id=body.subject_id, metric=body.metric[:60],
                             value=body.value, locale=body.locale, source_url=body.source_url, origin="manual",
                             observed_by=actor.label,
                             observed_at=datetime.fromisoformat(body.observed_at) if body.observed_at else utcnow()))
    db.commit()
    return {"ok": True}


@router.get("/collections")
def collections(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    out = []
    for col in db.scalars(select(Collection)).all():
        n = len(db.scalars(select(CollectionItem.id).where(CollectionItem.collection_id == col.id)).all())
        out.append({"slug": col.slug, "name": col.name, "priority_boost": col.priority_boost, "active": col.active,
                    "works": n})
    return out


class CollectionItemsIn(BaseModel):
    name: str | None = None
    priority_boost: float | None = None
    work_ids: list[uuid.UUID] = []
    drama_ids: list[uuid.UUID] = []


@router.post("/collections/{slug}")
def collection_add(slug: str, body: CollectionItemsIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    default = ap.INITIAL_COLLECTION
    col = clusters.collection(db, slug, body.name or (default[1] if slug == default[0] else slug),
                              body.priority_boost if body.priority_boost is not None
                              else (default[2] if slug == default[0] else 0.0))
    if body.priority_boost is not None:
        col.priority_boost = body.priority_boost
    added = 0
    for wid in body.work_ids:
        added += int(clusters.add_to_collection(db, col, _work(db, wid), actor.label))
    for did in body.drama_ids:
        d = _drama(db, did)
        if d.cluster_id is None:
            ap.process_drama(db, d, actor.label, search=False)
        added += int(clusters.add_to_collection(db, col, db.get(ContentCluster, d.cluster_id), actor.label))
    priority.recompute_all(db)
    db.commit()
    return {"slug": col.slug, "added": added}


# ---------------------------------------------------------------- bulk actions

class BatchIn(BaseModel):
    kind: str
    collection: str | None = None
    ids: list[str] = []
    max_cost: float | None = None


@router.post("/batches")
def create_batch(body: BatchIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    if body.kind in batch.PAID and actor.role != "admin":
        raise HTTPException(403, "paid bulk actions need an admin")
    try:
        if body.kind == "refresh_links":
            batch.pull_from_drama(db, actor.label)
        b = batch.create(db, body.kind, actor.label, {"collection": body.collection, "ids": body.ids} if
                         (body.collection or body.ids) else {}, body.max_cost)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "adaptation.batch", "batch_operation", b.id, body.model_dump())
    db.commit()
    return batch.out(b)


@router.get("/batches")
def list_batches(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [batch.out(b) for b in db.scalars(select(BatchOperation).order_by(BatchOperation.created_at.desc())
                                             .limit(50)).all()]


@router.get("/batches/{bid}")
def get_batch(bid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    b = db.get(BatchOperation, bid)
    if b is None:
        raise HTTPException(404, "batch not found")
    return {**batch.out(b), "items": b.items}


class ControlIn(BaseModel):
    max_cost: float | None = None


@router.post("/batches/{bid}/{action}")
def control_batch(bid: uuid.UUID, action: str, body: ControlIn | None = None, actor: Actor = Depends(operator),
                  db: Session = Depends(get_db)):
    b = db.get(BatchOperation, bid)
    if b is None:
        raise HTTPException(404, "batch not found")
    if action not in ("pause", "resume", "cancel"):
        raise HTTPException(400, "action must be pause, resume or cancel")
    try:
        batch.control(db, b, action, body.max_cost if body else None)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return batch.out(b)


@router.get("/integration")
def integration_status(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    pending = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type.in_(integration.PUSH_TYPES),
                                                   OutboxEvent.status != "delivered")
                         .order_by(OutboxEvent.created_at.desc()).limit(20)).all()
    return {**get_settings_(actor, db)["integration"], "inbound": integration.recent_inbound(db),
            "outbound_pending": [{"event_type": e.event_type, "status": e.status, "attempts": e.attempts,
                                  "error": getattr(e, "last_error", None)} for e in pending]}


# ---------------------------------------------------------------- internal API (Drama / Website)

def _system_creds(system: str) -> tuple[str | None, str | None]:
    s = get_settings()
    if system == "website":
        return s.website_inbound_token, s.website_hmac_secret
    return s.drama_inbound_token, s.drama_hmac_secret


async def service(request: Request) -> tuple[str, bytes]:
    body = await request.body()
    system = (request.headers.get("x-qivara-source") or "drama").lower()
    if system not in ("drama", "website"):
        raise HTTPException(401, "unknown source system")
    token, secret = _system_creds(system)
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    try:
        integration.verify(request.headers, request.method, path, body, token=token, secret=secret)
    except integration.AuthFailed as e:
        raise HTTPException(401, str(e)) from e
    return system, body


@internal.post("/events")
def receive_event(svc: tuple = Depends(service), db: Session = Depends(get_db)):
    system, body = svc
    try:
        env = json.loads(body or b"{}")
        ev, code = integration.accept(db, env, system)
    except json.JSONDecodeError:
        raise HTTPException(400, {"code": "invalid_json"}) from None
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return JSONResponse({"event_id": str(ev.event_id), "status": ev.status}, status_code=code)


@internal.get("/events/{event_id}")
def event_status(event_id: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    st = integration.status(db, event_id)
    if st is None:
        raise HTTPException(404, "unknown event")
    return st


@internal.get("/works")
def internal_works(drama_id: str | None = None, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    if drama_id:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == drama_id))
        if d is None or d.cluster_id is None:
            return {"items": []}
        return {"items": [clusters.public(db, db.get(ContentCluster, d.cluster_id))]}
    return {"items": [clusters.public(db, c) for c in db.scalars(select(ContentCluster)).all()]}


@internal.get("/works/{wid}")
def internal_work(wid: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    return clusters.public(db, _work(db, wid))


@internal.get("/works/{wid}/crosslinks")
def internal_crosslinks(wid: uuid.UUID, locale: str = "en", svc: tuple = Depends(service), db: Session = Depends(get_db)):
    return views.crosslinks(db, _work(db, wid), locale)


@internal.get("/works/{wid}/seo")
def internal_seo(wid: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    return {"items": views.seo(db, _work(db, wid))}


@internal.get("/links")
def internal_links(drama_id: str, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == drama_id))
    if d is None:
        raise HTTPException(404, "unknown drama_id")
    c = db.get(ContentCluster, d.cluster_id) if d.cluster_id else None
    return ap.link_payload(db, d, c)
