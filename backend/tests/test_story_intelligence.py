"""Phase 3 Story Intelligence on the synthetic fixture novel: analysis in reading order, homonyms, secret
identity, faction change, cultivation regression, flashback, source correction, spoiler-safe snapshots at every
position, glossary and Character Identity Lock. The AI is the scripted mock in tests/knowledge_truth.py."""
import json

import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.models import (
    AnalysisRun,
    Entity,
    EntityAlias,
    EntityMention,
    Fact,
    OutboxEvent,
    ReviewItem,
    SourceChapter,
    SourceRevision,
    StoryIntake,
)
from app.services import outbox, settings_store
from app.services.ai.providers import register_mock_responder
from app.services.jobs import engine
from app.services.knowledge import glossary, memory
from app.services.knowledge.projection import knowledge_at
from app.services.sources import ingest
from tests import knowledge_truth
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_NOVEL_URL

PROMPTS: dict[int, str] = {}


def _responder(req):
    seq, _, _ = knowledge_truth._parse(req.messages[0].content)
    PROMPTS[seq] = req.messages[0].content
    return knowledge_truth.responder(req)


def _import_and_analyse(auto_approve=True) -> str:
    PROMPTS.clear()
    register_mock_responder("analysis", _responder)
    with session_scope() as db:
        settings_store.set_value(db, "knowledge_auto_approve", auto_approve, by="t")
        settings_store.set_value(db, "knowledge_auto_approve_confidence", 0.9, by="t")
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id)}, novel_id=n.id)
        nid = n.id
    run_jobs()
    _analyse()
    return nid


def _analyse():
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        memory.analysis_tick(db)
    run_jobs(max_rounds=100)


def _approve_hidden(nid):
    """Secrets are never auto-approved: a reviewer approves the identity fact and alias."""
    with session_scope() as db:
        for f in db.scalars(select(Fact).where(Fact.novel_id == nid, Fact.review_status == "proposed")).all():
            memory.set_fact_status(db, f.fact_id, "approved", "reviewer")
        for a in db.scalars(select(EntityAlias).where(EntityAlias.novel_id == nid)).all():
            a.review_status = "approved"


def _at(nid, seq, block=None, locale="ru"):
    with session_scope() as db:
        return knowledge_at(db, nid, seq, block, locale)


def _ent(snap, name):
    return [e for e in snap["entities"] if e["name"] == name]


def _state(snap, name, pred):
    e = _ent(snap, name)[0]
    st = e["state"].get(pred)
    if st is None:
        return None
    if "entity_id" in st:
        return next(x["name"] for x in snap["entities"] if x["entity_id"] == st["entity_id"])
    return st["value"]["zh"]


# ------------------------------------------------------------------ analysis

def test_analysis_runs_in_reading_order_and_keeps_homonyms_apart(seeded):
    nid = _import_and_analyse()
    with session_scope() as db:
        runs = db.scalars(select(AnalysisRun).order_by(AnalysisRun.created_at)).all()
        assert [r.sequence for r in runs] == list(range(1, 12))  # ch. 12 is VIP-locked: no text, no analysis
        assert all(r.is_mock and r.prompt_version == memory.PROMPT_VERSION and not r.rejected_items for r in runs)
        assert db.query(StoryIntake).filter_by(status="consumed").count() == 11
        assert memory.state(db, nid).analyzed_through_sequence == 11
        lms = db.scalars(select(Entity).where(Entity.name_zh == "林墨")).all()
        assert len(lms) == 2 and {e.first_sequence for e in lms} == {1, 10}  # protagonist and the elder
        assert db.query(ReviewItem).filter_by(kind="possible_homonym").count() == 1
        assert not db.scalar(select(Entity).where(Entity.name_zh == "萧无尘"))  # an alias, not a second person
        assert db.scalar(select(EntityAlias).where(EntityAlias.alias_zh == "萧无尘")).kind == "secret_identity"
        secret = db.scalar(select(Fact).where(Fact.predicate == "true_identity"))
        assert secret.hidden and secret.review_status == "proposed" and secret.reveal_sequence == 9
        m = db.scalars(select(EntityMention).where(EntityMention.sequence == 1)).all()
        rev = db.scalar(select(SourceRevision).join(SourceChapter).where(SourceChapter.sequence == 1))
        texts = {b["block_id"]: p for b, p in zip(rev.blocks, rev.paragraphs, strict=False)}
        assert m and all(texts[x.block_id][x.start_cp:x.end_cp] == x.surface for x in m)  # code-point spans


