"""Source Intelligence Engine, milestone A: registry, policy/rights gates, import runs, block IDs,
transactional outbox and the Story Intelligence handoff. All data is the synthetic fixture novel."""
import json
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import FetchBlocked, FetchFailed, ValidationFailed
from app.models import (
    ConsumerReceipt,
    ImportRun,
    Job,
    Notification,
    Novel,
    OutboxEvent,
    ParserReport,
    Source,
    SourceAdapter,
    SourceChapter,
    SourceRevision,
    StoryIntake,
)
from app.models.base import utcnow
from app.services import imports, outbox, rights
from app.services.jobs import engine
from app.services.sources import file_import, ingest, policy
from app.services.sources.fetcher import SafeFetcher
from app.services.sources.registry import CANDIDATES, seed_candidates
from app.services.sources.revisions import align_blocks
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_NOVEL_URL


def _fixture_source(db) -> Source:
    return db.scalar(select(Source).where(Source.domain == "novel-fixture.test"))


def _set_fixture(root: str):
    with session_scope() as db:
        src = _fixture_source(db)
        ad = db.get(SourceAdapter, src.active_adapter_id)
        ad.config = {**ad.config, "fixture_root": root}


def _novel() -> str:
    with session_scope() as db:
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        return n.id


def _run(nid, mode="test_10", **kw) -> ImportRun:
    with session_scope() as db:
        run, _ = imports.create_run(db, novel_id=nid, mode=mode, requested_by="test", **kw)
        rid = run.id
    run_jobs()
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        run = db.get(ImportRun, rid)
        db.expunge(run)
        return run


def _approve_rights(db, nid, **over):
    data = {"status": "approved", "evidence_ref": "contract #TEST-1 (synthetic)", "locales": ["ru", "en"],
            "territories": ["WORLD"], "formats": ["web"], "commercial_allowed": True, "translation_allowed": True,
            "text_ingestion_allowed": True}
    data.update(over)
    return rights.upsert(db, nid, data, changed_by="test")


# ------------------------------------------------------------------ registry & gates

def test_candidate_sources_seeded_disabled_and_refused(seeded):
    with session_scope() as db:
        added = seed_candidates(db)
        assert len(added) == len(CANDIDATES) == 10
        assert seed_candidates(db) == []  # idempotent
        for s in db.scalars(select(Source).where(Source.is_candidate.is_(True))).all():
            assert s.status == "disabled" and not s.collection_allowed and not s.metadata_allowed
            assert s.work_rights_required
            d = policy.metadata_decision(s)
            assert not d.allowed and d.code in ("collection_not_allowed", "candidate_not_reviewed")
        jj = db.scalar(select(Source).where(Source.domain == "jjwxc.net"))
        jj.metadata_allowed = True  # even with a permission flag, an unreviewed candidate is refused
        assert policy.metadata_decision(jj).code == "candidate_not_reviewed"
        vs = db.scalar(select(Source).where(Source.domain == "vsedoramy.ru"))
        assert vs.allowed_paths == ["/chinese-drama/"] and vs.roles == ["drama_discovery"]
    with session_scope() as db, pytest.raises(FetchBlocked):
        ingest.add_novel(db, "https://www.jjwxc.net/onebook.php?novelid=1", "t")


def test_allowed_paths_enforced_on_every_request():
    f = SafeFetcher(domain="example.com", resolver=lambda h: ["93.184.216.34"], respect_robots=False,
                    allowed_paths=["/book/"])
    with pytest.raises(FetchBlocked) as e:
        f.get("https://example.com/admin/")
    assert e.value.code == "path_not_allowed"


def test_rights_gate_blocks_text_until_rights_granted(seeded, strict_rights):
    with session_scope() as db:
        _fixture_source(db).work_rights_required = True
    nid = _novel()
    run = _run(nid)
    assert run.status == "blocked_rights" and run.job_id is None and "unknown rights" in run.error
    meta = _run(nid, mode="metadata_only")  # metadata discovery is a separate permission
    assert meta.status == "completed"
    with session_scope() as db:
        assert db.get(Novel, nid).chapter_count == 12
        assert db.query(SourceRevision).count() == 0  # no text was fetched
        _approve_rights(db, nid, text_ingestion_allowed=False)
    assert _run(nid).status == "blocked_rights"  # approved for translation but not for text ingestion
    with session_scope() as db:
        _approve_rights(db, nid)
    ok = _run(nid)
    assert ok.status == "completed"
    with session_scope() as db:
        assert db.query(StoryIntake).filter_by(status="ready").count() == 10
        rights.upsert(db, nid, {"status": "revoked"}, changed_by="test")
    with session_scope() as db:  # revocation re-evaluates the handoff queue
        assert db.query(StoryIntake).filter_by(status="blocked_rights").count() == 10
        with pytest.raises(Exception, match="rights status is revoked"):
            policy.ensure_text_allowed(db, _fixture_source(db), db.get(Novel, nid))


