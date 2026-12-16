"""HY-MT stage 1: model types, dynamic family registry, OpenRouter import of Hy-MT2, MT guard. All offline."""
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import ProviderError
from app.models import AIEvent, AIModel, AIModelFamily, AIProvider, UsageLedger
from app.services.ai import families, registry
from app.services.ai import router as ai_router
from app.services.ai.base import AIMessage, AIRequest

# OpenRouter's public list shape: USD per token as strings; ids as OpenRouter names them
OR_LIST = {"data": [
    {"id": "tencent/hy-mt2-1.8b", "name": "Tencent: Hy-MT2-1.8B", "context_length": 8192,
     "pricing": {"prompt": "0.000000044", "completion": "0.000000177"}, "top_provider": {"max_completion_tokens": None},
     "supported_parameters": ["temperature", "top_p", "top_k", "repetition_penalty", "max_tokens"]},
    {"id": "tencent/hy-mt2-7b", "name": "Tencent: Hy-MT2-7B", "context_length": 8192,
     "pricing": {"prompt": "0.000000074", "completion": "0.000000295"}},
    {"id": "tencent/hy-mt2-30b-a3b", "name": "Tencent: Hy-MT2-30B-A3B", "context_length": 8192,
     "pricing": {"prompt": "0.000000074", "completion": "0.000000295"}},
    {"id": "deepseek/deepseek-v4.1-flash", "name": "DeepSeek V4.1 Flash", "context_length": 1000000,
     "pricing": {"prompt": "0.0000001", "completion": "0.0000004"}},
]}


def _or_transport(key_status=200):
    def handler(req: httpx.Request):
        if req.url.host == "openrouter.ai" and req.url.path == "/api/v1/models":
            if "authorization" in req.headers:
                return httpx.Response(key_status, json={"data": []})
            return httpx.Response(200, json=OR_LIST)
        return httpx.Response(404)
    return httpx.MockTransport(handler)


