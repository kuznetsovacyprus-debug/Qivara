"""Qivara Drama admin API: catalog, import, Provider Manager, Provider Tester, reports, novel links.

RBAC: viewer reads; operator runs checks and records manual checks; editor imports and edits the catalog;
admin manages providers, credentials and rights. Credentials are write-only and never returned.
"""
import json
import uuid
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import (
    Drama,
    DramaImportJob,
    DramaNovelLink,
    Episode,
    ProviderCheckResult,
    ProviderCheckRun,
    VideoProvider,
    VideoSource,
)
from app.models.drama import DRAMA_STATUSES, DRAMA_TYPES
from app.services import audit
from app.services.audit import Actor
from app.services.drama import importer, links, manual_links, providers, tester, watch
from app.services.drama.adapters import REGISTRY
from app.services.drama.urls import frame_src_allowlist

router = APIRouter(prefix="/api/v1/drama", tags=["drama"])


def video_features(db: Session = Depends(get_db)) -> None:
    """Archived features (ADR-0002): answer 410 Gone unless the owner turns them back on."""
    from app.services import settings_store

    if not settings_store.get(db, "drama_video_providers_enabled"):
        raise HTTPException(410, "Video providers and the Provider Tester are archived (Qivara Drama is an "
                                 "information portal and watch tracker). Setting: drama_video_providers_enabled.")

MAX_UPLOAD = 2 * 1024 * 1024


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if isinstance(e, NotFound) else 400, {"code": e.code, "message": str(e)})


def _uuid(v: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError as e:
        raise HTTPException(404, "not found") from e


def drama_out(d: Drama) -> dict:
    return {"id": str(d.id), "type": d.drama_type, "country": d.country, "year": d.year,
            "year_verified": d.year_verified, "status": d.status, "title_ru": d.title_ru, "title_en": d.title_en,
            "title_original": d.title_original, "alt_titles": d.alt_titles, "tmdb_id": d.tmdb_id,
            "external_ids": d.external_ids, "synopsis": d.synopsis, "genres": d.genres,
            "episode_count": d.episode_count, "episode_count_source": d.episode_count_source,
            "poster_url": d.poster_url, "poster_provenance": d.poster_provenance, "origin": d.origin,
            "needs_review": d.needs_review, "review_notes": d.review_notes, "published": d.published,
            "created_at": d.created_at.isoformat() if d.created_at else None}


def provider_out(p: VideoProvider) -> dict:
    cls = REGISTRY.get(p.adapter)
    return {"id": str(p.id), "slug": p.slug, "name": p.name, "adapter": p.adapter, "kind": p.kind,
            "segment": p.segment, "is_mock": p.is_mock, "enabled": p.enabled, "priority": p.priority,
            "credential_env": p.credential_env, "credential_stored": bool(p.credential_enc),
            "rights_status": p.rights_status, "rights_evidence": p.rights_evidence,
            "allowed_embed_hosts": p.allowed_embed_hosts, "docs_url": p.docs_url, "docs_status": p.docs_status,
            "docs_checked_at": p.docs_checked_at.isoformat() if p.docs_checked_at else None, "config": p.config,
            "daily_unit_budget": p.daily_unit_budget, "cost_per_unit": p.cost_per_unit,
            "cost_currency": p.cost_currency, "paid_plan_allowed": p.paid_plan_allowed, "notes": p.notes,
            "setup_fields": cls.setup_fields if cls else [], "readiness": tester.readiness(p)}


def run_out(r: ProviderCheckRun) -> dict:
    return {"id": str(r.id), "name": r.name, "status": r.status, "segment": r.segment, "pairs_total": r.pairs_total,
            "pairs_done": r.pairs_done, "includes_mock": r.includes_mock, "job_id": str(r.job_id) if r.job_id else None,
            "provider_ids": r.provider_ids, "drama_count": len(r.drama_ids or []), "created_by": r.created_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None, "error": r.error}


# ------------------------------------------------------------------ catalog

@router.get("/dramas")
def list_dramas(type: str | None = None, country: str | None = None, year: int | None = None, q: str | None = None,
                needs_review: bool | None = None, limit: int = 500, actor: Actor = Depends(viewer),
                db: Session = Depends(get_db)):
    stmt = select(Drama).order_by(Drama.created_at).limit(min(max(limit, 1), 2000))
    if type:
        stmt = stmt.where(Drama.drama_type == type)
    if country:
        stmt = stmt.where(Drama.country == country.upper())
    if year:
        stmt = stmt.where(Drama.year == year)
    if needs_review is not None:
        stmt = stmt.where(Drama.needs_review.is_(needs_review))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Drama.title_ru.ilike(like), Drama.title_en.ilike(like), Drama.title_original.ilike(like)))
    total = db.scalar(select(func.count()).select_from(Drama))
    return {"total": total, "items": [drama_out(d) for d in db.scalars(stmt).all()]}


