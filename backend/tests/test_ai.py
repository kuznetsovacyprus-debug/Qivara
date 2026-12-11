import json
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.errors import BudgetExceeded, ProviderError
from app.models import AIModel, AIProvider, AITaskRoute, Budget, UsageLedger
from app.services.ai import providers, router
from app.services.ai.base import AIMessage, AIRequest, ProviderConfig
from app.services.ai.pricing import cost, estimate_tokens


def _setup(kinds=("mock",), prices=((1, 2),), extra=None):
    ids = []
    with session_scope() as db:
        for i, kind in enumerate(kinds):
            p = AIProvider(name=f"p{i}", kind=kind, base_url="https://api.example.test/v1", api_key_env="TEST_KEY",
                           is_mock=kind == "mock", extra=(extra or {}).get(i, {}))
            db.add(p)
            db.flush()
            m = AIModel(provider_id=p.id, model_name=f"model-{i}", input_price_per_mtok=prices[i][0],
                        output_price_per_mtok=prices[i][1], max_output_tokens=1000)
            db.add(m)
            db.flush()
            ids.append(m.id)
        db.add(AITaskRoute(task_type="qa", primary_model_id=ids[0], fallback_model_ids=[str(x) for x in ids[1:]]))
    return ids


def _req(**kw):
    return AIRequest(task_type="qa", messages=[AIMessage("user", "检查这一段文字。")], **kw)


def test_pricing():
    assert cost(1_000_000, 500_000, 2, 10) == Decimal("7.000000")
    assert cost(1000, 0, 2, 10, cached_tokens=500, cached_price_mtok=0.2) == Decimal("0.001100")
    assert estimate_tokens("你好世界") >= 4


def test_mock_call_records_ledger():
    _setup()
    r = router.complete(_req())
    assert r.is_mock and r.text.startswith("[MOCK qa]")
    with session_scope() as db:
        row = db.query(UsageLedger).one()
        assert row.status == "settled" and row.is_mock and row.input_tokens > 0


def test_live_calls_disabled_blocks_real_providers(monkeypatch):
    _setup(kinds=("openai_compatible",))
    monkeypatch.setenv("TEST_KEY", "sk-test")
    with pytest.raises(ProviderError) as e:
        router.complete(_req())
    assert e.value.code == "ai_live_calls_disabled"
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0  # nothing reserved, nothing sent


def test_fallback_on_provider_5xx(monkeypatch):
    _setup(kinds=("mock", "mock"), prices=((1, 1), (1, 1)), extra={0: {"fail_with_status": 503}})
    r = router.complete(_req())
    assert r.model_name == "model-1"
    with session_scope() as db:
        rows = db.query(UsageLedger).order_by(UsageLedger.created_at).all()
        statuses = [(u.model_name, u.status, u.attempt) for u in rows]
    # phase B: a 5xx is retried on the same model (2 retries with backoff), then the fallback takes over
    assert statuses == [("model-0", "failed", 0), ("model-0", "failed", 1), ("model-0", "failed", 2),
                        ("model-1", "settled", 0)]


def test_all_fail_is_retryable():
    _setup(kinds=("mock",), extra={0: {"fail_with_status": 429}})
    with pytest.raises(ProviderError) as e:
        router.complete(_req())
    assert e.value.retryable


def test_budget_blocks_before_call():
    _setup(prices=((1000, 1000),))  # expensive mock pricing
    with session_scope() as db:
        db.add(Budget(scope="global", period="day", currency="USD", limit_amount=Decimal("0.01")))
    with pytest.raises(BudgetExceeded):
        router.complete(_req(max_output_tokens=1000))
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0


def test_budget_scoped_to_locale_and_threshold_alert():
    from app.models import Notification

    _setup(prices=((1, 1),))
    with session_scope() as db:
        db.add(Budget(scope="locale", scope_value="ru", period="month", currency="USD", limit_amount=Decimal("0.0011"),
                      alert_threshold_pct=1))
    router.complete(_req(locale="en"))  # not affected
    router.complete(_req(locale="ru"))
    with session_scope() as db:
        assert db.query(Notification).filter(Notification.category == "budget").count() >= 1


def test_budget_exceeded_pauses_job(monkeypatch):
    from app.models import Job
    from app.services.jobs import engine
    from app.services.jobs.engine import handler

    @handler("test.ai_job")
    def _h(ctx):
        router.complete(_req(max_output_tokens=1000))
        return {}

    _setup(prices=((1000, 1000),))
    with session_scope() as db:
        db.add(Budget(scope="global", period="day", currency="USD", limit_amount=Decimal("0.01")))
        j, _ = engine.enqueue(db, "test.ai_job", {})
        jid = j.id
    assert engine.execute(jid) == "paused"
    with session_scope() as db:
        assert db.get(Job, jid).last_error_code == "budget_exceeded"


