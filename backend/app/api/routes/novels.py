import gzip
import uuid
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import Job, Novel, Source, SourceChapter, SourceRevision
from app.services import audit, rights
from app.services.audit import Actor
from app.services.jobs import engine
from app.services.sources import file_import, ingest

router = APIRouter(prefix="/api/novels", tags=["novels"])


def novel_out(n: Novel, db: Session | None = None) -> dict:
    d = {k: getattr(n, k) for k in ("source_url", "external_id", "title_zh", "author_zh", "description_zh", "genres_zh",
                                    "tags_zh", "cover_url", "publication_status", "import_status",
                                    "monitoring_enabled", "chapter_count", "metadata_revision", "notes", "added_by")}
    d.update(id=str(n.id), source_id=str(n.source_id) if n.source_id else None, created_at=n.created_at.isoformat(),
             last_checked_at=n.last_checked_at.isoformat() if n.last_checked_at else None,
             next_check_at=n.next_check_at.isoformat() if n.next_check_at else None)
    if db is not None:
        counts = dict(db.execute(select(SourceChapter.status, func.count()).where(SourceChapter.novel_id == n.id)
                                 .group_by(SourceChapter.status)).all())
        d["chapter_status_counts"] = counts
        r = rights.current(db, n.id)
        d["rights_status"] = r.status if r else None
    return d


class AddIn(BaseModel):
    url: str
    monitoring: bool = True


