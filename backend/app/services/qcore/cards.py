"""Read models for the admin cards (Drama card, Factory novel card), Adaptation Management queues and the
public site blocks. Everything is read live from the registries, so cards follow link and status changes.

Public blocks only show confirmed links and only link to pages that exist: a novel link only for a published
localization, a drama link only for a published catalog entry. Otherwise the item is shown without a link,
with "coming_soon" when a translation is under way.
"""
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    AdaptationLink,
    Author,
    ChapterTranslation,
    DiscoveryCandidate,
    Drama,
    DramaAdaptation,
    DramaImportCandidate,
    Job,
    Novel,
    SourceChapter,
    Work,
    WorkLocalization,
)
from app.models.base import utcnow
from app.services import settings_store
from app.services.qcore import registry

LANGS = ("ru", "en")


def _iso(v):
    return v.isoformat() if v else None


def work_out(db: Session, w: Work, *, brief: bool = False) -> dict:
    a = db.get(Author, w.author_id) if w.author_id else None
    out = {"canonical_work_id": str(w.id), "title_original": w.title_original, "title_zh_hans": w.title_zh_hans,
           "title_zh_hant": w.title_zh_hant, "title_pinyin": w.title_pinyin, "title_en": w.title_en,
           "title_ru": w.title_ru, "author": a.name_original if a else None, "author_aliases": a.aliases if a else [],
           "origin_platform": w.origin_platform, "original_url": w.original_url,
           "novel_id": str(w.novel_id) if w.novel_id else None,
           "candidate_id": str(w.candidate_id) if w.candidate_id else None,
           "discovery_status": w.discovery_status, "match_status": w.match_status,
           "translation_rights_status": w.translation_rights_status,
           "publication_permission_status": w.publication_permission_status,
           "priority_score": w.priority_score, "merged_into_id": str(w.merged_into_id) if w.merged_into_id else None}
    if brief:
        return out
    locs = db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == w.id)).all()
    out.update({
        "description": w.description, "genres": w.genres, "character_names": w.character_names, "cover_url": w.cover_url,
        "alt_titles": [{"kind": t.kind, "title": t.title, "source": t.source} for t in registry.titles_of(db, "work", w.id)],
        "external_ids": registry.external_ids_of(db, "work", w.id), "metadata_sources": w.metadata_sources,
        "conflicts": w.conflicts, "priority_breakdown": w.priority_breakdown,
        "localizations": {x.locale: {"status": x.status, "chapters_done": x.chapters_done,
                                     "chapters_total": x.chapters_total, "public_url": x.public_url,
                                     "published_at": _iso(x.published_at)} for x in locs}})
    return out


def _factory_state(db: Session, w: Work) -> dict:
    """Presence and preparation progress in Factory, per locale."""
    st = {"in_factory": bool(w.novel_id), "candidate": None, "import_status": None, "chapters": None,
          "progress": {}}
    if w.candidate_id:
        c = db.get(DiscoveryCandidate, w.candidate_id)
        if c is not None:
            st["candidate"] = {"id": str(c.id), "review_status": c.review_status, "score": c.score}
    if w.novel_id:
        n = db.get(Novel, w.novel_id)
        if n is not None:
            st["import_status"] = n.import_status
            st["chapters"] = db.scalar(select(func.count()).select_from(SourceChapter)
                                       .where(SourceChapter.novel_id == n.id)) or 0
            rows = db.execute(select(ChapterTranslation.locale, ChapterTranslation.status, func.count())
                              .where(ChapterTranslation.novel_id == n.id)
                              .group_by(ChapterTranslation.locale, ChapterTranslation.status)).all()
            for loc, status, cnt in rows:
                p = st["progress"].setdefault(loc, {"done": 0, "in_work": 0})
                p["done" if status in ("approved", "exported") else "in_work"] += cnt
    for x in db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == w.id)).all():
        st["progress"].setdefault(x.locale, {})["status"] = x.status
    for loc in LANGS:
        st["progress"].setdefault(loc, {}).setdefault("status", "none")
    return st


def link_out(db: Session, link: AdaptationLink) -> dict:
    return {"id": str(link.id), "work_id": str(link.work_id), "drama_id": str(link.drama_id) if link.drama_id else None,
            "drama_adaptation_id": str(link.drama_adaptation_id) if link.drama_adaptation_id else None,
            "adaptation_type": link.adaptation_type, "status": link.status, "confidence": link.confidence,
            "method": link.method, "signals": link.signals, "evidence": link.evidence, "sources": link.sources,
            "checked_at": _iso(link.checked_at), "history": link.history, "reviewed_by": link.reviewed_by,
            "reviewed_at": _iso(link.reviewed_at), "release_status": link.release_status,
            "premiere_date": _iso(link.premiere_date)}


