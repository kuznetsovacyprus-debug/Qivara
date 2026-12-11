"""Milestone C: drift detection, self-healing, regression checks, auto-activation, rollback, monitor locks."""
import json
from datetime import timedelta

from sqlalchemy import select

from app.core.db import session_scope
from app.core.ratelimit import TaskLock
from app.models import AdapterHeal, AdapterTest, Job, Notification, Novel, OutboxEvent, Source, SourceAdapter
from app.models.base import utcnow
from app.services import monitor, settings_store
from app.services.ai.providers import register_mock_responder
from app.services.jobs import engine
from app.services.sources import analyzer, healing, ingest
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_ADAPTER_CONFIG, FIXTURE_DOMAIN, FIXTURE_NOVEL_URL


def _src(db) -> Source:
    return db.scalar(select(Source).where(Source.domain == FIXTURE_DOMAIN))


def _setting(key, value):
    with session_scope() as db:
        settings_store.set_value(db, key, value, by="test")


def _import() -> str:
    with session_scope() as db:
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id), "fetch_chapters": False}, novel_id=n.id)
        nid = n.id
    run_jobs()
    return nid


def _health_check(**payload) -> list[str]:
    with session_scope() as db:
        engine.enqueue(db, "source.health_check", {"source_id": str(_src(db).id), **payload})
    return run_jobs()


def _set_root(root: str, adapter_id=None):
    with session_scope() as db:
        ad = db.get(SourceAdapter, adapter_id or _src(db).active_adapter_id)
        ad.config = {**ad.config, "fixture_root": root}


def _break_site() -> list[str]:
    """Healthy baseline check on v1, then the site's markup changes (site_broken) and a sync hits it."""
    nid = _import()
    assert _health_check() == ["succeeded"]  # records the last good extraction metrics (baseline)
    _set_root("site_broken")
    with session_scope() as db:
        engine.enqueue(db, "novel.sync", {"novel_id": str(nid), "fetch_chapters": False}, novel_id=nid)
    return run_jobs()


# ------------------------------------------------------------------ classification (unit)

def test_classify_separates_access_transient_and_drift():
    ok_rep = {"ok": True, "errors": [], "error_codes": [],
              "structure_signature": {"chapters": 13, "avg_paragraphs": 9, "avg_chars": 500}}
    base = {"chapters": 13, "avg_paragraphs": 9, "avg_chars": 500}
    assert healing.classify(ok_rep, base) == ("ok", [])
    assert healing.classify({"ok": False, "errors": ["403"], "error_codes": ["access_restricted_403"]}, base)[0] == "access"
    assert healing.classify({"ok": False, "errors": ["c"], "error_codes": ["captcha_detected"]}, base)[0] == "access"
    assert healing.classify({"ok": False, "errors": ["r"], "error_codes": ["robots_disallowed"]}, base)[0] == "access"
    assert healing.classify({"ok": False, "errors": ["t"], "error_codes": ["timeout", "http_503"]}, base)[0] == "transient"
    assert healing.classify({"ok": False, "errors": ["s"], "error_codes": ["structure_changed"]}, base)[0] == "drift"
    shrunk = {**ok_rep, "structure_signature": {"chapters": 13, "avg_paragraphs": 2, "avg_chars": 90}}
    cls, reasons = healing.classify(shrunk, base)  # still parses, but extracts far less: metric drift
    assert cls == "drift" and any("paragraphs" in r for r in reasons) and any("chars" in r for r in reasons)


