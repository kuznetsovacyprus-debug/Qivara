"""Immersive Reading Standard + Digital Collector's Edition on the synthetic fixture novel: publishing templates
and readability, the Book Design System, cover/banner variants without burned-in text, chapter presentation
packages, quote cards from approved translations only, spoiler-safe collections, the Edition Manifest and its
version, the readiness score with the rights hard gate, the 3-work pilot and the Edition Studio API."""
import json

from sqlalchemy import select

from app.core.db import session_scope
from app.models import (
    ChapterTranslation,
    Edition,
    IllustrationSlot,
    MediaRef,
    OutboxEvent,
    SourceChapter,
)
from app.services import settings_store
from app.services.ai.providers import register_mock_responder
from app.services.edition import collections, design, readiness, templates
from app.services.edition import manifest as em
from app.services.illustration import analysis, placement
from tests import translation_mock
from tests.conftest import run_jobs
from tests.test_adaptation import drama_env  # noqa: F401 (fixture)
from tests.test_illustration import _plan_and_match, _png, world  # noqa: F401 (fixture)
from tests.test_translation import _translate


def design_responder(req):
    return json.dumps({"concept": "jade mist over a sword sect", "palette": {"primary": "#2E5E4E", "secondary": "#9DB7A5",
                                                                             "accent": "#C8A951"},
                       "typography": {"heading_family": "Cormorant", "body_size_px": 9},  # ignored: Qivara floor
                       "accents": ["#C8A951", "not-a-colour"], "palette_themes": {"light": {"bg": "#000"}}})


def quote_responder(req):
    d = json.loads(req.messages[0].content)
    first = d["paragraphs"][0]["id"]
    return json.dumps({"quotes": [{"block": first, "category": "iconic", "reason": "sets the tone"},
                                  {"block": "b999", "category": "iconic"}]})


def signed_get(client, path: str):
    import time

    from app.services.adaptation import integration
    from tests.test_adaptation import SECRET, TOKEN_IN

    ts = str(int(time.time()))
    return client.get(path, headers={"Authorization": f"Bearer {TOKEN_IN}", "X-Qivara-Timestamp": ts,
                                     "X-Qivara-Signature": integration.sign(SECRET, ts, "GET", path, b"")})


def _translated(nid, seq=2):
    for t in ("translation_ru", "translation_en", "edit_ru", "edit_en", "glossary"):
        register_mock_responder(t, translation_mock.responder)
    _translate(nid, seq)
    with session_scope() as db:
        ch = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == seq))
        for ct in db.scalars(select(ChapterTranslation).where(ChapterTranslation.chapter_id == ch.id)).all():
            ct.status = "approved"  # an editor approved it (QA phase is separate)
        return ch.id


def test_templates_are_readable_and_cover_all_genres(client):
    with session_scope() as db:
        templates.seed(db)
        ts = templates.all_templates(db)
        assert len(ts) == 13
        assert {t.key for t in ts} >= {"imperial_romance", "palace_intrigue", "wuxia", "xianxia", "historical_drama",
                                      "modern_romance", "urban_fantasy", "rebirth", "transmigration", "mystery",
                                      "thriller", "science_fiction", "republican_era"}
        for t in ts:
            rd = design.readability(t.base)
            assert rd["ok"], (t.key, [c for c in rd["checks"] if not c["ok"]])
        assert templates.guess(db, ["仙侠"], ["修仙"]) == "xianxia"
        pale = design._merge(ts[0].base, {"palette": {"primary": "#FAFAFA"}})
        on = pale["palette"]["on_theme"]
        assert on["dark"]["primary"] == "#FAFAFA" and on["light"]["primary"] != "#FAFAFA"  # darkened for light
        assert all(design.contrast(on[n]["primary"], th["bg"]) >= 3.0 for n, th in templates.SAFE_THEMES.items())
        assert design.readability(pale)["ok"]
        broken = {**ts[0].base, "typography": {**ts[0].base["typography"], "body_size_px": 12}}
        assert not design.readability(broken)["ok"]


