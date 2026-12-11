"""Celery wiring. Celery only transports job ids; state lives in the jobs table (see services/jobs/engine.py)."""
from celery import Celery
from celery.signals import worker_process_init

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import configure_logging, get_logger
from app.services import notify
from app.services.jobs import engine
from app.services.jobs import handlers as _handlers  # noqa: F401  (registers handlers)

settings = get_settings()
celery_app = Celery("qivara", broker=settings.broker_url, backend=settings.result_backend)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_queue="default",
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
    beat_schedule={
        "dispatch-due": {"task": "qf.dispatch_due", "schedule": 15.0},
        "recover-stale": {"task": "qf.recover_stale", "schedule": 60.0},
        "monitor": {"task": "qf.monitor_tick", "schedule": float(settings.monitor_tick_seconds)},
        "notifications": {"task": "qf.deliver_notifications", "schedule": 30.0},
        "daily-report": {"task": "qf.daily_report_tick", "schedule": 300.0},
        "rights": {"task": "qf.rights_tick", "schedule": 3600.0},
        "outbox": {"task": "qf.outbox_dispatch", "schedule": 10.0},
        "imports": {"task": "qf.imports_tick", "schedule": 30.0},
        "core": {"task": "qf.core_tick", "schedule": 600.0},
    },
)
log = get_logger(__name__)


def _dispatch(job) -> None:
    run_job.apply_async(args=[str(job.id)], queue=job.queue, priority=min(max(9 - job.priority // 30, 0), 9))


engine.set_dispatcher(_dispatch)


@worker_process_init.connect
def _init(**_):
    configure_logging(settings.log_level, settings.log_json)
    settings.validate_for_runtime()


@celery_app.task(name="qf.run_job")
def run_job(job_id: str) -> str | None:
    return engine.execute(job_id)


@celery_app.task(name="qf.dispatch_due")
def dispatch_due() -> int:
    with session_scope() as db:
        jobs = [db.get(engine.Job, jid) for jid in engine.due_job_ids(db)]
        targets = [(j.id, j.queue, j.priority) for j in jobs]
    for jid, q, prio in targets:
        run_job.apply_async(args=[str(jid)], queue=q, priority=min(max(9 - prio // 30, 0), 9))
    return len(targets)


@celery_app.task(name="qf.recover_stale")
def recover_stale() -> int:
    with session_scope() as db:
        return engine.recover_stale(db)


@celery_app.task(name="qf.monitor_tick")
def monitor_tick() -> int:
    from app.services import monitor

    with session_scope() as db:
        jobs = monitor.monitor_tick(db)
        monitor.finalize_stuck_imports(db)
        monitor.drift_tick(db)
    return len(jobs)  # dispatched by dispatch_due


@celery_app.task(name="qf.deliver_notifications")
def deliver_notifications() -> dict:
    with session_scope() as db:
        return notify.deliver_pending(db)


@celery_app.task(name="qf.daily_report_tick")
def daily_report_tick() -> bool:
    from app.services import monitor

    with session_scope() as db:
        return monitor.daily_report_tick(db) is not None


@celery_app.task(name="qf.rights_tick")
def rights_tick() -> int:
    from app.services import monitor

    with session_scope() as db:
        return monitor.rights_tick(db)


@celery_app.task(name="qf.outbox_dispatch")
def outbox_dispatch() -> dict:
    from app.services import outbox

    with session_scope() as db:
        return outbox.dispatch_pending(db)


@celery_app.task(name="qf.imports_tick")
def imports_tick() -> int:
    from app.services import imports

    with session_scope() as db:
        return imports.refresh_active(db)


@celery_app.task(name="qf.core_tick")
def core_tick() -> dict:
    """Qivara Core: localization statuses (translation events) and Translation Priority Scores."""
    from app.services.qcore import jobs as core_jobs

    with session_scope() as db:
        return core_jobs.tick(db)
