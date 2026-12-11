"""Qivara Core background jobs (registered by app.services.jobs.handlers).

Each handler opens its own session and commits; failures retry with the engine's backoff and dead-letter with an
alert. A failing Drama-side job never blocks Factory jobs (separate rows, separate retries) and vice versa.
"""
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import DiscoveryCandidate, Drama, DramaAdaptation, Novel, Work
from app.services.jobs.engine import JobContext, handler


def _run(fn, *args, **kw):
    db = SessionLocal()
    try:
        out = fn(db, *args, **kw)
        db.commit()
        return out
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@handler("core.match_drama", queue="default", max_attempts=6)
def match_drama(ctx: JobContext) -> dict:
    from app.services.qcore import matching

    return _run(lambda db: matching.match_drama(db, ctx.payload["drama_id"], hops=int(ctx.payload.get("hops") or 0),
                                                use_sources=ctx.payload.get("use_sources", True), job_id=ctx.job_id))


@handler("core.match_work", queue="default", max_attempts=6)
def match_work(ctx: JobContext) -> dict:
    from app.services.qcore import matching

    return _run(lambda db: matching.match_work(db, ctx.payload["work_id"], hops=int(ctx.payload.get("hops") or 0),
                                               use_sources=ctx.payload.get("use_sources", True), job_id=ctx.job_id))


@handler("core.sync_factory_object", queue="default", max_attempts=4)
def sync_factory_object(ctx: JobContext) -> dict:
    """A novel or discovery candidate appeared in Factory: register the work, then look for adaptations."""
    from app.services.qcore import events, lifecycle, registry

    def go(db):
        hops = int(ctx.payload.get("hops") or 0)
        w = None
        if ctx.payload.get("novel_id"):
            n = db.get(Novel, ctx.payload["novel_id"])
            w = registry.ensure_work_for_novel(db, n, hops=hops) if n else None
            if w is not None:
                lifecycle.sync_work(db, w, hops=hops)
        elif ctx.payload.get("candidate_id"):
            c = db.get(DiscoveryCandidate, ctx.payload["candidate_id"])
            w = registry.ensure_work_for_candidate(db, c, hops=hops) if c else None
        if w is None:
            return {"status": "skipped"}
        key = events.fingerprint(sorted(registry.title_keys_of(db, "work", w.id)), str(w.author_id),
                                 registry.external_ids_of(db, "work", w.id))
        from app.services.jobs import engine

        engine.enqueue(db, "core.match_work", {"work_id": str(w.id), "hops": hops},
                       idempotency_key=f"core.match_work:{w.id}:{key}", priority=120, created_by="core")
        return {"work_id": str(w.id)}

    return _run(go)


@handler("core.match_announcement", queue="default", max_attempts=4)
def match_announcement(ctx: JobContext) -> dict:
    """Factory drama intelligence changed (e.g. a new announcement): match its source novel's work."""
    from app.services.qcore import matching

    def go(db):
        da = db.get(DramaAdaptation, ctx.payload["drama_adaptation_id"])
        if da is None:
            return {"status": "not_found"}
        w = matching._work_for_announcement(db, da, int(ctx.payload.get("hops") or 0))
        if w is None:
            return {"status": "no_work"}
        return matching.match_work(db, w.id, hops=int(ctx.payload.get("hops") or 0), use_sources=False)

    return _run(go)


@handler("core.import_drama", queue="default", max_attempts=3)
def import_drama(ctx: JobContext) -> dict:
    from app.services.qcore import bridge

    def go(db):
        d = bridge.import_drama(db, ctx.payload["candidate_id"], by=ctx.payload.get("by") or "matching")
        return {"drama_id": str(d.id)}

    return _run(go)


@handler("core.refresh_work", queue="default", max_attempts=4)
def refresh_work(ctx: JobContext) -> dict:
    """Translation / publication changed: refresh localization statuses and the priority score. Cards and
    public blocks read the registry live, so they update with it."""
    from app.services.qcore import lifecycle

    def go(db):
        w = db.get(Work, ctx.payload["work_id"])
        if w is None:
            return {"status": "not_found"}
        loc = lifecycle.sync_work(db, w, hops=int(ctx.payload.get("hops") or 0))
        prio = lifecycle.recompute_priority(db, w)
        return {"localizations": loc, "priority": prio["score"]}

    return _run(go)


@handler("core.priority", queue="default", max_attempts=3)
def priority(ctx: JobContext) -> dict:
    from app.services.qcore import lifecycle

    def go(db):
        if ctx.payload.get("work_id"):
            w = db.get(Work, ctx.payload["work_id"])
            return {"score": lifecycle.recompute_priority(db, w)["score"] if w else None}
        return {"works": lifecycle.recompute_all(db)}

    return _run(go)


@handler("core.bulk_match", queue="default", max_attempts=2, lease_seconds=1800)
def bulk_match(ctx: JobContext) -> dict:
    """Mass matching of the existing Factory and Drama catalogs: backfill the registry, then one match job per
    entity (keyed by this run, so a re-run is a new pass and a retry of this job is not)."""
    from app.services.jobs import engine
    from app.services.qcore import registry

    run = ctx.payload.get("run") or ctx.job_id
    scope = ctx.payload.get("scope", "all")
    use_sources = ctx.payload.get("use_sources", True)

    def go(db):
        n = {"works": 0, "dramas": 0}
        for nv in db.scalars(select(Novel).where(Novel.title_zh.isnot(None))).all():
            registry.ensure_work_for_novel(db, nv)
        for c in db.scalars(select(DiscoveryCandidate)).all():
            registry.ensure_work_for_candidate(db, c)
        for d in db.scalars(select(Drama)).all():
            registry.register_drama(db, d)
        db.flush()
        if scope in ("all", "dramas"):
            for (did,) in db.execute(select(Drama.id)).all():
                engine.enqueue(db, "core.match_drama", {"drama_id": str(did), "use_sources": use_sources},
                               idempotency_key=f"core.bulk:{run}:drama:{did}", priority=160, created_by="bulk")
                n["dramas"] += 1
        if scope in ("all", "works"):
            for (wid,) in db.execute(select(Work.id).where(Work.merged_into_id.is_(None))).all():
                engine.enqueue(db, "core.match_work", {"work_id": str(wid), "use_sources": use_sources},
                               idempotency_key=f"core.bulk:{run}:work:{wid}", priority=160, created_by="bulk")
                n["works"] += 1
        ctx.heartbeat()
        return n

    return _run(go)


def tick(db) -> dict:
    """Periodic: localization statuses (emits translation events), priorities. Called by beat."""
    from app.services.qcore import lifecycle

    return {"works_synced": lifecycle.sync_all(db), "priorities": lifecycle.recompute_all(db)}