def test_pilot_edition_end_to_end(world):  # noqa: F811
    nid, c = world["nid"], world["client"]
    register_mock_responder("book_design", design_responder)
    register_mock_responder("quote_selection", quote_responder)
    ch2 = _translated(nid)
    # visuals: one approved still in chapter 2
    _, (s1, _) = _plan_and_match(world)
    with session_scope() as db:
        placement.approve(db, db.get(IllustrationSlot, s1), "editor")
    cand = c.get("/api/v1/edition/pilot").json()
    mine = [x for x in cand["candidates"] if x["novel_id"] == str(nid)][0]
    assert mine["eligible"] and cand["bulk_enabled"] is False and cand["size"] == 3
    r = c.post("/api/v1/edition/pilot/start", json={})
    assert r.status_code == 200, r.text
    work_id = r.json()["started"][0]["work_id"]
    with session_scope() as db:
        ed = db.scalar(select(Edition).where(Edition.novel_id == nid))
        assert ed.pilot and ed.edition_version == 1
        ds = design.get(db, nid)
        assert ds.origin == "ai_adapted" and ds.status == "draft" and ds.template_key == "xianxia"
        assert ds.design["palette"]["primary"] == "#2E5E4E" and ds.design["typography"]["body_size_px"] == 18
        assert ds.design["palette"]["themes"] == templates.SAFE_THEMES and ds.design["accents"] == ["#C8A951"]
        assert ds.readability["ok"]
        m = ed.manifest
        for k in ("edition_id", "canonical_work_id", "edition_version", "visual_bible_id", "design_system_id",
                  "supported_languages", "cover_assets", "banner_assets", "chapter_packages", "character_collection",
                  "world_collection", "relationship_graph", "quote_collection", "multimedia_collection",
                  "reading_theme_config", "rights_status", "editorial_quality_score", "visual_quality_score",
                  "edition_readiness_score", "production_cost", "publication_status"):
            assert k in m, k
        assert m["canonical_work_id"] == work_id and m["multimedia_collection"]["music"]["enabled"] is False
        assert m["reading_theme_config"]["themes"] == ["light", "dark", "parchment", "cinematic"]
        assert set(m["supported_languages"]) <= {"en", "ru"}
        assert db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "edition.manifest.upserted"))
        # chapter package: image placements after paragraphs, keyed by block ids shared by EN and RU
        from app.models import ChapterPresentation

        cp = db.get(ChapterPresentation, ch2)
        assert cp.version >= 1 and cp.package["placements"][0]["after_segment_id"]
        assert cp.package["prev_chapter_id"] and cp.package["next_chapter_id"]
        # unchanged rebuild: no new version, no new event
        n_ev = len(db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "edition.manifest.upserted")).all())
        em.build(db, ed, by="t")
        assert ed.edition_version == 1
        assert len(db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "edition.manifest.upserted")).all()) == n_ev
        rd = readiness.edition(db, ed)
        assert rd["components"]["translation_quality"]["value"] > 0 and 0 < rd["coverage"] <= 1
        assert rd["rights"]["status"] == "cleared", rd["rights"]
    # design: edit -> draft again; approve only when readable
    pale = c.put(f"/api/v1/edition/works/{work_id}/design", json={"palette": {"accent": "#FBFAF8"}})
    assert pale.status_code == 200 and pale.json()["status"] == "draft"
    assert pale.json()["design"]["palette"]["on_theme"]["light"]["accent"] != "#FBFAF8"  # readable in every theme
    with session_scope() as db:
        row = design.get(db, nid)
        row.readability = {"ok": False, "checks": []}
    assert c.post(f"/api/v1/edition/works/{work_id}/design/approve").status_code == 400
    good = c.put(f"/api/v1/edition/works/{work_id}/design", json={"palette": {"accent": "#C8A951", "primary": "#2E5E4E"}})
    assert good.json()["readability"]["ok"]
    assert c.post(f"/api/v1/edition/works/{work_id}/design/approve").json()["status"] == "approved"
    # cover: posters/text-heavy refused; a cleared still gets mobile + desktop variants and an LQIP
    with session_scope() as db:
        a1 = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == "a1"))
        a1.storage_key = None
    up = c.post(f"/api/v1/illustration/novels/{nid}/media/upload", files={"file": ("x.png", _png(1600, 900), "image/png")},
                data={"kind": "landscape", "page_url": "https://official.test/g", "holder": "Studio",
                      "rights_status": "cleared"})
    mid = up.json()["id"]
    c.put(f"/api/v1/illustration/media/{mid}/rights", json={"status": "cleared", "allowed_uses": ["web_reading"],
                                                            "attribution": "© Studio"})
    with session_scope() as db:
        analysis.tick(db)
        r = db.get(MediaRef, __import__("uuid").UUID(mid))
        r.analysis = {**(r.analysis or {}), "text_heavy": False}
    cands = c.get(f"/api/v1/edition/works/{work_id}/assets/candidates?role=cover").json()["candidates"]
    assert any(x["media_ref_id"] == mid for x in cands)
    ch = c.post(f"/api/v1/edition/works/{work_id}/assets", json={"role": "cover", "media_ref_id": mid,
                                                                  "alt_en": "Misty valley", "alt_ru": "Туманная долина"})
    assert ch.status_code == 200, ch.text
    v = ch.json()["variants"]
    assert {"mobile_webp", "mobile_avif", "desktop_webp", "desktop_avif", "thumb_webp"} <= set(v) and ch.json()["lqip"].startswith("data:image/webp")
    assert set(ch.json()["crops"]) == {"mobile", "desktop"}
    f = c.get(f"/api/v1/edition/media/{mid}/variants/mobile_webp")
    assert f.status_code == 200 and f.headers["content-type"] == "image/webp"
    with session_scope() as db:
        poster = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == "a6"))
        poster.kind = "poster"
        pid = str(poster.id)
    assert c.post(f"/api/v1/edition/works/{work_id}/assets", json={"role": "banner", "media_ref_id": pid}).status_code == 400
    ap = c.post(f"/api/v1/edition/assets/{ch.json()['id']}/approve")
    assert ap.status_code == 200 and ap.json()["status"] == "approved"
    # quotes: only from approved translations, then to Growth via the event
    sel = c.post(f"/api/v1/edition/chapters/{ch2}/quotes/select")
    assert sel.status_code == 200, sel.text
    qs = sel.json()["quotes"]
    assert len(qs) == 1 and qs[0]["text_ru"] and qs[0]["text_en"] and len(qs[0]["layouts"]) == 4
    assert c.post(f"/api/v1/edition/quotes/{qs[0]['quote_id']}/approve").json()["status"] == "approved"
    with session_scope() as db:
        assert db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "quote.card.upserted"))
    # build again: new version (cover, design, quote), state and readiness move
    b = c.post(f"/api/v1/edition/works/{work_id}/build").json()
    assert b["edition_version"] == 2 and b["rights"] == "cleared"
    det = c.get(f"/api/v1/edition/works/{work_id}").json()
    assert det["manifest"]["cover_assets"][0]["alt_ru"] == "Туманная долина"
    assert det["manifest"]["quote_collection"] and det["design"]["readability_ok"]
    assert det["components"]["art_direction"]["value"] == 1.0
    # reading modes/themes are settings, not regenerated content; music needs the owner's switch
    assert c.put(f"/api/v1/edition/works/{work_id}/reading", json={"default_theme": "parchment"}).json()[
        "default_theme"] == "parchment"
    assert c.put(f"/api/v1/edition/works/{work_id}/reading", json={"default_theme": "neon"}).status_code == 400
    assert c.put(f"/api/v1/edition/works/{work_id}/reading",
                 json={"music": {"enabled": True, "collections": [{"title": "x", "license": "CC-BY"}]}}).status_code == 400
    # rights hard gate: withdrawing the cover's rights blocks the edition whatever the score
    c.put(f"/api/v1/illustration/media/{mid}/rights", json={"status": "denied", "allowed_uses": []})
    b = c.post(f"/api/v1/edition/works/{work_id}/build").json()
    assert b["rights"] == "blocked"
    assert c.put(f"/api/v1/edition/works/{work_id}/state", json={"state": "collector_complete"}).status_code == 400
    with session_scope() as db:
        settings_store.set_value(db, "edition_complete_threshold", 0, by="t")
        ed = db.scalar(select(Edition).where(Edition.novel_id == nid))
        em.build(db, ed, by="t", chapters=False)
        assert ed.state != "collector_complete"  # a high score never compensates for rights
    # internal endpoints for the Website
    assert signed_get(c, f"/internal/v1/editions/{work_id}").json()["edition_version"] >= 3
    pkg = signed_get(c, f"/internal/v1/chapters/{ch2}/presentation").json()
    assert pkg["chapter_id"] == str(ch2) and pkg["version"] >= 1
    col1 = signed_get(c, f"/internal/v1/works/{work_id}/collections?through=1").json()
    col9 = signed_get(c, f"/internal/v1/works/{work_id}/collections?through=99").json()
    assert len(col1["characters"]) < len(col9["characters"])
    assert all(x["spoiler_unlock_chapter"] <= 1 for x in col1["characters"])
    for path in ("settings", "templates", "editions", f"works/{work_id}/chapters", f"works/{work_id}/quotes",
                 f"works/{work_id}/readiness", f"works/{work_id}/collections?through=2", "pilot"):
        assert c.get(f"/api/v1/edition/{path}").status_code == 200, path
    rows = c.get("/api/v1/edition/editions").json()["editions"]
    assert rows[0]["pilot"] and rows[0]["cover"] and rows[0]["rights_status"] == "blocked" and rows[0]["rights_blockers"]


