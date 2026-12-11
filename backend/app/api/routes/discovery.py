"""Versioned API for milestone D: discovery candidates, dramas, translation observations, scoring, CSV."""
import uuid
from datetime import date

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import DiscoveryCandidate, DiscoveryScore, DramaAdaptation, Source, TranslationObservation
from app.services import audit, discovery
from app.services.audit import Actor
from app.services.jobs import engine

router = APIRouter(prefix="/api/v1", tags=["discovery"])


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if isinstance(e, NotFound) else 400, {"code": e.code, "message": str(e)})


def cand_out(c: DiscoveryCandidate, full: bool = False) -> dict:
    d = {"id": str(c.id), "title_zh": c.title_zh, "author_zh": c.author_zh, "aliases": c.aliases,
         "source_url": c.source_url, "source_id": str(c.source_id) if c.source_id else None,
         "publication_status": c.publication_status, "chapter_count": c.chapter_count, "genres": c.genres,
         "popularity": c.popularity, "score": c.score, "score_coverage": c.score_coverage,
         "breakdown": c.score_breakdown, "review_status": c.review_status, "review_note": c.review_note,
         "reviewed_by": c.reviewed_by, "novel_id": str(c.novel_id) if c.novel_id else None, "origin": c.origin,
         "conflicts": c.conflicts, "first_seen_at": c.first_seen_at.isoformat(), "last_seen_at": c.last_seen_at.isoformat(),
         "estimated_cost": c.estimated_cost}
    if full:
        d["evidence"] = c.evidence
        d["completeness_evidence"] = c.completeness_evidence
    return d


def drama_out(d: DramaAdaptation) -> dict:
    return {**discovery.drama_public(d), "alt_titles": d.alt_titles, "publisher_url": d.publisher_url,
            "source_novel_title_zh": d.source_novel_title_zh, "source_novel_author_zh": d.source_novel_author_zh,
            "evidence": d.evidence, "history": d.history, "notes": d.notes, "alerts_sent": d.alerts_sent}


def obs_out(o: TranslationObservation) -> dict:
    return {"id": str(o.id), "language": o.language, "url": o.url, "site": o.site, "found": o.found,
            "observed_chapters": o.observed_chapters, "completeness": o.completeness, "confidence": o.confidence,
            "last_update_at": o.last_update_at.isoformat() if o.last_update_at else None,
            "observed_at": o.observed_at.isoformat(), "observed_by": o.observed_by, "notes": o.notes}


@router.get("/discovery")
def list_candidates(status: str | None = None, q: str | None = None, limit: int = 200, actor: Actor = Depends(viewer),
                    db: Session = Depends(get_db)):
    stmt = select(DiscoveryCandidate).order_by(DiscoveryCandidate.score.desc().nulls_last(),
                                               DiscoveryCandidate.last_seen_at.desc()).limit(min(limit, 1000))
    if status:
        stmt = stmt.where(DiscoveryCandidate.review_status == status)
    if q:
        stmt = stmt.where(or_(DiscoveryCandidate.title_zh.contains(q), DiscoveryCandidate.author_zh.contains(q)))
    return {"counts": discovery.counts(db), "weights": discovery.weights(db),
            "items": [cand_out(c) for c in db.scalars(stmt).all()]}


