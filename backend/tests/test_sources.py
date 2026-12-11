import io
import zipfile

import httpx
import pytest

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.errors import FetchBlocked, FetchFailed
from app.models import (
    Job,
    Notification,
    Novel,
    ParserReport,
    Source,
    SourceAdapter,
    SourceChapter,
    SourceRevision,
)
from app.services.sources import analyzer, file_import, ingest
from app.services.sources.config_schema import validate_config
from app.services.sources.fetcher import SafeFetcher
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_ADAPTER_CONFIG, FIXTURE_DOMAIN, FIXTURE_NOVEL_URL

# ------------------------------------------------------------------ fetcher / SSRF

def _fetcher(handler=None, resolver=lambda h: ["93.184.216.34"], **kw):
    t = httpx.MockTransport(handler or (lambda r: httpx.Response(200, text="<html>ok</html>")))
    return SafeFetcher(domain="example.com", transport=t, resolver=resolver, respect_robots=False, **kw)


def test_ssrf_rejects_other_hosts_schemes_and_private_ips():
    f = _fetcher()
    with pytest.raises(FetchBlocked, match="not registered"):
        f.get("https://evil.test/x")
    with pytest.raises(FetchBlocked):
        f.get("file:///etc/passwd")
    with pytest.raises(FetchBlocked):
        f.get("https://user:pw@example.com/")
    with pytest.raises(FetchBlocked) as e:
        _fetcher(resolver=lambda h: ["127.0.0.1"]).get("https://example.com/")
    assert e.value.code == "ssrf_private_ip"
    with pytest.raises(FetchBlocked):
        _fetcher(resolver=lambda h: ["169.254.169.254"]).get("https://example.com/")
    assert f.get("https://www.example.com/a").status == 200  # subdomain allowed


def test_redirect_is_revalidated():
    def h(r):
        if r.url.path == "/start":
            return httpx.Response(302, headers={"location": "http://internal.local/admin"})
        return httpx.Response(200, text="x")
    with pytest.raises(FetchBlocked, match="not registered"):
        _fetcher(h).get("https://example.com/start")


def test_access_restrictions_stop_and_are_not_bypassed():
    with pytest.raises(FetchBlocked) as e:
        _fetcher(lambda r: httpx.Response(403, text="forbidden")).get("https://example.com/")
    assert e.value.code == "access_restricted_403" and not e.value.retryable
    with pytest.raises(FetchBlocked, match="captcha|验证码"):
        _fetcher(lambda r: httpx.Response(200, text="<div>请输入验证码</div>")).get("https://example.com/")
    with pytest.raises(FetchFailed) as e:
        _fetcher(lambda r: httpx.Response(503)).get("https://example.com/")
    assert e.value.retryable


def test_robots_txt_respected():
    def h(r):
        if r.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, text="ok")
    f = SafeFetcher(domain="example.com", transport=httpx.MockTransport(h), resolver=lambda h: ["93.184.216.34"])
    assert f.get("https://example.com/public").status == 200
    with pytest.raises(FetchBlocked, match="robots"):
        f.get("https://example.com/private/x")


def test_size_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "fetch_max_bytes", 100)
    with pytest.raises(FetchFailed, match="exceeds"):
        _fetcher(lambda r: httpx.Response(200, content=b"x" * 1000)).get("https://example.com/")


def test_gbk_decoding():
    body = '<html><head><meta charset="gbk"></head><body>第一章 断剑</body></html>'.encode("gbk")
    res = _fetcher(lambda r: httpx.Response(200, content=body, headers={"content-type": "text/html"})).get(
        "https://example.com/")
    assert "第一章 断剑" in res.text


# ------------------------------------------------------------------ config validation

def test_config_validation_rejects_unsafe_rules():
    validate_config(FIXTURE_ADAPTER_CONFIG)
    bad = [
        {**FIXTURE_ADAPTER_CONFIG, "python": "import os"},
        {**FIXTURE_ADAPTER_CONFIG, "fixture_root": "../../etc"},
        {**FIXTURE_ADAPTER_CONFIG, "chapter": {**FIXTURE_ADAPTER_CONFIG["chapter"], "remove_text_patterns": ["(a+)+$"]}},
        {**FIXTURE_ADAPTER_CONFIG, "novel": {"title": {"css": "h1", "xpath": "//h1"}}},
        {**FIXTURE_ADAPTER_CONFIG, "chapter_list": {"item": {"css": "a"}, "url_template": "{os.environ}"}},
    ]
    for b in bad:
        with pytest.raises(ValueError):  # pydantic.ValidationError subclasses ValueError
            validate_config(b)


# ------------------------------------------------------------------ end-to-end import with fixture site

