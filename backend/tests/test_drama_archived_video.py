"""ADR-0002: Qivara Drama is an information portal + watch tracker. Video features are archived behind a flag."""
from app.models import Drama
from app.services import settings_store


def test_video_provider_endpoints_are_gone_by_default(client, db):
    assert settings_store.get(db, "drama_video_providers_enabled") is False
    for method, path in [("get", "/api/v1/drama/providers"), ("post", "/api/v1/drama/providers/seed"),
                         ("get", "/api/v1/drama/check-runs"), ("post", "/api/v1/drama/check-runs")]:
        r = getattr(client, method)(path, json={}) if method == "post" else client.get(path)
        assert r.status_code == 410, (path, r.status_code, r.text)


def test_catalog_still_works_and_watch_shows_no_search_links(client, db):
    r = client.post("/api/v1/drama/dramas", json={"title_ru": "Тестовая дорама", "title_original": "测试剧", "year": 2026,
                                                  "country": "CN", "drama_type": "long"})
    assert r.status_code in (200, 201), r.text
    did = r.json()["drama"]["id"]
    assert client.get(f"/api/v1/drama/dramas/{did}").status_code == 200
    w = client.get(f"/api/v1/drama/dramas/{did}/watch").json()
    assert w["playable_on_site"] is False and w["search"] == []
    assert db.get(Drama, __import__("uuid").UUID(did)) is not None
