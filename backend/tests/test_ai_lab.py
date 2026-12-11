"""AI Model Router extras and AI Benchmark Lab (no network: provider lists via httpx.MockTransport, mock AI)."""
import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
from sqlalchemy import select

from app.core.db import session_scope
from app.models import (
    AIModel,
    AIProfile,
    AIPromptVersion,
    AIProvider,
    AITaskRoute,
    BenchmarkResult,
    BenchmarkRun,
    UsageLedger,
)
from app.models.ai import TASK_TYPES
from app.services.ai import benchmark, catalog
from app.services.ai import router as ai_router
from app.services.ai.base import AIMessage, AIRequest
from app.services.ai.pricing import effective_prices
from app.services.ai.providers import register_mock_responder
from tests import translation_mock
from tests.conftest import run_jobs
from tests.test_story_intelligence import _import_and_analyse
from tests.test_translation import _ch, mock_translator  # noqa: F401

PEAK = {"peak": {"utc_windows": [["01:00", "04:00"], ["06:00", "10:00"]], "weekdays": [0, 1, 2, 3, 4], "multiplier": 2}}


def test_price_rules_peak_hours_and_tiers():
    mon_peak = datetime(2026, 12, 7, 2, 30, tzinfo=UTC)
    mon_off = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    sat_peak_time = datetime(2026, 12, 12, 2, 30, tzinfo=UTC)
    assert effective_prices(Decimal("0.15"), Decimal("0.6"), Decimal("0.003"), PEAK, 100, mon_peak) == \
        (Decimal("0.30"), Decimal("1.2"), Decimal("0.006"))
    assert effective_prices(Decimal("0.15"), Decimal("0.6"), None, PEAK, 100, mon_off)[0] == Decimal("0.15")
    assert effective_prices(Decimal("0.15"), Decimal("0.6"), None, PEAK, 100, sat_peak_time)[0] == Decimal("0.15")
    tiers = {"tiers": [{"max_input_tokens": 256000, "input": 0.4, "output": 1.6}, {"max_input_tokens": 1000000, "input": 1.2, "output": 4.8}]}
    assert effective_prices(0.4, 1.6, None, tiers, 300000)[:2] == (1.2, 4.8)  # the whole request at the higher tier


def test_catalog_profiles_and_routing(seeded):
    with session_scope() as db:
        s1 = catalog.seed_catalog(db)
    with session_scope() as db:
        s2 = catalog.seed_catalog(db)
        assert s1["models_added"] == 19 and s2["models_added"] == 0 and s2["models_repriced"] == 0
        assert {p.name for p in db.scalars(select(AIProfile))} == {"economy", "balanced", "premium"}
        for p in db.scalars(select(AIProfile)):
            assert set(p.routes) == set(TASK_TYPES) and all(r["fallbacks"] for r in p.routes.values())
        catalog.apply_profile(db, "balanced", "owner")
    with session_scope() as db:
        names = {m.id: m.model_name for m in db.scalars(select(AIModel))}
        routes = {r.task_type: r for r in db.scalars(select(AITaskRoute))}
        # the owner's Atlas Cloud configuration (translation/edit switched to DeepSeek V4.1 Flash on 2026-12-11)
        assert names[routes["translation_ru"].primary_model_id] == "deepseek-ai/deepseek-v4.1-flash"
        assert names[routes["edit_en"].primary_model_id] == "deepseek-ai/deepseek-v4.1-flash"
        assert names[__import__("uuid").UUID(routes["translation_en"].fallback_model_ids[0])] == "qwen/qwen3.7-plus"
        assert names[routes["analysis"].primary_model_id] == "qwen/qwen3.5-flash"
        assert names[routes["glossary"].primary_model_id] == "qwen/qwen3.5-flash"
        assert names[routes["plot_analysis"].primary_model_id] == "qwen/qwen3.6-plus"
        assert names[routes["qa"].primary_model_id] == "qwen/qwen3.7-plus"  # QA never on the translator's model
        assert names[__import__("uuid").UUID(routes["translation_ru"].fallback_model_ids[-1])] == "qwen/qwen3.8-max"
        assert routes["translation_ru"].reasoning == "off" and routes["plot_analysis"].reasoning == "on"
        at = db.scalar(select(AIProvider).where(AIProvider.name == "Atlas Cloud"))
        assert at.api_key_env == "ATLASCLOUD_API_KEY" and at.base_url == "https://api.atlascloud.ai/v1"
        assert db.scalar(select(AIProfile).where(AIProfile.is_active.is_(True))).name == "balanced"
        ds = db.scalar(select(AIProvider).where(AIProvider.name == "DeepSeek"))
        assert ds.api_key_env == "DEEPSEEK_API_KEY" and ds.api_key_enc is None  # keys stay on the server


