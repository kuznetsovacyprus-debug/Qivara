"""Phase 4: RU/EN translation pipeline on the synthetic fixture novel (mock AI only)."""
import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.models import (
    ChapterTranslation,
    Entity,
    EntityLocalization,
    EntityMention,
    MemorySnapshot,
    ParagraphAlignment,
    SourceChapter,
    SourceRevision,
    TranslationRevision,
    UsageLedger,
)
from app.services import settings_store
from app.services.ai.providers import register_mock_responder
from app.services.sources import ingest
from app.services.translation import pipeline
from tests import translation_mock
from tests.conftest import run_jobs
from tests.test_story_intelligence import _analyse, _approve_hidden, _import_and_analyse


@pytest.fixture
def mock_translator():
    translation_mock.PROMPTS.clear()
    translation_mock.MISBEHAVE.clear()
    for t in ("translation_ru", "translation_en", "edit_ru", "edit_en", "glossary"):
        register_mock_responder(t, translation_mock.responder)
    yield translation_mock
    translation_mock.MISBEHAVE.clear()


def _ch(nid, seq):
    with session_scope() as db:
        return db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == seq))


def _translate(nid, seq, locales=("ru", "en"), force=False):
    with session_scope() as db:
        ch = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == seq))
        for loc in locales:
            pipeline.enqueue_chapter(db, ch, loc, "test", force=force)
    run_jobs(max_rounds=50)


def _ct(chid, loc):
    with session_scope() as db:
        return db.scalar(select(ChapterTranslation).where(ChapterTranslation.chapter_id == chid,
                                                          ChapterTranslation.locale == loc))


def _ledger_count():
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(UsageLedger))


def test_ru_and_en_independently_reach_qa_with_locked_names(seeded, mock_translator):
    nid = _import_and_analyse()
    ch1 = _ch(nid, 1)
    _translate(nid, 1)
    with session_scope() as db:
        rev = db.scalar(select(SourceRevision).where(SourceRevision.chapter_id == ch1.id,
                                                     SourceRevision.revision == ch1.current_revision))
        for loc in ("ru", "en"):
            ct = db.scalar(select(ChapterTranslation).where(ChapterTranslation.chapter_id == ch1.id,
                                                            ChapterTranslation.locale == loc))
            assert ct.status == "qa", (loc, ct.status, ct.reason, ct.blockers)
            cur = db.get(TranslationRevision, ct.current_revision_id)
            assert cur.stage == "edit" and cur.status == "valid" and cur.locale == loc and cur.is_mock
            aligned = db.scalars(select(ParagraphAlignment).where(ParagraphAlignment.revision_id == cur.id)
                                 .order_by(ParagraphAlignment.block_order)).all()
            assert [a.block_id for a in aligned] == [b["block_id"] for b in rev.blocks]  # every block, same ids
            snap = db.get(MemorySnapshot, cur.memory_snapshot_id)
            assert snap.purpose == f"translation_{loc}" and snap.through_sequence == 0
            draft = db.get(TranslationRevision, cur.parent_id)
            assert draft.stage == "draft" and draft.names
        # names were proposed by the model and locked by the owner's rule; a model cannot change them later
        locked = db.scalars(select(EntityLocalization).where(EntityLocalization.novel_id == nid,
                                                             EntityLocalization.status == "locked")).all()
        assert {x.locale for x in locked} == {"ru", "en"} and all(x.approved_by == "rule:auto-lock" for x in locked)
    ru_text = " ".join(_blocks(ch1.id, "ru").values())
    assert translation_mock.mock_name("林墨", "ru") in ru_text


def _blocks(chid, loc):
    with session_scope() as db:
        ct = db.scalar(select(ChapterTranslation).where(ChapterTranslation.chapter_id == chid,
                                                        ChapterTranslation.locale == loc))
        return pipeline.revision_blocks(db, ct.current_revision_id)


