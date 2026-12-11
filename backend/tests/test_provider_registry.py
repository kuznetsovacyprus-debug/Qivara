"""Translation Lab phase A: Provider Registry (free model-list calls only; no network, httpx.MockTransport)."""
import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import BudgetExceeded, ProviderError
from app.models import AIModel, AIProvider, Budget, UsageLedger
from app.services.ai import catalog, registry
from app.services.ai import router as ai_router
from app.services.ai.base import AIMessage, AIRequest, ProviderConfig
from app.services.ai.providers import auth_headers

ATLAS_LIST = {"code": 200, "data": [
    {"model": "zai-org/glm-test", "display_name": "GLM Test", "type": "Text", "display_console": True,
     "input_price": "0.2", "output_price": "0.8", "cache_price": "0.05", "context_length": 200000,
     "max_completion_tokens": 32000},
    {"model": "minimax/minimax-test", "display_name": "MiniMax Test", "type": "Text", "display_console": True},
    {"model": "qwen/qwen3.5-flash", "display_name": "Qwen3.5 Flash", "type": "Text", "display_console": True,
     "input_price": "0.1", "output_price": "0.4"},
    # Atlas's current shape: nested actual (discounted) price, camelCase limits
    {"model": "qwen/qwen3.8-max", "displayName": "Qwen3.8 Max", "type": "Text", "display_console": True,
     "price": {"original": {"input_price": "2", "output_price": "6"},
               "actual": {"input_price": "1.4", "output_price": "4.2", "cache_price": "0.14"}},
     "contextLength": 262144, "maxCompletionTokens": 65536},
]}


def _atlas_transport(key_status=200):
    def handler(req: httpx.Request):
        if req.url.host == "api.atlascloud.ai" and req.url.path == "/api/v1/models":
            return httpx.Response(200, json=ATLAS_LIST)
        if req.url.host == "api.atlascloud.ai" and req.url.path == "/v1/models":
            return httpx.Response(key_status, json={"data": []})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


@pytest.fixture
def atlas(seeded, monkeypatch):
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "atlas-SECRET")
    with session_scope() as db:
        catalog.seed_catalog(db)
        return db.scalar(select(AIProvider).where(AIProvider.name == "Atlas Cloud")).id


def test_connection_check_records_status_without_keys_or_cost(atlas, monkeypatch):
    with session_scope() as db:
        p = db.get(AIProvider, atlas)
        assert p.connection_status == "unknown" and p.auth_type == "bearer"
        out = registry.check_connection(db, p, transport=_atlas_transport())
        assert out["connection_status"] == "ok" and out["remote_model_count"] == 4 and out["last_connection_check"]
    with session_scope() as db:
        p = db.get(AIProvider, atlas)
        out = registry.check_connection(db, p, transport=_atlas_transport(key_status=401))
        assert out["connection_status"] == "key_rejected" and "SECRET" not in json.dumps(out)
    monkeypatch.delenv("ATLASCLOUD_API_KEY")
    with session_scope() as db:
        p = db.get(AIProvider, atlas)
        assert registry.check_connection(db, p, transport=_atlas_transport())["connection_status"] == "no_key"
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0


def test_remote_models_and_import_start_disabled(atlas):
    with session_scope() as db:
        p = db.get(AIProvider, atlas)
        rep = registry.remote_models(db, p, "glm,minimax,flash", transport=_atlas_transport())
        by = {m["external_model_id"]: m for m in rep["models"]}
        assert set(by) == {"zai-org/glm-test", "minimax/minimax-test", "qwen/qwen3.5-flash"}
        assert by["qwen/qwen3.5-flash"]["in_registry"] and not by["zai-org/glm-test"]["in_registry"]
        assert by["zai-org/glm-test"]["input_price_per_million"] == 0.2 and not by["minimax/minimax-test"]["priced"]
        imp = registry.import_models(db, p, ["zai-org/glm-test", "minimax/minimax-test", "qwen/qwen3.5-flash",
                                             "made-up/model"], by="test", transport=_atlas_transport())
    assert imp == {"imported": ["zai-org/glm-test", "minimax/minimax-test"], "already_present": ["qwen/qwen3.5-flash"],
                   "not_offered": ["made-up/model"], "unpriced": ["minimax/minimax-test"]}
    with session_scope() as db:
        glm = db.scalar(select(AIModel).where(AIModel.model_name == "zai-org/glm-test"))
        assert not glm.enabled and glm.input_price_per_mtok == Decimal("0.2") and glm.cached_input_price_per_mtok == Decimal("0.05")
        assert glm.context_window == 200000 and glm.max_output_tokens == 32000
        assert glm.price_source == "https://api.atlascloud.ai/api/v1/models" and glm.available
        mm = db.scalar(select(AIModel).where(AIModel.model_name == "minimax/minimax-test"))
        assert mm.input_price_per_mtok == 0 and "NO PRICE" in mm.availability_note and mm.price_source is None


def test_atlas_nested_actual_price_and_camelcase_limits(atlas):
    with session_scope() as db:
        rep = registry.remote_models(db, db.get(AIProvider, atlas), "3.8", transport=_atlas_transport())
    m = rep["models"][0]
    assert m["external_model_id"] == "qwen/qwen3.8-max" and m["priced"] and m["display_name"] == "Qwen3.8 Max"
    assert (m["input_price_per_million"], m["output_price_per_million"], m["cached_input_price"]) == (1.4, 4.2, 0.14)
    assert (m["context_window"], m["max_output_tokens"]) == (262144, 65536)