# ------------------------------------------------------------------ first deliverable: 10 chapters, twice

def test_ten_consecutive_chapters_twice_without_duplicates_and_handoff(seeded, strict_rights):
    nid = _novel()
    first = _run(nid)
    assert first.status == "completed", first.error
    assert first.counts["selected"] == 10 and first.counts["jobs"] == {"succeeded": 10}
    with session_scope() as db:
        chs = db.query(SourceChapter).filter_by(novel_id=nid).order_by(SourceChapter.sequence).all()
        assert [c.status for c in chs[:10]] == ["fetched"] * 10
        assert chs[10].status == "pending" and chs[11].status == "missing"  # outside the test range / VIP
        assert all(c.validation_state == "valid" for c in chs[:10])
        assert db.query(SourceRevision).count() == 10
        evs = db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)).all()
        assert [e.event_type for e in evs] == ["chapter.ingested"] * 10
        assert all(e.status == "delivered" for e in evs)
        intake = db.query(StoryIntake).order_by(StoryIntake.sequence).all()
        assert [i.sequence for i in intake] == list(range(1, 11))
        assert all(i.status == "ready" for i in intake)
        assert all(i.translation_ready == {"ru": False, "en": False} for i in intake)  # no rights: no translation
        rev2 = db.query(SourceRevision).filter_by(chapter_id=chs[1].id).one()
        assert len(rev2.blocks) == len(rev2.paragraphs) == 9 and rev2.raw_sha256  # two pages joined
        assert rev2.evidence["permission_evidence"] and rev2.evidence["adapter_version"] == 1
    second = _run(nid)
    assert second.status == "completed" and second.counts["jobs"] == {"succeeded": 10}
    with session_scope() as db:
        assert db.query(SourceChapter).filter_by(novel_id=nid).count() == 12
        assert db.query(SourceRevision).count() == 10  # nothing duplicated
        assert db.query(OutboxEvent).count() == 10
        assert db.query(StoryIntake).count() == 10
        results = [j.result["status"] for j in db.query(Job).filter_by(parent_job_id=second.job_id)]
        assert results == ["not_modified"] * 10  # ETag re-check: nothing downloaded again
        # rights granted later: RU/EN handoff readiness follows the current licence
        _approve_rights(db, nid, locales=["ru"])
    with session_scope() as db:
        assert {tuple(sorted(i.translation_ready.items())) for i in db.query(StoryIntake)} == {
            (("en", False), ("ru", True))}


def test_revision_keeps_block_ids_and_supersedes_handoff(seeded):
    nid = _novel()
    _run(nid)
    _set_fixture("site_v2")
    with session_scope() as db:
        ch3 = db.query(SourceChapter).filter_by(novel_id=nid, sequence=3).one()
        res = ingest.fetch_chapter(db, ch3.id)
        assert res["status"] == "new_revision" and res["revision"] == 2
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        ch3 = db.query(SourceChapter).filter_by(novel_id=nid, sequence=3).one()
        r1, r2 = db.query(SourceRevision).filter_by(chapter_id=ch3.id).order_by(SourceRevision.revision).all()
        ids1 = [b["block_id"] for b in r1.blocks]
        ids2 = [b["block_id"] for b in r2.blocks]
        assert ids1 == ids2  # one paragraph edited in place: identity kept
        assert r2.changed_block_ids == [ids1[2]] and r2.removed_block_ids == []
        assert r1.blocks[2]["sha256"] != r2.blocks[2]["sha256"]
        ev = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "chapter.revised"))
        assert ev.payload["changed_block_ids"] == [ids1[2]] and ev.payload["revision"] == 2
        rows = {i.revision: i for i in db.query(StoryIntake).filter_by(chapter_id=ch3.id)}
        assert rows[1].status == "superseded" and rows[2].status == "ready"
        assert rows[2].changed_block_ids == [ids1[2]]


