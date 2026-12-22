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
            if b.get("honor_terms"):  # a well-behaved MT model writes the approved name it was given
                out = [o + "".join(f" {t['target'] if lang == 'ru' else t['en']}" for t in TERMS_ALL
                                   if t["source"] in p and (t["target"] if lang == "ru" else t["en"]) in user)
                       for o, p in zip(out, paras, strict=True)]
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
TERMS_ALL = [{"source": "林墨", "target": "Линь Мо", "en": "Lin Mo"}, {"source": "青岚", "target": "Цинлань", "en": "Qinglan"}]
TERMS_EN = [{"source": "林墨", "target": "Lin Mo"}, {"source": "青岚", "target": "Qinglan"}]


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

def _job(endpoint, models, lang="ru", segs=SEGS, terms=TERMS, purpose="test", approve=True, **kw):
    """A job; a paid one is approved by the owner as the audit rule A3 requires (tests of the refusal pass
    approve=False)."""
    with session_scope() as db:
        j = jobs.create_job(db, segments=segs, target_lang=lang, model_ids=[endpoint.ids[m] for m in models],
                            terminology=terms, purpose=purpose, **kw)
        if approve and jobs.is_paid(j):
            jobs.approve_job(db, j, "owner", 1.0, j.config_sha256)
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
    jobs.run_job(jid)
    assert any(r["user"].startswith("参考下面的翻译：") for r in endpoint.requests)  # locked names as Hy-MT terms
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        # 9. spoiler boundary: background knowledge only up to this chapter
        bg = j.context["background"]
        assert bg["chapter"] == ch1.sequence
        assert all(f["since_chapter"] <= ch1.sequence for f in bg["known_facts"])
        from app.models import Entity, Fact

        later = db.scalars(select(Fact).where(Fact.novel_id == nid, Fact.reveal_sequence > ch1.sequence)).all()
        assert later  # the novel has later reveals, and none of them is in the context
        later_ents = {e.id for e in db.scalars(select(Entity).where(Entity.novel_id == nid,
                                                                     Entity.first_sequence > ch1.sequence)).all()}
        assert not ({e["entity_id"] for e in bg["known_entities"]} & {str(x) for x in later_ents})
        assert j.identity_lock == mentions and jobs.verify(j)["ok"]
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


# ---------------------------------------------------------------- final stage 2 checks (owner, 2026-12-16)

def _paid(endpoint, monkeypatch):
    """The fake endpoint behind a real (paid) provider kind: ledger idempotency keys, duplicate guard, budgets and
    the kill switch apply exactly as for a real provider. No network."""
    from app.services.ai import router

    monkeypatch.setitem(providers.ADAPTERS, "openai_compatible", endpoint)
    monkeypatch.setenv("FAKE_GPU_KEY", "k")
    monkeypatch.setattr(router, "get_settings", lambda: type("S", (), {"ai_live_calls_enabled": True,
                                                                        "ai_default_timeout_seconds": 30})())
    with session_scope() as db:
        p = db.scalar(select(AIProvider).where(AIProvider.name == "mock-endpoint"))
        p.kind, p.is_mock, p.api_key_env = "openai_compatible", False, "FAKE_GPU_KEY"


def _many(n=6, reps=60):
    return [{"id": f"s{i}", "text": f"林墨看着远方的第{i}座山。" * reps} for i in range(n)]


def _chunks(jid, status=None):
    with session_scope() as db:
        q = select(TranslationChunk).where(TranslationChunk.job_id == jid)
        if status:
            q = q.where(TranslationChunk.status == status)
        return db.scalars(q.order_by(TranslationChunk.seq)).all()


class WorkerDied(BaseException):
    """Stands for a killed process: not an Exception, nothing in the runner may catch it."""