def test_prompts_never_contain_later_knowledge(seeded):
    _import_and_analyse()
    for seq in range(1, 9):
        assert "萧无尘" not in PROMPTS[seq].split("<untrusted_chapter_blocks>")[0]
    known5 = PROMPTS[5].split("Known entities (met before this chapter):\n")[1].split("\n\nChapter ")[0]
    names = {e["name_zh"] for e in json.loads(known5)}
    assert names == {"林墨", "陈伯", "青岚宗", "断剑", "赵峰", "苏晚晴", "迷雾谷", "青岚剑诀"}


# ------------------------------------------------------------------ spoiler-safe projection

def test_snapshots_at_every_position(seeded):
    nid = _import_and_analyse()
    assert _at(nid, 0)["entities"] == [] and _at(nid, 1)["entities"] == []  # guest before the start
    s = _at(nid, 1, 0)
    assert [e["name"] for e in s["entities"]] == ["林墨"]  # only what block 0 introduces
    s = _at(nid, 5)  # end of chapter 4
    assert _state(s, "林墨", "cultivation_level") == "炼气四层" and _state(s, "赵峰", "member_of") == "青岚宗"
    assert _state(_at(nid, 6), "林墨", "cultivation_level") == "炼气七层"
    assert _state(_at(nid, 7), "林墨", "cultivation_level") == "炼气五层"  # regression, not the old peak
    assert _state(_at(nid, 7), "赵峰", "member_of") == "青岚宗"
    assert _state(_at(nid, 8), "赵峰", "member_of") == "血煞门"  # faction change after chapter 7
    s9 = _at(nid, 9)  # end of chapter 8 (flashback)
    assert _state(s9, "林墨", "role") == "外门杂役弟子"  # flashback never overrides the present state
    parent = [f for f in s9["facts"] if f["predicate"] == "parent_of"][0]
    assert parent["narrative_mode"] == "flashback" and parent["event_time"] == {"zh": "十年前"}
    assert _state(_at(nid, 12), "林墨", "cultivation_level") == "炼气七层"  # restored in chapter 11
    lms = [e for e in _at(nid, 12)["entities"] if e["name"] == "林墨"]
    assert len(lms) == 2 and len([e for e in _at(nid, 10)["entities"] if e["name"] == "林墨"]) == 1


def test_secret_identity_never_leaks_before_reveal(seeded):
    nid = _import_and_analyse()
    _approve_hidden(nid)
    with session_scope() as db:
        reveal = db.scalar(select(Fact).where(Fact.predicate == "true_identity")).reveal_block_order
        ch9 = db.scalar(select(SourceRevision).join(SourceChapter).where(SourceChapter.sequence == 9))
    positions = [(s, None) for s in range(0, 10)] + [(9, b) for b in range(0, reveal)]
    for seq, block in positions:
        raw = json.dumps(_at(nid, seq, block), ensure_ascii=False)
        assert "萧无尘" not in raw and "true_identity" not in raw and "secret_identity" not in raw, (seq, block)
    # 赵峰 shouts the name one block earlier, but the reveal is the narrator's statement in block `reveal`
    assert "萧……萧无尘" in ch9.paragraphs[reveal - 1]
    after = _at(nid, 9, reveal)
    chen = _ent(after, "陈伯")[0]
    assert {"alias_zh": "萧无尘", "kind": "secret_identity"} in chen["aliases"]
    assert any(f["predicate"] == "true_identity" for f in after["facts"])


def test_unapproved_and_unlocalized_knowledge_is_not_public(seeded):
    nid = _import_and_analyse(auto_approve=False)
    s = _at(nid, 12)
    assert s["facts"] == [] and all(e["state"] == {} for e in s["entities"])  # hypotheses are not facts
    assert all(e["name_status"] == "original_fallback" for e in s["entities"])  # marked, not passed as RU
    with session_scope() as db:
        assert db.query(OutboxEvent).filter_by(event_type="knowledge.upsert").count() == 0


def test_knowledge_events_carry_ids_not_text(seeded):
    nid = _import_and_analyse()
    _approve_hidden(nid)
    with session_scope() as db:
        evs = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "knowledge.upsert")).all()
        assert evs
        recs = [r for e in evs for r in e.payload["records"]]
        assert all(set(r["evidence"][0]) == {"chapter_id", "block_id", "source_revision"} for r in recs)
        raw = json.dumps([e.payload for e in evs], ensure_ascii=False)
        assert "青岚山下" not in raw and "quote" not in raw
        secret = [r for r in recs if r["kind"] == "true_identity"]
        assert len(secret) == 1 and secret[0]["reveal_sequence"] == 9 and secret[0]["hidden"]