def test_align_blocks_insert_delete_replace():
    cid = "00000000-0000-0000-0000-000000000001"
    base = align_blocks(cid, 1, ["a", "b", "c", "d"], None)
    ids = [b["block_id"] for b in base["blocks"]]
    out = align_blocks(cid, 2, ["a", "x", "b", "d", "e"], base["blocks"])  # insert x, delete c, append e
    new_ids = [b["block_id"] for b in out["blocks"]]
    assert new_ids[0] == ids[0] and new_ids[2] == ids[1] and new_ids[3] == ids[3]
    assert out["removed"] == [ids[2]] and set(out["added"]) == {new_ids[1], new_ids[4]}
    assert align_blocks(cid, 2, ["a", "b", "c", "d"], base["blocks"])["blocks"] == base["blocks"]
    assert align_blocks(cid, 1, ["a"], None) == align_blocks(cid, 1, ["a"], None)  # deterministic


# ------------------------------------------------------------------ access restrictions

@pytest.mark.parametrize("root,code", [("site_blocked", "access_restricted_403"), ("site_captcha", "captcha_detected")])
def test_access_denial_stops_source_and_cancels_queue(seeded, root, code):
    _set_fixture(root)
    nid = _novel()
    run = _run(nid)
    assert run.status == "blocked_access"
    with session_scope() as db:
        src = _fixture_source(db)
        assert src.health_status == "blocked_access" and src.status == "paused" and code in src.blocked_reason
        chs = {c.sequence: c for c in db.query(SourceChapter).filter_by(novel_id=nid)}
        assert all(chs[i].status == "fetched" for i in (1, 2, 3))
        assert all(chs[i].current_revision == 0 for i in range(4, 11))  # nothing after the denial
        jobs = db.query(Job).filter_by(parent_job_id=run.job_id).all()
        assert sum(j.status == "cancelled" for j in jobs) == 6  # chapters 5..10 never requested
        assert db.query(ParserReport).filter_by(kind="blocked_access").count() == 1
        assert db.query(Notification).filter(Notification.title.like("Source blocked access%")).count() == 1
        assert db.query(OutboxEvent).filter_by(event_type="source.blocked").count() == 1
        # new work is refused until an admin clears the block after obtaining permission
        with pytest.raises(FetchBlocked) as e:
            policy.ensure_metadata_allowed(src)
        assert e.value.code == "source_blocked_access"
    assert _run(nid).status == "blocked_access"


def test_rate_limit_sets_cooldown_from_retry_after(seeded):
    _set_fixture("site_ratelimited")
    nid = _novel()
    with session_scope() as db:
        ingest.sync_novel(db, nid)
        ch = {c.sequence: c.id for c in db.query(SourceChapter).filter_by(novel_id=nid)}
    with session_scope() as db, pytest.raises(FetchFailed) as e:
        ingest.fetch_chapter(db, ch[4])
    assert e.value.code == "http_429" and e.value.retryable
    with session_scope() as db:
        src = _fixture_source(db)
        assert src.health_status == "cooldown"
        assert timedelta(seconds=100) < src.blocked_until - utcnow() <= timedelta(seconds=120)
    with session_scope() as db, pytest.raises(FetchFailed) as e:
        ingest.fetch_chapter(db, ch[5])  # refused locally during the cooldown, no request sent
    assert e.value.code == "source_cooldown" and e.value.retryable


# ------------------------------------------------------------------ import run controls

def test_dry_run_estimates_without_fetching_text(seeded):
    nid = _novel()
    run = _run(nid, dry_run=True)
    assert run.status == "dry_run_done"
    est = run.estimate
    assert est["chapters_listed"] == 12 and est["chapters_to_fetch"] == 10 and est["toc_known"]
    assert est["downstream_cost"]["total"] == "0.000000"  # mock model has zero prices
    assert set(est["downstream_cost"]["tasks"]) == {"analysis", "translation_ru", "translation_en"}
    assert est["gates"]["text"]["allowed"] and est["gates"]["metadata"]["allowed"]
    with session_scope() as db:
        assert db.query(SourceRevision).count() == 0


