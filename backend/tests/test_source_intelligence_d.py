"""Milestone D: discovery (metadata only), dedup, drama intelligence, translation observations, scoring, CSV."""
import csv
import io
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.cli import seed_priority_novels
from app.core.db import session_scope
from app.models import (
    DiscoveryCandidate,
    DiscoveryScore,
    DramaAdaptation,
    Job,
    Notification,
    Novel,
    OutboxEvent,
    Source,
    SourceAdapter,
)
from app.models.base import utcnow
from app.services import discovery, settings_store
from app.services.jobs import engine
from app.services.sources.fetcher import SafeFetcher
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_DOMAIN

RANK = f"https://{FIXTURE_DOMAIN}/rank/monthly.html"
DISCOVERY = {"lists": [{
    "name": "monthly", "kind": "ranking", "url": RANK,
    "item": {"css": "ul.rank li.work"}, "title": {"css": "a.name"}, "link": {"css": "a.name", "attr": "href"},
    "author": {"css": "span.writer"}, "status": {"css": "span.state", "map": {"连载": "ongoing", "完结": "completed"}},
    "genres": {"css": "span.tags"}, "chapter_count": {"css": "span.count"},
    "metrics": {"favorites": {"css": "span.fav"}}, "publisher_id_regex": "/book/(\\d+)/",
    "next_page": {"css": "div.pages a.next", "attr": "href", "max_pages": 5}}]}


def _src(db) -> Source:
    return db.scalar(select(Source).where(Source.domain == FIXTURE_DOMAIN))


def _with_discovery():
    with session_scope() as db:
        ad = db.get(SourceAdapter, _src(db).active_adapter_id)
        ad.config = {**ad.config, "discovery": DISCOVERY}
        return _src(db).id


def _collect(monkeypatch=None) -> tuple[list[str], list[str]]:
    sid = _with_discovery()
    fetched: list[str] = []
    if monkeypatch:
        orig = SafeFetcher.get

        def spy(self, url, validators=None):
            fetched.append(url)
            return orig(self, url, validators)

        monkeypatch.setattr(SafeFetcher, "get", spy)
    with session_scope() as db:
        engine.enqueue(db, "discovery.collect", {"source_id": str(sid)})
    return run_jobs(), fetched


def _cand(db, title, author=None) -> DiscoveryCandidate:
    q = select(DiscoveryCandidate).where(DiscoveryCandidate.title_zh == title)
    if author:
        q = q.where(DiscoveryCandidate.author_zh == author)
    return db.scalar(q)


# ------------------------------------------------------------------ identity (unit)

def test_title_split_dedup_key_and_number_parsing():
    assert discovery.split_title("逐玉（侯夫人与杀猪刀）") == ("逐玉", ["侯夫人与杀猪刀"])
    assert discovery.dedup_key("逐玉（侯夫人与杀猪刀）", "团子来袭") == discovery.dedup_key("逐玉", "团子来袭")
    assert discovery.dedup_key("星河旧梦", "北岸") != discovery.dedup_key("星河旧梦", "南城")
    assert discovery._int("收藏：12.5万") == 125000 and discovery._int("共320章") == 320
    assert discovery._int("暂无") is None  # missing metric stays unknown, not 0


# ------------------------------------------------------------------ collection

def test_discovery_collects_listing_metadata_only_with_dedup(seeded, monkeypatch):
    statuses, fetched = _collect(monkeypatch)
    assert statuses == ["succeeded"]
    assert fetched == [RANK, f"https://{FIXTURE_DOMAIN}/rank/monthly_2.html"]  # listing pages only, no chapters
    with session_scope() as db:
        assert db.query(DiscoveryCandidate).count() == 5
        moon = _cand(db, "月下长歌")
        assert "重修版" in moon.aliases and moon.publisher_id == "2001"
        assert moon.popularity == {"favorites": 81000} and moon.chapter_count == 320  # latest observation
        assert moon.publication_status == "completed" and len(moon.evidence) == 2
        # homonym: same title, different author -> two works
        assert {c.author_zh for c in db.scalars(select(DiscoveryCandidate).where(
            DiscoveryCandidate.title_zh == "星河旧梦")).all()} == {"北岸", "南城"}
        unknown = _cand(db, "无名剑谱")
        assert unknown.chapter_count is None and unknown.genres == []  # unknown, not 0
        assert unknown.score_breakdown["catalog_fit"]["value"] is None
        assert db.query(OutboxEvent).filter_by(event_type="novel.discovered").count() == 5
    # a second run updates, it does not duplicate
    with session_scope() as db:
        engine.enqueue(db, "discovery.collect", {"source_id": str(_src(db).id)}, idempotency_key="again")
    run_jobs()
    with session_scope() as db:
        assert db.query(DiscoveryCandidate).count() == 5


