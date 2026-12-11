"""Handlers for inbound events (QIVARA_INTEGRATION_API.md §Events Drama -> Factory, Website -> Factory)."""
import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import ClusterAnalyticsDaily, ContentCluster, DramaAdaptation, SignalObservation
from app.models.adaptation import DRAMA_KINDS
from app.models.base import utcnow
from app.services import discovery
from app.services.adaptation import clusters, pipeline

RELEASE_TO_PREMIERE = {"announced": "announced", "filming": "filming", "post_production": "post_production",
                       "upcoming": "scheduled", "scheduled": "scheduled", "airing": "airing", "completed": "aired",
                       "aired": "aired", "cancelled": "cancelled", "unknown": "unknown"}
SNAPSHOT_KEYS = ("poster_url", "url", "description_en", "description_ru", "episodes", "platforms", "genres",
                 "cast", "characters", "popularity", "collections", "source_claim", "archived", "updated_at")
ANALYTICS_METRICS = ("drama_page_views", "novel_page_views", "drama_to_novel_clicks", "novel_to_drama_clicks",
                     "translation_subscriptions", "search_visits", "reader_engagement", "chapter_starts",
                     "chapter_completions", "revenue_minor", "refunds_minor")


def _drama_by_ref(db: Session, ref: str) -> DramaAdaptation | None:
    return db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == str(ref)))


def _date(v):
    if v in (None, ""):
        return None
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def drama_upserted(db: Session, p: dict) -> DramaAdaptation:
    ref = p.get("drama_id")
    if not ref:
        raise ValidationFailed("drama_id is required", code="invalid_payload")
    t = p.get("titles") or {}
    if not (t.get("zh") or t.get("en") or t.get("ru")):
        raise ValidationFailed("titles.zh, titles.en or titles.ru is required", code="invalid_payload")
    kind = p.get("kind") or "series"
    if kind not in DRAMA_KINDS:
        raise ValidationFailed(f"kind must be one of {', '.join(DRAMA_KINDS)}", code="invalid_payload")
    claim = p.get("source_claim") or {}
    data = {"title_zh": t.get("zh"), "title_en": t.get("en"), "title_ru": t.get("ru"),
            "alt_titles": [x for x in t.get("alt") or [] if x],
            "premiere_date": _date(p.get("premiere_date")),
            "premiere_status": RELEASE_TO_PREMIERE.get(p.get("release_status") or "unknown", "unknown"),
            "official_url": p.get("official_url")}
    if claim.get("relationship") == "original_screenplay":
        data["relationship"] = "original_screenplay"
    elif claim.get("novel_title_zh"):
        data.update({"source_novel_title_zh": claim["novel_title_zh"], "source_novel_author_zh": claim.get("author_zh")})
    d = _drama_by_ref(db, ref)
    if d is not None:  # keep the reference matched by id, even when Drama renames it
        data_find = {"title_zh": d.title_zh, "title_en": d.title_en, "title_ru": d.title_ru}
    else:
        data_find = data
    existing = d or discovery.find_drama(db, data_find)
    before = None
    if existing is not None:
        before = (existing.title_zh, existing.premiere_date, existing.end_date, existing.premiere_status,
                  existing.source_novel_title_zh, existing.relationship, (existing.snapshot or {}).get("source_claim"),
                  tuple((existing.snapshot or {}).get("collections") or []))
        if existing.external_ref and existing.external_ref != str(ref):
            raise ValidationFailed("this drama is already linked to another Drama id", code="conflict")
        for f in ("title_zh", "title_en", "title_ru"):  # Drama owns the titles
            if data.get(f):
                setattr(existing, f, data[f])
        existing.dedup_key = discovery.drama_key(data)
        db.flush()
    d, _ = discovery.upsert_drama(db, {k: v for k, v in data.items() if v not in (None, "", [])}, by="qivara-drama")
    d.external_ref = str(ref)
    d.kind = kind
    d.end_date = _date(p.get("end_date"))
    d.snapshot = {k: p.get(k) for k in SNAPSHOT_KEYS if p.get(k) is not None}
    d.synced_at = utcnow()
    for m in p.get("popularity") or []:
        _observe(db, d.id, m)
    db.flush()
    after = (d.title_zh, d.premiere_date, d.end_date, d.premiere_status, d.source_novel_title_zh, d.relationship,
             (d.snapshot or {}).get("source_claim"), tuple((d.snapshot or {}).get("collections") or []))
    if pipeline.enabled(db) and (before is None or before != after or d.processed_at is None):
        if before is not None and before[4:7] != after[4:7] and d.search_status in ("not_found_yet", "needs_review"):
            d.search_status = "pending"  # new claim from Drama: search again now
        pipeline.enqueue(db, d, "qivara-drama", "upserted")
    return d


def _observe(db: Session, drama_id, m: dict) -> None:
    if not isinstance(m, dict) or m.get("value") is None or not m.get("metric"):
        return
    at = datetime.fromisoformat(m["observed_at"]) if m.get("observed_at") else utcnow()
    dup = db.scalar(select(SignalObservation.id).where(
        SignalObservation.subject_type == "drama", SignalObservation.subject_id == drama_id,
        SignalObservation.metric == m["metric"], SignalObservation.observed_at == at))
    if dup:
        return
    db.add(SignalObservation(subject_type="drama", subject_id=drama_id, metric=str(m["metric"])[:60],
                             value=float(m["value"]), locale=m.get("locale"), observed_at=at,
                             source_url=m.get("source_url"), origin="api:qivara-drama", observed_by="qivara-drama"))