@router.get("/discovery/export.csv")
def export(status: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    data = discovery.export_csv(db, status)
    name = f"qivara-discovery-{date.today().isoformat()}.csv"
    return Response("﻿" + data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


class CandidateIn(BaseModel):
    title_zh: str = Field(min_length=1, max_length=500)
    author_zh: str | None = None
    source_url: str | None = None
    chapter_count: int | None = Field(None, ge=0)
    publication_status: str | None = Field(None, pattern="^(ongoing|completed|hiatus|unknown)$")
    genres: list[str] = []
    popularity: dict[str, int] = {}


@router.post("/discovery", status_code=201)
def add_candidate(body: CandidateIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    obs = body.model_dump()
    if body.source_url:
        from app.services.sources.ingest import source_for_url

        try:
            obs["source_id"] = source_for_url(db, body.source_url).id
        except FactoryError:
            obs["source_id"] = None
    try:
        c, created = discovery.upsert_candidate(db, obs, origin="manual", url=body.source_url)
    except FactoryError as e:
        raise _err(e) from e
    discovery.rescore_all(db)
    audit.record(db, actor, "discovery.candidate_added", "discovery_candidate", c.id, {"created": created})
    db.commit()
    return cand_out(c)


@router.post("/discovery/import")
def import_csv(file: UploadFile = File(...), actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    raw = file.file.read(2_000_001)
    if len(raw) > 2_000_000:
        raise HTTPException(413, "CSV larger than 2 MB")
    results = discovery.import_csv(db, raw.decode("utf-8-sig"), actor.label)
    audit.record(db, actor, "discovery.csv_imported", None, None,
                 {"rows": len(results), "ok": sum(1 for r in results if r["ok"])})
    db.commit()
    return {"results": results}


@router.get("/discovery/{cid}")
def get_candidate(cid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    c = db.get(DiscoveryCandidate, cid)
    if c is None:
        raise HTTPException(404, "Candidate not found")
    dramas = db.scalars(select(DramaAdaptation).where(DramaAdaptation.candidate_id == cid)).all()
    obs = db.scalars(select(TranslationObservation).where(TranslationObservation.candidate_id == cid)
                     .order_by(TranslationObservation.observed_at.desc())).all()
    hist = db.scalars(select(DiscoveryScore).where(DiscoveryScore.candidate_id == cid)
                      .order_by(DiscoveryScore.computed_at.desc()).limit(20)).all()
    return {**cand_out(c, full=True), "dramas": [drama_out(d) for d in dramas],
            "translations": [obs_out(o) for o in obs],
            "score_history": [{"score": h.score, "coverage": h.coverage, "computed_at": h.computed_at.isoformat()}
                              for h in hist]}


class ReviewIn(BaseModel):
    note: str | None = Field(None, max_length=2000)


def _review(cid, decision, body, actor, db):
    try:
        c = discovery.review(db, cid, decision, actor.label, body.note)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, f"discovery.{decision}", "discovery_candidate", c.id, {"note": body.note})
    db.commit()
    return cand_out(c)


@router.post("/discovery/{cid}/approve")
def approve(cid: uuid.UUID, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    return _review(cid, "approve", body, actor, db)


@router.post("/discovery/{cid}/reject")
def reject(cid: uuid.UUID, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    return _review(cid, "reject", body, actor, db)


@router.post("/discovery/{cid}/hold")
def hold(cid: uuid.UUID, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    return _review(cid, "hold", body, actor, db)


class ObservationIn(BaseModel):
    language: str = Field(pattern="^(ru|en)$")
    found: str = Field("yes", pattern="^(yes|none)$")
    url: str | None = Field(None, max_length=1000)
    site: str | None = Field(None, max_length=200)
    observed_chapters: int | None = Field(None, ge=0)
    last_update_at: date | None = None
    completeness: float | None = Field(None, ge=0, le=1)
    confidence: str = Field("low", pattern="^(low|medium|high)$")
    notes: str | None = None


@router.post("/discovery/{cid}/translations", status_code=201)
def add_translation(cid: uuid.UUID, body: ObservationIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        o = discovery.add_observation(db, cid, body.model_dump(), actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "discovery.translation_observed", "discovery_candidate", cid,
                 {"language": body.language, "found": body.found})
    db.commit()
    return obs_out(o)


@router.post("/discovery/rescore")
def rescore(actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    n = discovery.rescore_all(db)
    db.commit()
    return {"rescored": n}


@router.post("/sources/{sid}/discover", status_code=202)
def run_discovery(sid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    if db.get(Source, sid) is None:
        raise HTTPException(404, "Source not found")
    j, _ = engine.enqueue(db, "discovery.collect", {"source_id": str(sid)}, created_by=actor.label)
    db.commit()
    engine.dispatch(j)
    return {"job_id": str(j.id)}


@router.get("/dramas")
def list_dramas(upcoming_days: int | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if upcoming_days:
        rows = discovery.upcoming(db, upcoming_days)
    else:
        rows = db.scalars(select(DramaAdaptation).order_by(DramaAdaptation.premiere_date.desc().nulls_last())).all()
    return [drama_out(d) for d in rows]


class EvidenceIn(BaseModel):
    kind: str = Field(pattern="^(official_credits|official_announcement|publisher|news|database|owner_list|other)$")
    url: str | None = Field(None, max_length=1000)
    credits_novel: bool = False
    credits_author: bool = False
    contradicts: bool = False
    note: str | None = Field(None, max_length=1000)


class DramaIn(BaseModel):
    title_zh: str | None = None
    title_ru: str | None = None
    title_en: str | None = None
    alt_titles: list[str] = []
    premiere_date: date | None = None
    premiere_status: str | None = None
    official_url: str | None = None
    publisher_url: str | None = None
    source_novel_title_zh: str | None = None
    source_novel_author_zh: str | None = None
    relationship: str | None = None
    notes: str | None = None
    evidence: list[EvidenceIn] = []


@router.post("/dramas", status_code=201)
def upsert_drama(body: DramaIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    data = body.model_dump()
    data["evidence"] = [e for e in data["evidence"]]
    try:
        d, created = discovery.upsert_drama(db, data, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    discovery.rescore_all(db)
    audit.record(db, actor, "drama.upserted", "drama", d.id, {"created": created, "match": d.match_status})
    db.commit()
    return drama_out(d)