def _transport():
    def handler(req: httpx.Request):
        host = req.url.host
        if host == "api.deepseek.com":
            assert req.headers["authorization"] == "Bearer sk-SECRET-deepseek"
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]})
        if host == "api.anthropic.com":
            if req.url.params.get("after_id"):
                return httpx.Response(200, json={"data": [{"id": "claude-haiku-5-5"}], "has_more": False})
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5", "max_input_tokens": 1000000}],
                                             "has_more": True, "last_id": "claude-sonnet-5-5"})
        if host == "api.atlascloud.ai" and req.url.path == "/api/v1/models":
            assert "authorization" not in req.headers  # the public catalog needs no key
            return httpx.Response(200, json={"code": 200, "data": [
                {"model": "qwen/qwen3.7-plus-1201", "display_name": "Qwen3.7 Plus", "type": "Text", "display_console": True,
                 "input_price": "0.38", "output_price": "1.5", "cache_price": "0.04", "context_length": 1000000},
                {"model": "qwen/qwen3.5-flash", "display_name": "Qwen3.5 Flash", "type": "Text", "display_console": True,
                 "input_price": "0.1", "output_price": "0.4"},
                {"model": "deepseek-ai/deepseek-v4.1-flash", "display_name": "DeepSeek V4.1 Flash", "type": "Text",
                 "display_console": True, "input_price": "0.3", "output_price": "1.2", "cache_price": "0.03"},
                {"model": "alibaba/wan-3.0/text-to-video", "type": "Video", "display_console": True}]})
        if host == "api.atlascloud.ai" and req.url.path == "/v1/models":
            assert req.headers["authorization"] == "Bearer atlas-SECRET"
            return httpx.Response(200, json={"data": []})
        if host == "generativelanguage.googleapis.com":
            return httpx.Response(401, json={"error": {"message": "API key not valid"}})
        return httpx.Response(404, text="unexpected")
    return httpx.MockTransport(handler)


def test_availability_check_is_free_and_never_shows_keys(seeded, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-SECRET-deepseek")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-SECRET")
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "atlas-SECRET")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    with session_scope() as db:
        catalog.seed_catalog(db)
    with session_scope() as db:
        rep = catalog.check_availability(db, transport=_transport())
    assert "SECRET" not in json.dumps(rep)
    by = {p["provider"]: p for p in rep["providers"]}
    assert by["DeepSeek"]["ok"] and {m["model_name"]: m["available"] for m in by["DeepSeek"]["models"]} == \
        {"deepseek-flash": True, "deepseek-v4-pro": True}
    ant = {m["model_name"]: m["available"] for m in by["Anthropic"]["models"]}
    assert ant == {"claude-haiku-5-5": True, "claude-sonnet-5-5": True, "claude-opus-5-5": False}
    assert not by["Google Gemini"]["ok"] and by["Google Gemini"]["error"].startswith("http_401")
    assert not by["OpenAI"]["key_configured"] and by["OpenAI"]["error"].startswith("no_key")
    atlas = {m["model_name"]: m for m in by["Atlas Cloud"]["models"]}
    assert by["Atlas Cloud"]["key_check"] == "valid"
    assert by["Atlas Cloud"]["renamed"] == [{"from": "qwen/qwen3.7-plus", "to": "qwen/qwen3.7-plus-1201"}]
    plus = atlas["qwen/qwen3.7-plus-1201"]
    assert plus["available"] and plus["input"] == 0.38 and plus["cached"] == 0.04  # live gateway price
    assert atlas["qwen/qwen3.5-flash"]["available"] and not atlas["qwen/qwen3.8-max"]["available"]
    with session_scope() as db:
        assert db.query(UsageLedger).count() == 0  # nothing generated, nothing billed


