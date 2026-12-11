"""Adaptation Matching Service (spec §4, §6): links works and screen adaptations in both directions.

Order of work (cost control, §13): registry titles and ids (free) -> Factory's own drama intelligence (free) ->
cached metadata -> open structured sources (Wikidata) -> search + AI extraction (only when configured and
needed). A link is confirmed automatically only with sufficient evidence: an id-to-id statement, or an explicit
source statement whose novel title AND author agree. A title match alone is never more than `pending`.
Decisions made by a person are sticky: matching updates their evidence but never changes their status.
"""
import math
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import AdaptationLink, DiscoveryCandidate, Drama, DramaAdaptation, Work
from app.models.base import utcnow
from app.services import settings_store
from app.services.qcore import costs, events, registry
from app.services.qcore import normalize as nz
from app.services.qcore import sources as src
from app.services.qcore.sources import SourceFact

log = get_logger(__name__)
HUMAN_METHODS = ("manual",)


class RetryLater(Exception):
    """Raised from a match job when a source was rate limited and nothing else answered: the job engine retries
    with backoff instead of recording 'no source'."""

    retryable = True


def thresholds(db: Session) -> tuple[float, float]:
    return (float(settings_store.get(db, "matching_auto_confirm_threshold") or 0.9),
            float(settings_store.get(db, "matching_candidate_threshold") or 0.35))


def noisy_or(values) -> float:
    return 1 - math.prod(1 - max(0.0, min(v, 0.999)) for v in values)


# ---------------------------------------------------------------- evidence evaluation

def _work_context(db: Session, w: Work) -> dict:
    titles = registry.titles_of(db, "work", w.id)
    return {"keys": {t.norm_key for t in titles if t.kind != "pinyin"},
            "zh_keys": {t.norm_key for t in titles if t.kind in ("original", "zh_hans", "zh_hant")},
            "base": {nz.base_key(t.title) for t in titles if t.kind != "pinyin"} - {""},
            "pinyin": set().union(*[nz.pinyin_keys(t.title) for t in titles if t.kind in ("original", "pinyin")] or [set()]),
            "authors": registry.author_keys(db, w.author_id),
            "wikidata": registry.external_ids_of(db, "work", w.id).get("wikidata")}


def _fact_novel_keys(f: SourceFact) -> set[str]:
    return {nz.norm_key(t) for t in [f.novel_title, *f.novel_titles_alt] if nz.norm_key(t)}


