"""Adaptation-First: Factory <-> Qivara Drama integration against a mock Drama (signed requests both ways)."""
import json
import time
import uuid
from datetime import date, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import session_scope
from app.models import (
    BatchOperation,
    ClusterAnalyticsDaily,
    ContentCluster,
    DiscoveryCandidate,
    DramaAdaptation,
    InboundEvent,
    OutboxEvent,
    PremierePlan,
)
from app.models.base import utcnow
from app.services import outbox, settings_store
from app.services.adaptation import clusters, integration, priority, views
from app.services.ai.providers import register_mock_responder
from tests.conftest import run_jobs

TOKEN_IN, TOKEN_OUT, SECRET = "drama-to-factory", "factory-to-drama", "shared-hmac-secret"


class MockDrama:
    """Stands in for Qivara Drama: verifies Factory's signature, records events, serves its catalog."""

    def __init__(self, dramas: list[dict]):
        self.dramas, self.events = dramas, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.raw_path.decode()
        integration.verify({k.lower(): v for k, v in req.headers.items()}, req.method, path, req.content,
                           token=TOKEN_OUT, secret=SECRET)
        if req.url.path == "/internal/v1/events":
            self.events.append(json.loads(req.content))
            return httpx.Response(202, json={"status": "accepted"})
        if req.url.path == "/internal/v1/dramas":
            cur = int(req.url.params.get("cursor") or 0)
            items = self.dramas[cur:cur + 2]
            nxt = str(cur + 2) if cur + 2 < len(self.dramas) else None
            return httpx.Response(200, json={"items": items, "next_cursor": nxt})
        return httpx.Response(404)


@pytest.fixture
def drama_env(monkeypatch):
    monkeypatch.setenv("QF_DRAMA_API_URL", "https://drama.test")
    monkeypatch.setenv("QF_DRAMA_API_TOKEN", TOKEN_OUT)
    monkeypatch.setenv("QF_DRAMA_INBOUND_TOKEN", TOKEN_IN)
    monkeypatch.setenv("QF_DRAMA_HMAC_SECRET", SECRET)
    get_settings.cache_clear()
    yield
    integration.set_transport(None)
    get_settings.cache_clear()


def signed(client, env: dict, *, secret=SECRET, token=TOKEN_IN, ts=None):
    body = json.dumps(env, ensure_ascii=False).encode()
    ts = str(ts or int(time.time()))
    return client.post("/internal/v1/events", content=body, headers={
        "Authorization": f"Bearer {token}", "X-Qivara-Timestamp": ts, "Content-Type": "application/json",
        "X-Qivara-Signature": integration.sign(secret, ts, "POST", "/internal/v1/events", body)})


def ev(event_type: str, payload: dict) -> dict:
    return {"schema_version": 1, "event_id": str(uuid.uuid4()), "event_type": event_type, "source_system": "drama",
            "occurred_at": utcnow().isoformat(), "correlation_id": str(uuid.uuid4()), "payload": payload}


def drama(ref: str, zh: str, **kw) -> dict:
    return {"drama_id": ref, "titles": {"zh": zh, "en": kw.pop("en", None), "ru": kw.pop("ru", None), "alt": []},
            "kind": "series", "release_status": kw.pop("status", "upcoming"),
            "premiere_date": kw.pop("premiere", (date.today() + timedelta(days=40)).isoformat()),
            "poster_url": f"https://drama.test/p/{ref}.jpg", "url": f"https://drama.test/d/{ref}", **kw}


def test_inbound_auth_idempotency_and_conflict(client, drama_env):
    e = ev("drama.upserted", drama("d-1", "测试剧", en="Test Drama"))
    assert signed(client, e, secret="wrong").status_code == 401
    assert signed(client, e, ts=int(time.time()) - 900).status_code == 401  # outside the window
    r = signed(client, e)
    assert r.status_code == 202, r.text
    assert signed(client, e).status_code == 200  # duplicate
    e2 = {**e, "payload": {**e["payload"], "kind": "film"}}
    assert signed(client, e2).status_code == 409  # same id, different payload
    bad = ev("drama.upserted", {"drama_id": "x"})
    assert signed(client, bad).status_code == 202
    run_jobs()
    with session_scope() as db:
        assert db.get(InboundEvent, uuid.UUID(bad["event_id"])).status == "rejected"  # no titles: rejected, no retry
        assert db.get(InboundEvent, uuid.UUID(e["event_id"])).status == "processed"
    st = client.get(f"/internal/v1/events/{e['event_id']}")
    assert st.status_code == 401  # status lookup is signed too