def test_collections_never_spoil(world):  # noqa: F811
    nid = world["nid"]
    from tests.test_story_intelligence import _approve_hidden

    _approve_hidden(nid)
    with session_scope() as db:
        full = collections.for_reader(db, nid, None)
        early = collections.for_reader(db, nid, 1)

    def unlocks(x):
        if isinstance(x, dict):
            yield x.get("spoiler_unlock_chapter")
            for v in x.values():
                yield from unlocks(v)
        elif isinstance(x, list):
            for v in x:
                yield from unlocks(v)

    assert max(u for u in unlocks(full) if u is not None) > 1  # the novel has later reveals
    assert all(u <= 1 for u in unlocks(early) if u is not None)
    met = {c["character_id"] for c in early["characters"]}
    assert all(e["from"] in met and e["to"] in met for e in early["relationships"]["edges"])


def test_bulk_waits_for_owner_and_weights_are_editable(world):  # noqa: F811
    c = world["client"]
    with session_scope() as db:
        assert em.tick(db) == {"built": 0}  # no pilot yet, bulk is off
    r = c.put("/api/v1/edition/settings", json={"edition_readiness_weights": {"translation_quality": 50}})
    assert r.status_code == 200 and r.json()["settings"]["edition_readiness_weights"]["translation_quality"] == 50
    assert c.put("/api/v1/edition/settings", json={"edition_readiness_weights": {"bogus": 1}}).status_code == 400
    c.put("/api/v1/edition/settings", json={"edition_bulk_enabled": True})
    with session_scope() as db:
        assert em.tick(db)["built"] == 1
        ed = db.scalar(select(Edition))
        assert ed.readiness["weights"]["translation_quality"] == 50 and not ed.pilot
    run_jobs()
