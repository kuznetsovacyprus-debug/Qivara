"""Stage 3: Translation Lab. Mock endpoints only (offline mock provider with labelled [MOCK] answers): datasets,
four configurations, blind review, independent judges, human review, economics, rankings, owner approvals."""
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.models import AIModel, AIProvider, AITaskRoute, LabDataset, LabExperiment, LabRun, TranslationJob
from app.models.lab import GENRES
from app.services.lab import datasets, experiments
from app.services.lab import mock as lab_mock
from app.services.translation.engine import capabilities

MODELS = (("tencent/hy-mt2-7b", "machine_translation", "hy-mt2"), ("deepseek/deepseek-v4.1-flash", "general_llm", None),
          ("qwen/qwen3.7-plus", "general_llm", None), ("zhipu/glm-5", "general_llm", None),
          ("moonshot/kimi-k3", "general_llm", None), ("tencent/hy-mt3-30b-a3b", "machine_translation", "hy-mt3"))


@pytest.fixture
def lab(seeded):
    lab_mock.register()
    with session_scope() as db:
        p = AIProvider(name="lab-mock", kind="mock", is_mock=True, base_url="http://mock.test/v1")
        db.add(p)
        db.flush()
        ids = {}
        for name, mtype, tset in MODELS:
            m = AIModel(provider_id=p.id, model_name=name, model_type=mtype, prompt_template_set=tset,
                        input_price_per_mtok=Decimal("0.10"), output_price_per_mtok=Decimal("0.40"),
                        context_window=8192 if tset else 64000, max_output_tokens=4096, enabled=True)
            db.add(m)
            db.flush()
            capabilities.seed_from_sources(db, m, {"context_length": m.context_window,
                                                   "max_output_tokens": m.max_output_tokens}, by="test")
            ids[name] = str(m.id)
        ds = datasets.seed_reference(db)
        ids["dataset"] = str(ds.id)
    return ids


def four(ids, **kw):
    base = [{"key": "llm", "kind": "general_llm", "translator_id": ids["deepseek/deepseek-v4.1-flash"]},
            {"key": "mt", "kind": "machine_translation", "translator_id": ids["tencent/hy-mt2-7b"]},
            {"key": "mt_edit", "kind": "mt_llm_edit", "translator_id": ids["tencent/hy-mt2-7b"],
             "editor_id": ids["qwen/qwen3.7-plus"]},
            {"key": "llm_edit", "kind": "llm_llm_edit", "translator_id": ids["deepseek/deepseek-v4.1-flash"],
             "editor_id": ids["qwen/qwen3.7-plus"]}]
    return [{**c, **kw} for c in base]


def _create(ids, lang="ru", samples=("xianxia", "ensemble"), configs=None, judges=("zhipu/glm-5", "moonshot/kimi-k3"),
            **kw):
    with session_scope() as db:
        e = experiments.create(db, {"target_lang": lang, "dataset_id": ids["dataset"], "sample_keys": list(samples),
                                    "configs": configs or four(ids), "judge_ids": [ids[j] for j in judges], **kw},
                               by="test")
        return e.id


def _phase(approved: bool = True, limit: float = 2.0, campaign_limit: float = 20.0, key: str = "bench"):
    from app.models import LabCampaign, LabPhase
    from app.services.lab import campaigns

    with session_scope() as db:
        c = db.scalar(select(LabCampaign).where(LabCampaign.key == key))
        if c is None:
            c = campaigns.create(db, key, "benchmark", campaign_limit, [{"key": "P1", "limit": limit}], "owner")
        p = db.scalar(select(LabPhase).where(LabPhase.campaign_id == c.id, LabPhase.key == "P1"))
        if approved and p.status == "draft":
            campaigns.approve_phase(db, p, "owner", float(p.limit_amount))
        return p.id


def _approve_run(eid):
    with session_scope() as db:
        experiments.approve(db, db.get(LabExperiment, eid), "owner", None)
    return experiments.run(eid)


