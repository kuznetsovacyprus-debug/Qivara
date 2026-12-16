"""Stage 2: Translation Engine (capability registry, segmentation, Hy-MT templates, adapters, jobs). Mock endpoints
only: a fake MT endpoint and a fake general LLM answer through the real AI Router (ledger, budgets, kill switch)."""
import json
import re
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.core.errors import AIHeld, ProviderError
from app.models import AIModel, AIProvider, TranslationChunk, TranslationJob, TranslationRevision, UsageLedger
from app.services import settings_store
from app.services.ai import providers, registry
from app.services.ai.base import AIResponse
from app.services.ai.pricing import estimate_tokens
from app.services.translation.engine import capabilities, domain, jobs, quality
from app.services.translation.engine.adapters import MachineTranslationAdapter, filter_params
from app.services.translation.engine.segments import (
    Budget,
    assemble,
    classify,
    from_blocks,
    plan_chunks,
    split_long,
)
from tests.test_model_families_mt import _or_transport
from tests.test_translation import mock_translator  # noqa: F401, F811  (fixture)

HAN = re.compile(r"[一-鿿]")


def fake_translate(zh: str, lang: str) -> str:
    """Deterministic stand-in: one Latin/Cyrillic word per 2 source characters, terms replaced first."""
    word = "слово" if lang == "ru" else "word"
    n = max(1, len(HAN.findall(zh)) // 2)
    return " ".join([word] * n) + "."


class FakeEndpoint(providers.ProviderAdapter):
    """Answers like an MT endpoint (plain text) or a general LLM (segments JSON); can be told to misbehave."""

    kind = "mock"
    is_mock = True

    def __init__(self):
        self.requests = []
        self.behave = {}

    def complete(self, cfg, model_name, req, body_params, max_tokens):
        self.requests.append({"model": model_name, "system": req.system, "user": req.messages[0].content,
                              "params": dict(body_params), "max_tokens": max_tokens, "adapter": req.adapter})
        lang = req.locale or "ru"
        user = req.messages[0].content
        b = self.behave
        if b.get("overflow_over") and estimate_tokens(user) > b["overflow_over"]:
            raise providers._http_error(cfg.name, 400, "This model's maximum context length is exceeded (context window)")
        stop = "stop"
        if req.adapter == "mt":
            src = (user.split("【待翻译文本】\n", 1)[-1] if "【待翻译文本】\n" in user
                   else user.split("：\n\n", 1)[-1] if "：\n\n" in user else user.rsplit("\n", 1)[-1])
            paras = [p for p in re.split(r"\n\s*\n", src) if p.strip()]
            out = [fake_translate(p, lang) for p in paras]
            if b.get("merge_paragraphs") and len(out) > 1:
                out = [" ".join(out)]
            if b.get("leave_chinese_for") and model_name == b["leave_chinese_for"]:
                out = [o + " 林墨" for o in out]
            if b.get("truncate_over") and len(paras) > b["truncate_over"]:
                out, stop = out[:1], "length"
            text = "\n\n".join(out)
        else:
            m = re.search(r"<untrusted_segments>\n(.*)\n</untrusted_segments>", user, re.S)
            segs = json.loads(m.group(1))
            text = json.dumps({"segments": [{"block_id": s["block_id"], "text": fake_translate(s["text"], lang)}
                                            for s in segs]}, ensure_ascii=False)
        return AIResponse(text=text, input_tokens=estimate_tokens(user), output_tokens=estimate_tokens(text),
                          model_name=model_name, provider_name=cfg.name, stop_reason=stop, latency_ms=3, is_mock=True)


@pytest.fixture
def endpoint(seeded, monkeypatch):
    fe = FakeEndpoint()
    monkeypatch.setitem(providers.ADAPTERS, "mock", fe)
    with session_scope() as db:
        p = AIProvider(name="mock-endpoint", kind="mock", is_mock=True, extra={"self_hosted": True}, base_url="http://gpu.test/v1")
        db.add(p)
        db.flush()
        ids = {}
        for name, mtype, tset in (("tencent/hy-mt2-7b", "machine_translation", "hy-mt2"),
                                  ("tencent/hy-mt3-30b-a3b", "machine_translation", "hy-mt3"),
                                  ("tencent/HY-MT1.5-7B", "machine_translation", "hy-mt1.5"),
                                  ("deepseek/deepseek-v4.1-flash", "general_llm", None)):
            m = AIModel(provider_id=p.id, model_name=name, model_type=mtype, prompt_template_set=tset,
                        input_price_per_mtok=Decimal("0.074"), output_price_per_mtok=Decimal("0.295"),
                        context_window=8192 if mtype == "machine_translation" else 128000,
                        max_output_tokens=4096 if mtype == "machine_translation" else 8192, enabled=True)
            db.add(m)
            db.flush()
            capabilities.seed_from_sources(db, m, None, by="test")
            ids[name] = m.id
    fe.ids = ids
    return fe


SEGS = [{"id": "p1", "text": "第一章 青岚"}, {"id": "p2", "text": "林墨站在山门前，望着远处的云海，心中暗暗发誓。"},
        {"id": "p3", "text": "“师兄，你真的要走吗？”小师妹拉着他的衣袖问道。"}, {"id": "p4", "text": "* * *"},
        {"id": "p5", "text": "他没有回答，只是轻轻点了点头，然后转身走下了石阶。"}, {"id": "p6", "text": ""}]
TERMS = [{"source": "林墨", "target": "Линь Мо"}, {"source": "青岚", "target": "Цинлань"}]


# ---------------------------------------------------------------- capability registry

def test_capabilities_by_endpoint_with_status(openrouter_imported):
    with session_scope() as db:
        m = db.scalar(select(AIModel).where(AIModel.model_name == "tencent/hy-mt2-7b"))
        caps = capabilities.resolve(db, m)
        assert caps["context_window"] == {**caps["context_window"], "value": 8192, "status": "confirmed"}
        assert sorted(caps["sampling_params"]["value"]) == ["max_tokens", "stop", "temperature"]  # OpenRouter: no top_k
        assert caps["sampling_params"]["status"] == "confirmed"
        assert caps["terminology"]["status"] == "declared" and caps["terminology"]["value"] is True
        assert caps["system_prompt"]["value"] is False  # Hy-MT has no system prompt
        assert caps["license"]["status"] == "unverified"
        # a weaker source never overwrites a stronger one; a person can set anything with its source
        capabilities.set_capability(db, m, "context_window", 4096, "declared", "x", "t", only_if_stronger=True)
        assert capabilities.resolve(db, m)["context_window"]["value"] == 8192
        capabilities.set_capability(db, m, "commercial_use", "allowed with attribution", "declared",
                                    "https://github.com/Tencent-Hunyuan/Hy-MT2/blob/main/LICENSE.txt", "owner")
        assert capabilities.resolve(db, m)["commercial_use"]["status"] == "declared"


@pytest.fixture
def openrouter_imported(seeded, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-SECRET")
    with session_scope() as db:
        pr = next(p for p in registry.PRESETS if p["key"] == "openrouter")
        p = AIProvider(name=pr["name"], kind=pr["kind"], base_url=pr["base_url"], api_key_env=pr["api_key_env"],
                       extra=pr["extra"], auth_type="bearer")
        db.add(p)
        db.flush()
        from tests import test_model_families_mt as t1

        monkeypatch.setitem(t1.OR_LIST["data"][1], "supported_parameters",
                            ["max_tokens", "temperature", "stop", "response_format"])
        monkeypatch.setitem(t1.OR_LIST["data"][1], "top_provider", {"max_completion_tokens": 4096})
        registry.import_models(db, p, ["tencent/hy-mt2-7b"], by="test", transport=_or_transport())


def test_limits_are_not_copied_across_generations(endpoint):
    with session_scope() as db:
        m15 = db.get(AIModel, endpoint.ids["tencent/HY-MT1.5-7B"])
        caps = capabilities.resolve(db, m15)
        # HY-MT1.5: the authors state no context size; the registry keeps the model row's value as unverified
        assert caps["context_window"]["status"] == "unverified"
        m3 = db.get(AIModel, endpoint.ids["tencent/hy-mt3-30b-a3b"])
        assert capabilities.resolve(db, m3)["context_window"]["status"] == "declared"


# ---------------------------------------------------------------- segmentation

def test_segments_keep_ids_kinds_and_structure():
    segs = from_blocks(SEGS)
    assert [s.kind for s in segs] == ["heading", "paragraph", "dialogue", "separator", "paragraph", "blank"]
    long = from_blocks([{"id": "x", "text": "他走了。" * 400}])[0]
    parts = split_long(long, 100)
    assert len(parts) > 5 and all(p.tokens <= 100 for p in parts) and parts[0].id == "x#1"
    assert "".join(p.text for p in parts) == long.text  # nothing lost
    b = Budget(context_window=8192, max_output_tokens=4096, output_ratio=2.0, overhead_tokens=600)
    assert b.source_limit() <= 4096 / 2.3 and b.source_limit() > 1000
    chunks = plan_chunks(from_blocks(SEGS + [{"id": "x", "text": "他走了。" * 900}]), b)
    assert all(c.tokens <= b.source_limit() for c in chunks)
    assert "p4" not in [i for c in chunks for i in c.ids]  # separators are not sent
    out = assemble(segs + [long], {"p1": "Глава", "p2": "a", "p3": "b", "p5": "c", "x#2": "second", "x#1": "first"})
    assert list(out) == ["p1", "p2", "p3", "p4", "p5", "p6", "x"]
    assert out["p4"] == "* * *" and out["x"] == "first second"
    assert classify("「你好」") == "dialogue"
    nested = assemble([long], {"x#10": "j", "x#2.2": "c", "x#1": "a", "x#2.1": "b"})
    assert nested["x"] == "a b c j"  # runtime splits of a part keep their order


# ---------------------------------------------------------------- templates

def test_hy_mt_templates_are_the_official_ones():
    from app.services.ai import families

    a = MachineTranslationAdapter()
    t2 = families.template_set("hy-mt2")
    txt = a.render(t2, "terminology", "zh", "ru", "林墨笑了。", TERMS[:1], "")
    assert txt == "参考下面的翻译：\n林墨 翻译成 Линь Мо\n将以下文本翻译为俄语，注意只需要输出翻译后的结果，不要额外解释：\n\n林墨笑了。"
    assert a.render(t2, "default", "zh", "en", "你好", [], "") == \
        "将以下文本翻译为英语，注意只需要输出翻译后的结果，不要额外解释：\n\n你好"
    ctx = a.render(t2, "context", "zh", "ru", "他笑了。", [], "林墨是剑修。")
    assert ctx.startswith("【背景信息】\n林墨是剑修。\n\n请结合背景信息将以下文本翻译为俄语。")
    t15 = families.template_set("hy-mt1.5")
    c15 = a.render(t15, "context", "zh", "en", "他笑了。", [], "上文")
    assert c15 == "上文\n参考上面的信息，把下面的文本翻译成英语，注意不需要翻译上文，也不要额外解释：\n他笑了。\n"
    assert a.choose_mode(t2, TERMS, "ctx", {}) == "terminology"
    assert a.choose_mode(t2, [], "ctx", {}) == "context"
    assert a.choose_mode(t2, TERMS, "ctx", {"compose_terminology_context": True}) == "terminology+context"
    assert filter_params({"temperature": 0.7, "top_k": 20}, ["temperature", "max_tokens"]) == ({"temperature": 0.7}, ["top_k"])


def test_domain_profiles_only_literary():
    assert domain.get("literary").name == "literary"
    with pytest.raises(Exception, match="roadmap"):
        domain.get("legal")


# ---------------------------------------------------------------- jobs

def _job(endpoint, models, lang="ru", segs=SEGS, terms=TERMS, purpose="test", **kw):
    with session_scope() as db:
        j = jobs.create_job(db, segments=segs, target_lang=lang, model_ids=[endpoint.ids[m] for m in models],
                            terminology=terms, purpose=purpose, **kw)
        return j.id


def _ledger():
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(UsageLedger))


def test_mt_job_ru_and_en_independent_with_official_templates(endpoint):
    for lang in ("ru", "en"):
        jid = _job(endpoint, ["tencent/hy-mt2-7b"], lang)
        rep = jobs.run_job(jid)
        assert rep["status"] == "completed", rep
        with session_scope() as db:
            j = db.get(TranslationJob, jid)
            assert list(j.output) == [s["id"] for s in SEGS]  # every id, source order, separators/blank kept
            assert j.output["p4"] == "* * *" and j.output["p6"] == ""
            assert not HAN.search(" ".join(j.output.values()))
            assert j.config["models"][0]["template_set"] == "hy-mt2" and j.config["domain"]["name"] == "literary"
            assert j.config_sha256 and j.source_sha256 and j.cost > 0 and j.calls >= 1
            ch = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).all()
            assert all(c.status == "done" and c.attempts and c.attempts[0]["ledger_id"] for c in ch)
    sent = [r for r in endpoint.requests if r["adapter"] == "mt"]
    assert sent and all(r["system"] is None for r in sent)  # no system prompt for Hy-MT
    assert any(r["user"].startswith("参考下面的翻译：\n林墨 翻译成 Линь Мо") for r in sent)  # Identity Lock as terms
    assert any("将以下文本翻译为英语" in r["user"] for r in sent)
    assert sent[0]["params"].get("top_k") is None  # endpoint capability: only temperature / max_tokens
    with session_scope() as db:
        rows = db.scalars(select(UsageLedger)).all()
        assert rows and all(r.is_mock and r.status == "settled" and r.purpose == "test" for r in rows)


