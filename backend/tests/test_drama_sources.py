"""Dailymotion, Rutube, VK Video adapters, manual episode links, TMDB alternative titles and 'where to watch'.
All provider data is MOCK (httpx.MockTransport); no live call."""
import httpx
import pytest
from sqlalchemy import select

from app.core.errors import ValidationFailed
from app.models import Drama, VideoProvider, VideoSource
from app.services.drama import importer, manual_links, providers, tester, watch
from app.services.drama.adapters.dailymotion import episode_number, geo_rules
from tests.test_drama import ACTOR, DEFAULTS, _result, _run, _seed


@pytest.fixture(autouse=True)
def _video_features_on(monkeypatch):
    """These tests cover the archived video-provider code (ADR-0002), so they turn its flag on."""
    from app.services import settings_store

    monkeypatch.setitem(settings_store.DEFAULTS, "drama_video_providers_enabled", True)


RT1 = "0123456789abcdef0123456789abcdef"
RT2 = "fedcba9876543210fedcba9876543210"


def _drama(db, title="Принцесса Чжаоян", original="昭阳公主", en="The Shadow Sovereign"):
    importer.run_import(db, f"{title}\n".encode(), "l.txt", ACTOR, DEFAULTS)
    ps = _seed(db)
    d = db.scalar(select(Drama).where(Drama.title_ru == title))
    d.title_original, d.title_en = original, en
    db.commit()
    return d, ps


def _exec(db, slug, transport_key=None, transport=None):
    if transport is not None:
        tester.set_transport(transport_key or slug, transport)
    try:
        run = _run(db, [slug])
        tester.execute_run(db, run.id, attempt=1, max_attempts=4)
    finally:
        if transport is not None:
            tester.set_transport(transport_key or slug, None)
    db.expire_all()
    return run


# ------------------------------------------------------------------ Dailymotion

def test_episode_number_and_geo_parsing():
    assert episode_number("【昭阳公主】第12集 MOCK") == 12
    assert episode_number("The Shadow Sovereign EP03 (EngSub)") == 3
    assert episode_number("Принцесса Чжаоян 7 серия") == 7
    assert episode_number("Принцесса Чжаоян 3-я серия") == 3
    assert episode_number("Принцесса Чжаоян 12-я серия") == 12
    assert episode_number("Принцесса Чжаоян 3-ая серия") == 3
    assert episode_number("ПРИНЦЕССА 3-АЯ СЕРИЯ") == 3
    assert episode_number("Принцесса Чжаоян 3-ья серия") == 3
    assert episode_number("3-я") is None
    assert episode_number("Принцесса Чжаоян трейлер") is None
    assert geo_rules(["allow"]) == {}
    assert geo_rules(["allow", "ru", "kz"]) == {"allowed": ["KZ", "RU"]}
    assert geo_rules(["deny", "cn"]) == {"blocked": ["CN"]}


def _dm_handler(calls):
    def handle(req: httpx.Request):
        calls.append(req)
        assert req.url.host == "api.dailymotion.com" and req.url.path == "/videos"
        assert req.url.params["owners"] == "xOFFICIAL"
        if req.url.params["search"] != "昭阳公主":
            return httpx.Response(200, json={"list": [], "has_more": False})
        mk = lambda i, t, d=2700, **kw: {"id": f"xv{i}", "title": t, "duration": d, "allow_embed": True,  # noqa: E731
                                         "geoblocking": ["allow"], "language": "zh", "owner": "xOFFICIAL",
                                         "owner.username": "official", "private": False, "status": "published", **kw}
        return httpx.Response(200, json={"has_more": False, "list": [
            mk(1, "【昭阳公主】第1集 MOCK"), mk(2, "【昭阳公主】第2集 MOCK", geoblocking=["deny", "cn"]),
            mk(3, "【昭阳公主】预告 MOCK", d=120), mk(4, "【昭阳公主】第3集 片段", d=90),
            mk(5, "【另一部剧】第1集 MOCK"), mk(6, "【昭阳公主】第1集 MOCK duplicate")]})
    return handle


