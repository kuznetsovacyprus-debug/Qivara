"""Source Intelligence Engine, milestone B: chapter paging (TOC, in-chapter pages, next-chapter links),
JSON-LD, conditional requests, circuit breaker, host concurrency, completeness checks, fixture regression
tests, Jinjiang preset, owner approval, bulk CSV and manual review. Synthetic fixtures only."""
import io
import time
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import FetchFailed
from app.core.ratelimit import host_slot
from app.models import (
    AuditLog,
    FetchValidator,
    ImportRun,
    Novel,
    OutboxEvent,
    ParserReport,
    Source,
    SourceAdapter,
    SourceChapter,
    StoryIntake,
)
from app.models.base import utcnow
from app.services import imports, outbox
from app.services.sources import analyzer, ingest, policy
from app.services.sources.config_schema import validate_config
from app.services.sources.fetcher import SafeFetcher
from app.services.sources.presets import JJWXC
from app.services.sources.registry import seed_candidates
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_ADAPTER_CONFIG, FIXTURE_NOVEL_URL, NEXTLINK_ADAPTER_CONFIG


def _src(db) -> Source:
    return db.scalar(select(Source).where(Source.domain == "novel-fixture.test"))


def _use_config(cfg: dict):
    with session_scope() as db:
        ad = db.get(SourceAdapter, _src(db).active_adapter_id)
        ad.config = validate_config(cfg).model_dump(exclude_none=True)


def _novel() -> str:
    with session_scope() as db:
        return ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")[0].id


def _run(nid, mode="test_10", **kw) -> ImportRun:
    with session_scope() as db:
        rid = imports.create_run(db, novel_id=nid, mode=mode, requested_by="t", **kw)[0].id
    run_jobs()
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        r = db.get(ImportRun, rid)
        db.expunge(r)
        return r


# ------------------------------------------------------------------ paging through chapters

def test_next_link_mode_walks_chapters_with_jsonld_metadata(seeded):
    _use_config(NEXTLINK_ADAPTER_CONFIG)
    nid = _novel()
    with session_scope() as db:
        out = ingest.sync_novel(db, nid)
        assert out["chapters_listed"] == 12 and out["new_chapters"] == 12
        n = db.get(Novel, nid)
        assert n.author_zh == "云间客" and n.description_zh and n.genres_zh == ["玄幻", "仙侠"]
        assert n.aliases_zh == ["青岚录"] and n.cover_url.endswith("/book/1001/cover.jpg")
        assert set(n.provenance["jsonld_fields"]) >= {"author_zh", "description_zh", "genres_zh", "cover_url"}
        chs = db.query(SourceChapter).filter_by(novel_id=nid).order_by(SourceChapter.sequence).all()
        assert [c.source_url.rsplit("/", 1)[1] for c in chs] == [f"{i}.html" for i in range(1, 13)]
        assert chs[2].title_zh.startswith("第三章")  # reached through chapter 2's second page
        assert chs[11].is_paid_or_locked and chs[11].status == "missing"  # VIP page: never read
        assert db.query(ParserReport).filter_by(kind="toc_count_mismatch").count() == 0  # 共12章 matches
    run = _run(nid)
    assert run.status == "completed" and run.counts["chapters"] == {"fetched": 10}
    # the site adds chapter 13 behind the VIP chapter: monitoring walks past the locked page
    _use_config({**NEXTLINK_ADAPTER_CONFIG, "fixture_root": "site_nextlink_v2"})
    with session_scope() as db:
        out = ingest.sync_novel(db, nid)
        assert out["new_chapters"] == 1 and out["chapters_listed"] == 13
        assert db.query(SourceChapter).filter_by(novel_id=nid, sequence=13).one().title_zh.startswith("第十三章")