def test_reference_dataset_covers_genres_and_types_and_is_versioned(lab):
    with session_scope() as db:
        d = db.get(LabDataset, lab["dataset"])
        assert d.version == 1 and d.origin == "reference" and len(d.samples) == 11
        assert {s["genre"] for s in d.samples} == set(GENRES)
        assert {s["text_type"] for s in d.samples} >= {"dialogue", "description", "idioms", "ensemble"}
        assert datasets.seed_reference(db).id == d.id  # same content: same version
        t1 = datasets.from_text(db, "My text", "林墨笑了。\n\n他走了。", "wuxia", "narrative", [], "owner")
        t2 = datasets.from_text(db, "My text", "林墨笑了。\n\n他走远了。", "wuxia", "narrative", [], "owner")
        assert (t1.key, t1.version, t2.version) == (t2.key, 1, 2) and t1.samples[0]["segments"][1]["id"] == "b2"
        with pytest.raises(Exception, match="genre"):
            datasets.from_text(db, "x", "你好", "space_opera", None, [], "o")


def test_four_configurations_full_cycle_with_separate_stages(lab):
    eid = _create(lab)
    with session_scope() as db:
        e = db.get(LabExperiment, eid)
        assert e.status == "draft" and e.estimate["kind"] == "forecast" and e.estimate["total"] > 0
        assert set(e.estimate["per_config"]) == {"llm", "mt", "mt_edit", "llm_edit"}
        assert e.estimate["per_config"]["mt_edit"]["edit"] > 0 and e.estimate["per_config"]["mt"]["edit"] == 0
        assert db.scalar(select(func.count()).select_from(LabRun).where(LabRun.experiment_id == eid)) == 8
    with pytest.raises(Exception, match="approval"):
        experiments.run(eid)  # never before approval
    assert _approve_run(eid)["status"] == "completed"
    with session_scope() as db:
        runs = {(r.config_key, r.sample_key): r for r in db.scalars(select(LabRun).where(LabRun.experiment_id == eid))}
        mt, mte = runs[("mt", "xianxia")], runs[("mt_edit", "xianxia")]
        assert mt.status == "done" and mt.raw and not mt.edited and mt.final == mt.raw
        assert mte.edited and mte.raw != mte.final and all("[MOCK edit]" in v for k, v in mte.edited.items() if v)
        assert [s["stage"] for s in mte.stages] == ["translate", "edit"]
        job = db.get(TranslationJob, mt.translation_job_id)
        assert job.purpose == "benchmark" and job.config["models"][0]["adapter"] == "machine_translation"
        assert len(mt.judge_scores) == 2 and all(j["weighted"] is not None for j in mt.judge_scores)
        assert mt.costs["kind"] == "actual" and mt.costs["total"] > 0 and mte.costs["edit"] > 0
        assert mt.han > 0 and mt.tokens["input"] > 0
        e = db.get(LabExperiment, eid)
        s = experiments.summary(db, e)
        row = next(r for r in s["configs"] if r["key"] == "mt_edit")
        assert row["cost_forecast"]["total"] > 0 and row["cost_actual"]["total"] > 0  # forecast and actual apart
        assert row["per_1000_han"] and row["per_chapter"] and row["per_novel_forecast"]
        assert all(r["preliminary"] for r in s["configs"])  # no human review yet: AI scores are preliminary
        assert s["no_automatic_winner"] is True


def test_judges_are_independent_and_roles_checked(lab):
    with pytest.raises(Exception, match="independent"):
        _create(lab, judges=("qwen/qwen3.7-plus",))  # the editor cannot judge
    with pytest.raises(Exception, match="MACHINE_TRANSLATION"):
        _create(lab, configs=[{"kind": "machine_translation", "translator_id": lab["deepseek/deepseek-v4.1-flash"]}])
    with pytest.raises(Exception, match="editor"):
        _create(lab, configs=[{"kind": "mt_llm_edit", "translator_id": lab["tencent/hy-mt2-7b"]}])


