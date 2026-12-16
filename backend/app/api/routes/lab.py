"""Translation Lab API (stage 3). Experiments run only after approval of their cost forecast; every AI call goes
through the AI Router with purpose "benchmark". Blind experiments hide model identities until revealed."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, operator, viewer
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.models.lab import (
    CONFIG_KINDS,
    GENRES,
    PROFILE_TIERS,
    TEXT_TYPES,
    LabApproval,
    LabCall,
    LabCampaign,
    LabDataset,
    LabExperiment,
    LabPhase,
    LabRubric,
    LabRun,
)
from app.services import audit
from app.services.audit import Actor
from app.services.lab import campaigns, datasets, experiments

router = APIRouter(prefix="/api/lab", tags=["translation-lab"])


def _bad(e: ValidationFailed):
    raise HTTPException(400, str(e)) from e


def _exp(db: Session, eid) -> LabExperiment:
    e = db.get(LabExperiment, eid)
    if e is None:
        raise HTTPException(404, "Experiment not found")
    return e


@router.get("/meta")
def meta(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = experiments.ensure_rubric(db)
    db.commit()
    return {"genres": GENRES, "text_types": TEXT_TYPES, "config_kinds": CONFIG_KINDS, "tiers": PROFILE_TIERS,
            "criteria": experiments.CRITERIA_TEXT, "default_rubric": r.version,
            "limits": {"configs": experiments.MAX_CONFIGS, "repeats": experiments.MAX_REPEATS,
                       "judges": experiments.MAX_JUDGES, "upload_han": datasets.MAX_HAN}}


# ---------------------------------------------------------------- datasets

class TextIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    text: str = Field(..., min_length=1, max_length=200_000)
    genre: str | None = None
    text_type: str | None = None
    terms: list[dict] = []


class ChapterIn(BaseModel):
    chapter_id: uuid.UUID
    genre: str | None = None


@router.get("/datasets")
def list_datasets(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if not db.scalar(select(LabDataset.id).where(LabDataset.origin == "reference").limit(1)):
        datasets.seed_reference(db)
        db.commit()
    rows = db.scalars(select(LabDataset).order_by(LabDataset.created_at.desc())).all()
    return [datasets.out(d) for d in rows]


@router.get("/datasets/{did}")
def get_dataset(did: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    d = db.get(LabDataset, did)
    if d is None:
        raise HTTPException(404, "Dataset not found")
    return datasets.out(d, full=True)


@router.post("/datasets/text", status_code=201)
def dataset_from_text(body: TextIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        d = datasets.from_text(db, body.title, body.text, body.genre, body.text_type, body.terms, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.dataset_created", "lab_dataset", d.id, {"origin": "upload", "han": d.han})
    db.commit()
    return datasets.out(d)


@router.post("/datasets/chapter", status_code=201)
def dataset_from_chapter(body: ChapterIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    try:
        d = datasets.from_chapter(db, body.chapter_id, body.genre, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.dataset_created", "lab_dataset", d.id, {"origin": "catalog", "han": d.han})
    db.commit()
    return datasets.out(d)


# ---------------------------------------------------------------- rubrics

class RubricIn(BaseModel):
    version: str = Field(..., min_length=1, max_length=40)
    weights: dict
    critical_types: list[str]
    judge_prompt: str = Field(..., min_length=20)
    note: str | None = None


def _rubric_out(r: LabRubric) -> dict:
    return {"id": str(r.id), "version": r.version, "weights": r.weights, "critical_types": r.critical_types,
            "judge_prompt": r.judge_prompt, "note": r.note, "created_by": r.created_by}


@router.get("/rubrics")
def list_rubrics(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    experiments.ensure_rubric(db)
    db.commit()
    return [_rubric_out(r) for r in db.scalars(select(LabRubric).order_by(LabRubric.created_at)).all()]


@router.post("/rubrics", status_code=201)
def create_rubric(body: RubricIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        r = experiments.create_rubric(db, body.version, body.weights, body.critical_types, body.judge_prompt,
                                      body.note, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.rubric_created", "lab_rubric", r.id, {"version": r.version})
    db.commit()
    return _rubric_out(r)


# ---------------------------------------------------------------- experiments

class ExperimentIn(BaseModel):
    title: str | None = None
    target_lang: str = Field(..., pattern="^(ru|en)$")
    dataset_id: uuid.UUID
    sample_keys: list[str] = []
    configs: list[dict] = Field(..., min_length=1, max_length=8)
    repeats: int = Field(1, ge=1, le=5)
    judge_ids: list[uuid.UUID] = []
    rubric_id: uuid.UUID | None = None
    blind: bool = True
    max_budget: float | None = Field(None, ge=0)
    chapter_han: int | None = Field(None, ge=100, le=50_000)
    novel_chapters: int | None = Field(None, ge=1, le=10_000)
    phase_id: uuid.UUID | None = None  # benchmark phase whose shared limit this experiment spends (paid: required)
    unit_max_cost: float | None = Field(None, gt=0)  # cap per work unit


class ApproveIn(BaseModel):
    confirm_total: float | None = None


class ReviewIn(BaseModel):
    scores: dict
    critical: list[dict] = []
    edit: dict | None = None
    note: str | None = None


class ApprovalIn(BaseModel):
    config_key: str
    tier: str
    genre: str | None = None
    note: str | None = None


@router.get("/experiments")
def list_experiments(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(LabExperiment).order_by(LabExperiment.created_at.desc()).limit(200)).all()
    return [experiments.experiment_out(db, e) for e in rows]


@router.post("/experiments", status_code=201)
def create_experiment(body: ExperimentIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    spec = body.model_dump()
    spec["judge_ids"] = [str(x) for x in body.judge_ids]
    try:
        e = experiments.create(db, spec, actor.label)
    except ValidationFailed as ex:
        _bad(ex)
    audit.record(db, actor, "lab.experiment_created", "lab_experiment", e.id,
                 {"target_lang": e.target_lang, "forecast": e.estimate.get("total"), "configs": len(e.configs)})
    db.commit()
    return experiments.experiment_out(db, e)


@router.get("/experiments/{eid}")
def get_experiment(eid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return experiments.experiment_out(db, _exp(db, eid), with_summary=True)


@router.post("/experiments/{eid}/approve")
def approve_experiment(eid: uuid.UUID, body: ApproveIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    try:
        experiments.approve(db, e, actor.label, body.confirm_total)
    except ValidationFailed as ex:
        _bad(ex)
    audit.record(db, actor, "lab.experiment_approved", "lab_experiment", e.id, {"forecast": e.estimate.get("total"),
                                                                               "max_budget": float(e.max_budget or 0)})
    db.commit()
    return experiments.experiment_out(db, e)


@router.post("/experiments/{eid}/run")
def run_experiment(eid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    from app.services.jobs import engine

    e = _exp(db, eid)
    if e.status not in ("approved", "held"):
        raise HTTPException(409, f"experiment is {e.status}; it runs only after approval")
    n = db.scalar(select(LabRun.id).where(LabRun.experiment_id == e.id, LabRun.status == "done").limit(1))
    q, created = engine.enqueue(db, "lab.experiment_run", {"experiment_id": str(e.id)},
                                idempotency_key=f"lab:{e.id}:{e.status}:{e.reason or ''}:{bool(n)}", priority=130,
                                created_by=actor.label)
    audit.record(db, actor, "lab.experiment_queued", "lab_experiment", e.id, {"queue_job": str(q.id)})
    db.commit()
    return {"queued": created, "queue_job_id": str(q.id)}


@router.post("/experiments/{eid}/cancel")
def cancel_experiment(eid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    if e.status in ("completed", "cancelled"):
        raise HTTPException(409, f"experiment is {e.status}")
    e.status = "cancelled"
    audit.record(db, actor, "lab.experiment_cancelled", "lab_experiment", e.id, {})
    db.commit()
    return experiments.experiment_out(db, e)


@router.post("/experiments/{eid}/reveal")
def reveal_experiment(eid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    experiments.reveal(e, actor.label)
    audit.record(db, actor, "lab.experiment_revealed", "lab_experiment", e.id, {})
    db.commit()
    return experiments.experiment_out(db, e, with_summary=True)


@router.get("/experiments/{eid}/runs")
def list_runs(eid: uuid.UUID, sample: str | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    q = select(LabRun).where(LabRun.experiment_id == e.id)
    if sample:
        q = q.where(LabRun.sample_key == sample)
    rows = db.scalars(q.order_by(LabRun.sample_key, LabRun.blind_label, LabRun.repeat)).all()
    src = experiments._samples(db, e)
    return {"samples": {k: {"segments": s["segments"], "title": s["title"], "genre": s.get("genre"),
                            "text_type": s.get("text_type"), "identity_lock": s.get("identity_lock"),
                            "terms": s.get("terms")} for k, s in src.items() if not sample or k == sample},
            "runs": [experiments.run_out(db, r, e) for r in rows], "blind": experiments.hidden(e)}


@router.post("/runs/{rid}/review")
@router.put("/runs/{rid}/review")
def review_run(rid: uuid.UUID, body: ReviewIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    r = db.get(LabRun, rid)
    if r is None:
        raise HTTPException(404, "Run not found")
    try:
        experiments.review(db, r, body.scores, body.critical, body.edit, body.note, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.run_reviewed", "lab_run", r.id, {"score": r.human_score,
                                                                 "critical": len(r.human_critical)})
    db.commit()
    return experiments.run_out(db, r, db.get(LabExperiment, r.experiment_id))


@router.post("/experiments/{eid}/approvals", status_code=201)
def approve_config(eid: uuid.UUID, body: ApprovalIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    try:
        a = experiments.approve_config(db, e, body.config_key, body.tier, body.genre, body.note, actor.label)
    except ValidationFailed as ex:
        _bad(ex)
    audit.record(db, actor, "lab.config_approved", "lab_experiment", e.id,
                 {"config": body.config_key, "tier": body.tier, "production_changed": False})
    db.commit()
    return {"id": str(a.id), "tier": a.tier, "status": a.status,
            "supersedes_id": str(a.supersedes_id) if a.supersedes_id else None, "production_changed": False}


@router.get("/approvals")
def list_approvals(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [experiments.approval_out(a)
            for a in db.scalars(select(LabApproval).order_by(LabApproval.created_at.desc())).all()]


class RevokeIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)


@router.post("/approvals/{aid}/revoke")
def revoke_approval(aid: uuid.UUID, body: RevokeIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    a = db.get(LabApproval, aid)
    if a is None:
        raise HTTPException(404, "Approval not found")
    try:
        experiments.revoke_approval(db, a, actor.label, body.reason)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.approval_revoked", "lab_approval", a.id, {"reason": body.reason})
    db.commit()
    return experiments.approval_out(a)


# ---------------------------------------------------------------- review history

@router.get("/runs/{rid}/reviews")
def run_reviews(rid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = db.get(LabRun, rid)
    if r is None:
        raise HTTPException(404, "Run not found")
    e = db.get(LabExperiment, r.experiment_id)
    return {"final_review_id": str(r.final_review_id) if r.final_review_id else None, "final_basis": r.final_basis,
            "human_score": r.human_score, "blind": experiments.hidden(e),
            "reviews": [experiments.review_out(x) for x in experiments.reviews(db, r)]}


class FinalReviewIn(BaseModel):
    review_id: uuid.UUID


@router.post("/runs/{rid}/final-review")
def final_review(rid: uuid.UUID, body: FinalReviewIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    r = db.get(LabRun, rid)
    if r is None:
        raise HTTPException(404, "Run not found")
    try:
        experiments.set_final_review(db, r, body.review_id, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.final_review_set", "lab_run", r.id, {"review": str(body.review_id)})
    db.commit()
    return experiments.run_out(db, r, db.get(LabExperiment, r.experiment_id))


# ---------------------------------------------------------------- versions, verify, call journal

class VersionIn(BaseModel):
    changes: dict = {}


@router.post("/experiments/{eid}/versions", status_code=201)
def new_version(eid: uuid.UUID, body: VersionIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    allowed = {"title", "sample_keys", "repeats", "judge_ids", "max_budget", "phase_id", "unit_max_cost", "configs",
               "blind", "rubric_id", "chapter_han", "novel_chapters"}
    if set(body.changes) - allowed:
        raise HTTPException(400, f"changes allowed: {sorted(allowed)}")
    try:
        n = experiments.new_version(db, e, actor.label, body.changes)
    except ValidationFailed as ex:
        _bad(ex)
    audit.record(db, actor, "lab.experiment_version_created", "lab_experiment", n.id,
                 {"parent": str(e.id), "version": n.version})
    db.commit()
    return experiments.experiment_out(db, n)


@router.get("/experiments/{eid}/verify")
def verify_experiment(eid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return experiments.verify(db, _exp(db, eid))


@router.get("/experiments/{eid}/calls")
def experiment_calls(eid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    e = _exp(db, eid)
    hide = experiments.hidden(e)
    rows = db.execute(select(LabCall, LabRun.blind_label).join(LabRun, LabRun.id == LabCall.run_id)
                      .where(LabRun.experiment_id == e.id).order_by(LabCall.created_at)).all()
    return [{"id": str(c.id), "run_id": str(c.run_id), "blind_label": label, "stage": c.stage, "status": c.status,
             "model": None if hide else c.model_name, "is_mock": c.is_mock, "cost": c.cost, "error": c.error,
             "created_at": c.created_at.isoformat(), "finished_at": c.finished_at.isoformat() if c.finished_at else None}
            for c, label in rows]


class ReleaseIn(BaseModel):
    note: str = Field(..., min_length=3, max_length=1000)


@router.post("/calls/{cid}/release")
def release_call(cid: uuid.UUID, body: ReleaseIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """After checking the provider's usage for a call of unknown outcome: allow it to be sent again."""
    c = db.get(LabCall, cid)
    if c is None:
        raise HTTPException(404, "Call not found")
    try:
        experiments.release_call(db, c, actor.label, body.note)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.call_released", "lab_call", c.id, {"note": body.note})
    db.commit()
    return {"id": str(c.id), "status": c.status}