def evaluate(db: Session, w: Work, *, drama: Drama | None = None, da: DramaAdaptation | None = None,
             facts: list[SourceFact] | None = None, wctx: dict | None = None, independent_author: bool = True) -> dict:
    """Score one (work, adaptation) pair. `facts` must be statements about this adaptation.
    `independent_author=False` when the work itself was just registered from these facts: then the author
    agreeing with the same text statement is circular and does not make the statement strong."""
    wctx = wctx or _work_context(db, w)
    signals: dict[str, float] = {}
    evidence: list[dict] = []
    strong, contradiction, other_strong = False, None, False
    now = utcnow().isoformat()
    if drama is not None:
        dtitles = registry.titles_of(db, "drama", drama.id)
        dkeys = {t.norm_key for t in dtitles if t.kind != "pinyin"}
        common = wctx["keys"] & dkeys
        if common:
            zh = bool(common & wctx["zh_keys"])
            signals["title"] = 0.55 if zh else 0.4
            evidence.append({"kind": "title_match", "keys": sorted(common)[:5], "script": "zh" if zh else "translation",
                             "observed_at": now})
        else:
            dbase = {nz.base_key(t.title) for t in dtitles if t.kind != "pinyin"} - {""}
            if wctx["base"] & dbase:
                signals["title"] = 0.45
                evidence.append({"kind": "title_match_without_season", "keys": sorted(wctx["base"] & dbase)[:5],
                                 "observed_at": now})
            else:
                dpin = set().union(*[nz.pinyin_keys(t.title) for t in dtitles] or [set()])
                if wctx["pinyin"] & dpin:
                    signals["pinyin"] = 0.15
        for lang in ("zh", "en", "ru"):
            sim = nz.similarity((w.description or {}).get(lang), (drama.synopsis or {}).get(lang))
            if sim is not None and sim >= 0.12:
                signals["description"] = round(min(0.35, sim), 3)
                evidence.append({"kind": "description_similarity", "lang": lang, "value": round(sim, 3)})
                break
    for f in facts or []:
        keys = _fact_novel_keys(f)
        id_match = bool(wctx["wikidata"]) and f.novel_external_ids.get("wikidata") == wctx["wikidata"]
        if not (keys & wctx["keys"]) and not id_match:
            if f.structured or f.quote:
                other_strong = other_strong or f.structured
                evidence.append({"kind": "source_names_other_novel", "adapter": f.adapter, "url": f.url,
                                 "novel_title": f.novel_title, "author": f.author, "observed_at": now})
            continue
        fa = nz.author_key(f.author)
        if fa and wctx["authors"] and fa not in wctx["authors"] and not id_match:
            contradiction = f"{f.adapter}: author {f.author} differs from the work's author"
            evidence.append({"kind": "author_contradiction", "adapter": f.adapter, "url": f.url, "author": f.author,
                             "observed_at": now})
            continue
        author_ok = bool(fa) and fa in wctx["authors"] and (independent_author or f.structured)
        ev = {"kind": "source_statement", "adapter": f.adapter, "url": f.url, "structured": f.structured,
              "novel_title": f.novel_title, "author": f.author, "quote": f.quote, "observed_at": now}
        if id_match:
            signals["external_id"] = 0.97
            strong = True
            ev["kind"] = "external_id"
        elif f.structured:
            signals["source_claim"] = max(signals.get("source_claim", 0), 0.95 if (author_ok or not fa) else 0.85)
            strong = True
        else:
            s = 0.88 if author_ok else 0.7
            signals["source_claim"] = max(signals.get("source_claim", 0), s)
            strong = strong or author_ok
        if author_ok:
            signals["author"] = 0.6
        if f.characters and w.character_names:
            a = {nz.norm_key(c) for c in f.characters} - {""}
            b = {nz.norm_key(c) for c in w.character_names} - {""}
            if a and b and len(a & b) >= 2:
                signals["characters"] = round(min(0.8, 0.3 + 0.1 * len(a & b)), 2)
                ev["characters"] = sorted(a & b)[:10]
        evidence.append(ev)
    if da is not None:
        if da.match_status == "disputed":
            contradiction = contradiction or "Factory drama intelligence marks this adaptation as disputed"
        else:
            v = {"confirmed": 0.92, "probable": 0.6, "unverified": 0.3}.get(da.match_status, 0.3)
            signals["announcement"] = v
            strong = strong or da.match_status == "confirmed"
            evidence.append({"kind": "factory_drama_intelligence", "drama_adaptation_id": str(da.id),
                             "match_status": da.match_status, "urls": [e.get("url") for e in da.evidence or []
                                                                       if isinstance(e, dict) and e.get("url")][:5],
                             "observed_at": now})
    conf = noisy_or(signals.values()) if signals else 0.0
    if other_strong and not strong:
        conf = min(conf, 0.3)  # a structured source names a different novel for this adaptation
    return {"confidence": round(conf, 4), "signals": signals, "evidence": evidence, "strong": strong,
            "contradiction": contradiction}


# ---------------------------------------------------------------- links

def _emit_link(db: Session, link: AdaptationLink, status: str, hops: int) -> None:
    etype = {"confirmed": "adaptation.confirmed", "rejected": "adaptation.rejected"}.get(status, "adaptation.candidate.found")
    events.emit(db, etype, "adaptation_link", link.id,
                {"link_id": str(link.id), "work_id": str(link.work_id),
                 "drama_id": str(link.drama_id) if link.drama_id else None,
                 "drama_adaptation_id": str(link.drama_adaptation_id) if link.drama_adaptation_id else None,
                 "status": status, "confidence": link.confidence}, hops=hops)


def _refresh_work_status(db: Session, w: Work) -> None:
    links = db.scalars(select(AdaptationLink.status).where(AdaptationLink.work_id == w.id)).all()
    w.match_status = "confirmed" if "confirmed" in links else ("candidate" if any(
        s in ("pending", "candidate", "conflict") for s in links) else "none")


