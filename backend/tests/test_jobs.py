from datetime import timedelta

from app.core.db import session_scope
from app.core.errors import FactoryError
from app.models import Job, JobEvent, Notification
from app.models.base import utcnow
from app.services.jobs import engine
from app.services.jobs.engine import handler

CALLS = {"n": 0}


@handler("test.checkpointed", max_attempts=3)
def _checkpointed(ctx):
    CALLS["n"] += 1
    if "paid_stage" not in ctx.checkpoint:
        ctx.save_checkpoint(paid_stage="done-once")
        CALLS["paid"] = CALLS.get("paid", 0) + 1
    if ctx.payload.get("fail_after_checkpoint") and ctx.attempt == 1:
        raise RuntimeError("crash after paid stage")
    return {"paid_stage": ctx.checkpoint["paid_stage"]}


@handler("test.heartbeat")
def _hb(ctx):
    ctx.heartbeat()
    return {}


def _enqueue(job_type, payload=None, **kw):
    with session_scope() as db:
        j, created = engine.enqueue(db, job_type, payload or {}, **kw)
        j.backoff_base_seconds = 0
        return j.id, created


def _job(jid) -> Job:
    with session_scope() as db:
        return db.get(Job, jid)


def _make_due(jid):
    with session_scope() as db:
        db.get(Job, jid).next_run_at = utcnow() - timedelta(seconds=1)


def test_idempotency_key_prevents_duplicates():
    a, c1 = _enqueue("system.diagnostic", idempotency_key="k1")
    b, c2 = _enqueue("system.diagnostic", idempotency_key="k1")
    assert a == b and c1 and not c2


def test_success():
    jid, _ = _enqueue("system.diagnostic")
    assert engine.execute(jid) == "succeeded"
    j = _job(jid)
    assert j.status == "succeeded" and j.attempts == 1 and j.result == {"attempts_used": 1}
    assert engine.execute(jid) is None  # cannot run twice


def test_retry_then_success():
    jid, _ = _enqueue("system.diagnostic", {"fail_times": 2})
    assert engine.execute(jid) == "retry_scheduled"
    _make_due(jid)
    assert engine.execute(jid) == "retry_scheduled"
    _make_due(jid)
    assert engine.execute(jid) == "succeeded"
    assert _job(jid).attempts == 3


def test_dead_letter_and_alert():
    jid, _ = _enqueue("system.diagnostic", {"fail_times": 10})
    for _ in range(3):
        _make_due(jid)
        engine.execute(jid)
    j = _job(jid)
    assert j.status == "dead_letter" and j.attempts == 3
    with session_scope() as db:
        assert db.query(Notification).filter(Notification.severity == "critical").count() == 1


def test_non_retryable_fails_immediately():
    jid, _ = _enqueue("system.diagnostic", {"fail_times": 1, "retryable": False})
    assert engine.execute(jid) == "failed"


def test_backoff_grows():
    j = Job(backoff_base_seconds=30, attempts=1)
    a = engine.backoff_seconds(j)
    j.attempts = 4
    assert engine.backoff_seconds(j) > a


def test_pause_resume_cancel_queued():
    jid, _ = _enqueue("system.diagnostic")
    with session_scope() as db:
        engine.pause(db, db.get(Job, jid))
    assert engine.execute(jid) is None
    with session_scope() as db:
        engine.resume(db, db.get(Job, jid))
    with session_scope() as db:
        engine.cancel(db, db.get(Job, jid))
    assert _job(jid).status == "cancelled"
    with session_scope() as db:
        try:
            engine.resume(db, db.get(Job, jid))
            raise AssertionError("should fail")
        except FactoryError:
            pass


def test_cancel_and_pause_while_running_honoured_at_heartbeat():
    jid, _ = _enqueue("test.heartbeat")
    assert engine.claim(jid, "w1")
    with session_scope() as db:
        engine.cancel(db, db.get(Job, jid))
    # simulate the handler reaching a heartbeat
    from app.core.errors import JobCancelled
    ctx = engine.JobContext(jid, "w1", 60)
    try:
        ctx.heartbeat()
        raise AssertionError("expected cancel")
    except JobCancelled:
        pass


def test_stale_lease_recovered():
    jid, _ = _enqueue("system.diagnostic")
    assert engine.claim(jid, "dead-worker")
    with session_scope() as db:
        db.get(Job, jid).lease_expires_at = utcnow() - timedelta(seconds=5)
    with session_scope() as db:
        assert engine.recover_stale(db) == 1
    assert _job(jid).status == "retry_scheduled"
    assert engine.execute(jid) == "succeeded"
    with session_scope() as db:
        assert db.query(JobEvent).filter(JobEvent.job_id == jid, JobEvent.event == "lease_expired").count() == 1


def test_checkpoint_prevents_repeating_paid_stage():
    CALLS.update(n=0, paid=0)
    jid, _ = _enqueue("test.checkpointed", {"fail_after_checkpoint": True})
    assert engine.execute(jid) == "retry_scheduled"
    _make_due(jid)
    assert engine.execute(jid) == "succeeded"
    assert CALLS["paid"] == 1 and CALLS["n"] == 2
    with session_scope() as db:
        engine.restart(db, db.get(Job, jid))
    engine.execute(jid)  # attempt counter restarts; handler fails once more by design
    _make_due(jid)
    assert engine.execute(jid) == "succeeded"
    assert CALLS["paid"] == 1  # restart keeps checkpoint unless reset


def test_jobs_api(client):
    r = client.post("/api/jobs/diagnostic", json={"fail_times": 0})
    jid = r.json()["id"]
    from tests.conftest import run_jobs
    assert run_jobs() == ["succeeded"]
    d = client.get(f"/api/jobs/{jid}").json()
    assert d["status"] == "succeeded" and [e["event"] for e in d["events"]][:2] == ["queued", "started"]
    assert client.post(f"/api/jobs/{jid}/restart", json={}).json()["status"] == "queued"
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/jobs/{jid}/resume").status_code == 409