def test_dailymotion_matches_official_owner_episodes(db):
    d, ps = _drama(db)
    providers.update(db, ps["dailymotion"], {"enabled": True, "config": {"official_owner_ids": ["xOFFICIAL"]}}, ACTOR)
    db.commit()
    calls = []
    run = _exec(db, "dailymotion", transport=httpx.MockTransport(_dm_handler(calls)))
    r = _result(db, run, "Принцесса Чжаоян", "dailymotion")
    assert r.status == "found" and r.full_episodes == 2 and r.audio_languages == ["zh"]
    assert r.geo_restrictions == {"blocked": ["CN"]} and r.embed_available is True
    assert len(calls) == 1  # original title matched first, no further searches
    srcs = db.scalars(select(VideoSource)).all()
    assert sorted(s.embed_url for s in srcs) == ["https://www.dailymotion.com/embed/video/xv1",
                                                 "https://www.dailymotion.com/embed/video/xv2"]


def test_dailymotion_ordinal_episode_skips_trailer(db):
    d, ps = _drama(db)
    providers.update(db, ps["dailymotion"], {"enabled": True, "config": {"official_owner_ids": ["xOFFICIAL"]}}, ACTOR)
    db.commit()

    def video(vid, title):
        return {"id": vid, "title": title, "duration": 2700, "allow_embed": True, "geoblocking": ["allow"],
                "language": "ru", "owner": "xOFFICIAL", "owner.username": "official", "private": False,
                "status": "published"}

    def handle(req):
        if req.url.params["search"] != "Принцесса Чжаоян":
            return httpx.Response(200, json={"list": [], "has_more": False})
        return httpx.Response(200, json={"has_more": False, "list": [
            video("xvT", "Принцесса Чжаоян 3-я серия трейлер"),
            video("xv1", "Принцесса Чжаоян 3-я серия")]})

    run = _exec(db, "dailymotion", transport=httpx.MockTransport(handle))
    r = _result(db, run, "Принцесса Чжаоян", "dailymotion")
    assert r.status == "found" and r.full_episodes == 1
    assert [s.embed_url for s in db.scalars(select(VideoSource)).all()] == [
        "https://www.dailymotion.com/embed/video/xv1"]


def test_dailymotion_without_owner_allowlist_is_ambiguous(db):
    d, ps = _drama(db)
    providers.update(db, ps["dailymotion"], {"enabled": True, "config": {"official_owner_ids": []}}, ACTOR)
    db.commit()

    def handle(req):
        assert "owners" not in req.url.params
        return httpx.Response(200, json={"has_more": False, "list": [
            {"id": "xv1", "title": "【昭阳公主】第1集", "duration": 2700, "owner": "xSOMEONE"}]})
    run = _exec(db, "dailymotion", transport=httpx.MockTransport(handle))
    r = _result(db, run, "Принцесса Чжаоян", "dailymotion")
    assert r.status == "ambiguous" and r.candidates
    assert db.scalars(select(VideoSource)).all() == []


# ------------------------------------------------------------------ manual links

def test_manual_link_parsing_accepts_only_provider_hosts(db):
    assert manual_links.parse_rutube(f"https://rutube.ru/video/{RT1}/?r=wd") == RT1
    assert manual_links.parse_rutube(f"https://rutube.ru/play/embed/{RT1}") == RT1
    assert manual_links.parse_vk("https://vkvideo.ru/video-123_456") == "-123_456"
    assert manual_links.parse_vk("https://vk.com/video_ext.php?oid=-1&id=2&hash=abc123") == "-1_2_abc123"
    for bad in (f"http://rutube.ru/video/{RT1}/", f"https://evil.example/rutube.ru/video/{RT1}/",
                "https://rutube.ru/video/notanid/"):
        with pytest.raises(ValidationFailed):
            manual_links.parse_rutube(bad)
    with pytest.raises(ValidationFailed):
        manual_links.parse_vk("https://vk.com.evil.ru/video-1_2")


