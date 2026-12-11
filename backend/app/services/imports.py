"""Import runs (Source Intelligence spec §3): metadata only, test 10 chapters, all authorized chapters, monitoring.

A run is created with an estimate (chapter count, characters, downstream AI cost at configured prices: no AI
call is made). Policy and rights gates are checked before any network request. A dry run syncs metadata/TOC
only (metadata permission) and stops after the estimate. Pause/resume/cancel apply to the run and its queued
chapter fetches; priority is passed to every job.
"""
import statistics
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, FactoryError, NotFound, ValidationFailed
from app.models import AIModel, AITaskRoute, ImportRun, Job, Novel, Source, SourceChapter
from app.models.base import utcnow
from app.models.intake import IMPORT_MODES
from app.services import settings_store
from app.services.ai.pricing import cost
from app.services.jobs import engine
from app.services.sources import policy

ACTIVE = ("pending", "running", "paused")
COST_TASKS = {  # downstream work per chapter: (task, output tokens per input token)
    "analysis": 0.2,
    "translation_ru": 1.6,
    "translation_en": 1.4,
}


def _avg_chars(db: Session, novel_id) -> tuple[int, str]:
    lens = [r[0] for r in db.execute(select(SourceChapter.char_count).where(
        SourceChapter.novel_id == novel_id, SourceChapter.char_count > 0)).all()]
    if lens:
        return int(statistics.median(lens)), f"median of {len(lens)} imported chapter(s)"
    return int(settings_store.get(db, "estimate_chars_per_chapter") or 3000), "default setting"


def select_chapters(db: Session, run: ImportRun) -> tuple[list[uuid.UUID], dict]:
    """Chapters this run should fetch, in reading order."""
    if run.mode == "metadata_only":
        return [], {}
    q = select(SourceChapter).where(SourceChapter.novel_id == run.novel_id,
                                    SourceChapter.status != "removed_at_source").order_by(SourceChapter.sequence)
    chs = list(db.scalars(q).all())
    info: dict = {}
    if run.mode == "test_10":
        n = run.chapter_limit or int(settings_store.get(db, "test_import_chapters") or 10)
        first = chs[:n]
        locked = [c.sequence for c in first if c.is_paid_or_locked]
        if locked:
            info["locked_in_range"] = locked  # never fetched; the range is not fully consecutive
        return [c.id for c in first if not c.is_paid_or_locked], info
    if run.mode == "monitoring":
        picked = [c for c in chs if not c.is_paid_or_locked and c.status in ("pending", "error")]
    else:  # all authorized chapters not yet imported (re-runs fetch again only failed ones)
        picked = [c for c in chs if not c.is_paid_or_locked and c.status in ("pending", "error", "incomplete")]
    if run.chapter_limit:
        picked = picked[:run.chapter_limit]
    info["locked_total"] = sum(1 for c in chs if c.is_paid_or_locked)
    return [c.id for c in picked], info


def estimate(db: Session, run: ImportRun, chapter_ids: list | None = None) -> dict:
    novel = db.get(Novel, run.novel_id)
    ids, info = (chapter_ids, {}) if chapter_ids is not None else select_chapters(db, run)
    listed = novel.chapter_count or 0
    avg, basis = _avg_chars(db, run.novel_id)
    n = len(ids)
    chars = n * avg
    tokens = int(chars * 1.0)  # CJK ≈ 1 token per character (see ai.pricing.estimate_tokens)
    per_task, total, priced = {}, Decimal(0), True
    for task, ratio in COST_TASKS.items():
        route = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == task))
        model = db.get(AIModel, route.primary_model_id) if route else None
        if model is None:
            per_task[task] = {"model": None, "cost": None}
            priced = False
            continue
        c = cost(tokens, int(tokens * ratio), model.input_price_per_mtok, model.output_price_per_mtok)
        per_task[task] = {"model": model.model_name, "currency": model.currency, "cost": str(c)}
        total += c
    return {
        "chapters_listed": listed, "chapters_to_fetch": n, "toc_known": listed > 0,
        "avg_chars_per_chapter": avg, "chars_basis": basis, "est_chars": chars, "est_tokens": tokens,
        "downstream_cost": {"tasks": per_task, "total": str(total) if priced else None,
                            "note": "estimate at configured prices; no AI call is made by an import"},
        **info,
    }