def test_router_refuses_unpriced_paid_model(atlas, monkeypatch):
    monkeypatch.setattr(ai_router, "get_settings", lambda: type("S", (), {
        "ai_live_calls_enabled": True, "ai_default_timeout_seconds": 30})())
    with session_scope() as db:
        p = db.get(AIProvider, atlas)
        m = AIModel(provider_id=p.id, model_name="vendor/unpriced", enabled=True)
        db.add(m)
        db.flush()
        mid = m.id
    with pytest.raises(ProviderError) as e:
        ai_router.complete_with_model(mid, AIRequest(task_type="qa", messages=[AIMessage("user", "hi")]))
    assert "no price in the catalog" in str(e.value)
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0  # refused before any reservation or call


def test_provider_budget_limits_only_that_provider(seeded):
    with session_scope() as db:
        ids = []
        for i in range(2):
            p = AIProvider(name=f"mock-p{i}", kind="mock", is_mock=True)
            db.add(p)
            db.flush()
            m = AIModel(provider_id=p.id, model_name=f"m{i}", input_price_per_mtok=Decimal(100),
                        output_price_per_mtok=Decimal(100))
            db.add(m)
            db.flush()
            ids.append(m.id)
        db.add(Budget(scope="provider", scope_value="mock-p0", period="day", limit_amount=Decimal("0.0001")))
    req = AIRequest(task_type="qa", messages=[AIMessage("user", "hello " * 50)], max_output_tokens=500)
    with pytest.raises(BudgetExceeded):
        ai_router.complete_with_model(ids[0], req)
    assert ai_router.complete_with_model(ids[1], req).is_mock  # another provider is not limited


def test_auth_types():
    cfg = ProviderConfig(name="x", kind="openai_compatible", base_url="https://x", api_key="K", timeout=5,
                         extra={"headers": {"X-Title": "Qivara"}})
    assert auth_headers(cfg) == {"Authorization": "Bearer K", "X-Title": "Qivara"}
    cfg.auth_type = "x-api-key"
    assert auth_headers(cfg)["x-api-key"] == "K" and "Authorization" not in auth_headers(cfg)
    cfg.auth_type = "none"
    assert auth_headers(cfg) == {"X-Title": "Qivara"}


def test_openrouter_style_prices_are_converted_per_million():
    from app.services.ai.providers import list_models

    def handler(req):
        return httpx.Response(200, json={"data": [
            {"id": "vendor/model-a", "name": "Model A", "context_length": 131072,
             "pricing": {"prompt": "0.0000002", "completion": "0.0000008"},
             "top_provider": {"max_completion_tokens": 16384}}]})
    cfg = ProviderConfig(name="OpenRouter", kind="openai_compatible", base_url="https://openrouter.ai/api/v1",
                         api_key=None, timeout=5, extra={"public_models_url": "https://openrouter.ai/api/v1/models"})
    m = list_models("openai_compatible", cfg, transport=httpx.MockTransport(handler))[0]
    assert (m["input"], m["output"], m["max_output_tokens"]) == (0.2, 0.8, 16384)


def test_provider_api(client, monkeypatch):
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "atlas-SECRET")
    from app.services.ai import providers

    real = providers.list_models
    monkeypatch.setattr(providers, "list_models",
                        lambda kind, cfg, transport=None: real(kind, cfg, transport=_atlas_transport()))
    client.post("/api/ai/catalog/seed")
    assert [x["key"] for x in client.get("/api/ai/provider-presets").json()][:2] == ["atlas_cloud", "openrouter"]
    pid = next(p["id"] for p in client.get("/api/ai/providers").json() if p["name"] == "Atlas Cloud")
    st = client.post(f"/api/ai/providers/{pid}/check").json()
    assert st["connection_status"] == "ok"
    rm = client.get(f"/api/ai/providers/{pid}/remote-models", params={"match": "glm"}).json()
    assert [m["external_model_id"] for m in rm["models"]] == ["zai-org/glm-test"]
    imp = client.post(f"/api/ai/providers/{pid}/import-models",
                      json={"external_model_ids": ["zai-org/glm-test", "minimax/minimax-test"]}).json()
    assert imp["imported"] == ["zai-org/glm-test", "minimax/minimax-test"]
    models = {m["model_name"]: m for m in client.get("/api/ai/models").json()}
    r = client.patch(f"/api/ai/models/{models['minimax/minimax-test']['id']}", json={"enabled": True})
    assert r.status_code == 400  # no price -> cannot be enabled
    r = client.patch(f"/api/ai/models/{models['minimax/minimax-test']['id']}",
                     json={"enabled": True, "input_price_per_mtok": 0.3, "output_price_per_mtok": 1.2})
    assert r.status_code == 200 and r.json()["enabled"]
    assert client.patch(f"/api/ai/providers/{pid}", json={"auth_type": "weird"}).status_code == 400
    r = client.patch(f"/api/ai/providers/{pid}", json={"rate_limits": {"requests_per_minute": 60},
                                                       "data_policy": {"trains_on_prompts": False, "checked_on": "2026-12-11"}})
    assert r.json()["rate_limits"] == {"requests_per_minute": 60} and "SECRET" not in r.text
    assert client.post("/api/ai/budgets", json={"scope": "provider", "scope_value": "Atlas Cloud", "period": "day",
                                                "limit_amount": 1}).status_code == 201