def test_pause_resume_cancel_and_priority(seeded):
    nid = _novel()
    with session_scope() as db:
        run, _ = imports.create_run(db, novel_id=nid, mode="test_10", requested_by="t", priority=20)
        rid, jid = run.id, run.job_id
        assert db.get(Job, jid).priority == 20
    assert engine.execute(jid, worker_id="w") == "succeeded"  # queues 10 children
    with session_scope() as db:
        run = db.get(ImportRun, rid)
        assert imports.pause(db, run) == 10 and run.status == "paused"
    assert run_jobs() == []  # nothing runs while paused
    with session_scope() as db:
        assert len(imports.resume(db, db.get(ImportRun, rid))) == 10
    run_jobs()
    with session_scope() as db:
        run = db.get(ImportRun, rid)
        assert run.status == "completed" and all(j.priority == 20 for j in
                                                 db.query(Job).filter_by(parent_job_id=jid))
    with session_scope() as db:
        run2, _ = imports.create_run(db, novel_id=nid, mode="all", requested_by="t")
        rid2, jid2 = run2.id, run2.job_id
    engine.execute(jid2, worker_id="w")
    with session_scope() as db:
        assert imports.cancel(db, db.get(ImportRun, rid2)) == 1  # chapter 11 was still queued
    assert run_jobs() == []
    with session_scope() as db:
        assert db.get(ImportRun, rid2).status == "cancelled"
        assert db.query(SourceChapter).filter_by(novel_id=nid, sequence=11).one().status == "pending"


def test_idempotency_key_returns_same_run(seeded):
    nid = _novel()
    with session_scope() as db:
        a, created_a = imports.create_run(db, novel_id=nid, mode="test_10", requested_by="t", idempotency_key="k1")
        b, created_b = imports.create_run(db, novel_id=nid, mode="test_10", requested_by="t", idempotency_key="k1")
        assert a.id == b.id and created_a and not created_b
        with pytest.raises(Exception, match="still active"):
            imports.create_run(db, novel_id=nid, mode="all", requested_by="t")


# ------------------------------------------------------------------ authorized file import

def _json_book(paras_2=("第二章第一段。", "第二章第二段。")) -> bytes:
    return json.dumps({"title_zh": "授权测试书", "author_zh": "测试作者", "aliases_zh": ["别名"],
                       "chapters": [{"title": "第一章 开端", "paragraphs": ["第一段。", "第二段。"]},
                                    {"title": "第二章 继续", "paragraphs": list(paras_2)},
                                    {"title": "第三章 结尾", "text": "最后一段。\n结束。"}]},
                      ensure_ascii=False).encode()


def test_json_file_import_requires_evidence_and_hands_off(seeded):
    with session_scope() as db, pytest.raises(ValidationFailed) as e:
        file_import.import_file(db, filename="book.json", data=_json_book(), added_by="t", evidence_ref=" ")
    assert e.value.code == "evidence_required"
    with session_scope() as db:
        res = file_import.import_file(db, filename="book.json", data=_json_book(), added_by="t",
                                      evidence_ref="licence L-1 (synthetic)")
        assert res["created"] == 3
        nid = res["novel_id"]
        n = db.get(Novel, nid)
        assert n.aliases_zh == ["别名"] and n.provenance["files"][0]["evidence_ref"] == "licence L-1 (synthetic)"
    with session_scope() as db:
        res = file_import.import_file(db, filename="book.json", data=_json_book(), novel_id=nid, added_by="t",
                                      evidence_ref="licence L-1 (synthetic)")
        assert res["unchanged"] == 3
        res = file_import.import_file(db, filename="book.json", data=_json_book(("第二章第一段。", "新增段落。")),
                                      novel_id=nid, added_by="t", evidence_ref="licence L-1 (synthetic)")
        assert res["modified"] == 1
        outbox.dispatch_pending(db)
    with session_scope() as db:
        types = sorted(e.event_type for e in db.query(OutboxEvent))
        assert types == ["chapter.ingested"] * 3 + ["chapter.revised"]
        assert db.query(StoryIntake).filter_by(status="ready").count() == 3
        assert db.query(StoryIntake).filter_by(status="superseded").count() == 1
        assert db.query(ImportRun).filter_by(novel_id=nid).count() == 3
    with session_scope() as db, pytest.raises(ValidationFailed, match="no text"):
        bad = json.dumps({"chapters": [{"title": "第一章", "paragraphs": [" "]}]}).encode()
        file_import.import_file(db, filename="b.json", data=bad, added_by="t", evidence_ref="x")


# ------------------------------------------------------------------ outbox guarantees