def upsert_link(db: Session, w: Work, result: dict, *, drama: Drama | None = None, da: DramaAdaptation | None = None,
                method: str, adaptation_type: str | None = None, sources_used: list[str] | None = None,
                hops: int = 0, by: str = "matching") -> AdaptationLink | None:
    auto_t, cand_t = thresholds(db)
    conf = result["confidence"]
    if result["contradiction"]:
        status = "conflict"
    elif result["strong"] and conf >= auto_t:
        status = "confirmed"
    elif conf >= cand_t:
        status = "pending"
    else:
        status = None
    q = select(AdaptationLink).where(AdaptationLink.work_id == w.id)
    q = q.where(AdaptationLink.drama_id == drama.id) if drama is not None else \
        q.where(AdaptationLink.drama_adaptation_id == da.id, AdaptationLink.drama_id.is_(None))
    link = db.scalar(q)
    if link is None and status is None:
        return None
    now = utcnow()
    if link is None:
        link = AdaptationLink(id=uuid.uuid4(), work_id=w.id, drama_id=drama.id if drama is not None else None,
                              drama_adaptation_id=da.id if da is not None else None, history=[], evidence=[],
                              sources=[], signals={}, status=status, method=method)
        db.add(link)
        old = None
    else:
        old = link.status
        if da is not None and link.drama_adaptation_id is None:
            link.drama_adaptation_id = da.id
    link.adaptation_type = adaptation_type or link.adaptation_type or _type_of(drama)
    link.confidence, link.signals, link.checked_at = conf, result["signals"], now
    seen = {(e.get("kind"), e.get("adapter"), e.get("url"), e.get("novel_title")) for e in link.evidence or []}
    fresh = [e for e in result["evidence"] if (e.get("kind"), e.get("adapter"), e.get("url"), e.get("novel_title")) not in seen]
    link.evidence = [*(link.evidence or []), *fresh][-60:]
    link.sources = sorted(set(link.sources or []) | set(sources_used or []))
    if da is not None:
        link.release_status = da.premiere_status or link.release_status
        link.premiere_date = da.premiere_date or link.premiere_date
    human = link.reviewed_by is not None and old in ("confirmed", "rejected")
    new_status = old if human else (status or old)
    if old == "confirmed" and new_status == "pending" and not human:
        new_status = "confirmed"  # never silently downgrade; a contradiction still moves it to conflict
    if new_status != old:
        link.status = new_status
        link.method = method if old is None or new_status == "confirmed" else link.method
        link.history = [*(link.history or []), {"at": now.isoformat(), "by": by, "from": old, "to": new_status,
                                                "confidence": conf, "signals": result["signals"]}]
        db.flush()
        if new_status == "confirmed":
            costs.count(db, "links_confirmed_auto")
        elif new_status in ("pending", "conflict"):
            costs.count(db, "links_pending")
        _emit_link(db, link, new_status, hops)
    db.flush()
    _refresh_work_status(db, w)
    return link


def _type_of(drama: Drama | None) -> str:
    if drama is None:
        return "drama"
    return "short_drama" if drama.drama_type == "short" else "drama"


def review(db: Session, link_id, decision: str, by: str, note: str | None = None) -> AdaptationLink:
    link = db.get(AdaptationLink, link_id)
    if link is None:
        raise LookupError("link not found")
    status = {"confirm": "confirmed", "reject": "rejected", "pending": "pending"}[decision]
    old = link.status
    link.status, link.reviewed_by, link.reviewed_at = status, by, utcnow()
    link.history = [*(link.history or []), {"at": utcnow().isoformat(), "by": by, "from": old, "to": status,
                                            "note": note, "manual": True}]
    if status == "confirmed":
        costs.count(db, "links_confirmed_manual")
    elif status == "rejected":
        costs.count(db, "links_rejected")
    db.flush()
    _emit_link(db, link, status, 0)
    w = db.get(Work, link.work_id)
    _refresh_work_status(db, w)
    return link


def manual_link(db: Session, work_id, drama_id, by: str, evidence_url: str | None = None,
                note: str | None = None, adaptation_type: str | None = None) -> AdaptationLink:
    w, d = db.get(Work, work_id), db.get(Drama, drama_id)
    if w is None or d is None:
        raise LookupError("work or drama not found")
    link = db.scalar(select(AdaptationLink).where(AdaptationLink.work_id == w.id, AdaptationLink.drama_id == d.id))
    if link is None:
        link = AdaptationLink(id=uuid.uuid4(), work_id=w.id, drama_id=d.id, status="pending", method="manual",
                              confidence=1.0, signals={"manual": 1.0}, evidence=[], sources=["manual"], history=[],
                              adaptation_type=adaptation_type or _type_of(d))
        db.add(link)
        db.flush()
    link.evidence = [*(link.evidence or []), {"kind": "manual", "url": evidence_url, "note": note, "by": by,
                                              "observed_at": utcnow().isoformat()}]
    return review(db, link.id, "confirm", by, note)


