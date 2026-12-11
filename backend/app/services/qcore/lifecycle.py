"""Work lifecycle in Core: RU/EN localization status, publication, rights/permission statuses, and the
Translation Priority Score fed by Drama demand (spec §8, §9, §14).

Translation status is derived from Factory's own chapter_translations; Core never starts a translation.
Publication of a localization is an explicit action guarded by Factory's rights gate.
"""
import math
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import (
    AdaptationLink,
    ChapterTranslation,
    DiscoveryCandidate,
    Drama,
    DramaAdaptation,
    DramaDemandDaily,
    DramaImportCandidate,
    Novel,
    SourceChapter,
    Work,
    WorkLocalization,
    WorkSubscription,
)
from app.models.base import utcnow
from app.services import rights, settings_store
from app.services.qcore import events

log = get_logger(__name__)
DONE = ("approved", "exported")
NOT_STARTED = ("source_pending", "parsed", "analyzed", "paused")
DEFAULT_WEIGHTS = {"drama_popularity": 20, "card_views": 10, "searches": 10, "favorites": 10, "novel_clicks": 10,
                   "premiere_proximity": 15, "interest_growth": 10, "announced_adaptation": 5,
                   "missing_translation": 10}
ANNOUNCED = ("announced", "filming", "post_production", "scheduled")


def locales(db: Session) -> list[str]:
    return list(settings_store.get(db, "translation_locales") or ["ru", "en"])


def localization(db: Session, w: Work, locale: str) -> WorkLocalization:
    loc = db.scalar(select(WorkLocalization).where(WorkLocalization.work_id == w.id, WorkLocalization.locale == locale))
    if loc is None:
        loc = WorkLocalization(work_id=w.id, locale=locale, status="none", status_changed_at=utcnow())
        db.add(loc)
        db.flush()
    return loc


def _set_status(db: Session, w: Work, loc: WorkLocalization, status: str, hops: int) -> None:
    if loc.status == status:
        return
    old = loc.status
    loc.status, loc.status_changed_at = status, utcnow()
    payload = {"work_id": str(w.id), "novel_id": str(w.novel_id) if w.novel_id else None, "locale": loc.locale,
               "from": old, "to": status}
    if status == "in_progress" and old in ("none", "planned"):
        events.emit(db, "novel.translation.started", "work", w.id, payload, hops=hops)
    elif status == "completed":
        events.emit(db, "novel.translation.completed", "work", w.id, payload, hops=hops)


def sync_work(db: Session, w: Work, hops: int = 0) -> dict:
    """Localization progress from Factory's chapter translations; rights/permission statuses from rights."""
    out = {}
    if w.novel_id is None:
        return out
    total = db.scalar(select(func.count()).select_from(SourceChapter).where(SourceChapter.novel_id == w.novel_id)) or 0
    for locale in locales(db):
        loc = localization(db, w, locale)
        rows = dict(db.execute(select(ChapterTranslation.status, func.count()).where(
            ChapterTranslation.novel_id == w.novel_id, ChapterTranslation.locale == locale)
            .group_by(ChapterTranslation.status)).all())
        done = sum(v for k, v in rows.items() if k in DONE)
        started = sum(v for k, v in rows.items() if k not in NOT_STARTED)
        loc.chapters_total, loc.chapters_done = total or None, done
        if loc.status != "published":
            if total and done >= total:
                _set_status(db, w, loc, "completed", hops)
            elif started:
                _set_status(db, w, loc, "in_progress", hops)
            elif rows and loc.status == "none":
                _set_status(db, w, loc, "planned", hops)
        out[locale] = {"status": loc.status, "done": done, "total": total}
    rec = rights.current(db, w.novel_id)
    if rec is None:
        w.translation_rights_status = "granted_default" if rights.granted_by_default(db) else "unknown"
        w.publication_permission_status = "unknown"
    else:
        w.translation_rights_status = {"approved": "granted" if rec.translation_allowed else "denied",
                                       "pending": "pending"}.get(rec.status, "denied")
        ok = [rights.check(db, w.novel_id, locale=x).allowed for x in locales(db)]
        w.publication_permission_status = "granted" if all(ok) else ("pending" if rec.status == "pending" else "denied")
    return out


def sync_all(db: Session, limit: int = 2000) -> int:
    n = 0
    for w in db.scalars(select(Work).where(Work.novel_id.isnot(None), Work.merged_into_id.is_(None)).limit(limit)).all():
        sync_work(db, w)
        n += 1
    return n