def test_next_link_discovery_limit_for_test_runs(seeded):
    _use_config(NEXTLINK_ADAPTER_CONFIG)
    nid = _novel()
    run = _run(nid)  # test_10 discovers only what it needs
    assert run.status == "completed"
    with session_scope() as db:
        assert db.query(SourceChapter).filter_by(novel_id=nid).count() == 10
        assert db.query(ParserReport).filter_by(kind="toc_count_mismatch").count() == 1  # 12 declared, 10 seen
        assert db.query(ParserReport).filter_by(kind="discovery_limit").count() == 1


def test_pagination_cycle_and_limit_are_detected():
    pages = {"/c/1.html": '<div id="content"><p>第一页。</p></div><a id="next_part" href="/c/1_2.html">下</a>',
             "/c/1_2.html": '<div id="content"><p>第二页。</p></div><a id="next_part" href="/c/1.html">下</a>'}
    t = httpx.MockTransport(lambda r: httpx.Response(200, html=pages.get(r.url.path, "")))
    f = SafeFetcher(domain="example.com", transport=t, resolver=lambda h: ["93.184.216.34"], respect_robots=False)
    cfg = validate_config({**FIXTURE_ADAPTER_CONFIG, "fixture_root": None, "chapter": {
        "content": {"css": "#content"}, "paragraph_mode": "p",
        "next_page": {"css": "a#next_part", "attr": "href", "max_pages": 5}}})
    data = ingest.read_chapter(f, cfg, "https://example.com/c/1.html")
    assert data["pagination_cycle"] and not data["pagination_limit"] and len(data["urls"]) == 2
    chain = {f"/c/{i}.html": f'<div id="content"><p>页{i}。</p></div><a id="next_part" href="/c/{i + 1}.html">下</a>'
             for i in range(1, 10)}
    f2 = SafeFetcher(domain="example.com", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, html=chain.get(r.url.path, ""))), resolver=lambda h: ["93.184.216.34"],
        respect_robots=False)
    cfg2 = validate_config({**cfg.model_dump(), "chapter": {**cfg.chapter.model_dump(), "next_page": {
        "css": "a#next_part", "attr": "href", "max_pages": 3}}})
    data = ingest.read_chapter(f2, cfg2, "https://example.com/c/1.html")
    assert data["pagination_limit"] and len(data["urls"]) == 3


def test_content_checks_flag_but_never_repair():
    cfg = validate_config(FIXTURE_ADAPTER_CONFIG)
    assert "error_page" in ingest.content_anomalies(["页面不存在，请返回首页"], "错误", cfg)
    english = ["This chapter is only available in English for some reason, sorry about that friends."] * 1
    assert "unexpected_language" in ingest.content_anomalies(english, "x", cfg)
    rep = ["他一剑斩出，风雷之声大作。"] * 4
    assert "repeated_text" in ingest.content_anomalies(rep, "x", cfg)
    ok = ["青岚山下，晨雾未散，少年握紧了手中的断剑。", "他抬头望向山门，心中默念师父的叮嘱。"]
    assert ingest.content_anomalies(ok, "第一章", cfg) == []


# ------------------------------------------------------------------ conditional requests

def test_conditional_requests_skip_unchanged_toc_and_chapters(seeded):
    nid = _novel()
    _run(nid)
    with session_scope() as db:
        assert db.query(FetchValidator).count() >= 12  # novel page, TOC page 2, chapter pages
        out = ingest.sync_novel(db, nid)
        assert out["not_modified"] is True
        ch1 = db.query(SourceChapter).filter_by(novel_id=nid, sequence=2).one()  # two-page chapter
        assert ingest.fetch_chapter(db, ch1.id)["status"] == "not_modified"
    _use_config({**FIXTURE_ADAPTER_CONFIG, "fixture_root": "site_v2"})
    with session_scope() as db:
        out = ingest.sync_novel(db, nid)  # TOC page 2 changed (chapter 13): full read
        assert not out.get("not_modified") and out["new_chapters"] == 1
        ch3 = db.query(SourceChapter).filter_by(novel_id=nid, sequence=3).one()
        assert ingest.fetch_chapter(db, ch3.id)["status"] == "new_revision"