@router.get("")
def list_novels(q: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    stmt = select(Novel).order_by(Novel.created_at.desc())
    if q:
        stmt = stmt.where(Novel.title_zh.ilike(f"%{q}%") | Novel.author_zh.ilike(f"%{q}%"))
    return [novel_out(n, db) for n in db.scalars(stmt.limit(500)).all()]


@router.post("", status_code=201)
def add_novel(body: AddIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        n, created = ingest.add_novel(db, body.url.strip(), actor.label, body.monitoring)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    job, _ = engine.enqueue(db, "novel.sync", {"novel_id": str(n.id), "fetch_chapters": True},
                            idempotency_key=f"novel.sync:{n.id}:initial", novel_id=n.id, created_by=actor.label,
                            priority=50)
    if created:
        audit.record(db, actor, "novel.added", "novel", n.id, {"url": body.url})
    db.commit()
    engine.dispatch(job)
    return {"novel": novel_out(n, db), "created": created, "job_id": str(job.id)}


@router.post("/import-file", status_code=201)
async def import_file(file: UploadFile = File(...), novel_id: uuid.UUID | None = Form(None),
                      title_zh: str | None = Form(None), author_zh: str | None = Form(None),
                      evidence_ref: str | None = Form(None),
                      actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    data = await file.read()
    try:
        res = file_import.import_file(db, filename=file.filename or "upload.txt", data=data, novel_id=novel_id,
                                      added_by=actor.label, title_zh=title_zh, author_zh=author_zh,
                                      evidence_ref=evidence_ref)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, "novel.file_imported", "novel", res["novel_id"], {"file": file.filename, **res})
    db.commit()
    return res


@router.get("/{nid}")
def get_novel(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    n = db.get(Novel, nid)
    if n is None:
        raise HTTPException(404, "Novel not found")
    src = db.get(Source, n.source_id) if n.source_id else None
    jobs = db.scalars(select(Job).where(Job.novel_id == nid).order_by(Job.created_at.desc()).limit(20)).all()
    return {**novel_out(n, db), "metadata_history": n.metadata_history,
            "source": {"id": str(src.id), "name": src.name, "domain": src.domain, "status": src.status} if src else None,
            "recent_jobs": [{"id": str(j.id), "job_type": j.job_type, "status": j.status,
                             "created_at": j.created_at.isoformat(), "last_error": j.last_error} for j in jobs],
            "numbering": _numbering(db, nid)}


def _numbering(db, nid):
    nums = [r[0] for r in db.execute(select(SourceChapter.chapter_number).where(
        SourceChapter.novel_id == nid, SourceChapter.chapter_number.is_not(None),
        SourceChapter.status != "removed_at_source").order_by(SourceChapter.sequence)).all()]
    if not nums:
        return {"gaps": [], "duplicates": []}
    seen, dup = set(), []
    for x in nums:
        if x in seen:
            dup.append(x)
        seen.add(x)
    return {"gaps": [x for x in range(min(nums), max(nums) + 1) if x not in seen][:200], "duplicates": dup}


@router.patch("/{nid}")
def update_novel(nid: uuid.UUID, body: dict, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    n = db.get(Novel, nid)
    if n is None:
        raise HTTPException(404, "Novel not found")
    allowed = {"monitoring_enabled", "notes", "publication_status"}
    for k, v in body.items():
        if k in allowed:
            setattr(n, k, v)
    audit.record(db, actor, "novel.updated", "novel", n.id, {k: v for k, v in body.items() if k in allowed})
    db.commit()
    return novel_out(n, db)


class SyncIn(BaseModel):
    recheck: bool = False


@router.post("/{nid}/sync", status_code=202)
def sync(nid: uuid.UUID, body: SyncIn | None = None, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    n = db.get(Novel, nid)
    if n is None or n.source_id is None:
        raise HTTPException(404, "Novel with a web source not found")
    active = db.scalar(select(Job).where(Job.novel_id == nid, Job.job_type == "novel.sync",
                                         Job.status.in_(("queued", "running", "retry_scheduled"))))
    if active:
        return {"job_id": str(active.id), "duplicate": True}
    job, _ = engine.enqueue(db, "novel.sync", {"novel_id": str(nid), "fetch_chapters": True,
                                               "recheck": bool(body and body.recheck)},
                            novel_id=nid, created_by=actor.label, priority=60)
    audit.record(db, actor, "novel.sync_requested", "novel", nid, {"recheck": bool(body and body.recheck)})
    db.commit()
    engine.dispatch(job)
    return {"job_id": str(job.id), "duplicate": False}


@router.get("/{nid}/chapters")
def chapters(nid: uuid.UUID, status: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(SourceChapter).where(SourceChapter.novel_id == nid).order_by(SourceChapter.sequence)
    if status:
        q = q.where(SourceChapter.status.in_(status.split(",")))
    return [{"id": str(c.id), "sequence": c.sequence, "chapter_number": c.chapter_number, "title_zh": c.title_zh,
             "volume_title_zh": c.volume_title_zh, "status": c.status, "current_revision": c.current_revision,
             "char_count": c.char_count, "page_count": c.page_count, "source_url": c.source_url,
             "anomalies": c.anomalies, "is_paid_or_locked": c.is_paid_or_locked, "last_error": c.last_error,
             "validation_state": c.validation_state,
             "fetched_at": c.fetched_at.isoformat() if c.fetched_at else None} for c in db.scalars(q).all()]


@router.get("/{nid}/chapters/{cid}")
def chapter(nid: uuid.UUID, cid: uuid.UUID, revision: int | None = None, actor: Actor = Depends(viewer),
            db: Session = Depends(get_db)):
    c = db.get(SourceChapter, cid)
    if c is None or c.novel_id != nid:
        raise HTTPException(404, "Chapter not found")
    revs = db.scalars(select(SourceRevision).where(SourceRevision.chapter_id == cid)
                      .order_by(SourceRevision.revision.desc())).all()
    sel = next((r for r in revs if r.revision == (revision or c.current_revision)), None)
    return {"id": str(c.id), "title_zh": c.title_zh, "status": c.status, "anomalies": c.anomalies,
            "validation_state": c.validation_state, "current_revision": c.current_revision,
            "sequence": c.sequence, "source_url": c.source_url,
            "revisions": [{"revision": r.revision, "created_at": r.created_at.isoformat(), "reason": r.reason,
                           "checksum": r.checksum, "char_count": r.char_count, "diff_summary": r.diff_summary,
                           "has_raw_html": r.raw_html_gz is not None} for r in revs],
            "text": {"revision": sel.revision, "title_zh": sel.title_zh, "paragraphs": sel.paragraphs,
                     "source_urls": sel.source_urls} if sel else None}


@router.get("/{nid}/chapters/{cid}/raw/{rev}")
def chapter_raw(nid: uuid.UUID, cid: uuid.UUID, rev: int, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    r = db.scalar(select(SourceRevision).where(SourceRevision.chapter_id == cid, SourceRevision.revision == rev,
                                               SourceRevision.novel_id == nid))
    if r is None or r.raw_html_gz is None:
        raise HTTPException(404, "Raw snapshot not stored")
    # served as text/plain so untrusted HTML is never rendered in the admin's browser
    return Response(gzip.decompress(r.raw_html_gz), media_type="text/plain; charset=utf-8",
                    headers={"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


# ---- rights ----
class RightsIn(BaseModel):
    status: str | None = None
    author: str | None = None
    rights_holder: str | None = None
    evidence_ref: str | None = None
    locales: list[str] | None = None
    territories: list[str] | None = None
    formats: list[str] | None = None
    commercial_allowed: bool | None = None
    translation_allowed: bool | None = None
    text_ingestion_allowed: bool | None = None
    media_allowed: bool | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    notes: str | None = None


def rights_out(r) -> dict:
    return {"id": str(r.id), "rights_id": str(r.rights_id), "version": r.version, "is_current": r.is_current,
            "status": r.status, "author": r.author, "rights_holder": r.rights_holder, "evidence_ref": r.evidence_ref,
            "locales": r.locales, "territories": r.territories, "formats": r.formats,
            "commercial_allowed": r.commercial_allowed, "translation_allowed": r.translation_allowed,
            "text_ingestion_allowed": r.text_ingestion_allowed, "media_allowed": r.media_allowed,
            "valid_from": r.valid_from.isoformat() if r.valid_from else None,
            "valid_until": r.valid_until.isoformat() if r.valid_until else None, "notes": r.notes,
            "changed_by": r.changed_by, "created_at": r.created_at.isoformat()}


@router.get("/{nid}/rights")
def get_rights(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [rights_out(r) for r in rights.history(db, nid)]


@router.post("/{nid}/rights", status_code=201)
def set_rights(nid: uuid.UUID, body: RightsIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        r = rights.upsert(db, nid, body.model_dump(exclude_unset=True), changed_by=actor.label)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, "rights.changed", "novel", nid, {"version": r.version, "status": r.status})
    db.commit()
    return rights_out(r)


@router.get("/{nid}/rights/check")
def check_rights(nid: uuid.UUID, locale: str, format: str = "web", territory: str = "WORLD",  # noqa: A002
                 commercial: bool = True, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    d = rights.check(db, nid, locale=locale, fmt=format, territory=territory, commercial=commercial)
    return {"allowed": d.allowed, "reasons": d.reasons, "rights_id": d.rights_id, "version": d.version}
