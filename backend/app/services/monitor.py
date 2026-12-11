"""Periodic tasks: novel monitoring, import finalisation, daily report, rights expiry."""
from datetime import datetime

from sqlalchemy import select

from app.models import Novel, Source
from app.models.base import utcnow
from app.services import reports, rights, settings_store
from app.services.jobs import engine


def monitor_tick(db) -> list:
    """Queue novel.sync for novels that are due. A Redis lock keeps overlapping ticks (several beat/worker
    processes, slow DB) from running at once; the idempotency key per novel+due time prevents doubles too."""
    from app.core.ratelimit import TaskLock

    with TaskLock("monitor_tick", ttl=240) as lock:
        if not lock.acquired:
            return []
        return _monitor_tick(db)


def _monitor_tick(db) -> list:
    if not settings_store.get(db, "monitoring_enabled"):
        return []
    now = utcnow()
    completed_ok = int(settings_store.get(db, "completed_novel_check_days") or 0) > 0
    status_filter = Novel.publication_status != "completed"
    if completed_ok:
        status_filter = status_filter | (Novel.publication_status == "completed")
    rows = db.execute(
        select(Novel).join(Source, Source.id == Novel.source_id)
        .where(Novel.monitoring_enabled.is_(True), status_filter,
               Source.status == "active", Source.collection_allowed.is_(True),
               (Novel.next_check_at.is_(None)) | (Novel.next_check_at <= now))
    ).scalars().all()
    queued = []
    for n in rows:
        slot = (n.next_check_at or now).strftime("%Y%m%d%H%M")
        job, created = engine.enqueue(db, "novel.sync", {"novel_id": str(n.id), "fetch_chapters": True},
                                      idempotency_key=f"novel.sync:{n.id}:monitor:{slot}", novel_id=n.id,
                                      priority=150, created_by="monitor")
        from app.services.sources.ingest import schedule_next_check

        schedule_next_check(db, n)
        if created:
            queued.append(job)
    return queued


def drift_tick(db) -> dict:
    """Periodic adapter drift checks and expiry of sanitized diagnostic samples."""
    from app.core.ratelimit import TaskLock
    from app.services.sources import healing

    with TaskLock("drift_tick", ttl=240) as lock:
        if not lock.acquired:
            return {"skipped": "locked"}
        from app.services import discovery

        return {"health_checks": healing.health_tick(db), "samples_purged": healing.purge_samples(db),
                "discovery_runs": discovery.discovery_tick(db), "premiere_alerts": discovery.premiere_alerts(db),
                "story_analysis": _story_tick(db), "translation": _translation_tick(db),
                "adaptation": _adaptation_tick(db), "illustration": _illustration_tick(db),
                "edition": _edition_tick(db)}


def _adaptation_tick(db) -> dict:
    from app.services.adaptation import pipeline

    return pipeline.tick(db)


def _illustration_tick(db) -> dict:
    from app.services.illustration import pipeline

    return pipeline.tick(db)


def _edition_tick(db) -> dict:
    from app.services.edition import manifest

    return manifest.tick(db)


def _story_tick(db) -> int:
    from app.services.knowledge import memory

    return memory.analysis_tick(db)


def _translation_tick(db) -> int:
    from app.services.translation import pipeline

    return pipeline.translation_tick(db)


def finalize_stuck_imports(db) -> int:
    from app.services.jobs.handlers import maybe_finalize

    n = 0
    for novel in db.scalars(select(Novel).where(Novel.import_status == "importing")).all():
        if maybe_finalize(db, novel.id):
            n += 1
    return n


def daily_report_tick(db, now: datetime | None = None):
    tz = reports.report_tz(db)
    local = (now or utcnow()).astimezone(tz)
    if local.hour < reports.report_hour(db):
        return None
    day = local.date().isoformat()
    job, created = engine.enqueue(db, "system.daily_report", {"day": day}, idempotency_key=f"daily_report:{day}",
                                  created_by="scheduler")
    return job if created else None


def rights_tick(db) -> int:
    return rights.expire_due(db)