def test_blind_review_hides_identities_until_revealed(lab, client):
    eid = _create(lab, samples=("wuxia",))
    _approve_run(eid)
    d = client.get(f"/api/lab/experiments/{eid}").json()
    txt = str(d)
    assert d["blind"] and "deepseek" not in txt and "hy-mt" not in txt and "qwen" not in txt
    runs = client.get(f"/api/lab/experiments/{eid}/runs").json()
    assert runs["blind"] and "deepseek" not in str(runs["runs"]) and all(r["config_key"] is None for r in runs["runs"])
    assert {r["blind_label"] for r in runs["runs"]} == {"A", "B", "C", "D"}
    assert client.post(f"/api/lab/experiments/{eid}/reveal").status_code == 200
    assert "deepseek" in str(client.get(f"/api/lab/experiments/{eid}").json())


def test_glossary_context_and_identity_lock_variants(lab):
    from app.services.ai import providers

    seen = []
    real = lab_mock.translation

    def spy(req):
        seen.append(req.messages[0].content)
        return real(req)

    for loc in ("ru", "en"):
        providers.register_mock_responder(f"translation_{loc}", spy)
    cfgs = [{"key": "with", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt2-7b"]},
            {"key": "without", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt2-7b"],
             "use_glossary": False, "use_identity_lock": False, "use_context": False}]
    eid = _create(lab, samples=("xianxia",), configs=cfgs, judges=("zhipu/glm-5",))
    _approve_run(eid)
    assert any("青云宗 翻译成 секта Цинъюнь" in u for u in seen) and any("沈砚 翻译成 Шэнь Янь" in u for u in seen)
    with session_scope() as db:
        runs = {r.config_key: r for r in db.scalars(select(LabRun).where(LabRun.experiment_id == eid))}
        jw, jo = (db.get(TranslationJob, runs[k].translation_job_id) for k in ("with", "without"))
        assert jw.terminology and jw.identity_lock and not jo.terminology and not jo.identity_lock
        assert jo.config["mode_policy"]["use_context"] is False
        # without the lock the names are missing: the checks find terminology / name problems only where expected
        assert any(f["code"] == "term_missing" for f in runs["without"].auto_checks)


def test_critical_errors_counted_apart_and_rank_first(lab):
    from app.services.ai import providers

    def bad_mt(req):
        return lab_mock.translation(req).replace("[MOCK]", "[MOCK] 未翻译")  # Chinese left in the output

    cfgs = [{"key": "good", "kind": "general_llm", "translator_id": lab["deepseek/deepseek-v4.1-flash"]},
            {"key": "bad", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt2-7b"]}]
    real = lab_mock.translation

    def route(req):
        return bad_mt(req) if req.adapter == "mt" else real(req)

    for loc in ("ru", "en"):
        providers.register_mock_responder(f"translation_{loc}", route)
    eid = _create(lab, samples=("wuxia",), configs=cfgs)
    _approve_run(eid)
    with session_scope() as db:
        s = experiments.summary(db, db.get(LabExperiment, eid))
        rows = {r["key"]: r for r in s["configs"]}
        assert rows["bad"]["critical_errors"] > 0 and rows["good"]["critical_errors"] == 0
        assert [r["key"] for r in s["configs"]][-1] == "bad"  # whatever its average, it ranks below


def test_human_review_edit_volume_and_owner_approval_record_only(lab):
    eid = _create(lab, samples=("modern_romance",))
    _approve_run(eid)
    with session_scope() as db:
        routes = db.scalar(select(func.count()).select_from(AITaskRoute))
        e = db.get(LabExperiment, eid)
        with pytest.raises(Exception, match="human-reviewed"):
            experiments.approve_config(db, e, "mt_edit", "balanced", "modern_romance", None, "owner")
        r = db.scalar(select(LabRun).where(LabRun.experiment_id == eid, LabRun.config_key == "mt_edit"))
        first = next(iter(r.final))
        experiments.review(db, r, {"accuracy": 8, "literary": 7, "completeness": 9, "style": 7, "terminology": 8,
                                   "cultural": 8, "dialogue": 9, "grammar": 9},
                           [{"type": "meaning_distortion", "block_id": first, "note": "tone"}],
                           {first: "Исправленный редактором текст."}, "ok", "editor")
        assert r.human_score and r.critical_count >= 1 and experiments.edit_volume(r) > 0
        with pytest.raises(Exception, match="criteria"):
            experiments.review(db, r, {"speed": 5}, [], None, None, "editor")
        a = experiments.approve_config(db, e, "mt_edit", "balanced", "modern_romance", "pilot", "owner")
        assert a.tier == "balanced"
        assert db.scalar(select(func.count()).select_from(AITaskRoute)) == routes  # production untouched
        assert experiments.quality_of(r)[1] == "human"


def test_paid_models_need_confirmed_forecast_and_budget(lab):
    with session_scope() as db:
        p = db.scalar(select(AIProvider).where(AIProvider.name == "lab-mock"))
        p.is_mock, p.kind = False, "openai_compatible"
    eid = _create(lab, samples=("idioms",))
    with session_scope() as db:
        e = db.get(LabExperiment, eid)
        assert e.estimate["paid_models"] is True
        with pytest.raises(Exception, match="maximum budget"):
            experiments.approve(db, e, "owner", e.estimate["total"])
    eid2 = _create(lab, samples=("idioms",), max_budget=1.0)
    with session_scope() as db:
        e = db.get(LabExperiment, eid2)
        with pytest.raises(Exception, match="confirm the forecast"):
            experiments.approve(db, e, "owner", None)
        with pytest.raises(Exception, match="benchmark phase"):  # audit A5-budget: paid only inside an approved phase
            experiments.approve(db, e, "owner", e.estimate["total"])
    phase = _phase(approved=True)
    eid3 = _create(lab, samples=("idioms",), max_budget=1.0, phase_id=phase)
    with session_scope() as db:
        e = db.get(LabExperiment, eid3)
        experiments.approve(db, e, "owner", e.estimate["total"])
        assert e.status == "approved" and e.approved_paid is True and e.approved_sha256 == e.config_sha256


def test_repeats_are_fresh_and_measure_stability(lab):
    eid = _create(lab, samples=("dialogue",), repeats=3,
                  configs=[{"key": "mt", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt2-7b"]}])
    _approve_run(eid)
    with session_scope() as db:
        runs = db.scalars(select(LabRun).where(LabRun.experiment_id == eid)).all()
        assert sorted(r.repeat for r in runs) == [1, 2, 3]
        fresh = [db.get(TranslationJob, r.translation_job_id).config["fresh"] for r in sorted(runs, key=lambda r: r.repeat)]
        assert fresh == [False, True, True]
        s = experiments.summary(db, db.get(LabExperiment, eid))
        assert s["configs"][0]["runs"] == 3


def test_experiment_budget_holds_and_resumes(lab):
    eid = _create(lab, samples=("xianxia", "wuxia", "system"), max_budget=0.0001,
                  configs=[{"key": "mt", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt2-7b"]}])
    rep = _approve_run(eid)
    assert rep["status"] == "held" and "budget" in rep["reason"].lower()
    with session_scope() as db:
        e = db.get(LabExperiment, eid)
        assert float(sum((r.costs or {}).get("total", 0) for r in db.scalars(
            select(LabRun).where(LabRun.experiment_id == eid)))) <= 0.0001 + 1e-9
        e.max_budget = Decimal("1")
    assert experiments.run(eid)["status"] == "completed"


def test_ru_and_en_experiments_are_separate(lab):
    with pytest.raises(Exception, match="separate"):
        _create(lab, lang="de")
    ru, en = _create(lab, "ru", samples=("system",)), _create(lab, "en", samples=("system",))
    _approve_run(ru)
    _approve_run(en)
    with session_scope() as db:
        r_en = db.scalars(select(LabRun).where(LabRun.experiment_id == en)).all()
        assert all("слово" not in " ".join(r.final.values()) for r in r_en)
        jobs_en = {db.get(TranslationJob, r.translation_job_id).target_lang for r in r_en}
        assert jobs_en == {"en"}
        lb = experiments.leaderboard(db)  # blind and not revealed: left out
        assert lb == []
        for x in (ru, en):
            experiments.reveal(db.get(LabExperiment, x), "owner")
    with session_scope() as db:
        lb = experiments.leaderboard(db)
        assert {r["target_lang"] for r in lb} == {"ru", "en"} and all(r["genre"] == "system" for r in lb)
        assert {r["kind"] for r in lb} == {"general_llm", "machine_translation", "mt_llm_edit", "llm_llm_edit"}
        assert all(r["preliminary"] for r in lb)


def test_api_end_to_end(lab, client):
    meta = client.get("/api/lab/meta").json()
    assert meta["config_kinds"] == ["general_llm", "machine_translation", "mt_llm_edit", "llm_llm_edit"]
    ds = client.get("/api/lab/datasets").json()
    assert any(d["origin"] == "reference" for d in ds)
    up = client.post("/api/lab/datasets/text", json={"title": "Owner sample", "text": "林墨看着远方。\n\n“走吧。”",
                                                     "genre": "wuxia"}).json()
    assert up["han"] > 0
    body = {"target_lang": "en", "dataset_id": up["id"], "configs": four(lab)[:2],
            "judge_ids": [lab["zhipu/glm-5"], lab["moonshot/kimi-k3"]], "blind": False}
    e = client.post("/api/lab/experiments", json=body).json()
    assert e["status"] == "draft" and e["estimate"]["total"] > 0
    assert client.post(f"/api/lab/experiments/{e['id']}/run").status_code == 409  # not approved
    assert client.post(f"/api/lab/experiments/{e['id']}/approve", json={}).json()["status"] == "approved"
    q = client.post(f"/api/lab/experiments/{e['id']}/run").json()
    assert q["queue_job_id"]
    from tests.conftest import run_jobs

    run_jobs(max_rounds=10)
    d = client.get(f"/api/lab/experiments/{e['id']}").json()
    assert d["status"] == "completed" and len(d["summary"]["configs"]) == 2
    runs = client.get(f"/api/lab/experiments/{e['id']}/runs").json()
    rid = runs["runs"][0]["id"]
    rv = client.put(f"/api/lab/runs/{rid}/review", json={"scores": {"accuracy": 9, "literary": 8}, "critical": []}).json()
    assert rv["human_score"] and rv["evidence"] == "human"
    key = runs["runs"][0]["config_key"]
    ap = client.post(f"/api/lab/experiments/{e['id']}/approvals", json={"config_key": key, "tier": "economy"}).json()
    assert ap["production_changed"] is False
    assert client.get("/api/lab/approvals").json()[0]["tier"] == "economy"
    assert client.get("/api/lab/leaderboard?lang=en").json()["no_automatic_winner"] is True
    rep = client.get(f"/api/lab/experiments/{e['id']}/report").json()
    assert rep["runs"] and rep["estimate"]["kind"] == "forecast"
    assert client.get("/api/lab/rubrics").json()[0]["weights"]["accuracy"] == 25


def test_lab_may_test_models_disabled_for_production(lab):
    from app.services.ai import router
    from app.services.ai.base import AIMessage, AIRequest

    with session_scope() as db:
        db.get(AIModel, lab["tencent/hy-mt3-30b-a3b"]).enabled = False  # imported, not enabled for production
    with pytest.raises(Exception, match="disabled"):
        router.complete_with_model(lab["tencent/hy-mt3-30b-a3b"], AIRequest(task_type="x", messages=[AIMessage("user", "hi")]),
                                   purpose="test", allow_disabled=True)
    eid = _create(lab, samples=("urban_fantasy",), judges=("zhipu/glm-5",),
                  configs=[{"key": "mt3", "kind": "machine_translation", "translator_id": lab["tencent/hy-mt3-30b-a3b"]}])
    assert _approve_run(eid)["status"] == "completed"
    with session_scope() as db:
        r = db.scalar(select(LabRun).where(LabRun.experiment_id == eid))
        assert r.status == "done" and r.raw
