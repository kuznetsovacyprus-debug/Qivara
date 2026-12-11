"""Versioned API for Phase 4: translation status, starting translations, the parallel editor."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import ChapterTranslation, Novel, ParagraphAlignment, SourceChapter, TranslationRevision
from app.services import audit
from app.services.audit import Actor
from app.services.translation import pipeline

router = APIRouter(prefix="/api/v1", tags=["translation"])


def _locale(loc: str) -> str:
    if loc not in pipeline.LOCALES:
        raise HTTPException(400, {"code": "invalid_locale", "message": "locale must be ru or en"})
    return loc


def _chapter(db: Session, cid: uuid.UUID) -> SourceChapter:
    ch = db.get(SourceChapter, cid)
    if ch is None:
        raise HTTPException(404, "chapter not found")
    return ch


def rev_out(r: TranslationRevision) -> dict:
    return {"id": str(r.id), "version": r.version, "stage": r.stage, "status": r.status,
            "source_revision": r.source_revision, "title": r.title, "glossary_version": r.glossary_version,
            "knowledge_revision": r.knowledge_revision, "prompt_version": r.prompt_version, "model": r.model,
            "provider": r.provider, "is_mock": r.is_mock, "cost": r.cost, "calls": r.calls, "findings": r.findings,
            "created_by": r.created_by, "created_at": r.created_at.isoformat(),
            "parent_id": str(r.parent_id) if r.parent_id else None}


def ct_out(ct: ChapterTranslation) -> dict:
    return {"locale": ct.locale, "status": ct.status, "reason": ct.reason, "blockers": ct.blockers,
            "source_revision": ct.source_revision, "attempts": ct.attempts,
            "current_revision_id": str(ct.current_revision_id) if ct.current_revision_id else None}


@router.get("/novels/{nid}/translations")
def novel_translations(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if db.get(Novel, nid) is None:
        raise HTTPException(404, "novel not found")
    rows = db.scalars(select(ChapterTranslation).where(ChapterTranslation.novel_id == nid)).all()
    per: dict = {}
    for ct in rows:
        per.setdefault(str(ct.chapter_id), {})[ct.locale] = ct_out(ct)
    chapters = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == nid).order_by(SourceChapter.sequence)).all()
    return {**pipeline.counts(db, nid),
            "chapters": [{"id": str(c.id), "sequence": c.sequence, "title_zh": c.title_zh,
                          "current_revision": c.current_revision, "locales": per.get(str(c.id), {})} for c in chapters]}


class TranslateIn(BaseModel):
    locales: list[str] = ["ru", "en"]
    force: bool = False


def _start(db: Session, ch: SourceChapter, locales: list[str], force: bool, actor: Actor) -> dict:
    queued, states = [], {}
    for loc in locales:
        _locale(loc)
        ct = pipeline.refresh(db, ch, loc)
        names_missing = ct.status == "review_required" and any(b.get("kind") == "name_not_locked" for b in ct.blockers or [])
        can = ct.status == "analyzed" or names_missing or (force and ct.status in ("qa", "editing", "failed", "review_required"))
        if can:
            _, created = pipeline.enqueue_chapter(db, ch, loc, actor.label, force=force)
            if created:
                queued.append(loc)
        states[loc] = {"status": ct.status, "reason": ct.reason}
    return {"queued": queued, "states": states}


@router.post("/chapters/{cid}/translate")
def translate_chapter(cid: uuid.UUID, body: TranslateIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    ch = _chapter(db, cid)
    out = _start(db, ch, body.locales, body.force, actor)
    audit.record(db, actor, "translation.started", "chapter", ch.id, {"locales": out["queued"], "force": body.force})
    db.commit()
    return out


class TranslateRangeIn(TranslateIn):
    from_sequence: int = Field(1, ge=1)
    to_sequence: int = Field(1, ge=1)


@router.post("/novels/{nid}/translate")
def translate_range(nid: uuid.UUID, body: TranslateRangeIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    if body.to_sequence - body.from_sequence > 200:
        raise HTTPException(400, {"code": "range_too_large", "message": "at most 200 chapters per request"})
    chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == nid,
                                                 SourceChapter.sequence.between(body.from_sequence, body.to_sequence))
                     .order_by(SourceChapter.sequence)).all()
    queued = 0
    for ch in chs:
        queued += len(_start(db, ch, body.locales, body.force, actor)["queued"])
    audit.record(db, actor, "translation.started_range", "novel", nid,
                 {"from": body.from_sequence, "to": body.to_sequence, "locales": body.locales, "queued": queued})
    db.commit()
    return {"queued": queued, "chapters": len(chs)}


@router.get("/chapters/{cid}/translations/{locale}")
def chapter_translation(cid: uuid.UUID, locale: str, revision_id: uuid.UUID | None = None,
                        actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    _locale(locale)
    ch = _chapter(db, cid)
    ct = pipeline.refresh(db, ch, locale)
    db.commit()
    _, source = pipeline._source(db, ch)
    rid = revision_id or ct.current_revision_id
    cur = db.get(TranslationRevision, rid) if rid else None
    if cur is not None and (cur.chapter_id != ch.id or cur.locale != locale):
        raise HTTPException(404, "revision not found")
    blocks = []
    if cur is not None:
        blocks = [{"block_id": a.block_id, "text": a.text, "origin": a.origin}
                  for a in db.scalars(select(ParagraphAlignment).where(ParagraphAlignment.revision_id == cur.id)
                                      .order_by(ParagraphAlignment.block_order)).all()]
    revs = db.scalars(select(TranslationRevision).where(TranslationRevision.chapter_id == ch.id,
                                                        TranslationRevision.locale == locale)
                      .order_by(TranslationRevision.version.desc())).all()
    return {**ct_out(ct), "chapter": {"id": str(ch.id), "sequence": ch.sequence, "title_zh": ch.title_zh,
                                      "novel_id": str(ch.novel_id), "current_revision": ch.current_revision},
            "source_blocks": [{"block_id": b["block_id"], "text": b["text"]} for b in source],
            "revision": rev_out(cur) if cur else None, "blocks": blocks, "revisions": [rev_out(r) for r in revs]}


class EditIn(BaseModel):
    blocks: dict[str, str]
    title: str | None = Field(None, max_length=500)


@router.post("/chapters/{cid}/translations/{locale}/edit")
def edit(cid: uuid.UUID, locale: str, body: EditIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    _locale(locale)
    ch = _chapter(db, cid)
    try:
        r = pipeline.save_manual(db, ch.id, locale, body.blocks, actor.label, title=body.title)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, "translation.manual_edit", "translation_revision", r.id,
                 {"locale": locale, "blocks": len(body.blocks), "findings": len(r.findings)})
    db.commit()
    return rev_out(r)