def test_drama_with_claim_creates_work_link_plan_and_collection(client, drama_env):
    mock = MockDrama([])
    integration.set_transport(httpx.MockTransport(mock))
    p = drama("d-zhuyu", "逐玉", en="The Jade", ru="Нефрит", status="airing", premiere=date.today().isoformat(),
              collections=["chinese-drama-adaptations-2026"],
              source_claim={"novel_title_zh": "逐玉（侯夫人与杀猪刀）", "author_zh": "团子来袭", "platform": "jjwxc",
                            "url": "https://www.jjwxc.net/onebook.php?novelid=6618693"},
              popularity=[{"metric": "douban_followers", "value": 12000, "observed_at": utcnow().isoformat()}])
    assert signed(client, ev("drama.upserted", p)).status_code == 202
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-zhuyu"))
        assert d.search_status == "found" and d.match_status == "probable"  # a catalog claim is not a confirmation
        assert d.source_novel_title_zh.startswith("逐玉") and d.source_novel_author_zh == "团子来袭"
        c = db.get(ContentCluster, d.cluster_id)
        cand = db.get(DiscoveryCandidate, c.candidate_id)
        assert cand.title_zh == "逐玉" and "侯夫人与杀猪刀" in cand.aliases and cand.origin.startswith("drama:")
        assert c.original_status == "identified" and c.priority_queue == "general"  # only confirmed links by default
        assert [x.slug for x in clusters.collections_of(db, c)] == ["chinese-drama-adaptations-2026"]
        bd = c.priority_breakdown
        assert bd["premiere_proximity"]["value"] == 1.0 and bd["translation_gap"]["value"] == 1.0
        assert bd["search_demand"]["known"] is False and bd["user_activity"]["known"] is False  # unknown, not 0
        assert bd["_summary"]["collection_boost"] == 15.0
        plan = db.scalar(select(PremierePlan).where(PremierePlan.drama_id == d.id))
        assert plan.status == "no_source_text"  # novel not imported yet
        wid = str(c.id)
        outbox.dispatch_pending(db)
    types = [e["event_type"] for e in mock.events]
    assert "work.link.updated" in types and "work.upserted" in types
    link = next(e for e in mock.events if e["event_type"] == "work.link.updated")["payload"]
    assert link["drama_id"] == "d-zhuyu" and link["work_id"] == wid and link["match_status"] == "probable"
    # a second Drama update for the same drama never creates a second work or reference
    assert signed(client, ev("drama.upserted", {**p, "titles": {**p["titles"], "en": "The Jade (2026)"}})).status_code == 202
    run_jobs()
    with session_scope() as db:
        assert db.query(DramaAdaptation).count() == 1 and db.query(ContentCluster).count() == 1
    # a Drama editor confirms the link -> confirmed -> adaptation queue
    assert signed(client, ev("link.reviewed", {"drama_id": "d-zhuyu", "work_id": wid, "decision": "confirmed",
                                               "reviewed_by": "editor@drama", "evidence_url": "https://x.test/credits"})
                  ).status_code == 202
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-zhuyu"))
        c = db.get(ContentCluster, d.cluster_id)
        assert d.match_status == "confirmed" and c.has_confirmed_adaptation and c.priority_queue == "adaptation"


def test_not_found_is_retried_and_original_screenplay_needs_evidence(client, drama_env):
    signed(client, ev("drama.upserted", drama("d-x", "无名剧", en="Nameless")))
    signed(client, ev("drama.upserted", drama("d-os", "原创剧", en="Original",
                                              source_claim={"relationship": "original_screenplay"})))
    run_jobs()
    with session_scope() as db:
        x = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-x"))
        assert x.search_status == "not_found_yet" and x.relationship == "unknown"  # not "no original"
        assert x.next_search_at > utcnow() and x.search_attempts == 1
        os_ = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-os"))
        assert os_.search_status == "original_screenplay" and os_.relationship == "original_screenplay"
        assert db.get(ContentCluster, os_.cluster_id).original_status == "original_screenplay"
        x.next_search_at = utcnow() - timedelta(minutes=1)  # retry due
        from app.services.adaptation import pipeline

        assert pipeline.tick(db)["searched"] == 1
    run_jobs()
    with session_scope() as db:
        x = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-x"))
        assert x.search_attempts == 2 and x.search_status == "not_found_yet"
    # an editor finds it: manual source with checked credits -> confirmed
    r = client.post(f"/api/v1/adaptation/dramas/{x.id}/source",
                    json={"novel_title_zh": "无名", "author_zh": "某作者", "credits_checked": True})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        x = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-x"))
        assert x.search_status == "found" and x.match_status == "confirmed"