# ---------------------------------------------------------------- source lookups

def _collect(db: Session, direction: str, titles: list[str], author: str | None, job_id=None) -> tuple[list[SourceFact], list[str], list[str]]:
    """Ask enabled structured adapters, then search + AI. Returns (facts, adapters used, errors)."""
    facts: list[SourceFact] = []
    used, errors = [], []
    titles = [t for t in dict.fromkeys(titles) if t]
    if not titles:
        return facts, used, errors
    for a in src.enabled_adapters(db):
        if a.name == "web_search":
            continue
        payload = {"titles": sorted({nz.norm_key(t) + "|" + t for t in titles}), "author": author or ""}
        try:
            if direction == "drama":
                rows, _ = src.cached(db, a, "novel_for_drama", payload, lambda a=a: [f.to_dict() for f in a.novel_for_drama(titles)])
            else:
                rows, _ = src.cached(db, a, "adaptations_for_work", payload,
                                     lambda a=a: [f.to_dict() for f in a.adaptations_for_work(titles, author)])
            facts += [SourceFact.from_dict(r) for r in rows]
            used.append(a.name)
        except costs.LimitReached as e:
            errors.append(f"{a.name}: {e.what}")
            break
        except src.SourceRateLimited as e:
            errors.append(f"rate_limited: {e}")
        except Exception as e:  # noqa: BLE001 - one source failing never stops matching
            errors.append(f"{a.name}: {type(e).__name__}: {str(e)[:200]}")
    # text search + AI extraction: only when structured sources found nothing
    search = src.ADAPTERS["web_search"]
    zh = next((t for t in titles if nz.has_cjk(t)), None)
    if not facts and zh and src.is_enabled(db, search):
        texts = []
        for q in src.build_queries(db, zh, direction)[:4]:
            try:
                rows, _ = src.cached(db, search, "search", {"q": q}, lambda q=q: search.search(q))
                texts += [{"text": f"{r.get('title') or ''}\n{r.get('snippet') or ''}", "url": r.get("url"),
                           "adapter": "web_search"} for r in rows]
            except costs.LimitReached as e:
                errors.append(f"web_search: {e.what}")
                break
            except Exception as e:  # noqa: BLE001
                errors.append(f"web_search: {type(e).__name__}: {str(e)[:200]}")
        if texts:
            from app.services.qcore import ai_extract

            found, info = ai_extract.extract(db, texts, job_id=job_id)
            facts += found
            used.append("web_search+ai")
            if info.get("skipped"):
                errors.append(f"ai: {info['skipped']}")
    return facts, used, errors


def work_from_fact(db: Session, f: SourceFact, hops: int) -> Work | None:
    """The work a source statement names: found in the registry, else registered as a discovered work."""
    titles = [f.novel_title, *f.novel_titles_alt]
    w, _reason = registry.find_work(db, titles=[t for t in titles if t], author=f.author,
                                    external_ids=f.novel_external_ids)
    if w is not None:
        registry.upsert_work(db, {"alt_titles": [t for t in titles if t], "author": f.author,
                                  "external_ids": f.novel_external_ids, "origin_platform": f.platform},
                             source=f"source:{f.adapter}", url=f.url, hops=hops)
        return w
    if not f.novel_title or not (f.structured or f.quote):
        return None
    title_zh = f.novel_title if nz.has_cjk(f.novel_title) else next((t for t in f.novel_titles_alt if nz.has_cjk(t)), None)
    data = {"title_original": title_zh, "alt_titles": [t for t in titles if t and t != title_zh],
            "title_en": next((t for t in titles if t and not nz.has_cjk(t)), None), "author": f.author,
            "external_ids": f.novel_external_ids, "origin_platform": f.platform}
    if not title_zh and not data["title_en"]:
        return None
    w, created = registry.upsert_work(db, data, source=f"source:{f.adapter}", url=f.url, emit=False, hops=hops)
    if created:
        events.emit(db, "novel.discovered", "work", w.id, {"work_id": str(w.id), "title_zh": w.title_original,
                                                           "origin": f"adaptation:{f.adapter}"}, hops=hops)
    return w