def drama_brief(d: Drama) -> dict:
    return {"id": str(d.id), "title_ru": d.title_ru, "title_en": d.title_en, "title_original": d.title_original,
            "year": d.year, "status": d.status, "type": d.drama_type, "poster_url": d.poster_url,
            "popularity": d.popularity, "popularity_source": d.popularity_source, "published": d.published,
            "tmdb_id": d.tmdb_id}


def drama_card(db: Session, d: Drama) -> dict:
    """Drama -> Factory block of the admin drama card."""
    links = db.scalars(select(AdaptationLink).where(AdaptationLink.drama_id == d.id)
                       .order_by(AdaptationLink.status, AdaptationLink.confidence.desc())).all()
    items = []
    for lk in links:
        w = db.get(Work, lk.work_id)
        if w is None:
            continue
        items.append({"link": link_out(db, lk), "work": work_out(db, w, brief=True), "factory": _factory_state(db, w),
                      "can_send_to_factory": not (w.novel_id or w.candidate_id) and bool(w.title_original)})
    jobs = db.scalars(select(Job).where(Job.job_type == "core.match_drama", Job.payload["drama_id"].astext == str(d.id))
                      .order_by(Job.created_at.desc()).limit(3)).all()
    return {"drama": drama_brief(d), "chinese_title": registry.chinese_title(d), "sources": items,
            "popularity": {"value": d.popularity, "source": d.popularity_source,
                           "updated_at": _iso(d.popularity_updated_at)},
            "last_jobs": [{"id": str(j.id), "status": j.status, "result": j.result, "error": j.last_error,
                           "at": _iso(j.updated_at)} for j in jobs]}


def novel_card(db: Session, w: Work) -> dict:
    """Factory -> Drama block of the novel card."""
    links = db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == w.id)
                       .order_by(AdaptationLink.status, AdaptationLink.confidence.desc())).all()
    today = utcnow().date()
    out, dates = [], []
    for lk in links:
        d = db.get(Drama, lk.drama_id) if lk.drama_id else None
        da = db.get(DramaAdaptation, lk.drama_adaptation_id) if lk.drama_adaptation_id else None
        pd = lk.premiere_date or (da.premiere_date if da else None)
        if pd and pd >= today and lk.status != "rejected":
            dates.append(pd)
        out.append({"link": link_out(db, lk), "in_drama_catalog": d is not None,
                    "drama": drama_brief(d) if d else None,
                    "announcement": {"title_zh": da.title_zh, "title_ru": da.title_ru, "title_en": da.title_en,
                                     "premiere_status": da.premiere_status, "premiere_date": _iso(da.premiere_date)}
                    if da else None,
                    "admin_url": f"/qdrama/{d.id}" if d else None})
    cands = db.scalars(select(DramaImportCandidate).where(DramaImportCandidate.work_id == w.id,
                                                          DramaImportCandidate.status != "imported")).all()
    for c in cands:
        if c.premiere_date and c.premiere_date >= today and c.status != "rejected":
            dates.append(c.premiere_date)
    return {"work": work_out(db, w), "factory": _factory_state(db, w), "adaptations": out,
            "missing_dramas": [import_candidate_out(c) for c in cands],
            "next_premiere": _iso(min(dates)) if dates else None}


def import_candidate_out(c: DramaImportCandidate) -> dict:
    return {"id": str(c.id), "work_id": str(c.work_id) if c.work_id else None, "title_zh": c.title_zh,
            "title_en": c.title_en, "title_ru": c.title_ru, "adaptation_type": c.adaptation_type, "year": c.year,
            "tmdb_id": c.tmdb_id, "external_ids": c.external_ids, "release_status": c.release_status,
            "premiere_date": _iso(c.premiere_date), "status": c.status,
            "drama_id": str(c.drama_id) if c.drama_id else None, "origin": c.origin, "evidence": c.evidence}


# ---------------------------------------------------------------- Adaptation Management queues

TABS = ("confirmed", "pending", "missing_novels", "missing_dramas", "upcoming", "opportunities", "conflicts",
        "duplicates", "failed_jobs")


def _link_rows(db: Session, statuses: tuple, limit: int) -> list[dict]:
    rows = []
    for lk in db.scalars(select(AdaptationLink).where(AdaptationLink.status.in_(statuses))
                         .order_by(AdaptationLink.confidence.desc().nulls_last(), AdaptationLink.updated_at.desc())
                         .limit(limit)).all():
        w = db.get(Work, lk.work_id)
        d = db.get(Drama, lk.drama_id) if lk.drama_id else None
        da = db.get(DramaAdaptation, lk.drama_adaptation_id) if lk.drama_adaptation_id else None
        rows.append({"link": link_out(db, lk), "work": work_out(db, w, brief=True) if w else None,
                     "drama": drama_brief(d) if d else None,
                     "announcement": {"title_zh": da.title_zh, "title_ru": da.title_ru} if da else None})
    return rows


