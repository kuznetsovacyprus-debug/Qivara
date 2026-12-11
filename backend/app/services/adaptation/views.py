"""Read models for the admin and for other modules: Drama-Novel Pipeline rows, Drama-Driven Discovery sections,
SEO opportunities, cross-link blocks and cluster analytics. Display fields of a drama (poster, popularity) come
from Drama's last snapshot; Factory does not keep its own drama catalog."""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    ClusterAnalyticsDaily,
    ContentCluster,
    DiscoveryCandidate,
    DramaAdaptation,
    ImportRun,
    Novel,
    PremierePlan,
    SignalObservation,
    UsageLedger,
)
from app.models.base import utcnow
from app.services import settings_store
from app.services.adaptation import clusters

SECTIONS = ("currently_airing", "upcoming_premieres", "trending", "recent_releases", "classic_hits", "short_dramas",
            "announced", "missing_novels", "missing_translations")


def _latest_popularity(db: Session, drama_id) -> dict:
    out = {}
    for o in db.scalars(select(SignalObservation).where(SignalObservation.subject_type == "drama",
                                                        SignalObservation.subject_id == drama_id)
                        .order_by(SignalObservation.observed_at)).all():
        out[o.metric] = {"value": o.value, "observed_at": o.observed_at.isoformat(), "source_url": o.source_url}
    return out


def pipeline_row(db: Session, d: DramaAdaptation) -> dict:
    c = db.get(ContentCluster, d.cluster_id) if d.cluster_id else None
    cand = db.get(DiscoveryCandidate, d.candidate_id) if d.candidate_id else None
    novel = db.get(Novel, c.novel_id) if c is not None and c.novel_id else None
    plan = db.scalar(select(PremierePlan).where(PremierePlan.drama_id == d.id))
    imp = db.scalar(select(ImportRun).where(ImportRun.novel_id == novel.id).order_by(ImportRun.created_at.desc())
                    .limit(1)) if novel else None
    av = (c.availability if c else None) or {}
    spent = None
    if novel:
        spent = float(db.scalar(select(func.coalesce(func.sum(UsageLedger.actual_cost), 0)).where(
            UsageLedger.novel_id == novel.id, UsageLedger.status == "settled")) or 0)
    est = ((c.priority_breakdown or {}).get("_estimate") if c else None) or ((plan.plan or {}).get("estimate") if plan else None)
    problems = []
    if d.search_status in ("not_found_yet", "needs_review"):
        problems.append(f"original: {d.search_status} (attempt {d.search_attempts}, next {d.next_search_at:%Y-%m-%d})"
                        if d.next_search_at else f"original: {d.search_status}")
    if d.match_status == "disputed":
        problems.append("link disputed: conflicting evidence")
    if plan and plan.status in ("late", "blocked_rights", "no_source_text"):
        problems.append(f"premiere plan: {plan.status}")
    if imp and imp.status in ("failed", "blocked_rights", "blocked_access"):
        problems.append(f"import {imp.status}: {imp.error or ''}"[:200])
    snap = d.snapshot or {}
    return {
        "drama_id": d.external_ref, "factory_drama_id": str(d.id), "work_id": str(c.id) if c else None,
        "poster_url": snap.get("poster_url"), "drama_url": snap.get("url"),
        "title_zh": d.title_zh, "title_en": d.title_en, "title_ru": d.title_ru, "kind": d.kind,
        "premiere_date": d.premiere_date.isoformat() if d.premiere_date else None, "release_status": d.premiere_status,
        "popularity": _latest_popularity(db, d.id),
        "novel_title_zh": d.source_novel_title_zh, "author_zh": d.source_novel_author_zh,
        "novel_source_url": cand.source_url if cand else None,
        "chapters": (novel.chapter_count if novel and novel.chapter_count else (cand.chapter_count if cand else None)),
        "publication_status": (novel.publication_status if novel else (cand.publication_status if cand else None)),
        "relationship": d.relationship, "match_status": d.match_status, "search_status": d.search_status,
        "in_factory": bool(novel), "import_status": imp.status if imp else (novel.import_status if novel else None),
        "progress": {loc: av.get(loc) for loc in clusters.LOCALES},
        "chapters_free": av.get("chapters_free"),
        "prep_cost_estimate": (est or {}).get("total_cost"), "spent": spent,
        "publication": {loc: (av.get(loc) or {}).get("state") for loc in clusters.LOCALES},
        "priority": clusters.effective_priority(c) if c else None, "priority_queue": c.priority_queue if c else None,
        "manual_priority": c.manual_priority if c else None,
        "premiere_plan": {"status": plan.status, "recommended_start": str(plan.recommended_start)
                          if plan.recommended_start else None} if plan else None,
        "translation_approval": c.translation_approval if c else {},
        "problems": problems,
    }


