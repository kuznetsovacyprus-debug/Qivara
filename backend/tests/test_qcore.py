"""Qivara Core: Factory <-> Drama integration (registries, matching, events, queues, priority, public blocks).

All external data is MOCK (httpx.MockTransport for Wikidata / search, the mock AI provider). No live call.
"""
import csv
import os
import re
import urllib.parse
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.models import (
    AdaptationLink,
    DiscoveryCandidate,
    Drama,
    DramaImportCandidate,
    ExternalId,
    Job,
    Novel,
    OutboxEvent,
    Work,
    WorkLocalization,
)
from app.models.base import utcnow
from app.services import discovery, outbox, settings_store
from app.services.ai.providers import register_mock_responder
from app.services.audit import Actor
from app.services.drama import importer
from app.services.qcore import ai_extract, cards, events, lifecycle, matching, registry, sources
from app.services.qcore import normalize as nz
from tests.conftest import run_jobs

ACTOR = Actor("user", None, "editor@example.com", role="admin")
TITLES_CSV = "/mnt/project-files/qivara-drama/dramas_titles_2026-12-11.csv"

# ---------------------------------------------------------------- mock Wikidata

WD = [  # (drama qid, drama zh, drama en, tmdb, novel qid, novel zh, novel en, author zh, type)
    ("Q1001", "长相思", "Lost You Forever", "203930", "Q2001", "长相思", "Lost You Forever", "桐华", "Q5398426"),
    ("Q1002", "陈情令", "The Untamed", "89634", "Q2002", "魔道祖師", "Grandmaster of Demonic Cultivation", "墨香铜臭",
     "Q5398426"),
    ("Q1003", "魔道祖师 (动画)", "Mo Dao Zu Shi", None, "Q2002", "魔道祖師", "Grandmaster of Demonic Cultivation",
     "墨香铜臭", "Q581714"),
]


def _rows_for(query: str) -> list[dict]:
    wanted = {nz.norm_key(m) for m in re.findall(r'"([^"]+)"@', query)}
    by_drama = "?item rdfs:label|skos:altLabel ?t" in query
    out = []
    for dq, dzh, den, tmdb, nq, nzh, nen, author, typ in WD:
        keys = {nz.norm_key(dzh), nz.norm_key(den)} if by_drama else {nz.norm_key(nzh), nz.norm_key(nen)}
        if not keys & wanted:
            continue
        b = {"item": f"http://www.wikidata.org/entity/{dq}", "src": f"http://www.wikidata.org/entity/{nq}",
             "type": f"http://www.wikidata.org/entity/{typ}", "srcZh": nzh, "srcEn": nen, "authorZh": author,
             "itemZh": dzh, "itemEn": den}
        if tmdb:
            b["tmdb"] = tmdb
        out.append({k: {"type": "literal", "value": v} for k, v in b.items()})
    return out


CALLS = {"wikidata": 0}


def _wikidata(request: httpx.Request) -> httpx.Response:
    CALLS["wikidata"] += 1
    q = urllib.parse.parse_qs(request.url.query.decode())["query"][0]
    return httpx.Response(200, json={"results": {"bindings": _rows_for(q)}})


@pytest.fixture
def wikidata():
    CALLS["wikidata"] = 0
    sources.set_transport("wikidata", httpx.MockTransport(_wikidata))
    yield CALLS


def pump(rounds: int = 8) -> list[str]:
    """Deliver outbox events and run jobs until nothing is left (stand-in for beat + workers)."""
    statuses = []
    for _ in range(rounds):
        with session_scope() as db:
            out = outbox.dispatch_pending(db)
        statuses += run_jobs()
        with session_scope() as db:
            left = db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "pending"))
        if not left and not out["delivered"]:
            break
    return statuses


def _drama(db, **kw):
    row = importer.clean_row({"drama_type": "long", "country": "CN", **kw}, {})
    d, res = importer.upsert(db, row, "test")
    db.commit()
    return d