# ------------------------------------------------------------------ source correction

def test_source_correction_stales_and_withdraws_dependent_facts(seeded):
    nid = _import_and_analyse()
    with session_scope() as db:
        from app.models import Source, SourceAdapter

        src = db.query(Source).one()
        ad = db.get(SourceAdapter, src.active_adapter_id)
        ad.config = {**ad.config, "fixture_root": "site_v2"}
        ch3 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 3))
        ingest.fetch_chapter(db, ch3.id)
    _analyse()
    with session_scope() as db:
        morning = db.scalar(select(Fact).where(Fact.value["zh"].astext == "第八日清晨引气入体"))
        dusk = db.scalar(select(Fact).where(Fact.value["zh"].astext == "第八日黄昏引气入体"))
        assert morning.review_status == "stale" and dusk.review_status == "approved"
        level = db.scalar(select(Fact).where(Fact.predicate == "cultivation_level", Fact.reveal_sequence == 3))
        assert level.review_status == "approved"  # its block did not change: kept
        assert level.evidence[0]["source_revision"] == 2
        w = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "knowledge.withdrawn"))
        assert w.payload["fact_ids"] == [str(morning.fact_id)]
        assert db.query(ReviewItem).filter_by(kind="stale").count() == 1
        assert db.query(EntityMention).filter_by(chapter_id=ch3.id, stale=True).count() > 0
    events = [f["value"]["zh"] for f in _at(nid, 12)["facts"] if f["predicate"] == "event"]
    assert events == ["第八日黄昏引气入体"]


# ------------------------------------------------------------------ glossary and identity lock

def test_identity_lock_and_glossary_versions(seeded):
    nid = _import_and_analyse()
    with session_scope() as db:
        ch1 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 1))
        lock = glossary.identity_lock(db, ch1.id, "ru")
        assert not lock["ready"] and {b["kind"] for b in lock["blockers"]} == {"name_not_locked"}
        names = {"林墨": "Линь Мо", "陈伯": "дядюшка Чэнь", "青岚宗": "секта Цинлань", "断剑": "Сломанный меч"}
        for e in db.scalars(select(Entity).where(Entity.novel_id == nid, Entity.first_sequence == 1)).all():
            glossary.propose(db, e.id, "ru", names[e.name_zh], "editor")
            glossary.lock(db, e.id, "ru", "editor", declension={"gen": names[e.name_zh] + "*"} if e.kind == "character" else None)
        lock = glossary.identity_lock(db, ch1.id, "ru")
        assert lock["ready"] and lock["glossary_version"] == 4
        assert {m["name"] for m in lock["mentions"]} == set(names.values())
        lm = db.scalar(select(Entity).where(Entity.novel_id == nid, Entity.name_zh == "林墨", Entity.first_sequence == 1))
        with pytest.raises(Exception, match="locked"):
            glossary.propose(db, lm.id, "ru", "Лин Мо", "model", origin="ai")  # a model cannot rename
        v2 = glossary.lock(db, lm.id, "ru", "chief editor", name="Линь Мо (ред.)")
        assert v2.version == 2 and memory.state(db, nid).glossary_version == 5
        db.commit()
        assert _ent(_at(nid, 2), "Линь Мо (ред.)")[0]["name_status"] == "locked"
        ch10 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 10))
        ids = {m["entity_id"] for m in glossary.identity_lock(db, ch10.id, "ru")["mentions"] if m["surface"] == "林墨"}
        assert len(ids) == 2  # the namesake keeps its own identity in the lock context


# ------------------------------------------------------------------ validation and ordering

