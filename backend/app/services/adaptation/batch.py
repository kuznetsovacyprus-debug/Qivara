"""Bulk actions over the drama/work catalog (the admin's Drama-Novel Pipeline buttons).

Each batch processes a few items per job step and re-queues itself, so it can be paused, resumed or cancelled
at any point. Paid steps (AI source suggestions, translations) need max_cost; the batch stops with
stopped_budget before an item that could cross it. AI budgets (day/month) still apply to every call.
Per-item results are kept in `items` (cache): a resumed batch never repeats a finished item.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, NotFound, ValidationFailed
from app.models import (
    BatchOperation,
    ChapterTranslation,
    Collection,
    CollectionItem,
    ContentCluster,
    DiscoveryCandidate,
    DramaAdaptation,
    Job,
    SourceChapter,
)
from app.models.adaptation import BATCH_KINDS
from app.models.base import utcnow
from app.services import discovery, settings_store
from app.services.adaptation import clusters, premiere, priority, source_search
from app.services.adaptation import pipeline as ap

PAID = {"find_originals", "start_translations"}
DRAMA_KINDS = {"find_originals", "match_existing", "refresh_links"}


def _targets(db: Session, kind: str, scope: dict) -> list[str]:
    col = None
    if scope.get("collection"):
        col = db.scalar(select(Collection).where(Collection.slug == scope["collection"]))
        if col is None:
            raise NotFound("collection not found")
    if scope.get("ids"):
        return [str(x) for x in scope["ids"]]
    cluster_ids = None
    if col is not None:
        cluster_ids = set(db.scalars(select(CollectionItem.cluster_id).where(CollectionItem.collection_id == col.id)).all())
    if kind in DRAMA_KINDS:
        q = select(DramaAdaptation).order_by(DramaAdaptation.premiere_date.nulls_last(), DramaAdaptation.created_at)
        rows = db.scalars(q).all()
        if cluster_ids is not None:
            rows = [d for d in rows if d.cluster_id in cluster_ids]
        if kind == "find_originals":
            rows = [d for d in rows if d.search_status not in ("found", "original_screenplay")
                    or d.match_status in ("unverified", "disputed")]
        return [str(d.id) for d in rows]
    rows = db.scalars(select(ContentCluster).order_by(ContentCluster.priority_effective.desc().nulls_last())).all()
    if cluster_ids is not None:
        rows = [c for c in rows if c.id in cluster_ids]
    return [str(c.id) for c in rows]


def create(db: Session, kind: str, by: str, scope: dict | None = None, max_cost: float | None = None) -> BatchOperation:
    if kind not in BATCH_KINDS:
        raise ValidationFailed(f"kind must be one of {', '.join(BATCH_KINDS)}", code="invalid_kind")
    scope = scope or {}
    if kind in PAID and (max_cost is None or max_cost <= 0):
        raise ValidationFailed("this action can make paid AI calls: set max_cost (USD)", code="max_cost_required")
    if kind == "retry_failed":
        targets = []
        for b in db.scalars(select(BatchOperation).where(BatchOperation.kind != "retry_failed")).all():
            targets += [f"{b.id}:{k}" for k, v in (b.items or {}).items() if v.get("status") == "failed"]
        targets += [f"job:{j.id}" for j in db.scalars(select(Job).where(
            Job.status.in_(("failed", "dead_letter")), Job.job_type.like("adaptation.%"))).all()]
    else:
        targets = _targets(db, kind, scope)
    b = BatchOperation(kind=kind, status="queued", scope=scope, targets=targets, cursor=0, items={},
                       max_cost=max_cost, spent=0.0, created_by=by)
    db.add(b)
    db.flush()
    _enqueue(db, b)
    return b


def _enqueue(db: Session, b: BatchOperation) -> None:
    from app.services.jobs import engine

    engine.enqueue(db, "adaptation.batch_step", {"batch_id": str(b.id)},
                   idempotency_key=f"batch:{b.id}:{b.cursor}:{utcnow().timestamp()}", priority=90,
                   created_by=b.created_by)


def control(db: Session, b: BatchOperation, action: str, max_cost: float | None = None) -> BatchOperation:
    if action == "pause" and b.status in ("queued", "running"):
        b.status = "paused"
    elif action == "resume" and b.status in ("paused", "stopped_budget"):
        if max_cost is not None:
            b.max_cost = max_cost
        b.status = "queued"
        _enqueue(db, b)
    elif action == "cancel" and b.status not in ("completed", "cancelled"):
        b.status, b.finished_at = "cancelled", utcnow()
    else:
        raise ValidationFailed(f"cannot {action} a batch that is {b.status}", code="invalid_state")
    return b


def step(db: Session, batch_id) -> dict:
    b = db.get(BatchOperation, batch_id)
    if b is None or b.status not in ("queued", "running"):
        return {"skipped": b.status if b else "missing"}
    b.status = "running"
    n = int(settings_store.get(db, "batch_items_per_step") or 5)
    done = 0
    while b.cursor < len(b.targets) and done < n:
        tid = b.targets[b.cursor]
        if (b.items or {}).get(tid, {}).get("status") in ("done", "skipped"):
            b.cursor += 1
            continue
        if b.kind in PAID:
            reserve = _reserve(db, b)
            if b.spent + reserve > (b.max_cost or 0):
                b.status = "stopped_budget"
                b.error = f"next item could exceed max_cost ({b.spent:.4f} + {reserve:.4f} > {b.max_cost})"
                return {"status": b.status}
        try:
            res, cost = ACTIONS[b.kind](db, b, tid)
            item = {"status": res.pop("_status", "done"), "result": res, "cost": cost}
        except FactoryError as e:
            item, cost = {"status": "failed", "error": f"{e.code}: {str(e)[:300]}"}, 0.0
        b.items = {**(b.items or {}), tid: {**item, "at": utcnow().isoformat()}}
        b.spent = round(b.spent + cost, 6)
        b.cursor += 1
        done += 1
        db.flush()
    if b.cursor >= len(b.targets):
        b.status, b.finished_at = "completed", utcnow()
    else:
        _enqueue(db, b)
    return {"status": b.status, "cursor": b.cursor, "total": len(b.targets)}


def _reserve(db: Session, b: BatchOperation) -> float:
    if b.kind == "find_originals":
        return float(settings_store.get(db, "source_search_ai_max_cost_per_drama") or 0.01) \
            if settings_store.get(db, "source_search_ai_enabled") else 0.0
    return 0.0  # start_translations checks its own estimate per work


# ---------------------------------------------------------------- actions: (result, cost)

def _drama(db, tid) -> DramaAdaptation:
    d = db.get(DramaAdaptation, tid)
    if d is None:
        raise NotFound("drama not found")
    return d


def _cluster(db, tid) -> ContentCluster:
    c = db.get(ContentCluster, tid)
    if c is None:
        raise NotFound("work not found")
    return c


def a_find(db, b, tid):
    d = _drama(db, tid)
    if d.search_status in ("found", "original_screenplay") and d.match_status not in ("unverified", "disputed"):
        return {"_status": "skipped", "search_status": d.search_status}, 0.0
    if d.search_status == "found":
        d.search_status = "pending"
    steps = ap.process_drama(db, d, f"batch:{b.id}")
    s = steps.get("search") or {}
    cost = float(((s.get("results") or {}).get("ai_suggestion") or {}).get("cost") or 0)
    return {"search_status": d.search_status, "match_status": d.match_status,
            "novel": d.source_novel_title_zh, "applied": s.get("applied")}, cost


def a_match(db, b, tid):
    d = _drama(db, tid)
    r = source_search.run(db, d, f"batch:{b.id}", only=("drama_claim", "library"))
    ap.process_drama(db, d, f"batch:{b.id}", search=False)
    return {"search_status": d.search_status, "match_status": d.match_status, "applied": r["applied"]}, 0.0


def a_add_missing(db, b, tid):
    c = _cluster(db, tid)
    if c.novel_id:
        return {"_status": "skipped", "reason": "already in Factory"}, 0.0
    if not c.candidate_id:
        return {"_status": "skipped", "reason": "original not identified yet"}, 0.0
    cand = db.get(DiscoveryCandidate, c.candidate_id)
    if not cand.source_url:
        return {"_status": "skipped", "reason": "no source page known for the original"}, 0.0
    discovery.review(db, cand.id, "approve", f"batch:{b.id}", note="Adaptation-First: add missing novel")
    if cand.novel_id:
        from app.models import Novel
        from app.services import imports

        clusters.ensure(db, candidate=cand, novel=db.get(Novel, cand.novel_id))
        run, _ = imports.create_run(db, novel_id=cand.novel_id, mode="metadata_only", requested_by=f"batch:{b.id}")
        return {"novel_id": str(cand.novel_id), "metadata_import": run.status}, 0.0
    return {"_status": "failed", "reason": cand.review_note}, 0.0


def a_costs(db, b, tid):
    c = _cluster(db, tid)
    est = premiere.estimate(db, c)
    if c.candidate_id:
        cand = db.get(DiscoveryCandidate, c.candidate_id)
        cand.estimated_cost = {"amount": est["total_cost"], "currency": "USD",
                               "basis": "; ".join(f"{k}: {v['basis']}" for k, v in est["locales"].items()),
                               "computed_at": utcnow().isoformat()}
    c.priority_breakdown = {**(c.priority_breakdown or {}), "_estimate": est}
    return {"total_cost": est["total_cost"], "days": est["days"], "chapters": est["chapters"]}, 0.0


def a_start(db, b, tid):
    """Queue translations the owner approved for this work (per locale, up to max_chapters), within rights,
    within the batch cap (estimated) and the AI budgets (actual)."""
    from app.core.config import get_settings
    from app.services.translation import pipeline as tp

    c = _cluster(db, tid)
    appr = c.translation_approval or {}
    if not appr:
        return {"_status": "skipped", "reason": "no owner approval for this work"}, 0.0
    if not c.novel_id:
        return {"_status": "skipped", "reason": "novel not in Factory yet"}, 0.0
    if not get_settings().ai_live_calls_enabled:
        return {"_status": "failed", "reason": "live AI calls are disabled"}, 0.0
    rights = premiere.rights_state(db, c)
    est_total, out = 0.0, {}
    for loc, a in appr.items():
        if not rights.get(loc, {}).get("allowed"):
            out[loc] = {"queued": 0, "reason": "rights: " + "; ".join(rights.get(loc, {}).get("reasons") or [])}
            continue
        vol = premiere.volume(db, c)
        per = premiere.chapter_cost(db, loc, vol["avg_chars"], c.novel_id)["per_chapter"] or 0
        limit = int(a.get("max_chapters") or 0)
        already = db.scalars(select(ChapterTranslation.chapter_id).where(
            ChapterTranslation.novel_id == c.novel_id, ChapterTranslation.locale == loc,
            ChapterTranslation.status.in_(("translating", "editing", "qa", "approved", "exported")))).all()
        q = 0
        for ch in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == c.novel_id,
                                                         SourceChapter.current_revision > 0)
                             .order_by(SourceChapter.sequence)).all():
            if q + len(already) >= limit:
                break
            if ch.id in set(already):
                continue
            if b.spent + est_total + per > (b.max_cost or 0):
                out[loc] = {"queued": q, "reason": "batch max_cost reached"}
                break
            ct = tp.refresh(db, ch, loc)
            if ct.status != "analyzed":
                continue  # gates (analysis, names, rights) not passed yet; the scheduler picks it up later
            _, created = tp.enqueue_chapter(db, ch, loc, f"batch:{b.id}")
            if created:
                q += 1
                est_total += per
        out.setdefault(loc, {"queued": q})
    # the real spend lands in the AI ledger; the batch counts the estimate so later items respect the cap
    return {"locales": out, "estimated_cost": round(est_total, 4)}, est_total


def a_retry(db, b, tid):
    from app.services.jobs import engine

    if tid.startswith("job:"):
        j = db.get(Job, tid[4:])
        if j is None:
            raise NotFound("job not found")
        engine.restart(db, j)
        return {"restarted_job": str(j.id)}, 0.0
    bid, item = tid.split(":", 1)
    src = db.get(BatchOperation, bid)
    if src is None:
        raise NotFound("batch not found")
    res, cost = ACTIONS[src.kind](db, src, item)
    src.items = {**src.items, item: {"status": res.pop("_status", "done"), "result": res, "cost": cost,
                                     "at": utcnow().isoformat(), "retried_by": str(b.id)}}
    return {"retried": item, "kind": src.kind}, cost


def a_refresh(db, b, tid):
    d = _drama(db, tid)
    ap.process_drama(db, d, f"batch:{b.id}", search=False)
    if d.cluster_id:
        c = db.get(ContentCluster, d.cluster_id)
        priority.compute(db, c)
        from app.services import outbox

        outbox.emit(db, "work.upserted", "content_cluster", c.id, {**clusters.public(db, c), "reason": "refresh"})
        outbox.emit(db, "work.link.updated", "drama_adaptation", d.id, ap.link_payload(db, d, c))
    return {"match_status": d.match_status, "work_id": str(d.cluster_id) if d.cluster_id else None}, 0.0


ACTIONS = {"find_originals": a_find, "match_existing": a_match, "add_missing": a_add_missing,
           "calculate_costs": a_costs, "start_translations": a_start, "retry_failed": a_retry,
           "refresh_links": a_refresh}


def pull_from_drama(db: Session, by: str) -> dict:
    """Pull the Drama catalog (all pages) through the integration client and upsert the references."""
    from app.services.adaptation import handlers, integration

    client = integration.DramaClient.from_settings()
    if client is None:
        return {"pulled": 0, "note": "Drama integration is not configured"}
    cursor, n = None, 0
    while True:
        page = client.list_dramas(cursor=cursor)
        for item in page.get("items") or []:
            handlers.drama_upserted(db, item)
            n += 1
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return {"pulled": n}


def out(b: BatchOperation) -> dict:
    counts: dict = {}
    for v in (b.items or {}).values():
        counts[v.get("status")] = counts.get(v.get("status"), 0) + 1
    return {"id": str(b.id), "kind": b.kind, "status": b.status, "total": len(b.targets or []), "cursor": b.cursor,
            "counts": counts, "max_cost": b.max_cost, "spent": b.spent, "scope": b.scope, "error": b.error,
            "created_by": b.created_by, "created_at": b.created_at.isoformat() if b.created_at else None,
            "finished_at": b.finished_at.isoformat() if b.finished_at else None}
