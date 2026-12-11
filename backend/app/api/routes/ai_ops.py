"""AI Operations (Translation Lab phase B): Pause / Resume, Global AI Kill Switch, error and stop journal, circuit
breakers, calls of unknown outcome, price history, cost breakdown (EN/RU, confirmed vs estimated) and the cost of
an accepted chapter. The switches are enforced in the AI Router itself, not only here."""
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, operator, viewer
from app.core.db import get_db
from app.core.security import role_at_least
from app.models import AICircuit, AIEvent, AIModel, Job, UsageLedger
from app.models.base import utcnow
from app.services import audit, notify, settings_store
from app.services.ai import accounting, registry
from app.services.audit import Actor

router = APIRouter(prefix="/api/ai", tags=["ai-ops"])


def _controls(db: Session) -> dict:
    from app.core.config import get_settings

    held = db.scalar(select(Job.id).where(Job.status == "queued", Job.last_error_code.in_(("ai_paused", "ai_kill_switch")))
                     .limit(1))
    return {"paused": bool(settings_store.get(db, "ai_paused")), "kill_switch": bool(settings_store.get(db, "ai_kill_switch")),
            "live_calls_enabled": get_settings().ai_live_calls_enabled, "jobs_held": held is not None}


@router.get("/control")
def control(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return _controls(db)


class ControlIn(BaseModel):
    paused: bool | None = None
    kill_switch: bool | None = None
    reason: str | None = Field(None, max_length=500)


@router.post("/control")
def set_control(body: ControlIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    from app.services.ai.router import event

    by = actor.label or actor.type
    if body.kill_switch is not None:
        if not role_at_least(actor.role, "admin"):
            raise HTTPException(403, "Only an admin can switch the global AI kill switch")
        settings_store.set_value(db, "ai_kill_switch", body.kill_switch, by=by)
        audit.record(db, actor, "ai.kill_switch", "setting", None, {"on": body.kill_switch, "reason": body.reason})
        notify.alert(db, "critical" if body.kill_switch else "info", "api",
                     f"Global AI kill switch {'ON' if body.kill_switch else 'off'}", f"by {by}. {body.reason or ''}",
                     dedup_key=f"kill_switch:{body.kill_switch}:{utcnow().isoformat()[:16]}", link="/ai/operations")
    if body.paused is not None:
        settings_store.set_value(db, "ai_paused", body.paused, by=by)
        audit.record(db, actor, "ai.pause" if body.paused else "ai.resume", "setting", None, {"reason": body.reason})
    db.commit()
    if body.kill_switch is not None:
        event("kill_switch_on" if body.kill_switch else "kill_switch_off", f"by {by}. {body.reason or ''}",
              severity="critical" if body.kill_switch else "info")
    if body.paused is not None:
        event("paused" if body.paused else "resumed", f"by {by}. {body.reason or ''}", severity="warning")
        if not body.paused:
            # held jobs wait at most AI_HOLD_RECHECK_SECONDS; on Resume they are due at once
            for j in db.scalars(select(Job).where(Job.status == "queued",
                                                  Job.last_error_code.in_(("ai_paused", "ai_kill_switch")))).all():
                j.next_run_at = utcnow()
            db.commit()
    return _controls(db)


@router.get("/events")
def events(kind: str | None = None, limit: int = 200, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(AIEvent).order_by(AIEvent.created_at.desc()).limit(min(limit, 1000))
    if kind:
        q = q.where(AIEvent.kind == kind)
    return [{"id": str(e.id), "created_at": e.created_at.isoformat(), "kind": e.kind, "severity": e.severity,
             "provider": e.provider_name, "model": e.model_name, "task_type": e.task_type, "locale": e.locale,
             "novel_id": str(e.novel_id) if e.novel_id else None, "chapter_id": str(e.chapter_id) if e.chapter_id else None,
             "job_id": str(e.job_id) if e.job_id else None, "ledger_id": str(e.ledger_id) if e.ledger_id else None,
             "message": e.message, "details": e.details} for e in db.scalars(q).all()]


@router.get("/circuits")
def circuits(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [{"key": c.key, "state": c.state, "consecutive_failures": c.consecutive_failures,
             "opened_at": c.opened_at.isoformat() if c.opened_at else None,
             "open_until": c.open_until.isoformat() if c.open_until else None, "last_error": c.last_error}
            for c in db.scalars(select(AICircuit).order_by(AICircuit.key)).all()]


@router.post("/circuits/reset")
def reset_circuit(key: str, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    c = db.get(AICircuit, key)
    if c is None:
        raise HTTPException(404, "Circuit not found")
    c.state, c.consecutive_failures, c.open_until, c.updated_at = "closed", 0, None, utcnow()
    audit.record(db, actor, "ai.circuit_reset", "ai_circuit", None, {"key": key})
    db.commit()
    return {"ok": True}


@router.get("/unknown-calls")
def unknown_calls(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(UsageLedger).where(UsageLedger.status == "unknown").order_by(UsageLedger.created_at)).all()
    return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "provider": r.provider_name, "model": r.model_name,
             "task_type": r.task_type, "locale": r.locale, "chapter_id": str(r.chapter_id) if r.chapter_id else None,
             "estimated_cost": float(r.estimated_cost), "error": r.error} for r in rows]


class SettleIn(BaseModel):
    billed: bool
    actual_cost: Decimal | None = Field(None, ge=0)  # from the provider's usage page, when billed
    note: str | None = Field(None, max_length=500)


@router.post("/unknown-calls/{lid}/settle")
def settle_unknown(lid: uuid.UUID, body: SettleIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """A person settles a call of unknown outcome after checking the provider's usage. Until then the identical
    request is not sent again and its estimate counts against the budgets."""
    r = db.get(UsageLedger, lid)
    if r is None or r.status != "unknown":
        raise HTTPException(404, "No call of unknown outcome with this id")
    r.settled_at, r.resolved_by = utcnow(), actor.label or actor.type
    if body.billed:
        r.status, r.actual_cost = "settled", body.actual_cost if body.actual_cost is not None else r.estimated_cost
        r.cost_basis = "provider_usage" if body.actual_cost is not None else "estimate"
    else:
        r.status, r.actual_cost, r.cost_basis = "released", Decimal(0), "none"
    r.error = f"{r.error or ''} | settled by {r.resolved_by}: billed={body.billed}. {body.note or ''}"[:1000]
    audit.record(db, actor, "ai.unknown_settled", "usage_ledger", r.id, {"billed": body.billed,
                                                                          "actual_cost": str(body.actual_cost)})
    db.commit()
    return {"ok": True, "status": r.status}


@router.get("/models/{mid}/prices")
def model_prices(mid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if db.get(AIModel, mid) is None:
        raise HTTPException(404, "Model not found")
    return registry.price_history(db, mid)


@router.get("/costs/breakdown")
def costs_breakdown(days: int = 30, purpose: str | None = None, actor: Actor = Depends(viewer),
                    db: Session = Depends(get_db)):
    return accounting.breakdown(db, max(1, min(days, 366)), purpose)


@router.get("/costs/accepted-chapters")
def accepted_chapters(novel_id: uuid.UUID | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return accounting.chapter_costs(db, novel_id)