def queue(db: Session, tab: str, limit: int = 200) -> list[dict]:
    if tab == "confirmed":
        return _link_rows(db, ("confirmed",), limit)
    if tab == "pending":
        return _link_rows(db, ("pending", "candidate"), limit)
    if tab == "conflicts":
        rows = _link_rows(db, ("conflict",), limit)
        for w in db.scalars(select(Work).where(func.jsonb_array_length(Work.conflicts) > 0,
                                               Work.merged_into_id.is_(None)).limit(limit)).all():
            rows.append({"work": work_out(db, w, brief=True),
                         "metadata_conflicts": [{**c, "index": i} for i, c in enumerate(w.conflicts)
                                                if c.get("status") == "open"]})
        return rows
    if tab == "missing_novels":
        # adaptations whose source work is known but not in Factory's library, plus dramas with no known source
        rows = []
        for lk in db.scalars(select(AdaptationLink).join(Work, Work.id == AdaptationLink.work_id).where(
                AdaptationLink.status.in_(("confirmed", "pending")), Work.novel_id.is_(None))
                .order_by(Work.priority_score.desc().nulls_last()).limit(limit)).all():
            w = db.get(Work, lk.work_id)
            d = db.get(Drama, lk.drama_id) if lk.drama_id else None
            rows.append({"work": work_out(db, w, brief=True), "drama": drama_brief(d) if d else None,
                         "link": {"id": str(lk.id), "status": lk.status, "confidence": lk.confidence},
                         "factory": _factory_state(db, w)})
        linked = select(AdaptationLink.drama_id).where(AdaptationLink.drama_id.isnot(None),
                                                       AdaptationLink.status != "rejected")
        for d in db.scalars(select(Drama).where(Drama.id.not_in(linked)).limit(limit)).all():
            rows.append({"work": None, "drama": drama_brief(d), "source_unknown": True})
        return rows
    if tab == "missing_dramas":
        return [import_candidate_out(c) for c in db.scalars(select(DramaImportCandidate).where(
            DramaImportCandidate.status.in_(("new", "tracking"))).order_by(DramaImportCandidate.created_at.desc())
            .limit(limit)).all()]
    if tab == "upcoming":
        today = utcnow().date()
        rows = []
        for c in db.scalars(select(DramaImportCandidate).where(or_(
                DramaImportCandidate.release_status.in_(("announced", "filming", "post_production", "scheduled")),
                DramaImportCandidate.premiere_date >= today)).limit(limit)).all():
            rows.append({"kind": "import_candidate", **import_candidate_out(c)})
        for lk in db.scalars(select(AdaptationLink).where(AdaptationLink.status != "rejected", or_(
                AdaptationLink.release_status.in_(("announced", "filming", "post_production", "scheduled")),
                AdaptationLink.premiere_date >= today)).limit(limit)).all():
            rows.append({"kind": "link", **_link_rows_one(db, lk)})
        return sorted(rows, key=lambda r: r.get("premiere_date") or (r.get("link") or {}).get("premiere_date") or "9999")
    if tab == "opportunities":
        return opportunities(db, limit)
    if tab == "duplicates":
        return registry.duplicate_groups(db, limit)
    if tab == "failed_jobs":
        return [{"id": str(j.id), "job_type": j.job_type, "status": j.status, "attempts": j.attempts,
                 "payload": j.payload, "error": j.last_error, "updated_at": _iso(j.updated_at)}
                for j in db.scalars(select(Job).where(Job.job_type.like("core.%"),
                                                      Job.status.in_(("failed", "dead_letter", "retry_scheduled")))
                                    .order_by(Job.updated_at.desc()).limit(limit)).all()]
    raise ValueError(f"unknown tab {tab}")


def _link_rows_one(db: Session, lk: AdaptationLink) -> dict:
    w = db.get(Work, lk.work_id)
    d = db.get(Drama, lk.drama_id) if lk.drama_id else None
    return {"link": link_out(db, lk), "work": work_out(db, w, brief=True) if w else None,
            "drama": drama_brief(d) if d else None}