# ---------------------------------------------------------------- normalization & registry

def test_normalization_scripts_and_pinyin():
    assert nz.norm_key("長相思") == nz.norm_key("长相思")
    assert nz.norm_key("The Legend of Shen Li") == nz.norm_key("legend of shen li!")
    assert nz.norm_key("Ёлка") == nz.norm_key("елка")
    assert nz.base_key("长相思 第二季") == nz.norm_key("长相思")
    assert "changxiangsi" in nz.pinyin_keys("长相思")  # polyphone 长 expanded
    assert nz.pinyin_keys("Chang Xiang Si") == {"changxiangsi"}
    v = nz.script_variants("魔道祖師")
    assert v["zh_hans"] == "魔道祖师" and v["zh_hant"] == "魔道祖師" and v["pinyin"].startswith("mo dao zu shi")


def test_registry_dedups_translations_and_scripts(db):
    w1, created = registry.upsert_work(db, {"title_original": "长相思", "author": "桐华"}, source="t")
    assert created
    # traditional script, an English and a Russian title, author alias: same work
    w2, c2 = registry.upsert_work(db, {"title_zh_hant": "長相思", "title_en": "Lost You Forever",
                                       "title_ru": "Тоска", "author": "桐華"}, source="t2")
    w3, c3 = registry.upsert_work(db, {"title_en": "Lost You Forever"}, source="t3")
    assert (c2, c3) == (False, False) and w1.id == w2.id == w3.id
    assert w1.title_en == "Lost You Forever" and w1.title_ru == "Тоска" and w1.title_zh_hant == "長相思"
    # homonym: same title, different author -> a different work
    w4, c4 = registry.upsert_work(db, {"title_original": "长相思", "author": "另一个作者"}, source="t4")
    assert c4 and w4.id != w1.id
    # an external id decides over titles
    registry.add_external_id(db, "work", w1.id, "wikidata", "Q2001")
    w5, c5 = registry.upsert_work(db, {"title_en": "Totally different", "external_ids": {"wikidata": "Q2001"}}, source="t5")
    assert not c5 and w5.id == w1.id
    db.commit()


def test_ru_and_en_localizations_share_one_canonical_work(db, seeded):
    n = Novel(title_zh="长相思", author_zh="桐华", import_status="ready", aliases_zh=[], provenance={})
    db.add(n)
    db.flush()
    w = registry.ensure_work_for_novel(db, n)
    for loc in ("ru", "en"):
        lifecycle.localization(db, w, loc)
    db.commit()
    rows = db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == w.id)).all()
    assert {r.locale for r in rows} == {"ru", "en"} and {r.work_id for r in rows} == {w.id}
    # a second registration of the same novel never creates a second work
    assert registry.ensure_work_for_novel(db, n).id == w.id
    assert db.scalar(select(func.count()).select_from(Work)) == 1


# ---------------------------------------------------------------- Drama -> Factory

def test_adding_a_drama_finds_its_novel_and_queues_it_in_factory(db, seeded, wikidata):
    d = _drama(db, title_ru="Тоска по тебе", title_en="Lost You Forever", title_original="长相思", tmdb_id=203930,
               year=2023)
    pump()
    db.expire_all()
    link = db.scalar(select(AdaptationLink).where(AdaptationLink.drama_id == d.id))
    assert link is not None and link.status == "confirmed" and link.method in ("source", "external_id")
    assert link.confidence >= 0.9 and any(e["kind"] in ("source_statement", "external_id") for e in link.evidence)
    w = db.get(Work, link.work_id)
    assert w.title_original == "长相思" and db.get(registry.Author, w.author_id).name_original == "桐华"
    assert registry.external_ids_of(db, "work", w.id)["wikidata"] == "Q2001"
    # missing novel -> Factory discovery candidate (metadata only), never an import
    c = db.get(DiscoveryCandidate, w.candidate_id)
    assert c is not None and c.origin == "drama" and c.review_status == "new" and c.novel_id is None
    assert w.discovery_status == "candidate" and w.translation_rights_status == "unknown"
    assert db.scalar(select(func.count()).select_from(Job).where(Job.job_type.like("import%"))) == 0
    # re-import of the same drama and re-run of matching: no duplicates
    _drama(db, title_ru="Тоска по тебе", title_en="Lost You Forever", title_original="长相思", tmdb_id=203930, year=2023)
    with session_scope() as s:
        matching.match_drama(s, d.id)
    pump()
    assert db.scalar(select(func.count()).select_from(Work).where(Work.merged_into_id.is_(None))) == 1
    assert db.scalar(select(func.count()).select_from(AdaptationLink)) == 1
    assert db.scalar(select(func.count()).select_from(DiscoveryCandidate)) == 1
    # the second search was answered from the cache
    assert wikidata["wikidata"] <= 2