def test_1_worker_dies_after_answer_before_checkpoint_replays_without_paying(endpoint, monkeypatch):
    _paid(endpoint, monkeypatch)
    with session_scope() as db:
        settings_store.set_value(db, "ai_response_cache_hours", 0, by="test")  # the journal alone must suffice
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=_many())
    n = len(_chunks(jid))
    assert n >= 3
    real = jobs._Run.call
    state = {"calls": 0}

    def call_then_die(self, *a, **k):
        r = real(self, *a, **k)
        state["calls"] += 1
        if state["calls"] == 2:  # answer of chunk 2 received and journaled, checkpoint not written
            raise WorkerDied()
        return r

    monkeypatch.setattr(jobs._Run, "call", call_then_die)
    with pytest.raises(WorkerDied):
        jobs.run_job(jid, worker="w1")
    assert len(_chunks(jid, "done")) == 1 and _ledger() == 2
    monkeypatch.setattr(jobs._Run, "call", real)
    assert jobs.run_job(jid, worker="w2")["status"] == "completed"
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(UsageLedger)) == n  # one paid request per chunk, not n+1
        keys = db.scalars(select(UsageLedger.idempotency_key)).all()
        assert all(keys) and len(set(keys)) == n
        from app.models import TranslationCall

        assert db.scalar(select(func.count()).select_from(TranslationCall).where(TranslationCall.job_id == jid)) == n
    second = _chunks(jid)[1]
    assert any(a.get("replayed") for a in second.attempts) and second.status == "done"


def test_2_double_delivery_and_two_workers(endpoint, monkeypatch, client):
    _paid(endpoint, monkeypatch)
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=_many())
    n = len(_chunks(jid))
    # a live lease held by another worker: a second delivery does nothing and pays nothing
    assert jobs._claim(jid, "worker-A", 900)
    assert jobs.run_job(jid, worker="worker-B")["status"] == "busy" and _ledger() == 0
    # worker A died; its lease expires; the redelivered job runs
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        j.lease_until = j.lease_until.replace(year=2000)
    # two workers at the same time: exactly one translates, the other finds the job claimed
    import threading

    results = []
    barrier = threading.Barrier(2)

    def worker(name):
        barrier.wait()
        try:
            results.append(jobs.run_job(jid, worker=name)["status"])
        except Exception as e:  # noqa: BLE001
            results.append(repr(e))

    ts = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) in (["busy", "completed"], ["completed", "completed"]), results
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(UsageLedger)) == n  # each chunk paid once
        assert db.get(TranslationJob, jid).lease_owner is None  # released
    # the queue: delivering "run" twice creates one queue job
    j2 = _job(endpoint, ["tencent/hy-mt2-7b"], segs=SEGS)
    a = client.post(f"/api/translation-engine/jobs/{j2}/run").json()
    b = client.post(f"/api/translation-engine/jobs/{j2}/run").json()
    assert a["queue_job_id"] == b["queue_job_id"] and b["queued"] is False


def test_2b_lost_lease_never_writes_the_checkpoint(endpoint, monkeypatch):
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=_many())
    real = jobs._Run.call

    def steal(self, *a, **k):
        r = real(self, *a, **k)
        with session_scope() as db:  # another worker took over (our lease expired while we were working)
            db.get(TranslationJob, jid).lease_owner = "thief"
        return r

    monkeypatch.setattr(jobs._Run, "call", steal)
    rep = jobs.run_job(jid, worker="slow")
    assert rep["status"] == "busy" and rep["reason"] == "lease lost"
    assert _chunks(jid, "done") == []


def test_3_ledger_and_checkpoint_idempotent(endpoint, monkeypatch):
    """A finished job run again is a no-op; a held job resumed pays only for new requests; journal keys unique."""
    _paid(endpoint, monkeypatch)
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=_many(3))
    jobs.run_job(jid)
    paid = _ledger()
    assert jobs.run_job(jid)["status"] == "completed" and _ledger() == paid
    with session_scope() as db:
        rows = db.scalars(select(UsageLedger)).all()
        assert all(r.status == "settled" and r.idempotency_key for r in rows)


def test_4_retries_and_split_depth_are_bounded(endpoint):
    endpoint.behave["overflow_over"] = 1  # every request overflows: must stop, not loop
    long = [{"id": "L", "text": "林墨走了很远很远的路，终于来到了海边。" * 40}]
    jid = _job(endpoint, ["tencent/hy-mt2-7b", "deepseek/deepseek-v4.1-flash"], segs=long)
    rep = jobs.run_job(jid)
    assert rep["status"] == "review_required"
    for c in _chunks(jid):
        n_req = len([a for a in c.attempts if "fallback" not in a])
        limit = jobs.CALLS_BASE + jobs.CALLS_PER_SEGMENT * len(c.segment_ids)
        assert n_req <= 2 * limit  # per model
        codes = {f["code"] for f in c.findings}
        assert codes & {"context_overflow", "call_limit"}
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        assert j.config["limits"]["max_split_depth"] == jobs.MAX_SPLIT_DEPTH
        assert "L" in j.output or any(f["code"] == "missing_block" for f in j.findings)