def test_selector_relaxation_and_regression_checks():
    assert healing.relaxations("ul.chapter-list li.chapter") == ["li.chapter"]
    assert healing.relaxations("div.a > p.b span") == ["p.b span", "span"]
    base = {"chapters": 13, "locked": 1, "avg_paragraphs": 10, "avg_chars": 600}
    good = {"ok": True, "errors": [], "structure_signature": {"chapters": 13, "locked": 1, "avg_paragraphs": 10,
                                                             "avg_chars": 610, "fixture_tests": 3, "fixture_passed": 3}}
    r = healing.regression(good, base)
    assert r["ok"] and r["auto_eligible"]
    fewer = {**good, "structure_signature": {**good["structure_signature"], "chapters": 7}}
    assert not healing.regression(fewer, base)["ok"]
    no_fx = {**good, "structure_signature": {**good["structure_signature"], "fixture_tests": 0, "fixture_passed": 0}}
    r = healing.regression(no_fx, base)
    assert r["ok"] and not r["auto_eligible"]  # passes, but never auto-activated without fixture tests


# ------------------------------------------------------------------ drift -> heal -> review

def test_drift_pauses_adapter_and_heal_waits_for_review(seeded, client):
    assert _break_site() == ["failed", "succeeded"]  # sync fails on drift; the heal job succeeds
    with session_scope() as db:
        src = _src(db)
        failed = db.get(SourceAdapter, src.active_adapter_id)
        assert src.status == "broken" and failed.status == "broken"  # paused, nothing auto-activated
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "awaiting_review" and heal.failed_adapter_id == failed.id
        new = db.get(SourceAdapter, heal.new_adapter_id)
        assert new.status == "validated" and new.origin == "auto_heal" and new.version == 2
        rep = heal.candidates[0]
        assert rep["origin"] == "repair" and rep["ok"]
        changed = {c["field"]: c["to"] for c in rep["changes"]}
        assert changed["chapter_list.item"] == "li.chapter" and changed["chapter.content"] == "#text-body"
        # policy fields and fixture tests are carried over unchanged
        assert new.config["fixture_tests"] == failed.config["fixture_tests"]
        assert new.config["blocked_markers"] == failed.config["blocked_markers"]
        # sanitized samples: skeleton only, page scripts (with their injected instructions) removed
        samples = json.dumps(heal.samples, ensure_ascii=False)
        assert "ignore previous instructions" not in samples and "toc-items" in samples
        assert heal.samples_expire_at > utcnow() + timedelta(days=29)
        assert db.query(OutboxEvent).filter_by(event_type="adapter.failed").count() == 1
        assert db.query(Notification).filter(Notification.title.like("Parser repair ready for review%")).count() == 1
        assert db.query(AdapterTest).filter_by(kind="heal_candidate").count() >= 1
        sid, new_id, failed_id = src.id, new.id, failed.id
    # owner reviews and activates: heal confirmed, rollback chain recorded, source paused for a manual restart
    r = client.post(f"/api/sources/{sid}/adapters/{new_id}/activate")
    assert r.status_code == 200 and r.json()["previous_adapter_id"] == str(failed_id)
    detail = client.get(f"/api/sources/{sid}").json()
    assert detail["heals"][0]["status"] == "confirmed" and detail["status"] == "paused"
    assert client.get(f"/api/sources/{sid}/heals/{detail['heals'][0]['id']}").json()["samples"]["novel_skeleton"]
    # a second drift report on the same broken adapter does not open a second attempt
    with session_scope() as db:
        assert db.query(AdapterHeal).count() == 1


def test_auto_activation_then_post_activation_check_confirms(seeded):
    _setting("adapter_auto_activate", True)
    _setting("adapter_post_activation_check_minutes", 0)
    statuses = _break_site()
    assert statuses == ["failed", "succeeded", "succeeded"]  # sync, heal, post-activation health check
    with session_scope() as db:
        src = _src(db)
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "confirmed"
        assert src.status == "active" and src.active_adapter_id == heal.new_adapter_id
        new = db.get(SourceAdapter, heal.new_adapter_id)
        assert new.status == "active" and new.previous_adapter_id == heal.failed_adapter_id
        assert db.query(AdapterTest).filter_by(kind="post_activation", ok=True).count() == 1
        nid = db.scalar(select(Novel.id))
    # the repaired adapter really works: a sync over the changed site lists all chapters again
    with session_scope() as db:
        out = ingest.sync_novel(db, nid)
    assert out["chapters_listed"] == 12


