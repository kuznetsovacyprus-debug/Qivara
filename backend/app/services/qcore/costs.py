"""Cost control for adaptation discovery (spec §13): counters, daily/monthly limits, statistics.

Order of work is always: registry/exact matching (free) -> metadata cache (free) -> open structured APIs
(counted queries) -> AI extraction (paid, only for text that needs reading). Paid AI spend is also subject to the
global AI budgets and kill switch of the AI router (task type `adaptation_matching`).
"""
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import AdaptationLink, MatchingUsage
from app.models.base import utcnow
from app.services import settings_store

METRICS = ("search_queries", "cache_hits", "ai_calls", "errors", "links_confirmed_auto", "links_confirmed_manual",
           "links_pending", "links_rejected", "candidates_created")


class LimitReached(Exception):
    def __init__(self, what: str):
        super().__init__(what)
        self.what = what


def count(db: Session, metric: str, adapter: str = "-", n: int = 1, cost: float = 0.0) -> None:
    stmt = insert(MatchingUsage).values(day=utcnow().date(), metric=metric, adapter=adapter[:40], count=n, cost=cost)
    stmt = stmt.on_conflict_do_update(
        index_elements=["day", "metric", "adapter"],
        set_={"count": MatchingUsage.count + n, "cost": MatchingUsage.cost + cost})
    db.execute(stmt)


def _sum(db: Session, metric: str, since: date, field=MatchingUsage.count) -> float:
    return float(db.scalar(select(func.coalesce(func.sum(field), 0)).where(
        MatchingUsage.metric == metric, MatchingUsage.day >= since)) or 0)


def _month_start(d: date) -> date:
    return d.replace(day=1)


def check_search(db: Session) -> None:
    today = utcnow().date()
    day_lim = settings_store.get(db, "matching_daily_search_limit")
    mon_lim = settings_store.get(db, "matching_monthly_search_limit")
    if day_lim is not None and _sum(db, "search_queries", today) >= int(day_lim):
        raise LimitReached("daily search query limit")
    if mon_lim is not None and _sum(db, "search_queries", _month_start(today)) >= int(mon_lim):
        raise LimitReached("monthly search query limit")


def check_ai(db: Session) -> None:
    if not settings_store.get(db, "matching_ai_enabled"):
        raise LimitReached("AI extraction disabled in Matching Settings")
    today = utcnow().date()
    day_lim = settings_store.get(db, "matching_ai_daily_cost_limit")
    mon_lim = settings_store.get(db, "matching_ai_monthly_cost_limit")
    if day_lim is not None and _sum(db, "ai_calls", today, MatchingUsage.cost) >= float(day_lim):
        raise LimitReached("daily AI cost limit")
    if mon_lim is not None and _sum(db, "ai_calls", _month_start(today), MatchingUsage.cost) >= float(mon_lim):
        raise LimitReached("monthly AI cost limit")


def stats(db: Session, days: int = 30) -> dict:
    since = utcnow().date() - timedelta(days=days - 1)
    rows = db.execute(select(MatchingUsage.metric, MatchingUsage.adapter, func.sum(MatchingUsage.count),
                             func.sum(MatchingUsage.cost)).where(MatchingUsage.day >= since)
                      .group_by(MatchingUsage.metric, MatchingUsage.adapter)).all()
    by_metric: dict[str, dict] = {}
    for metric, adapter, n, cost in rows:
        m = by_metric.setdefault(metric, {"count": 0, "cost": 0.0, "by_adapter": {}})
        m["count"] += int(n or 0)
        m["cost"] += float(cost or 0)
        m["by_adapter"][adapter] = int(n or 0)
    total_cost = sum(v["cost"] for v in by_metric.values())
    auto = by_metric.get("links_confirmed_auto", {}).get("count", 0)
    manual = by_metric.get("links_confirmed_manual", {}).get("count", 0)
    confirmed_total = auto + manual
    status_counts = dict(db.execute(select(AdaptationLink.status, func.count()).group_by(AdaptationLink.status)).all())
    return {
        "period_days": days,
        "search_queries": by_metric.get("search_queries", {}).get("count", 0),
        "cache_hits": by_metric.get("cache_hits", {}).get("count", 0),
        "ai_calls": by_metric.get("ai_calls", {}).get("count", 0),
        "cost": round(total_cost, 6),
        "cost_per_confirmed_match": round(total_cost / confirmed_total, 6) if confirmed_total else None,
        "auto_confirmed": auto, "manually_confirmed": manual,
        "auto_confirm_rate": round(auto / confirmed_total, 3) if confirmed_total else None,
        "errors": by_metric.get("errors", {}).get("count", 0),
        "by_metric": by_metric, "links_by_status": status_counts,
        "limits": {k: settings_store.get(db, k) for k in (
            "matching_daily_search_limit", "matching_monthly_search_limit", "matching_ai_daily_cost_limit",
            "matching_ai_monthly_cost_limit")},
    }