def create_run(db: Session, *, novel_id, mode: str, requested_by: str, dry_run: bool = False, priority: int = 100,
               chapter_limit: int | None = None, idempotency_key: str | None = None) -> tuple[ImportRun, bool]:
    if mode not in IMPORT_MODES:
        raise ValidationFailed(f"mode must be one of {', '.join(IMPORT_MODES)}")
    if chapter_limit is not None and chapter_limit < 1:
        raise ValidationFailed("chapter_limit must be positive")
    if not 0 <= priority <= 1000:
        raise ValidationFailed("priority must be between 0 and 1000")
    if idempotency_key:
        existing = db.scalar(select(ImportRun).where(ImportRun.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    novel = db.get(Novel, novel_id)
    if novel is None:
        raise NotFound("Novel not found")
    if novel.source_id is None:
        raise ValidationFailed("This novel was imported from a file; upload a new file instead", code="file_novel")
    busy = db.scalar(select(ImportRun.id).where(ImportRun.novel_id == novel.id, ImportRun.status.in_(ACTIVE),
                                                ImportRun.dry_run.is_(False)).limit(1))
    if busy and not dry_run:
        raise Conflict("Another import for this novel is still active", code="import_active")
    source = db.get(Source, novel.source_id)
    run = ImportRun(id=uuid.uuid4(), novel_id=novel.id, source_id=source.id, mode=mode, dry_run=dry_run,
                    priority=priority, chapter_limit=chapter_limit, requested_by=requested_by,
                    idempotency_key=idempotency_key, status="pending", counts={}, selected_chapter_ids=[])
    db.add(run)
    db.flush()
    # gates before any request: metadata always; text for modes that fetch chapters
    md = policy.metadata_decision(source, novel.source_url)
    gate = {"metadata": md.as_dict()}
    if mode != "metadata_only":
        gate["text"] = policy.text_decision(db, source, novel).as_dict()
    run.estimate = {**estimate(db, run), "gates": gate}
    blocked = not md.allowed or (mode != "metadata_only" and not dry_run and not gate["text"]["allowed"])
    if blocked:
        failing = gate["text"] if md.allowed else gate["metadata"]
        run.status = "blocked_rights" if (failing.get("code") or "").startswith("rights_") else "blocked_access"
        run.error = "; ".join(failing["reasons"])
        run.finished_at = utcnow()
        return run, True
    job, _ = engine.enqueue(db, "import.run", {"run_id": str(run.id)}, idempotency_key=f"import.run:{run.id}",
                            novel_id=novel.id, priority=priority, created_by=requested_by)
    run.job_id = job.id
    return run, True


def run_step(db: Session, run_id) -> dict:
    """Body of the import.run job after the TOC sync: choose chapters and queue fetches."""
    run = db.get(ImportRun, run_id)
    ids, info = select_chapters(db, run)
    run.estimate = {**estimate(db, run, ids), **info, "gates": (run.estimate or {}).get("gates")}
    run.selected_chapter_ids = [str(i) for i in ids]
    if run.dry_run:
        run.status, run.finished_at = "dry_run_done", utcnow()
        return {"queued": [], "dry_run": True}
    if run.mode == "metadata_only" or not ids:
        run.status, run.finished_at = "completed", utcnow()
        run.counts = {**(run.counts or {}), "selected": len(ids)}
        return {"queued": []}
    novel = db.get(Novel, run.novel_id)
    policy.ensure_text_allowed(db, db.get(Source, run.source_id), novel)  # rights may have changed meanwhile
    run.status = "running"
    return {"queued": [str(i) for i in ids]}


def refresh(db: Session, run_id, finishing_job_id=None) -> ImportRun | None:
    """Recompute counters from the child jobs; finish the run when nothing is active.

    `finishing_job_id`: a child that has succeeded but whose row the engine has not finalised yet.
    """
    run = db.get(ImportRun, run_id)
    if run is None or run.job_id is None:
        return run
    rows = dict(db.execute(select(Job.status, func.count()).where(Job.parent_job_id == run.job_id,
                                                                 Job.job_type == "chapter.fetch",
                                                                 Job.id != finishing_job_id)
                           .group_by(Job.status)).all())
    if finishing_job_id is not None:
        rows["succeeded"] = rows.get("succeeded", 0) + 1
    chapter_ids = [uuid.UUID(x) for x in run.selected_chapter_ids or []]
    results = {}
    if chapter_ids:
        results = dict(db.execute(select(SourceChapter.status, func.count()).where(
            SourceChapter.id.in_(chapter_ids)).group_by(SourceChapter.status)).all())
    run.counts = {"selected": len(chapter_ids), "jobs": rows, "chapters": results}
    active = sum(rows.get(s, 0) for s in ("queued", "running", "retry_scheduled", "paused"))
    parent = db.get(Job, run.job_id)
    parent_done = parent is None or parent.status in ("succeeded", "failed", "dead_letter", "cancelled")
    if run.status == "running" and active == 0 and parent_done:
        failed = rows.get("dead_letter", 0) + rows.get("failed", 0)
        run.status = "completed" if failed == 0 else "failed"
        if failed:
            run.error = f"{failed} chapter fetch(es) failed; see Jobs and Parser reports"
        run.finished_at = utcnow()
    return run


def refresh_active(db: Session) -> int:
    """Periodic: settle runs whose last child failed (or finished outside a handler)."""
    n = 0
    for run in db.scalars(select(ImportRun).where(ImportRun.status == "running")).all():
        before = run.status
        refresh(db, run.id)
        n += run.status != before
    return n


def _children(db: Session, run: ImportRun) -> list[Job]:
    if run.job_id is None:
        return []
    return list(db.scalars(select(Job).where((Job.parent_job_id == run.job_id) | (Job.id == run.job_id))).all())


def pause(db: Session, run: ImportRun) -> int:
    if run.status not in ("pending", "running"):
        raise FactoryError(f"Cannot pause an import in status {run.status}", code="invalid_state")
    n = 0
    for j in _children(db, run):
        if j.status in ("queued", "retry_scheduled", "running"):
            engine.pause(db, j)
            n += 1
    run.status = "paused"
    return n


def resume(db: Session, run: ImportRun) -> list[Job]:
    if run.status != "paused":
        raise FactoryError(f"Cannot resume an import in status {run.status}", code="invalid_state")
    source = db.get(Source, run.source_id) if run.source_id else None
    if source is not None and run.mode != "metadata_only":
        policy.ensure_text_allowed(db, source, db.get(Novel, run.novel_id))
    resumed = []
    for j in _children(db, run):
        if j.status == "paused":
            engine.resume(db, j)
            resumed.append(j)
        elif j.status == "running" and j.control_request == "pause":
            j.control_request = None  # pause not yet honoured: just withdraw it
    run.status = "running" if run.selected_chapter_ids else "pending"
    return resumed


def cancel(db: Session, run: ImportRun) -> int:
    if run.status not in ACTIVE:
        raise FactoryError(f"Cannot cancel an import in status {run.status}", code="invalid_state")
    n = 0
    for j in _children(db, run):
        if j.status in ("queued", "retry_scheduled", "paused", "running"):
            engine.cancel(db, j)
            n += 1
    run.status, run.finished_at = "cancelled", utcnow()
    return n


def run_out(r: ImportRun, db: Session | None = None) -> dict:
    d = {"id": str(r.id), "novel_id": str(r.novel_id), "source_id": str(r.source_id) if r.source_id else None,
         "mode": r.mode, "status": r.status, "dry_run": r.dry_run, "priority": r.priority,
         "chapter_limit": r.chapter_limit, "requested_by": r.requested_by, "estimate": r.estimate,
         "counts": r.counts, "selected_chapters": len(r.selected_chapter_ids or []),
         "job_id": str(r.job_id) if r.job_id else None, "error": r.error, "created_at": r.created_at.isoformat(),
         "finished_at": r.finished_at.isoformat() if r.finished_at else None}
    if db is not None:
        n = db.get(Novel, r.novel_id)
        d["novel_title"] = n.title_zh if n else None
    return d


MAX_BULK_ROWS = 500


def bulk_from_csv(db: Session, text: str, *, requested_by: str, default_mode: str = "metadata_only",
                  dry_run: bool = False) -> list[dict]:
    """CSV columns: url (required), mode, priority, chapter_limit. One result per row; a failing row does not
    stop the others. Rows are idempotent by (url, mode) within the same upload content."""
    import csv
    import hashlib
    import io

    from app.services.sources import ingest

    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if not reader.fieldnames or "url" not in [f.strip().lower() for f in reader.fieldnames]:
        raise ValidationFailed("CSV needs a header row with a 'url' column")
    rows = list(reader)
    if len(rows) > MAX_BULK_ROWS:
        raise ValidationFailed(f"At most {MAX_BULK_ROWS} rows per upload")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    out = []
    for i, raw in enumerate(rows, start=2):  # line numbers as shown in a spreadsheet
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        url = row.get("url", "")
        res: dict = {"line": i, "url": url, "ok": False}
        try:
            with db.begin_nested():
                if not url.startswith(("https://", "http://")):
                    raise ValidationFailed("url must start with https://")
                mode = row.get("mode") or default_mode
                prio = int(row["priority"]) if row.get("priority") else 100
                limit = int(row["chapter_limit"]) if row.get("chapter_limit") else None
                novel, created = ingest.add_novel(db, url, requested_by, monitoring=mode == "monitoring")
                run, _ = create_run(db, novel_id=novel.id, mode=mode, requested_by=requested_by, dry_run=dry_run,
                                    priority=prio, chapter_limit=limit,
                                    idempotency_key=f"bulk:{digest}:{i}")
                res.update(ok=run.status not in ("blocked_access", "blocked_rights"), novel_id=str(novel.id),
                           novel_created=created, run_id=str(run.id), status=run.status, error=run.error)
        except (FactoryError, ValueError) as e:
            res["error"] = f"{getattr(e, 'code', 'invalid')}: {e}"
        out.append(res)
    return out


def review_chapter(db: Session, chapter_id, decision: str, reviewer: str, note: str | None = None) -> dict:
    """Manual correction of a validation result for the current revision (approve or reject)."""
    from app.services import story_intake

    if decision not in ("approve", "reject"):
        raise ValidationFailed("decision must be approve or reject")
    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise NotFound("Chapter not found")
    if ch.current_revision == 0:
        raise ValidationFailed("Chapter has no text yet")
    marks = [a for a in (ch.anomalies or []) if not a.startswith(("review_approved:", "review_rejected:"))]
    marks.append(f"review_{'approved' if decision == 'approve' else 'rejected'}:r{ch.current_revision}")
    ch.anomalies = sorted(set(marks))
    from app.services.sources.revisions import validation_state

    ch.validation_state = validation_state(ch)
    story_intake.reevaluate_novel(db, ch.novel_id)
    return {"chapter_id": str(ch.id), "validation_state": ch.validation_state, "revision": ch.current_revision,
            "reviewer": reviewer, "note": note}