# ---------------------------------------------------------------- benchmark campaigns and phases (budget hierarchy)

class PhaseIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=20)
    title: str | None = None
    limit: float = Field(..., ge=0)
    note: str | None = None


class CampaignIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    limit: float = Field(..., gt=0)
    phases: list[PhaseIn] = []
    note: str | None = None


@router.get("/campaigns")
def list_campaigns(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [campaigns.out(db, c) for c in db.scalars(select(LabCampaign).order_by(LabCampaign.created_at.desc())).all()]


@router.post("/campaigns", status_code=201)
def create_campaign(body: CampaignIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        c = campaigns.create(db, body.key, body.title, body.limit, [p.model_dump() for p in body.phases],
                             actor.label, body.note)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.campaign_created", "lab_campaign", c.id, {"limit": body.limit})
    db.commit()
    return campaigns.out(db, c)


def _phase(db: Session, pid) -> LabPhase:
    p = db.get(LabPhase, pid)
    if p is None:
        raise HTTPException(404, "Phase not found")
    return p


class PhaseApproveIn(BaseModel):
    confirm_limit: float = Field(..., ge=0)


@router.post("/phases/{pid}/approve")
def approve_phase(pid: uuid.UUID, body: PhaseApproveIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """The owner's approval of one benchmark phase and its limit. Nothing in a phase spends before it."""
    p = _phase(db, pid)
    try:
        campaigns.approve_phase(db, p, actor.label, body.confirm_limit)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.phase_approved", "lab_phase", p.id, {"limit": float(p.limit_amount)})
    db.commit()
    return campaigns.out(db, db.get(LabCampaign, p.campaign_id))


class PhaseLimitIn(BaseModel):
    limit: float = Field(..., ge=0)


@router.put("/phases/{pid}/limit")
def set_phase_limit(pid: uuid.UUID, body: PhaseLimitIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    p = _phase(db, pid)
    try:
        campaigns.set_limit(db, p, body.limit, actor.label)
    except ValidationFailed as e:
        _bad(e)
    audit.record(db, actor, "lab.phase_limit_set", "lab_phase", p.id, {"limit": body.limit, "needs_approval": True})
    db.commit()
    return campaigns.out(db, db.get(LabCampaign, p.campaign_id))


@router.post("/phases/{pid}/close")
def close_phase(pid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    p = _phase(db, pid)
    campaigns.close(p)
    audit.record(db, actor, "lab.phase_closed", "lab_phase", p.id, {})
    db.commit()
    return campaigns.out(db, db.get(LabCampaign, p.campaign_id))


@router.get("/leaderboard")
def leaderboard(lang: str | None = None, genre: str | None = None, kind: str | None = None,
                actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"rows": experiments.leaderboard(db, lang, genre, kind), "no_automatic_winner": True}


@router.get("/experiments/{eid}/report")
def report(eid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    """Full experiment report (JSON): frozen configuration, forecast vs actual, per-configuration results."""
    e = _exp(db, eid)
    out = experiments.experiment_out(db, e, with_summary=True)
    out["runs"] = [experiments.run_out(db, r, e) for r in db.scalars(
        select(LabRun).where(LabRun.experiment_id == e.id).order_by(LabRun.sample_key, LabRun.config_key)).all()]
    return out