def test_structure_mismatch_falls_back_to_one_segment_per_request(endpoint):
    endpoint.behave["merge_paragraphs"] = True
    jid = _job(endpoint, ["tencent/hy-mt2-7b"])
    rep = jobs.run_job(jid)
    assert rep["status"] == "completed"
    with session_scope() as db:
        c = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).first()
        assert any(a.get("structure_mismatch") for a in c.attempts)
        assert len(c.attempts) == 1 + 4  # the chunk, then each of the 4 translatable segments alone


def test_truncated_answer_is_split_and_completed(endpoint):
    endpoint.behave["truncate_over"] = 2
    jid = _job(endpoint, ["tencent/hy-mt2-7b"])
    assert jobs.run_job(jid)["status"] == "completed"
    with session_scope() as db:
        c = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).first()
        assert any(a.get("truncated") for a in c.attempts) and set(c.result) == {"p1", "p2", "p3", "p5"}


def test_context_overflow_splits_long_segment(endpoint):
    endpoint.behave["overflow_over"] = 300
    long = [{"id": "L", "text": "林墨走了很远很远的路，终于来到了海边。" * 40}]
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=long)
    assert jobs.run_job(jid)["status"] == "completed"
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        c = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).first()
        assert any((a.get("error_type") == "context_overflow") for a in c.attempts)
        assert all("#" in k for k in c.result) and list(j.output) == ["L"]  # parts joined back under the source id


