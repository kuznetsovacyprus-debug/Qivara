"""Versioned API for Phase 3 Story Intelligence: story memory, review queue, glossary and identity lock.

Internal views (entities with Chinese notes, hidden facts, evidence) are for staff only. The public view
(`/knowledge/at`) is the projection a translator or the Website may see at a reading position.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import (
    AnalysisRun,
    Entity,
    EntityAlias,
    EntityLocalization,
    EntityMention,
    Fact,
    Novel,
    ReviewItem,
    StoryIntake,
)
from app.models.base import utcnow
from app.services import audit
from app.services.audit import Actor
from app.services.knowledge import glossary, memory
from app.services.knowledge.projection import knowledge_at

router = APIRouter(prefix="/api/v1", tags=["knowledge"])


def _err(e: FactoryError) -> HTTPException:
    code = getattr(e, "code", "error")
    return HTTPException(404 if isinstance(e, NotFound) or code == "not_found" else 400,
                         {"code": code, "message": str(e)})


def _novel(db: Session, nid: uuid.UUID) -> Novel:
    n = db.get(Novel, nid)
    if n is None:
        raise HTTPException(404, "novel not found")
    return n


def entity_out(e: Entity, locs: dict, aliases: list) -> dict:
    return {"id": str(e.id), "kind": e.kind, "name_zh": e.name_zh, "pinyin": e.pinyin, "gender": e.gender,
            "first_sequence": e.first_sequence, "first_block_order": e.first_block_order, "confidence": e.confidence,
            "status": e.status, "merged_into_id": str(e.merged_into_id) if e.merged_into_id else None,
            "note_zh": e.note_zh, "origin": e.origin,
            "localizations": {loc: {"name": x.canonical_name, "status": x.status, "version": x.version,
                                    "variants": x.variants, "declension": x.declension, "approved_by": x.approved_by}
                              for loc, x in locs.items()},
            "aliases": [{"id": str(a.id), "alias_zh": a.alias_zh, "kind": a.kind, "reveal_sequence": a.reveal_sequence,
                         "review_status": a.review_status, "confidence": a.confidence} for a in aliases]}


def fact_out(f: Fact) -> dict:
    return {"id": str(f.id), "fact_id": str(f.fact_id), "revision": f.revision, "subject_entity_id": str(f.subject_entity_id),
            "predicate": f.predicate, "object_entity_id": str(f.object_entity_id) if f.object_entity_id else None,
            "value": f.value, "is_state": f.is_state, "hidden": f.hidden, "narrative_mode": f.narrative_mode,
            "event_time": f.event_time, "reveal_sequence": f.reveal_sequence, "reveal_block_order": f.reveal_block_order,
            "evidence": f.evidence, "confidence": f.confidence, "review_status": f.review_status, "origin": f.origin,
            "reviewed_by": f.reviewed_by, "knowledge_revision": f.knowledge_revision}


def review_out(r: ReviewItem) -> dict:
    return {"id": str(r.id), "kind": r.kind, "status": r.status, "entity_id": str(r.entity_id) if r.entity_id else None,
            "fact_id": str(r.fact_id) if r.fact_id else None, "chapter_id": str(r.chapter_id) if r.chapter_id else None,
            "details": r.details, "resolution": r.resolution, "resolved_by": r.resolved_by,
            "created_at": r.created_at.isoformat() if r.created_at else None}


@router.get("/novels/{nid}/knowledge")
def overview(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    _novel(db, nid)
    ks = memory.state(db, nid)
    intake = dict(db.execute(select(StoryIntake.status, func.count()).where(StoryIntake.novel_id == nid)
                             .group_by(StoryIntake.status)).all())
    runs = db.scalars(select(AnalysisRun).where(AnalysisRun.novel_id == nid)
                      .order_by(AnalysisRun.created_at.desc()).limit(20)).all()
    db.commit()
    return {"knowledge_revision": ks.knowledge_revision, "glossary_version": ks.glossary_version,
            "analyzed_through_sequence": ks.analyzed_through_sequence, "counts": memory.counts(db, nid),
            "intake": intake,
            "runs": [{"id": str(r.id), "sequence": r.sequence, "source_revision": r.source_revision, "status": r.status,
                      "model": r.model, "is_mock": r.is_mock, "stats": r.stats, "rejected": len(r.rejected_items or []),
                      "error": r.error, "created_at": r.created_at.isoformat()} for r in runs]}


@router.get("/novels/{nid}/knowledge/entities")
def entities(nid: uuid.UUID, status: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    _novel(db, nid)
    stmt = select(Entity).where(Entity.novel_id == nid).order_by(Entity.first_sequence, Entity.first_block_order)
    if status:
        stmt = stmt.where(Entity.status == status)
    ents = db.scalars(stmt).all()
    ids = [e.id for e in ents]
    locs: dict = {}
    for x in db.scalars(select(EntityLocalization).where(EntityLocalization.entity_id.in_(ids),
                                                         EntityLocalization.is_current.is_(True))).all():
        locs.setdefault(x.entity_id, {})[x.locale] = x
    als: dict = {}
    for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id.in_(ids))
                        .order_by(EntityAlias.reveal_sequence)).all():
        als.setdefault(a.entity_id, []).append(a)
    return {"items": [entity_out(e, locs.get(e.id, {}), als.get(e.id, [])) for e in ents]}


@router.get("/novels/{nid}/knowledge/facts")
def facts(nid: uuid.UUID, status: str | None = None, entity_id: uuid.UUID | None = None, limit: int = 500,
          actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    _novel(db, nid)
    stmt = (select(Fact).where(Fact.novel_id == nid, Fact.is_current.is_(True))
            .order_by(Fact.reveal_sequence, Fact.reveal_block_order).limit(min(limit, 2000)))
    if status:
        stmt = stmt.where(Fact.review_status == status)
    if entity_id:
        stmt = stmt.where((Fact.subject_entity_id == entity_id) | (Fact.object_entity_id == entity_id))
    return {"items": [fact_out(f) for f in db.scalars(stmt).all()]}


@router.get("/novels/{nid}/knowledge/at")
def at_position(nid: uuid.UUID, sequence: int, block_order: int | None = None, locale: str = "ru",
                published_through: int | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    """What a reader (or a translator of this chapter) may know at this position: approved, revealed only."""
    _novel(db, nid)
    if locale not in glossary.LOCALES:
        raise HTTPException(400, {"code": "invalid_locale", "message": "locale must be ru or en"})
    return knowledge_at(db, nid, sequence, block_order, locale, published_through)


@router.get("/novels/{nid}/knowledge/review")
def review_items(nid: uuid.UUID, status: str = "open", kind: str | None = None, actor: Actor = Depends(viewer),
                 db: Session = Depends(get_db)):
    _novel(db, nid)
    stmt = select(ReviewItem).where(ReviewItem.novel_id == nid, ReviewItem.status == status).order_by(ReviewItem.created_at)
    if kind:
        stmt = stmt.where(ReviewItem.kind == kind)
    return {"items": [review_out(r) for r in db.scalars(stmt).all()]}


@router.post("/novels/{nid}/knowledge/analyze")
def start_analysis(nid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Queue the next chapter in reading order (the scheduler does this too; this is the manual nudge)."""
    from app.services.jobs import engine

    _novel(db, nid)
    row = memory.next_intake(db, nid)
    if row is None:
        return {"queued": False, "reason": "no chapter ready in reading order"}
    job, created = engine.enqueue(db, "story.analyze_chapter", {"intake_id": str(row.id)},
                                  idempotency_key=f"story.analyze:{row.id}", novel_id=nid, priority=120,
                                  created_by=actor.label)
    audit.record(db, actor, "knowledge.analysis_queued", "novel", nid, {"sequence": row.sequence})
    db.commit()
    return {"queued": created, "job_id": str(job.id), "sequence": row.sequence}