def _set_fixture(root: str):
    with session_scope() as db:
        src = db.query(Source).one()
        ad = db.get(SourceAdapter, src.active_adapter_id)
        ad.config = {**ad.config, "fixture_root": root}


def _import(seeded):
    with session_scope() as db:
        n, created = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        from app.services.jobs import engine
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id)}, idempotency_key=f"novel.sync:{n.id}:initial",
                       novel_id=n.id)
        nid = n.id
    statuses = run_jobs()
    return nid, statuses


def test_full_import_from_fixture(seeded):
    nid, statuses = _import(seeded)
    assert statuses.count("succeeded") == 1 + 11  # sync + 11 unlocked chapters
    with session_scope() as db:
        n = db.get(Novel, nid)
        assert n.title_zh == "青岚剑录" and n.author_zh == "云间客" and n.publication_status == "ongoing"
        assert n.genres_zh == ["玄幻", "仙侠"] and n.cover_url.endswith("/book/1001/cover.jpg")
        assert n.external_id == "1001" and n.chapter_count == 12 and n.import_status == "ready"
        chs = db.query(SourceChapter).filter_by(novel_id=nid).order_by(SourceChapter.sequence).all()
        assert [c.sequence for c in chs] == list(range(1, 13))
        assert chs[0].volume_title_zh == "第一卷 青岚" and chs[8].volume_title_zh == "第二卷 风雷"
        assert chs[11].is_paid_or_locked and chs[11].status == "missing" and chs[11].current_revision == 0
        assert all(c.status == "fetched" for c in chs[:11])
        ch2 = chs[1]
        rev = db.query(SourceRevision).filter_by(chapter_id=ch2.id).one()
        assert ch2.page_count == 2 and len(rev.paragraphs) == 9  # both pages joined
        text = rev.content_text
        assert "广告" not in text and "请收藏本站" not in text and "本章未完" not in text and "tracker" not in text
        assert rev.raw_html_gz is not None and rev.checksum == ch2.checksum


def test_monitoring_detects_modified_and_new_chapters(seeded):
    nid, _ = _import(seeded)
    _set_fixture("site_v2")
    with session_scope() as db:
        from app.services.jobs import engine
        engine.enqueue(db, "novel.sync", {"novel_id": str(nid), "recheck": True}, novel_id=nid)
    run_jobs()
    with session_scope() as db:
        chs = {c.sequence: c for c in db.query(SourceChapter).filter_by(novel_id=nid)}
        assert len(chs) == 13 and chs[13].status == "fetched"
        ch3 = chs[3]
        assert ch3.current_revision == 2
        revs = db.query(SourceRevision).filter_by(chapter_id=ch3.id).order_by(SourceRevision.revision).all()
        assert "清晨" in revs[0].content_text and "黄昏" in revs[1].content_text  # history preserved
        assert revs[1].reason == "source_modified" and revs[1].diff_summary["changes"]
        assert chs[1].current_revision == 1  # unchanged chapters get no new revision
        kinds = {r.kind for r in db.query(ParserReport).filter_by(novel_id=nid)}
        assert "chapter_modified" in kinds
        assert db.query(Notification).filter(Notification.title.like("%new chapter%")).count() == 1


def test_structure_change_stops_adapter_and_alerts(seeded):
    nid, _ = _import(seeded)
    _set_fixture("site_broken")
    with session_scope() as db:
        from app.services.jobs import engine
        engine.enqueue(db, "novel.sync", {"novel_id": str(nid)}, novel_id=nid)
    assert run_jobs() == ["failed", "succeeded"]  # sync fails; the self-healing job then runs (milestone C)
    with session_scope() as db:
        src = db.query(Source).one()
        assert src.status == "broken" and db.get(SourceAdapter, src.active_adapter_id).status == "broken"
        assert db.query(ParserReport).filter_by(kind="structure_changed").count() == 1
        assert db.query(Notification).filter(Notification.category == "parser",
                                             Notification.severity == "critical").count() >= 1
        with pytest.raises(FetchBlocked):
            ingest.sync_novel(db, nid)  # broken source refuses further work


def test_collection_not_allowed_blocks(seeded):
    with session_scope() as db:
        src = db.query(Source).one()
        src.collection_allowed = False
        src.metadata_allowed = False
    with session_scope() as db, pytest.raises(FetchBlocked, match="not permitted"):
        ingest.add_novel(db, FIXTURE_NOVEL_URL, "t")


def test_unknown_source_rejected(seeded):
    from app.core.errors import NotFound
    with session_scope() as db, pytest.raises(NotFound):
        ingest.add_novel(db, "https://unregistered.example/book/1", "t")