def pipeline_table(db: Session, collection: str | None = None) -> list[dict]:
    q = select(DramaAdaptation)
    rows = db.scalars(q).all()
    if collection:
        from app.models import Collection, CollectionItem

        col = db.scalar(select(Collection).where(Collection.slug == collection))
        ids = set(db.scalars(select(CollectionItem.cluster_id).where(CollectionItem.collection_id == col.id)).all()) if col else set()
        rows = [d for d in rows if d.cluster_id in ids]
    out = [pipeline_row(db, d) for d in rows]
    return sorted(out, key=lambda r: sort_key(r))


def sort_key(r: dict):
    """Collection order: airing, nearest premiere, then priority (popularity, search growth, missing
    translations and cost/time are inside the priority); manual priority overrides."""
    airing = r["release_status"] == "airing"
    upcoming = r["premiere_date"] is not None and r["release_status"] not in ("aired", "cancelled") and not airing
    return (r["manual_priority"] is None, not airing, not upcoming, r["premiere_date"] if upcoming else "9999",
            -(r["priority"] or 0))


def section(db: Session, name: str, limit: int = 100) -> list[dict]:
    today = utcnow().date()
    recent = int(settings_store.get(db, "recent_release_days") or 90)
    classic = int(settings_store.get(db, "classic_min_age_days") or 365)
    ds = [d for d in db.scalars(select(DramaAdaptation)).all() if not (d.snapshot or {}).get("archived")]
    if name == "currently_airing":
        pick = [d for d in ds if d.premiere_status == "airing"]
    elif name == "upcoming_premieres":
        pick = sorted([d for d in ds if d.premiere_date and d.premiere_date > today
                       and d.premiere_status not in ("cancelled",)], key=lambda d: d.premiere_date)
    elif name == "trending":
        from app.services.adaptation.priority import _context

        ctx = _context(db)
        g = {}
        for (st, sid, _m, _l), v in ctx["growth"].items():
            if st == "drama":
                g[sid] = max(g.get(sid, v), v)
        pick = sorted([d for d in ds if d.id in g], key=lambda d: -g[d.id])
    elif name == "recent_releases":
        pick = [d for d in ds if d.premiere_date and today - timedelta(days=recent) <= d.premiere_date <= today
                and d.premiere_status != "airing"]
    elif name == "classic_hits":
        pick = [d for d in ds if d.premiere_date and d.premiere_date < today - timedelta(days=classic)]
        pick.sort(key=lambda d: -max([p["value"] for p in _latest_popularity(db, d.id).values()] or [0]))
    elif name == "short_dramas":
        pick = [d for d in ds if d.kind == "short"]
    elif name == "announced":
        pick = [d for d in ds if d.premiere_status in ("announced", "filming", "post_production")
                or (d.premiere_status == "scheduled" and not d.premiere_date)]
    elif name == "missing_novels":
        pick = [d for d in ds if d.relationship != "original_screenplay" and (
            d.search_status != "found" or not d.cluster_id
            or not db.get(ContentCluster, d.cluster_id).novel_id)]
    elif name == "missing_translations":
        pick = []
        for d in ds:
            c = db.get(ContentCluster, d.cluster_id) if d.cluster_id else None
            if c is not None and c.novel_id and any(((c.availability or {}).get(loc) or {}).get("state")
                                                    != "published_complete" for loc in clusters.LOCALES):
                pick.append(d)
    else:
        from app.core.errors import ValidationFailed

        raise ValidationFailed(f"section must be one of {', '.join(SECTIONS)}", code="invalid_section")
    rows = [pipeline_row(db, d) for d in pick[:limit]]
    for r in rows:
        c = db.get(ContentCluster, r["work_id"]) if r["work_id"] else None
        cand = db.get(DiscoveryCandidate, c.candidate_id) if c is not None and c.candidate_id else None
        novel = db.get(Novel, c.novel_id) if c is not None and c.novel_id else None
        r["novel_cover_url"] = (novel.cover_url if novel else None) or (cand.cover_url if cand else None)
        r["languages"] = [loc for loc in clusters.LOCALES
                          if (r["publication"] or {}).get(loc) in ("published_partial", "published_complete")]
    return rows


