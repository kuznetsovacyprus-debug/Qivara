"""Qivara Drama Provider Tester. All provider data here is MOCK (fixtures or httpx.MockTransport); no live call."""
import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.db import session_scope
from app.core.errors import ValidationFailed
from app.models import (
    Drama,
    DramaNovelLink,
    Episode,
    ProviderCheckResult,
    ProviderCheckRun,
    VideoProvider,
    VideoSource,
)
from app.services.audit import Actor
from app.services.drama import importer, links, providers, tester
from app.services.drama.urls import validate_embed_url
from tests.conftest import run_jobs


@pytest.fixture(autouse=True)
def _video_features_on(monkeypatch):
    """These tests cover the archived video-provider code (ADR-0002), so they turn its flag on."""
    from app.services import settings_store

    monkeypatch.setitem(settings_store.DEFAULTS, "drama_video_providers_enabled", True)


BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIST_60 = os.path.join(BACKEND, "data", "chinese_dramas_2026.txt")
ACTOR = Actor("user", None, "tester@example.com", role="admin")
DEFAULTS = {"drama_type": "long", "country": "CN", "year": 2026, "year_verified": False}


def _import_60(db):
    with open(LIST_60, "rb") as f:
        job = importer.run_import(db, f.read(), "chinese_dramas_2026.txt", ACTOR, DEFAULTS)
    db.commit()
    return job


def _seed(db):
    providers.seed(db)
    db.commit()
    return {p.slug: p for p in db.scalars(select(VideoProvider)).all()}


def _run(db, slugs, segment="both", drama_ids=None):
    ps = {p.slug: p for p in db.scalars(select(VideoProvider)).all()}
    run = tester.create_run(db, ACTOR, [str(ps[s].id) for s in slugs], drama_ids, segment, "test")
    db.commit()
    return run


def _result(db, run, title, slug):
    return db.scalar(select(ProviderCheckResult).join(Drama, Drama.id == ProviderCheckResult.drama_id)
                     .join(VideoProvider, VideoProvider.id == ProviderCheckResult.provider_id)
                     .where(ProviderCheckResult.run_id == run.id, Drama.title_ru == title, VideoProvider.slug == slug))


# ------------------------------------------------------------------ import

def test_import_txt_list_skips_headers_and_is_idempotent(db):
    job = _import_60(db)
    assert (job.total, job.created, job.errors) == (60, 60, [])
    assert db.scalar(select(func.count()).select_from(Drama)) == 60
    d = db.scalar(select(Drama).where(Drama.title_ru == "Трепет цикады"))
    assert d.year == 2026 and d.year_verified is False and d.country == "CN" and d.drama_type == "long"
    assert db.scalar(select(Drama).where(Drama.title_ru.ilike("%предварительный%"))) is None  # header skipped
    again = _import_60(db)
    assert (again.created, again.updated, again.unchanged) == (0, 0, 60)
    assert db.scalar(select(func.count()).select_from(Drama)) == 60


def test_import_csv_json_conflicts_and_no_fuzzy_merge(db):
    csv_text = ("title_ru,title_en,year,tmdb_id,episode_count,drama_type\n"
                "Чаша весны,Cup of Spring,2026,111,36,long\n"
                "Чаша весны 2,,2026,,,long\n"
                "Невеста гендиректора,,2025,,80,short\n"
                ",,2026,,,long\n")
    job = importer.run_import(db, csv_text.encode(), "list.csv", ACTOR, {"country": "CN"})
    assert (job.created, len(job.errors)) == (3, 1) and job.errors[0]["code"] == "row_no_title"
    # similar title is a different drama; punctuation/case differences are the same exact title
    assert db.scalar(select(func.count()).select_from(Drama).where(Drama.title_ru.like("Чаша весны%"))) == 2
    j2 = importer.run_import(db, json.dumps([{"title_ru": "ЧАША ВЕСНЫ!", "year": 2026, "episode_count": 40}]).encode(),
                             "x.json", ACTOR, {"country": "CN"})
    assert (j2.created, j2.updated) == (0, 1)
    d = db.scalar(select(Drama).where(Drama.tmdb_id == 111))
    assert d.episode_count == 36 and d.needs_review is True  # existing value kept, conflict recorded
    assert d.review_notes[0]["field"] == "episode_count" and d.review_notes[0]["import"] == 40
    j3 = importer.run_import(db, '[{"title_ru": "Другое название", "year": 2026, "tmdb_id": 111}]'.encode(), "y.json", ACTOR,
                             {"country": "CN"})
    assert j3.created == 0 and j3.updated == 1  # same tmdb id = same drama; new title kept as review note
    j4 = importer.run_import(db, '[{"title_ru": "Чаша весны", "year": 2026, "tmdb_id": 222}]'.encode(), "z.json", ACTOR,
                             {"country": "CN"})
    assert j4.errors and j4.errors[0]["code"] == "identity_conflict"
    short = db.scalar(select(Drama).where(Drama.drama_type == "short"))
    assert short.title_ru == "Невеста гендиректора" and short.episode_count == 80