# ------------------------------------------------------------------ reliability

def test_circuit_breaker_opens_and_recovers(seeded):
    nid = _novel()
    with session_scope() as db:
        ingest.sync_novel(db, nid)
        cid = db.query(SourceChapter).filter_by(novel_id=nid, sequence=1).one().id
    failing = SafeFetcher(domain="novel-fixture.test", transport=httpx.MockTransport(lambda r: httpx.Response(503)),
                          resolver=lambda h: ["93.184.216.34"], respect_robots=False)
    for _ in range(5):
        with session_scope() as db, pytest.raises(FetchFailed):
            ingest.fetch_chapter(db, cid, fetcher=failing)
    with session_scope() as db:
        src = _src(db)
        assert src.health_status == "circuit_open" and src.circuit_opens == 1
        assert timedelta(minutes=14) < src.blocked_until - utcnow() <= timedelta(minutes=15)
        assert db.query(ParserReport).filter_by(kind="circuit_open").count() == 1
        assert policy.classify_failure(FetchFailed("x", code="http_503")) == "server_error"
    with session_scope() as db, pytest.raises(FetchFailed) as e:
        ingest.fetch_chapter(db, cid)  # refused without a request while the circuit is open
    assert e.value.code == "source_cooldown"
    with session_scope() as db:
        _src(db).blocked_until = utcnow() - timedelta(seconds=1)  # cooldown over: half-open trial
    with session_scope() as db:
        assert ingest.fetch_chapter(db, cid)["status"] == "fetched"
    with session_scope() as db:
        src = _src(db)
        assert src.health_status == "ok" and src.circuit_opens == 0 and src.blocked_until is None


def test_host_concurrency_lock():
    with host_slot("test-host", limit=1, ttl=30):
        t0 = time.time()
        with pytest.raises(FetchFailed) as e, host_slot("test-host", limit=1, ttl=30, wait_seconds=0.3):
            pass
        assert e.value.code == "host_busy" and time.time() - t0 < 3
        with host_slot("test-host", limit=2, ttl=30, wait_seconds=0.3):  # a second slot when allowed
            pass
    with host_slot("test-host", limit=1, ttl=30, wait_seconds=0.3):  # released after use
        pass


# ------------------------------------------------------------------ adapter regression fixtures and presets

def test_adapter_fixture_tests_run_with_adapter_test(seeded):
    with session_scope() as db:
        src = _src(db)
        with SafeFetcher.for_source(src, FIXTURE_ADAPTER_CONFIG) as f:
            rep = analyzer.test_config(f, FIXTURE_ADAPTER_CONFIG, FIXTURE_NOVEL_URL, sample_chapters=1)
            assert rep["ok"] and [t["ok"] for t in rep["fixture_tests"]] == [True, True, True]
            bad = {**FIXTURE_ADAPTER_CONFIG, "fixture_tests": [
                {**FIXTURE_ADAPTER_CONFIG["fixture_tests"][1], "pages": 1, "must_not_contain": ["外门"]}]}
            rep = analyzer.test_config(f, bad, FIXTURE_NOVEL_URL, sample_chapters=1)
            assert not rep["ok"] and "2 pages != 1" in rep["errors"][0]


def test_jjwxc_preset_on_synthetic_page_structure(seeded):
    cfg = {**JJWXC, "fixture_root": "site_jjwxc_like"}
    with SafeFetcher(domain="jjwxc.net", fixture_root="site_jjwxc_like", encoding="gb18030", force_https=True,
                     block_markers=JJWXC["blocked_markers"]) as f:
        rep = analyzer.test_config(f, cfg, "https://www.jjwxc.net/onebook.php?novelid=1001", sample_chapters=3)
    assert rep["ok"], rep["errors"]
    assert rep["metadata"]["title_zh"] == "青岚剑录" and rep["metadata"]["author_zh"] == "云间客"
    assert rep["metadata"]["external_id"] == "1001" and rep["metadata"]["publication_status"] == "ongoing"
    assert rep["chapter_count"] == 5 and rep["locked_count"] == 2
    c1 = rep["chapters"][0]
    assert c1["title"] == "断剑" and c1["paragraphs"] == 8
    assert not any("作者有话说" in p or "投诉" in p for p in c1["clean_preview"])