def counts(db: Session) -> dict:
    return {s: len(section(db, s, limit=10_000)) for s in SECTIONS}


# ---------------------------------------------------------------- SEO opportunities

SEO_TEMPLATES = (
    ("original_novel", "{drama} original novel", "{drama} — оригинальная новелла"),
    ("read_novel", "{drama} read novel", "{drama} читать новеллу"),
    ("english_translation", "{drama} English translation", None),
    ("russian_translation", None, "{drama} перевод на русский"),
    ("drama_adaptation", "{novel} drama adaptation", "{novel} экранизация"),
    ("novel_vs_drama", "{drama} novel vs drama", "{drama} новелла и дорама: отличия"),
    ("ending_explained", "{drama} ending explained", "{drama} концовка объяснение"),
)


def seo(db: Session, c: ContentCluster) -> list[dict]:
    """Page opportunities per locale with a status. A page is `eligible` only when it would have real content;
    otherwise it says what is missing. Factory never publishes pages; the Website/Growth module does."""
    ds = [d for d in clusters.adaptations(db, c) if d.relationship != "original_screenplay"]
    confirmed = [d for d in ds if d.match_status == "confirmed"]
    av = c.availability or {}
    base = (settings_store.get(db, "website_base_url") or "").rstrip("/")
    articles: dict = {}
    from app.models import ClusterMember

    for m in db.scalars(select(ClusterMember).where(ClusterMember.cluster_id == c.id,
                                                    ClusterMember.kind.in_(("article", "seo_page")))).all():
        articles[(m.meta or {}).get("topic")] = m
    out = []
    for key, en, ru in SEO_TEMPLATES:
        for loc, tpl in (("en", en), ("ru", ru)):
            if tpl is None:
                continue
            d = (confirmed or ds or [None])[0]
            dt = (d.title_en if loc == "en" else d.title_ru) if d else None
            nt = c.title_en if loc == "en" else c.title_ru
            missing = []
            if "{drama}" in tpl and not dt:
                missing.append(f"drama title ({loc})")
            if "{novel}" in tpl and not (nt or c.title_zh):
                missing.append("novel title")
            if key in ("original_novel", "drama_adaptation") and not confirmed:
                missing.append("confirmed drama-novel link")
            pub = (av.get(loc) or {}).get("state") in ("published_partial", "published_complete")
            if key in ("read_novel", "english_translation", "russian_translation") and not pub:
                missing.append(f"published {loc.upper()} edition")
            if key in ("novel_vs_drama", "ending_explained") and key not in articles:
                missing.append("editorial article (News/Growth)")
            query = tpl.format(drama=dt or "[drama]", novel=nt or c.title_zh or "[novel]")
            slug = f"{c.slug}-{key.replace('_', '-')}"
            out.append({"key": key, "locale": loc, "query": query, "status": "eligible" if not missing else "not_ready",
                        "missing": missing,
                        "canonical_url": f"{base}/{loc}/works/{slug}" if base else f"/{loc}/works/{slug}",
                        "hreflang": {x: (f"{base}/{x}/works/{slug}" if base else f"/{x}/works/{slug}")
                                     for x in ("en", "ru")},
                        "structured_data": ["Book", "TVSeries"] if key in ("original_novel", "drama_adaptation",
                                                                         "novel_vs_drama") else
                        (["Book"] if key in ("read_novel", "english_translation", "russian_translation") else ["Article"])})
    return out