def test_txt_attributes_and_validation():
    rows = importer.parse_txt("1. Title A | year=2025 | tmdb=5 | type=short\n2. Title B\n", "title_en")
    assert rows[0] == {"title_en": "Title A", "year": "2025", "tmdb_id": "5", "drama_type": "short"}
    with pytest.raises(ValidationFailed):
        importer.clean_row({"title_ru": "X", "country": "China"}, {})
    with pytest.raises(ValidationFailed):
        importer.clean_row({"title_ru": "X", "year": "20x6"}, {})


# ------------------------------------------------------------------ mock provider checks

def test_mock_run_maps_episodes_languages_and_errors(db):
    _import_60(db)
    _seed(db)
    run = _run(db, ["mock"])
    statuses = run_jobs()
    assert "retry_scheduled" in statuses  # 429 + timeout trigger a backoff retry of the job
    db.expire_all()
    first = _result(db, run, "Принцесса Чжаоян", "mock")
    assert first.status == "rate_limited" and first.error_code == "not_attempted"  # backed off after the 429
    try:
        tester.execute_run(db, run.id, attempt=2, max_attempts=4)  # what the scheduled retry does
    except Exception as e:  # noqa: BLE001
        assert getattr(e, "retryable", False)
    db.expire_all()
    pz = _result(db, run, "Принцесса Чжаоян", "mock")
    assert pz.status == "found" and pz.exact_match and pz.full_episodes == 3 and pz.is_mock
    assert pz.audio_languages == ["ru", "zh"] and pz.subtitle_languages == ["en", "ru"]
    assert pz.dubbing_studios == ["MOCK Dub Studio"] and pz.geo_restrictions == {"blocked": ["US"]}
    d = db.scalar(select(Drama).where(Drama.title_ru == "Принцесса Чжаоян"))
    eps = db.scalars(select(Episode).where(Episode.drama_id == d.id).order_by(Episode.number)).all()
    assert [e.number for e in eps] == [1, 2, 3]
    vs2 = db.scalar(select(VideoSource).where(VideoSource.episode_id == eps[1].id))
    assert vs2.audio_languages == ["zh", "ru"] and vs2.subtitle_languages == ["ru"]  # separate per episode
    assert vs2.embed_url.startswith("https://player.mock-provider.test/") and vs2.is_mock
    steel = _result(db, run, "Стальной лес", "mock")
    assert steel.full_episodes == 2 and steel.subtitle_languages == ["unknown"]  # non-full episode not counted
    assert _result(db, run, "Мо Ли", "mock").status == "ambiguous"
    assert _result(db, run, "Пробуждение", "mock").status == "error"
    assert _result(db, run, "Мой господин Страус", "mock").embed_available is False
    assert _result(db, run, "Зимняя охота", "mock").status == "rate_limited"
    assert _result(db, run, "Игра бездны", "mock").status == "timeout"
    assert _result(db, run, "Трепет цикады", "mock").status == "not_found"
    # later attempts: the fixture keeps failing → the run ends partial after max attempts, no duplicates
    for attempt in (3, 4):
        try:
            tester.execute_run(db, run.id, attempt=attempt, max_attempts=4)
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "retryable", False)
    db.expire_all()
    r = db.get(ProviderCheckRun, run.id)
    assert r.status == "partial" and r.finished_at is not None
    assert db.scalar(select(func.count()).select_from(ProviderCheckResult)
                     .where(ProviderCheckResult.run_id == run.id)) == 60
    assert _result(db, run, "Зимняя охота", "mock").api_calls >= 4  # retried checks accumulate calls