class DramaIn(BaseModel):
    title_ru: str | None = Field(None, max_length=500)
    title_en: str | None = Field(None, max_length=500)
    title_original: str | None = Field(None, max_length=500)
    drama_type: str = "long"
    country: str = "CN"
    year: int | None = Field(None, ge=1950, le=2100)
    tmdb_id: int | None = Field(None, ge=1)
    episode_count: int | None = Field(None, ge=1, le=10000)


@router.post("/dramas")
def create_drama(body: DramaIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Manual entry (with optional TMDB ID). Same identity rules as file import."""
    try:
        row = importer.clean_row(body.model_dump(), {})
        d, res = importer.upsert(db, row, f"manual:{actor.label}")
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "drama.manual_entry", "drama", d.id, {"result": res})
    db.commit()
    return {"result": res, "drama": drama_out(d)}


@router.get("/dramas/{drama_id}")
def get_drama(drama_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    d = db.get(Drama, _uuid(drama_id))
    if d is None:
        raise HTTPException(404, "drama not found")
    eps = db.scalars(select(Episode).where(Episode.drama_id == d.id).order_by(Episode.season, Episode.number)).all()
    srcs = db.execute(select(VideoSource, VideoProvider.slug).join(VideoProvider)
                      .where(VideoSource.episode_id.in_([e.id for e in eps]))).all() if eps else []
    by_ep: dict = {}
    for vs, slug in srcs:
        by_ep.setdefault(vs.episode_id, []).append({
            "id": str(vs.id), "provider": slug, "external_id": vs.external_id, "embed_url": vs.embed_url,
            "audio": vs.audio_languages, "subtitles": vs.subtitle_languages, "studio": vs.dubbing_studio,
            "quality": vs.quality, "region_rules": vs.region_rules, "health": vs.health_status,
            "player_api": vs.player_api, "is_mock": vs.is_mock,
            "checked_at": vs.checked_at.isoformat() if vs.checked_at else None})
    lk = db.scalars(select(DramaNovelLink).where(DramaNovelLink.drama_id == d.id)).all()
    return {**drama_out(d),
            "episodes": [{"id": str(e.id), "season": e.season, "number": e.number,
                          "release_date": e.release_date.isoformat() if e.release_date else None,
                          "sources": by_ep.get(e.id, [])} for e in eps],
            "novel_links": [link_out(x) for x in lk]}


@router.patch("/dramas/{drama_id}")
def patch_drama(drama_id: str, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    d = db.get(Drama, _uuid(drama_id))
    if d is None:
        raise HTTPException(404, "drama not found")
    allowed = {"title_ru", "title_en", "title_original", "alt_titles", "year", "year_verified", "status",
               "drama_type", "tmdb_id", "external_ids", "synopsis", "genres", "episode_count", "needs_review",
               "published"}
    unknown = set(body) - allowed
    if unknown:
        raise HTTPException(400, f"fields not editable: {sorted(unknown)}")
    if "drama_type" in body and body["drama_type"] not in DRAMA_TYPES:
        raise HTTPException(400, "bad drama_type")
    if "status" in body and body["status"] not in DRAMA_STATUSES:
        raise HTTPException(400, "bad status")
    if body.get("tmdb_id"):
        other = db.scalar(select(Drama).where(Drama.tmdb_id == int(body["tmdb_id"]), Drama.id != d.id))
        if other is not None:
            raise HTTPException(409, {"code": "identity_conflict", "message": "tmdb_id belongs to another drama"})
    for k, v in body.items():
        setattr(d, k, v)
    if "episode_count" in body:
        d.episode_count_source = "manual" if body["episode_count"] else None
    audit.record(db, actor, "drama.updated", "drama", d.id, {"fields": sorted(body)})
    if set(body) & {"title_ru", "title_en", "title_original", "alt_titles", "tmdb_id", "year", "drama_type",
                    "synopsis", "external_ids"}:
        from app.services.qcore import events

        events.emit(db, "drama.metadata.updated", "drama", d.id, {"drama_id": str(d.id), "fields": sorted(body),
                                                                  "origin": f"manual:{actor.label}"[:100]})
    db.commit()
    return drama_out(d)


class ManualLinksIn(BaseModel):
    provider: str = Field(min_length=1, max_length=64)  # provider slug, e.g. rutube or vk
    links: dict[str, str | None]  # {"1": "https://rutube.ru/video/<id>/", "2": null (= remove)}


@router.put("/dramas/{drama_id}/manual-links", dependencies=[Depends(video_features)])
def put_manual_links(drama_id: str, body: ManualLinksIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Episode links for providers without a search API. The next tester run verifies them."""
    d = db.get(Drama, _uuid(drama_id))
    if d is None:
        raise HTTPException(404, "drama not found")
    p = db.scalar(select(VideoProvider).where(VideoProvider.slug == body.provider))
    if p is None:
        raise HTTPException(404, "provider not found")
    try:
        current = manual_links.set_links(db, actor, d, p, body.links)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return {"provider": p.slug, "links": current}


@router.get("/dramas/{drama_id}/watch")
def get_watch(drama_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    """Playable on the site? If not: official TMDB/JustWatch links plus search links on legal services."""
    d = db.get(Drama, _uuid(drama_id))
    if d is None:
        raise HTTPException(404, "drama not found")
    return watch.where_to_watch(db, d)


@router.post("/import")
async def import_file(file: UploadFile = File(...), defaults: str = Form("{}"), actor: Actor = Depends(editor),
                      db: Session = Depends(get_db)):
    """TXT (one title per line, numbered lines preferred), CSV (header row) or JSON (list of objects).
    defaults (JSON): drama_type, country, year, year_verified, title_field, origin."""
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(413, "file too large (2 MB max)")
    try:
        dflt = json.loads(defaults or "{}")
        if not isinstance(dflt, dict):
            raise ValueError
    except ValueError as e:
        raise HTTPException(400, "defaults must be a JSON object") from e
    try:
        job = importer.run_import(db, content, file.filename, actor, dflt)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return import_out(job)


def import_out(j: DramaImportJob) -> dict:
    return {"id": str(j.id), "filename": j.filename, "format": j.file_format, "sha256": j.content_sha256,
            "total": j.total, "created": j.created, "updated": j.updated, "unchanged": j.unchanged,
            "errors": j.errors, "created_by": j.created_by, "created_at": j.created_at.isoformat() if j.created_at else None}


@router.get("/imports")
def list_imports(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(DramaImportJob).order_by(DramaImportJob.created_at.desc()).limit(100)).all()
    return {"items": [import_out(j) for j in rows]}


# ------------------------------------------------------------------ providers


@router.get("/providers", dependencies=[Depends(video_features)])
def list_providers(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ps = db.scalars(select(VideoProvider).order_by(VideoProvider.priority, VideoProvider.slug)).all()
    return {"items": [provider_out(p) for p in ps], "frame_src": frame_src_allowlist(ps)}


@router.post("/providers/seed", dependencies=[Depends(video_features)])
def seed_providers(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    created = providers.seed(db)
    audit.record(db, actor, "drama.providers_seeded", None, None, {"created": created})
    db.commit()
    return {"created": created}


@router.patch("/providers/{provider_id}", dependencies=[Depends(video_features)])
def patch_provider(provider_id: str, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    p = db.get(VideoProvider, _uuid(provider_id))
    if p is None:
        raise HTTPException(404, "provider not found")
    try:
        providers.update(db, p, body, actor)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return provider_out(p)


# ------------------------------------------------------------------ tester

class RunIn(BaseModel):
    provider_ids: list[str] | None = None
    drama_ids: list[str] | None = None
    segment: str = "both"
    country: str | None = None
    name: str | None = Field(None, max_length=200)


@router.post("/check-runs", dependencies=[Depends(video_features)])
def create_run(body: RunIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        run = tester.create_run(db, actor, body.provider_ids, body.drama_ids, body.segment, body.name, body.country)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    from app.models import Job
    from app.services.jobs import engine

    engine.dispatch(db.get(Job, run.job_id))
    return run_out(run)


@router.get("/check-runs", dependencies=[Depends(video_features)])
def list_runs(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(ProviderCheckRun).order_by(ProviderCheckRun.created_at.desc()).limit(100)).all()
    return {"items": [run_out(r) for r in rows]}


@router.get("/check-runs/{run_id}", dependencies=[Depends(video_features)])
def get_run(run_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = db.get(ProviderCheckRun, _uuid(run_id))
    if r is None:
        raise HTTPException(404, "run not found")
    return {**run_out(r), "report": tester.latest_report(db, r.id)}


@router.get("/check-runs/{run_id}/results", dependencies=[Depends(video_features)])
def run_results(run_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(ProviderCheckResult).where(ProviderCheckResult.run_id == _uuid(run_id))).all()
    return {"items": [{"id": str(r.id), "drama_id": str(r.drama_id), "provider_id": str(r.provider_id),
                       "status": r.status, "exact_match": r.exact_match, "matched_external_id": r.matched_external_id,
                       "matched_title": r.matched_title, "candidates": r.candidates, "full_episodes": r.full_episodes,
                       "expected_episodes": r.expected_episodes, "audio": r.audio_languages,
                       "subtitles": r.subtitle_languages, "studios": r.dubbing_studios, "qualities": r.qualities,
                       "geo": r.geo_restrictions, "embed": r.embed_available, "official_links": r.official_links,
                       "ads": r.ads, "mobile": r.mobile_playback, "latency_ms": r.latency_ms, "api_calls": r.api_calls,
                       "cost_units": r.cost_units, "cost_amount": r.cost_amount, "error_code": r.error_code,
                       "error_message": r.error_message, "is_mock": r.is_mock, "evidence": r.evidence} for r in rows]}


@router.get("/check-runs/{run_id}/export.{fmt}", dependencies=[Depends(video_features)])
def export_run(run_id: str, fmt: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = db.get(ProviderCheckRun, _uuid(run_id))
    if r is None:
        raise HTTPException(404, "run not found")
    rep = tester.latest_report(db, r.id)
    name = f"qivara-drama-providers-{date.today().isoformat()}-{str(r.id)[:8]}"
    if fmt == "csv":
        return Response("﻿" + tester.report_csv(rep), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
    if fmt == "json":
        return Response(json.dumps(rep, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}.json"'})
    raise HTTPException(400, "format must be csv or json")


class ManualCheckIn(BaseModel):
    ads: str | None = None
    mobile: str | None = None


@router.post("/results/{result_id}/manual", dependencies=[Depends(video_features)])
def manual_check(result_id: str, body: ManualCheckIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        tester.record_manual(db, actor, _uuid(result_id), body.ads, body.mobile)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ novel links

def link_out(x: DramaNovelLink) -> dict:
    return {"id": str(x.id), "drama_id": str(x.drama_id), "novel_id": str(x.novel_id) if x.novel_id else None,
            "adaptation_id": str(x.adaptation_id) if x.adaptation_id else None, "novel_title_zh": x.novel_title_zh,
            "evidence_urls": x.evidence_urls, "confidence": x.confidence, "method": x.method,
            "review_status": x.review_status, "reviewed_by": x.reviewed_by}


@router.post("/novel-links/suggest")
def suggest_links(actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    n = links.suggest(db)
    audit.record(db, actor, "drama.links_suggested", None, None, {"created": n})
    db.commit()
    return {"created": n}


@router.get("/novel-links")
def list_links(status: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    stmt = select(DramaNovelLink).order_by(DramaNovelLink.created_at.desc())
    if status:
        stmt = stmt.where(DramaNovelLink.review_status == status)
    return {"items": [link_out(x) for x in db.scalars(stmt).all()]}


class ReviewIn(BaseModel):
    review_status: str = Field(pattern="^(approved|rejected|pending)$")


@router.post("/novel-links/{link_id}/review")
def review_link(link_id: str, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    x = db.get(DramaNovelLink, _uuid(link_id))
    if x is None:
        raise HTTPException(404, "link not found")
    x.review_status, x.reviewed_by = body.review_status, actor.label
    audit.record(db, actor, "drama.link_reviewed", "drama_novel_link", x.id, {"status": body.review_status})
    db.commit()
    return link_out(x)
