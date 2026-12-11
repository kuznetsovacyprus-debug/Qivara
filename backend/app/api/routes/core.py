"""Qivara Core API: registries, Adaptation Management, cross-module cards (admin) and public site blocks.

RBAC: viewer reads; operator starts matching runs and retries jobs; editor edits the registry, confirms/rejects
links, sends novels to Factory, imports dramas and publishes localizations; admin changes Matching Settings.
Public endpoints expose only confirmed links and never a link to a page that does not exist.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import AdaptationLink, Drama, Job, Novel, Work, WorkSubscription
from app.models.base import utcnow
from app.services import audit, settings_store
from app.services.audit import Actor
from app.services.jobs import engine
from app.services.qcore import bridge, cards, costs, lifecycle, matching, registry
from app.services.qcore import sources as src
from app.services.qcore.sources import SourceFact

router = APIRouter(prefix="/api/v1/core", tags=["qivara-core"])
public = APIRouter(prefix="/api/v1/public", tags=["public"])

SETTINGS_KEYS = ("matching_auto_confirm_threshold", "matching_candidate_threshold", "matching_ai_enabled",
                 "matching_ai_daily_cost_limit", "matching_ai_monthly_cost_limit", "matching_daily_search_limit",
                 "matching_monthly_search_limit", "matching_cache_days", "metadata_adapters", "matching_query_templates",
                 "factory_auto_candidates", "drama_auto_import", "translation_priority_weights",
                 "translation_priority_half_values", "public_drama_url_template")


def _uuid(v: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError as e:
        raise HTTPException(404, "not found") from e


def _work(db: Session, wid: str) -> Work:
    w = registry._live(db, _uuid(wid))
    if w is None:
        raise HTTPException(404, "work not found")
    return w


def _drama(db: Session, did: str) -> Drama:
    d = db.get(Drama, _uuid(did))
    if d is None:
        raise HTTPException(404, "drama not found")
    return d


def _fail(e: Exception) -> HTTPException:
    if isinstance(e, LookupError):
        return HTTPException(404, str(e))
    if isinstance(e, FactoryError):
        from app.core.errors import RightsViolation

        return HTTPException(403 if isinstance(e, RightsViolation) else 400, {"code": e.code, "message": str(e)})
    return HTTPException(400, str(e))


def _manual_key(kind: str, ident) -> str:
    return f"{kind}:{ident}:manual:{utcnow().strftime('%Y%m%d%H%M%S%f')}"


# ------------------------------------------------------------------ works (Content / Title / Author / External IDs)

class WorkIn(BaseModel):
    title_original: str | None = Field(default=None, max_length=500)
    title_zh_hans: str | None = Field(default=None, max_length=500)
    title_zh_hant: str | None = Field(default=None, max_length=500)
    title_pinyin: str | None = Field(default=None, max_length=800)
    title_en: str | None = Field(default=None, max_length=500)
    title_ru: str | None = Field(default=None, max_length=500)
    alt_titles: list[str] = Field(default_factory=list, max_length=100)
    author: str | None = Field(default=None, max_length=300)
    author_aliases: list[str] = Field(default_factory=list, max_length=30)
    original_url: str | None = Field(default=None, max_length=1000)
    origin_platform: str | None = Field(default=None, max_length=100)
    description: dict[str, str] = Field(default_factory=dict)
    genres: list[str] = Field(default_factory=list, max_length=50)
    character_names: list[str] = Field(default_factory=list, max_length=200)
    external_ids: dict[str, str] = Field(default_factory=dict)
    cover_url: str | None = Field(default=None, max_length=1000)


@router.get("/works")
def list_works(q: str | None = None, match_status: str | None = None, limit: int = 200,
               actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    stmt = select(Work).where(Work.merged_into_id.is_(None))
    if q:
        ids = list(registry.works_by_title(db, [q]))
        like = f"%{q}%"
        stmt = stmt.where(or_(Work.id.in_(ids or [uuid.uuid4()]), Work.title_original.ilike(like),
                              Work.title_en.ilike(like), Work.title_ru.ilike(like)))
    if match_status:
        stmt = stmt.where(Work.match_status == match_status)
    rows = db.scalars(stmt.order_by(Work.priority_score.desc().nulls_last(), Work.created_at.desc())
                      .limit(min(max(limit, 1), 1000))).all()
    return [cards.work_out(db, w, brief=True) for w in rows]


@router.post("/works", status_code=201)
def create_work(body: WorkIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Registry-first: an existing work (by external id, or by any title with a non-contradicting author) is
    enriched instead of duplicated."""
    data = body.model_dump()
    if not any(data.get(k) for k in ("title_original", "title_zh_hans", "title_zh_hant", "title_en", "title_ru")):
        raise HTTPException(422, "a title is required")
    w, created = registry.upsert_work(db, data, source=f"manual:{actor.label}"[:100], url=body.original_url)
    audit.record(db, actor, "core.work_upsert", "work", w.id, {"created": created})
    db.commit()
    if created:
        _enqueue_match_work(db, w, actor)
    return {"created": created, "work": cards.work_out(db, w)}


