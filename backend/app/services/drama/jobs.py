"""Job handlers for the Provider Tester (registered by app.services.jobs.handlers)."""
from app.core.db import SessionLocal
from app.services.drama import tester
from app.services.jobs.engine import JobContext, handler

MAX_ATTEMPTS = 4


@handler("drama.check_run", queue="default", max_attempts=MAX_ATTEMPTS, lease_seconds=900)
def drama_check_run(ctx: JobContext) -> dict:
    db = SessionLocal()
    try:
        from app.services import settings_store

        if not settings_store.get(db, "drama_video_providers_enabled"):
            return {"skipped": "archived: drama_video_providers_enabled is off (ADR-0002)"}
        return tester.execute_run(db, ctx.payload["run_id"], attempt=ctx.attempt, max_attempts=MAX_ATTEMPTS,
                                  heartbeat=ctx.heartbeat)
    finally:
        db.close()