def _mock_models(db, n=2, fail_first=False):
    ids = []
    for i in range(n):
        p = AIProvider(name=f"mock-{i}", kind="mock", is_mock=True,
                       extra={"fail_with_status": 503} if fail_first and i == 0 else {})
        db.add(p)
        db.flush()
        m = AIModel(provider_id=p.id, model_name=f"mock-model-{i}", input_price_per_mtok=Decimal(1 + i),
                    output_price_per_mtok=Decimal(2 + i), cached_input_price_per_mtok=Decimal("0.1"))
        db.add(m)
        db.flush()
        ids.append(m.id)
    return ids


def test_fallback_and_ledger_detail(seeded):
    register_mock_responder("summary", lambda req: "ok")
    with session_scope() as db:
        a, b = _mock_models(db, 2, fail_first=True)
        r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == "summary"))
        r.primary_model_id, r.fallback_model_ids = a, [str(b)]
    resp = ai_router.complete(AIRequest(task_type="summary", system="sys v1", messages=[AIMessage("user", "x")],
                                        prompt_version="sum-1"))
    assert resp.text == "ok"
    with session_scope() as db:
        rows = db.scalars(select(UsageLedger).order_by(UsageLedger.fallback_index, UsageLedger.attempt)).all()
        assert [(x.status, x.fallback_index, x.attempt, x.purpose) for x in rows] == [
            ("failed", 0, 0, "production"), ("failed", 0, 1, "production"), ("failed", 0, 2, "production"),
            ("settled", 1, 0, "production")]  # phase B: retries of the same model are rows of their own
        assert rows[1].first_attempt_id == rows[0].id and rows[1].error_type == "http_503"
        assert rows[-1].cached_input_tokens == 0 and rows[-1].actual_cost > 0  # price snapshot on every row
        assert rows[-1].price_snapshot["input"] and rows[-1].price_snapshot["output"]
        pv = db.scalar(select(AIPromptVersion).where(AIPromptVersion.task_type == "summary"))
        assert pv.prompt_version == "sum-1" and pv.system_text == "sys v1" and pv.uses == 1


def test_benchmark_waits_for_approval_then_compares_models(seeded, mock_translator):  # noqa: F811
    nid = _import_and_analyse()
    ch1 = _ch(nid, 1)

    def judge(req):
        letters = json.loads(req.messages[0].content.split("<untrusted_translations>\n")[1].split("\n</untrusted_translations>")[0])
        return json.dumps({"scores": {k: {"accuracy": 8, "literary": 7, "style": 7, "names": 9, "terminology": 8,
                                          "completeness": 10, "notes": "ok"} for k in letters}})
    register_mock_responder("qa", judge)
    with session_scope() as db:
        a, b, j = _mock_models(db, 3)
        run = benchmark.create_run(db, name="t", locales=["ru"], model_ids=[a, b], chapter_ids=[ch1.id], custom_text=None,
                                   include_edit=True, judge_model_id=j, by="op")
        assert run.status == "awaiting_approval" and run.estimated_cost > 0
        assert set(run.estimate_details["per_model"]) == {str(a), str(b)}
        rid = run.id
    run_jobs()
    with session_scope() as db:
        assert db.query(UsageLedger).filter_by(purpose="benchmark").count() == 0  # nothing before approval
        benchmark.approve(db, db.get(BenchmarkRun, rid), "owner")
    run_jobs()
    with session_scope() as db:
        run = db.get(BenchmarkRun, rid)
        assert run.status == "completed", run.error
        res = db.scalars(select(BenchmarkResult).where(BenchmarkResult.run_id == rid)).all()
        assert len(res) == 2 and all(r.status == "done" for r in res)
        for r in res:
            assert r.metrics["missing_blocks"] == 0 and r.metrics["calls"] == 2 and r.metrics["cost_per_1000_chars"] > 0
            assert r.judge_scores["accuracy"] == 8 and r.final_blocks
        models = run.summary["models"]
        assert {m["model_name"] for m in models} == {"mock-model-0", "mock-model-1"}
        assert models[0]["cost_per_chapter"] < models[1]["cost_per_chapter"]  # model 1 is priced higher
        assert db.query(UsageLedger).filter_by(purpose="benchmark").count() == 5  # 2 x (draft + edit) + judge
        benchmark.set_manual_scores(db, res[0].id, {"literary": 9, "accuracy": 11}, "editor")
        assert res[0].manual_scores == {"literary": 9}  # out-of-range values are ignored