def test_ai_suggestion_is_opt_in_cached_and_never_confirms(client, drama_env):
    with session_scope() as db:
        settings_store.set_value(db, "source_search_ai_enabled", True, by="test")
    calls = []

    def ai(req):
        calls.append(req)
        return json.dumps({"is_adaptation": "yes", "novel_title_zh": "某书", "author_zh": "某人", "platform": "jjwxc",
                           "confidence": 0.9, "chapters": 100})
    register_mock_responder("source_identification", ai)
    signed(client, ev("drama.upserted", drama("d-ai", "某剧", en="Some Drama")))
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-ai"))
        assert d.search_status == "needs_review" and d.match_status == "unverified"
        assert d.search_results["ai_suggestion"]["result"]["confidence"] <= 0.6
        cand = db.get(DiscoveryCandidate, db.get(ContentCluster, d.cluster_id).candidate_id)
        assert cand.chapter_count is None  # AI numbers are not observations
        from app.services.adaptation import source_search

        source_search.run(db, d, "test")
    assert len(calls) == 1  # same input -> cached, no second paid call


def test_publication_updates_drama_card_and_crosslinks(client, drama_env):
    mock = MockDrama([])
    integration.set_transport(httpx.MockTransport(mock))
    signed(client, ev("drama.upserted", drama("d-p", "书剧", en="Book Drama", ru="Книжная дорама",
                                              source_claim={"novel_title_zh": "书", "author_zh": "作者",
                                                            "credits_verified": True},
                                              )))
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-p"))
        wid = str(d.cluster_id)
        outbox.dispatch_pending(db)
    mock.events.clear()
    r = client.get(f"/api/v1/adaptation/works/{wid}/crosslinks?locale=en").json()
    first = r["blocks"][0]
    assert first["block"] == "discover_the_original_story" and first["cta"] == "subscribe"
    # Website reports the EN edition published -> availability changes -> Drama is told
    body = ev("edition.published", {"work_id": wid, "locale": "en", "published_chapters": 12,
                                    "url": "https://novels.test/en/book", "published_at": utcnow().isoformat()})
    raw = json.dumps(body).encode()
    ts = str(int(time.time()))
    assert client.post("/internal/v1/events", content=raw, headers={
        "Authorization": f"Bearer {TOKEN_IN}", "X-Qivara-Timestamp": ts, "X-Qivara-Source": "drama",
        "X-Qivara-Signature": integration.sign(SECRET, ts, "POST", "/internal/v1/events", raw)}).status_code == 202
    run_jobs()
    with session_scope() as db:
        outbox.dispatch_pending(db)
    av = next(e for e in mock.events if e["event_type"] == "work.availability.changed")["payload"]
    assert av["drama_ids"] == ["d-p"] and av["availability"]["en"]["state"] == "published_partial"
    assert av["availability"]["en"]["url"] == "https://novels.test/en/book"
    r = client.get(f"/api/v1/adaptation/works/{wid}/crosslinks?locale=en").json()
    assert r["blocks"][0]["block"] == "read_the_novel_behind_the_drama" and r["blocks"][0]["cta"] == "read"
    seo = {(x["key"], x["locale"]): x for x in client.get(f"/api/v1/adaptation/works/{wid}/seo").json()}
    assert seo[("english_translation", "en")]["status"] == "eligible"
    assert seo[("russian_translation", "ru")]["status"] == "not_ready"
    assert seo[("ending_explained", "en")]["status"] == "not_ready"  # no editorial content: no empty page
    assert seo[("original_novel", "en")]["status"] == "eligible"  # credits verified -> confirmed link


