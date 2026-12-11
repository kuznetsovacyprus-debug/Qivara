"""Premiere preparation and translation cost/time estimates.

For each drama with a known work: premiere date, the original, its size, whether source text is available,
rights per locale, estimated translation cost and duration, and the recommended start date. Recomputed when the
premiere date moves (every drama.upserted) and by the periodic tick. Estimates say what they are based on.
"""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AIModel,
    AITaskRoute,
    ContentCluster,
    DiscoveryCandidate,
    DramaAdaptation,
    Novel,
    PremierePlan,
    SourceChapter,
    UsageLedger,
)
from app.models.base import utcnow
from app.services import discovery, outbox, rights, settings_store
from app.services.adaptation import clusters

STATUSES = ("no_premiere_date", "aired", "original_unknown", "original_screenplay", "no_source_text",
            "blocked_rights", "ready", "late", "on_track")


def _route_price(db: Session, task: str) -> tuple[Decimal, Decimal, str] | None:
    r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == task, AITaskRoute.enabled.is_(True)))
    m = db.get(AIModel, r.primary_model_id) if r else None
    if m is None:
        return None
    return Decimal(m.input_price_per_mtok or 0), Decimal(m.output_price_per_mtok or 0), m.model_name


def chapter_cost(db: Session, locale: str, chars: int, novel_id=None) -> dict:
    """Cost of one chapter (draft + edit) in one locale. Measured average if Factory already translated
    chapters of this novel, else from the current route prices (an upper-side estimate)."""
    if novel_id:
        rows = db.execute(select(UsageLedger.chapter_id, func.sum(UsageLedger.actual_cost)).where(
            UsageLedger.novel_id == novel_id, UsageLedger.locale == locale, UsageLedger.status == "settled",
            UsageLedger.purpose == "production",
            UsageLedger.task_type.in_((f"translation_{locale}", f"edit_{locale}"))).group_by(UsageLedger.chapter_id)).all()
        vals = [float(v or 0) for _, v in rows if v is not None]
        if len(vals) >= 3:
            return {"per_chapter": round(sum(vals) / len(vals), 5), "basis": f"measured over {len(vals)} chapters"}
    src_tok = int(chars * 1.05) + 2500
    out_tok = int(chars * 1.8) + 200
    total, models = Decimal(0), []
    for task, tin in ((f"translation_{locale}", src_tok), (f"edit_{locale}", src_tok + out_tok)):
        p = _route_price(db, task)
        if p is None:
            return {"per_chapter": None, "basis": f"no AI route for {task}"}
        pin, pout, name = p
        total += (Decimal(tin) * pin + Decimal(out_tok) * pout) / Decimal(1_000_000)
        models.append(name)
    return {"per_chapter": round(float(total * Decimal("1.2")), 5),  # +20%: repair rounds, retries
            "basis": f"route prices ({', '.join(models)}), {chars} chars/chapter, +20% for repairs"}


def volume(db: Session, c: ContentCluster | None) -> dict:
    """Chapters and characters of the original: measured when imported, else the candidate's count."""
    default_chars = int(settings_store.get(db, "estimate_chars_per_chapter") or 3000)
    if c is not None and c.novel_id:
        n = db.get(Novel, c.novel_id)
        q = select(func.count(), func.coalesce(func.sum(SourceChapter.char_count), 0),
                   func.count().filter(SourceChapter.is_paid_or_locked.is_(True)),
                   func.count().filter(SourceChapter.current_revision > 0)).where(SourceChapter.novel_id == c.novel_id)
        total, chars, locked, with_text = db.execute(q).one()
        measured = db.scalar(select(func.avg(SourceChapter.char_count)).where(
            SourceChapter.novel_id == c.novel_id, SourceChapter.current_revision > 0))
        avg = int(measured) if measured else default_chars
        return {"chapters": total or None, "chapters_free": (total - locked) if total else None,
                "chapters_locked": locked or 0, "chapters_with_text": with_text,
                "avg_chars": avg, "chars_basis": "measured" if measured else "default estimate",
                "publication_status": n.publication_status if n else None}
    cand = db.get(DiscoveryCandidate, c.candidate_id) if c is not None and c.candidate_id else None
    return {"chapters": cand.chapter_count if cand else None, "chapters_free": None, "chapters_locked": None,
            "chapters_with_text": 0, "avg_chars": default_chars, "chars_basis": "default estimate",
            "publication_status": cand.publication_status if cand else None}


def rights_state(db: Session, c: ContentCluster | None) -> dict:
    out = {}
    for loc in clusters.LOCALES:
        if c is not None and c.novel_id:
            d = rights.check(db, c.novel_id, locale=loc)
            out[loc] = {"allowed": d.allowed, "basis": d.basis, "reasons": d.reasons}
        elif c is not None and c.candidate_id:
            g = discovery.rights_gate(db, db.get(DiscoveryCandidate, c.candidate_id))
            out[loc] = {"allowed": g["status"] in ("granted", "granted_by_default"), "basis": g["status"],
                        "reasons": [g["detail"]] if g["status"] not in ("granted", "granted_by_default") else []}
        else:
            out[loc] = {"allowed": False, "basis": "unknown", "reasons": ["original not identified"]}
    return out


