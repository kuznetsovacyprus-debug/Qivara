"""Budget checks with reservation. Reservations are serialized with a Postgres advisory lock so two workers
cannot both pass a limit check that only one of them fits into."""
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.errors import BudgetExceeded
from app.models import Budget, UsageLedger
from app.models.base import utcnow
from app.services import notify
from app.services.reports import report_tz

BUDGET_LOCK_KEY = 72_001


def period_start(db: Session, period: str, now: datetime | None = None) -> datetime | None:
    tz = report_tz(db)
    now = (now or utcnow()).astimezone(tz)
    if period == "day":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return None  # total


def applicable_budgets(db: Session, *, currency: str, novel_id=None, locale=None, task_type=None,
                       provider_name=None, model_id=None, chapter_id=None, purpose=None) -> list[Budget]:
    rows = db.scalars(select(Budget).where(Budget.enabled.is_(True), Budget.currency == currency)).all()
    out = []
    for b in rows:
        if b.scope == "global" \
                or (b.scope == "provider" and provider_name and b.scope_value == provider_name) \
                or (b.scope == "model" and model_id and b.scope_value == str(model_id)) \
                or (b.scope == "chapter" and chapter_id and b.scope_value == str(chapter_id)) \
                or (b.scope == "purpose" and purpose and b.scope_value == purpose) \
                or (b.scope == "novel" and novel_id and b.scope_value == str(novel_id)) \
                or (b.scope == "locale" and locale and b.scope_value == locale) \
                or (b.scope == "task_type" and task_type and b.scope_value == task_type):
            out.append(b)
    return out


def spent(db: Session, b: Budget) -> Decimal:
    q = select(func.coalesce(func.sum(
        func.coalesce(UsageLedger.actual_cost, UsageLedger.estimated_cost)), 0)).where(
        UsageLedger.currency == b.currency, UsageLedger.status.in_(("reserved", "settled", "unknown")))
    start = period_start(db, b.period)
    if start is not None:
        q = q.where(UsageLedger.created_at >= start)
    if b.scope == "provider":
        q = q.where(UsageLedger.provider_name == b.scope_value)
    elif b.scope == "model":
        q = q.where(UsageLedger.model_id == b.scope_value)
    elif b.scope == "chapter":
        q = q.where(UsageLedger.chapter_id == b.scope_value)
    elif b.scope == "purpose":
        q = q.where(UsageLedger.purpose == b.scope_value)
    elif b.scope == "novel":
        q = q.where(UsageLedger.novel_id == b.scope_value)
    elif b.scope == "locale":
        q = q.where(UsageLedger.locale == b.scope_value)
    elif b.scope == "task_type":
        q = q.where(UsageLedger.task_type == b.scope_value)
    return Decimal(db.scalar(q) or 0)


def scope_spent(db: Session, tag: str) -> Decimal:
    """Settled costs, active reservations and calls of unknown outcome (at their estimate) of one cost scope."""
    q = select(func.coalesce(func.sum(func.coalesce(UsageLedger.actual_cost, UsageLedger.estimated_cost)), 0)).where(
        UsageLedger.status.in_(("reserved", "settled", "unknown")), UsageLedger.scopes.contains([tag]))
    return Decimal(db.scalar(q) or 0)


def reserve(db: Session, ledger: UsageLedger, dedup_minutes: int = 0, scope_limits: dict | None = None) -> None:
    """Check every applicable budget and every scope limit (and, for paid calls, that the identical request is not
    already in flight or of unknown outcome), then insert the reservation row - all under one advisory lock, so
    parallel workers can never pass a limit that only one of them fits into. Caller commits."""
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BUDGET_LOCK_KEY})
    if dedup_minutes and ledger.idempotency_key:
        dup = db.scalar(select(UsageLedger).where(
            UsageLedger.idempotency_key == ledger.idempotency_key,
            ((UsageLedger.status == "reserved") & (UsageLedger.created_at >= utcnow() - timedelta(minutes=dedup_minutes)))
            | (UsageLedger.status == "unknown")).limit(1))
        if dup is not None:
            from app.core.errors import ProviderError

            what = "is still in flight" if dup.status == "reserved" else "has an unknown outcome (may be billed)"
            raise ProviderError(f"The identical paid request {what} (ledger {dup.id}); not sent again",
                                code="duplicate_request", retryable=dup.status == "reserved",
                                details={"ledger_id": str(dup.id)})
    est = Decimal(ledger.estimated_cost)
    for b in applicable_budgets(db, currency=ledger.currency, novel_id=ledger.novel_id, locale=ledger.locale,
                                task_type=ledger.task_type, provider_name=ledger.provider_name,
                                model_id=ledger.model_id, chapter_id=ledger.chapter_id, purpose=ledger.purpose):
        used = spent(db, b)
        if used + est > b.limit_amount:
            start = period_start(db, b.period)
            _breach_alert(b, used, est, start)
            raise BudgetExceeded(
                f"{b.period} budget ({b.scope}{':' + b.scope_value if b.scope_value else ''}) would be exceeded: "
                f"spent {used:.4f} + estimate {est:.4f} > limit {b.limit_amount} {b.currency}",
                details={"budget_id": str(b.id)},
            )
        if b.limit_amount > 0 and (used + est) * 100 >= b.limit_amount * b.alert_threshold_pct:
            start = period_start(db, b.period)
            notify.alert(db, "warning", "budget",
                         f"Budget {b.alert_threshold_pct}% threshold reached ({b.scope} {b.period})",
                         f"spent {used + est:.2f} of {b.limit_amount} {b.currency}",
                         dedup_key=f"budget_threshold:{b.id}:{start.date() if start else 'total'}")
    for tag, limit in sorted((scope_limits or {}).items()):
        if limit is None:
            continue
        used = scope_spent(db, tag)
        if used + est > Decimal(str(limit)):
            raise BudgetExceeded(f"limit of {tag} would be exceeded: spent and reserved {used:.6f} + upper bound "
                                 f"{est:.6f} > limit {Decimal(str(limit)):.6f}", details={"scope": tag})
    db.add(ledger)
    db.flush()


def budget_status(db: Session) -> list[dict]:
    out = []
    for b in db.scalars(select(Budget).order_by(Budget.scope, Budget.period)).all():
        used = spent(db, b)
        out.append({"id": str(b.id), "scope": b.scope, "scope_value": b.scope_value, "period": b.period,
                    "currency": b.currency, "limit": float(b.limit_amount), "spent": float(used),
                    "pct": float(used / b.limit_amount * 100) if b.limit_amount else None, "enabled": b.enabled,
                    "alert_threshold_pct": b.alert_threshold_pct})
    return out


def _breach_alert(b: Budget, used, est, start) -> None:
    """Immediate critical alert on a budget breach, written in its own transaction: the caller rolls back the
    refused call, the alert must still go out. One per budget and period."""
    from app.core.db import session_scope

    with session_scope() as db2:
        notify.alert(db2, "critical", "budget", f"Budget limit reached: {b.scope} {b.period}",
                     f"Refused an AI call: spent {used:.2f} + estimate {est:.2f} > limit {b.limit_amount} {b.currency}. "
                     "Raise the limit or wait for the next period.",
                     dedup_key=f"budget_breach:{b.id}:{start.date() if start else 'total'}", link="/costs")