def test_failing_segments_retry_then_fall_back_to_next_model(endpoint):
    endpoint.behave["leave_chinese_for"] = "tencent/hy-mt2-7b"
    jid = _job(endpoint, ["tencent/hy-mt2-7b", "deepseek/deepseek-v4.1-flash"])
    rep = jobs.run_job(jid)
    assert rep["status"] == "completed", rep
    with session_scope() as db:
        c = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).first()
        assert any(a.get("fallback") for a in c.attempts)
        assert "deepseek/deepseek-v4.1-flash" in c.model_name
    general = [r for r in endpoint.requests if r["adapter"] != "mt"]
    assert general and "Линь Мо" in general[0]["user"]  # the general LLM gets the same approved terminology


def test_persistent_failure_goes_to_review_and_keeps_text(endpoint):
    endpoint.behave["leave_chinese_for"] = "tencent/hy-mt2-7b"
    jid = _job(endpoint, ["tencent/hy-mt2-7b"])
    rep = jobs.run_job(jid)
    assert rep["status"] == "review_required" and rep["blocking_findings"] > 0
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        assert {f["code"] for f in j.findings} >= {"chinese_remnant"} and j.output["p2"]


def test_kill_switch_holds_and_resume_never_pays_twice(endpoint, monkeypatch):
    """A paid endpoint (fake HTTP adapter behind a real provider kind): the kill switch goes on after the first
    chunk; the job is held with that chunk kept, and the resumed run pays only for the remaining chunks."""
    from app.services.ai import router

    monkeypatch.setitem(providers.ADAPTERS, "openai_compatible", endpoint)
    monkeypatch.setenv("FAKE_GPU_KEY", "k")
    monkeypatch.setattr(router, "get_settings", lambda: type("S", (), {"ai_live_calls_enabled": True,
                                                                        "ai_default_timeout_seconds": 30})())
    with session_scope() as db:
        p = db.scalar(select(AIProvider).where(AIProvider.name == "mock-endpoint"))
        p.kind, p.is_mock, p.api_key_env = "openai_compatible", False, "FAKE_GPU_KEY"
    segs = [{"id": f"s{i}", "text": f"林墨看着远方的第{i}座山。" * 60} for i in range(6)]
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=segs)
    with session_scope() as db:
        n_chunks = db.scalar(select(func.count()).select_from(TranslationChunk).where(TranslationChunk.job_id == jid))
    assert n_chunks >= 2
    real_complete = FakeEndpoint.complete

    def complete_then_kill(self, *a, **k):
        r = real_complete(self, *a, **k)
        with session_scope() as db:
            settings_store.set_value(db, "ai_kill_switch", True, by="test")
        return r

    monkeypatch.setattr(FakeEndpoint, "complete", complete_then_kill)
    with pytest.raises(AIHeld):
        jobs.run_job(jid)
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        done = db.scalar(select(func.count()).select_from(TranslationChunk).where(
            TranslationChunk.job_id == jid, TranslationChunk.status == "done"))
        assert j.status == "held" and done == 1 and "kill switch" in (j.reason or "").lower()
    paid = _ledger()
    monkeypatch.setattr(FakeEndpoint, "complete", real_complete)
    with session_scope() as db:
        settings_store.set_value(db, "ai_kill_switch", False, by="test")
    assert jobs.run_job(jid)["status"] == "completed"
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(UsageLedger)) - paid == n_chunks - 1  # only the rest
        assert all(not r.is_mock for r in db.scalars(select(UsageLedger)).all())


