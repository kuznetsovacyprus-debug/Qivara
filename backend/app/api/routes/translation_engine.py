"""Translation Engine API (stage 2): model capabilities, translation jobs (create, run / resume, inspect, save as
draft). Running a job sends requests through the AI Router: with live calls off, the kill switch on or no budget
left, nothing is paid and the job waits ("held")."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, operator, viewer
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.models import AIModel
from app.models.translation_engine import (
    CAPABILITY_KEYS,
    CAPABILITY_STATUSES,
    TranslationChunk,
    TranslationJob,
)
from app.services import audit
from app.services.audit import Actor
from app.services.translation.engine import capabilities, domain, jobs

router = APIRouter(tags=["translation-engine"])


@router.get("/api/ai/capability-keys")
def capability_keys(actor: Actor = Depends(viewer)):
    return {"keys": CAPABILITY_KEYS, "statuses": CAPABILITY_STATUSES}


@router.get("/api/ai/models/{mid}/capabilities")
def model_capabilities(mid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    m = db.get(AIModel, mid)
    if m is None:
        raise HTTPException(404, "Model not found")
    return {"model_id": str(m.id), "model_name": m.model_name, "model_type": m.model_type,
            "capabilities": capabilities.resolve(db, m)}


class CapabilityIn(BaseModel):
    value: object = None
    status: str
    source: str | None = None
    note: str | None = None
    checked_on: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.put("/api/ai/models/{mid}/capabilities/{key}")
def set_model_capability(mid: uuid.UUID, key: str, body: CapabilityIn, actor: Actor = Depends(admin),
                         db: Session = Depends(get_db)):
    m = db.get(AIModel, mid)
    if m is None:
        raise HTTPException(404, "Model not found")
    try:
        capabilities.set_capability(db, m, key, body.value, body.status, body.source, actor.label, body.note,
                                    body.checked_on)
    except ValidationFailed as e:
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "ai.capability_set", "ai_model", m.id, {"key": key, "status": body.status})
    db.commit()
    return capabilities.resolve(db, m)[key]


@router.post("/api/ai/models/{mid}/capabilities/seed")
def seed_model_capabilities(mid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Record what is already known (model author's spec as declared). Free; nothing is called."""
    m = db.get(AIModel, mid)
    if m is None:
        raise HTTPException(404, "Model not found")
    done = capabilities.seed_from_sources(db, m, None, by=actor.label or "admin")
    audit.record(db, actor, "ai.capabilities_seeded", "ai_model", m.id, {"keys": done})
    db.commit()
    return {"seeded": done}


# ---------------------------------------------------------------- jobs

@router.get("/api/translation-engine/domains")
def domains(actor: Actor = Depends(viewer)):
    return {"domains": domain.DOMAINS, "implemented": domain.IMPLEMENTED}


class JobIn(BaseModel):
    target_lang: str = Field(..., pattern="^(ru|en)$")
    model_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=5)
    chapter_id: uuid.UUID | None = None  # LITERARY: a novel chapter (gates, identity lock, memory)
    segments: list[dict] | None = None  # or plain segments [{id, text}] (test texts)
    terminology: list[dict] = []
    purpose: str = Field("test", pattern="^(production|benchmark|test)$")
    mode_policy: dict = {}
    max_cost: float | None = Field(None, ge=0)  # optional job cost cap, checked before every request


def job_out(job: TranslationJob, chunks: list[TranslationChunk] | None = None) -> dict:
    out = {**jobs.summary(job), "paid": jobs.is_paid(job), "approval": job.approval,
           "approval_valid": jobs.approval_valid(job), "domain": job.domain, "ref_type": job.ref_type, "ref_id": job.ref_id,
           "purpose": job.purpose, "config": job.config, "created_at": job.created_at.isoformat() if job.created_at else None,
           "translation_revision_id": str(job.translation_revision_id) if job.translation_revision_id else None}
    if chunks is not None:
        out.update(segments=job.segments, output=job.output, findings_list=job.findings, terminology=job.terminology,
                   identity_lock=job.identity_lock, reproducibility=jobs.verify(job),
                   chunks=[{"seq": c.seq, "status": c.status, "segment_ids": c.segment_ids, "mode": c.mode,
                            "model": c.model_name, "provider": c.provider_name, "cost": c.cost,
                            "est_input_tokens": c.est_input_tokens, "est_output_tokens": c.est_output_tokens,
                            "attempts": c.attempts, "findings": c.findings} for c in chunks])
    return out


