"""AI Model Router extras and AI Benchmark Lab: catalog, free availability check, production profiles,
prompt versions, model history, cost per chapter and novel, benchmark runs (paid runs need admin approval)."""
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import (
    AIModel,
    AIProfile,
    AIPromptVersion,
    AIProvider,
    BenchmarkResult,
    BenchmarkRun,
    Novel,
    SourceChapter,
    UsageLedger,
)
from app.services import audit, settings_store
from app.services.ai import benchmark, catalog
from app.services.audit import Actor

router = APIRouter(prefix="/api/ai", tags=["ai-lab"])


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if e.code == "not_found" else 400, {"code": e.code, "message": str(e)})


@router.get("/catalog")
def get_catalog(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    provs = {p.id: p for p in db.scalars(select(AIProvider)).all()}
    items = []
    for m in db.scalars(select(AIModel).order_by(AIModel.model_name)).all():
        p = provs.get(m.provider_id)
        items.append({**catalog.model_summary(m), "provider": p.name if p else None, "is_mock": bool(p and p.is_mock)})
    return {"models": items, "active_profile": settings_store.get(db, "ai_active_profile"),
            "last_check": settings_store.get(db, "ai_last_availability")}


@router.post("/catalog/seed")
def seed(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        out = catalog.seed_catalog(db)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "ai.catalog_seeded", None, None, out)
    db.commit()
    return out


@router.post("/availability-check")
def availability(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Free: provider model lists only, nothing is generated or billed."""
    out = catalog.check_availability(db)
    audit.record(db, actor, "ai.availability_checked", None, None,
                 {p["provider"]: p["ok"] for p in out["providers"]})
    db.commit()
    return out


@router.get("/profiles")
def profiles(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [catalog.profile_view(db, p) for p in db.scalars(select(AIProfile).order_by(AIProfile.name)).all()]


@router.post("/profiles/{name}/apply")
def apply(name: str, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        out = catalog.apply_profile(db, name, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "ai.profile_applied", "ai_profile", None, out)
    db.commit()
    return out


@router.get("/prompt-versions")
def prompt_versions(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(AIPromptVersion).order_by(AIPromptVersion.task_type, AIPromptVersion.last_seen_at.desc())).all()
    return [{"id": str(r.id), "task_type": r.task_type, "prompt_version": r.prompt_version, "sha256": r.system_sha256[:12],
             "system_text": r.system_text, "first_seen_at": r.first_seen_at.isoformat(),
             "last_seen_at": r.last_seen_at.isoformat(), "uses": r.uses} for r in rows]


@router.get("/model-history")
def model_history(days: int = 30, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    since = datetime.now().astimezone() - timedelta(days=days)
    rows = db.execute(
        select(UsageLedger.provider_name, UsageLedger.model_name, UsageLedger.task_type, UsageLedger.purpose,
               func.count(), func.count().filter(UsageLedger.status == "failed"),
               func.count().filter(UsageLedger.fallback_index > 0),
               func.coalesce(func.sum(UsageLedger.actual_cost), 0), func.coalesce(func.sum(UsageLedger.input_tokens), 0),
               func.coalesce(func.sum(UsageLedger.cached_input_tokens), 0),
               func.coalesce(func.sum(UsageLedger.output_tokens), 0), func.avg(UsageLedger.latency_ms),
               func.min(UsageLedger.created_at), func.max(UsageLedger.created_at))
        .where(UsageLedger.created_at >= since)
        .group_by(UsageLedger.provider_name, UsageLedger.model_name, UsageLedger.task_type, UsageLedger.purpose)
        .order_by(UsageLedger.model_name)).all()
    return [{"provider": p, "model": m, "task_type": t, "purpose": pu, "calls": n, "failed": f, "as_fallback": fb,
             "cost": float(c), "input_tokens": int(i), "cached_input_tokens": int(ci), "output_tokens": int(o),
             "avg_latency_ms": float(lat) if lat is not None else None, "first": a.isoformat(), "last": b.isoformat()}
            for p, m, t, pu, n, f, fb, c, i, ci, o, lat, a, b in rows]


def _cost_rows(db: Session, *where):
    return db.execute(
        select(UsageLedger.chapter_id, UsageLedger.locale, UsageLedger.task_type,
               func.coalesce(func.sum(UsageLedger.actual_cost), 0), func.count(),
               func.coalesce(func.sum(UsageLedger.input_tokens), 0), func.coalesce(func.sum(UsageLedger.cached_input_tokens), 0),
               func.coalesce(func.sum(UsageLedger.output_tokens), 0))
        .where(UsageLedger.status == "settled", *where)
        .group_by(UsageLedger.chapter_id, UsageLedger.locale, UsageLedger.task_type)).all()


@router.get("/costs/novels")
def novel_costs(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.execute(
        select(UsageLedger.novel_id, UsageLedger.locale, func.coalesce(func.sum(UsageLedger.actual_cost), 0), func.count(),
               func.count(func.distinct(UsageLedger.chapter_id)))
        .where(UsageLedger.status == "settled", UsageLedger.novel_id.is_not(None),
               func.coalesce(UsageLedger.purpose, "production") == "production")
        .group_by(UsageLedger.novel_id, UsageLedger.locale)).all()
    per: dict = {}
    for nid, loc, c, n, chs in rows:
        p = per.setdefault(str(nid), {"novel_id": str(nid), "cost": 0.0, "calls": 0, "by_locale": {}})
        p["cost"] += float(c)
        p["calls"] += n
        p["by_locale"][loc or "shared"] = {"cost": float(c), "calls": n, "chapters": chs}
    titles = {str(n.id): n.title_zh for n in db.scalars(select(Novel).where(Novel.id.in_([uuid.UUID(k) for k in per]))).all()} if per else {}
    for k, v in per.items():
        v["title_zh"] = titles.get(k)
    return sorted(per.values(), key=lambda x: -x["cost"])


@router.get("/costs/novels/{nid}/chapters")
def chapter_costs(nid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = _cost_rows(db, UsageLedger.novel_id == nid, func.coalesce(UsageLedger.purpose, "production") == "production")
    seqs = {c.id: (c.sequence, c.title_zh) for c in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == nid)).all()}
    per: dict = {}
    for cid, loc, task, c, n, i, ci, o in rows:
        key = str(cid) if cid else "novel-level"
        p = per.setdefault(key, {"chapter_id": str(cid) if cid else None, "sequence": seqs.get(cid, (None,))[0],
                                 "title_zh": seqs.get(cid, (None, None))[1], "cost": 0.0, "by_task": {}})
        p["cost"] += float(c)
        p["by_task"][f"{task}{':' + loc if loc else ''}"] = {"cost": float(c), "calls": n, "input_tokens": int(i),
                                                             "cached_input_tokens": int(ci), "output_tokens": int(o)}
    total = sum(p["cost"] for p in per.values())
    return {"novel_id": str(nid), "total": total,
            "chapters": sorted(per.values(), key=lambda x: (x["sequence"] is None, x["sequence"] or 0))}


# ---------------------------------------------------------------- benchmark lab

class BenchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    locales: list[str] = ["ru", "en"]
    model_ids: list[uuid.UUID]
    chapter_ids: list[uuid.UUID] = []
    custom_text: str | None = None
    include_edit: bool = True
    judge_model_id: uuid.UUID | None = None
    reasoning: str = Field("off", pattern="^(default|off|on)$")


def run_out(r: BenchmarkRun) -> dict:
    return {"id": str(r.id), "name": r.name, "status": r.status, "locales": r.locales, "model_ids": r.model_ids,
            "chapter_ids": r.chapter_ids, "custom_text": bool(r.custom_text), "include_edit": r.include_edit,
            "reasoning": r.reasoning,
            "judge_model_id": str(r.judge_model_id) if r.judge_model_id else None,
            "estimated_cost": float(r.estimated_cost or 0), "actual_cost": float(r.actual_cost or 0),
            "estimate": r.estimate_details, "summary": r.summary, "created_by": r.created_by,
            "approved_by": r.approved_by, "approved_at": r.approved_at.isoformat() if r.approved_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None, "error": r.error}


@router.get("/benchmarks")
def list_runs(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [run_out(r) for r in db.scalars(select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc()).limit(100)).all()]


@router.post("/benchmarks", status_code=201)
def create_run(body: BenchIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Creates the run with a cost estimate. Nothing is called until an admin approves it."""
    try:
        r = benchmark.create_run(db, name=body.name, locales=body.locales, model_ids=body.model_ids,
                                 chapter_ids=body.chapter_ids, custom_text=body.custom_text,
                                 include_edit=body.include_edit, judge_model_id=body.judge_model_id, by=actor.label,
                                 reasoning=body.reasoning)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "ai.benchmark_created", "benchmark_run", r.id, {"estimated_cost": float(r.estimated_cost)})
    db.commit()
    return run_out(r)


@router.post("/benchmarks/{rid}/approve")
def approve_run(rid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    r = db.get(BenchmarkRun, rid)
    if r is None:
        raise HTTPException(404, "run not found")
    try:
        job = benchmark.approve(db, r, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "ai.benchmark_approved", "benchmark_run", r.id, {"estimated_cost": float(r.estimated_cost)})
    db.commit()
    return {**run_out(r), "job_id": str(job.id)}


@router.post("/benchmarks/{rid}/cancel")
def cancel_run(rid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    r = db.get(BenchmarkRun, rid)
    if r is None:
        raise HTTPException(404, "run not found")
    if r.status != "awaiting_approval":
        raise HTTPException(400, {"code": "invalid_state", "message": f"run is {r.status}"})
    r.status = "cancelled"
    audit.record(db, actor, "ai.benchmark_cancelled", "benchmark_run", r.id, None)
    db.commit()
    return run_out(r)


@router.get("/benchmarks/{rid}")
def get_run(rid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    r = db.get(BenchmarkRun, rid)
    if r is None:
        raise HTTPException(404, "run not found")
    samples = benchmark._samples(db, r)
    res = db.scalars(select(BenchmarkResult).where(BenchmarkResult.run_id == r.id)
                     .order_by(BenchmarkResult.locale, BenchmarkResult.model_name)).all()
    return {**run_out(r),
            "sources": [{"chapter_id": str(s["chapter_id"]) if s["chapter_id"] else None, "sequence": s["sequence"],
                         "title": s["title"], "blocks": [{"block_id": b["block_id"], "text": b["text"]} for b in s["blocks"]]}
                        for s in samples],
            "results": [{"id": str(x.id), "model_id": str(x.model_id), "model_name": x.model_name, "provider": x.provider_name,
                         "locale": x.locale, "chapter_id": str(x.chapter_id) if x.chapter_id else None, "status": x.status,
                         "final_blocks": x.final_blocks, "draft_blocks": x.draft_blocks, "metrics": x.metrics,
                         "judge_scores": x.judge_scores, "manual_scores": x.manual_scores, "manual_by": x.manual_by,
                         "cost": float(x.cost or 0), "input_tokens": x.input_tokens,
                         "cached_input_tokens": x.cached_input_tokens, "output_tokens": x.output_tokens,
                         "latency_ms": x.latency_ms, "error": x.error} for x in res]}


@router.post("/benchmarks/results/{res_id}/scores")
def manual_scores(res_id: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        r = benchmark.set_manual_scores(db, res_id, body, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "ai.benchmark_scored", "benchmark_result", r.id, None)
    db.commit()
    return {"id": str(r.id), "manual_scores": r.manual_scores}