def test_renamed_drama_title_alone_is_never_auto_confirmed(db, seeded):
    w, _ = registry.upsert_work(db, {"title_original": "苍兰诀", "author": "九鹭非香"}, source="t")
    db.commit()
    d = _drama(db, title_ru="Любовь между феей и дьяволом", title_original="苍兰诀", year=2022)
    pump()
    link = db.scalar(select(AdaptationLink).where(AdaptationLink.drama_id == d.id))
    assert link is not None and link.status == "pending" and link.work_id == w.id
    assert link.signals == {"title": 0.55}


def test_source_naming_another_author_is_a_conflict(db, seeded):
    w, _ = registry.upsert_work(db, {"title_original": "长相思", "author": "别人"}, source="t")
    db.commit()
    d = _drama(db, title_original="长相思", year=2023)
    with session_scope() as s:
        fact = sources.SourceFact(adapter="baidu_baike", url="https://baike.example/x", quote="改编自桐华小说《长相思》",
                                  novel_title="长相思", author="桐华")
        matching.match_drama(s, d.id, use_sources=False, extra_facts=[fact])
    links = db.scalars(select(AdaptationLink).where(AdaptationLink.drama_id == d.id)).all()
    by_work = {lk.work_id: lk.status for lk in links}
    assert by_work[w.id] == "conflict"
    # the source's own work (by 桐华) was registered and linked instead
    other = [lk for lk in links if lk.work_id != w.id]
    assert other and other[0].status == "pending"  # text statement + no known author on our side: needs review


# ---------------------------------------------------------------- Factory -> Drama

def test_adding_a_novel_finds_adaptations_and_imports_missing_ones(db, seeded, wikidata):
    existing = _drama(db, title_ru="Неукротимый", title_en="The Untamed", title_original="陈情令", tmdb_id=89634, year=2019)
    pump()  # the drama alone already finds its source and creates the work + Factory candidate
    c, _ = discovery.upsert_candidate(db, {"title_zh": "魔道祖师", "author_zh": "墨香铜臭"}, origin="manual")
    db.commit()
    pump()
    db.expire_all()
    works = db.scalars(select(Work).where(Work.merged_into_id.is_(None))).all()
    assert len(works) == 1, [w.title_original for w in works]  # 魔道祖師 / 魔道祖师 are one work
    w = works[0]
    assert w.candidate_id == c.id
    links = db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == w.id)).all()
    by_drama = {lk.drama_id: lk for lk in links}
    assert by_drama[existing.id].status == "confirmed"
    # the animation was not in the Drama catalog: import candidate, then automatic unpublished import
    cand = db.scalar(select(DramaImportCandidate).where(DramaImportCandidate.work_id == w.id))
    assert cand is not None and cand.adaptation_type == "animation"
    assert cand.status == "imported" and cand.drama_id is not None
    imported = db.get(Drama, cand.drama_id)
    assert imported.published is False and imported.needs_review is True
    assert by_drama[imported.id].adaptation_type == "animation"
    # both adaptations of one work are shown on the novel card
    card = cards.novel_card(db, w)
    assert {a["drama"]["id"] for a in card["adaptations"] if a["drama"]} == {str(existing.id), str(imported.id)}
    assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.event_type == "drama.discovered")) == 1