def test_blocked_providers_never_call_out(db):
    _import_60(db)
    ps = _seed(db)
    for s in ("kodik", "mostream", "dramabos", "movies_nexus", "dramaapi", "youtube"):
        ps[s].enabled = True
    db.commit()

    def boom(request):
        raise AssertionError(f"unexpected request to {request.url}")

    tester.set_transport("youtube", httpx.MockTransport(boom))
    try:
        run = _run(db, ["kodik", "mostream", "dramabos", "movies_nexus", "dramaapi", "youtube"])
        run_jobs()
    finally:
        tester.set_transport("youtube", None)
    db.expire_all()
    rows = db.scalars(select(ProviderCheckResult).where(ProviderCheckResult.run_id == run.id)).all()
    assert len(rows) == 360 and {r.status for r in rows} == {"blocked"}
    k = _result(db, run, "Чаша весны", "kodik")
    assert "partner" in k.error_message and k.api_calls == 0
    assert "API key is not configured" in _result(db, run, "Чаша весны", "youtube").error_message
    assert tester.readiness(ps["kodik"])["status"] == "BLOCKED"


def test_budget_limit_stops_calls(db):
    _import_60(db)
    ps = _seed(db)
    ps["mock"].daily_unit_budget = 2
    db.commit()
    run = _run(db, ["mock"])
    tester.execute_run(db, run.id, attempt=4, max_attempts=4)
    db.expire_all()
    rows = db.scalars(select(ProviderCheckResult).where(ProviderCheckResult.run_id == run.id)).all()
    assert sum(r.cost_units for r in rows) == 2
    assert sum(1 for r in rows if r.status == "budget_exhausted") == 58


# ------------------------------------------------------------------ embed URL / SSRF

@pytest.mark.parametrize("url,code", [
    ("http://player.mock-provider.test/x", "embed_url_scheme"),
    ("https://127.0.0.1/x", "embed_url_ip"),
    ("https://[::1]/x", "embed_url_ip"),
    ("https://localhost/x", "embed_url_internal"),
    ("https://metadata.google.internal/x", "embed_url_internal"),
    ("https://user:pw@player.mock-provider.test/x", "embed_url_credentials"),
    ("https://player.mock-provider.test:8443/x", "embed_url_port"),
    ("https://evil.example/x", "embed_host_not_allowed"),
    ("https://mock-provider.test.evil.example/x", "embed_host_not_allowed"),
    ("javascript:alert(1)", "embed_url_scheme"),
])
def test_embed_url_validation_rejects(url, code):
    with pytest.raises(ValidationFailed) as e:
        validate_embed_url(url, ["mock-provider.test"])
    assert e.value.code == code


def test_embed_url_validation_accepts_subdomain():
    assert validate_embed_url("https://player.mock-provider.test/e/1", ["mock-provider.test"])


def test_sources_outside_allowlist_are_not_stored(db):
    importer.run_import(db, "Южное бюро\nЧаша весны\nПринцесса Чжаоян\n".encode(), "l.txt", ACTOR, DEFAULTS)
    _seed(db)
    p = VideoProvider(slug="mock_b", name="MOCK B", adapter="mock", is_mock=True, enabled=True, priority=901,
                      allowed_embed_hosts=["player.mock-provider.test"], config={"catalog": "mock_b"})
    db.add(p)
    db.commit()
    run = _run(db, ["mock_b"])
    tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    db.expire_all()
    bad = _result(db, run, "Южное бюро", "mock_b")
    assert bad.status == "found" and bad.evidence["sources_stored"] == 0
    assert bad.evidence["sources_rejected"][0]["code"] == "embed_host_not_allowed"
    assert db.scalar(select(func.count()).select_from(VideoSource).where(VideoSource.embed_url.like("%evil%"))) == 0