def opportunities(db: Session, limit: int = 200) -> list[dict]:
    """Drama-Driven Novel Discovery: works with adaptations, best Translation Priority Score first."""
    rows = []
    for w in db.scalars(select(Work).where(Work.match_status.in_(("confirmed", "candidate")),
                                           Work.merged_into_id.is_(None))
                        .order_by(Work.priority_score.desc().nulls_last()).limit(limit)).all():
        st = _factory_state(db, w)
        missing = [x for x in LANGS if st["progress"].get(x, {}).get("status") not in ("completed", "published")]
        if not missing:
            continue
        rows.append({"work": work_out(db, w, brief=True), "factory": st, "missing_locales": missing,
                     "priority": w.priority_breakdown, "rights": w.translation_rights_status,
                     "publication_permission": w.publication_permission_status})
    return rows


def counts(db: Session) -> dict:
    out = {}
    for tab in ("confirmed", "pending", "conflicts", "missing_dramas"):
        out[tab] = len(queue(db, tab, limit=1000))
    return out


# ---------------------------------------------------------------- public site blocks

def _lang_title(obj, lang: str) -> str | None:
    return getattr(obj, f"title_{lang}", None) or obj.title_en or getattr(obj, "title_original", None)


def public_based_on_novel(db: Session, d: Drama, lang: str) -> dict | None:
    """Block "Based on the Original Novel" for a drama page; None when there is no confirmed source."""
    links = db.scalars(select(AdaptationLink).where(AdaptationLink.drama_id == d.id,
                                                    AdaptationLink.status == "confirmed")).all()
    novels = []
    for lk in links:
        w = db.get(Work, lk.work_id)
        if w is None:
            continue
        locs = {x.locale: x for x in db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == w.id)).all()}
        published = {k: v for k, v in locs.items() if v.status == "published" and v.public_url}
        loc = published.get(lang) or next(iter(published.values()), None)
        preparing = [k for k, v in locs.items() if v.status in ("planned", "in_progress", "completed")]
        a = db.get(Author, w.author_id) if w.author_id else None
        novels.append({
            "canonical_work_id": str(w.id),
            "title": (loc.title if loc and loc.title else None) or _lang_title(w, lang) or w.title_original,
            "title_original": w.title_original,
            "author": (a.name_ru if lang == "ru" and a and a.name_ru else (a.name_en if a and a.name_en and lang == "en" else
                                                                           (a.name_original if a else None))),
            "description": (loc.description if loc and loc.description else None) or (w.description or {}).get(lang),
            "cover_url": w.cover_url,
            "languages": sorted(published),
            "read_url": loc.public_url if loc else None,  # never a dead link
            "read_locale": loc.locale if loc else None,
            "status": "available" if loc else ("coming_soon" if preparing else "not_available"),
            "coming_soon_locales": sorted(preparing),
            "can_subscribe": bool(preparing) or bool(w.novel_id or w.candidate_id),
        })
    if not novels:
        return None
    return {"block": "based_on_the_original_novel", "drama_id": str(d.id), "novels": novels}


def public_watch_adaptation(db: Session, w: Work, lang: str) -> dict | None:
    """Block "Watch the Adaptation" for a novel page; only confirmed links, links only to published dramas."""
    tmpl = settings_store.get(db, "public_drama_url_template") or "/drama/{drama_id}"
    items = []
    for lk in db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == w.id,
                                                      AdaptationLink.status == "confirmed")).all():
        d = db.get(Drama, lk.drama_id) if lk.drama_id else None
        da = db.get(DramaAdaptation, lk.drama_adaptation_id) if lk.drama_adaptation_id else None
        if d is None and da is None:
            continue
        if d is not None:
            items.append({"drama_id": str(d.id), "title": _lang_title(d, lang), "title_original": d.title_original,
                          "poster_url": d.poster_url, "year": d.year, "type": lk.adaptation_type,
                          "release_status": d.status if d.status != "unknown" else lk.release_status,
                          "watch_url": tmpl.replace("{drama_id}", str(d.id)) if d.published else None})
        else:
            items.append({"drama_id": None, "title": getattr(da, f"title_{lang}", None) or da.title_en or da.title_zh,
                          "title_original": da.title_zh, "poster_url": None,
                          "year": da.premiere_date.year if da.premiere_date else None, "type": lk.adaptation_type,
                          "release_status": da.premiere_status, "premiere_date": _iso(da.premiere_date),
                          "watch_url": None})
    if not items:
        return None
    return {"block": "watch_the_adaptation", "canonical_work_id": str(w.id),
            "adaptations": sorted(items, key=lambda x: (x["year"] or 9999))}


def public_work_for_novel_page(db: Session, key: str) -> Work | None:
    """Novel pages may address a work by canonical_work_id or by Factory novel id."""
    import uuid

    try:
        u = uuid.UUID(key)
    except ValueError:
        return None
    w = db.get(Work, u) or registry.work_for_novel(db, u)
    return registry._live(db, w.id) if w is not None else None


def today() -> date:
    return utcnow().date()
