"""Adaptation-First processing of one drama (runs when Drama adds or changes a drama, on schedule for
"not found yet", and from bulk actions):

 1-2 titles (from Drama)  3 adaptation or original screenplay  4-6 original title, author, platform, source
 7 chapters and completion (observed only)  8 already in Factory?  9 link drama <-> work (match rules)
 10 work into the priority queue / collections  11 EN/RU preparation tasks with rights state (no paid start)
"""
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.models import ContentCluster, DiscoveryCandidate, DramaAdaptation, Novel
from app.models.base import utcnow
from app.services import discovery, outbox, settings_store
from app.services.adaptation import clusters, premiere, priority, source_search

INITIAL_COLLECTION = ("chinese-drama-adaptations-2026", "Chinese Drama Adaptations 2026", 15.0)


def enabled(db: Session) -> bool:
    return bool(settings_store.get(db, "adaptation_first_enabled"))


def _source_id_for(db: Session, url: str | None):
    if not url:
        return None
    from app.services.sources.ingest import source_for_url

    try:
        return source_for_url(db, url).id
    except FactoryError:
        return None


def _novel_for(db: Session, cand: DiscoveryCandidate | None, title: str, author: str | None) -> Novel | None:
    if cand is not None and cand.novel_id:
        return db.get(Novel, cand.novel_id)
    for n in db.scalars(select(Novel).where(Novel.title_zh.isnot(None))).all():
        if discovery.norm(discovery.split_title(n.title_zh)[0]) == discovery.norm(title) and author and \
                n.author_zh and discovery.norm(n.author_zh) == discovery.norm(author):
            return n
    return None


def link_payload(db: Session, d: DramaAdaptation, c: ContentCluster | None) -> dict:
    cand = db.get(DiscoveryCandidate, d.candidate_id) if d.candidate_id else None
    return {"drama_id": d.external_ref, "factory_drama_id": str(d.id), "work_id": str(c.id) if c else None,
            "match_status": d.match_status, "relationship": d.relationship, "search_status": d.search_status,
            "next_search_at": d.next_search_at.isoformat() if d.next_search_at else None,
            "novel": {"title_zh": d.source_novel_title_zh, "author_zh": d.source_novel_author_zh,
                      "source_url": cand.source_url if cand else None,
                      "chapters": cand.chapter_count if cand else None,
                      "publication_status": cand.publication_status if cand else None}
            if d.source_novel_title_zh else None,
            "evidence": [{"kind": e.get("kind"), "url": e.get("url"), "credits_novel": e.get("credits_novel"),
                          "credits_author": e.get("credits_author")} for e in (d.evidence or [])][-5:]}


