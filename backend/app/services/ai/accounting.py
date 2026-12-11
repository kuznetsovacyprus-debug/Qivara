"""AI cost accounting (Translation Lab phase B).

Confirmed vs forecast: a settled row with provider usage is confirmed (cost_basis=provider_usage); a settled row
without usage, a reservation still in flight and a call of unknown outcome are counted at our estimate and shown
apart. Failed calls, empty paid answers, retries (attempt > 0), repairs and fallbacks are shown separately, so the
cost of an accepted chapter includes everything that was paid to get it.
"""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import case, func, literal_column, select
from sqlalchemy.orm import Session

from app.models import ChapterTranslation, UsageLedger
from app.models.base import utcnow

ACCEPTED = ("approved", "exported")


def _amount():
    return func.coalesce(UsageLedger.actual_cost, UsageLedger.estimated_cost)


def _outcome():
    return case(
        (UsageLedger.status == "unknown", "unknown"),
        (UsageLedger.status == "reserved", "in_flight"),
        (UsageLedger.status == "failed", "failed"),
        (UsageLedger.error_type == "empty_output", "empty_output"),
        (UsageLedger.attempt > 0, "retry_ok"),
        (UsageLedger.prompt_version.like("%-repair"), "repair"),
        (UsageLedger.fallback_index > 0, "fallback_ok"),
        else_="ok",
    )


def _basis():
    return case(
        ((UsageLedger.status == "settled") & (UsageLedger.cost_basis == "provider_usage"), "confirmed"),
        else_="estimated",
    )


def breakdown(db: Session, days: int = 30, purpose: str | None = None) -> dict:
    since = utcnow() - timedelta(days=days)
    base = [UsageLedger.created_at >= since, UsageLedger.is_mock.is_(False),
            UsageLedger.status.in_(("settled", "reserved", "unknown", "failed"))]
    if purpose:
        base.append(UsageLedger.purpose == purpose)

    def group(col, label: str) -> list[dict]:
        # GROUP BY 1, 2: by output position, so CASE expressions with bound values group correctly
        rows = db.execute(select(col.label("k"), _basis().label("b"), func.count(), func.sum(_amount()),
                                 func.sum(func.coalesce(UsageLedger.input_tokens, 0)),
                                 func.sum(func.coalesce(UsageLedger.output_tokens, 0)),
                                 func.sum(func.coalesce(UsageLedger.reasoning_tokens, 0)))
                          .where(*base).group_by(literal_column("1"), literal_column("2"))).all()
        out: dict = {}
        for k, b, n, amt, tin, tout, treason in rows:
            e = out.setdefault(k or "—", {label: k or "—", "calls": 0, "confirmed": 0.0, "estimated": 0.0,
                                          "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0})
            e["calls"] += n
            e[b] += float(amt or 0)
            e["input_tokens"] += int(tin or 0)
            e["output_tokens"] += int(tout or 0)
            e["reasoning_tokens"] += int(treason or 0)
        for e in out.values():
            e["total"] = round(e["confirmed"] + e["estimated"], 6)
        return sorted(out.values(), key=lambda e: -e["total"])

    return {"days": days, "since": since.isoformat(), "purpose": purpose,
            "by_locale": group(UsageLedger.locale, "locale"), "by_outcome": group(_outcome(), "outcome"),
            "by_provider": group(UsageLedger.provider_name, "provider"), "by_model": group(UsageLedger.model_name, "model"),
            "by_task": group(UsageLedger.task_type, "task_type"), "by_purpose": group(UsageLedger.purpose, "purpose")}


def chapter_costs(db: Session, novel_id=None) -> dict:
    """Cost per chapter and language, everything included (drafts, edits, repairs, retries, failed and empty paid
    calls), and the average cost of an accepted chapter (status approved or exported) per language."""
    q = (select(UsageLedger.chapter_id, UsageLedger.locale, func.sum(_amount()), func.count(),
                func.sum(case((UsageLedger.status == "failed", 1), else_=0)),
                func.sum(case((UsageLedger.attempt > 0, 1), else_=0)),
                func.sum(case((_basis() == "confirmed", _amount()), else_=0)))
         .where(UsageLedger.chapter_id.is_not(None), UsageLedger.is_mock.is_(False),
                UsageLedger.purpose == "production", UsageLedger.status.in_(("settled", "unknown", "reserved", "failed")))
         .group_by(UsageLedger.chapter_id, UsageLedger.locale))
    if novel_id:
        q = q.where(UsageLedger.novel_id == novel_id)
    rows = db.execute(q).all()
    status = {(ct.chapter_id, ct.locale): ct.status for ct in db.scalars(select(ChapterTranslation)).all()}
    per_locale: dict = {}
    chapters = []
    for ch_id, loc, amt, n, failed, retries, confirmed in rows:
        st = status.get((ch_id, loc))
        amt = Decimal(amt or 0)
        chapters.append({"chapter_id": str(ch_id), "locale": loc, "status": st, "cost": float(amt),
                         "confirmed": float(confirmed or 0), "calls": n, "failed_calls": int(failed or 0),
                         "retries": int(retries or 0), "accepted": st in ACCEPTED})
        e = per_locale.setdefault(loc or "—", {"locale": loc or "—", "accepted_chapters": 0, "accepted_cost": 0.0,
                                               "other_chapters": 0, "other_cost": 0.0})
        if st in ACCEPTED:
            e["accepted_chapters"] += 1
            e["accepted_cost"] += float(amt)
        else:
            e["other_chapters"] += 1
            e["other_cost"] += float(amt)
    for e in per_locale.values():
        e["cost_per_accepted_chapter"] = round(e["accepted_cost"] / e["accepted_chapters"], 6) \
            if e["accepted_chapters"] else None
    return {"by_locale": sorted(per_locale.values(), key=lambda e: e["locale"]), "chapters": chapters,
            "accepted_statuses": list(ACCEPTED)}
