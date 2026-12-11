"""Drama <-> Factory bridge: missing-novel candidates for Factory, missing-drama import candidates for Drama.

Sending a novel to Factory only creates a Discovery candidate (metadata). It never starts an import, buys rights,
or starts paid translation or publication: those stay behind Factory's own approvals and rights checks.
Importing a drama creates an unpublished catalog entry marked for review.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.core.logging import get_logger
from app.models import AdaptationLink, Drama, DramaAdaptation, DramaImportCandidate, Work
from app.models.base import utcnow
from app.services import discovery, settings_store
from app.services.qcore import costs, events, registry
from app.services.qcore import normalize as nz
from app.services.qcore.sources import SourceFact

log = get_logger(__name__)
ANNOUNCED = ("announced", "filming", "post_production", "scheduled")


# ---------------------------------------------------------------- Drama -> Factory

def send_to_factory(db: Session, w: Work, *, by: str, reason: str | None = None, hops: int = 0):
    """One-button "send to Factory": a Discovery candidate (review_status new) for the work."""
    if w.novel_id or w.candidate_id:
        return None
    # Factory's discovery keys are script-sensitive: hand over the simplified form (as mainland platforms list it)
    title = w.title_zh_hans or w.title_original
    if not title or not nz.has_cjk(title):
        raise ValidationFailed("the work has no original Chinese title yet", code="title_required")
    author = db.get(registry.Author, w.author_id).name_original if w.author_id else None
    if author:
        author = nz.to_simplified(author)
    aliases = sorted({t.title for t in registry.titles_of(db, "work", w.id)
                      if t.kind in ("original", "alias", "zh_hant") and nz.has_cjk(t.title) and t.title != title})
    c, created = discovery.upsert_candidate(db, {"title_zh": title, "author_zh": author, "aliases": aliases,
                                                 "source_url": w.original_url, "genres": w.genres or []},
                                            origin="drama", url=w.original_url)
    other = db.scalar(select(Work).where(Work.candidate_id == c.id, Work.id != w.id))
    if other is None:
        w.candidate_id = c.id
        w.discovery_status = "in_factory" if c.novel_id else "candidate"
        if c.novel_id and w.novel_id is None and db.scalar(select(Work).where(Work.novel_id == c.novel_id)) is None:
            w.novel_id = c.novel_id
    c.evidence = [*(c.evidence or []), {"origin": "drama", "url": None, "observed_at": utcnow().isoformat(),
                                        "fields": {"canonical_work_id": str(w.id), "reason": reason, "by": by}}][-60:]
    if created:
        costs.count(db, "candidates_created", "factory")
    db.flush()
    return c


def auto_send_to_factory(db: Session, w: Work, *, reason: str, hops: int = 0):
    if not settings_store.get(db, "factory_auto_candidates"):
        return None
    try:
        return send_to_factory(db, w, by="matching", reason=reason, hops=hops)
    except ValidationFailed:
        return None


# ---------------------------------------------------------------- Factory -> Drama

def _dedup(title_zh: str | None, title_en: str | None, tmdb) -> str | None:
    if tmdb:
        return f"tmdb:{tmdb}"
    if title_zh:
        return f"zh:{nz.norm_key(title_zh)}"[:300]
    if title_en:
        return f"en:{nz.norm_key(title_en)}"[:300]
    return None


def _release_status(year: int | None, premiere: str | None, given: str | None) -> str:
    if given and given != "unknown":
        return given
    today = utcnow().date()
    try:
        p = date.fromisoformat(premiere) if premiere else None
    except ValueError:
        p = None
    if p is not None:
        return "scheduled" if p > today else "aired"
    if year and year > today.year:
        return "announced"
    return "unknown"


def upsert_import_candidate(db: Session, w: Work, f: SourceFact, *, confident: bool, hops: int = 0):
    tmdb = f.adaptation_external_ids.get("tmdb")
    key = _dedup(f.adaptation_title_zh, f.adaptation_title_en, tmdb)
    if key is None:
        return None
    c = db.scalar(select(DramaImportCandidate).where(DramaImportCandidate.dedup_key == key))
    status = _release_status(f.year, f.premiere_date, f.release_status)
    created = c is None
    if created:
        c = DramaImportCandidate(dedup_key=key, work_id=w.id, title_zh=f.adaptation_title_zh, title_en=f.adaptation_title_en,
                                 adaptation_type=f.adaptation_type or "drama", year=f.year,
                                 tmdb_id=int(tmdb) if tmdb and str(tmdb).isdigit() else None,
                                 external_ids={k: v for k, v in f.adaptation_external_ids.items() if k != "tmdb"},
                                 release_status=status, premiere_date=_date(f.premiere_date),
                                 status="tracking" if status in ANNOUNCED else "new", evidence=[], origin=f.adapter)
        db.add(c)
        db.flush()
    c.evidence = [*(c.evidence or []), {**f.to_dict(), "observed_at": utcnow().isoformat(),
                                        "confident": confident}][-20:]
    was = c.release_status
    if status != "unknown" and status != was:
        c.release_status = status
    db.flush()
    if created:
        costs.count(db, "candidates_created", "drama")
        events.emit(db, "drama.discovered", "drama_import_candidate", c.id,
                    {"candidate_id": str(c.id), "work_id": str(w.id), "title_zh": c.title_zh, "title_en": c.title_en,
                     "tmdb_id": c.tmdb_id, "release_status": c.release_status}, hops=hops)
    if c.release_status in ANNOUNCED and (created or was != c.release_status):
        events.emit(db, "drama.release.announced", "drama_import_candidate", c.id,
                    {"candidate_id": str(c.id), "work_ids": [str(w.id)], "release_status": c.release_status,
                     "premiere_date": c.premiere_date.isoformat() if c.premiere_date else None}, hops=hops)
    maybe_auto_import(db, c, confident=confident)
    return c


def import_candidate_from_announcement(db: Session, w: Work, da: DramaAdaptation, hops: int = 0):
    """Factory's drama intelligence knows an (often announced) adaptation the Drama catalog lacks."""
    f = SourceFact(adapter="factory_drama_intelligence", structured=da.match_status == "confirmed",
                   adaptation_title_zh=da.title_zh, adaptation_title_en=da.title_en,
                   adaptation_titles_alt=[t for t in [da.title_ru, *(da.alt_titles or [])] if t],
                   release_status=da.premiere_status if da.premiere_status != "aired" else "aired",
                   premiere_date=da.premiere_date.isoformat() if da.premiere_date else None,
                   year=da.premiere_date.year if da.premiere_date else None, url=da.official_url)
    c = upsert_import_candidate(db, w, f, confident=da.match_status == "confirmed", hops=hops)
    if c is not None and da.title_ru and not c.title_ru:
        c.title_ru = da.title_ru
    return c