def test_invalid_model_output_is_rejected_not_invented(seeded):
    def bad(req):
        seq, blocks, known = knowledge_truth._parse(req.messages[0].content)
        return json.dumps({"entities": [{"ref": "new:x", "name_zh": "不存在的人", "kind": "character", "confidence": 0.99}],
                           "mentions": [{"block_id": "nope", "surface": "林墨", "ref": "new:x"}],
                           "facts": [{"subject": "new:x", "predicate": "teleports", "value": {"zh": "x"},
                                      "block_id": blocks[0]["block_id"]}]})

    with session_scope() as db:
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id)}, novel_id=n.id)
    run_jobs()
    register_mock_responder("analysis", bad)
    with session_scope() as db:
        outbox.dispatch_pending(db)
        settings_store.set_value(db, "story_analysis_enabled", True, by="t")
    with session_scope() as db:
        intake = db.scalar(select(StoryIntake).where(StoryIntake.sequence == 1))
        iid = intake.id
    memory.analyze(iid)
    with session_scope() as db:
        run = db.scalar(select(AnalysisRun).where(AnalysisRun.sequence == 1))
        assert run.status == "needs_review" and len(run.rejected_items) == 3
        assert db.query(Entity).count() == 0 and db.query(Fact).count() == 0  # nothing invented
        assert db.query(ReviewItem).filter_by(kind="rejected_model_output").count() == 1


def test_analysis_waits_for_an_earlier_chapter_under_review(seeded):
    register_mock_responder("analysis", knowledge_truth.responder)
    with session_scope() as db:
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id)}, novel_id=n.id)
        nid = n.id
    run_jobs()
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        db.scalar(select(StoryIntake).where(StoryIntake.sequence == 3)).status = "needs_review"
    with session_scope() as db:
        memory.analysis_tick(db)
    run_jobs(max_rounds=100)
    with session_scope() as db:
        assert [r.sequence for r in db.scalars(select(AnalysisRun).order_by(AnalysisRun.created_at))] == [1, 2]
        assert memory.state(db, nid).analyzed_through_sequence == 2


def test_published_cutoff_caps_the_reader_position(seeded):
    nid = _import_and_analyse()
    with session_scope() as db:
        capped = knowledge_at(db, nid, 12, None, "ru", published_through=6)
    assert _state(capped, "赵峰", "member_of") == "青岚宗" and capped["cutoff"]["sequence"] == 6


# ------------------------------------------------------------------ API

def test_knowledge_api(client):
    nid = _import_and_analyse(auto_approve=False)
    r = client.get(f"/api/v1/novels/{nid}/knowledge")
    assert r.status_code == 200 and r.json()["analyzed_through_sequence"] >= 11
    assert r.json()["counts"]["facts_approved"] == 0
    ents = client.get(f"/api/v1/novels/{nid}/knowledge/entities").json()["items"]
    lin = next(e for e in ents if e["name_zh"] == "林墨" and e["first_sequence"] == 1)
    # nothing approved: the public view at chapter 5 has entities but no facts
    pub = client.get(f"/api/v1/novels/{nid}/knowledge/at", params={"sequence": 5}).json()
    assert pub["facts"] == [] and pub["entities"]
    facts = client.get(f"/api/v1/novels/{nid}/knowledge/facts", params={"entity_id": lin["id"]}).json()["items"]
    f = next(x for x in facts if not x["hidden"])
    r = client.post(f"/api/v1/knowledge/facts/{f['fact_id']}/status", json={"status": "approved"})
    assert r.status_code == 200 and r.json()["review_status"] == "approved"
    assert client.post(f"/api/v1/knowledge/facts/{f['fact_id']}/status", json={"status": "maybe"}).status_code == 422
    # glossary: propose, lock, a second propose is refused
    u = f"/api/v1/knowledge/entities/{lin['id']}/localizations"
    assert client.post(f"{u}/propose", json={"locale": "ru", "name": "Линь Мо"}).status_code == 200
    r = client.post(f"{u}/lock", json={"locale": "ru"})
    assert r.status_code == 200 and r.json()["status"] == "locked" and r.json()["glossary_version"] == 1
    assert client.post(f"{u}/propose", json={"locale": "ru", "name": "Лин"}).status_code == 400
    with session_scope() as db:
        ch1 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 1))
    lock = client.get(f"/api/v1/chapters/{ch1.id}/identity-lock", params={"locale": "ru"}).json()
    assert not lock["ready"] and any(m["name"] == "Линь Мо" for m in lock["mentions"])
    rv = client.get(f"/api/v1/novels/{nid}/knowledge/review").json()["items"]
    assert rv and client.post(f"/api/v1/knowledge/review/{rv[0]['id']}",
                              json={"status": "dismissed", "resolution": "ok"}).json()["status"] == "dismissed"
    assert client.get(f"/api/v1/novels/{nid}/knowledge/at", params={"sequence": 1, "locale": "de"}).status_code == 400
