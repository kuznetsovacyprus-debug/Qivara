"""Job handlers. Importing this module registers them with the engine."""
from datetime import datetime

from sqlalchemy import func, select

from app.core.db import SessionLocal, session_scope
from app.core.errors import FactoryError
from app.models import Job, Novel, Source, SourceAdapter
from app.models.base import utcnow
from app.services import imports, notify, reports
from app.services.jobs.engine import JobContext, handler
from app.services.sources import ingest
from app.services.sources.analyzer import test_config
from app.services.sources.fetcher import SafeFetcher


def _run_committing(fn, *args, **kw):
    """Run a DB operation and commit even when it raises a FactoryError, so error state/reports persist."""
    db = SessionLocal()
    try:
        out = fn(db, *args, **kw)
        db.commit()
        return out
    except FactoryError:
        db.commit()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@handler("novel.sync", queue="parsing", max_attempts=4)
def novel_sync(ctx: JobContext) -> dict:
    novel_id = ctx.payload["novel_id"]
    if "sync" not in ctx.checkpoint:
        summary = _run_committing(ingest.sync_novel, novel_id)
        ctx.save_checkpoint(sync=summary)
        ctx.log("toc_synced", f"{summary['chapters_listed']} chapters listed, {summary['new_chapters']} new",
                **{k: v for k, v in summary.items() if k != "numbering"})
    summary = ctx.checkpoint["sync"]
    ctx.heartbeat()
    queued = 0
    if ctx.payload.get("fetch_chapters", True):
        with session_scope() as db:
            ids = ingest.chapters_to_fetch(db, novel_id, recheck=ctx.payload.get("recheck", False))
        for cid in ids:
            ctx.enqueue_child("chapter.fetch", {"chapter_id": str(cid)}, idempotency_key=f"chapter.fetch:{cid}:{ctx.job_id}",
                              novel_id=novel_id, priority=ctx.payload.get("priority", 100))
            queued += 1
    with session_scope() as db:
        if queued == 0:
            ingest.finalize_import(db, novel_id)
        n = db.get(Novel, novel_id)
        ingest.schedule_next_check(db, n)
    return {**summary, "fetch_jobs_queued": queued}


@handler("chapter.fetch", queue="parsing", max_attempts=5)
def chapter_fetch(ctx: JobContext) -> dict:
    res = _run_committing(ingest.fetch_chapter, ctx.payload["chapter_id"])
    if ctx.payload.get("run_id"):
        with session_scope() as db:
            imports.refresh(db, ctx.payload["run_id"], finishing_job_id=ctx.job_id)
    with session_scope() as db:
        maybe_finalize(db, ctx.novel_id, exclude_job=ctx.job_id)
    return res


@handler("import.run", queue="parsing", max_attempts=4)
def import_run(ctx: JobContext) -> dict:
    """Import run: policy gates -> TOC sync (metadata) -> select chapters -> queue chapter.fetch children."""
    from app.models import ImportRun

    run_id = ctx.payload["run_id"]
    with session_scope() as db:
        run = db.get(ImportRun, run_id)
        if run is None or run.status in ("cancelled", "blocked_access", "blocked_rights"):
            return {"skipped": run.status if run else "missing"}
        run.status = "running" if run.status == "pending" else run.status
        novel_id = run.novel_id
        discover = None
        if run.mode == "test_10":
            from app.services import settings_store

            discover = run.chapter_limit or int(settings_store.get(db, "test_import_chapters") or 10)
        elif run.chapter_limit:
            discover = run.chapter_limit
    if "sync" not in ctx.checkpoint:
        try:
            summary = _run_committing(ingest.sync_novel, novel_id, discover_limit=discover)
        except FactoryError as e:
            with session_scope() as db:
                run = db.get(ImportRun, run_id)
                if run.status in ("running", "pending"):
                    run.error = f"{e.code}: {e}"[:2000]
                    if not e.retryable or ctx.attempt >= 4:
                        run.status, run.finished_at = "failed", utcnow()
            raise
        ctx.save_checkpoint(sync=summary)
        ctx.log("toc_synced", f"{summary['chapters_listed']} chapters listed", chapters=summary["chapters_listed"])
    ctx.heartbeat()
    with session_scope() as db:
        step = imports.run_step(db, run_id)
        priority = db.get(ImportRun, run_id).priority
    for cid in step["queued"]:
        ctx.enqueue_child("chapter.fetch", {"chapter_id": cid, "run_id": run_id},
                          idempotency_key=f"chapter.fetch:{cid}:{run_id}", novel_id=novel_id, priority=priority)
    if not step["queued"]:
        with session_scope() as db:
            ingest.finalize_import(db, novel_id)
    return {"queued": len(step["queued"]), "dry_run": step.get("dry_run", False)}


