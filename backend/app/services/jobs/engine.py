"""Durable job engine.

The `jobs` table is the source of truth. Celery is only the transport that wakes a worker with a job id.
Guarantees:
  * idempotency_key is unique -> the same unit of work is never queued twice;
  * a worker must atomically claim a job (lease) before running it; a lease that is not renewed by heartbeat
    expires and the job is recovered;
  * bounded retries with exponential backoff, then dead-letter + critical alert;
  * handlers can save checkpoints so a restart does not repeat paid stages;
  * pause / resume / cancel / restart controls, honoured by running handlers at checkpoints.
"""
import random
import socket
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.errors import AIHeld, BudgetExceeded, FactoryError, JobCancelled
from app.core.logging import correlation_id_var, get_logger
from app.models import Job, JobEvent
from app.models.base import utcnow

log = get_logger(__name__)

DEFAULT_LEASE_SECONDS = 300
AI_HOLD_RECHECK_SECONDS = 60  # a job held by AI Pause / kill switch is looked at again after this


class JobPaused(Exception):
    pass


@dataclass
class HandlerSpec:
    fn: Callable[["JobContext"], dict | None]
    queue: str
    max_attempts: int
    lease_seconds: int


HANDLERS: dict[str, HandlerSpec] = {}


def handler(job_type: str, queue: str = "default", max_attempts: int = 5, lease_seconds: int = DEFAULT_LEASE_SECONDS):
    def deco(fn):
        HANDLERS[job_type] = HandlerSpec(fn, queue, max_attempts, lease_seconds)
        return fn
    return deco


_dispatcher: Callable[[Job], None] | None = None


def set_dispatcher(fn: Callable[[Job], None] | None) -> None:
    """Celery integration registers a function that sends the job id to the right queue."""
    global _dispatcher
    _dispatcher = fn


def _ensure_handlers() -> None:
    from app.services.jobs import handlers  # noqa: F401  (registers built-in handlers)


def _event(db: Session, job_id, event: str, message: str | None = None, level: str = "info", **data) -> None:
    db.add(JobEvent(job_id=job_id, created_at=utcnow(), level=level, event=event, message=message, data=data))


def enqueue(db: Session, job_type: str, payload: dict | None = None, *, idempotency_key: str | None = None,
            priority: int = 100, novel_id=None, run_at=None, max_attempts: int | None = None,
            created_by: str | None = None, parent_job_id=None, queue: str | None = None) -> tuple[Job, bool]:
    """Create a job (or return the existing one with the same idempotency key). Returns (job, created)."""
    _ensure_handlers()
    if job_type not in HANDLERS:
        raise FactoryError(f"Unknown job type {job_type}", code="unknown_job_type")
    spec = HANDLERS[job_type]
    if idempotency_key:
        existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    job = Job(
        id=uuid.uuid4(), job_type=job_type, queue=queue or spec.queue, idempotency_key=idempotency_key,
        status="queued", priority=priority, payload=payload or {}, max_attempts=max_attempts or spec.max_attempts,
        next_run_at=run_at or utcnow(), novel_id=novel_id, created_by=created_by, parent_job_id=parent_job_id,
        correlation_id=correlation_id_var.get() or str(uuid.uuid4()),
    )
    # Savepoint so a concurrent insert with the same idempotency key resolves to the existing row.
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except Exception:
        if idempotency_key:
            existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
            if existing is not None:
                return existing, False
        raise
    _event(db, job.id, "queued", f"{job_type} queued", priority=priority)
    return job, True


def dispatch(job: Job) -> None:
    if _dispatcher is not None:
        try:
            _dispatcher(job)
        except Exception as e:  # broker down: the periodic dispatcher will pick it up later
            log.warning("dispatch_failed", job_id=str(job.id), error=str(e))


def backoff_seconds(job: Job) -> int:
    base = job.backoff_base_seconds * (2 ** max(job.attempts - 1, 0))
    return int(min(base, 6 * 3600) * (0.8 + random.random() * 0.4))