def test_translator_never_sees_later_knowledge(seeded, mock_translator):
    nid = _import_and_analyse()
    _approve_hidden(nid)
    _translate(nid, 5, ("ru",))
    prompts = [p for t, v, p in translation_mock.PROMPTS if t == "translation_ru" and v == pipeline.PROMPT_VERSION]
    assert prompts and all("萧无尘" not in p and "true_identity" not in p for p in prompts)
    translation_mock.PROMPTS.clear()
    _translate(nid, 10, ("ru",))
    ct = _ct(_ch(nid, 10).id, "ru")
    assert ct.status == "review_required"  # the namesake 林墨 is never locked automatically (homonym review open)
    with session_scope() as db:
        from app.services.knowledge import glossary

        for p in db.scalars(select(EntityLocalization).where(EntityLocalization.novel_id == nid,
                                                             EntityLocalization.status == "proposed")).all():
            glossary.lock(db, p.entity_id, "ru", "editor", name=p.canonical_name + "-2")
        for m in db.scalars(select(EntityMention).where(EntityMention.resolution == "ambiguous")).all():
            m.entity_id, m.resolution = db.scalar(select(Entity.id).where(Entity.novel_id == nid, Entity.name_zh == "林墨")
                                                  .order_by(Entity.first_sequence.desc()).limit(1)), "manual"
    _translate(nid, 10, ("ru",), force=True)
    assert _ct(_ch(nid, 10).id, "ru").status == "qa"
    later = " ".join(p for t, v, p in translation_mock.PROMPTS if t == "translation_ru")
    assert "true_identity" in later  # approved and revealed in chapter 9: now known


def test_bad_blocks_are_repaired_one_by_one(seeded, mock_translator):
    nid = _import_and_analyse()
    mock_translator.MISBEHAVE.update({"drop_block": True, "wrong_names": True, "chinese": True})
    _translate(nid, 2, ("ru",))
    ch = _ch(nid, 2)
    ct = _ct(ch.id, "ru")
    assert ct.status == "qa", (ct.reason, ct.blockers)
    with session_scope() as db:
        draft = db.scalar(select(TranslationRevision).where(TranslationRevision.chapter_id == ch.id,
                                                            TranslationRevision.stage == "draft"))
        assert draft.calls == 2 and draft.status == "valid"  # one call + one repair of the failing blocks only
        origins = {a.origin for a in db.scalars(select(ParagraphAlignment).where(ParagraphAlignment.revision_id == draft.id))}
        assert origins == {"model", "repair"}


def test_persistent_failure_goes_to_review_not_through(seeded, mock_translator):
    nid = _import_and_analyse()
    mock_translator.MISBEHAVE["always_wrong_names"] = True
    _translate(nid, 1, ("en",))
    ct = _ct(_ch(nid, 1).id, "en")
    assert ct.status == "review_required" and {f["code"] for f in ct.blockers} == {"name_mismatch"}
    with session_scope() as db:
        r = db.get(TranslationRevision, ct.current_revision_id)
        assert r.status == "invalid" and r.calls == 3  # draft + 2 repair rounds, then stop
        assert db.query(TranslationRevision).filter_by(stage="edit").count() == 0


def test_restart_does_not_pay_twice(seeded, mock_translator):
    nid = _import_and_analyse()
    ch = _ch(nid, 1)
    _translate(nid, 1, ("ru",))
    before = _ledger_count()
    with session_scope() as db:  # e.g. the worker died after the draft was stored, before the edit
        ct = db.scalar(select(ChapterTranslation).where(ChapterTranslation.chapter_id == ch.id,
                                                        ChapterTranslation.locale == "ru"))
        ct.status = "analyzed"
    out = pipeline.translate_chapter(ch.id, "ru")
    assert out["reused"] and _ledger_count() == before


def test_source_change_makes_translation_stale(seeded, mock_translator):
    nid = _import_and_analyse()
    _translate(nid, 3, ("ru",))
    ch3 = _ch(nid, 3)
    assert _ct(ch3.id, "ru").status == "qa"
    with session_scope() as db:
        from app.models import Source, SourceAdapter

        src = db.query(Source).one()
        ad = db.get(SourceAdapter, src.active_adapter_id)
        ad.config = {**ad.config, "fixture_root": "site_v2"}
        ingest.fetch_chapter(db, ch3.id)
    with session_scope() as db:
        ct = pipeline.refresh(db, db.get(SourceChapter, ch3.id), "ru")
        assert ct.status == "parsed" and "stale" in ct.reason  # waits for re-analysis of the new revision
        assert db.query(TranslationRevision).filter_by(chapter_id=ch3.id, status="stale").count() == 2
    _analyse()
    _translate(nid, 3, ("ru",))
    ct = _ct(ch3.id, "ru")
    assert ct.status == "qa" and ct.source_revision == 2


