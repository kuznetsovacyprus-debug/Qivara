"""Translation Priority Engine: 0..100 per work from observed data only.

Components (default weights, editable in settings `adaptation_priority_weights`):
adaptation_popularity 25, interest_growth 20, premiere_proximity 20, search_demand 15, translation_gap 10,
user_activity 10. A component without data is "unknown": it is left out and the score is computed over the
known weight; `coverage` says how much weight had data. Ordering uses
effective = priority x (floor + (1 - floor) x coverage) x (1 or general_queue_factor) + collection boost,
unless the owner set a manual priority.
"""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ClusterAnalyticsDaily, ContentCluster, DramaAdaptation, SignalObservation
from app.models.base import utcnow
from app.services import settings_store
from app.services.adaptation import clusters

DEFAULT_WEIGHTS = {"adaptation_popularity": 25, "interest_growth": 20, "premiere_proximity": 20,
                   "search_demand": 15, "translation_gap": 10, "user_activity": 10}
ACTIVITY_METRICS = ("drama_page_views", "novel_page_views", "drama_to_novel_clicks", "novel_to_drama_clicks",
                    "translation_subscriptions", "reader_engagement")


def weights(db: Session) -> dict:
    w = settings_store.get(db, "adaptation_priority_weights") or DEFAULT_WEIGHTS
    return {k: float(w.get(k, 0)) for k in DEFAULT_WEIGHTS}


def _pct(v: float, pool: list) -> float:
    if not pool:
        return 0.5
    below = sum(1 for x in pool if x < v)
    equal = sum(1 for x in pool if x == v)
    return (below + 0.5 * equal) / len(pool)


def _context(db: Session) -> dict:
    """Pools for percentiles across all works/dramas, so each value is ranked against the catalog."""
    latest: dict = {}  # (subject_type, subject_id, metric, locale) -> (observed_at, value)
    series: dict = {}
    window = int(settings_store.get(db, "trending_window_days") or 30)
    since = utcnow() - timedelta(days=window * 2)
    for o in db.scalars(select(SignalObservation).order_by(SignalObservation.observed_at)).all():
        k = (o.subject_type, o.subject_id, o.metric, o.locale)
        latest[k] = (o.observed_at, o.value)
        if o.observed_at >= since:
            series.setdefault(k, []).append((o.observed_at, o.value))
    pop_pool: dict = {}
    search_pool: list = []
    for (st, _sid, metric, _loc), (_at, v) in latest.items():
        if metric.startswith("search_volume"):
            search_pool.append(v)
        elif st == "drama":
            pop_pool.setdefault(metric, []).append(v)
    growth: dict = {}
    cutoff = utcnow() - timedelta(days=window)
    for k, pts in series.items():
        base = [v for at, v in pts if at < cutoff] or [pts[0][1]]
        recent = [v for at, v in pts if at >= cutoff]
        if len(pts) >= 2 and recent and base[-1] > 0:
            growth[k] = (recent[-1] - base[-1]) / base[-1]
    act_from = utcnow().date() - timedelta(days=window)
    activity = {cid: float(v) for cid, v in db.execute(
        select(ClusterAnalyticsDaily.cluster_id, func.sum(ClusterAnalyticsDaily.value))
        .where(ClusterAnalyticsDaily.day >= act_from, ClusterAnalyticsDaily.metric.in_(ACTIVITY_METRICS))
        .group_by(ClusterAnalyticsDaily.cluster_id)).all()}
    return {"latest": latest, "pop_pool": pop_pool, "search_pool": search_pool, "growth": growth,
            "growth_pool": list(growth.values()), "activity": activity, "activity_pool": list(activity.values()),
            "queue_statuses": clusters.queue_statuses(db)}


def _dramas(db: Session, c: ContentCluster) -> list[DramaAdaptation]:
    return [d for d in clusters.adaptations(db, c)
            if d.match_status != "disputed" and d.relationship != "original_screenplay"]


def c_popularity(db, c, ds, ctx):
    vals, ev = [], []
    for d in ds:
        for (st, sid, metric, _loc), (at, v) in ctx["latest"].items():
            if st == "drama" and sid == d.id and not metric.startswith("search_volume"):
                p = _pct(v, ctx["pop_pool"].get(metric, []))
                vals.append(p)
                ev.append(f"{d.title_en or d.title_zh}: {metric}={v:g} ({at.date()}), percentile {p:.0%}")
    return (max(vals) if vals else None), ev


def c_growth(db, c, ds, ctx):
    ids = {("drama", d.id) for d in ds} | {("cluster", c.id)}
    vals, ev = [], []
    for k, g in ctx["growth"].items():
        if (k[0], k[1]) in ids:
            pool = ctx["growth_pool"]
            p = _pct(g, pool) if len(pool) >= 3 else max(0.0, min(1.0, g / 0.5))
            vals.append(p)
            ev.append(f"{k[2]}{'/' + k[3] if k[3] else ''}: {g:+.0%} in the window → {p:.2f}")
    return (max(vals) if vals else None), ev