class Decision(BaseModel):
    status: str = Field(pattern="^(approved|rejected|proposed)$")
    note: str | None = None


@router.post("/knowledge/facts/{fact_id}/status")
def fact_status(fact_id: uuid.UUID, body: Decision, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        f = memory.set_fact_status(db, fact_id, body.status, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, f"knowledge.fact_{body.status}", "fact", f.fact_id, {"note": body.note})
    db.commit()
    return fact_out(f)


@router.post("/knowledge/aliases/{aid}/status")
def alias_status(aid: uuid.UUID, body: Decision, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    a = db.get(EntityAlias, aid)
    if a is None:
        raise HTTPException(404, "alias not found")
    a.review_status = body.status
    memory.bump(db, a.novel_id)
    audit.record(db, actor, f"knowledge.alias_{body.status}", "entity_alias", a.id, {"note": body.note})
    db.commit()
    return {"id": str(a.id), "review_status": a.review_status}


class EntityStatus(BaseModel):
    status: str = Field(pattern="^(active|rejected|candidate)$")


@router.post("/knowledge/entities/{eid}/status")
def entity_status(eid: uuid.UUID, body: EntityStatus, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    e = db.get(Entity, eid)
    if e is None:
        raise HTTPException(404, "entity not found")
    if e.status == "merged":
        raise HTTPException(400, {"code": "merged", "message": "entity was merged"})
    e.status = body.status
    memory.bump(db, e.novel_id)
    audit.record(db, actor, f"knowledge.entity_{body.status}", "entity", e.id, None)
    db.commit()
    return {"id": str(e.id), "status": e.status}


class MergeIn(BaseModel):
    keep_id: uuid.UUID
    merge_id: uuid.UUID


@router.post("/knowledge/entities/merge")
def merge(body: MergeIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        keep = memory.merge_entities(db, body.keep_id, body.merge_id, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "knowledge.entities_merged", "entity", keep.id, {"merged": str(body.merge_id)})
    db.commit()
    return {"id": str(keep.id), "merged": str(body.merge_id)}


class LocalizationIn(BaseModel):
    locale: str = Field(pattern="^(ru|en)$")
    name: str | None = Field(None, min_length=1, max_length=300)
    variants: list[str] | None = None
    declension: dict[str, str] | None = None


@router.post("/knowledge/entities/{eid}/localizations/propose")
def propose_name(eid: uuid.UUID, body: LocalizationIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    if not body.name:
        raise HTTPException(400, {"code": "name_required", "message": "name is required"})
    try:
        loc = glossary.propose(db, eid, body.locale, body.name, actor.label, variants=body.variants,
                               declension=body.declension)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "knowledge.name_proposed", "entity", eid, {"locale": body.locale})
    db.commit()
    return {"status": loc.status, "version": loc.version, "name": loc.canonical_name}


@router.post("/knowledge/entities/{eid}/localizations/lock")
def lock_name(eid: uuid.UUID, body: LocalizationIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        loc = glossary.lock(db, eid, body.locale, actor.label, name=body.name, variants=body.variants,
                            declension=body.declension)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "knowledge.name_locked", "entity", eid, {"locale": body.locale, "version": loc.version})
    db.commit()
    return {"status": loc.status, "version": loc.version, "name": loc.canonical_name,
            "glossary_version": memory.state(db, loc.novel_id).glossary_version}


class MentionIn(BaseModel):
    entity_id: uuid.UUID | None = None


@router.post("/knowledge/mentions/{mid}/resolve")
def resolve_mention(mid: uuid.UUID, body: MentionIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(EntityMention, mid)
    if m is None:
        raise HTTPException(404, "mention not found")
    if body.entity_id is not None:
        e = db.get(Entity, body.entity_id)
        if e is None or e.novel_id != m.novel_id:
            raise HTTPException(400, {"code": "invalid_entity", "message": "entity must belong to the same novel"})
    m.entity_id, m.resolution, m.confidence = body.entity_id, "manual" if body.entity_id else "unresolved", 1.0
    memory.bump(db, m.novel_id)
    audit.record(db, actor, "knowledge.mention_resolved", "entity_mention", m.id, None)
    db.commit()
    return {"id": str(m.id), "entity_id": str(m.entity_id) if m.entity_id else None, "resolution": m.resolution}


class ReviewDecision(BaseModel):
    status: str = Field(pattern="^(resolved|dismissed)$")
    resolution: str | None = Field(None, max_length=2000)


@router.post("/knowledge/review/{rid}")
def close_review(rid: uuid.UUID, body: ReviewDecision, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    r = db.get(ReviewItem, rid)
    if r is None:
        raise HTTPException(404, "review item not found")
    r.status, r.resolution, r.resolved_by = body.status, body.resolution, actor.label
    r.updated_at = utcnow()
    audit.record(db, actor, f"knowledge.review_{body.status}", "knowledge_review_item", r.id, None)
    db.commit()
    return review_out(r)


@router.get("/chapters/{cid}/identity-lock")
def identity_lock(cid: uuid.UUID, locale: str = "ru", actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if locale not in glossary.LOCALES:
        raise HTTPException(400, {"code": "invalid_locale", "message": "locale must be ru or en"})
    try:
        out = glossary.identity_lock(db, cid, locale)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()  # a blocked lock records a new_name review item
    return out