def test_discovery_respects_metadata_gate(seeded):
    _with_discovery()
    with session_scope() as db:
        src = _src(db)
        src.is_candidate, src.metadata_allowed = True, False
        sid = src.id
        engine.enqueue(db, "discovery.collect", {"source_id": str(sid)})
    assert run_jobs() == ["failed"]
    with session_scope() as db:
        assert db.query(DiscoveryCandidate).count() == 0


def test_discovery_tick_queues_once_per_slot(seeded):
    _with_discovery()
    with session_scope() as db:
        assert discovery.discovery_tick(db) == 1
    with session_scope() as db:
        assert discovery.discovery_tick(db) == 0
        assert db.query(Job).filter_by(job_type="discovery.collect").count() == 1


# ------------------------------------------------------------------ scoring

def test_score_uses_only_available_evidence_and_keeps_rights_separate(seeded):
    _collect()
    with session_scope() as db:
        top = _cand(db, "青岚剑录")
        b = top.score_breakdown
        assert b["adaptation"]["value"] is None and b["translation_gap"]["value"] is None  # unknown
        assert b["demand"]["value"] is not None and top.score is not None
        assert 0 < top.score_coverage < 1  # partial evidence is shown as such
        assert b["rights"]["status"] == "granted_by_default" and "rights" not in discovery.COMPONENTS
        # nothing known at all -> no score (not 0)
        empty, _ = discovery.upsert_candidate(db, {"title_zh": "空白之书"}, origin="manual")
        discovery.rescore(db, empty)
        assert empty.score is None and empty.score_coverage == 0
        before = top.score
        settings_store.set_value(db, "discovery_score_weights",
                                 {"demand": 0, "adaptation": 25, "translation_gap": 20, "catalog_fit": 15,
                                  "feasibility": 10}, by="t")
        discovery.rescore_all(db)
        assert top.score != before  # weights are configurable
        assert db.query(DiscoveryScore).filter_by(candidate_id=top.id).count() == 2  # history kept


def test_translation_gap_from_observations(seeded, client):
    _collect()
    with session_scope() as db:
        cid = str(_cand(db, "月下长歌").id)
    r = client.post(f"/api/v1/discovery/{cid}/translations", json={"language": "ru", "found": "none"})
    assert r.status_code == 201
    r = client.post(f"/api/v1/discovery/{cid}/translations",
                    json={"language": "en", "url": "https://translations.example/moon", "site": "example",
                          "observed_chapters": 160, "confidence": "medium"})
    assert r.status_code == 201
    assert client.post(f"/api/v1/discovery/{cid}/translations", json={"language": "en"}).status_code == 400
    assert client.post(f"/api/v1/discovery/{cid}/translations", json={"language": "de"}).status_code == 422
    c = client.get(f"/api/v1/discovery/{cid}").json()
    tg = c["breakdown"]["translation_gap"]
    assert tg["value"] == pytest.approx(0.75)  # RU none found = 1.0, EN 160/320 = 0.5
    assert len(c["translations"]) == 2 and not any("text" in o for o in c["translations"])


# ------------------------------------------------------------------ drama intelligence

def _drama(db, **kw):
    base = {"title_ru": "Лунная песнь", "source_novel_title_zh": "月下长歌", "source_novel_author_zh": "林间雪"}
    return discovery.upsert_drama(db, {**base, **kw}, "test")[0]


def test_drama_match_needs_author_and_evidence(seeded):
    _collect()
    with session_scope() as db:
        d = _drama(db)
        assert d.match_status == "unverified"  # title + author, but nobody claims the adaptation
        d = _drama(db, relationship="confirmed_adaptation")
        assert d.match_status == "probable" and d.candidate_id == _cand(db, "月下长歌").id
        d = _drama(db, evidence=[{"kind": "official_credits", "url": "https://studio.example/moon",
                                  "credits_novel": True, "credits_author": True}])
        assert d.match_status == "confirmed"
        # same title, different author: a homonym is never linked by title alone
        other = discovery.upsert_drama(db, {"title_zh": "星河", "source_novel_title_zh": "星河旧梦",
                                            "source_novel_author_zh": "不存在的作者"}, "test")[0]
        assert other.match_status == "unverified" and other.candidate_id is None
        nameless = discovery.upsert_drama(db, {"title_zh": "无名", "source_novel_title_zh": "无名剑谱"}, "test")[0]
        assert nameless.match_status == "unverified"  # title only
        contra = discovery.upsert_drama(db, {"title_en": "Moon Song 2", "source_novel_title_zh": "月下长歌",
                                             "source_novel_author_zh": "林间雪", "relationship": "confirmed_adaptation",
                                             "evidence": [{"kind": "news", "url": "https://n.example", "contradicts": True}]},
                                        "test")[0]
        assert contra.match_status == "disputed"
        discovery.rescore_all(db)
        assert _cand(db, "月下长歌").score_breakdown["adaptation"]["value"] is not None
        assert db.query(DramaAdaptation).count() == 4  # same title updates the same record
        assert db.query(OutboxEvent).filter_by(event_type="drama.updated").count() >= 4
        ev = db.query(OutboxEvent).filter_by(event_type="drama.updated").first().payload
        ev = {k: v for k, v in ev.items() if k not in ("event_id", "event_type", "schema_version", "occurred_at")}
        assert set(ev) <= {"drama_id", "title_zh", "title_ru", "title_en", "premiere_date", "premiere_status",
                           "relationship", "match_status", "official_url", "novel_id", "candidate_id"}