def c_premiere(db, c, ds, ctx):
    today = utcnow().date()
    recent_days = int(settings_store.get(db, "recent_release_days") or 90)
    best, ev = None, []
    for d in ds:
        v = None
        if d.premiere_status == "airing" or (d.premiere_date and d.premiere_date <= today
                                             and (d.end_date is None or d.end_date >= today)
                                             and d.premiere_status not in ("aired", "cancelled")
                                             and d.end_date is not None):
            v = 1.0
        elif d.premiere_status == "cancelled":
            v = 0.0
        elif d.premiere_date and d.premiere_date > today:
            days = (d.premiere_date - today).days
            v = 1.0 if days <= 30 else max(0.3, 1.0 - (days - 30) / 335 * 0.7) if days <= 365 else 0.2
        elif d.premiere_date:
            since = (today - (d.end_date or d.premiere_date)).days
            v = 0.8 if since <= recent_days else max(0.1, 0.8 - (since - recent_days) / 365 * 0.7)
        elif d.premiere_status in ("announced", "filming", "post_production", "scheduled"):
            v = 0.4
        if v is not None:
            ev.append(f"{d.title_en or d.title_zh}: {d.premiere_status} {d.premiere_date or ''} → {v:.2f}")
            best = v if best is None else max(best, v)
    return best, ev


def c_search(db, c, ds, ctx):
    ids = {("drama", d.id) for d in ds} | {("cluster", c.id)}
    vals, ev = [], []
    for (st, sid, metric, loc), (at, v) in ctx["latest"].items():
        if (st, sid) in ids and metric.startswith("search_volume"):
            p = _pct(v, ctx["search_pool"])
            vals.append(p)
            ev.append(f"{metric}{'/' + loc if loc else ''}={v:g} ({at.date()}) → {p:.0%}")
    return (max(vals) if vals else None), ev


def c_gap(db, c, ds, ctx):
    av = c.availability or {}
    score, ev = 0.0, []
    for loc in clusters.LOCALES:
        st = (av.get(loc) or {}).get("state", "none")
        g = {"published_complete": 0.0, "published_partial": 0.5, "ready_unpublished": 0.3}.get(st, 1.0)
        score += g / len(clusters.LOCALES)
        ev.append(f"{loc.upper()}: {st}")
    return score, ev


def c_activity(db, c, ds, ctx):
    v = ctx["activity"].get(c.id)
    if v is None:
        return None, []
    p = _pct(v, ctx["activity_pool"])
    return p, [f"{v:g} interactions in the window, percentile {p:.0%}"]


COMPONENTS = {"adaptation_popularity": c_popularity, "interest_growth": c_growth,
              "premiere_proximity": c_premiere, "search_demand": c_search, "translation_gap": c_gap,
              "user_activity": c_activity}


def compute(db: Session, c: ContentCluster, ctx: dict | None = None) -> dict:
    ctx = ctx or _context(db)
    w = weights(db)
    ds = _dramas(db, c)
    num = known_w = 0.0
    breakdown: dict = {}
    for name, fn in COMPONENTS.items():
        value, ev = fn(db, c, ds, ctx)
        breakdown[name] = {"weight": w[name], "value": round(value, 4) if value is not None else None,
                           "known": value is not None, "evidence": ev}
        if value is not None:
            num += w[name] * value
            known_w += w[name]
    total_w = sum(w.values()) or 1.0
    priority = round(100 * num / known_w, 1) if known_w else None
    coverage = round(known_w / total_w, 3)
    in_queue = any(d.match_status in ctx["queue_statuses"] for d in ds)
    queue = "adaptation" if in_queue else "general"
    floor = float(settings_store.get(db, "priority_coverage_floor") or 0.6)
    factor = 1.0 if queue == "adaptation" else float(settings_store.get(db, "general_queue_factor") or 0.5)
    boost = sum(col.priority_boost or 0 for col in clusters.collections_of(db, c) if col.active)
    effective = None
    if priority is not None:
        effective = round(min(100.0, priority * (floor + (1 - floor) * coverage) * factor + boost), 2)
    breakdown["_summary"] = {"priority": priority, "coverage": coverage, "queue": queue, "queue_factor": factor,
                             "coverage_floor": floor, "collection_boost": boost, "effective": effective,
                             "manual_priority": c.manual_priority, "manual_note": c.manual_priority_note}
    c.priority, c.priority_coverage, c.priority_effective = priority, coverage, effective
    c.priority_queue, c.priority_breakdown, c.priority_at = queue, breakdown, utcnow()
    return breakdown


def recompute_all(db: Session) -> int:
    ctx = _context(db)
    rows = db.scalars(select(ContentCluster)).all()
    for c in rows:
        compute(db, c, ctx)
    return len(rows)


def set_manual(db: Session, c: ContentCluster, value: float | None, note: str | None, by: str) -> None:
    if value is not None and not 0 <= float(value) <= 100:
        from app.core.errors import ValidationFailed

        raise ValidationFailed("manual priority must be between 0 and 100", code="invalid_priority")
    c.manual_priority = float(value) if value is not None else None
    c.manual_priority_note = f"{note or ''} ({by}, {utcnow().date()})".strip() if value is not None else None