def maybe_finalize(db, novel_id, exclude_job=None) -> bool:
    if novel_id is None:
        return False
    active = db.scalar(select(func.count()).select_from(Job).where(
        Job.novel_id == novel_id, Job.job_type.in_(("chapter.fetch", "novel.sync")),
        Job.status.in_(("queued", "running", "retry_scheduled")), Job.id != exclude_job))
    if active:
        return False
    ingest.finalize_import(db, novel_id)
    return True


@handler("source.health_check", queue="parsing", max_attempts=2)
def source_health_check(ctx: JobContext) -> dict:
    """Drift check: test run with fixture tests + extraction metrics against the last good signature.
    Access restriction and transient failures are reported but never treated as selector drift.
    With `post_activation_heal_id` it confirms an automatic activation or rolls it back."""
    from app.core.errors import FetchBlocked
    from app.models import AdapterHeal
    from app.services.sources import healing, policy

    heal_id = ctx.payload.get("post_activation_heal_id")
    with session_scope() as db:
        src = db.get(Source, ctx.payload["source_id"])
        try:
            ad, cfg = ingest.active_adapter(db, src)
        except FactoryError as e:
            return {"skipped": f"{e.code}: {e}"}
        sample = ctx.payload.get("url") or db.scalar(
            select(Novel.source_url).where(Novel.source_id == src.id).order_by(Novel.created_at.desc()).limit(1))
        cfg_dict, src_id, ad_id = cfg.model_dump(), src.id, ad.id
        baseline = healing.baseline_for(db, ad)
        if heal_id:  # compare against the pre-drift signature, not the candidate's own
            h = db.get(AdapterHeal, heal_id)
            baseline = dict(h.baseline or {}) or baseline
        fetcher = SafeFetcher.for_source(src, cfg_dict)
    if not sample:
        return {"skipped": "no novel url to test"}
    t0 = datetime.now()
    try:
        rep = test_config(fetcher, cfg_dict, sample, sample_chapters=2)
    finally:
        fetcher.close()
    latency = int((datetime.now() - t0).total_seconds() * 1000)
    cls, reasons = healing.classify(rep, baseline)
    msg = "; ".join(reasons)[:2000]
    with session_scope() as db:
        src = db.get(Source, src_id)
        ad = db.get(SourceAdapter, ad_id)
        healing.record_test(db, src_id, ad_id, "post_activation" if heal_id else "health", rep, classification=cls,
                            heal_id=heal_id, by=ctx.payload.get("by") or "monitor")
        ingest.health(db, src_id, cls == "ok", "structure", url=sample, latency=latency, error=msg or None,
                      signature=rep.get("structure_signature"), failure_class=cls)
        if cls == "ok":
            ingest.mark_source_result(db, src, True)
            if heal_id:
                h = db.get(AdapterHeal, heal_id)
                if h.status == "auto_activated":
                    h.status, h.finished_at = "confirmed", utcnow()
        elif cls == "access":
            code = next((c for c in rep.get("error_codes", []) if c in healing.ACCESS_CODES
                         or c.startswith("access_restricted")), "access_restricted")
            policy.handle_fetch_error(db, src, FetchBlocked(msg or code, code=code), sample)
        elif cls == "transient":
            ingest.mark_source_result(db, src, False, msg)
        else:  # selector drift
            ingest.mark_source_result(db, src, False, msg)
            ingest.report(db, "critical", "health_check_failed", msg, source_id=src_id, adapter_id=ad_id, url=sample)
            if heal_id and ad.status == "active":
                healing.rollback(db, src, healing.SYSTEM, f"Post-activation check failed: {msg}")
            elif ad.status == "active":
                ingest.break_adapter(db, src, ad, f"Drift detected by health check: {msg}", sample)
    return {"ok": cls == "ok", "classification": cls, "errors": rep["errors"], "warnings": rep["warnings"],
            "latency_ms": latency}