def estimate(db: Session, c: ContentCluster | None, chapters: int | None = None) -> dict:
    """Cost and time to prepare both locales for a work (all free chapters unless `chapters` is given)."""
    vol = volume(db, c)
    n = chapters or vol["chapters_free"] or vol["chapters"]
    per_day = max(1, int(settings_store.get(db, "prep_chapters_per_day") or 30))
    out = {"chapters": n, "volume": vol, "locales": {}}
    total = 0.0
    for loc in clusters.LOCALES:
        cc = chapter_cost(db, loc, vol["avg_chars"], c.novel_id if c is not None else None)
        done = ((c.availability or {}).get(loc) or {}).get("ready_chapters", 0) if c is not None else 0
        todo = max(0, (n or 0) - done) if n else None
        cost = round(cc["per_chapter"] * todo, 2) if cc["per_chapter"] is not None and todo is not None else None
        out["locales"][loc] = {"per_chapter": cc["per_chapter"], "basis": cc["basis"], "chapters_todo": todo,
                               "cost": cost, "days": -(-todo // per_day) if todo is not None else None}
        total += cost or 0
    out["total_cost"] = round(total, 2) if n else None
    days = [x["days"] for x in out["locales"].values() if x["days"] is not None]
    out["days"] = max(days) if days else None  # locales run in parallel
    return out


def plan(db: Session, d: DramaAdaptation, today: date | None = None) -> PremierePlan:
    today = today or utcnow().date()
    c = db.get(ContentCluster, d.cluster_id) if d.cluster_id else None
    est = estimate(db, c) if c is not None and c.original_status == "identified" else None
    rs = rights_state(db, c)
    qa = int(settings_store.get(db, "prep_qa_buffer_days") or 7)
    lead = int(settings_store.get(db, "prep_publish_lead_days") or 14)
    vol = est["volume"] if est else None
    start = None
    if d.relationship == "original_screenplay":
        status = "original_screenplay"
    elif c is None or c.original_status != "identified":
        status = "original_unknown"
    elif d.premiere_date is None:
        status = "no_premiere_date"
    elif d.premiere_status == "aired" or (d.end_date and d.end_date < today):
        status = "aired"
    else:
        status = None
    if est and est["days"] is not None and d.premiere_date:
        start = d.premiere_date - timedelta(days=est["days"] + qa + lead)
    if status is None:
        av = c.availability or {}
        if all((av.get(loc) or {}).get("state") == "published_complete" for loc in clusters.LOCALES):
            status = "ready"
        elif not any(v["allowed"] for v in rs.values()):
            status = "blocked_rights"
        elif not c.novel_id or not (vol or {}).get("chapters"):
            status = "no_source_text"
        elif start and start < today:
            status = "late"
        else:
            status = "on_track"
    body = {"premiere_date": d.premiere_date.isoformat() if d.premiere_date else None,
            "premiere_status": d.premiere_status, "work_id": str(c.id) if c else None,
            "novel": {"title_zh": c.title_zh, "author_zh": c.author_zh} if c else None,
            "volume": vol, "source_text": {"novel_in_factory": bool(c and c.novel_id),
                                           "chapters_with_text": (vol or {}).get("chapters_with_text"),
                                           "chapters_locked": (vol or {}).get("chapters_locked")},
            "rights": rs, "estimate": est, "qa_buffer_days": qa, "publish_lead_days": lead,
            "recommended_start": start.isoformat() if start else None,
            "start_now": bool(start and start <= today)}
    p = db.scalar(select(PremierePlan).where(PremierePlan.drama_id == d.id))
    if p is None:
        p = PremierePlan(drama_id=d.id, history=[], plan={}, status=status, computed_at=utcnow())
        db.add(p)
    changed = (p.premiere_date != d.premiere_date or p.recommended_start != start or p.status != status)
    if changed and p.computed_at and p.plan:
        p.history = ((p.history or []) + [{"at": utcnow().isoformat(), "premiere_date": str(p.premiere_date),
                                           "recommended_start": str(p.recommended_start), "status": p.status}])[-30:]
    p.cluster_id, p.premiere_date, p.status, p.recommended_start = c.id if c else None, d.premiere_date, status, start
    p.plan, p.computed_at = body, utcnow()
    db.flush()
    if changed:
        outbox.emit(db, "premiere.plan.updated", "premiere_plan", p.id,
                    {"drama_id": d.external_ref, "factory_drama_id": str(d.id), "work_id": body["work_id"],
                     "premiere_date": body["premiere_date"], "status": status,
                     "recommended_start": body["recommended_start"]})
    return p