def test_approve_source_installs_preset_and_records_attestation(client):
    with session_scope() as db:
        seed_candidates(db)
        jid = str(db.scalar(select(Source.id).where(Source.domain == "jjwxc.net")))
    r = client.post(f"/api/sources/{jid}/approve")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["is_candidate"] is False and d["collection_allowed"] and d["metadata_allowed"]
    assert d["status"] == "paused" and d["allowed_paths"] == ["/onebook.php"] and d["rate_limit_per_minute"] == 6
    assert "admin@example.com" in d["permission_evidence"] and d["preset_adapter_id"]
    with session_scope() as db:
        ad = db.get(SourceAdapter, d["preset_adapter_id"])
        assert ad.status == "draft" and ad.origin == "preset"  # still has to be tested and activated
        assert db.query(AuditLog).filter_by(action="source.approved").count() == 1
    assert client.post(f"/api/sources/{jid}/approve").json()["preset_adapter_id"] is None  # idempotent


# ------------------------------------------------------------------ admin workflow

def test_bulk_csv_import_reports_each_row(client):
    with session_scope() as db:
        seed_candidates(db)
    csv_text = ("url,mode,priority\n"
                f"{FIXTURE_NOVEL_URL},test_10,40\n"
                "https://unregistered.example/book/1,,\n"
                "https://www.qidian.com/book/2290496/,metadata_only,\n"
                "ftp://bad,,\n")
    r = client.post("/api/v1/imports/bulk", files={"file": ("list.csv", io.BytesIO(csv_text.encode()), "text/csv")},
                    data={"mode": "metadata_only"})
    assert r.status_code == 201, r.text
    rows = r.json()["rows"]
    assert [x["ok"] for x in rows] == [True, False, False, False] and [x["line"] for x in rows] == [2, 3, 4, 5]
    assert "unknown_source" in rows[1]["error"] and "candidate" in rows[2]["error"]
    run_jobs()
    with session_scope() as db:
        run = db.get(ImportRun, rows[0]["run_id"])
        assert run.priority == 40 and run.status == "completed"


def test_manual_review_overrides_validation_for_one_revision(seeded):
    nid = _novel()
    _run(nid)
    with session_scope() as db:
        ch = db.query(SourceChapter).filter_by(novel_id=nid, sequence=1).one()
        ch.anomalies = ["repeated_text"]  # e.g. a poem with a deliberate refrain
        ch.validation_state = "needs_review"
        from app.services import story_intake
        story_intake.reevaluate_novel(db, nid)
        cid = ch.id
    with session_scope() as db:
        assert db.query(StoryIntake).filter_by(chapter_id=cid).one().status == "needs_review"
        assert imports.review_chapter(db, cid, "approve", "editor")["validation_state"] == "valid"
    with session_scope() as db:
        assert db.query(StoryIntake).filter_by(chapter_id=cid).one().status == "ready"
        assert imports.review_chapter(db, cid, "reject", "editor")["validation_state"] == "rejected"
    with session_scope() as db:
        assert db.query(StoryIntake).filter_by(chapter_id=cid).one().status == "needs_review"


def test_rights_granted_by_default_makes_ru_en_ready(seeded):
    nid = _novel()
    _run(nid)
    with session_scope() as db:
        rows = db.query(StoryIntake).all()
        assert len(rows) == 10 and all(r.translation_ready == {"ru": True, "en": True} for r in rows)
        ev = db.scalars(select(OutboxEvent)).first()
        assert ev.payload["rights_state"] == {"text_ingestion": True, "ru": True, "en": True}