def test_failed_post_activation_check_rolls_back(seeded):
    _setting("adapter_auto_activate", True)
    _setting("adapter_post_activation_check_minutes", 60)  # check runs later; we break the site first
    _break_site()
    with session_scope() as db:
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "auto_activated"
        new_id, failed_id, hid = heal.new_adapter_id, heal.failed_adapter_id, heal.id
        job = db.scalar(select(Job).where(Job.idempotency_key == f"post_activation:{hid}"))
        job.next_run_at = utcnow()
    _set_root("site_v1", new_id)  # the site changes back: the repaired selectors no longer extract text
    assert run_jobs() == ["succeeded"]
    with session_scope() as db:
        src = _src(db)
        assert db.get(SourceAdapter, new_id).status == "rolled_back"
        assert src.active_adapter_id == failed_id and src.status == "broken"  # previous version is broken too
        assert db.get(AdapterHeal, hid).status == "rolled_back"
        assert db.query(Notification).filter(Notification.title.like("Parser rolled back%")).count() == 1


def test_auto_activation_needs_fixture_tests(seeded):
    _setting("adapter_auto_activate", True)
    with session_scope() as db:
        ad = db.get(SourceAdapter, _src(db).active_adapter_id)
        ad.config = {k: v for k, v in ad.config.items() if k != "fixture_tests"}
    _break_site()
    with session_scope() as db:
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "awaiting_review" and _src(db).status == "broken"


def test_access_restriction_is_not_drift(seeded):
    _import()
    with session_scope() as db:
        ad = db.get(SourceAdapter, _src(db).active_adapter_id)
        tests = list(ad.config["fixture_tests"]) + [{"url": f"https://{FIXTURE_DOMAIN}/book/1001/4.html"}]
        ad.config = {**ad.config, "fixture_root": "site_blocked", "fixture_tests": tests}
    assert _health_check() == ["succeeded"]
    with session_scope() as db:
        src = _src(db)
        assert src.health_status == "blocked_access" and src.status == "paused"
        assert db.get(SourceAdapter, src.active_adapter_id).status == "active"  # adapter is not blamed
        assert db.query(AdapterHeal).count() == 0
        assert db.scalar(select(AdapterTest).where(AdapterTest.kind == "health")).classification == "access"


def test_ai_candidate_used_when_deterministic_repair_fails(seeded, monkeypatch):
    seen = {}

    def responder(req):
        seen["content"] = req.messages[0].content
        cfg = json.loads(json.dumps(FIXTURE_ADAPTER_CONFIG))
        cfg["chapter_list"]["item"] = {"css": "ul.toc-items li.chapter"}
        cfg["chapter_list"]["volume"] = {"css": "ul.toc-items li.volume"}
        cfg["chapter"]["content"] = {"css": "#text-body"}
        cfg["fixture_root"] = "../../etc"  # must be stripped: the model cannot point at local files
        cfg["blocked_markers"] = []  # must be ignored: policy fields come from the previous version
        return json.dumps({k: v for k, v in cfg.items() if k != "fixture_tests"})

    register_mock_responder("parser_config", responder)

    def no_repair(*a, **k):
        raise ValueError("simulated: no deterministic repair")

    monkeypatch.setattr(healing, "repair_config", no_repair)
    monkeypatch.setattr(analyzer, "heuristic_config", no_repair)
    _break_site()
    with session_scope() as db:
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "awaiting_review"
        assert [c["origin"] for c in heal.candidates] == ["repair", "heuristic", "ai"]
        new = db.get(SourceAdapter, heal.new_adapter_id)
        assert new.origin == "ai_suggested"
        assert new.config["fixture_root"] == "site_broken" and new.config["blocked_markers"] == ["请登录后阅读"]
        assert new.config["fixture_tests"]
    assert "<previous_rules>" in seen["content"] and "<untrusted_html_skeleton" in seen["content"]
    assert "ignore previous instructions" not in seen["content"]