@handler("adapter.heal", queue="parsing", max_attempts=3)
def adapter_heal(ctx: JobContext) -> dict:
    from app.services.sources import healing

    return healing.run_heal(ctx.payload["heal_id"])


@handler("discovery.collect", queue="parsing", max_attempts=3)
def discovery_collect(ctx: JobContext) -> dict:
    from app.services import discovery

    return discovery.collect(ctx.payload["source_id"], ctx.payload.get("list"))


@handler("story.analyze_chapter", queue="analysis", max_attempts=4)
def story_analyze_chapter(ctx: JobContext) -> dict:
    from app.services.knowledge import memory

    return memory.analyze(ctx.payload["intake_id"])


@handler("system.daily_report", queue="notifications", max_attempts=3)
def daily_report(ctx: JobContext) -> dict:
    day = datetime.fromisoformat(ctx.payload["day"])
    with session_scope() as db:
        text = reports.build_daily_report(db, day)
        notify.alert(db, "info", "report", f"Daily production report {day.date()}", text)
    return {"report": text}


@handler("system.diagnostic", queue="default", max_attempts=3)
def diagnostic(ctx: JobContext) -> dict:
    """Operator-triggered check of the job pipeline (retries, backoff, pause/cancel). Does no real work."""
    fail_times = int(ctx.payload.get("fail_times", 0))
    ctx.heartbeat()
    if ctx.attempt <= fail_times:
        raise FactoryError(f"diagnostic failure on attempt {ctx.attempt}", code="diagnostic",
                           retryable=bool(ctx.payload.get("retryable", True)))
    return {"attempts_used": ctx.attempt}


@handler("translation.translate_chapter", queue="translation", max_attempts=4)
def translation_translate_chapter(ctx: JobContext) -> dict:
    from app.services.translation import pipeline

    return pipeline.translate_chapter(ctx.payload["chapter_id"], ctx.payload["locale"], job_id=ctx.job_id,
                                      force=bool(ctx.payload.get("force")))


@handler("translation.edit_chapter", queue="translation", max_attempts=4)
def translation_edit_chapter(ctx: JobContext) -> dict:
    from app.services.translation import pipeline

    return pipeline.edit_chapter(ctx.payload["chapter_id"], ctx.payload["locale"], ctx.payload["revision_id"],
                                 job_id=ctx.job_id)


@handler("translation.engine_job", queue="translation", max_attempts=1)
def translation_engine_job(ctx: JobContext) -> dict:
    """Run or resume a Translation Engine job (checkpointed per chunk: a rerun never pays for finished chunks)."""
    from app.core.db import session_scope
    from app.models import TranslationJob
    from app.services.knowledge import glossary
    from app.services.translation.engine import jobs

    mentions = []
    with session_scope() as db:
        j = db.get(TranslationJob, ctx.payload["job_id"])
        if j is not None and j.ref_type == "chapter" and j.chapter_id:
            mentions = glossary.identity_lock(db, j.chapter_id, j.target_lang)["mentions"]
            mentions = [{**m, "entity_id": str(m["entity_id"])} for m in mentions]
    return jobs.run_job(ctx.payload["job_id"], mentions)