def test_announced_adaptation_is_tracked_not_imported(db, seeded):
    c, _ = discovery.upsert_candidate(db, {"title_zh": "逐玉", "author_zh": "团子来袭"}, origin="manual")
    discovery.upsert_drama(db, {"title_zh": "逐玉", "title_en": "Pursuit of Jade", "source_novel_title_zh": "逐玉",
                                "source_novel_author_zh": "团子来袭", "relationship": "confirmed_adaptation",
                                "premiere_status": "announced",
                                "premiere_date": (utcnow().date() + timedelta(days=60)).isoformat(),
                                "evidence": [{"kind": "official_announcement", "url": "https://example.org/a",
                                              "credits_novel": True, "credits_author": True}]}, by="t")
    db.commit()
    pump()
    db.expire_all()
    w = db.scalar(select(Work).where(Work.candidate_id == c.id))
    link = db.scalar(select(AdaptationLink).where(AdaptationLink.work_id == w.id))
    assert link.status == "confirmed" and link.drama_id is None and link.release_status == "announced"
    cand = db.scalar(select(DramaImportCandidate).where(DramaImportCandidate.work_id == w.id))
    assert cand.status == "tracking" and cand.drama_id is None
    assert db.scalar(select(func.count()).select_from(OutboxEvent)
                     .where(OutboxEvent.event_type == "drama.release.announced")) >= 1
    card = cards.novel_card(db, w)
    assert card["next_premiere"] is not None
    assert any(r["kind"] == "import_candidate" for r in cards.queue(db, "upcoming"))


# ---------------------------------------------------------------- publication, public blocks, priority

def _confirmed_pair(db):
    n = Novel(title_zh="长相思", author_zh="桐华", import_status="ready", aliases_zh=[], provenance={})
    db.add(n)
    db.flush()
    w = registry.ensure_work_for_novel(db, n)
    d = _drama(db, title_original="长相思", title_en="Lost You Forever", year=2023)
    d.published = True
    link = matching.manual_link(db, w.id, d.id, "editor@example.com", "https://example.org/credits")
    db.commit()
    return n, w, d, link


def test_publication_updates_drama_card_and_public_blocks(db, seeded, client):
    n, w, d, _ = _confirmed_pair(db)
    lifecycle.localization(db, w, "ru").status = "in_progress"
    db.commit()
    r = client.get(f"/api/v1/public/dramas/{d.id}/original-novel?lang=ru").json()["block"]
    item = r["novels"][0]
    assert item["status"] == "coming_soon" and item["read_url"] is None and item["can_subscribe"]  # no dead link
    assert client.post(f"/api/v1/public/novels/{w.id}/subscribe", json={"locale": "ru", "contact": "a@b.cd"}).status_code == 202
    # publish the RU translation (owner default grants rights) -> event -> cards refreshed
    r = client.post(f"/api/v1/core/works/{w.id}/localizations/ru/publish", json={"public_url": "/novel/chang-xiang-si"})
    assert r.status_code == 200, r.text
    pump()
    item = client.get(f"/api/v1/public/dramas/{d.id}/original-novel?lang=ru").json()["block"]["novels"][0]
    assert item["read_url"] == "/novel/chang-xiang-si" and item["languages"] == ["ru"] and item["status"] == "available"
    watch = client.get(f"/api/v1/public/novels/{n.id}/adaptations?lang=en").json()["block"]
    assert watch["adaptations"][0]["watch_url"] == f"/drama/{d.id}"
    admin_card = client.get(f"/api/v1/core/dramas/{d.id}/source").json()
    assert admin_card["sources"][0]["factory"]["progress"]["ru"]["status"] == "published"
    assert client.get(f"/api/v1/core/works/{w.id}/subscriptions?locale=ru").json()[0]["contact"] == "a@b.cd"