def test_ai_lab_api(client, mock_translator, monkeypatch):  # noqa: F811
    from app.core.errors import ProviderError
    from app.services.ai import providers

    def offline(kind, cfg, transport=None):
        raise ProviderError("offline test", code="network")

    monkeypatch.setattr(providers, "list_models", offline)  # tests never reach real providers
    for k in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("ATLASCLOUD_API_KEY", raising=False)
    assert client.post("/api/ai/catalog/seed").json()["models_added"] == 19
    cat = client.get("/api/ai/catalog").json()
    assert any(m["model_name"] == "deepseek-flash" and m["price_rules"].get("peak") for m in cat["models"])
    chk = client.post("/api/ai/availability-check").json()
    assert all(not p["key_configured"] for p in chk["providers"])
    profs = client.get("/api/ai/profiles").json()
    assert [p["name"] for p in profs] == ["balanced", "economy", "premium"]
    assert client.post("/api/ai/profiles/economy/apply").json()["profile"] == "economy"
    nid = _import_and_analyse()
    ch = _ch(nid, 1)
    with session_scope() as db:
        mids = [str(x) for x in _mock_models(db, 2)]
    r = client.post("/api/ai/benchmarks", json={"name": "api", "locales": ["en"], "model_ids": mids,
                                                "chapter_ids": [str(ch.id)], "include_edit": False})
    assert r.status_code == 201 and r.json()["status"] == "awaiting_approval"
    rid = r.json()["id"]
    assert client.post(f"/api/ai/benchmarks/{rid}/approve").status_code == 200
    run_jobs()
    d = client.get(f"/api/ai/benchmarks/{rid}").json()
    assert d["status"] == "completed" and len(d["results"]) == 2 and d["sources"][0]["blocks"]
    assert client.get("/api/ai/model-history").status_code == 200
    assert client.get("/api/ai/prompt-versions").json()
    assert isinstance(client.get("/api/ai/costs/novels").json(), list)
    assert client.get(f"/api/ai/costs/novels/{nid}/chapters").json()["novel_id"] == str(nid)
    assert translation_mock.PROMPTS  # the benchmark used the production translation prompt


def test_reasoning_switch_reaches_the_request(seeded, monkeypatch):
    from app.services.ai import providers

    seen = {}
    orig = providers.ADAPTERS["mock"].complete

    def spy(cfg, model_name, req, params, max_tokens):
        seen.update(params)
        return orig(cfg, model_name, req, params, max_tokens)

    monkeypatch.setattr(providers.ADAPTERS["mock"], "complete", spy)
    with session_scope() as db:
        (mid,) = _mock_models(db, 1)
        db.get(AIModel, mid).reasoning_params = {"off": {"enable_thinking": False}, "on": {"enable_thinking": True}}
        r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == "seo"))
        r.primary_model_id, r.fallback_model_ids, r.reasoning = mid, [], "off"
    ai_router.complete(AIRequest(task_type="seo", messages=[AIMessage("user", "x")]))
    assert seen == {"enable_thinking": False}
    seen.clear()
    ai_router.complete(AIRequest(task_type="seo", messages=[AIMessage("user", "x")], reasoning="on"))
    assert seen == {"enable_thinking": True}
    seen.clear()
    with session_scope() as db:
        db.get(AIModel, mid).reasoning_params = {}  # a model without a switch runs unchanged
    ai_router.complete(AIRequest(task_type="seo", messages=[AIMessage("user", "x")]))
    assert seen == {}


