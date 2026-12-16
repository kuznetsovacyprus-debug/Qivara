"""Benchmark campaigns and phases: the Lab's budget hierarchy (audit A5-budget, owner decision 2026-12-16).

Every paid Lab request is reserved atomically by the AI Router against all levels at once, on its cost upper bound:
  1. global AI Router budgets            (budgets table, scope global)
  2. purpose "benchmark" budget          (budgets table, scope purpose)
  3. campaign                            (cost scope lab_campaign:<id>)
  4. phase P1..P4, shared by all its experiments (lab_phase:<id>)
  5. experiment max_budget               (lab_experiment:<id>)
  6. work unit cap                       (lab_unit:<id>)
Completed costs, active reservations and calls of unknown outcome all count (ledger rows reserved / settled /
unknown). The campaign can spend only what its phases allocate: its scope limit is the sum of the phase limits, so
the unallocated reserve can never be spent automatically. A phase spends nothing until the owner approves it, and
its limit is never raised by the system.
"""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models.base import utcnow
from app.models.lab import LabCampaign, LabPhase
from app.services.ai import budget


def create(db: Session, key: str, title: str, limit: float, phases: list[dict], by: str,
           note: str | None = None) -> LabCampaign:
    if db.scalar(select(LabCampaign).where(LabCampaign.key == key)):
        raise ValidationFailed("campaign key exists")
    lim = Decimal(str(limit))
    alloc = sum((Decimal(str(p["limit"])) for p in phases), Decimal(0))
    if lim <= 0 or alloc > lim:
        raise ValidationFailed(f"phase limits ({alloc}) must fit into the campaign limit ({lim})")
    if len({p["key"] for p in phases}) != len(phases):
        raise ValidationFailed("phase keys must be unique")
    c = LabCampaign(key=key, title=title, limit_amount=lim, currency="USD", note=note, created_by=by,
                    created_at=utcnow())
    db.add(c)
    db.flush()
    for p in phases:
        if Decimal(str(p["limit"])) < 0:
            raise ValidationFailed("a phase limit cannot be negative")
        db.add(LabPhase(campaign_id=c.id, key=p["key"], title=p.get("title") or p["key"],
                        limit_amount=Decimal(str(p["limit"])), status="draft", note=p.get("note"),
                        created_at=utcnow()))
    db.flush()
    return c


def phases(db: Session, c: LabCampaign) -> list[LabPhase]:
    return db.scalars(select(LabPhase).where(LabPhase.campaign_id == c.id).order_by(LabPhase.key)).all()


def allocated(db: Session, c: LabCampaign) -> Decimal:
    return sum((p.limit_amount for p in phases(db, c)), Decimal(0))


def approve_phase(db: Session, p: LabPhase, by: str, confirm_limit: float) -> LabPhase:
    """The owner's written approval of one phase and its limit (the confirmed sum must equal the limit)."""
    if p.status != "draft":
        raise ValidationFailed(f"phase is {p.status}")
    if abs(float(confirm_limit) - float(p.limit_amount)) > 1e-9:
        raise ValidationFailed(f"confirm the phase limit {p.limit_amount} USD to approve it")
    p.status, p.approved_by, p.approved_at = "approved", by, utcnow()
    return p


def set_limit(db: Session, p: LabPhase, limit: float, by: str) -> LabPhase:
    """Change a phase limit (admin). A changed limit needs the owner's approval again; the phases must still fit
    into the campaign limit."""
    c = db.get(LabCampaign, p.campaign_id)
    new = Decimal(str(limit))
    if new < 0 or allocated(db, c) - p.limit_amount + new > c.limit_amount:
        raise ValidationFailed("phase limits must fit into the campaign limit")
    p.limit_amount, p.status, p.approved_by, p.approved_at = new, "draft", None, None
    p.note = ((p.note or "") + f"\nlimit set to {new} by {by} at {utcnow().isoformat()}").strip()
    return p


def close(p: LabPhase) -> None:
    p.status = "closed"


def scopes_for_phase(db: Session, p: LabPhase) -> dict:
    """Cost scopes of a phase and its campaign (campaign limit = what its phases allocate, never more)."""
    c = db.get(LabCampaign, p.campaign_id)
    return {f"lab_campaign:{c.id}": float(min(c.limit_amount, allocated(db, c))),
            f"lab_phase:{p.id}": float(p.limit_amount)}


def out(db: Session, c: LabCampaign) -> dict:
    ps = phases(db, c)
    return {"id": str(c.id), "key": c.key, "title": c.title, "limit": float(c.limit_amount),
            "allocated": float(allocated(db, c)), "unallocated_reserve": float(c.limit_amount - allocated(db, c)),
            "spent": float(budget.scope_spent(db, f"lab_campaign:{c.id}")), "note": c.note,
            "phases": [{"id": str(p.id), "key": p.key, "title": p.title, "limit": float(p.limit_amount),
                        "status": p.status, "approved_by": p.approved_by,
                        "approved_at": p.approved_at.isoformat() if p.approved_at else None,
                        "spent": float(budget.scope_spent(db, f"lab_phase:{p.id}"))} for p in ps]}