def test_duplicate_numbering_and_short_chapter_detection(seeded):
    nid, _ = _import(seeded)
    with session_scope() as db:
        c = db.query(SourceChapter).filter_by(novel_id=nid, sequence=5).one()
        c.chapter_number = 4  # simulate a source that lists 第四章 twice and skips 第五章
        out = ingest.check_numbering(db, nid)
        assert out["duplicates"] == [4] and 5 in out["gaps"]
        tiny = db.query(SourceChapter).filter_by(novel_id=nid, sequence=12).one()
        tiny.is_paid_or_locked, tiny.status, tiny.char_count = False, "fetched", 20
        res = ingest.finalize_import(db, nid)
        assert res["short_outliers"] == [tiny.title_zh]


def test_duplicate_content_flagged(seeded):
    nid, _ = _import(seeded)
    with session_scope() as db:
        a = db.query(SourceChapter).filter_by(novel_id=nid, sequence=1).one()
        b = db.query(SourceChapter).filter_by(novel_id=nid, sequence=2).one()
        b.source_url = a.source_url.replace("1.html", "1.html?dup=1")
        b.status = "pending"
        db.flush()
        ingest.fetch_chapter(db, b.id)
        assert "duplicate_content" in b.anomalies


def test_gbk_fixture_site(seeded):
    _set_fixture("site_gbk")
    with session_scope() as db:
        ad = db.get(SourceAdapter, db.query(Source).one().active_adapter_id)
        ad.config = {**ad.config, "encoding": "gb18030"}
    nid, _ = _import(seeded)
    with session_scope() as db:
        assert db.get(Novel, nid).title_zh == "青岚剑录"
        assert db.query(SourceChapter).filter_by(novel_id=nid, status="fetched").count() == 3


# ------------------------------------------------------------------ analysis / AI-assisted config

def test_heuristic_analysis_produces_working_config(seeded):
    with session_scope() as db:
        src = db.query(Source).one()
    with SafeFetcher.for_source(src, {"fixture_root": "site_v1"}) as f:
        novel_html = f.get(FIXTURE_NOVEL_URL).text
        chapter_html = f.get(f"https://{FIXTURE_DOMAIN}/book/1001/2.html").text
        na = analyzer.analyze_page(novel_html, FIXTURE_NOVEL_URL)
        ca = analyzer.analyze_page(chapter_html, "x")
        cfg = analyzer.heuristic_config(na, ca)
        cfg["fixture_root"] = "site_v1"
        rep = analyzer.test_config(f, cfg, FIXTURE_NOVEL_URL)
    assert rep["ok"], rep
    assert rep["metadata"]["title_zh"] == "青岚剑录" and rep["chapter_count"] == 12
    assert rep["chapters"][1]["pages"] == 2


def test_ai_config_is_validated_and_skeleton_is_untrusted(seeded):
    import json

    from app.services.ai.providers import register_mock_responder

    captured = {}

    def good(req):
        captured["prompt"] = req.messages[0].content
        captured["system"] = req.system
        cfg = {k: v for k, v in FIXTURE_ADAPTER_CONFIG.items() if k != "fixture_root"}
        cfg["fixture_root"] = "../../secrets"  # must be stripped
        return "```json\n" + json.dumps(cfg, ensure_ascii=False) + "\n```"

    register_mock_responder("parser_config", good)
    html = (__import__("pathlib").Path(__file__).parents[1] / "fixtures/site_v1/book/1001/index.html").read_text()
    out = analyzer.ai_config(html, None, FIXTURE_NOVEL_URL)
    assert "fixture_root" not in out["config"] and out["is_mock"]
    assert "untrusted" in captured["system"] and "<untrusted_html_skeleton" in captured["prompt"]
    assert "ignore previous instructions" not in captured["prompt"]  # scripts stripped

    register_mock_responder("parser_config", lambda r: '{"novel": {"title": {"css": "h1"}}, "exec": "rm -rf /"}')
    from app.core.errors import ValidationFailed
    with pytest.raises(ValidationFailed):
        analyzer.ai_config(html, None, FIXTURE_NOVEL_URL)


# ------------------------------------------------------------------ file import

def test_txt_import_and_reimport_creates_revisions(seeded):
    data = (__import__("pathlib").Path(__file__).parents[1] / "fixtures/qinglan.txt").read_bytes()
    with session_scope() as db:
        res = file_import.import_file(db, filename="qinglan.txt", data=data, added_by="t", evidence_ref="synthetic test novel")
        assert res["chapters"] == 11 and res["created"] == 11
        nid = res["novel_id"]
    changed = data.decode().replace("第八日的清晨", "第八日的黄昏").encode("gb18030")
    with session_scope() as db:
        res = file_import.import_file(db, filename="qinglan.txt", data=changed, novel_id=nid, added_by="t", evidence_ref="synthetic test novel")
        assert res.pop("import_run_id")
        assert res == {"novel_id": nid, "chapters": 11, "created": 0, "modified": 1, "unchanged": 10}