def process_drama(db: Session, d: DramaAdaptation, by: str, *, search: bool = True) -> dict:
    steps: dict = {"at": utcnow().isoformat(), "by": by}
    before = (d.match_status, d.search_status, d.cluster_id, d.source_novel_title_zh)
    steps["titles"] = {"zh": d.title_zh, "en": d.title_en, "ru": d.title_ru, "alt": d.alt_titles or []}
    if search and d.search_status not in ("original_screenplay",) and (
            d.search_status in ("pending", "not_found_yet", "needs_review") or not d.source_novel_title_zh):
        steps["search"] = source_search.run(db, d, by)
    steps["adaptation"] = d.relationship
    cand = novel = None
    if d.source_novel_title_zh and d.relationship != "original_screenplay":
        title = discovery.split_title(d.source_novel_title_zh)[0]
        cand = discovery.find_candidate(db, title, d.source_novel_author_zh)
        last = ((d.search_results or {}).get("last") or {}).get("results") or {}
        found = next((r for r in last.values() if r.get("novel_title_zh")), {})
        url = (d.snapshot or {}).get("manual_source_url") or found.get("url")
        if cand is None:
            cand, _ = discovery.upsert_candidate(
                db, {"title_zh": d.source_novel_title_zh, "author_zh": d.source_novel_author_zh,
                     "source_url": url, "source_id": _source_id_for(db, url)},
                origin=f"drama:{d.external_ref or d.id}"[:30], url=url)
        steps["work"] = {"candidate_id": str(cand.id), "in_library": bool(cand.novel_id),
                         "chapters": cand.chapter_count, "publication_status": cand.publication_status,
                         "source_url": cand.source_url}
        novel = _novel_for(db, cand, title, d.source_novel_author_zh)
        if novel is not None and cand.novel_id is None:
            cand.novel_id = novel.id
    discovery.link_drama(db, d)
    steps["match_status"] = d.match_status
    c, created = clusters.ensure(db, candidate=cand, novel=novel, drama=d)
    if d.relationship == "original_screenplay":
        c.original_status = "original_screenplay"
    for slug in (d.snapshot or {}).get("collections") or []:
        name, boost = (INITIAL_COLLECTION[1], INITIAL_COLLECTION[2]) if slug == INITIAL_COLLECTION[0] else (slug, 0.0)
        clusters.add_to_collection(db, clusters.collection(db, slug, name, boost), c, by)
    clusters.refresh(db, c, reason="drama processed")
    steps["priority"] = priority.compute(db, c).get("_summary")
    plan = premiere.plan(db, d)
    steps["premiere_plan"] = {"status": plan.status, "recommended_start": str(plan.recommended_start)}
    steps["tasks"] = {loc: {"rights": r, "state": ("blocked_rights" if not r["allowed"] else
                                                   "approved" if (c.translation_approval or {}).get(loc) else
                                                   "awaiting_owner_approval")}
                      for loc, r in premiere.rights_state(db, c).items()}
    if d.match_status == "confirmed" and d.relationship != "original_screenplay" and d.external_ref:
        from app.services.illustration import pipeline as illustration

        steps["illustration"] = illustration.on_link_confirmed(db, c, d, by=by)
    d.processing, d.processed_at = steps, utcnow()
    db.flush()
    if before != (d.match_status, d.search_status, d.cluster_id, d.source_novel_title_zh) or created:
        outbox.emit(db, "work.link.updated", "drama_adaptation", d.id, link_payload(db, d, c))
    if d.search_status in ("not_found_yet", "needs_review"):
        outbox.emit(db, "work.source_search.updated", "drama_adaptation", d.id,
                    {"drama_id": d.external_ref, "factory_drama_id": str(d.id), "work_id": str(c.id),
                     "search_status": d.search_status, "attempts": d.search_attempts,
                     "next_search_at": d.next_search_at.isoformat() if d.next_search_at else None})
    return steps


def enqueue(db: Session, d: DramaAdaptation, by: str, reason: str):
    from app.services.jobs import engine

    stamp = utcnow().strftime("%Y%m%d%H%M%S%f")
    return engine.enqueue(db, "adaptation.process_drama", {"drama_id": str(d.id), "by": by},
                          idempotency_key=f"adaptation:{d.id}:{reason}:{stamp}", priority=80, created_by=by)


def tick(db: Session) -> dict:
    """Periodic: scheduled source searches, availability refresh, priorities and plans (every N hours)."""
    out = {"searched": 0, "refreshed": 0, "recomputed": 0}
    if not enabled(db):
        return out
    for d in source_search.due(db, limit=10):
        enqueue(db, d, "scheduler", "retry")
        out["searched"] += 1
    for c in db.scalars(select(ContentCluster).where(ContentCluster.novel_id.isnot(None))).all():
        out["refreshed"] += int(clusters.refresh(db, c, reason="periodic"))
    hours = float(settings_store.get(db, "priority_recompute_hours") or 24)
    last = settings_store.get(db, "adaptation_last_recompute")
    from datetime import datetime, timedelta

    if not last or datetime.fromisoformat(last) < utcnow() - timedelta(hours=hours):
        out["recomputed"] = priority.recompute_all(db)
        for d in db.scalars(select(DramaAdaptation).where(DramaAdaptation.cluster_id.isnot(None))).all():
            premiere.plan(db, d)
        settings_store.set_value(db, "adaptation_last_recompute", utcnow().isoformat(), by="scheduler")
    return out


def host_of(url: str | None) -> str | None:
    return (urlsplit(url).hostname or None) if url else None