def test_premiere_alerts_90_30_7_and_rearm_on_date_change(seeded):
    _collect()
    today = utcnow().date()
    with session_scope() as db:
        d = _drama(db, premiere_date=(today + timedelta(days=25)).isoformat(), premiere_status="scheduled",
                   evidence=[{"kind": "official_announcement", "url": "https://studio.example/a",
                              "credits_novel": True, "credits_author": True}])
        assert d.match_status == "confirmed"
        assert discovery.premiere_alerts(db) == 1
        assert discovery.premiere_alerts(db) == 0  # each threshold once
        assert discovery.premiere_alerts(db, today + timedelta(days=19)) == 1  # 7-day threshold
        _drama(db, premiere_date=(today + timedelta(days=80)).isoformat())  # moved: reminders re-armed
        assert discovery.premiere_alerts(db) == 1
        assert db.query(Notification).filter(Notification.category == "drama").count() == 3


# ------------------------------------------------------------------ review, CSV, owner's list

def test_review_approve_adds_to_library_without_import_or_paid_work(seeded, client):
    _collect()
    with session_scope() as db:
        cid = str(_cand(db, "青岚剑录").id)
        jobs_before = db.query(Job).count()
    r = client.post(f"/api/v1/discovery/{cid}/approve", json={"note": "looks good"})
    assert r.status_code == 200 and r.json()["review_status"] == "approved" and r.json()["novel_id"]
    with session_scope() as db:
        assert db.query(Novel).count() == 1 and db.query(Job).count() == jobs_before  # no import started
        assert db.scalar(select(Novel)).monitoring_enabled is False
    with session_scope() as db:
        other = str(_cand(db, "星河旧梦", "北岸").id)
    assert client.post(f"/api/v1/discovery/{other}/hold", json={}).json()["review_status"] == "hold"
    assert client.post(f"/api/v1/discovery/{other}/reject", json={}).json()["review_status"] == "rejected"
    listing = client.get("/api/v1/discovery").json()
    assert listing["counts"]["approved"] == 1 and listing["items"][0]["score"] is not None


def test_csv_export_keeps_unknown_empty(seeded, client):
    _collect()
    r = client.get("/api/v1/discovery/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
    assert len(rows) == 5
    sword = next(x for x in rows if x["title_zh"] == "无名剑谱")
    assert sword["chapter_count"] == "" and sword["adaptation"] == "" and sword["rights"] == "granted_by_default"


def test_owner_priority_list_seeds_candidates_and_dramas(seeded, client):
    res = seed_priority_novels()
    assert len(res) == 16 and all(r["ok"] for r in res)
    seed_priority_novels()  # idempotent
    with session_scope() as db:
        assert db.query(DiscoveryCandidate).count() == 16 and db.query(DramaAdaptation).count() == 16
        zhuyu = _cand(db, "逐玉")
        assert zhuyu.aliases == ["侯夫人与杀猪刀"] and "jjwxc.net" in zhuyu.source_url
        statuses = [d.match_status for d in db.scalars(select(DramaAdaptation)).all()]
        assert statuses.count("probable") == 7 and statuses.count("unverified") == 9
        assert "confirmed" not in statuses  # an owner list never confirms without official credits
        assert _cand(db, "书卷一梦").author_zh is None
    # import through the API with a bad row: each row reports its own result
    bad = "title_zh,author_zh\n,nobody\n测试之书,某人\n"
    r = client.post("/api/v1/discovery/import", files={"file": ("x.csv", bad.encode(), "text/csv")})
    assert [x["ok"] for x in r.json()["results"]] == [False, True]
    dramas = client.get("/api/v1/dramas").json()
    assert any(d["title_ru"] == "В погоне за нефритом" for d in dramas)