def _enqueue_match_work(db: Session, w: Work, actor: Actor, use_sources: bool = True) -> Job:
    job, _ = engine.enqueue(db, "core.match_work", {"work_id": str(w.id), "use_sources": use_sources},
                            idempotency_key=_manual_key("core.match_work", w.id), priority=90, created_by=actor.label)
    db.commit()
    engine.dispatch(job)
    return job


@router.get("/works/{wid}")
def get_work(wid: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return cards.novel_card(db, _work(db, wid))


@router.patch("/works/{wid}")
def patch_work(wid: str, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Editor corrections overwrite (unlike imports, which only fill gaps and record conflicts)."""
    w = _work(db, wid)
    direct = {"title_original", "title_zh_hans", "title_zh_hant", "title_pinyin", "title_en", "title_ru",
              "original_url", "origin_platform", "cover_url", "description", "genres", "character_names", "notes",
              "work_type"}
    unknown = set(body) - direct - {"author", "alt_titles", "external_ids"}
    if unknown:
        raise HTTPException(400, f"fields not editable: {sorted(unknown)}")
    for k in direct & set(body):
        setattr(w, k, body[k])
    if body.get("author"):
        a = registry.get_or_create_author(db, body["author"], source=f"manual:{actor.label}"[:100])
        w.author_id = a.id
    registry.upsert_work(db, {"alt_titles": body.get("alt_titles") or [], "external_ids": body.get("external_ids") or {},
                              **{k: body[k] for k in ("title_original", "title_en", "title_ru") if body.get(k)}},
                         source=f"manual:{actor.label}"[:100], emit=False)
    for kind in ("original", "zh_hans", "zh_hant", "pinyin", "en", "ru"):
        registry.add_title(db, "work", w.id, kind, getattr(w, f"title_{kind}" if kind != "original" else "title_original"),
                           f"manual:{actor.label}"[:100])
    from app.services.qcore import events

    events.emit(db, "novel.metadata.updated", "work", w.id, {"work_id": str(w.id), "fields": sorted(body),
                                                             "source": "manual"})
    audit.record(db, actor, "core.work_edit", "work", w.id, {"fields": sorted(body)})
    db.commit()
    return cards.work_out(db, w)


class ConflictIn(BaseModel):
    index: int = Field(ge=0)
    keep: str = Field(pattern="^(existing|observed)$")


@router.post("/works/{wid}/conflicts/resolve")
def resolve_conflict(wid: str, body: ConflictIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    w = _work(db, wid)
    conflicts = list(w.conflicts or [])
    if body.index >= len(conflicts):
        raise HTTPException(404, "conflict not found")
    c = dict(conflicts[body.index])
    if body.keep == "observed" and c["field"] in ("title_original", "original_url", "origin_platform"):
        setattr(w, c["field"], c["observed"])
    elif body.keep == "observed" and c["field"] == "author":
        w.author_id = registry.get_or_create_author(db, c["observed"]).id
    c.update({"status": "resolved", "kept": body.keep, "resolved_by": actor.label, "resolved_at": utcnow().isoformat()})
    conflicts[body.index] = c
    w.conflicts = conflicts
    audit.record(db, actor, "core.conflict_resolved", "work", w.id, {"field": c["field"], "keep": body.keep})
    db.commit()
    return cards.work_out(db, w)


class MergeIn(BaseModel):
    into: str


@router.post("/works/{wid}/merge")
def merge_work(wid: str, body: MergeIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Duplicate Candidates: merge this work into another (ids, titles, links move; the old id keeps resolving)."""
    try:
        keep = registry.merge_works(db, _uuid(body.into), _uuid(wid), actor.label)
    except LookupError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.work_merged", "work", keep.id, {"merged": wid})
    db.commit()
    return cards.work_out(db, keep)


@router.post("/works/{wid}/send-to-factory")
def work_send_to_factory(wid: str, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    w = _work(db, wid)
    try:
        c = bridge.send_to_factory(db, w, by=actor.label, reason="manual")
    except FactoryError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.send_to_factory", "work", w.id, {"candidate_id": str(c.id) if c else None})
    db.commit()
    return {"candidate_id": str(c.id) if c else (str(w.candidate_id) if w.candidate_id else None),
            "already_in_factory": c is None, "note": "Discovery candidate only: no import, rights or paid translation"}


@router.post("/works/{wid}/rematch", status_code=202)
def work_rematch(wid: str, use_sources: bool = True, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    w = _work(db, wid)
    job = _enqueue_match_work(db, w, actor, use_sources)
    return {"job_id": str(job.id)}


class PublishIn(BaseModel):
    public_url: str = Field(min_length=1, max_length=1000)
    title: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=5000)


@router.post("/works/{wid}/localizations/{locale}/publish")
def publish_localization(wid: str, locale: str, body: PublishIn, actor: Actor = Depends(editor),
                         db: Session = Depends(get_db)):
    """Record that the site published this translation. Factory's rights gate must allow the locale."""
    if locale not in lifecycle.locales(db):
        raise HTTPException(400, "unsupported locale")
    w = _work(db, wid)
    try:
        loc = lifecycle.publish_localization(db, w, locale, body.public_url, actor.label, title=body.title,
                                             description=body.description)
    except FactoryError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.localization_published", "work", w.id, {"locale": locale})
    db.commit()
    return {"locale": loc.locale, "status": loc.status, "public_url": loc.public_url}


@router.get("/works/{wid}/subscriptions")
def work_subscriptions(wid: str, locale: str, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Pending "Coming Soon" subscribers, for the site's mailer once the localization is published."""
    w = _work(db, wid)
    return [{"contact": s.contact, "created_at": s.created_at.isoformat()}
            for s in lifecycle.pending_notifications(db, w.id, locale)]


# ------------------------------------------------------------------ Factory novel card / Drama card

@router.get("/novels/{novel_id}/adaptations")
def novel_adaptations(novel_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    n = db.get(Novel, _uuid(novel_id))
    if n is None:
        raise HTTPException(404, "novel not found")
    w = registry.work_for_novel(db, n.id)
    if w is None:
        w = registry.ensure_work_for_novel(db, n)
        if w is None:
            return {"work": None, "adaptations": [], "missing_dramas": [], "next_premiere": None}
        db.commit()
    return cards.novel_card(db, w)


@router.get("/dramas/{drama_id}/source")
def drama_source(drama_id: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return cards.drama_card(db, _drama(db, drama_id))


@router.post("/dramas/{drama_id}/rematch", status_code=202)
def drama_rematch(drama_id: str, use_sources: bool = True, actor: Actor = Depends(operator),
                  db: Session = Depends(get_db)):
    d = _drama(db, drama_id)
    job, _ = engine.enqueue(db, "core.match_drama", {"drama_id": str(d.id), "use_sources": use_sources},
                            idempotency_key=_manual_key("core.match_drama", d.id), priority=90, created_by=actor.label)
    db.commit()
    engine.dispatch(job)
    return {"job_id": str(job.id)}


class SendIn(BaseModel):
    work_id: str | None = None


@router.post("/dramas/{drama_id}/send-to-factory")
def drama_send_to_factory(drama_id: str, body: SendIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """One button on the drama card: the (best) source novel goes to Factory's candidate queue."""
    d = _drama(db, drama_id)
    if body.work_id:
        w = _work(db, body.work_id)
    else:
        lk = db.scalar(select(AdaptationLink).where(AdaptationLink.drama_id == d.id,
                                                    AdaptationLink.status.in_(("confirmed", "pending")))
                       .order_by(AdaptationLink.status, AdaptationLink.confidence.desc()).limit(1))
        if lk is None:
            raise HTTPException(409, "no literary source found for this drama yet")
        w = _work(db, str(lk.work_id))
    try:
        c = bridge.send_to_factory(db, w, by=actor.label, reason=f"drama:{d.id}")
    except FactoryError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.send_to_factory", "drama", d.id, {"work_id": str(w.id)})
    db.commit()
    return {"work_id": str(w.id), "candidate_id": str(c.id) if c else (str(w.candidate_id) if w.candidate_id else None),
            "already_in_factory": c is None}


class EvidenceIn(BaseModel):
    adapter: str = Field(default="manual", max_length=40)
    url: str | None = Field(default=None, max_length=1000)
    text: str | None = Field(default=None, max_length=20000)  # pasted page text for AI extraction
    novel_title: str | None = Field(default=None, max_length=500)
    author: str | None = Field(default=None, max_length=300)
    platform: str | None = Field(default=None, max_length=100)
    quote: str | None = Field(default=None, max_length=1000)


@router.post("/dramas/{drama_id}/source-evidence")
def drama_source_evidence(drama_id: str, body: EvidenceIn, actor: Actor = Depends(editor),
                          db: Session = Depends(get_db)):
    """Manual-only sources (Baidu Baike, Douban, MDL, JJWXC, Qidian, platforms): an editor records what the page
    says. Structured fields are used as given; pasted text goes through AI extraction (verified quotes only)."""
    d = _drama(db, drama_id)
    if body.adapter not in src.ADAPTERS:
        raise HTTPException(400, f"adapter must be one of {sorted(src.ADAPTERS)}")
    facts: list[SourceFact] = []
    info: dict = {}
    if body.novel_title:
        facts.append(SourceFact(adapter=body.adapter, url=body.url, structured=False,
                                quote=body.quote or f"{actor.label}: {body.novel_title}", novel_title=body.novel_title,
                                author=body.author, platform=body.platform or src.platform_of(body.url)))
    elif body.text:
        from app.services.qcore import ai_extract

        facts, info = ai_extract.extract(db, [{"text": body.text, "url": body.url, "adapter": body.adapter}])
    else:
        raise HTTPException(422, "give novel_title (and author) or the page text")
    result = matching.match_drama(db, d.id, use_sources=False, extra_facts=facts)
    audit.record(db, actor, "core.source_evidence", "drama", d.id, {"adapter": body.adapter, "facts": len(facts)})
    db.commit()
    return {"facts": [f.to_dict() for f in facts], "ai": info, "result": result}


class PopularityIn(BaseModel):
    value: float = Field(ge=0)
    source: str = Field(default="manual", max_length=50)


@router.put("/dramas/{drama_id}/popularity")
def drama_popularity(drama_id: str, body: PopularityIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    d = _drama(db, drama_id)
    lifecycle.set_popularity(db, d, body.value, body.source)
    db.commit()
    return cards.drama_brief(d)


# ------------------------------------------------------------------ Adaptation Management

@router.get("/adaptations")
def adaptations(tab: str = "pending", limit: int = 200, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    if tab not in cards.TABS:
        raise HTTPException(400, f"tab must be one of {cards.TABS}")
    return cards.queue(db, tab, min(max(limit, 1), 1000))


@router.get("/adaptations/counts")
def adaptation_counts(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return cards.counts(db)


class LinkIn(BaseModel):
    work_id: str
    drama_id: str
    evidence_url: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=2000)
    adaptation_type: str | None = Field(default=None, pattern="^(drama|short_drama|film|animation|other)$")


@router.post("/adaptations/links", status_code=201)
def create_link(body: LinkIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        link = matching.manual_link(db, _uuid(body.work_id), _uuid(body.drama_id), actor.label, body.evidence_url,
                                    body.note, body.adaptation_type)
    except LookupError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.link_manual", "adaptation_link", link.id, {})
    db.commit()
    return cards.link_out(db, link)


class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(confirm|reject|pending)$")
    note: str | None = Field(default=None, max_length=2000)


@router.post("/adaptations/links/{link_id}/review")
def review_link(link_id: str, body: ReviewIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        link = matching.review(db, _uuid(link_id), body.decision, actor.label, body.note)
    except LookupError as e:
        raise _fail(e) from e
    audit.record(db, actor, f"core.link_{body.decision}", "adaptation_link", link.id, {"note": body.note})
    db.commit()
    return cards.link_out(db, link)


@router.post("/adaptations/import-candidates/{cid}/import")
def import_candidate(cid: str, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        d = bridge.import_drama(db, _uuid(cid), by=actor.label)
    except (LookupError, FactoryError) as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.drama_import", "drama", d.id, {"candidate_id": cid})
    db.commit()
    return cards.drama_brief(d)


@router.post("/adaptations/import-candidates/{cid}/reject")
def reject_import_candidate(cid: str, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    try:
        c = bridge.reject_candidate(db, _uuid(cid), actor.label)
    except LookupError as e:
        raise _fail(e) from e
    audit.record(db, actor, "core.drama_candidate_rejected", "drama_import_candidate", c.id, {})
    db.commit()
    return cards.import_candidate_out(c)


class BulkIn(BaseModel):
    scope: str = Field(default="all", pattern="^(all|works|dramas)$")
    use_sources: bool = True


@router.post("/adaptations/bulk-match", status_code=202)
def bulk_match(body: BulkIn, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Match the whole existing Factory and Drama catalogs (registry backfill + one job per entity)."""
    run = utcnow().strftime("%Y%m%d%H%M%S%f")
    job, _ = engine.enqueue(db, "core.bulk_match", {"scope": body.scope, "use_sources": body.use_sources, "run": run},
                            idempotency_key=f"core.bulk_match:{run}", priority=150, created_by=actor.label)
    audit.record(db, actor, "core.bulk_match", "job", job.id, body.model_dump())
    db.commit()
    engine.dispatch(job)
    return {"job_id": str(job.id), "run": run}


@router.post("/adaptations/jobs/{job_id}/retry")
def retry_job(job_id: str, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    job = db.get(Job, _uuid(job_id))
    if job is None or not job.job_type.startswith("core."):
        raise HTTPException(404, "job not found")
    engine.restart(db, job)
    audit.record(db, actor, "core.job_retry", "job", job.id, {})
    db.commit()
    engine.dispatch(job)
    return {"job_id": str(job.id), "status": job.status}


@router.post("/adaptations/priority/recompute")
def recompute_priority(actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    n = lifecycle.recompute_all(db)
    db.commit()
    return {"works": n}


@router.get("/adaptations/settings")
def get_settings_(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"settings": {k: settings_store.get(db, k) for k in SETTINGS_KEYS},
            "adapters": [a.info(db) for a in src.ADAPTERS.values() if a.name not in ("manual",)],
            "priority_weights_default": lifecycle.DEFAULT_WEIGHTS}


@router.put("/adaptations/settings")
def put_settings(body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    unknown = set(body) - set(SETTINGS_KEYS)
    if unknown:
        raise HTTPException(400, f"unknown settings: {sorted(unknown)}")
    for k, v in body.items():
        if k == "translation_priority_weights" and (not isinstance(v, dict) or set(v) - set(lifecycle.DEFAULT_WEIGHTS)
                                                     or any(float(x) < 0 for x in v.values())):
            raise HTTPException(400, f"weights: keys {sorted(lifecycle.DEFAULT_WEIGHTS)}, values >= 0")
        if k in ("matching_auto_confirm_threshold", "matching_candidate_threshold") and not 0 < float(v) <= 1:
            raise HTTPException(400, f"{k} must be in (0, 1]")
        settings_store.set_value(db, k, v, by=actor.label)
    audit.record(db, actor, "core.settings", None, None, {"keys": sorted(body)})
    db.commit()
    return {k: settings_store.get(db, k) for k in SETTINGS_KEYS}


@router.get("/adaptations/stats")
def stats(days: int = 30, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return costs.stats(db, min(max(days, 1), 366))


# ------------------------------------------------------------------ public site blocks (no auth)

def _lang(lang: str) -> str:
    return lang if lang in ("ru", "en") else "en"


@public.get("/dramas/{drama_id}/original-novel")
def public_original_novel(drama_id: str, lang: str = "en", db: Session = Depends(get_db)):
    d = db.get(Drama, _uuid(drama_id))
    if d is None or not d.published:
        raise HTTPException(404, "not found")
    return {"block": cards.public_based_on_novel(db, d, _lang(lang))}


@public.get("/novels/{key}/adaptations")
def public_adaptations(key: str, lang: str = "en", db: Session = Depends(get_db)):
    w = cards.public_work_for_novel_page(db, key)
    if w is None:
        raise HTTPException(404, "not found")
    return {"block": cards.public_watch_adaptation(db, w, _lang(lang))}


class SubscribeIn(BaseModel):
    locale: str = Field(pattern="^(ru|en)$")
    contact: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@public.post("/novels/{key}/subscribe", status_code=202)
def public_subscribe(key: str, body: SubscribeIn, db: Session = Depends(get_db)):
    """"Coming Soon": notify me when this translation is published (stored for the site's mailer)."""
    w = cards.public_work_for_novel_page(db, key)
    if w is None:
        raise HTTPException(404, "not found")
    exists = db.scalar(select(WorkSubscription).where(WorkSubscription.work_id == w.id,
                                                      WorkSubscription.locale == body.locale,
                                                      WorkSubscription.contact == body.contact.lower()))
    if exists is None:
        db.add(WorkSubscription(work_id=w.id, locale=body.locale, contact=body.contact.lower(), created_at=utcnow()))
        db.commit()
    return {"subscribed": True}


class SignalIn(BaseModel):
    kind: str = Field(pattern="^(view|search|favorite|novel_click)$")


@public.post("/dramas/{drama_id}/signal", status_code=202)
def public_signal(drama_id: str, body: SignalIn, db: Session = Depends(get_db)):
    """Anonymous demand signal from the Drama site (aggregated per day, no personal data)."""
    d = db.get(Drama, _uuid(drama_id))
    if d is None:
        raise HTTPException(404, "not found")
    lifecycle.record_signal(db, d.id, body.kind)
    db.commit()
    return {"ok": True}