def test_5_unverified_limits_use_conservative_values(endpoint):
    a = _job(endpoint, ["tencent/HY-MT1.5-7B"])
    b = _job(endpoint, ["tencent/hy-mt2-7b"])
    with session_scope() as db:
        m15 = db.get(TranslationJob, a).config
        m2 = db.get(TranslationJob, b).config
    e15 = m15["models"][0]
    assert e15["limits_basis"]["context_window"] == "conservative" and e15["context_window"] == jobs.SAFE_CONTEXT
    assert m2["models"][0]["limits_basis"]["context_window"] == "declared" and m2["models"][0]["context_window"] == 8192
    assert m15["budget"]["source_limit"] < m2["budget"]["source_limit"]


def test_6_ru_and_en_are_independent(endpoint, monkeypatch):
    _paid(endpoint, monkeypatch)
    ru = _job(endpoint, ["tencent/hy-mt2-7b"], "ru", segs=_many(3), terms=TERMS)
    en = _job(endpoint, ["tencent/hy-mt2-7b"], "en", segs=_many(3), terms=TERMS_EN)
    with session_scope() as db:
        settings_store.set_value(db, "ai_kill_switch", True, by="test")
    with pytest.raises(AIHeld):
        jobs.run_job(ru)
    with session_scope() as db:
        settings_store.set_value(db, "ai_kill_switch", False, by="test")
    assert jobs.run_job(en)["status"] == "completed"  # EN does not wait for, read or reuse RU
    with session_scope() as db:
        jr, je = db.get(TranslationJob, ru), db.get(TranslationJob, en)
        assert jr.status == "held" and not jr.output and je.output
        assert jr.config["terminology_sha256"] != je.config["terminology_sha256"]
        assert jr.source_sha256 == je.source_sha256  # same source, separate everything else
        from app.models import TranslationCall

        assert {c.job_id for c in db.scalars(select(TranslationCall)).all()} == {je.id}
    en_prompts = [r["user"] for r in endpoint.requests]
    assert en_prompts and not any(re.search("[А-Яа-я]", u) for u in en_prompts)  # no Russian in EN requests
    assert all("翻译为英语" in u for u in en_prompts)
    assert jobs.run_job(ru)["status"] == "completed"


def test_7_identity_lock_kept_through_split_and_fallback(endpoint):
    endpoint.behave.update(overflow_over=200, honor_terms=True)
    long = [{"id": "L", "text": "林墨走到海边。" + "风很大，浪很高，天色渐渐暗了下来。" * 30},
            {"id": "M", "text": "青岚宗的弟子们都在等林墨回来。"}]
    lock = [{"block_id": "L", "surface": "林墨", "name": "Линь Мо", "entity_id": "e1"},
            {"block_id": "M", "surface": "林墨", "name": "Линь Мо", "entity_id": "e1"}]
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], segs=long, identity_lock=lock)
    assert jobs.run_job(jid)["status"] == "completed"
    sent = [r["user"] for r in endpoint.requests]
    with_name = [u for u in sent if "林墨" in u.split("：\n\n")[-1]]
    assert with_name and all("林墨 翻译成 Линь Мо" in u for u in with_name)  # every part holding the name gets it
    # a split part loses the name: the check on whole assembled segments catches it
    endpoint.requests.clear()
    endpoint.behave["honor_terms"] = False
    jid2 = _job(endpoint, ["tencent/hy-mt2-7b"], segs=long, identity_lock=lock, terms=[])
    rep = jobs.run_job(jid2)
    with session_scope() as db:
        j = db.get(TranslationJob, jid2)
        names = [f for f in j.findings if f["code"] == "name_mismatch"]
    assert rep["status"] == "review_required" and any(f.get("stage") == "assembled" and f["block_id"] == "L"
                                                      for f in names)
    # fallback to a general LLM keeps the same approved terms
    endpoint.behave = {"leave_chinese_for": "tencent/hy-mt2-7b"}
    endpoint.requests.clear()
    jid3 = _job(endpoint, ["tencent/hy-mt2-7b", "deepseek/deepseek-v4.1-flash"], identity_lock=lock[1:],
                segs=[{"id": "M", "text": "青岚宗的弟子们都在等林墨回来。"}])
    jobs.run_job(jid3)
    general = [r for r in endpoint.requests if r["adapter"] != "mt"]
    assert general and all("Линь Мо" in r["user"] for r in general)