# ------------------------------------------------------------------ YouTube adapter (MockTransport)

KEY = "AIzaSy-SECRET-TEST-KEY-123"


def _yt_handler(calls, official="UC_official", fail_403=False):
    def handle(request: httpx.Request):
        calls.append(str(request.url))
        assert request.url.host == "www.googleapis.com"
        if fail_403:
            return httpx.Response(403, text=f'{{"error": "API key not valid: {KEY}"}}')
        path = request.url.path
        if path.endswith("/search"):
            return httpx.Response(200, json={"items": [
                {"id": {"playlistId": "PL1"}, "snippet": {"title": "【MOCK】Принцесса Чжаоян | все серии",
                                                          "channelId": official, "channelTitle": "Official"}},
                {"id": {"playlistId": "PL2"}, "snippet": {"title": "Принцесса Чжаоян fan cut",
                                                          "channelId": "UC_fan", "channelTitle": "Fan"}}]})
        if path.endswith("/playlistItems"):
            return httpx.Response(200, json={"items": [
                {"snippet": {"position": i}, "contentDetails": {"videoId": f"v{i}"}} for i in range(4)]})
        if path.endswith("/videos"):
            def v(i, dur, emb=True, rr=None):
                cd = {"duration": dur, "definition": "hd", "caption": "true"}
                if rr:
                    cd["regionRestriction"] = rr
                return {"id": f"v{i}", "snippet": {"defaultAudioLanguage": "zh-CN"}, "contentDetails": cd,
                        "status": {"privacyStatus": "public", "embeddable": emb}}
            return httpx.Response(200, json={"items": [
                v(0, "PT45M10S", rr={"blocked": ["RU"]}), v(1, "PT44M"), v(2, "PT1M30S"), v(3, "PT46M", emb=False)]})
        return httpx.Response(404)
    return handle


def _yt_setup(db, official_ids):
    importer.run_import(db, "Принцесса Чжаоян\n".encode(), "l.txt", ACTOR, DEFAULTS)
    ps = _seed(db)
    yt = ps["youtube"]
    providers.update(db, yt, {"enabled": True, "credential": KEY,
                              "config": {**yt.config, "official_channel_ids": official_ids}}, ACTOR)
    db.commit()
    return yt