def test_job_config_is_reproducible(endpoint):
    a = _job(endpoint, ["tencent/hy-mt2-7b"])
    b = _job(endpoint, ["tencent/hy-mt2-7b"])
    c = _job(endpoint, ["tencent/hy-mt2-7b"], terms=TERMS[:1])
    with session_scope() as db:
        ja, jb, jc = (db.get(TranslationJob, x) for x in (a, b, c))
        assert ja.config_sha256 == jb.config_sha256 and ja.source_sha256 == jb.source_sha256
        assert ja.config_sha256 != jc.config_sha256  # a different glossary is a different configuration


def test_mt_model_without_template_set_is_refused(endpoint):
    with session_scope() as db:
        m = db.get(AIModel, endpoint.ids["tencent/hy-mt2-7b"])
        m.prompt_template_set = None
    with pytest.raises(Exception, match="template set"):
        _job(endpoint, ["tencent/hy-mt2-7b"])


def test_quality_detectors():
    src = [{"block_id": "a", "text": "林墨走了很远很远的路，终于来到了海边。", "kind": "paragraph"},
           {"block_id": "b", "text": "“你好。”", "kind": "dialogue"}]
    loop = "He walked to the sea and he was tired. " * 4
    f = quality.check_segments(src, {"a": loop, "b": "Hello."}, "en")
    codes = {x["code"] for x in f}
    assert "repetition" in codes and "dialogue_marker_lost" in codes
    f2 = quality.check_segments(src, {"a": "Translation: he walked a long way to the sea at last.", "b": "“Hi.”"}, "en")
    assert "commentary" in {x["code"] for x in f2}
    assert quality.blocking([{"code": "dialogue_marker_lost", "severity": "warning"}]) == []


