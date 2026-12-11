"""Versioned Source Intelligence API: import runs, outbox events, Story Intelligence intake."""
import uuid

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import Conflict, FactoryError
from app.models import ImportRun, OutboxEvent, StoryIntake
from app.services import audit, imports, outbox
from app.services.audit import Actor
from app.services.jobs import engine

router = APIRouter(prefix="/api/v1", tags=["source-intelligence"])


class ImportIn(BaseModel):
    novel_id: uuid.UUID
    mode: str = Field(pattern="^(metadata_only|test_10|all|monitoring)$")
    dry_run: bool = False
    priority: int = Field(100, ge=0, le=1000)
    chapter_limit: int | None = Field(None, ge=1, le=100000)
    idempotency_key: str | None = Field(None, max_length=200)


def _run(db: Session, rid) -> ImportRun:
    r = db.get(ImportRun, rid)
    if r is None:
        raise HTTPException(404, "Import run not found")
    return r


@router.post("/imports", status_code=201)
def create_import(body: ImportIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
                  actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    key = body.idempotency_key or idempotency_key
    try:
        run, created = imports.create_run(db, novel_id=body.novel_id, mode=body.mode, dry_run=body.dry_run,
                                          priority=body.priority, chapter_limit=body.chapter_limit,
                                          idempotency_key=key, requested_by=actor.label)
    except Conflict as e:
        raise HTTPException(409, {"code": e.code, "message": str(e)}) from e
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    if created:
        audit.record(db, actor, "import.created", "import_run", run.id,
                     {"mode": run.mode, "dry_run": run.dry_run, "status": run.status})
    db.commit()
    if created and run.job_id:
        engine.dispatch(db.get(engine.Job, run.job_id))
    return {**imports.run_out(run, db), "created": created}


@router.get("/imports")
def list_imports(novel_id: uuid.UUID | None = None, status: str | None = None, limit: int = 100,
                 actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(ImportRun).order_by(ImportRun.priority, ImportRun.created_at.desc()).limit(min(limit, 500))
    if novel_id:
        q = q.where(ImportRun.novel_id == novel_id)
    if status:
        q = q.where(ImportRun.status == status)
    return [imports.run_out(r, db) for r in db.scalars(q).all()]


@router.get("/imports/{rid}")
def get_import(rid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = _run(db, rid)
    imports.refresh(db, r.id)
    db.commit()
    return imports.run_out(r, db)


def _control(rid, actor, db, action: str):
    r = _run(db, rid)
    try:
        if action == "pause":
            out = {"jobs_paused": imports.pause(db, r)}
        elif action == "resume":
            jobs = imports.resume(db, r)
            out = {"jobs_resumed": len(jobs)}
        else:
            out = {"jobs_cancelled": imports.cancel(db, r)}
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, f"import.{action}", "import_run", r.id, out)
    db.commit()
    if action == "resume":
        for j in jobs:
            engine.dispatch(j)
    return {**imports.run_out(r, db), **out}


@router.post("/imports/{rid}/pause")
def pause_import(rid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    return _control(rid, actor, db, "pause")


@router.post("/imports/{rid}/resume")
def resume_import(rid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    return _control(rid, actor, db, "resume")


@router.post("/imports/{rid}/cancel")
def cancel_import(rid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    return _control(rid, actor, db, "cancel")


@router.post("/imports/bulk", status_code=201)
async def bulk_import(file: UploadFile = File(...), mode: str = Form("metadata_only"), dry_run: bool = Form(False),
                      actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    data = await file.read()
    if len(data) > 1_000_000:
        raise HTTPException(400, "CSV too large (max 1 MB)")
    try:
        rows = imports.bulk_from_csv(db, data.decode("utf-8-sig", errors="replace"), requested_by=actor.label,
                                     default_mode=mode, dry_run=dry_run)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, "import.bulk", "import_run", None,
                 {"rows": len(rows), "ok": sum(r["ok"] for r in rows), "file": file.filename})
    db.commit()
    for r in rows:
        run = db.get(ImportRun, uuid.UUID(r["run_id"])) if r.get("run_id") else None
        if run is not None and run.job_id:
            engine.dispatch(db.get(engine.Job, run.job_id))
    return {"rows": rows, "ok": sum(r["ok"] for r in rows), "failed": sum(not r["ok"] for r in rows)}


class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = Field(None, max_length=2000)


@router.post("/chapters/{cid}/review")
def review_chapter(cid: uuid.UUID, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        out = imports.review_chapter(db, cid, body.decision, actor.label, body.note)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    audit.record(db, actor, f"chapter.review_{body.decision}", "source_chapter", cid, {"note": body.note})
    db.commit()
    return out


# ---- events and intake (read-only views for operators) ----

@router.get("/events")
def list_events(event_type: str | None = None, status: str | None = None, aggregate_id: str | None = None,
                limit: int = 200, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(OutboxEvent).order_by(OutboxEvent.created_at.desc()).limit(min(limit, 1000))
    if event_type:
        q = q.where(OutboxEvent.event_type == event_type)
    if status:
        q = q.where(OutboxEvent.status == status)
    if aggregate_id:
        q = q.where(OutboxEvent.aggregate_id == aggregate_id)
    return [{"event_id": str(e.event_id), "event_type": e.event_type, "status": e.status, "attempts": e.attempts,
             "created_at": e.created_at.isoformat(), "delivered_at": e.delivered_at.isoformat() if e.delivered_at
             else None, "last_error": e.last_error, "payload": e.payload} for e in db.scalars(q).all()]


@router.post("/events/{eid}/redrive")
def redrive_event(eid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        ev = outbox.redrive(db, eid)
    except LookupError as e:
        raise HTTPException(404, "Event not found") from e
    audit.record(db, actor, "event.redrive", "outbox_event", str(ev.event_id))
    db.commit()
    return {"ok": True}


@router.get("/intake")
def list_intake(novel_id: uuid.UUID | None = None, status: str | None = None, limit: int = 500,
                actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(StoryIntake).order_by(StoryIntake.sequence, StoryIntake.revision).limit(min(limit, 5000))
    if novel_id:
        q = q.where(StoryIntake.novel_id == novel_id)
    if status:
        q = q.where(StoryIntake.status == status)
    return [{"id": str(i.id), "novel_id": str(i.novel_id), "chapter_id": str(i.chapter_id), "sequence": i.sequence,
             "revision": i.revision, "status": i.status, "reason": i.reason, "translation_ready": i.translation_ready,
             "changed_block_ids": i.changed_block_ids, "removed_block_ids": i.removed_block_ids,
             "created_at": i.created_at.isoformat()} for i in db.scalars(q).all()]