def test_priority_weights_manual_override_and_analytics(client, drama_env):
    for i, days in enumerate((5, 200)):
        signed(client, ev("drama.upserted", drama(f"d-{i}", f"剧{i}", en=f"D{i}",
                                                  premiere=(date.today() + timedelta(days=days)).isoformat(),
                                                  source_claim={"novel_title_zh": f"书{i}", "author_zh": f"人{i}"})))
    run_jobs()
    with session_scope() as db:
        ws = db.scalars(select(ContentCluster)).all()
        near = next(c for c in ws if c.title_zh == "书0")
        far = next(c for c in ws if c.title_zh == "书1")
        assert near.priority > far.priority
        assert 0 < near.priority_coverage < 1
        n = __import__("app.services.adaptation.handlers", fromlist=["x"]).analytics_daily(db, {"rows": [
            {"work_id": str(far.id), "day": date.today().isoformat(), "metric": "drama_to_novel_clicks", "value": 50},
            {"work_id": str(far.id), "day": date.today().isoformat(), "metric": "revenue_minor", "value": 990,
             "currency": "USD"}]})
        assert n == 2 and db.query(ClusterAnalyticsDaily).count() == 2
        priority.recompute_all(db)
        assert far.priority_breakdown["user_activity"]["known"] is True
        a = views.analytics(db, far)
        assert a["metrics"]["revenue_minor:USD"]["all"] == 990
        fid, nid = far.id, near.id
    r = client.put("/api/v1/adaptation/settings", json={"adaptation_priority_weights": {"x": 1}})
    assert r.status_code == 400
    r = client.put(f"/api/v1/adaptation/works/{fid}/priority", json={"manual_priority": 99, "note": "owner pick"})
    assert r.status_code == 200
    rows = client.get("/api/v1/adaptation/works").json()
    assert rows[0]["work_id"] == str(fid) and rows[0]["priority"] == 99
    table = client.get("/api/v1/adaptation/pipeline").json()
    assert {r["drama_id"] for r in table} == {"d-0", "d-1"} and table[0]["manual_priority"] == 99
    assert table[0]["poster_url"].endswith("d-1.jpg")  # from Drama's snapshot, not a Factory catalog
    sec = client.get("/api/v1/adaptation/sections/upcoming_premieres").json()
    assert [r["drama_id"] for r in sec] == ["d-0", "d-1"]
    assert client.get("/api/v1/adaptation/sections/nope").status_code == 400
    counts = client.get("/api/v1/adaptation/sections").json()
    assert counts["missing_novels"] == 2 and set(counts) == set(views.SECTIONS)
    assert nid


def test_batches_pause_resume_budget_and_pull(client, drama_env):
    mock = MockDrama([drama(f"p-{i}", f"拉{i}", en=f"Pulled {i}") for i in range(3)])
    integration.set_transport(httpx.MockTransport(mock))
    r = client.post("/api/v1/adaptation/batches", json={"kind": "refresh_links"})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        assert db.query(DramaAdaptation).count() == 3  # pulled through the signed client, 2 pages
        settings_store.set_value(db, "batch_items_per_step", 1, by="test")
    run_jobs()
    assert client.post("/api/v1/adaptation/batches", json={"kind": "find_originals"}).status_code == 400  # needs cap
    with session_scope() as db:
        settings_store.set_value(db, "source_search_ai_enabled", True, by="test")
        settings_store.set_value(db, "source_search_ai_max_cost_per_drama", 0.01, by="test")
        from app.models import AIModel

        db.scalar(select(AIModel).where(AIModel.model_name == "mock-model")).input_price_per_mtok = 40  # ~$0.006/call
    register_mock_responder("source_identification", lambda req: json.dumps({"is_adaptation": "unknown"}))
    b = client.post("/api/v1/adaptation/batches", json={"kind": "find_originals", "max_cost": 0.015}).json()
    assert b["total"] == 3
    run_jobs()
    with session_scope() as db:
        bb = db.get(BatchOperation, b["id"])
        assert bb.status == "stopped_budget" and bb.cursor == 1  # the 2nd item could cross the cap
    r = client.post(f"/api/v1/adaptation/batches/{b['id']}/resume", json={"max_cost": 1.0})
    assert r.status_code == 200
    with session_scope() as db:
        db.get(BatchOperation, b["id"]).status = "paused"
    run_jobs()
    with session_scope() as db:
        assert db.get(BatchOperation, b["id"]).cursor == 1  # paused: nothing processed
    client.post(f"/api/v1/adaptation/batches/{b['id']}/resume", json={})
    run_jobs()
    with session_scope() as db:
        bb = db.get(BatchOperation, b["id"])
        assert bb.status == "completed" and len(bb.items) == 3
    c = client.post("/api/v1/adaptation/batches", json={"kind": "calculate_costs"}).json()
    run_jobs()
    assert client.get(f"/api/v1/adaptation/batches/{c['id']}").json()["status"] == "completed"
    with session_scope() as db:
        assert db.query(OutboxEvent).filter(OutboxEvent.event_type == "work.upserted").count() >= 3