def test_publication_is_blocked_by_rights(db, seeded, client, strict_rights):
    _, w, _, _ = _confirmed_pair(db)
    r = client.post(f"/api/v1/core/works/{w.id}/localizations/en/publish", json={"public_url": "/novel/x"})
    assert r.status_code == 403
    # a confirmed adaptation link says nothing about rights
    db.expire_all()
    assert db.get(Work, w.id).match_status == "confirmed"


def test_unpublished_drama_gets_no_watch_link(db, seeded, client):
    n, w, d, _ = _confirmed_pair(db)
    d.published = False
    db.commit()
    watch = client.get(f"/api/v1/public/novels/{w.id}/adaptations").json()["block"]
    assert watch["adaptations"][0]["watch_url"] is None
    assert client.get(f"/api/v1/public/dramas/{d.id}/original-novel").status_code == 404


def test_drama_popularity_and_demand_raise_translation_priority(db, seeded, client):
    _, w, d, _ = _confirmed_pair(db)
    pump()
    db.expire_all()
    base = db.get(Work, w.id).priority_score
    assert base is not None  # missing_translation alone
    for kind in ("view", "view", "search", "favorite", "novel_click"):
        assert client.post(f"/api/v1/public/dramas/{d.id}/signal", json={"kind": kind}).status_code == 202
    assert client.put(f"/api/v1/core/dramas/{d.id}/popularity", json={"value": 120, "source": "tmdb"}).status_code == 200
    pump()
    db.expire_all()
    w2 = db.get(Work, w.id)
    assert w2.priority_score is not None and w2.priority_breakdown["components"]["drama_popularity"]["value"] > 0
    opp = client.get("/api/v1/core/adaptations?tab=opportunities").json()
    assert opp and opp[0]["work"]["canonical_work_id"] == str(w.id) and set(opp[0]["missing_locales"]) == {"ru", "en"}
    # configurable formula: only popularity counts
    weights = {k: 0 for k in lifecycle.DEFAULT_WEIGHTS} | {"drama_popularity": 1}
    assert client.put("/api/v1/core/adaptations/settings", json={"translation_priority_weights": weights}).status_code == 200
    with session_scope() as s:
        out = lifecycle.recompute_priority(s, s.get(Work, w.id))
    assert out["score"] == round(100 * 120 / (120 + 50), 1)


# ---------------------------------------------------------------- events: idempotency, loops, isolation, secrets

def test_event_loop_protection_and_idempotent_consumers(db, seeded):
    _, w, d, _ = _confirmed_pair(db)
    pump()
    before = db.scalar(select(func.count()).select_from(Job))
    with session_scope() as s:
        events.emit(s, "drama.metadata.updated", "drama", d.id, {"drama_id": str(d.id)}, hops=events.MAX_HOPS)
    pump()
    assert db.scalar(select(func.count()).select_from(Job)) == before  # hop limit: recorded, nothing triggered
    # redelivery of an already processed event does not enqueue twice
    with session_scope() as s:
        ev = events.emit(s, "drama.metadata.updated", "drama", d.id, {"drama_id": str(d.id)})
        eid = ev.event_id
    pump()
    n1 = db.scalar(select(func.count()).select_from(Job))
    with session_scope() as s:
        outbox.redrive(s, eid)
    pump()
    assert db.scalar(select(func.count()).select_from(Job)) == n1


def test_payload_secrets_are_refused(db):
    with pytest.raises(ValueError, match="secrets"):
        outbox.emit(db, "drama.imported", "drama", "x", {"drama_id": "x", "provider": {"api_key": "k"}})