def test_chapter_job_uses_identity_lock_memory_and_saves_draft(endpoint, mock_translator, monkeypatch):  # noqa: F811
    from tests.test_story_intelligence import _import_and_analyse
    from tests.test_translation import _ch, _translate

    monkeypatch.setitem(providers.ADAPTERS, "mock", providers.MockAdapter())  # analysis + Phase 4 names on the mock
    nid = _import_and_analyse()
    with session_scope() as db:
        settings_store.set_value(db, "translation_edit_enabled", False, by="t")
    ch1 = _ch(nid, 1)
    _translate(nid, 1, locales=("ru",))  # the Phase 4 pipeline proposes and locks the names
    monkeypatch.setitem(providers.ADAPTERS, "mock", endpoint)
    with session_scope() as db:
        job, mentions = jobs.create_chapter_job(db, ch1.id, "ru", [endpoint.ids["tencent/hy-mt2-7b"]])
        jid = job.id
        assert job.terminology and all(t["kind"] == "identity_lock" for t in job.terminology)
        assert job.source_revision == ch1.current_revision and "background" in job.context
    jobs.run_job(jid, mentions)
    assert any(r["user"].startswith("参考下面的翻译：") for r in endpoint.requests)  # locked names as Hy-MT terms
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        assert j.status in ("completed", "review_required")
        r = jobs.save_as_draft(db, j)
        assert r.stage == "draft" and r.config_key == f"engine:{jid}"
        n = db.scalar(select(func.count()).select_from(TranslationRevision).where(TranslationRevision.chapter_id == ch1.id))
        assert n >= 2  # the pipeline's own draft plus the engine's machine draft, kept apart