@router.post("/api/translation-engine/jobs", status_code=201)
def create_translation_job(body: JobIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        if body.chapter_id:
            job, _ = jobs.create_chapter_job(db, body.chapter_id, body.target_lang, body.model_ids, body.purpose,
                                             actor.label, body.mode_policy, max_cost=body.max_cost)
        elif body.segments:
            job = jobs.create_job(db, segments=body.segments, target_lang=body.target_lang, model_ids=body.model_ids,
                                  terminology=body.terminology, purpose=body.purpose, ref_type="text",
                                  mode_policy=body.mode_policy, created_by=actor.label, max_cost=body.max_cost)
        else:
            raise ValidationFailed("give chapter_id or segments")
    except ValidationFailed as e:
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "translation.job_created", "translation_job", job.id,
                 {"target_lang": job.target_lang, "models": [m["model_name"] for m in job.config["models"]],
                  "purpose": job.purpose})
    db.commit()
    return job_out(job)


@router.get("/api/translation-engine/jobs")
def list_jobs(limit: int = 50, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(TranslationJob).order_by(TranslationJob.created_at.desc()).limit(min(limit, 200))).all()
    return [job_out(j) for j in rows]


@router.get("/api/translation-engine/jobs/{jid}")
def get_job(jid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    j = db.get(TranslationJob, jid)
    if j is None:
        raise HTTPException(404, "Job not found")
    chunks = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == j.id).order_by(TranslationChunk.seq)).all()
    return job_out(j, chunks)


@router.post("/api/translation-engine/jobs/{jid}/run")
def run_translation_job(jid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Queue (or resume) the job. Paid models are called only if live calls are on and budgets allow."""
    from app.services.jobs import engine

    j = db.get(TranslationJob, jid)
    if j is None:
        raise HTTPException(404, "Job not found")
    if j.status in ("completed", "cancelled"):
        raise HTTPException(409, f"job is {j.status}")
    if jobs.is_paid(j) and not jobs.approval_valid(j):
        raise HTTPException(409, "paid job: an admin must approve it first (configuration hash and maximum budget)")
    q, created = engine.enqueue(db, "translation.engine_job", {"job_id": str(j.id)},
                                idempotency_key=f"translation.engine_job:{j.id}:{j.calls}:{j.status}",
                                novel_id=j.novel_id, priority=120, created_by=actor.label)
    audit.record(db, actor, "translation.job_queued", "translation_job", j.id, {"queue_job": str(q.id)})
    db.commit()
    return {"queued": created, "queue_job_id": str(q.id)}


class JobApprovalIn(BaseModel):
    max_budget: float = Field(..., gt=0)
    confirm_config_sha256: str = Field(..., min_length=64, max_length=64)


@router.post("/api/translation-engine/jobs/{jid}/approve")
def approve_translation_job(jid: uuid.UUID, body: JobApprovalIn, actor: Actor = Depends(admin),
                            db: Session = Depends(get_db)):
    """Explicit approval of a paid job (admin): exact configuration hash + maximum budget. Without it a job on a
    paid model is never run."""
    j = db.get(TranslationJob, jid)
    if j is None:
        raise HTTPException(404, "Job not found")
    try:
        a = jobs.approve_job(db, j, actor.label or "admin", body.max_budget, body.confirm_config_sha256)
    except ValidationFailed as e:
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "translation.job_approved", "translation_job", j.id,
                 {"max_budget": a["max_budget"], "config_sha256": a["config_sha256"]})
    db.commit()
    return job_out(j)


@router.post("/api/translation-engine/jobs/{jid}/revoke-approval")
def revoke_translation_job_approval(jid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    j = db.get(TranslationJob, jid)
    if j is None:
        raise HTTPException(404, "Job not found")
    jobs.revoke_job_approval(j, actor.label or "admin")
    audit.record(db, actor, "translation.job_approval_revoked", "translation_job", j.id, {})
    db.commit()
    return job_out(j)


@router.post("/api/translation-engine/jobs/{jid}/save-draft")
def save_job_as_draft(jid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    j = db.get(TranslationJob, jid)
    if j is None:
        raise HTTPException(404, "Job not found")
    try:
        r = jobs.save_as_draft(db, j, by=actor.label or "operator")
    except ValidationFailed as e:
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "translation.job_saved_as_draft", "translation_job", j.id, {"revision": r.version})
    db.commit()
    return {"revision_id": str(r.id), "version": r.version, "status": r.status}