@handler("ai.benchmark_run", queue="translation", max_attempts=1)
def ai_benchmark_run(ctx: JobContext) -> dict:
    from app.services.ai import benchmark

    return benchmark.run(ctx.payload["run_id"])  # no automatic retry: a retry would pay again


# ---------------------------------------------------------------- Adaptation-First (Factory <-> Qivara Drama)

@handler("integration.process_inbound", queue="default", max_attempts=5)
def integration_process_inbound(ctx: JobContext) -> dict:
    from app.services.adaptation import integration

    with session_scope() as db:
        return {"result": integration.process(db, ctx.payload["event_id"])}


@handler("adaptation.process_drama", queue="analysis", max_attempts=3)
def adaptation_process_drama(ctx: JobContext) -> dict:
    from app.models import DramaAdaptation
    from app.services.adaptation import pipeline

    with session_scope() as db:
        d = db.get(DramaAdaptation, ctx.payload["drama_id"])
        if d is None:
            return {"skipped": "drama not found"}
        steps = pipeline.process_drama(db, d, ctx.payload.get("by") or "adaptation-first")
        return {"search_status": d.search_status, "match_status": d.match_status,
                "work_id": str(d.cluster_id) if d.cluster_id else None, "plan": steps.get("premiere_plan")}


@handler("adaptation.batch_step", queue="default", max_attempts=2)
def adaptation_batch_step(ctx: JobContext) -> dict:
    from app.services.adaptation import batch

    with session_scope() as db:
        return batch.step(db, ctx.payload["batch_id"])


def _slot(db, sid):
    from app.models import IllustrationSlot

    s = db.get(IllustrationSlot, sid)
    if s is None:
        raise FactoryError("illustration place not found", code="not_found")
    return s


@handler("illustration.match_slot", queue="default", max_attempts=2)
def illustration_match_slot(ctx: JobContext) -> dict:
    from app.services.illustration import matching

    with session_scope() as db:
        return matching.match_slot(db, _slot(db, ctx.payload["slot_id"]), by=ctx.payload.get("by") or "matcher")


@handler("illustration.analyze", queue="analysis", max_attempts=2)
def illustration_analyze(ctx: JobContext) -> dict:
    from app.models import MediaRef
    from app.services.illustration import analysis

    def run(db):
        ref = db.get(MediaRef, ctx.payload["media_ref_id"])
        if ref is None:
            return {"skipped": "not found"}
        return analysis.analyze(db, ref, force=bool(ctx.payload.get("force")))

    return _run_committing(run)


@handler("illustration.plan_chapter", queue="analysis", max_attempts=2)
def illustration_plan_chapter(ctx: JobContext) -> dict:
    from app.models import SourceChapter
    from app.services.illustration import planner

    def run(db):
        ch = db.get(SourceChapter, ctx.payload["chapter_id"])
        return planner.plan_chapter(db, ch, by=ctx.payload.get("by") or "planner") if ch else {"skipped": "not found"}

    return _run_committing(run)


@handler("illustration.generate", queue="analysis", max_attempts=1)
def illustration_generate(ctx: JobContext) -> dict:
    from app.services.illustration import generation

    return _run_committing(lambda db: generation.generate(db, _slot(db, ctx.payload["slot_id"]),
                                                          by=ctx.payload.get("by") or "editor",
                                                          force=bool(ctx.payload.get("force"))))


@handler("illustration.build_bible", queue="analysis", max_attempts=1)
def illustration_build_bible(ctx: JobContext) -> dict:
    from app.services.illustration import bible

    return _run_committing(lambda db: bible.build(db, ctx.payload["novel_id"], ctx.payload.get("by") or "editor"))
from app.services.drama import jobs as _drama_jobs  # noqa: E402,F401  registers drama.check_run
from app.services.qcore import jobs as _core_jobs  # noqa: E402,F401  registers core.* jobs