def match_drama(db: Session, drama_id, *, hops: int = 0, use_sources: bool = True, job_id=None,
                extra_facts: list[SourceFact] | None = None) -> dict:
    """Drama -> novel: Chinese title, literary source, novel and author, presence in Factory, link or candidate."""
    from app.services.qcore import bridge

    d = db.get(Drama, drama_id)
    if d is None:
        return {"status": "not_found"}
    registry.register_drama(db, d)
    zh = registry.chinese_title(d)
    titles = [t for t in [zh, d.title_original, d.title_en, *(d.alt_titles or [])] if t]
    out = {"drama_id": str(d.id), "chinese_title": zh, "links": [], "created_works": [], "errors": [], "sources": []}
    confirmed = db.scalar(select(AdaptationLink.id).where(AdaptationLink.drama_id == d.id,
                                                          AdaptationLink.status == "confirmed").limit(1))
    facts: list[SourceFact] = []
    if use_sources and not confirmed:
        facts, used, errors = _collect(db, "drama", titles, None, job_id)
        out["sources"], out["errors"] = used, errors
        # a statement about a different screen work with the same name (other TMDB id) is not about this drama
        facts = [f for f in facts if not (d.tmdb_id and f.adaptation_external_ids.get("tmdb")
                                         and str(f.adaptation_external_ids["tmdb"]) != str(d.tmdb_id))]
    facts += list(extra_facts or [])
    candidates: dict[uuid.UUID, Work] = {}
    for wid in registry.works_by_title(db, titles):
        w = registry._live(db, wid)
        if w is not None:
            candidates[w.id] = w
    fresh: set = set()
    for f in facts:
        before = registry.find_work(db, titles=[t for t in [f.novel_title, *f.novel_titles_alt] if t], author=f.author,
                                    external_ids=f.novel_external_ids)[0]
        w = work_from_fact(db, f, hops)
        if w is not None:
            if before is None:
                fresh.add(w.id)
                out["created_works"].append(str(w.id))
            candidates[w.id] = w
    das = _announcements_for_titles(db, titles)
    for da in das:
        w = _work_for_announcement(db, da, hops)
        if w is not None:
            candidates.setdefault(w.id, w)
    for w in candidates.values():
        da = next((x for x in das if _work_for_announcement(db, x, hops, create=False) is w), None)
        res = evaluate(db, w, drama=d, da=da, facts=facts, independent_author=w.id not in fresh)
        link = upsert_link(db, w, res, drama=d, da=da, method=_method(res), sources_used=out["sources"], hops=hops)
        if link is not None:
            out["links"].append({"work_id": str(w.id), "status": link.status, "confidence": link.confidence})
            if link.status in ("confirmed", "pending") and w.novel_id is None and w.candidate_id is None:
                bridge.auto_send_to_factory(db, w, reason=f"drama:{d.id}", hops=hops)
    if not out["links"] and any(e.startswith("rate_limited") for e in out["errors"]) and job_id is not None:
        raise RetryLater("; ".join(out["errors"]))
    if not out["links"]:
        out["status"] = "source_unknown"
        costs.count(db, "errors" if out["errors"] else "candidates_created", "no_source", 0)
    return out


def _method(res: dict) -> str:
    s = res["signals"]
    if "external_id" in s:
        return "external_id"
    if "source_claim" in s:
        return "source"
    if "announcement" in s:
        return "drama_intelligence"
    return "registry"


def _announcements_for_titles(db: Session, titles: list[str]) -> list[DramaAdaptation]:
    keys = {nz.norm_key(t) for t in titles} - {""}
    out = []
    for f in ("title_zh", "title_en", "title_ru"):
        col = getattr(DramaAdaptation, f)
        for da in db.scalars(select(DramaAdaptation).where(col.isnot(None))).all():
            if nz.norm_key(getattr(da, f)) in keys and da not in out:
                out.append(da)
    return out


def _work_for_announcement(db: Session, da: DramaAdaptation, hops: int, create: bool = True) -> Work | None:
    if da.novel_id:
        w = registry.work_for_novel(db, da.novel_id)
        if w is not None:
            return w
    if da.candidate_id:
        w = db.scalar(select(Work).where(Work.candidate_id == da.candidate_id))
        if w is not None:
            return registry._live(db, w.id)
        if create:
            c = db.get(DiscoveryCandidate, da.candidate_id)
            if c is not None:
                return registry.ensure_work_for_candidate(db, c, hops=hops)
    if da.source_novel_title_zh:
        w, _ = registry.find_work(db, titles=[da.source_novel_title_zh], author=da.source_novel_author_zh)
        return w
    return None