class JobContext:
    def __init__(self, job_id, worker_id: str, lease_seconds: int):
        self.job_id = job_id
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        with session_scope() as db:
            job = db.get(Job, job_id)
            self.payload = dict(job.payload or {})
            self.checkpoint = dict(job.checkpoint or {})
            self.attempt = job.attempts
            self.novel_id = job.novel_id
            self.job_type = job.job_type

    def log(self, event: str, message: str | None = None, level: str = "info", **data) -> None:
        with session_scope() as db:
            _event(db, self.job_id, event, message, level, **data)
        log.info("job_event", job_id=str(self.job_id), job_event=event, message=message)

    def heartbeat(self) -> None:
        """Renew the lease and honour pause/cancel requests."""
        with session_scope() as db:
            job = db.get(Job, self.job_id, with_for_update=True)
            if job.lease_owner != self.worker_id:
                raise JobCancelled("Lease lost to another worker", code="lease_lost")
            now = utcnow()
            job.heartbeat_at = now
            job.lease_expires_at = now + timedelta(seconds=self.lease_seconds)
            req = job.control_request
        if req == "cancel":
            raise JobCancelled("Cancelled by operator")
        if req == "pause":
            raise JobPaused()

    def save_checkpoint(self, **values) -> None:
        self.checkpoint.update(values)
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            job.checkpoint = dict(self.checkpoint)

    def enqueue_child(self, job_type: str, payload: dict, **kw) -> Job:
        with session_scope() as db:
            job, created = enqueue(db, job_type, payload, parent_job_id=self.job_id, **kw)
            db.flush()
            jid = job.id
        if created:
            with session_scope() as db:
                dispatch(db.get(Job, jid))
        return job


def claim(job_id, worker_id: str) -> bool:
    spec_lease = DEFAULT_LEASE_SECONDS
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return False
        if job.job_type in HANDLERS:
            spec_lease = HANDLERS[job.job_type].lease_seconds
        now = utcnow()
        res = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status.in_(("queued", "retry_scheduled")),
                   or_(Job.next_run_at.is_(None), Job.next_run_at <= now))
            .values(status="running", lease_owner=worker_id, lease_expires_at=now + timedelta(seconds=spec_lease),
                    heartbeat_at=now, started_at=now, attempts=Job.attempts + 1, control_request=None)
        )
        if res.rowcount != 1:
            return False
        _event(db, job_id, "started", f"claimed by {worker_id}")
        return True


def execute(job_id, worker_id: str | None = None) -> str | None:
    """Claim and run a job. Returns final status for this attempt, or None if not claimable."""
    _ensure_handlers()
    worker_id = worker_id or f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"
    if not claim(job_id, worker_id):
        return None
    with session_scope() as db:
        job = db.get(Job, job_id)
        job_type, corr = job.job_type, job.correlation_id
    correlation_id_var.set(corr)
    spec = HANDLERS.get(job_type)
    if spec is None:
        return _finish_failure(job_id, worker_id, FactoryError(f"No handler for {job_type}", code="unknown_job_type"))
    ctx = JobContext(job_id, worker_id, spec.lease_seconds)
    try:
        result = spec.fn(ctx) or {}
    except JobPaused:
        with session_scope() as db:
            job = db.get(Job, job_id)
            job.status, job.lease_owner, job.lease_expires_at, job.control_request = "paused", None, None, None
            job.attempts = max(job.attempts - 1, 0)  # pause is not a failed attempt
            _event(db, job_id, "paused", "paused by operator at checkpoint")
        return "paused"
    except JobCancelled as e:
        with session_scope() as db:
            job = db.get(Job, job_id)
            if job.lease_owner == worker_id:
                job.status, job.finished_at, job.lease_owner, job.control_request = "cancelled", utcnow(), None, None
                job.last_error, job.last_error_code = str(e), e.code
                _event(db, job_id, "cancelled", str(e), level="warning")
        return "cancelled"
    except Exception as e:  # noqa: BLE001
        return _finish_failure(job_id, worker_id, e)
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job.lease_owner != worker_id:
            log.warning("job_finished_without_lease", job_id=str(job_id))
            return None
        job.status, job.result, job.finished_at = "succeeded", result, utcnow()
        job.lease_owner, job.lease_expires_at, job.last_error, job.last_error_code = None, None, None, None
        _event(db, job_id, "succeeded", None, result_keys=list(result.keys())[:20])
    return "succeeded"


