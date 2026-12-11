"""Illustration Studio admin API (/api/v1/illustration) and the internal media/illustration endpoints for
Drama and the Website (registered on the /internal/v1 router)."""
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.api.routes.adaptation import internal, service
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import (
    CharacterVisual,
    ContentCluster,
    Entity,
    IllustrationProfile,
    IllustrationSlot,
    Job,
    MediaRef,
    Novel,
    SourceChapter,
    VisualSearchRequest,
)
from app.models.illustration import FREQUENCIES, ILLUSTRATION_MODES, SLOT_STATUSES
from app.services import audit, settings_store
from app.services.audit import Actor
from app.services.illustration import (
    bible,
    costs,
    discovery,
    imaging,
    matching,
    media,
    placement,
    sources,
)
from app.services.illustration import pipeline as ip

router = APIRouter(prefix="/api/v1/illustration", tags=["illustration"])

SETTING_KEYS = tuple(k for k in settings_store.DEFAULTS if k.startswith("illustration_") and k != "illustration_media_sources")


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if isinstance(e, NotFound) else 400, {"code": e.code, "message": str(e)})


def _get(db: Session, model, id_, what: str):
    try:
        obj = db.get(model, uuid.UUID(str(id_)))
    except ValueError:
        obj = None
    if obj is None:
        raise HTTPException(404, f"{what} not found")
    return obj


def _cluster(db: Session, novel_id) -> ContentCluster:
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    if c is None:
        raise HTTPException(400, "novel is not part of a work yet (Adaptation-First creates it)")
    return c


def _enqueue(db: Session, job_type: str, payload: dict, by: str, key: str):
    from app.services.jobs import engine

    job, _ = engine.enqueue(db, job_type, payload, idempotency_key=key, priority=60, created_by=by)
    return {"job_id": str(job.id), "status": job.status}


def slot_out(db: Session, s: IllustrationSlot, with_candidates: bool = False) -> dict:
    ref = db.get(MediaRef, s.media_ref_id) if s.media_ref_id else None
    o = {"id": str(s.id), "novel_id": str(s.novel_id), "chapter_id": str(s.chapter_id), "sequence": s.sequence,
         "after_block_id": s.after_block_id, "scene_id": s.scene_id, "purpose": s.purpose, "importance": s.importance,
         "key_event": s.key_event, "event_zh": s.event_zh, "scene": {k: v for k, v in (s.scene or {}).items()
                                                                       if k != "embedding"},
         "characters": s.character_ids, "spoiler_unlock_chapter": s.spoiler_unlock_chapter, "status": s.status,
         "match_type": s.match_type, "match_score": s.match_score, "manual": s.manual, "alt_en": s.alt_en,
         "alt_ru": s.alt_ru, "reviewed_by": s.reviewed_by, "reject_reason": s.reject_reason, "error": s.error,
         "rejections": (s.match_breakdown or {}).get("rejections") or [],
         "best_blocked_by_rights": (s.match_breakdown or {}).get("best_blocked_by_rights"),
         "image": media.public(ref) if ref else None}
    if with_candidates:
        refs = {str(r.id): r for r in db.scalars(select(MediaRef).where(
            MediaRef.id.in_([uuid.UUID(c["media_ref_id"]) for c in s.candidates or []]))).all()} if s.candidates else {}
        o["candidates"] = [{**c, "image": media.public(refs[c["media_ref_id"]]) if c["media_ref_id"] in refs else None}
                           for c in s.candidates or []]
    return o


def profile_out(p: IllustrationProfile) -> dict:
    return {"novel_id": str(p.novel_id), "mode": p.mode, "frequency": p.frequency, "custom_chapters": p.custom_chapters,
            "max_per_chapter": p.max_per_chapter, "key_chapter_max": p.key_chapter_max,
            "target_collection_size": p.target_collection_size, "budget_usd": float(p.budget_usd),
            "style_bible": p.style_bible, "style_bible_version": p.style_bible_version,
            "generation_model_id": str(p.generation_model_id) if p.generation_model_id else None,
            "planned_through_sequence": p.planned_through_sequence}


# ---------------------------------------------------------------- settings and sources

@router.get("/settings")
def get_settings_(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"settings": {k: settings_store.get(db, k) for k in SETTING_KEYS}, "modes": ILLUSTRATION_MODES,
            "frequencies": FREQUENCIES}