def test_manual_links_rejected_when_rights_denied(db):
    d, ps = _drama(db)
    providers.update(db, ps["rutube"], {"rights_status": "denied"}, ACTOR)
    with pytest.raises(ValidationFailed):
        manual_links.set_links(db, ACTOR, d, ps["rutube"], {"1": f"https://rutube.ru/video/{RT1}/"})


def test_rutube_verifies_manual_links(db):
    d, ps = _drama(db)
    providers.update(db, ps["rutube"], {"enabled": True, "config": {"official_author_ids": ["42"]}}, ACTOR)
    manual_links.set_links(db, ACTOR, d, ps["rutube"], {"1": f"https://rutube.ru/video/{RT1}/",
                                                        "2": f"https://rutube.ru/video/{RT2}/"})
    db.commit()

    def handle(req):
        assert req.url.host == "rutube.ru" and req.url.path.startswith("/api/play/options/")
        vid = req.url.path.rstrip("/").rsplit("/", 1)[-1]
        author = {"id": 42, "name": "Official"} if vid == RT1 else {"id": 7, "name": "Reuploader"}
        return httpx.Response(200, json={"title": "MOCK", "duration": 2_700_000, "author": author, "is_adult": False,
                                         "has_video": True, "video_balancer": {"m3u8": "https://never.stored/x"}})
    run = _exec(db, "rutube", transport=httpx.MockTransport(handle))
    r = _result(db, run, "Принцесса Чжаоян", "rutube")
    assert r.status == "found" and r.full_episodes == 1
    assert r.evidence["rejected"] == [{"episode": 2, "reason": "author_not_allowed"}]
    srcs = db.scalars(select(VideoSource)).all()
    assert [s.embed_url for s in srcs] == [f"https://rutube.ru/play/embed/{RT1}"]
    assert "never.stored" not in str(r.evidence)


def test_rutube_without_links_is_not_found_without_calls(db):
    d, ps = _drama(db)
    providers.update(db, ps["rutube"], {"enabled": True}, ACTOR)
    db.commit()
    run = _exec(db, "rutube", transport=httpx.MockTransport(lambda req: pytest.fail("no call expected")))
    assert _result(db, run, "Принцесса Чжаоян", "rutube").status == "not_found"


def test_vk_without_token_is_shape_checked_only(db, monkeypatch):
    monkeypatch.delenv("QD_VK_TOKEN", raising=False)
    d, ps = _drama(db)
    providers.update(db, ps["vk"], {"enabled": True}, ACTOR)
    manual_links.set_links(db, ACTOR, d, ps["vk"], {"1": "https://vkvideo.ru/video-123_456"})
    db.commit()
    run = _exec(db, "vk", transport=httpx.MockTransport(lambda req: pytest.fail("no call expected")))
    r = _result(db, run, "Принцесса Чжаоян", "vk")
    assert r.status == "found" and r.exact_match is None and r.evidence["verified"] is False
    assert db.scalar(select(VideoSource)).embed_url == "https://vkvideo.ru/video_ext.php?oid=-123&id=456"


def test_vk_with_token_verifies_and_scrubs_token(db, monkeypatch):
    token = "vk1.a.SECRET-TOKEN"
    monkeypatch.setenv("QD_VK_TOKEN", token)
    d, ps = _drama(db)
    providers.update(db, ps["vk"], {"enabled": True, "config": {"official_owner_ids": ["-123"]}}, ACTOR)
    manual_links.set_links(db, ACTOR, d, ps["vk"], {"1": "https://vkvideo.ru/video-123_456",
                                                    "2": "https://vkvideo.ru/video-999_1"})
    db.commit()

    def handle(req):
        assert req.url.host == "api.vk.com" and req.url.path == "/method/video.get"
        return httpx.Response(200, json={"response": {"items": [
            {"owner_id": -123, "id": 456, "duration": 2700,
             "player": "https://vkvideo.ru/video_ext.php?oid=-123&id=456&hash=h1"},
            {"owner_id": -999, "id": 1, "duration": 2700, "player": "https://vkvideo.ru/video_ext.php?oid=-999&id=1"}]}})
    run = _exec(db, "vk", transport=httpx.MockTransport(handle))
    r = _result(db, run, "Принцесса Чжаоян", "vk")
    assert r.status == "found" and r.full_episodes == 1
    assert r.evidence["rejected"] == [{"episode": 2, "reason": "owner_not_allowed"}]
    assert db.scalar(select(VideoSource)).embed_url == "https://vkvideo.ru/video_ext.php?oid=-123&id=456&hash=h1"
    assert token not in str(r.evidence) + str(r.error_message)