def publish_localization(db: Session, w: Work, locale: str, public_url: str, by: str, *, title: str | None = None,
                         description: str | None = None) -> WorkLocalization:
    """Mark a localization as published on the site. Factory's rights gate decides; Core never publishes text."""
    if w.novel_id is None:
        raise rights.RightsViolation("work has no Factory novel", code="not_in_factory")
    if not public_url.startswith(("https://", "/")):
        raise rights.RightsViolation("public_url must be https:// or a site path", code="invalid")
    rights.assert_publication_allowed(db, w.novel_id, locale=locale)
    loc = localization(db, w, locale)
    loc.public_url, loc.published_at = public_url, utcnow()
    if title:
        loc.title = title
    if description:
        loc.description = description
    old = loc.status
    loc.status, loc.status_changed_at = "published", utcnow()
    if old != "published":
        events.emit(db, "novel.published", "work", w.id, {"work_id": str(w.id), "novel_id": str(w.novel_id),
                                                          "locale": locale, "public_url": public_url, "by": by})
    return loc


def pending_notifications(db: Session, work_id, locale: str) -> list[WorkSubscription]:
    return list(db.scalars(select(WorkSubscription).where(WorkSubscription.work_id == work_id,
                                                          WorkSubscription.locale == locale,
                                                          WorkSubscription.notified_at.is_(None))).all())


# ---------------------------------------------------------------- Translation Priority Score

def weights(db: Session) -> dict:
    w = settings_store.get(db, "translation_priority_weights") or DEFAULT_WEIGHTS
    return {k: float(w.get(k, 0)) for k in DEFAULT_WEIGHTS}


def _linked(db: Session, w: Work) -> list[tuple[AdaptationLink, float]]:
    out = []
    for link in db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == w.id,
                                                        AdaptationLink.status.in_(("confirmed", "pending")))).all():
        out.append((link, 1.0 if link.status == "confirmed" else 0.5))
    return out


def _demand(db: Session, drama_ids: list, days: int, offset: int = 0) -> dict:
    if not drama_ids:
        return {}
    end = utcnow().date() - timedelta(days=offset)
    start = end - timedelta(days=days - 1)
    row = db.execute(select(func.sum(DramaDemandDaily.card_views), func.sum(DramaDemandDaily.searches),
                            func.sum(DramaDemandDaily.favorites), func.sum(DramaDemandDaily.novel_clicks),
                            func.count()).where(DramaDemandDaily.drama_id.in_(drama_ids),
                                                DramaDemandDaily.day >= start, DramaDemandDaily.day <= end)).one()
    if not row[4]:
        return {}
    return {"card_views": row[0] or 0, "searches": row[1] or 0, "favorites": row[2] or 0, "novel_clicks": row[3] or 0}


def _saturate(v: float, half: float) -> float:
    """0..1, 0.5 at `half`: keeps one viral drama from flattening everything else."""
    return v / (v + half) if v > 0 else 0.0


def compute_priority(db: Session, w: Work) -> dict:
    linked = _linked(db, w)
    drama_ids = [lk.drama_id for lk, _ in linked if lk.drama_id]
    weight_of = {lk.drama_id: m for lk, m in linked if lk.drama_id}
    comps: dict[str, dict] = {}
    halves = settings_store.get(db, "translation_priority_half_values") or {}

    def put(name, value, why):
        comps[name] = {"value": None if value is None else round(value, 4), "evidence": why}

    pops = [(d.popularity, weight_of.get(d.id, 0.5), d) for d in (db.get(Drama, x) for x in drama_ids)
            if d is not None and d.popularity is not None]
    if pops:
        best = max(p * m for p, m, _ in pops)
        put("drama_popularity", _saturate(best, float(halves.get("drama_popularity", 50))),
            [f"{d.title_ru or d.title_en or d.title_original}: {p} ({d.popularity_source})" for p, _, d in pops][:5])
    else:
        put("drama_popularity", None, [])
    d30 = _demand(db, drama_ids, 30)
    for k, half in (("card_views", 500), ("searches", 100), ("favorites", 50), ("novel_clicks", 50)):
        if d30:
            put(k, _saturate(float(d30[k]), float(halves.get(k, half))), [f"{k}={d30[k]} in 30 days"])
        else:
            put(k, None, [])
    a, b = _demand(db, drama_ids, 7), _demand(db, drama_ids, 7, offset=7)
    if a or b:
        cur = sum((a or {}).get(k, 0) for k in ("card_views", "searches", "favorites"))
        prev = sum((b or {}).get(k, 0) for k in ("card_views", "searches", "favorites"))
        g = (cur - prev) / max(prev, 1)
        put("interest_growth", g / (1 + g) if g > 0 else 0.0, [f"7 days {cur} vs previous {prev}"])
    else:
        put("interest_growth", None, [])
    today = utcnow().date()
    dates, statuses = [], []
    for lk, _ in linked:
        if lk.premiere_date:
            dates.append(lk.premiere_date)
        statuses.append(lk.release_status)
        if lk.drama_adaptation_id:
            da = db.get(DramaAdaptation, lk.drama_adaptation_id)
            if da is not None:
                statuses.append(da.premiere_status)
                if da.premiere_date:
                    dates.append(da.premiere_date)
        if lk.drama_id:
            d = db.get(Drama, lk.drama_id)
            if d is not None:
                statuses.append({"announced": "announced", "airing": "airing", "completed": "aired"}.get(d.status, "unknown"))
    for c in db.scalars(select(DramaImportCandidate).where(DramaImportCandidate.work_id == w.id,
                                                           DramaImportCandidate.status != "rejected")).all():
        statuses.append(c.release_status)
        if c.premiere_date:
            dates.append(c.premiere_date)
    future = sorted(x for x in dates if x >= today)
    if "airing" in statuses:
        put("premiere_proximity", 1.0, ["an adaptation is airing"])
    elif future:
        days = (future[0] - today).days
        put("premiere_proximity", max(0.0, 1 - days / 365), [f"premiere {future[0].isoformat()} in {days} days"])
    elif dates:
        last = max(dates)
        put("premiere_proximity", 0.5 if (today - last).days <= 730 else 0.1, [f"premiered {last.isoformat()}"])
    else:
        put("premiere_proximity", None, [])
    if linked or statuses:
        ann = any(s in ANNOUNCED for s in statuses)
        put("announced_adaptation", 1.0 if ann else 0.0, ["announced adaptation" if ann else "no announced adaptation"])
    else:
        put("announced_adaptation", None, [])
    locs = {x.locale: x.status for x in db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == w.id)).all()}
    wanted = locales(db)
    missing = [x for x in wanted if locs.get(x) not in ("completed", "published")]
    put("missing_translation", len(missing) / len(wanted) if wanted else None,
        [f"missing: {', '.join(missing) or 'none'}"])
    wts = weights(db)
    num = den = 0.0
    for k, c in comps.items():
        if c["value"] is not None:
            num += wts[k] * c["value"]
            den += wts[k]
        c["weight"] = wts[k]
    total = sum(wts.values()) or 1.0
    score = round(100 * num / den, 1) if den and linked else None
    return {"score": score, "coverage": round(den / total, 3), "components": comps,
            "linked_adaptations": len(linked), "computed_at": utcnow().isoformat()}