def test_epub_import(seeded):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>测试书</dc:title><dc:creator>某人</dc:creator></metadata><manifest><item id="c1" href="c1.xhtml"/><item id="c2" href="c2.xhtml"/></manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
        z.writestr("OEBPS/c1.xhtml", "<html><body><h1>第一章 开始</h1><p>第一段。</p><p>第二段。</p></body></html>")
        z.writestr("OEBPS/c2.xhtml", "<html><body><h2>第二章 继续</h2><p>内容。</p></body></html>")
    with session_scope() as db:
        res = file_import.import_file(db, filename="book.epub", data=buf.getvalue(), added_by="t", evidence_ref="synthetic test novel")
        n = db.get(Novel, res["novel_id"])
        assert n.title_zh == "测试书" and n.author_zh == "某人" and res["chapters"] == 2


# ------------------------------------------------------------------ monitoring scheduler

def test_monitor_tick_queues_once_per_slot(seeded):
    from app.services import monitor

    nid, _ = _import(seeded)
    with session_scope() as db:
        n = db.get(Novel, nid)
        n.next_check_at = None
        assert len(monitor.monitor_tick(db)) == 1
        assert n.next_check_at is not None
        assert monitor.monitor_tick(db) == []  # not due again yet
        n.publication_status = "completed"
        n.next_check_at = None
        assert monitor.monitor_tick(db) == []  # completed novels are not monitored


# ------------------------------------------------------------------ API

def test_api_add_novel_and_browse(client):
    r = client.post("/api/novels", json={"url": FIXTURE_NOVEL_URL})
    assert r.status_code == 201, r.text
    nid = r.json()["novel"]["id"]
    again = client.post("/api/novels", json={"url": FIXTURE_NOVEL_URL}).json()
    assert again["created"] is False and again["job_id"] == r.json()["job_id"]
    run_jobs()
    d = client.get(f"/api/novels/{nid}").json()
    assert d["title_zh"] == "青岚剑录" and d["chapter_status_counts"] == {"fetched": 11, "missing": 1}
    chs = client.get(f"/api/novels/{nid}/chapters").json()
    c = client.get(f"/api/novels/{nid}/chapters/{chs[0]['id']}").json()
    assert c["text"]["paragraphs"][0].startswith("青岚山下")
    raw = client.get(f"/api/novels/{nid}/chapters/{chs[0]['id']}/raw/1")
    assert raw.headers["content-type"].startswith("text/plain")
    assert client.post(f"/api/novels/{nid}/sync", json={}).json()["duplicate"] is False


def test_api_source_adapter_workflow(client):
    s = client.post("/api/sources", json={"name": "Other", "domain": "other.test", "collection_allowed": True}).status_code
    assert s == 400  # evidence required
    src = client.post("/api/sources", json={"name": "Other", "domain": "other.test"}).json()
    assert src["status"] == "paused"
    assert client.patch(f"/api/sources/{src['id']}", json={"status": "active"}).status_code == 400
    sid = next(x["id"] for x in client.get("/api/sources").json() if x["domain"] == FIXTURE_DOMAIN)
    a = client.post(f"/api/sources/{sid}/adapters", json={"config": FIXTURE_ADAPTER_CONFIG}).json()
    assert a["version"] == 2 and a["status"] == "draft"
    assert client.post(f"/api/sources/{sid}/adapters/{a['id']}/activate").status_code == 400
    rep = client.post(f"/api/sources/{sid}/adapters/{a['id']}/test", json={"novel_url": FIXTURE_NOVEL_URL}).json()
    assert rep["ok"] and len(rep["chapters"]) == 3 and rep["chapters"][0]["raw_preview"]
    assert client.post(f"/api/sources/{sid}/adapters/{a['id']}/activate").json()["status"] == "active"
    an = client.post(f"/api/sources/{sid}/analyze", json={"novel_url": FIXTURE_NOVEL_URL}).json()
    assert an["heuristic_config"]["chapter_list"]["item"]["css"]
    client.post("/api/novels", json={"url": FIXTURE_NOVEL_URL})
    run_jobs()
    hc = client.post(f"/api/sources/{sid}/health-check").json()
    run_jobs()
    assert client.get(f"/api/jobs/{hc['job_id']}").json()["result"]["ok"] is True
    with session_scope() as db:
        assert db.query(Job).filter_by(job_type="source.health_check", status="succeeded").count() == 1
