"""Translation Lab phase B: tariffs, cost accounting, budgets, kill switch, pause, retries, circuit breaker,
duplicate protection. No network: OpenAI-compatible calls go to an httpx.MockTransport; no paid call is made."""
import json
import threading
import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import AIHeld, BudgetExceeded, ProviderError
from app.models import (
    AICircuit,
    AIEvent,
    AIModel,
    AIModelPrice,
    AIProvider,
    AITaskRoute,
    Budget,
    ChapterTranslation,
    Job,
    UsageLedger,
)
from app.services import settings_store
from app.services.ai import catalog, registry
from app.services.ai import router as ai_router
from app.services.ai.base import AIMessage, AIRequest
from app.services.ai.providers import ADAPTERS, OpenAICompatibleAdapter
from tests.conftest import run_jobs
from tests.test_story_intelligence import _import_and_analyse
from tests.test_translation import _ch, mock_translator  # noqa: F401


class Live:
    ai_live_calls_enabled = True
    ai_default_timeout_seconds = 30


class Fake:
    """Scripted OpenAI-compatible provider: per model, a list of behaviours consumed in order (last one repeats)."""

    def __init__(self):
        self.script: dict[str, list] = {}
        self.calls: list[str] = []

    def handler(self, req: httpx.Request):
        body = json.loads(req.content)
        model = body["model"]
        self.calls.append(model)
        steps = self.script.get(model) or ["ok"]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if step == "ok":
            return httpx.Response(200, json={"model": model, "choices": [{"message": {"content": f"answer from {model}"},
                                                                          "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 1000, "completion_tokens": 500,
                                                       "completion_tokens_details": {"reasoning_tokens": 200}}})
        if step == "no_usage":
            return httpx.Response(200, json={"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}]})
        if step == "read_timeout":
            raise httpx.ReadTimeout("read timed out", request=req)
        if step == "connect_error":
            raise httpx.ConnectError("refused", request=req)
        if isinstance(step, tuple):  # (status, headers, body)
            return httpx.Response(step[0], headers=step[1], text=step[2])
        raise AssertionError(step)


@pytest.fixture
def fake(seeded, monkeypatch):
    f = Fake()
    monkeypatch.setitem(ADAPTERS, "openai_compatible", OpenAICompatibleAdapter(httpx.MockTransport(f.handler)))
    monkeypatch.setattr(ai_router, "get_settings", lambda: Live)
    monkeypatch.setenv("FAKE_KEY", "fk-SECRET")
    return f


def _paid_models(db, names=("vendor/a", "vendor/b"), prices=((1, 2), (1, 2)), provider="FakeCo"):
    p = db.scalar(select(AIProvider).where(AIProvider.name == provider))
    if p is None:
        p = AIProvider(name=provider, kind="openai_compatible", base_url="https://fake.test/v1", api_key_env="FAKE_KEY",
                       enabled=True)
        db.add(p)
        db.flush()
    ids = []
    for n, (pin, pout) in zip(names, prices, strict=True):
        m = AIModel(provider_id=p.id, model_name=n, input_price_per_mtok=Decimal(pin), output_price_per_mtok=Decimal(pout),
                    max_output_tokens=4000, enabled=True)
        db.add(m)
        db.flush()
        registry.record_price(db, m, "test", "test")
        ids.append(m.id)
    return ids


def _route(db, task, ids):
    r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == task))
    if r is None:
        r = AITaskRoute(task_type=task, primary_model_id=ids[0])
        db.add(r)
    r.primary_model_id, r.fallback_model_ids, r.enabled, r.max_output_tokens = ids[0], [str(x) for x in ids[1:]], True, None
    db.flush()


def _req(text="hello", **kw):
    return AIRequest(task_type="summary", messages=[AIMessage("user", text)], max_output_tokens=1000, **kw)


def _set(key, value):
    with session_scope() as db:
        settings_store.set_value(db, key, value, by="test")


def test_price_snapshot_history_and_confirmed_cost(fake):
    with session_scope() as db:
        a, b = _paid_models(db)
        _route(db, "summary", [a, b])
        m = db.get(AIModel, a)
        m.reasoning_price_per_mtok = Decimal(10)
        registry.record_price(db, m, "manual", "test")
    r = ai_router.complete(_req())
    assert r.text == "answer from vendor/a" and r.reasoning_tokens == 200
    with session_scope() as db:
        hist = registry.price_history(db, a)
        assert len(hist) == 2 and hist[0]["reasoning"] == 10.0  # newest first
        row = db.scalar(select(UsageLedger))
        assert row.price_id == uuid.UUID(hist[0]["id"]) and row.price_snapshot["reasoning"] == "10.000000"
        # 1000 in * $1 + 300 out * $2 + 200 reasoning * $10 per 1M
        assert row.actual_cost == Decimal("0.003600") and row.cost_basis == "provider_usage"
        assert row.reasoning_tokens == 200
        m = db.get(AIModel, a)
        m.input_price_per_mtok = Decimal(3)
        registry.record_price(db, m, "manual", "test")
        assert registry.record_price(db, m, "manual", "test") is None  # unchanged tariff: no new row
        assert db.query(AIModelPrice).filter(AIModelPrice.model_id == a).count() == 3
    fake.script["vendor/a"] = ["no_usage"]
    ai_router.complete(_req("other text", use_cache=False))
    with session_scope() as db:
        last = db.scalars(select(UsageLedger).order_by(UsageLedger.created_at.desc())).first()
        assert last.cost_basis == "estimate" and last.actual_cost == last.estimated_cost  # not confirmed
        assert last.price_snapshot["input"] == "3.000000"  # the tariff in force at the time of the call


def test_kill_switch_blocks_paid_calls_in_the_router(fake):
    with session_scope() as db:
        a, = _paid_models(db, ("vendor/a",), ((1, 2),))
        _route(db, "summary", [a])
    _set("ai_kill_switch", True)
    with pytest.raises(AIHeld) as e:
        ai_router.complete(_req())
    assert e.value.code == "ai_kill_switch" and fake.calls == []
    with pytest.raises(AIHeld):
        ai_router.complete_with_model(a, _req())  # benchmark / test calls too, not only the admin
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0
        assert db.scalar(select(AIEvent).where(AIEvent.kind == "held")) is not None
        mock = AIProvider(name="m", kind="mock", is_mock=True)
        db.add(mock)
        db.flush()
        mm = AIModel(provider_id=mock.id, model_name="mm", input_price_per_mtok=1, output_price_per_mtok=1)
        db.add(mm)
        db.flush()
        mid = mm.id
    assert ai_router.complete_with_model(mid, _req()).is_mock  # free mock calls are not "paid"
    _set("ai_kill_switch", False)
    assert ai_router.complete(_req()).text == "answer from vendor/a"


def test_pause_holds_jobs_in_queue_and_resume_runs_them(client, mock_translator):  # noqa: F811
    """Pause stops new requests (mock too); queued translation jobs keep their place and attempts; Resume
    continues them, also from a fresh process (the jobs table is the queue, nothing lives in memory)."""
    from app.services.translation import pipeline

    nid = _import_and_analyse()
    ch = _ch(nid, 1)
    with session_scope() as db:
        before = db.query(UsageLedger).count()
    assert client.post("/api/ai/control", json={"paused": True, "reason": "test"}).json()["paused"]
    with session_scope() as db:
        job, _ = pipeline.enqueue_chapter(db, db.get(type(ch), ch.id), "en", "test")
        jid = job.id
    assert "held" in run_jobs(max_rounds=1)
    with session_scope() as db:
        j = db.get(Job, jid)
        assert j.status == "queued" and j.attempts == 0 and j.last_error_code == "ai_paused"
        assert db.query(UsageLedger).count() == before  # nothing was sent
    assert client.get("/api/ai/control").json()["jobs_held"]
    assert client.post("/api/ai/control", json={"paused": False}).json()["paused"] is False
    run_jobs()
    with session_scope() as db:
        assert db.get(Job, jid).status == "succeeded"
        ct = db.scalar(select(ChapterTranslation).where(ChapterTranslation.chapter_id == ch.id,
                                                        ChapterTranslation.locale == "en"))
        assert ct.status in ("editing", "qa")


def test_timeout_after_send_is_never_repeated_blindly(fake, client):
    with session_scope() as db:
        a, b = _paid_models(db)
        _route(db, "summary", [a, b])
    fake.script["vendor/a"] = ["read_timeout"]
    with pytest.raises(ProviderError) as e:
        ai_router.complete(_req())
    assert e.value.code == "outcome_unknown" and fake.calls == ["vendor/a"]  # no retry, no fallback
    with session_scope() as db:
        row = db.scalar(select(UsageLedger))
        assert row.status == "unknown" and row.error_type == "outcome_unknown" and row.cost_basis == "estimate"
    # the identical request is refused while the outcome is unknown; its estimate counts against budgets
    with pytest.raises(ProviderError) as e2:
        ai_router.complete(_req())
    assert e2.value.code == "duplicate_request" and fake.calls == ["vendor/a"]
    unk = client.get("/api/ai/unknown-calls").json()
    assert len(unk) == 1
    r = client.post(f"/api/ai/unknown-calls/{unk[0]['id']}/settle", json={"billed": True, "actual_cost": 0.002})
    assert r.json()["status"] == "settled"
    fake.script["vendor/a"] = ["ok"]
    assert ai_router.complete(_req()).text == "answer from vendor/a"


def test_retry_safe_errors_back_off_then_fall_back(fake, monkeypatch):
    waits = []
    monkeypatch.setattr(ai_router, "_sleep", waits.append)
    _set("ai_backoff_base_seconds", 2)
    with session_scope() as db:
        a, b = _paid_models(db)
        _route(db, "summary", [a, b])
    fake.script["vendor/a"] = ["connect_error", (429, {"retry-after": "7"}, "slow down"), (503, {}, "busy")]
    r = ai_router.complete(_req())
    assert r.text == "answer from vendor/b"
    assert fake.calls == ["vendor/a"] * 3 + ["vendor/b"]  # 1 try + 2 retries, then the fallback
    assert len(waits) == 2 and 2 <= waits[0] <= 2.5 and waits[1] >= 7  # exponential, Retry-After honoured
    with session_scope() as db:
        rows = db.scalars(select(UsageLedger).order_by(UsageLedger.created_at)).all()
        assert [(x.model_name, x.status, x.attempt, x.error_type) for x in rows] == [
            ("vendor/a", "failed", 0, "connect_failed"), ("vendor/a", "failed", 1, "http_429"),
            ("vendor/a", "failed", 2, "http_503"), ("vendor/b", "settled", 0, None)]
        assert all(x.actual_cost == 0 for x in rows[:3])
        kinds = [e.kind for e in db.scalars(select(AIEvent).order_by(AIEvent.created_at)).all()]
        assert kinds.count("retry") == 2 and "fallback" in kinds


def test_circuit_breaker_opens_and_skips_the_model(fake):
    _set("ai_circuit_failure_threshold", 2)
    _set("ai_max_retries", 0)
    with session_scope() as db:
        a, b = _paid_models(db)
        _route(db, "summary", [a, b])
    fake.script["vendor/a"] = [(500, {}, "boom")]
    ai_router.complete(_req("one"))
    ai_router.complete(_req("two"))
    with session_scope() as db:
        c = db.get(AICircuit, f"model:{a}")
        assert c.state == "open" and c.consecutive_failures == 2
    fake.calls.clear()
    assert ai_router.complete(_req("three")).text == "answer from vendor/b"
    assert fake.calls == ["vendor/b"]  # the open circuit is not even tried
    with session_scope() as db:  # cooldown over -> one trial call (half-open); success closes it
        c = db.get(AICircuit, f"model:{a}")
        c.open_until = c.opened_at
    fake.script["vendor/a"] = ["ok"]
    assert ai_router.complete(_req("four")).text == "answer from vendor/a"
    with session_scope() as db:
        assert db.get(AICircuit, f"model:{a}").state == "closed"


def test_insufficient_balance_opens_the_provider_circuit(fake):
    with session_scope() as db:
        a, b = _paid_models(db)
        c, = _paid_models(db, ("other/c",), ((1, 2),), provider="OtherCo")
        _route(db, "summary", [a, b, c])
    fake.script["vendor/a"] = [(402, {}, "Insufficient Balance")]
    assert ai_router.complete(_req()).text == "answer from other/c"
    assert fake.calls == ["vendor/a", "other/c"]  # b shares the provider: skipped, a not retried
    with session_scope() as db:
        assert db.get(AICircuit, "provider:FakeCo").state == "open"


def test_identical_paid_request_is_answered_from_cache(fake):
    with session_scope() as db:
        a, = _paid_models(db, ("vendor/a",), ((1, 2),))
        _route(db, "summary", [a])
    r1 = ai_router.complete(_req())
    r2 = ai_router.complete(_req())
    assert r2.from_cache and r2.text == r1.text and r2.cost == 0
    assert fake.calls == ["vendor/a"]
    r3 = ai_router.complete(_req(use_cache=False))  # forced regeneration pays again, by choice
    assert not r3.from_cache and fake.calls == ["vendor/a", "vendor/a"]


def test_parallel_jobs_never_overrun_a_budget(fake):
    with session_scope() as db:
        a, = _paid_models(db, ("vendor/a",), ((1000, 1000),))  # ~ $1 per call at the estimate
        _route(db, "summary", [a])
        db.add(Budget(scope="global", period="day", limit_amount=Decimal("5")))
    results = []

    def worker(i):
        try:
            ai_router.complete(_req(f"text {i}", use_cache=False))
            results.append("ok")
        except BudgetExceeded:
            results.append("budget")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with session_scope() as db:
        total = sum((x.actual_cost or x.estimated_cost) for x in db.scalars(select(UsageLedger)).all())
        assert total <= Decimal("5")
    assert "budget" in results and results.count("ok") == len(fake.calls)


@pytest.mark.parametrize("scope,value", [("model", None), ("chapter", "ch"), ("purpose", "benchmark")])
def test_budget_scopes_model_chapter_purpose(fake, scope, value):
    with session_scope() as db:
        a, b = _paid_models(db)
        _route(db, "summary", [a, b])
        ch = uuid.uuid4()
        sv = str(a) if scope == "model" else (str(ch) if scope == "chapter" else value)
        db.add(Budget(scope=scope, scope_value=sv, period="total", limit_amount=Decimal("0.000001")))
    req = _req(chapter_id=ch)
    if scope == "purpose":
        with pytest.raises(BudgetExceeded):
            ai_router.complete_with_model(a, req, purpose="benchmark")
        assert ai_router.complete(req).text  # production is not limited by the Lab budget
    else:
        with pytest.raises(BudgetExceeded):
            ai_router.complete(req)


def test_qwen_and_deepseek_from_the_catalog_on_mock_answers(fake, monkeypatch):
    """The owner's balanced profile: translation on DeepSeek V4.1 Flash, QA on Qwen 3.7 Plus, through Atlas."""
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "atlas-SECRET")
    with session_scope() as db:
        catalog.seed_catalog(db)
        catalog.apply_profile(db, "balanced", "test")
    tr = ai_router.complete(AIRequest(task_type="translation_en", messages=[AIMessage("user", "你好")],
                                      max_output_tokens=500, locale="en"))
    qa = ai_router.complete(AIRequest(task_type="qa", messages=[AIMessage("user", "check")], max_output_tokens=500,
                                      locale="ru"))
    assert tr.text == "answer from deepseek-ai/deepseek-v4.1-flash"
    assert qa.text == "answer from qwen/qwen3.7-plus"
    with session_scope() as db:
        rows = {x.model_name: x for x in db.scalars(select(UsageLedger)).all()}
        ds = db.scalar(select(AIModel).where(AIModel.model_name == "deepseek-ai/deepseek-v4.1-flash"))
        assert rows[ds.model_name].price_id is not None and rows[ds.model_name].cost_basis == "provider_usage"
        assert rows[ds.model_name].provider_name == "Atlas Cloud"


def test_ops_api_breakdown_events_and_permissions(client, fake):
    with session_scope() as db:
        a, = _paid_models(db, ("vendor/a",), ((1, 2),))
        _route(db, "summary", [a])
    ai_router.complete(_req(locale="en"))
    ai_router.complete(_req("x", locale="ru"))
    bd = client.get("/api/ai/costs/breakdown").json()
    assert {e["locale"] for e in bd["by_locale"]} == {"en", "ru"}
    assert all(e["confirmed"] > 0 and e["estimated"] == 0 for e in bd["by_locale"])
    assert client.get("/api/ai/costs/accepted-chapters").json()["accepted_statuses"] == ["approved", "exported"]
    on = client.post("/api/ai/control", json={"kill_switch": True, "reason": "test"}).json()
    assert on["kill_switch"]
    ev = client.get("/api/ai/events").json()
    assert any(e["kind"] == "kill_switch_on" for e in ev) and "SECRET" not in json.dumps(ev)
    client.post("/api/ai/control", json={"kill_switch": False})
    prices = client.get(f"/api/ai/models/{a}/prices").json()
    assert prices and prices[0]["input"] == 1.0