# ------------------------------------------------------------------ TMDB titles + where to watch

def test_tmdb_confirmed_id_adds_alternative_titles(db):
    d, ps = _drama(db, original=None, en=None)
    d.tmdb_id = 7
    providers.update(db, ps["tmdb"], {"enabled": True, "credential": "eyJMOCK", "config": {"watch_regions": ["RU"]}},
                     ACTOR)
    db.commit()
    tv = {"name": "Принцесса Чжаоян", "original_name": "昭阳公主", "number_of_episodes": 18,
          "translations": {"translations": [
              {"iso_639_1": "en", "data": {"name": "The Shadow Sovereign"}},
              {"iso_639_1": "zh", "data": {"name": "昭陽公主"}}, {"iso_639_1": "th", "data": {"name": "ไทย"}}]},
          "alternative_titles": {"results": [{"iso_3166_1": "RU", "title": "Тень государыни"},
                                             {"iso_3166_1": "US", "title": "Princess Zhaoyang"},
                                             {"iso_3166_1": "JP", "title": "昭陽公主～影～"}]}}

    def handle(req):
        if req.url.path.endswith("/watch/providers"):
            return httpx.Response(200, json={"results": {"RU": {"link": "https://www.themoviedb.org/tv/7/watch",
                                                                "rent": [{"provider_name": "MOCK Okko",
                                                                          "logo_path": "/o.png"}]}}})
        assert req.url.params["append_to_response"] == "alternative_titles,translations"
        return httpx.Response(200, json=tv)
    _exec(db, "tmdb", transport=httpx.MockTransport(handle))
    d = db.get(Drama, d.id)
    assert d.title_original == "昭阳公主" and d.title_en == "The Shadow Sovereign"
    assert d.alt_titles == ["昭陽公主", "Тень государыни", "Princess Zhaoyang"]
    titles = tester.query_for(d).titles()
    assert titles[:3] == ["昭阳公主", "The Shadow Sovereign", "Принцесса Чжаоян"]

    w = watch.where_to_watch(db, d)
    assert w["playable_on_site"] is False and w["show_fallback"] is True
    assert w["official"][0]["type"] == "rent" and w["official_attribution"] == "JustWatch"
    kp = next(s for s in w["search"] if s["service"] == "kinopoisk")
    assert kp["kind"] == "search" and kp["query"] == "Принцесса Чжаоян" and kp["url"].startswith("https://www.kinopoisk.ru/")
    assert next(s for s in w["search"] if s["service"] == "iqiyi")["query"] == "昭阳公主"


def test_watch_endpoint_and_manual_links_api(client, db):
    d, ps = _drama(db)
    p = db.scalar(select(VideoProvider).where(VideoProvider.slug == "rutube"))
    r = client.put(f"/api/v1/drama/dramas/{d.id}/manual-links",
                   json={"provider": "rutube", "links": {"1": f"https://rutube.ru/video/{RT1}/"}})
    assert r.status_code == 200 and r.json()["links"] == {"1": RT1}
    r = client.put(f"/api/v1/drama/dramas/{d.id}/manual-links",
                   json={"provider": "rutube", "links": {"2": "https://evil.example/x"}})
    assert r.status_code == 400
    r = client.get(f"/api/v1/drama/dramas/{d.id}/watch")
    assert r.status_code == 200 and r.json()["show_fallback"] is True and p is not None