def drama_archived(db: Session, p: dict) -> None:
    d = _drama_by_ref(db, p.get("drama_id") or "")
    if d is None:
        return
    d.snapshot = {**(d.snapshot or {}), "archived": True}
    if d.cluster_id:
        clusters.refresh(db, db.get(ContentCluster, d.cluster_id), reason="drama archived")


def popularity(db: Session, p: dict) -> None:
    d = _drama_by_ref(db, p.get("drama_id") or "")
    if d is None:
        raise ValidationFailed("unknown drama_id; send drama.upserted first", code="unknown_drama")
    for m in p.get("metrics") or []:
        _observe(db, d.id, m)


def link_reviewed(db: Session, p: dict) -> None:
    """A Drama editor confirmed or rejected a proposed drama <-> work link."""
    d = _drama_by_ref(db, p.get("drama_id") or "")
    if d is None:
        raise ValidationFailed("unknown drama_id", code="unknown_drama")
    decision = p.get("decision")
    if decision not in ("confirmed", "rejected", "original_screenplay"):
        raise ValidationFailed("decision must be confirmed, rejected or original_screenplay", code="invalid_payload")
    by = f"drama:{p.get('reviewed_by') or 'editor'}"
    if decision == "original_screenplay":
        from app.services.adaptation import source_search

        source_search.set_manual(db, d, {"original_screenplay": True, "url": p.get("evidence_url")}, by)
    elif decision == "confirmed":
        d.evidence = (d.evidence or []) + [{"kind": "editor_review", "reviewed_by": by, "url": p.get("evidence_url"),
                                            "credits_novel": bool(p.get("credits_novel", True)),
                                            "credits_author": bool(p.get("credits_author", True)),
                                            "added_at": utcnow().isoformat()}]
        d.relationship = "confirmed_adaptation" if d.relationship == "unknown" else d.relationship
    else:
        d.evidence = (d.evidence or []) + [{"kind": "editor_review", "reviewed_by": by, "contradicts": True,
                                            "note": p.get("note"), "added_at": utcnow().isoformat()}]
        d.search_status = "needs_review"
    pipeline.process_drama(db, d, by, search=False)


def _cluster_for(db: Session, row: dict) -> ContentCluster | None:
    if row.get("work_id"):
        try:
            return db.get(ContentCluster, uuid.UUID(str(row["work_id"])))
        except ValueError:
            return None
    if row.get("drama_id"):
        d = _drama_by_ref(db, row["drama_id"])
        return db.get(ContentCluster, d.cluster_id) if d and d.cluster_id else None
    return None


def analytics_daily(db: Session, p: dict, source: str = "drama") -> int:
    n = 0
    for row in p.get("rows") or []:
        c = _cluster_for(db, row)
        metric = row.get("metric")
        if c is None or metric not in ANALYTICS_METRICS or row.get("value") is None:
            continue
        day = _date(row.get("day"))
        loc = row.get("locale") or ""
        cur = (row.get("currency") or "") if metric.endswith("_minor") else ""
        r = db.scalar(select(ClusterAnalyticsDaily).where(
            ClusterAnalyticsDaily.cluster_id == c.id, ClusterAnalyticsDaily.day == day,
            ClusterAnalyticsDaily.locale == loc, ClusterAnalyticsDaily.metric == metric,
            ClusterAnalyticsDaily.currency == cur))
        if r is None:
            r = ClusterAnalyticsDaily(cluster_id=c.id, day=day, locale=loc, metric=metric, currency=cur, value=0)
            db.add(r)
        r.value, r.source, r.updated_at = float(row["value"]), row.get("source") or source, utcnow()  # latest report wins
        n += 1
    db.flush()
    return n


def edition_published(db: Session, p: dict, published: bool = True) -> None:
    """The Website published (or withdrew) a language edition: record it and refresh the work, which tells
    Drama to update the drama card (work.availability.changed)."""
    c = _cluster_for(db, p)
    if c is None:
        raise ValidationFailed("unknown work_id", code="unknown_work")
    loc = p.get("locale")
    if loc not in clusters.LOCALES:
        raise ValidationFailed("locale must be en or ru", code="invalid_payload")
    clusters.add_member(db, c, f"translation_{loc}", "website", "edition", p.get("edition_id") or f"{c.id}:{loc}",
                        locale=loc, status="published" if published else "unpublished",
                        url=p.get("url") if published else None, title=p.get("title"),
                        meta={"published_chapters": int(p.get("published_chapters") or 0) if published else 0,
                              "published_at": p.get("published_at")})
    clusters.refresh(db, c, reason="edition published" if published else "edition unpublished")
    if published and c.novel_id and p.get("published_chapters"):
        from app.services.illustration import placement

        placement.mark_published(db, c.novel_id, int(p["published_chapters"]))


def _media(name: str, db: Session, p: dict) -> None:
    from app.services.illustration import media

    getattr(media, name)(db, p)


HANDLERS = {
    "drama.upserted": drama_upserted,
    "drama.archived": drama_archived,
    "drama.popularity.observed": popularity,
    "link.reviewed": link_reviewed,
    "analytics.daily": analytics_daily,
    "edition.published": lambda db, p: edition_published(db, p, True),
    "edition.unpublished": lambda db, p: edition_published(db, p, False),
    "media.asset.upserted": lambda db, p: _media("asset_upserted", db, p),
    "media.asset.rights_changed": lambda db, p: _media("rights_changed", db, p),
    "media.asset.removed": lambda db, p: _media("removed", db, p),
    "media.search.completed": lambda db, p: _media("search_completed", db, p),
}