# ---------------------------------------------------------------- cross-links for Drama/Website pages

def crosslinks(db: Session, c: ContentCluster, locale: str) -> dict:
    av = (c.availability or {}).get(locale) or {}
    pub = av.get("state") in ("published_partial", "published_complete")
    ds = [d for d in clusters.adaptations(db, c) if d.match_status in clusters.queue_statuses(db)
          and d.relationship != "original_screenplay" and not (d.snapshot or {}).get("archived")]
    today = utcnow().date()
    blocks = []
    if c.original_status == "identified":
        blocks.append({"block": "read_the_novel_behind_the_drama" if pub else "discover_the_original_story",
                       "work_id": str(c.id), "title_zh": c.title_zh, "author_zh": c.author_zh,
                       "title": c.title_en if locale == "en" else c.title_ru, "url": av.get("url"),
                       "published_chapters": av.get("published_chapters"),
                       "cta": "read" if pub else "subscribe",  # not ready: offer a notification on publication
                       "subscribe_topic": None if pub else f"work:{c.id}:{locale}"})
        if pub:
            blocks.append({"block": "continue_the_story_in_the_novel", "work_id": str(c.id), "url": av.get("url")})
    if ds:
        blocks.append({"block": "watch_the_drama_based_on_this_novel",
                       "dramas": [{"drama_id": d.external_ref, "kind": d.kind, "url": (d.snapshot or {}).get("url"),
                                   "title": d.title_en if locale == "en" else d.title_ru, "title_zh": d.title_zh,
                                   "premiere_date": d.premiere_date.isoformat() if d.premiere_date else None,
                                   "release_status": d.premiere_status} for d in ds]})
    airing = [d for d in ds if d.premiere_status == "airing"]
    upcoming = [d for d in ds if d.premiere_date and d.premiere_date > today]
    if airing:
        blocks.append({"block": "currently_airing", "drama_ids": [d.external_ref for d in airing]})
    if upcoming:
        blocks.append({"block": "upcoming_adaptations", "drama_ids": [d.external_ref for d in upcoming]})
    popular = db.scalars(select(ContentCluster).where(ContentCluster.has_confirmed_adaptation.is_(True),
                                                      ContentCluster.id != c.id)
                         .order_by(ContentCluster.priority_effective.desc().nulls_last()).limit(6)).all()
    if popular:
        blocks.append({"block": "popular_adapted_novels", "work_ids": [str(x.id) for x in popular]})
    return {"work_id": str(c.id), "locale": locale, "blocks": blocks,
            "tracking": {"event": "analytics.daily", "metrics": ["drama_to_novel_clicks", "novel_to_drama_clicks",
                                                                 "translation_subscriptions"]}}


# ---------------------------------------------------------------- analytics

def analytics(db: Session, c: ContentCluster, days: int = 30) -> dict:
    since = utcnow().date() - timedelta(days=days)
    rows = db.execute(select(ClusterAnalyticsDaily.metric, ClusterAnalyticsDaily.locale, ClusterAnalyticsDaily.currency,
                             func.sum(ClusterAnalyticsDaily.value))
                      .where(ClusterAnalyticsDaily.cluster_id == c.id, ClusterAnalyticsDaily.day >= since)
                      .group_by(ClusterAnalyticsDaily.metric, ClusterAnalyticsDaily.locale,
                                ClusterAnalyticsDaily.currency)).all()
    metrics: dict = {}
    for metric, loc, cur, v in rows:
        key = metric + (f":{cur}" if cur else "")
        metrics.setdefault(key, {})[loc or "all"] = float(v)
    spend = None
    if c.novel_id:
        spend = float(db.scalar(select(func.coalesce(func.sum(UsageLedger.actual_cost), 0)).where(
            UsageLedger.novel_id == c.novel_id, UsageLedger.status == "settled")) or 0)
    return {"work_id": str(c.id), "days": days, "metrics": metrics,
            "translation_spend_usd_total": spend,
            "note": "revenue is kept per currency (metric:currency); visits and clicks come from Drama/Website reports"}