def test_metadata_source_failure_does_not_stop_matching(db, seeded):
    def boom(_):
        raise httpx.ConnectError("down")

    sources.set_transport("wikidata", httpx.MockTransport(boom))
    w, _ = registry.upsert_work(db, {"title_original": "苍兰诀"}, source="t")
    db.commit()
    d = _drama(db, title_original="苍兰诀", year=2022)
    statuses = pump()
    assert "dead_letter" not in statuses
    db.expire_all()
    assert db.scalar(select(AdaptationLink).where(AdaptationLink.drama_id == d.id)).status == "pending"
    job = db.scalar(select(Job).where(Job.job_type == "core.match_drama"))
    assert job.status == "succeeded" and "wikidata" in " ".join(job.result["errors"])
    assert cards.counts(db)["pending"] == 1


def test_search_limit_stops_external_queries(db, seeded, wikidata):
    settings_store.set_value(db, "matching_daily_search_limit", 0, by="t")
    db.commit()
    _drama(db, title_original="长相思", year=2023)
    pump()
    assert wikidata["wikidata"] == 0
    job = db.scalar(select(Job).where(Job.job_type == "core.match_drama"))
    assert "limit" in " ".join(job.result["errors"])


# ---------------------------------------------------------------- AI extraction never invents

def test_ai_extraction_keeps_only_quoted_facts(db, seeded):
    text = "电视剧《长相思》改编自桐华的同名小说《长相思》，由杨紫主演。"
    register_mock_responder("adaptation_matching", lambda req: (
        '{"items": [{"text_index": 1, "adaptation_title": "长相思", "novel_title": "长相思", "author": "桐华", '
        '"quote": "改编自桐华的同名小说《长相思》"}, {"text_index": 1, "novel_title": "不存在的小说", "author": "某人", '
        '"quote": "改编自某人的小说"}]}'))
    facts, info = ai_extract.extract(db, [{"text": text, "url": "https://baike.example/1", "adapter": "baidu_baike"}])
    assert [f.novel_title for f in facts] == ["长相思"] and facts[0].author == "桐华"
    assert info["items"] == 2 and info["verified"] == 1
    again, info2 = ai_extract.extract(db, [{"text": text, "url": "https://baike.example/1", "adapter": "baidu_baike"}])
    assert info2["from_cache"] and len(again) == 1