def test_reasoning_reserve_and_empty_output_falls_back(seeded, monkeypatch):
    from app.services.ai import providers
    from app.services.ai.base import AIResponse

    seen = []

    def fake(cfg, model_name, req, params, max_tokens):
        seen.append((model_name, max_tokens))
        text = "" if model_name == "mock-model-0" else "answer"  # model 0 spends everything on thinking
        return AIResponse(text=text, input_tokens=10, output_tokens=max_tokens, model_name=model_name,
                          provider_name=cfg.name)

    monkeypatch.setattr(providers.ADAPTERS["mock"], "complete", fake)
    with session_scope() as db:
        a, b = _mock_models(db, 2)
        for mid in (a, b):
            m = db.get(AIModel, mid)
            m.reasoning_params, m.max_output_tokens = {"on": {"enable_thinking": True}}, 64000
        r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == "seo"))
        r.primary_model_id, r.fallback_model_ids, r.reasoning, r.max_output_tokens = a, [str(b)], "on", None
    resp = ai_router.complete(AIRequest(task_type="seo", messages=[AIMessage("user", "x")], max_output_tokens=2000))
    assert resp.text == "answer" and seen == [("mock-model-0", 2000 + ai_router.REASONING_RESERVE_TOKENS),
                                             ("mock-model-1", 2000 + ai_router.REASONING_RESERVE_TOKENS)]
    with session_scope() as db:
        rows = db.scalars(select(UsageLedger).order_by(UsageLedger.created_at)).all()
        assert rows[0].status == "settled" and rows[0].actual_cost > 0 and rows[0].error.startswith("empty_output")


def test_knowledge_state_insert_is_race_safe(seeded):
    from app.models import Novel
    from app.services.knowledge import memory

    with session_scope() as db:
        n = Novel(source_id=seeded["source_id"], source_url="https://novel-fixture.test/book/9/index.html")
        db.add(n)
        db.flush()
        nid = n.id
    with session_scope() as db1, session_scope() as db2:
        memory.state(db1, nid)
        db1.commit()
        ks = memory.state(db2, nid)  # second creator finds the row instead of failing
        assert ks.novel_id == nid


def test_benchmark_repairs_missing_blocks_and_counts_empty_output(seeded, mock_translator):  # noqa: F811
    nid = _import_and_analyse()
    ch1 = _ch(nid, 1)
    register_mock_responder("qa", lambda req: "{}")  # judge gives nothing: recorded, not silent
    with session_scope() as db:
        a, b = _mock_models(db, 2)
        run = benchmark.create_run(db, name="t", locales=["ru"], model_ids=[a, b], chapter_ids=[ch1.id], custom_text=None,
                                   include_edit=True, judge_model_id=a, by="op")
        benchmark.approve(db, run, "owner")
        rid = run.id
    translation_mock.MISBEHAVE["drop_block"] = 1
    from app.services.ai import providers

    real = providers.ADAPTERS["mock"].complete

    def complete(cfg, model_name, req, params, max_tokens):
        r = real(cfg, model_name, req, params, max_tokens)
        if model_name == "mock-model-1" and req.task_type == "translation_ru":
            r.text = ""
        return r

    try:
        providers.ADAPTERS["mock"].complete = complete
        run_jobs()
    finally:
        providers.ADAPTERS["mock"].complete = real
        translation_mock.MISBEHAVE.clear()
    with session_scope() as db:
        res = {r.model_name: r for r in db.scalars(select(BenchmarkResult).where(BenchmarkResult.run_id == rid)).all()}
        good, bad = res["mock-model-0"], res["mock-model-1"]
        assert good.status == "done" and good.metrics["draft_missing"] == 1 and good.metrics["repair_calls"] == 1
        assert good.metrics["missing_blocks"] == 0 and good.metrics["calls"] == 3
        assert bad.status == "failed" and "empty_output" in bad.error
        assert bad.metrics["missing_blocks"] == bad.metrics["blocks"] > 0
        assert bad.cost > 0 and bad.metrics["chapter_cost"] > 0  # the paid empty call is counted
        assert "judge_error" in good.judge_scores