def recompute_priority(db: Session, w: Work) -> dict:
    out = compute_priority(db, w)
    w.priority_score, w.priority_breakdown, w.priority_at = out["score"], out, utcnow()
    # feed Factory's own discovery scoring: drama-driven demand becomes one more observed popularity metric
    if w.candidate_id and out["score"] is not None:
        c = db.get(DiscoveryCandidate, w.candidate_id)
        if c is not None and (c.popularity or {}).get("drama_priority") != out["score"]:
            c.popularity = {**(c.popularity or {}), "drama_priority": out["score"]}
    return out


def recompute_all(db: Session) -> int:
    ids = db.scalars(select(AdaptationLink.work_id).distinct()).all()
    n = 0
    for wid in ids:
        w = db.get(Work, wid)
        if w is not None and w.merged_into_id is None:
            recompute_priority(db, w)
            n += 1
    return n


def record_signal(db: Session, drama_id, kind: str, n: int = 1) -> None:
    from sqlalchemy.dialects.postgresql import insert

    col = {"view": "card_views", "search": "searches", "favorite": "favorites", "novel_click": "novel_clicks"}[kind]
    n = max(0, min(int(n), 1000))
    stmt = insert(DramaDemandDaily).values(drama_id=drama_id, day=utcnow().date(), **{col: n})
    stmt = stmt.on_conflict_do_update(index_elements=["drama_id", "day"],
                                      set_={col: getattr(DramaDemandDaily, col) + n})
    db.execute(stmt)


def set_popularity(db: Session, d: Drama, value: float, source: str) -> None:
    if value is None or math.isnan(float(value)):
        return
    old = d.popularity
    d.popularity, d.popularity_source, d.popularity_updated_at = float(value), source[:50], utcnow()
    record_day = db.scalar(select(DramaDemandDaily).where(DramaDemandDaily.drama_id == d.id,
                                                          DramaDemandDaily.day == utcnow().date()))
    if record_day is None:
        db.add(DramaDemandDaily(drama_id=d.id, day=utcnow().date(), card_views=0, searches=0, favorites=0,
                                novel_clicks=0, external_popularity=float(value)))
    else:
        record_day.external_popularity = float(value)
    if old != d.popularity:
        works = [str(x) for x in db.scalars(select(AdaptationLink.work_id).where(
            AdaptationLink.drama_id == d.id, AdaptationLink.status.in_(("confirmed", "pending")))).all()]
        events.emit(db, "drama.popularity.updated", "drama", d.id,
                    {"drama_id": str(d.id), "popularity": d.popularity, "source": source, "work_ids": works})


def novel_for(db: Session, w: Work) -> Novel | None:
    return db.get(Novel, w.novel_id) if w.novel_id else None