def test_youtube_exact_match_counts_full_episodes_and_scrubs_key(db):
    _yt_setup(db, ["UC_official"])
    calls = []
    tester.set_transport("youtube", httpx.MockTransport(_yt_handler(calls)))
    try:
        run = _run(db, ["youtube"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("youtube", None)
    db.expire_all()
    r = _result(db, run, "Принцесса Чжаоян", "youtube")
    assert r.status == "found" and r.matched_external_id == "PL1"
    assert r.full_episodes == 3  # the 90-second clip is not a full episode
    assert r.audio_languages == ["zh"] and r.subtitle_languages == ["unknown"]
    assert r.embed_available is False  # one episode is not embeddable
    assert r.geo_restrictions == {"blocked": ["RU"]} and r.qualities == ["HD"]
    assert r.api_calls == 3 and r.cost_units == 102  # search.list = 100 units, the two list calls = 1 each
    srcs = db.scalars(select(VideoSource)).all()
    assert len(srcs) == 3 and all(s.embed_url.startswith("https://www.youtube-nocookie.com/embed/") for s in srcs)
    assert all(s.player_api == "youtube_iframe" for s in srcs)
    stored = json.dumps([r.evidence, r.error_message, r.candidates, [s.embed_url for s in srcs]], ensure_ascii=False)
    assert KEY not in stored


def test_youtube_without_official_allowlist_is_ambiguous(db):
    _yt_setup(db, [])
    tester.set_transport("youtube", httpx.MockTransport(_yt_handler([])))
    try:
        run = _run(db, ["youtube"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("youtube", None)
    r = _result(db, run, "Принцесса Чжаоян", "youtube")
    assert r.status == "ambiguous" and len(r.candidates) == 2
    assert db.scalar(select(func.count()).select_from(VideoSource)) == 0


def test_youtube_403_is_blocked_and_key_not_leaked(db):
    _yt_setup(db, ["UC_official"])
    tester.set_transport("youtube", httpx.MockTransport(_yt_handler([], fail_403=True)))
    try:
        run = _run(db, ["youtube"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("youtube", None)
    r = _result(db, run, "Принцесса Чжаоян", "youtube")
    assert r.status == "blocked" and r.error_code == "http_403"
    assert KEY not in (r.error_message or "") and "***" in r.error_message


def test_youtube_429_is_rate_limited(db):
    _yt_setup(db, ["UC_official"])
    tester.set_transport("youtube", httpx.MockTransport(lambda req: httpx.Response(429, headers={"retry-after": "30"})))
    try:
        run = _run(db, ["youtube"])
        with pytest.raises(Exception) as e:
            tester.execute_run(db, run.id, attempt=1, max_attempts=4)
        assert e.value.code == "drama_check_retry"
    finally:
        tester.set_transport("youtube", None)
    r = _result(db, run, "Принцесса Чжаоян", "youtube")
    assert r.status == "rate_limited" and r.evidence["retry_after"] == 30


def test_youtube_network_timeout(db):
    _yt_setup(db, ["UC_official"])

    def slow(req):
        raise httpx.ReadTimeout("timed out", request=req)

    tester.set_transport("youtube", httpx.MockTransport(slow))
    try:
        run = _run(db, ["youtube"])
        tester.execute_run(db, run.id, attempt=4, max_attempts=4)
    finally:
        tester.set_transport("youtube", None)
    assert _result(db, run, "Принцесса Чжаоян", "youtube").status == "timeout"
    db.expire_all()
    assert db.get(ProviderCheckRun, run.id).status == "partial"


# ------------------------------------------------------------------ TMDB adapter (MockTransport)

def _tmdb(results, tv=None):
    def handle(req: httpx.Request):
        assert req.url.host == "api.themoviedb.org" and req.headers.get("authorization") == "Bearer eyJMOCK"
        if req.url.path == "/3/search/tv":
            return httpx.Response(200, json={"results": results})
        if req.url.path.startswith("/3/tv/") and req.url.path.endswith("/watch/providers"):
            return httpx.Response(200, json={"results": {"RU": {"link": "https://www.themoviedb.org/tv/7/watch",
                                                                "flatrate": [{"provider_name": "MOCK TV"}]}}})
        if req.url.path.startswith("/3/tv/"):
            return httpx.Response(200, json=tv or {})
        return httpx.Response(404)
    return httpx.MockTransport(handle)


def _tmdb_setup(db, text="Принцесса Чжаоян\n"):
    importer.run_import(db, text.encode(), "l.txt", ACTOR, DEFAULTS)
    ps = _seed(db)
    providers.update(db, ps["tmdb"], {"enabled": True, "credential": "eyJMOCK", "config": {"watch_regions": ["RU"]}},
                     ACTOR)
    db.commit()


def test_tmdb_exact_unique_match_is_suggestion_only(db):
    _tmdb_setup(db)
    tv = {"name": "Принцесса Чжаоян", "original_name": "平阳公主", "number_of_episodes": 40, "poster_path": "/p.jpg"}
    tester.set_transport("tmdb", _tmdb([{"id": 7, "name": "Принцесса Чжаоян", "original_name": "平阳公主",
                                         "origin_country": ["CN"]},
                                        {"id": 8, "name": "Принцесса Чжаоян", "origin_country": ["TW"]}], tv))
    try:
        run = _run(db, ["tmdb"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("tmdb", None)
    db.expire_all()
    r = _result(db, run, "Принцесса Чжаоян", "tmdb")
    assert r.status == "found" and r.matched_external_id == "7" and r.expected_episodes == 40
    assert r.official_links[0]["attribution"] == "JustWatch"
    d = db.scalar(select(Drama).where(Drama.title_ru == "Принцесса Чжаоян"))
    assert d.tmdb_id is None and d.episode_count is None  # search match is not applied without a person


def test_tmdb_confirmed_id_fills_missing_metadata(db):
    _tmdb_setup(db)
    d = db.scalar(select(Drama))
    d.tmdb_id = 7
    db.commit()
    tester.set_transport("tmdb", _tmdb([], {"name": "Принцесса Чжаоян", "original_name": "平阳公主",
                                            "number_of_episodes": 40, "poster_path": "/p.jpg"}))
    try:
        run = _run(db, ["tmdb"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("tmdb", None)
    db.expire_all()
    d = db.get(Drama, d.id)
    assert d.episode_count == 40 and d.episode_count_source == "tmdb" and d.title_original == "平阳公主"
    assert d.poster_provenance["source"] == "tmdb"


def test_tmdb_two_exact_matches_are_ambiguous(db):
    _tmdb_setup(db)
    tester.set_transport("tmdb", _tmdb([{"id": 7, "name": "Принцесса Чжаоян", "origin_country": ["CN"]},
                                        {"id": 9, "name": "Принцесса Чжаоян", "origin_country": ["CN"]}]))
    try:
        run = _run(db, ["tmdb"])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        tester.set_transport("tmdb", None)
    assert _result(db, run, "Принцесса Чжаоян", "tmdb").status == "ambiguous"


# ------------------------------------------------------------------ reports

def test_report_matrix_segments_gaps_and_exports(client):
    with session_scope() as db:
        _import_60(db)
        importer.run_import(db, "Невеста генерального директора (MOCK)\n".encode(), "s.txt", ACTOR,
                            {**DEFAULTS, "drama_type": "short"})
        _seed(db)
        p = db.scalar(select(VideoProvider).where(VideoProvider.slug == "mock"))
        pid = str(p.id)
    r = client.post("/api/v1/drama/check-runs", json={"provider_ids": [pid], "name": "mock run"})
    assert r.status_code == 200, r.text
    run_id = r.json()["id"]
    with session_scope() as db:
        for attempt in (1, 2, 3, 4):
            try:
                tester.execute_run(db, run_id, attempt=attempt, max_attempts=4)
            except Exception as e:  # noqa: BLE001
                assert getattr(e, "retryable", False)
    rep = client.get(f"/api/v1/drama/check-runs/{run_id}").json()["report"]
    mock = rep["providers"][0]
    assert mock["is_mock"] and mock["segments"]["short"]["exact_found"] == 1
    assert mock["segments"]["long"]["checked"] == 60 and mock["segments"]["short"]["checked"] == 1
    assert mock["total"]["full_series_complete"] >= 2 and mock["total"]["full_series_incomplete"] == 1
    assert rep["suggested_priority"] == []  # mock providers are never ranked
    assert len(rep["gaps"]) == 61 and any(g["found_only_in_mock"] for g in rep["gaps"])
    assert len(rep["matrix"]) == 61
    csv_r = client.get(f"/api/v1/drama/check-runs/{run_id}/export.csv")
    assert csv_r.status_code == 200 and csv_r.text.lstrip("﻿").startswith("drama_id,title,")
    assert len(csv_r.text.strip().splitlines()) == 62
    js = client.get(f"/api/v1/drama/check-runs/{run_id}/export.json").json()
    assert js["run"]["id"] == run_id and "matrix" in js
    # reproducible: the stored snapshot equals a fresh computation
    with session_scope() as db:
        fresh = tester.build_report(db, run_id)
    assert fresh["providers"][0]["total"] == mock["total"]


# ------------------------------------------------------------------ API, RBAC, credentials

def test_api_import_provider_credentials_and_rbac(client):
    r = client.post("/api/v1/drama/providers/seed")
    assert r.status_code == 200 and "youtube" in r.json()["created"]
    with open(LIST_60, "rb") as f:
        r = client.post("/api/v1/drama/import", files={"file": ("chinese_dramas_2026.txt", f, "text/plain")},
                        data={"defaults": json.dumps(DEFAULTS)})
    assert r.status_code == 200 and r.json()["created"] == 60
    ps = {p["slug"]: p for p in client.get("/api/v1/drama/providers").json()["items"]}
    assert ps["kodik"]["readiness"]["status"] == "BLOCKED" and ps["mock"]["readiness"]["status"] == "READY"
    r = client.patch(f"/api/v1/drama/providers/{ps['youtube']['id']}", json={"credential": KEY, "enabled": True})
    assert r.status_code == 200 and r.json()["credential_stored"] is True
    listing = client.get("/api/v1/drama/providers").text
    assert KEY not in listing
    assert client.patch(f"/api/v1/drama/providers/{ps['youtube']['id']}",
                        json={"rights_status": "confirmed"}).status_code == 400  # evidence required
    assert client.patch(f"/api/v1/drama/providers/{ps['youtube']['id']}",
                        json={"allowed_embed_hosts": ["https://evil.example/"]}).status_code == 400
    r = client.post("/api/v1/drama/dramas", json={"title_ru": "Новая дорама", "tmdb_id": 555, "year": 2026})
    assert r.status_code == 200 and r.json()["result"] == "created"

    assert client.post("/api/users", json={"email": "v@example.com", "password": "viewer-password",
                                           "role": "viewer"}).status_code == 201
    assert client.post("/api/users", json={"email": "o@example.com", "password": "operator-password",
                                           "role": "operator"}).status_code == 201
    v = TestClient(client.app)
    assert v.post("/api/auth/login", json={"email": "v@example.com", "password": "viewer-password"}).status_code == 200
    v.headers["x-csrf-token"] = v.cookies.get("qf_csrf")
    assert v.get("/api/v1/drama/dramas").status_code == 200
    assert v.post("/api/v1/drama/dramas", json={"title_ru": "X"}).status_code == 403
    assert v.post("/api/v1/drama/check-runs", json={}).status_code == 403
    o = TestClient(client.app)
    assert o.post("/api/auth/login", json={"email": "o@example.com", "password": "operator-password"}).status_code == 200
    o.headers["x-csrf-token"] = o.cookies.get("qf_csrf")
    assert o.post("/api/v1/drama/check-runs", json={"provider_ids": [ps["mock"]["id"]]}).status_code == 200
    assert o.patch(f"/api/v1/drama/providers/{ps['mock']['id']}", json={"enabled": False}).status_code == 403
    with session_scope() as db:
        from app.models import AuditLog
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.action.like("drama.%"))).all())
    assert {"drama.import", "drama.provider_updated", "drama.check_run_created", "drama.manual_entry"} <= actions


def test_manual_checks_and_novel_link_suggestions(db):
    from app.models import DramaAdaptation

    _import_60(db)
    _seed(db)
    db.add(DramaAdaptation(dedup_key="zy", title_zh="逐玉", title_ru="В погоне за нефритом", alt_titles=[],
                           evidence=[{"url": "https://example.org/credits"}], alerts_sent=[], history=[],
                           source_novel_title_zh="逐玉（侯夫人与杀猪刀）"))
    db.commit()
    assert links.suggest(db) == 1 and links.suggest(db) == 0
    lk = db.scalar(select(DramaNovelLink))
    assert lk.review_status == "pending" and lk.method == "exact_title" and lk.evidence_urls
    run = _run(db, ["mock"])
    for attempt in (1, 2):
        try:
            tester.execute_run(db, run.id, attempt=attempt, max_attempts=4)
        except Exception:  # noqa: BLE001,S110 - retryable 429 from the fixture
            pass
    r = _result(db, run, "Принцесса Чжаоян", "mock")
    tester.record_manual(db, ACTOR, r.id, ads="present", mobile="works")
    assert (r.ads, r.mobile_playback) == ("present", "works")
    with pytest.raises(ValidationFailed):
        tester.record_manual(db, ACTOR, r.id, ads="maybe", mobile=None)