def test_rights_pause_one_locale_only(seeded, mock_translator, strict_rights):
    nid = _import_and_analyse()
    with session_scope() as db:
        from app.services import rights

        rights.upsert(db, nid, {"status": "approved", "rights_holder": "x", "evidence_ref": "contract-1", "locales": ["en"], "territories": ["WORLD"],
                                "formats": ["web"], "commercial_allowed": True, "text_ingestion_allowed": True,
                                "translation_allowed": True}, "test")
    _translate(nid, 1)
    ch = _ch(nid, 1)
    assert _ct(ch.id, "ru").status == "paused" and "locale ru" in _ct(ch.id, "ru").reason
    assert _ct(ch.id, "en").status == "qa"


def test_names_wait_for_editor_when_auto_lock_is_off(seeded, mock_translator):
    nid = _import_and_analyse()
    with session_scope() as db:
        settings_store.set_value(db, "glossary_auto_lock", False, by="t")
    _translate(nid, 1, ("ru",))
    ch = _ch(nid, 1)
    ct = _ct(ch.id, "ru")
    assert ct.status == "review_required" and "names proposed" in ct.reason
    with session_scope() as db:
        props = db.scalars(select(EntityLocalization).where(EntityLocalization.novel_id == nid,
                                                            EntityLocalization.locale == "ru")).all()
        assert props and all(p.status == "proposed" and p.origin == "ai" for p in props)
        from app.services.knowledge import glossary

        for p in props:
            glossary.lock(db, p.entity_id, "ru", "editor")
    _translate(nid, 1, ("ru",), force=True)
    assert _ct(ch.id, "ru").status == "qa"


def test_manual_edit_is_checked(seeded, mock_translator):
    nid = _import_and_analyse()
    _translate(nid, 1, ("ru",))
    ch = _ch(nid, 1)
    blocks = _blocks(ch.id, "ru")
    first = next(iter(blocks))
    with session_scope() as db:
        r = pipeline.save_manual(db, ch.id, "ru", {first: blocks[first] + " 好"}, "editor")
        assert r.stage == "manual" and r.findings[0]["code"] == "chinese_remnant"
    assert _ct(ch.id, "ru").status == "review_required"
    with session_scope() as db:
        r = pipeline.save_manual(db, ch.id, "ru", {first: blocks[first] + " (правка)"}, "editor")
        assert not r.findings
    assert _ct(ch.id, "ru").status == "qa"
    with session_scope() as db, pytest.raises(Exception, match="unknown block"):
        pipeline.save_manual(db, ch.id, "ru", {"no-such-block": "x"}, "editor")


def test_tick_respects_operating_mode(seeded, mock_translator):
    _import_and_analyse()
    with session_scope() as db:
        assert pipeline.translation_tick(db) == 0  # manual mode: nothing queued
        assert db.query(ChapterTranslation).filter_by(status="review_required").count() > 0  # names not locked yet
        settings_store.set_value(db, "operating_mode", "semi_automatic", by="t")
        settings_store.set_value(db, "translation_chapters_per_tick", 2, by="t")
    with session_scope() as db:
        assert pipeline.translation_tick(db) == 4  # 2 chapters x RU/EN, lowest first
    run_jobs(max_rounds=50)
    with session_scope() as db:
        done = db.scalars(select(ChapterTranslation.sequence).where(ChapterTranslation.status == "qa")).all()
        assert sorted(done) == [1, 1, 2, 2]


def test_translation_api(client, mock_translator):
    nid = _import_and_analyse()
    ch = _ch(nid, 1)
    r = client.post(f"/api/v1/chapters/{ch.id}/translate", json={"locales": ["ru"]})
    assert r.status_code == 200 and r.json()["queued"] == ["ru"]
    run_jobs(max_rounds=50)
    ov = client.get(f"/api/v1/novels/{nid}/translations").json()
    assert ov["by_locale"]["ru"]["qa"] == 1
    v = client.get(f"/api/v1/chapters/{ch.id}/translations/ru").json()
    assert v["status"] == "qa" and len(v["blocks"]) == len(v["source_blocks"]) and v["revisions"]
    bid = v["blocks"][0]["block_id"]
    r = client.post(f"/api/v1/chapters/{ch.id}/translations/ru/edit", json={"blocks": {bid: v["blocks"][0]["text"] + "!"}})
    assert r.status_code == 200 and r.json()["stage"] == "manual" and r.json()["findings"] == []
    assert client.post(f"/api/v1/chapters/{ch.id}/translations/de/edit", json={"blocks": {}}).status_code == 400