@pytest.fixture
def openrouter(seeded, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-SECRET")
    with session_scope() as db:
        pr = next(p for p in registry.PRESETS if p["key"] == "openrouter")
        p = AIProvider(name=pr["name"], kind=pr["kind"], base_url=pr["base_url"], api_key_env=pr["api_key_env"],
                       extra=pr["extra"], auth_type="bearer")
        db.add(p)
        db.flush()
        return p.id


def test_family_registry_is_data_and_detects_types(seeded):
    with session_scope() as db:
        keys = [f.key for f in families.list_families(db)]  # seeds an empty table from the data file
        for k in ("qwen", "deepseek", "kimi", "glm", "minimax", "doubao", "hunyuan", "hy-mt", "ernie", "stepfun",
                  "mistral", "gpt", "claude", "gemini", "mimo"):
            assert k in keys
        assert families.detect("tencent/hy-mt2-7b", None, db) == ("hy-mt", "machine_translation")
        assert families.detect("tencent/hunyuan-turbos", None, db) == ("hunyuan", "general_llm")
        assert families.detect("moonshotai/kimi-k3", None, db) == ("kimi", "general_llm")
        assert families.detect("qwen/qwen-mt-plus", None, db) == ("qwen", "machine_translation")
        assert families.detect("bytedance/doubao-seed-translation", None, db)[1] == "machine_translation"
        assert families.detect("unknown/model-x", None, db) == (None, "general_llm")
        # a family added by the admin is used at once: nothing is fixed in code
        families.upsert_family(db, {"key": "newvendor", "title": "New Vendor", "patterns": ["NewVendor-"]})
        assert families.detect("newvendor-ultra-2", None, db)[0] == "newvendor"
        # re-seeding keeps admin edits
        f = db.scalar(select(AIModelFamily).where(AIModelFamily.key == "qwen"))
        f.title = "Qwen edited"
        db.flush()
        assert "qwen" not in families.seed_families(db)["added"]
        assert db.scalar(select(AIModelFamily).where(AIModelFamily.key == "qwen")).title == "Qwen edited"


def test_mt_specs_match_official_facts():
    s = families.match_spec("tencent/hy-mt2-30b-a3b-20260521")
    assert s["key"] == "hy-mt2-30b-a3b" and s["template_set"] == "hy-mt2"
    assert s["context_window"] == 8192 and s["recommended_params"]["top_k"] == -1  # 30B-A3B sampling differs
    assert families.match_spec("tencent/Hy-MT2-7B")["recommended_params"]["top_k"] == 20
    assert families.match_spec("/models/Hy-MT3-1.8B-FP8")["template_set"] == "hy-mt3"
    assert families.match_spec("tencent/HY-MT1.5-7B")["context_window"] is None  # not stated by the authors
    ts = families.template_set("hy-mt2")
    assert ts["system_prompt"] is None
    zh = ts["templates"]["zh"]
    assert zh["default"].startswith("将以下文本翻译为{target_lang}，注意只需要输出翻译后的结果，不要额外解释")
    assert "{term_lines}" in zh["terminology"] and "{background_text}" in zh["context"]
    assert ts["language_names"]["zh"]["ru"] == "俄语" and ts["language_names"]["en"]["ru"] == "Russian"
    assert families.match_spec("qwen/qwen3.5-flash") is None


def test_openrouter_import_marks_hy_mt_as_machine_translation(openrouter):
    with session_scope() as db:
        p = db.get(AIProvider, openrouter)
        rm = registry.remote_models(db, p, "hy-mt", transport=_or_transport())
        assert {m["external_model_id"] for m in rm["models"]} == {"tencent/hy-mt2-1.8b", "tencent/hy-mt2-7b",
                                                                   "tencent/hy-mt2-30b-a3b"}
        assert {m["model_type"] for m in rm["models"]} == {"machine_translation"}
        assert p.connection_status == "ok" and "SECRET" not in str(rm)
        rep = registry.import_models(db, p, ["tencent/hy-mt2-1.8b", "tencent/hy-mt2-30b-a3b",
                                             "deepseek/deepseek-v4.1-flash", "tencent/hy-mt9"], by="test",
                                     transport=_or_transport())
        assert rep["not_offered"] == ["tencent/hy-mt9"]
        assert sorted(rep["machine_translation"]) == ["tencent/hy-mt2-1.8b", "tencent/hy-mt2-30b-a3b"]
        m = db.scalar(select(AIModel).where(AIModel.model_name == "tencent/hy-mt2-1.8b"))
        assert (m.model_type, m.model_family, m.spec_key, m.prompt_template_set) == (
            "machine_translation", "hy-mt", "hy-mt2-1.8b", "hy-mt2")
        assert m.enabled is False  # imported disabled, as every import
        assert (float(m.input_price_per_mtok), float(m.output_price_per_mtok)) == (0.044, 0.177)
        assert m.context_window == 8192 and m.max_output_tokens == 4096  # provider gave no max: authors' value
        d = db.scalar(select(AIModel).where(AIModel.model_name == "deepseek/deepseek-v4.1-flash"))
        assert (d.model_type, d.model_family, d.spec_key) == ("general_llm", "deepseek", None)


def test_mt_model_is_never_called_with_general_prompts(openrouter, monkeypatch):
    monkeypatch.setattr(ai_router, "get_settings", lambda: type("S", (), {
        "ai_live_calls_enabled": True, "ai_default_timeout_seconds": 30})())
    with session_scope() as db:
        p = AIProvider(name="mock-mt", kind="mock", is_mock=True)
        db.add(p)
        db.flush()
        m = AIModel(provider_id=p.id, model_name="tencent/hy-mt2-7b", model_type="machine_translation",
                    input_price_per_mtok=Decimal("0.074"), output_price_per_mtok=Decimal("0.295"), enabled=True)
        db.add(m)
        db.flush()
        mid = m.id
    with pytest.raises(ProviderError) as e:
        ai_router.complete_with_model(mid, AIRequest(task_type="translation_ru", system="You are a literary translator...",
                                                     messages=[AIMessage("user", "你好")]))
    assert "specialized MT adapter" in str(e.value)
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0
        assert db.scalar(select(AIEvent).where(AIEvent.kind == "mt_guard")) is not None
    # the adapter (stage 2) marks its requests; then the call goes through the usual ledger
    r = ai_router.complete_with_model(mid, AIRequest(task_type="translation_ru", adapter="mt",
                                                     messages=[AIMessage("user", "将以下文本翻译为俄语：你好")]))
    assert r.is_mock


def test_api_families_specs_routes_and_presets(client, monkeypatch):
    fams = client.get("/api/ai/families").json()
    assert any(f["key"] == "hy-mt" and "hy-mt" in f["mt_patterns"] for f in fams)
    r = client.post("/api/ai/families", json={"key": "acme", "title": "ACME", "patterns": ["acme-"]})
    assert r.status_code == 201
    assert client.post("/api/ai/families", json={"key": "acme", "title": "x", "patterns": ["a"]}).status_code == 400
    assert client.post("/api/ai/families", json={"key": "Bad Key", "title": "x", "patterns": ["a"]}).status_code == 400
    assert client.patch(f"/api/ai/families/{r.json()['id']}", json={"patterns": []}).status_code == 400
    assert "hy-mt3" in client.get("/api/ai/mt-specs").json()["template_sets"]
    presets = {p["key"]: p for p in client.get("/api/ai/provider-presets").json()}
    assert presets["openrouter"]["api_key_env"] == "OPENROUTER_API_KEY"
    assert presets["self_hosted"]["extra"]["self_hosted"] is True
    assert presets["direct:deepseek"]["base_url"] == "https://api.deepseek.com"
    assert "model_types" in client.get("/api/ai/meta").json()
    # a manual MT model: type and template set from the spec; it cannot enter a general task route
    pid = client.post("/api/ai/providers", json={"name": "My GPU", "kind": "openai_compatible",
                                                 "base_url": "http://gpu.internal:8000/v1", "auth_type": "none",
                                                 "extra": {"self_hosted": True}}).json()["id"]
    m = client.post("/api/ai/models", json={"provider_id": pid, "model_name": "tencent/Hy-MT3-7B", "enabled": False,
                                            "input_price_per_mtok": "0.01", "output_price_per_mtok": "0.02"}).json()
    assert (m["model_type"], m["prompt_template_set"], m["context_window"]) == ("machine_translation", "hy-mt3", 8192)
    r = client.put("/api/ai/routes", json={"task_type": "translation_ru", "primary_model_id": m["id"]})
    assert r.status_code == 400 and "MACHINE_TRANSLATION" in r.text
    bad = client.post("/api/ai/models", json={"provider_id": pid, "model_name": "x", "model_type": "nonsense"})
    assert bad.status_code == 400
    assert client.patch(f"/api/ai/models/{m['id']}", json={"prompt_template_set": "nope"}).status_code == 400
    rec = client.post("/api/ai/families/reclassify").json()
    assert isinstance(rec["changed"], list)