def test_manual_evidence_endpoint_with_pasted_text(db, seeded, client):
    register_mock_responder("adaptation_matching", lambda req: (
        '{"items": [{"text_index": 1, "novel_title": "长相思", "author": "桐华", "quote": "改编自桐华小说《长相思》"}]}'))
    d = _drama(db, title_original="长相思", year=2023)
    r = client.post(f"/api/v1/core/dramas/{d.id}/source-evidence",
                    json={"adapter": "baidu_baike", "url": "https://baike.baidu.com/item/x",
                          "text": "该剧改编自桐华小说《长相思》。"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["links"] and r.json()["result"]["created_works"]
    # one button: send the source novel to Factory
    r = client.post(f"/api/v1/core/dramas/{d.id}/send-to-factory", json={})
    assert r.status_code == 200 and r.json()["candidate_id"]


# ---------------------------------------------------------------- admin API

def test_adaptation_management_api(db, seeded, client):
    w, _ = registry.upsert_work(db, {"title_original": "苍兰诀", "author": "九鹭非香"}, source="t")
    db.commit()
    d = _drama(db, title_original="苍兰诀", year=2022)
    pump()
    for tab in cards.TABS:
        assert client.get(f"/api/v1/core/adaptations?tab={tab}").status_code == 200, tab
    pending = client.get("/api/v1/core/adaptations?tab=pending").json()
    lid = pending[0]["link"]["id"]
    r = client.post(f"/api/v1/core/adaptations/links/{lid}/review", json={"decision": "reject", "note": "homonym"})
    assert r.json()["status"] == "rejected"
    # a later automatic run never overrides a person's decision
    with session_scope() as s:
        matching.match_drama(s, d.id, use_sources=False)
    db.expire_all()
    assert db.scalar(select(AdaptationLink).where(AdaptationLink.id == lid)).status == "rejected"
    r = client.post("/api/v1/core/adaptations/bulk-match", json={"scope": "all", "use_sources": False})
    assert r.status_code == 202
    pump()
    s = client.get("/api/v1/core/adaptations/stats").json()
    assert s["links_by_status"]["rejected"] == 1 and "cost_per_confirmed_match" in s
    st = client.get("/api/v1/core/adaptations/settings").json()
    assert {a["name"]: a["access"] for a in st["adapters"]}["douban"] == "manual_only"
    assert client.put("/api/v1/core/adaptations/settings", json={"metadata_adapters": {"douban": {"enabled": True}}}).status_code == 200
    with session_scope() as s2:
        assert "douban" not in [a.name for a in sources.enabled_adapters(s2)]  # manual-only stays manual
    card = client.get(f"/api/v1/core/novels/{w.novel_id}/adaptations") if w.novel_id else None
    assert card is None or card.status_code == 200
    dup, _ = registry.upsert_work(db, {"title_original": "苍兰诀"}, source="t")  # same title, no author: same work
    assert dup.id == w.id


def test_duplicate_candidates_and_merge(db, seeded, client):
    a, _ = registry.upsert_work(db, {"title_original": "星汉灿烂", "author": "关心则乱"}, source="t")
    b = Work(title_original="星汉灿烂", description={}, genres=[], character_names=[], metadata_sources=[],
             conflicts=[], priority_breakdown={})
    db.add(b)
    db.flush()
    registry.add_title(db, "work", b.id, "original", "星漢燦爛")
    registry.add_title(db, "work", b.id, "zh_hans", "星汉灿烂")
    db.commit()
    groups = client.get("/api/v1/core/adaptations?tab=duplicates").json()
    assert groups and {w["id"] for w in groups[0]["works"]} == {str(a.id), str(b.id)}
    r = client.post(f"/api/v1/core/works/{b.id}/merge", json={"into": str(a.id)})
    assert r.status_code == 200
    assert client.get(f"/api/v1/core/works/{b.id}").json()["work"]["canonical_work_id"] == str(a.id)


@pytest.mark.skipif(not os.path.exists(TITLES_CSV), reason="project title list not mounted")
def test_project_title_list_imports_without_duplicates(db, seeded):
    """The owner's 60 dramas (zh/en/ru + aliases): registry never merges two different dramas' titles into one."""
    with open(TITLES_CSV, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        alts = [x.strip() for x in (r.get("alt_titles") or "").split(";") if x.strip()]
        d = _drama(db, title_ru=r["title_ru"] or None, title_en=r["title_en"] or None,
                   title_original=r["title_zh"] or None, tmdb_id=int(r["tmdb_id"]) if r["tmdb_id"] else None,
                   alt_titles=alts)
        registry.register_drama(db, d)
    db.commit()
    for r in rows:
        if r["title_zh"]:
            hits = registry.dramas_by_title(db, [r["title_zh"]])
            assert len(hits) == 1, r["title_zh"]
    assert db.scalar(select(func.count()).select_from(ExternalId).where(ExternalId.namespace == "tmdb")) == \
        len([r for r in rows if r["tmdb_id"]])


def test_rate_limited_source_retries_later_instead_of_giving_up(db, seeded):
    sources.set_transport("wikidata", httpx.MockTransport(lambda r: httpx.Response(429, text="slow down")))
    d = _drama(db, title_original="长相思", year=2023)
    statuses = pump(rounds=2)
    assert "retry_scheduled" in statuses
    job = db.scalar(select(Job).where(Job.job_type == "core.match_drama"))
    db.refresh(job)
    assert job.status == "retry_scheduled" and "429" in (job.last_error or "")
    assert db.scalar(select(func.count()).select_from(AdaptationLink).where(AdaptationLink.drama_id == d.id)) == 0
