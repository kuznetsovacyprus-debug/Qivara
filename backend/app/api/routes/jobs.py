import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import Job, JobEvent
from app.services import audit
from app.services.audit import Actor
from app.services.jobs import engine

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def job_out(j: Job, full: bool = False) -> dict:
    d = {"id": str(j.id), "job_type": j.job_type, "queue": j.queue, "status": j.status, "priority": j.priority,
         "attempts": j.attempts, "max_attempts": j.max_attempts, "novel_id": str(j.novel_id) if j.novel_id else None,
         "idempotency_key": j.idempotency_key, "last_error": j.last_error, "last_error_code": j.last_error_code,
         "created_at": j.created_at.isoformat(), "updated_at": j.updated_at.isoformat() if j.updated_at else None,
         "next_run_at": j.next_run_at.isoformat() if j.next_run_at else None,
         "finished_at": j.finished_at.isoformat() if j.finished_at else None, "control_request": j.control_request,
         "parent_job_id": str(j.parent_job_id) if j.parent_job_id else None, "created_by": j.created_by}
    if full:
        d.update(payload=j.payload, result=j.result, checkpoint=j.checkpoint, correlation_id=j.correlation_id,
                 lease_owner=j.lease_owner, heartbeat_at=j.heartbeat_at.isoformat() if j.heartbeat_at else None)
    return d


@router.get("")
def list_jobs(status: str | None = None, job_type: str | None = None, novel_id: uuid.UUID | None = None,
              limit: int = 100, offset: int = 0, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(Job)
    if status:
        q = q.where(Job.status.in_(status.split(",")))
    if job_type:
        q = q.where(Job.job_type == job_type)
    if novel_id:
        q = q.where(Job.novel_id == novel_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Job.created_at.desc()).limit(min(limit, 500)).offset(offset)).all()
    return {"total": total, "items": [job_out(j) for j in rows]}


@router.get("/stats")
def stats(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.execute(select(Job.queue, Job.status, func.count()).group_by(Job.queue, Job.status)).all()
    out: dict = {}
    for q, s, n in rows:
        out.setdefault(q, {})[s] = n
    return out


@router.get("/{job_id}")
def get_job(job_id: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    j = db.get(Job, job_id)
    if j is None:
        raise HTTPException(404, "Job not found")
    events = db.scalars(select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.created_at)).all()
    return {**job_out(j, True), "events": [{"at": e.created_at.isoformat(), "level": e.level, "event": e.event,
                                            "message": e.message, "data": e.data} for e in events]}


class ActionIn(BaseModel):
    reset_checkpoint: bool = False


@router.post("/{job_id}/{action}")
def job_action(job_id: uuid.UUID, action: str, body: ActionIn | None = None, actor: Actor = Depends(operator),
               db: Session = Depends(get_db)):
    j = db.get(Job, job_id, with_for_update=True)
    if j is None:
        raise HTTPException(404, "Job not found")
    fn = {"pause": engine.pause, "resume": engine.resume, "cancel": engine.cancel, "restart": engine.restart}.get(action)
    if fn is None:
        raise HTTPException(404, "Unknown action")
    try:
        if action == "restart":
            fn(db, j, reset_checkpoint=bool(body and body.reset_checkpoint))
        else:
            fn(db, j)
    except FactoryError as e:
        raise HTTPException(409, str(e)) from e
    audit.record(db, actor, f"job.{action}", "job", j.id)
    db.commit()
    if j.status == "queued":
        engine.dispatch(j)
    return job_out(j)


class DiagnosticIn(BaseModel):
    fail_times: int = 0
    retryable: bool = True


@router.post("/diagnostic", status_code=201)
def diagnostic(body: DiagnosticIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    j, _ = engine.enqueue(db, "system.diagnostic", body.model_dump(), created_by=actor.label)
    j.backoff_base_seconds = 2
    db.commit()
    engine.dispatch(j)
    return job_out(j)