def _finish_failure(job_id, worker_id: str, exc: Exception) -> str:
    from app.services import notify

    retryable = getattr(exc, "retryable", None)
    if retryable is None:
        retryable = not isinstance(exc, (FactoryError, ValueError, KeyError, TypeError))
    code = getattr(exc, "code", type(exc).__name__)
    tb = traceback.format_exc(limit=8)
    with session_scope() as db:
        job = db.get(Job, job_id)
        job.lease_owner, job.lease_expires_at = None, None
        job.last_error, job.last_error_code = f"{exc}"[:4000], code
        if isinstance(exc, AIHeld):
            # Pause / kill switch: the job keeps its place, the attempt is not counted, nothing is lost
            job.status, job.next_run_at = "queued", utcnow() + timedelta(seconds=AI_HOLD_RECHECK_SECONDS)
            job.attempts = max(job.attempts - 1, 0)
            _event(db, job_id, "held_ai", str(exc), level="warning", code=code)
            return "held"
        if isinstance(exc, BudgetExceeded):
            job.status = "paused"
            _event(db, job_id, "paused_budget", str(exc), level="warning")
            notify.alert(db, "warning", "budget", f"Budget limit reached: job {job.job_type} paused", str(exc),
                         dedup_key=f"budget:{exc.details.get('budget_id', '')}", link=f"/jobs/{job_id}")
            return "paused"
        if retryable and job.attempts < job.max_attempts:
            delay = backoff_seconds(job)
            job.status = "retry_scheduled"
            job.next_run_at = utcnow() + timedelta(seconds=delay)
            _event(db, job_id, "retry_scheduled", str(exc), level="warning", delay_seconds=delay, code=code)
            return "retry_scheduled"
        job.status = "dead_letter" if retryable else "failed"
        job.finished_at = utcnow()
        _event(db, job_id, job.status, str(exc), level="error", code=code, traceback=tb)
        notify.alert(db, "critical", "jobs", f"Job {job.status}: {job.job_type}",
                     f"{code}: {str(exc)[:500]}\nattempts: {job.attempts}/{job.max_attempts}",
                     dedup_key=f"job:{job.job_type}:{code}", link=f"/jobs/{job_id}")
        return job.status


# ---- control operations ----

def pause(db: Session, job: Job) -> None:
    if job.status in ("queued", "retry_scheduled"):
        job.status = "paused"
    elif job.status == "running":
        job.control_request = "pause"
    else:
        raise FactoryError(f"Cannot pause a job in status {job.status}", code="invalid_state")
    _event(db, job.id, "pause_requested")


def resume(db: Session, job: Job) -> None:
    if job.status != "paused":
        raise FactoryError(f"Cannot resume a job in status {job.status}", code="invalid_state")
    job.status, job.next_run_at, job.control_request = "queued", utcnow(), None
    _event(db, job.id, "resumed")


def cancel(db: Session, job: Job) -> None:
    if job.status in ("queued", "retry_scheduled", "paused"):
        job.status, job.finished_at = "cancelled", utcnow()
    elif job.status == "running":
        job.control_request = "cancel"
    else:
        raise FactoryError(f"Cannot cancel a job in status {job.status}", code="invalid_state")
    _event(db, job.id, "cancel_requested")


def restart(db: Session, job: Job, reset_checkpoint: bool = False) -> None:
    if job.status in ("running", "queued", "retry_scheduled"):
        raise FactoryError(f"Job is still active ({job.status})", code="invalid_state")
    job.status, job.attempts, job.next_run_at, job.finished_at = "queued", 0, utcnow(), None
    job.last_error = job.last_error_code = job.control_request = None
    if reset_checkpoint:
        job.checkpoint = None
    _event(db, job.id, "restarted", reset_checkpoint=reset_checkpoint)


def due_job_ids(db: Session, limit: int = 200) -> list:
    now = utcnow()
    rows = db.execute(
        select(Job.id).where(Job.status.in_(("queued", "retry_scheduled")), Job.next_run_at <= now)
        .order_by(Job.priority, Job.next_run_at).limit(limit)
    ).all()
    return [r[0] for r in rows]


def recover_stale(db: Session) -> int:
    """Jobs whose worker died (lease expired) are rescheduled; counts as an attempt."""
    now = utcnow()
    stale = db.scalars(select(Job).where(Job.status == "running", Job.lease_expires_at < now)).all()
    for job in stale:
        prev = job.lease_owner
        job.lease_owner = job.lease_expires_at = None
        if job.control_request == "cancel":
            job.status, job.finished_at = "cancelled", now
        elif job.attempts >= job.max_attempts:
            job.status, job.finished_at = "dead_letter", now
            job.last_error, job.last_error_code = "Lease expired too many times", "lease_expired"
        else:
            job.status, job.next_run_at = "retry_scheduled", now
        _event(db, job.id, "lease_expired", f"worker {prev} stopped heartbeating", level="warning",
               new_status=job.status)
    return len(stale)