def test_events_carry_no_text_and_consumers_are_idempotent(seeded):
    nid = _novel()
    _run(nid)
    with session_scope() as db:
        texts = [p for r in db.query(SourceRevision) for p in r.paragraphs]
        for e in db.query(OutboxEvent):
            dump = json.dumps(e.payload, ensure_ascii=False)
            assert not any(t in dump for t in texts if len(t) > 8)
            assert {"event_id", "schema_version", "occurred_at", "provenance", "rights_state"} <= set(e.payload)
        assert db.query(ConsumerReceipt).count() == 10
        for e in db.query(OutboxEvent):  # simulate redelivery
            e.status = "pending"
        outbox.dispatch_pending(db)
    with session_scope() as db:
        assert db.query(ConsumerReceipt).count() == 10 and db.query(StoryIntake).count() == 10
    with pytest.raises(ValueError):
        with session_scope() as db:
            outbox.emit(db, "chapter.ingested", "chapter", "x", {"content_text": "secret"})


def test_failing_consumer_retries_then_dead_letters(seeded, monkeypatch):
    calls = {"n": 0}

    def boom(db, ev):
        calls["n"] += 1
        raise RuntimeError("consumer down")

    monkeypatch.setitem(outbox.CONSUMERS, "test.failing", outbox.Consumer("test.failing", ("source.blocked",), boom))
    with session_scope() as db:
        ev = outbox.emit(db, "source.blocked", "source", "s1", {"source_id": "s1"})
        eid = ev.event_id
    for _ in range(outbox.MAX_ATTEMPTS):
        with session_scope() as db:
            db.get(OutboxEvent, eid).next_attempt_at = utcnow()
        with session_scope() as db:
            outbox.dispatch_pending(db)
    with session_scope() as db:
        ev = db.get(OutboxEvent, eid)
        assert ev.status == "dead" and ev.attempts == outbox.MAX_ATTEMPTS and calls["n"] == outbox.MAX_ATTEMPTS
        assert db.query(Notification).filter(Notification.title.like("Event dead-lettered%")).count() == 1
        outbox.redrive(db, eid)
        assert db.get(OutboxEvent, eid).status == "pending"


# ------------------------------------------------------------------ API

def test_api_imports_and_candidate_review(client):
    r = client.post("/api/novels", json={"url": FIXTURE_NOVEL_URL, "monitoring": False})
    nid = r.json()["novel"]["id"]
    run_jobs()  # initial novel.sync from the existing endpoint
    body = {"novel_id": nid, "mode": "test_10", "priority": 30}
    a = client.post("/api/v1/imports", json=body, headers={"Idempotency-Key": "abc"})
    b = client.post("/api/v1/imports", json=body, headers={"Idempotency-Key": "abc"})
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"] and not b.json()["created"]
    assert a.json()["estimate"]["chapters_to_fetch"] == 10
    run_jobs()
    rid = a.json()["id"]
    got = client.get(f"/api/v1/imports/{rid}").json()
    assert got["status"] == "completed"
    with session_scope() as db:
        outbox.dispatch_pending(db)
    intake = client.get("/api/v1/intake", params={"novel_id": nid}).json()
    assert len(intake) == 11 and all(i["status"] == "ready" for i in intake)  # 11 from novel add, 0 new
    assert client.get("/api/v1/events", params={"event_type": "chapter.ingested"}).json()
    assert client.post(f"/api/v1/imports/{rid}/pause").status_code == 400  # finished runs cannot be paused
    with session_scope() as db:
        seed_candidates(db)
        qid = str(db.scalar(select(Source.id).where(Source.domain == "qidian.com")))
    assert client.patch(f"/api/sources/{qid}", json={"status": "active"}).status_code == 400
    assert client.patch(f"/api/sources/{qid}", json={"is_candidate": False}).status_code == 400
    assert client.patch(f"/api/sources/{qid}", json={"metadata_allowed": True}).status_code == 400
    ok = client.patch(f"/api/sources/{qid}", json={"is_candidate": False, "terms_reviewed_at": str(date.today()),
                                                    "terms_url": "https://example.org/terms"})
    assert ok.status_code == 200 and ok.json()["is_candidate"] is False
    assert ok.json()["collection_allowed"] is False  # review alone grants nothing
    cands = client.get("/api/sources", params={"candidates": True}).json()
    assert len(cands) == 9