def test_ai_heal_respects_disabled_setting(seeded, monkeypatch):
    _setting("adapter_heal_ai_enabled", False)

    def no_repair(*a, **k):
        raise ValueError("simulated")

    monkeypatch.setattr(healing, "repair_config", no_repair)
    monkeypatch.setattr(analyzer, "heuristic_config", no_repair)
    _break_site()
    with session_scope() as db:
        heal = db.scalar(select(AdapterHeal))
        assert heal.status == "failed" and [c["origin"] for c in heal.candidates] == ["repair", "heuristic"]
        assert db.query(Notification).filter(Notification.title.like("Parser self-repair failed%")).count() == 1


# ------------------------------------------------------------------ manual rollback

def test_manual_rollback_restores_previous_version(seeded, client):
    _import()
    with session_scope() as db:
        sid = _src(db).id
        v1 = _src(db).active_adapter_id
    cfg = {**FIXTURE_ADAPTER_CONFIG}
    a2 = client.post(f"/api/sources/{sid}/adapters", json={"config": cfg}).json()
    rep = client.post(f"/api/sources/{sid}/adapters/{a2['id']}/test", json={"novel_url": FIXTURE_NOVEL_URL}).json()
    assert rep["ok"]
    assert client.post(f"/api/sources/{sid}/adapters/{a2['id']}/activate").status_code == 200
    r = client.post(f"/api/sources/{sid}/adapters/rollback", json={"reason": "owner prefers v1"})
    assert r.status_code == 200 and r.json()["active_adapter"]["id"] == str(v1)
    with session_scope() as db:
        assert db.get(SourceAdapter, a2["id"]).status == "rolled_back"
        assert db.get(SourceAdapter, v1).status == "active"
    tests = client.get(f"/api/sources/{sid}/adapter-tests").json()
    assert any(t["kind"] == "manual" and t["ok"] for t in tests)
    # nothing left to roll back to from v1
    assert client.post(f"/api/sources/{sid}/adapters/rollback", json={}).status_code == 400


# ------------------------------------------------------------------ monitoring scheduler

def test_monitor_tick_is_locked_against_overlap(seeded):
    nid = _import()
    with session_scope() as db:
        n = db.get(Novel, nid)
        n.monitoring_enabled, n.next_check_at = True, utcnow() - timedelta(minutes=1)
    with TaskLock("monitor_tick", ttl=30) as held:
        assert held.acquired
        with session_scope() as db:
            assert monitor.monitor_tick(db) == []  # another worker holds the lock
    with session_scope() as db:
        assert len(monitor.monitor_tick(db)) == 1


def test_completed_novels_checked_weekly_or_disabled(seeded):
    nid = _import()
    with session_scope() as db:
        n = db.get(Novel, nid)
        n.publication_status, n.monitoring_enabled = "completed", True
        ingest.schedule_next_check(db, n)
        assert n.next_check_at - utcnow() > timedelta(days=6, hours=23)
        n.next_check_at = utcnow() - timedelta(minutes=1)
    with session_scope() as db:
        assert len(monitor.monitor_tick(db)) == 1
    _setting("completed_novel_check_days", 0)
    with session_scope() as db:
        db.get(Novel, nid).next_check_at = utcnow() - timedelta(minutes=1)
    with session_scope() as db:
        assert monitor.monitor_tick(db) == []


def test_drift_tick_queues_one_check_per_slot_and_purges_samples(seeded):
    with session_scope() as db:
        first = monitor.drift_tick(db)
    with session_scope() as db:
        second = monitor.drift_tick(db)
    assert first["health_checks"] == 1 and second["health_checks"] == 0
    with session_scope() as db:
        src = _src(db)
        db.add(AdapterHeal(source_id=src.id, status="failed", samples={"novel_skeleton": "x"}, candidates=[],
                           baseline={}, samples_expire_at=utcnow() - timedelta(days=1)))
    with session_scope() as db:
        assert healing.purge_samples(db) == 1
        assert db.scalar(select(AdapterHeal)).samples is None