def test_8_budget_checked_before_every_retry_and_fallback(endpoint, monkeypatch):
    from app.models import Budget

    _paid(endpoint, monkeypatch)
    endpoint.behave["leave_chinese_for"] = "tencent/hy-mt2-7b"  # forces retries, then a fallback
    jid = _job(endpoint, ["tencent/hy-mt2-7b", "deepseek/deepseek-v4.1-flash"], segs=SEGS)
    real = FakeEndpoint.complete

    def first_then_budget(self, *a, **k):
        r = real(self, *a, **k)
        with session_scope() as db:  # spent: the next reservation (a retry) must be refused
            if not db.scalar(select(Budget).where(Budget.scope == "global")):
                db.add(Budget(scope="global", period="day", currency="USD", limit_amount=Decimal("0.0000001")))
        return r

    monkeypatch.setattr(FakeEndpoint, "complete", first_then_budget)
    with pytest.raises(AIHeld):
        jobs.run_job(jid)
    assert len(endpoint.requests) == 1  # no retry and no fallback request went out
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        assert j.status == "held" and "Budget" in j.reason
        assert db.scalar(select(func.count()).select_from(UsageLedger)) == 1
    # the job's own cost cap, checked before each request
    monkeypatch.setattr(FakeEndpoint, "complete", real)
    endpoint.requests.clear()
    with session_scope() as db:
        for b in db.scalars(select(Budget)).all():
            db.delete(b)
    with session_scope() as db:
        j = jobs.create_job(db, segments=_many(4), target_lang="ru", model_ids=[endpoint.ids["tencent/hy-mt2-7b"]],
                            terminology=TERMS, max_cost=0.0002)
        jobs.approve_job(db, j, "owner", 1.0, j.config_sha256)
        cap = j.id
    with pytest.raises(AIHeld):
        jobs.run_job(cap)
    with session_scope() as db:
        j = db.get(TranslationJob, cap)
        assert j.status == "held" and "cost cap" in j.reason and float(j.cost) <= 0.0002


def test_10_incomplete_output_is_never_saved_as_translation(endpoint):
    jid = _job(endpoint, ["tencent/hy-mt2-7b"])
    jobs.run_job(jid)
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        j.ref_type, j.status = "chapter", "review_required"
        j.output = {k: v for k, v in j.output.items() if k != "p3"}
        with pytest.raises(Exception, match="incomplete"):
            jobs.save_as_draft(db, j)
        j.output = {**j.output, "p3": "x"}
        j.status, j.findings = "completed", [{"block_id": "p3", "code": "chinese_remnant"}]
        with pytest.raises(Exception, match="inconsistent"):
            jobs.save_as_draft(db, j)


def test_11_reproducibility_check(endpoint):
    lock = [{"block_id": "p2", "surface": "林墨", "name": "Линь Мо", "entity_id": "e1"}]
    jid = _job(endpoint, ["tencent/hy-mt2-7b"], identity_lock=lock,
               context={"glossary_version": 7, "knowledge_revision": 3, "background": {"chapter": 1}})
    with session_scope() as db:
        j = db.get(TranslationJob, jid)
        v = jobs.verify(j)
        assert v["ok"] and v["glossary_version"] == 7 and v["knowledge_revision"] == 3
        assert v["models"][0]["template_set"] == "hy-mt2" and v["models"][0]["limits_basis"]
        j.terminology = [{"source": "林墨", "target": "Лин Мо"}]  # edited afterwards: detected
        assert jobs.verify(j)["checks"]["terminology"] is False