def test_api(client, endpoint):
    mid = str(endpoint.ids["tencent/hy-mt2-7b"])
    caps = client.get(f"/api/ai/models/{mid}/capabilities").json()
    assert caps["capabilities"]["terminology"]["status"] == "declared"
    r = client.put(f"/api/ai/models/{mid}/capabilities/license",
                   json={"value": "Tencent Hy community license", "status": "declared",
                         "source": "https://github.com/Tencent-Hunyuan/Hy-MT2/blob/main/LICENSE.txt"})
    assert r.status_code == 200 and r.json()["status"] == "declared"
    assert client.put(f"/api/ai/models/{mid}/capabilities/nope", json={"status": "declared"}).status_code == 400
    assert client.get("/api/translation-engine/domains").json()["implemented"] == ["literary"]
    j = client.post("/api/translation-engine/jobs", json={"target_lang": "en", "model_ids": [mid], "segments": SEGS,
                                                         "terminology": TERMS}).json()
    assert j["status"] == "pending"
    q = client.post(f"/api/translation-engine/jobs/{j['job_id']}/run").json()
    assert q["queue_job_id"]
    from tests.conftest import run_jobs

    run_jobs(max_rounds=10)
    d = client.get(f"/api/translation-engine/jobs/{j['job_id']}").json()
    assert d["status"] == "completed" and d["chunks"][0]["attempts"]
    assert client.post("/api/translation-engine/jobs", json={"target_lang": "de", "model_ids": [mid],
                                                            "segments": SEGS}).status_code == 422
    assert client.post(f"/api/translation-engine/jobs/{j['job_id']}/save-draft").status_code == 400  # not a chapter


def test_provider_error_records_attempt(endpoint, monkeypatch):
    def boom(*a, **k):
        raise ProviderError("down", code="http_503", retryable=False)

    monkeypatch.setattr(endpoint, "complete", boom)
    jid = _job(endpoint, ["tencent/hy-mt2-7b"])
    rep = jobs.run_job(jid)
    assert rep["status"] == "review_required"
    with session_scope() as db:
        c = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == jid)).first()
        assert c.attempts and all("error" in a for a in c.attempts if "fallback" not in a)


_ = httpx