def test_openai_compatible_request_shape():
    seen = {}

    def handle(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": "好"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 12, "completion_tokens": 3}})

    a = providers.OpenAICompatibleAdapter(transport=httpx.MockTransport(handle))
    cfg = ProviderConfig("deepseek", "openai_compatible", "https://api.example.test/v1", "sk-abc", 10, {})
    r = a.complete(cfg, "m", _req(system="sys", json_mode=True), {"temperature": 0.3}, 100)
    assert seen["url"] == "https://api.example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-abc"
    assert seen["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert seen["body"]["response_format"] == {"type": "json_object"} and seen["body"]["max_tokens"] == 100
    assert (r.text, r.input_tokens, r.output_tokens) == ("好", 12, 3)


def test_openai_compatible_error_classification():
    a = providers.OpenAICompatibleAdapter(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")))
    cfg = ProviderConfig("x", "openai_compatible", "https://api.example.test/v1", "k", 10, {})
    with pytest.raises(ProviderError) as e:
        a.complete(cfg, "m", _req(), {}, 10)
    assert e.value.code == "http_401" and not e.value.retryable


def test_gemini_request_shape():
    seen = {}

    def handle(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-goog-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
                                         "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1}})

    a = providers.GeminiAdapter(transport=httpx.MockTransport(handle))
    cfg = ProviderConfig("gemini", "gemini", None, "g-key", 10, {})
    r = a.complete(cfg, "some-model", _req(system="sys"), {}, 50)
    assert seen["url"].endswith("/models/some-model:generateContent") and seen["key"] == "g-key"
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"
    assert seen["body"]["generationConfig"]["maxOutputTokens"] == 50
    assert r.text == "ok" and r.input_tokens == 5


def test_anthropic_adapter_uses_sdk_shape_and_handles_refusal():
    calls = {}

    class FakeMessages:
        def __init__(self, stop="end_turn"):
            self.stop = stop

        def create(self, **kw):
            calls.update(kw)
            return SimpleNamespace(
                content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text="译文")],
                usage=SimpleNamespace(input_tokens=10, output_tokens=4, cache_read_input_tokens=0,
                                      cache_creation_input_tokens=0),
                model=kw["model"], stop_reason=self.stop)

    a = providers.AnthropicAdapter(client_factory=lambda cfg: SimpleNamespace(messages=FakeMessages()))
    cfg = ProviderConfig("anthropic", "anthropic", None, "k", 10, {})
    r = a.complete(cfg, "configured-model", _req(system="sys"), {"output_config": {"effort": "medium"}}, 300)
    assert calls["system"] == "sys" and calls["max_tokens"] == 300 and calls["output_config"] == {"effort": "medium"}
    assert "temperature" not in calls
    assert r.text == "译文" and r.output_tokens == 4
    a2 = providers.AnthropicAdapter(client_factory=lambda cfg: SimpleNamespace(messages=FakeMessages("refusal")))
    with pytest.raises(ProviderError) as e:
        a2.complete(cfg, "m", _req(), {}, 10)
    assert e.value.code == "refusal"


def test_live_switch_allows_real_adapter(monkeypatch):
    _setup(kinds=("openai_compatible",))
    monkeypatch.setenv("TEST_KEY", "sk-test")
    monkeypatch.setattr(get_settings(), "ai_live_calls_enabled", True)
    monkeypatch.setitem(providers.ADAPTERS, "openai_compatible", providers.OpenAICompatibleAdapter(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
            "choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 1000}}))))
    r = router.complete(_req())
    assert not r.is_mock and r.cost == pytest.approx(0.003)


def test_provider_api_never_returns_key(client):
    r = client.post("/api/ai/providers", json={"name": "real", "kind": "openai_compatible",
                                               "base_url": "https://api.example.test/v1", "api_key": "sk-secret-123456"})
    assert r.status_code == 201
    body = json.dumps(client.get("/api/ai/providers").json())
    assert "sk-secret-123456" not in body and '"api_key_stored": true' in body


def test_ai_test_endpoint_and_costs(client):
    r = client.post("/api/ai/test", json={"task_type": "qa", "prompt": "hello"})
    assert r.status_code == 200 and r.json()["is_mock"]
    assert client.get("/api/ai/costs?group_by=provider").json()[0]["calls"] == 1
    csv = client.get("/api/ai/costs.csv").text
    assert csv.splitlines()[0].startswith("created_at,status,provider")