@router.put("/settings")
def put_settings(body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    bad = [k for k in body if k not in SETTING_KEYS]
    if bad:
        raise HTTPException(400, f"unknown settings: {', '.join(bad)}")
    for k, v in body.items():
        settings_store.set_value(db, k, v, by=actor.label)
    audit.record(db, actor, "illustration.settings", None, None, body)
    db.commit()
    return {"ok": True}


@router.get("/sources")
def list_sources(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"items": sources.all_sources(db)}


@router.put("/sources/{key}")
def put_source(key: str, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        out = sources.configure(db, key, body, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return out


# ---------------------------------------------------------------- overview and per-novel profile

@router.get("/overview")
def overview(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = []
    for p in db.scalars(select(IllustrationProfile)).all():
        n = db.get(Novel, p.novel_id)
        st = dict(db.execute(select(IllustrationSlot.status, func.count()).where(IllustrationSlot.novel_id == p.novel_id)
                             .group_by(IllustrationSlot.status)).all())
        refs = db.execute(select(func.count(), func.count(MediaRef.analysis))
                          .where(MediaRef.novel_id == p.novel_id, MediaRef.origin != "generated")).one()
        rows.append({**profile_out(p), "title_zh": n.title_zh if n else None, "slots": st, "images_found": refs[0],
                     "images_analyzed": refs[1], "spent": float(costs.novel_total(db, p.novel_id))})
    return {"items": rows}


@router.get("/novels/{nid}")
def novel_detail(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    p = _get(db, IllustrationProfile, nid, "illustration profile")
    n = db.get(Novel, nid)
    return {"profile": profile_out(p), "title_zh": n.title_zh if n else None, "estimate": ip.estimate(db, nid),
            "costs": costs.report(db, nid)}


@router.post("/novels/{nid}/enable")
def enable_novel(nid: uuid.UUID, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    n = _get(db, Novel, nid, "novel")
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == n.id))
    p = ip.ensure_profile(db, n.id, c, adapted=False, by=actor.label)
    bible.ensure_characters(db, n.id, actor.label)
    db.commit()
    return profile_out(p)


@router.put("/novels/{nid}/profile")
def put_profile(nid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    p = _get(db, IllustrationProfile, nid, "illustration profile")
    if "budget_usd" in body and actor.role not in ("admin", "owner"):
        raise HTTPException(403, "only an admin sets illustration budgets")
    if body.get("mode") and body["mode"] not in ILLUSTRATION_MODES:
        raise HTTPException(400, "unknown mode")
    if body.get("frequency") and body["frequency"] not in FREQUENCIES:
        raise HTTPException(400, "unknown frequency")
    for k in ("mode", "frequency", "custom_chapters", "max_per_chapter", "key_chapter_max", "target_collection_size"):
        if k in body:
            setattr(p, k, body[k])
    if "budget_usd" in body:
        p.budget_usd = Decimal(str(body["budget_usd"]))
    if "generation_model_id" in body:
        p.generation_model_id = uuid.UUID(body["generation_model_id"]) if body["generation_model_id"] else None
    if "frequency" in body or "custom_chapters" in body:
        p.planned_through_sequence = 0  # re-plan under the new frequency (approved places are kept)
    p.updated_by = actor.label
    audit.record(db, actor, "illustration.profile", "novel", str(nid), body)
    db.commit()
    return profile_out(p)


@router.put("/novels/{nid}/style-bible")
def put_bible(nid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    p = _get(db, IllustrationProfile, nid, "illustration profile")
    bible.set_bible(db, p, body, actor.label)
    db.commit()
    return profile_out(p)


@router.post("/novels/{nid}/style-bible/build")
def build_bible(nid: uuid.UUID, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    _get(db, IllustrationProfile, nid, "illustration profile")
    try:
        costs.check(db, nid, "visual_bible")
    except FactoryError as e:
        raise _err(e) from e
    out = _enqueue(db, "illustration.build_bible", {"novel_id": str(nid), "by": actor.label}, actor.label,
                   f"bible:{nid}:{uuid.uuid4().hex[:8]}")
    db.commit()
    return out


# ---------------------------------------------------------------- media library / discovery

@router.get("/media")
def list_media(novel_id: uuid.UUID | None = None, lifecycle: str | None = None, kind: str | None = None,
               origin: str | None = None, rights: str | None = None, limit: int = 100, offset: int = 0,
               actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(MediaRef)
    if novel_id:
        q = q.where(MediaRef.novel_id == novel_id)
    if lifecycle:
        q = q.where(MediaRef.lifecycle == lifecycle)
    if kind:
        q = q.where(MediaRef.kind == kind)
    if origin:
        q = q.where(MediaRef.origin == origin)
    if rights:
        q = q.where(MediaRef.rights["status"].astext == rights)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(MediaRef.created_at.desc()).limit(min(limit, 500)).offset(offset)).all()
    return {"total": total, "items": [media.public(r) for r in rows]}


@router.get("/media/{mid}")
def get_media(mid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ref = _get(db, MediaRef, mid, "image")
    used = db.scalars(select(IllustrationSlot).where(IllustrationSlot.media_ref_id == ref.id)).all()
    return {**media.public(ref), "used_in": [slot_out(db, s) for s in used]}


@router.get("/media/{mid}/file")
def media_file(mid: uuid.UUID, thumb: bool = False, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ref = _get(db, MediaRef, mid, "image")
    if not ref.storage_key:
        raise HTTPException(404, "stored by Qivara Drama, not by Factory")
    p = imaging.path_of(ref.storage_key)
    if not p.exists():
        raise HTTPException(404, "file missing")
    return FileResponse(p)


@router.put("/media/{mid}/rights")
def put_rights(mid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    ref = _get(db, MediaRef, mid, "image")
    try:
        media.set_rights(db, ref, body, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return media.public(ref)


@router.post("/media/{mid}/analyze")
def analyze_media(mid: uuid.UUID, force: bool = False, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    ref = _get(db, MediaRef, mid, "image")
    ref.error = None
    out = _enqueue(db, "illustration.analyze", {"media_ref_id": str(ref.id), "force": force}, actor.label,
                   f"analyze:{ref.id}:{uuid.uuid4().hex[:8]}")
    db.commit()
    return out


@router.post("/media/{mid}/reject")
def reject_media(mid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    ref = _get(db, MediaRef, mid, "image")
    media.apply_quality(db, ref, [f"editor:{(body.get('reason') or 'rejected')[:60]}"])
    ref.lifecycle = "rejected"
    media._withdraw(db, ref, "rejected by editor")
    audit.record(db, actor, "illustration.media_rejected", "media_ref", str(ref.id), body)
    db.commit()
    return media.public(ref)


@router.post("/novels/{nid}/media/url")
def add_url(nid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    c = _cluster(db, nid)
    try:
        ref = media.add_from_url(db, c, body.get("url") or "", by=actor.label, page_url=body.get("page_url"),
                                 kind=body.get("kind") or "unknown", caption=body.get("caption"),
                                 rights=body.get("rights"), characters=body.get("characters"))
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return media.public(ref)


@router.post("/novels/{nid}/media/upload")
async def upload(nid: uuid.UUID, file: UploadFile = File(...), page_url: str | None = Form(None),
                 kind: str = Form("unknown"), caption: str | None = Form(None), holder: str | None = Form(None),
                 rights_status: str = Form("discovered"), actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    c = _cluster(db, nid)
    data = await file.read()
    try:
        ref = media.add_interim(db, c, data, adapter="manual", by=actor.label, page_url=page_url, kind=kind,
                                caption=caption, rights={"status": rights_status, "holder": holder})
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return media.public(ref)


@router.post("/novels/{nid}/media/official-gallery")
def official_gallery(nid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    c = _cluster(db, nid)
    try:
        out = media.scan_official_gallery(db, c, body.get("page_url") or "", by=actor.label,
                                          limit=int(body.get("limit") or 40), image_hosts=body.get("image_hosts"),
                                          rights=body.get("rights"))
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return out


@router.get("/searches")
def list_searches(novel_id: uuid.UUID | None = None, status: str | None = None, actor: Actor = Depends(viewer),
                  db: Session = Depends(get_db)):
    q = select(VisualSearchRequest)
    if novel_id:
        c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
        q = q.where(VisualSearchRequest.cluster_id == (c.id if c else None))
    if status:
        q = q.where(VisualSearchRequest.status == status)
    rows = db.scalars(q.order_by(VisualSearchRequest.created_at.desc()).limit(200)).all()
    return {"items": [{"id": str(r.id), "work_id": str(r.cluster_id) if r.cluster_id else None, "drama_id": r.drama_id,
                       "slot_id": str(r.slot_id) if r.slot_id else None, "purpose": r.purpose, "adapter": r.adapter,
                       "queries": r.queries, "status": r.status, "found": r.found, "new_assets": r.new_assets,
                       "cost": float(r.cost or 0), "error": r.error, "created_at": r.created_at.isoformat(),
                       "completed_at": r.completed_at.isoformat() if r.completed_at else None} for r in rows]}


@router.post("/novels/{nid}/discovery")
def start_discovery(nid: uuid.UUID, force: bool = False, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    from app.models import DramaAdaptation

    c = _cluster(db, nid)
    ds = db.scalars(select(DramaAdaptation).where(DramaAdaptation.cluster_id == c.id,
                                                  DramaAdaptation.match_status == "confirmed")).all()
    if not ds:
        raise HTTPException(400, "no confirmed adaptation for this novel")
    out = [discovery.start(db, c, d, by=actor.label, force=force) for d in ds]
    db.commit()
    return {"items": out}


# ---------------------------------------------------------------- characters and locations

@router.get("/novels/{nid}/characters")
def characters(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    out = []
    for e in db.scalars(select(Entity).where(Entity.novel_id == nid, Entity.kind == "character",
                                             Entity.status == "active").order_by(Entity.first_sequence)).all():
        cv = db.get(CharacterVisual, e.id)
        portraits = [media.public(r) for r in db.scalars(select(MediaRef).where(
            MediaRef.id.in_([uuid.UUID(x) for x in (cv.portrait_media_ids or [])]))).all()] if cv else []
        out.append({"entity_id": str(e.id), "name_zh": e.name_zh, "pinyin": e.pinyin,
                    "first_appearance_chapter": e.first_sequence,
                    "drama_character_zh": cv.drama_character_zh if cv else None, "actor": cv.actor if cv else None,
                    "actor_likeness_permitted": cv.actor_likeness_permitted if cv else False,
                    "consistency_prompt": cv.consistency_prompt if cv else None, "portraits": portraits})
    return {"items": out}


@router.put("/characters/{eid}")
def put_character(eid: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    e = _get(db, Entity, eid, "character")
    cv = db.get(CharacterVisual, e.id) or CharacterVisual(entity_id=e.id, novel_id=e.novel_id, portrait_media_ids=[],
                                                          appearance=[], actor_likeness_permitted=False)
    db.add(cv)
    if body.get("actor_likeness_permitted") and actor.role not in ("admin", "owner"):
        raise HTTPException(403, "only an admin records an actor likeness permission")
    for k in ("drama_character_zh", "actor", "actor_likeness_permitted", "portrait_media_ids"):
        if k in body:
            setattr(cv, k, body[k])
    if "consistency_prompt" in body:
        cv.consistency_prompt = bible.scrub(body["consistency_prompt"] or "", [cv.actor]) or None
    cv.updated_by = actor.label
    audit.record(db, actor, "illustration.character", "entity", str(e.id), body)
    db.commit()
    return {"ok": True}


@router.get("/novels/{nid}/characters/{eid}/card")
def character_card(nid: uuid.UUID, eid: uuid.UUID, through: int, locale: str = "ru", actor: Actor = Depends(viewer),
                   db: Session = Depends(get_db)):
    e = _get(db, Entity, eid, "character")
    card = bible.character_card(db, e, through, locale)
    if card is None:
        raise HTTPException(404, "not met yet at this chapter")
    cv = db.get(CharacterVisual, e.id)
    card["portrait_media_ids"] = bible.portraits_ok(db, cv) if cv else []
    return card


@router.get("/novels/{nid}/locations")
def locations(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    places = db.scalars(select(Entity).where(Entity.novel_id == nid, Entity.kind.in_(("location", "place")),
                                             Entity.status == "active").order_by(Entity.first_sequence)).all()
    imgs = db.scalars(select(MediaRef).where(MediaRef.novel_id == nid, MediaRef.lifecycle != "rejected",
                                             MediaRef.kind.in_(("location", "landscape", "palace_scene", "interior")))
                      .limit(300)).all()
    out = []
    for p in places:
        mine = [media.public(r) for r in imgs if matching.sim(p.name_zh, (r.analysis or {}).get("location"))]
        out.append({"entity_id": str(p.id), "name_zh": p.name_zh, "first_sequence": p.first_sequence, "images": mine})
    return {"items": out, "unassigned_images": [media.public(r) for r in imgs
                                               if not any(matching.sim(p.name_zh, (r.analysis or {}).get("location"))
                                                          for p in places)][:100]}


# ---------------------------------------------------------------- planner / chapter matching / queues

@router.get("/novels/{nid}/chapters")
def chapters(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.execute(select(IllustrationSlot.chapter_id, IllustrationSlot.status, func.count())
                      .where(IllustrationSlot.novel_id == nid)
                      .group_by(IllustrationSlot.chapter_id, IllustrationSlot.status)).all()
    per: dict = {}
    for cid, st, n in rows:
        per.setdefault(str(cid), {})[st] = n
    chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == nid).order_by(SourceChapter.sequence)).all()
    return {"items": [{"chapter_id": str(c.id), "sequence": c.sequence, "title_zh": c.title_zh,
                       "has_text": c.current_revision > 0, "slots": per.get(str(c.id), {})} for c in chs]}


@router.get("/chapters/{cid}")
def chapter_slots(cid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ch = _get(db, SourceChapter, cid, "chapter")
    slots = db.scalars(select(IllustrationSlot).where(IllustrationSlot.chapter_id == ch.id)
                       .order_by(IllustrationSlot.created_at)).all()
    return {"chapter_id": str(ch.id), "sequence": ch.sequence, "title_zh": ch.title_zh,
            "slots": [slot_out(db, s, with_candidates=True) for s in slots],
            "placements": placement.chapter_placements(db, ch.id)}


@router.post("/chapters/{cid}/plan")
def plan_chapter(cid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    ch = _get(db, SourceChapter, cid, "chapter")
    try:
        costs.check(db, ch.novel_id, "illustration_planning")
    except FactoryError as e:
        raise _err(e) from e
    out = _enqueue(db, "illustration.plan_chapter", {"chapter_id": str(ch.id), "by": actor.label}, actor.label,
                   f"plan:{ch.id}:{uuid.uuid4().hex[:8]}")
    db.commit()
    return out


@router.get("/slots")
def list_slots(status: str | None = None, novel_id: uuid.UUID | None = None, limit: int = 100,
               actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(IllustrationSlot)
    if status == "rejected":  # Rejected Illustrations: every place where an editor turned an image down
        q = q.where((IllustrationSlot.status == "rejected") | IllustrationSlot.reject_reason.isnot(None))
    elif status:
        if status not in SLOT_STATUSES:
            raise HTTPException(400, "unknown status")
        q = q.where(IllustrationSlot.status == status)
    if novel_id:
        q = q.where(IllustrationSlot.novel_id == novel_id)
    rows = db.scalars(q.order_by(IllustrationSlot.novel_id, IllustrationSlot.sequence).limit(min(limit, 500))).all()
    return {"items": [slot_out(db, s) for s in rows]}


@router.post("/slots/{sid}/{action}")
def slot_action(sid: uuid.UUID, action: str, body: dict | None = None, actor: Actor = Depends(editor),
                db: Session = Depends(get_db)):
    s = _get(db, IllustrationSlot, sid, "illustration place")
    body = body or {}
    try:
        if action == "approve":
            placement.approve(db, s, actor.label)
            out = slot_out(db, s)
        elif action == "reject":
            out = placement.reject(db, s, actor.label, body.get("reason"))
        elif action == "replace":
            placement.replace(db, s, body.get("media_ref_id"), actor.label, body.get("match_type") or "atmospheric")
            out = slot_out(db, s)
        elif action == "rematch":
            s.status, s.error = ("planned" if s.status not in ("approved", "published") else s.status), None
            out = matching.match_slot(db, s, by=actor.label)
        elif action == "research":
            s.targeted_search_id = None
            r = discovery.targeted(db, s, by=actor.label)
            out = {"request_id": str(r.id), "status": r.status} if r else {"status": "no confirmed adaptation"}
        elif action == "generate":
            prof = db.get(IllustrationProfile, s.novel_id)
            costs.check(db, s.novel_id, "image_generation", prof.generation_model_id if prof else None)
            if s.status not in ("needs_generation",):
                s.status = "needs_generation"
            s.error = None
            out = _enqueue(db, "illustration.generate", {"slot_id": str(s.id), "by": actor.label, "force": True},
                           actor.label, f"gen:{s.id}:{uuid.uuid4().hex[:8]}")
        elif action == "skip":
            s.status = "skipped"
            out = slot_out(db, s)
        else:
            raise HTTPException(404, "unknown action")
    except FactoryError as e:
        db.rollback()
        raise _err(e) from e
    db.commit()
    return out


# ---------------------------------------------------------------- costs, rights, failures

@router.get("/costs")
def cost_report(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    from app.models import Collection

    caps = settings_store.get(db, "illustration_collection_budgets") or {}
    return {"novels": [{"novel_id": str(p.novel_id), "title_zh": (db.get(Novel, p.novel_id) or Novel()).title_zh,
                        **costs.report(db, p.novel_id)} for p in db.scalars(select(IllustrationProfile)).all()],
            "collections": [{"slug": c.slug, "name": c.name, "budget": caps.get(c.slug),
                             "spent": float(costs.collection_total(db, c))}
                            for c in db.scalars(select(Collection)).all()]}


@router.get("/rights")
def rights_overview(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    """Rights & Permissions: images chosen or proposed for a place whose rights are not cleared."""
    blocked = []
    for s in db.scalars(select(IllustrationSlot).where(IllustrationSlot.status.in_(
            ("pending_review", "planned", "needs_generation", "skipped")))).all():
        b = (s.match_breakdown or {}).get("best_blocked_by_rights")
        ref = db.get(MediaRef, s.media_ref_id) if s.media_ref_id else None
        if ref is not None and not media.rights_ok(ref)[0]:
            b = {"media_ref_id": str(ref.id), "rights_reason": media.rights_ok(ref)[1]}
        if b:
            r = db.get(MediaRef, uuid.UUID(b["media_ref_id"]))
            blocked.append({"slot": slot_out(db, s), "image": media.public(r) if r else None})
    st = MediaRef.rights["status"].astext.label("st")
    counts = dict(db.execute(select(st, func.count()).group_by(st)).all())
    return {"by_status": counts, "blocked_places": blocked[:200]}


@router.get("/failed")
def failed(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    jobs = db.scalars(select(Job).where(Job.job_type.like("illustration.%"), Job.status.in_(("failed", "dead")))
                      .order_by(Job.created_at.desc()).limit(100)).all()
    return {"jobs": [{"id": str(j.id), "type": j.job_type, "status": j.status, "error": j.last_error,
                      "code": j.last_error_code, "payload": j.payload, "created_at": j.created_at.isoformat()}
                     for j in jobs],
            "images": [media.public(r) for r in db.scalars(select(MediaRef).where(MediaRef.error.isnot(None))
                                                           .limit(100)).all()],
            "places": [slot_out(db, s) for s in db.scalars(select(IllustrationSlot).where(
                IllustrationSlot.error.isnot(None), IllustrationSlot.status != "skipped").limit(100)).all()],
            "searches": list_searches(None, "failed", actor, db)["items"]}


@router.post("/tick")
def run_tick(actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    out = ip.tick(db)
    db.commit()
    return out


# ---------------------------------------------------------------- internal (Drama / Website)

@internal.get("/media/{media_asset_id}/file")
def internal_media_file(media_asset_id: str, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    """Files Factory holds (interim assets offered to Drama, generated art)."""
    ref = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == media_asset_id))
    if ref is None or not ref.storage_key:
        raise HTTPException(404, "unknown asset")
    return FileResponse(imaging.path_of(ref.storage_key))


@internal.get("/chapters/{cid}/illustrations")
def internal_chapter(cid: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    ch = _get(db, SourceChapter, cid, "chapter")
    return {"chapter_id": str(ch.id), "novel_id": str(ch.novel_id), "sequence": ch.sequence,
            "placements": placement.chapter_placements(db, ch.id)}


@internal.get("/characters/{eid}")
def internal_character(eid: uuid.UUID, through: int, locale: str = "ru", svc: tuple = Depends(service),
                       db: Session = Depends(get_db)):
    e = _get(db, Entity, eid, "character")
    card = bible.character_card(db, e, through, locale)
    if card is None:
        raise HTTPException(404, "not met yet at this chapter")
    cv = db.get(CharacterVisual, e.id)
    card["portrait_media_ids"] = bible.portraits_ok(db, cv) if cv else []
    return card