def _date(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def maybe_auto_import(db: Session, c: DramaImportCandidate, *, confident: bool) -> None:
    """Automatic import task (setting drama_auto_import): only for confident candidates that have aired or are
    airing; announced ones stay in tracking until their status changes."""
    if c.status != "new" or not confident or not settings_store.get(db, "drama_auto_import"):
        return
    from app.services.jobs import engine

    engine.enqueue(db, "core.import_drama", {"candidate_id": str(c.id)}, idempotency_key=f"core.import_drama:{c.id}",
                   priority=140, created_by="matching")


def import_drama(db: Session, candidate_id, by: str) -> Drama:
    """Create (or find) the Drama catalog entry for an import candidate; unpublished and marked for review."""
    from app.services.drama import importer
    from app.services.qcore import matching

    c = db.get(DramaImportCandidate, candidate_id)
    if c is None:
        raise LookupError("candidate not found")
    if c.drama_id:
        return db.get(Drama, c.drama_id)
    did = registry.entity_by_external_id(db, "drama", "tmdb", c.tmdb_id) if c.tmdb_id else None
    hits = list(registry.dramas_by_title(db, [t for t in (c.title_zh, c.title_en, c.title_ru) if t]))
    d = db.get(Drama, did) if did else (db.get(Drama, hits[0]) if len(hits) == 1 else None)
    if d is None:
        row = importer.clean_row({"title_original": c.title_zh, "title_en": c.title_en, "title_ru": c.title_ru,
                                  "year": c.year, "tmdb_id": c.tmdb_id,
                                  "drama_type": "short" if c.adaptation_type == "short_drama" else "long",
                                  "status": c.release_status if c.release_status in ("announced", "airing") else "unknown"},
                                 {})
        d, _res = importer.upsert(db, row, f"core:{by}"[:100])
        d.needs_review = True
        d.review_notes = [*(d.review_notes or []), {"field": "origin", "import": "adaptation matching",
                                                    "candidate_id": str(c.id)}]
    c.drama_id, c.status = d.id, "imported"
    registry.register_drama(db, d)
    w = db.get(Work, c.work_id) if c.work_id else None
    if w is not None:
        facts = [SourceFact.from_dict(e) for e in c.evidence or [] if isinstance(e, dict) and e.get("adapter")]
        res = matching.evaluate(db, w, drama=d, facts=facts)
        matching.upsert_link(db, w, res, drama=d, method=matching._method(res), adaptation_type=c.adaptation_type,
                             sources_used=sorted({f.adapter for f in facts}))
    db.flush()
    return d


def reject_candidate(db: Session, candidate_id, by: str) -> DramaImportCandidate:
    c = db.get(DramaImportCandidate, candidate_id)
    if c is None:
        raise LookupError("candidate not found")
    c.status = "rejected"
    c.evidence = [*(c.evidence or []), {"rejected_by": by, "at": utcnow().isoformat()}]
    return c


def linked_dramas(db: Session, work_id) -> list[AdaptationLink]:
    return list(db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == work_id,
                                                        AdaptationLink.status != "rejected")).all())