def match_work(db: Session, work_id, *, hops: int = 0, use_sources: bool = True, job_id=None) -> dict:
    """Novel -> adaptations: existing dramas, Factory announcements, sources; missing ones become Drama import
    candidates (tracked while announced)."""
    from app.services.qcore import bridge

    w = registry._live(db, work_id)
    if w is None:
        return {"status": "not_found"}
    wctx = _work_context(db, w)
    titles = [t.title for t in registry.titles_of(db, "work", w.id) if t.kind != "pinyin"]
    author = db.get(registry.Author, w.author_id).name_original if w.author_id else None
    out = {"work_id": str(w.id), "links": [], "import_candidates": [], "errors": [], "sources": []}
    pairs: dict[tuple, dict] = {}  # (drama_id|None, da_id|None) -> {"drama", "da", "facts"}

    def add(drama=None, da=None, fact=None):
        k = (drama.id if drama is not None else None, da.id if da is not None and drama is None else None)
        p = pairs.setdefault(k, {"drama": drama, "da": None, "facts": []})
        if da is not None:
            p["da"] = da
        if fact is not None:
            p["facts"].append(fact)

    for did in registry.dramas_by_title(db, titles):
        d = db.get(Drama, did)
        if d is not None:
            add(drama=d)
    # Factory drama intelligence: announcements whose source novel is this work
    for da in db.scalars(select(DramaAdaptation).where(DramaAdaptation.source_novel_title_zh.isnot(None))).all():
        if nz.norm_key(da.source_novel_title_zh) in wctx["keys"] or (w.candidate_id and da.candidate_id == w.candidate_id) \
                or (w.novel_id and da.novel_id == w.novel_id):
            dramas = [db.get(Drama, x) for x in registry.dramas_by_title(db, [t for t in (da.title_zh, da.title_en, da.title_ru) if t])]
            if dramas:
                for d in dramas:
                    add(drama=d, da=da)
            else:
                add(da=da)
    facts: list[SourceFact] = []
    if use_sources:
        facts, used, errors = _collect(db, "novel", titles, author, job_id)
        out["sources"], out["errors"] = used, errors
    for f in facts:
        drama = None
        tmdb = f.adaptation_external_ids.get("tmdb")
        if tmdb:
            did = registry.entity_by_external_id(db, "drama", "tmdb", tmdb)
            drama = db.get(Drama, did) if did else None
        if drama is None:
            names = [t for t in (f.adaptation_title_zh, f.adaptation_title_en, *f.adaptation_titles_alt) if t]
            hits = list(registry.dramas_by_title(db, names))
            drama = db.get(Drama, hits[0]) if len(hits) == 1 else None
        if drama is not None:
            add(drama=drama, fact=f)
        else:
            res = evaluate(db, w, facts=[f], wctx=wctx)
            if res["contradiction"] or not (f.adaptation_title_zh or f.adaptation_title_en):
                continue
            cand = bridge.upsert_import_candidate(db, w, f, confident=res["strong"], hops=hops)
            if cand is not None:
                out["import_candidates"].append(str(cand.id))
    for p in pairs.values():
        res = evaluate(db, w, drama=p["drama"], da=p["da"], facts=p["facts"], wctx=wctx)
        if p["drama"] is None and p["da"] is not None:
            link = upsert_link(db, w, res, da=p["da"], method=_method(res), sources_used=out["sources"], hops=hops)
            if link is not None and not db.scalar(select(registry.Drama.id).where(
                    registry.Drama.id.in_(list(registry.dramas_by_title(db, [p["da"].title_zh or "", p["da"].title_en or ""])) or [uuid.uuid4()]))):
                bridge.import_candidate_from_announcement(db, w, p["da"], hops=hops)
        else:
            link = upsert_link(db, w, res, drama=p["drama"], da=p["da"], method=_method(res),
                               sources_used=out["sources"], hops=hops)
        if link is not None:
            out["links"].append({"drama_id": str(link.drama_id) if link.drama_id else None,
                                 "drama_adaptation_id": str(link.drama_adaptation_id) if link.drama_adaptation_id else None,
                                 "status": link.status, "confidence": link.confidence})
    if not out["links"] and not out["import_candidates"] and job_id is not None \
            and any(e.startswith("rate_limited") for e in out["errors"]):
        raise RetryLater("; ".join(out["errors"]))
    w.last_matched_at = utcnow()
    return out
