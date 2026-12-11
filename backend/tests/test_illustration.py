"""Illustration Engine (Drama Stills First) on the synthetic fixture novel against a mock Qivara Drama media
library: discovery, de-duplication, quality and rights gates, one-time analysis, planning on the original
text, scene matching (spoiler and contradiction checks), targeted search, AI generation only after stills are
exhausted and within budget, and the Illustration Studio API."""
import io
import json
import uuid
from decimal import Decimal

import httpx
import pytest
from PIL import Image
from sqlalchemy import select

from app.core.db import session_scope
from app.core.errors import ProviderError, ValidationFailed
from app.models import (
    AIModel,
    AIProvider,
    AITaskRoute,
    CharacterVisual,
    DramaAdaptation,
    Entity,
    IllustrationProfile,
    IllustrationSlot,
    MediaRef,
    Novel,
    OutboxEvent,
    SourceChapter,
    VisualSearchRequest,
)
from app.services import outbox, settings_store
from app.services.adaptation import clusters, integration
from app.services.ai import router
from app.services.ai.base import AIRequest
from app.services.ai.providers import register_mock_responder
from app.services.illustration import (
    analysis,
    costs,
    generation,
    imaging,
    matching,
    media,
    placement,
    planner,
    sources,
)
from app.services.illustration import pipeline as ip
from tests.conftest import run_jobs
from tests.test_adaptation import SECRET, TOKEN_OUT, drama_env, ev, signed  # noqa: F401 (fixture)
from tests.test_story_intelligence import _import_and_analyse

CLEARED = {"status": "cleared", "holder": "Studio", "allowed_uses": ["web_reading", "social"], "attribution": "© Studio"}


def asset(mid, caption, kind="dialogue_scene", w=1920, h=1080, sha=None, rights=None, chars=None, **kw):
    return {"media_asset_id": mid, "drama_id": "d-ql", "kind": kind, "caption": caption, "width": w, "height": h,
            "sha256": sha or uuid.uuid4().hex * 2, "phash": kw.pop("phash", None),
            "characters": chars or [], "rights": rights or CLEARED, "watermark": True,
            "source": {"adapter": "douban", "page_url": f"https://p.test/{mid}", "original_url": f"https://i.test/{mid}.jpg",
                       "discovered_at": "2026-12-11T00:00:00Z"}, **kw}


ASSETS = [
    asset("a1", "林墨与苏晚晴在迷雾谷相遇", sha="11" * 32, chars=[{"character_zh": "林墨", "actor": "演员甲"}]),
    asset("a2", "林墨与苏晚晴（重复）", sha="11" * 32),  # same bytes as a1
    asset("a3", "小图", w=300, h=200),  # too small
    asset("a4", "苏晚晴在迷雾谷相遇", rights={"status": "discovered"}),
    asset("a5", "林墨大婚", kind="wedding_scene"),
    asset("a6", "周元在迷雾谷相遇"),
]

ANALYSIS = {
    "林墨与苏晚晴在迷雾谷相遇": {"characters": [{"name_zh": "林墨", "basis": "caption", "confidence": 0.9},
                                       {"name_zh": "苏晚晴", "basis": "caption", "confidence": 0.9}],
                        "location": "迷雾谷", "emotion": "紧张", "actions": ["相遇"],
                        "description_zh": "林墨与苏晚晴在迷雾谷中相遇，雾气弥漫", "kind": "dialogue_scene"},
    "苏晚晴在迷雾谷相遇": {"characters": [{"name_zh": "苏晚晴", "basis": "caption", "confidence": 0.9}],
                    "location": "迷雾谷", "emotion": "紧张", "actions": ["相遇"],
                    "description_zh": "苏晚晴在迷雾谷中相遇林墨", "kind": "dialogue_scene"},
    "林墨大婚": {"characters": [{"name_zh": "林墨", "basis": "caption", "confidence": 0.9}], "location": "喜堂",
             "emotion": "喜悦", "actions": ["拜堂"], "description_zh": "林墨与苏晚晴在迷雾谷拜堂成亲",
             "kind": "wedding_scene", "spoiler_risk": {"level": "high", "note": "wedding"}},
    "周元在迷雾谷相遇": {"characters": [{"name_zh": "周元", "basis": "caption", "confidence": 0.9}],
                  "location": "迷雾谷", "emotion": "紧张", "actions": ["相遇"],
                  "description_zh": "周元与苏晚晴在迷雾谷中相遇", "kind": "dialogue_scene"},
}
CALLS = {"analysis": 0}


def analysis_responder(req):
    CALLS["analysis"] += 1
    meta = json.loads(req.messages[0].content.split("\n", 1)[1])
    assert req.messages[0].images, "the image is sent to the multimodal model"
    a = ANALYSIS.get(meta["caption"], {"location": "unknown", "description_zh": "其他"})
    return json.dumps({"spoiler_risk": {"level": "none"}, **a}, ensure_ascii=False)


def planning_responder(req):
    d = json.loads(req.messages[0].content)
    if d["chapter"] != 2:
        return json.dumps({"chapter_is_key": False, "scenes": []})
    return json.dumps({"chapter_is_key": False, "main_characters": ["林墨", "苏晚晴"], "location": "迷雾谷", "scenes": [
        {"after_block": "b1", "importance": 0.9, "key_event": True, "purpose": "scene", "event_zh": "林墨与苏晚晴在迷雾谷相遇",
         "characters": ["林墨", "苏晚晴"], "location": "迷雾谷", "emotion": "紧张", "actions": ["相遇"],
         "visual_zh": "林墨与苏晚晴在迷雾谷中相遇", "alt_en": "Two disciples meet in a misty valley.",
         "alt_ru": "Двое учеников встречаются в туманной долине."},
        {"after_block": "b2", "importance": 0.8, "key_event": True, "purpose": "scene", "event_zh": "赵峰在大殿训话",
         "characters": ["赵峰"], "location": "宗门大殿", "emotion": "威严", "actions": ["训话"],
         "visual_zh": "赵峰站在大殿上训话", "alt_en": "A deacon addresses the hall.", "alt_ru": "Дьякон обращается к залу."},
        {"after_block": "b4", "importance": 0.2, "key_event": False, "characters": [], "visual_zh": "风景"},
    ]}, ensure_ascii=False)


class MockMedia:
    def __init__(self):
        self.searches, self.events = [], []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        integration.verify({k.lower(): v for k, v in req.headers.items()}, req.method, req.url.raw_path.decode(),
                           req.content, token=TOKEN_OUT, secret=SECRET)
        p = req.url.path
        if p == "/internal/v1/media/search-requests":
            self.searches.append(json.loads(req.content))
            return httpx.Response(202, json={"request_id": self.searches[-1]["request_id"]})
        if p == "/internal/v1/media":
            return httpx.Response(200, json={"items": ASSETS, "next_cursor": None})
        if p.startswith("/internal/v1/media/") and p.endswith("/download-url"):
            return httpx.Response(200, json={"url": f"https://drama.test/signed/{p.split('/')[4]}.jpg",
                                             "expires_at": "2026-12-12T00:00:00Z"})
        if p == "/internal/v1/events":
            self.events.append(json.loads(req.content))
            return httpx.Response(202, json={})
        return httpx.Response(404)


@pytest.fixture
def world(client, drama_env):  # noqa: F811 (pytest fixture imported above)
    mock = MockMedia()
    integration.set_transport(httpx.MockTransport(mock))
    register_mock_responder("image_analysis", analysis_responder)
    register_mock_responder("illustration_planning", planning_responder)
    CALLS["analysis"] = 0
    nid = _import_and_analyse()
    with session_scope() as db:
        n = db.get(Novel, nid)
        d = DramaAdaptation(dedup_key="d-ql", title_zh="青岚剑录", title_en="Qinglan", alt_titles=["青岚"],
                            external_ref="d-ql", match_status="confirmed", relationship="confirmed_adaptation",
                            snapshot={"cast": [{"character_zh": "林墨", "actor": "演员甲"},
                                               {"character_zh": "苏晚晴", "actor": "演员乙"}]},
                            evidence=[], alerts_sent=[], history=[], search_results={}, processing={})
        db.add(d)
        db.flush()
        c, _ = clusters.ensure(db, novel=n, drama=d)
        d.cluster_id = c.id
        out = ip.on_link_confirmed(db, c, d, by="test")
    return {"nid": nid, "mock": mock, "out": out, "client": client}


def test_discovery_dedupe_quality_and_characters(world):
    out, mock = world["out"], world["mock"]
    assert out["discovery"]["status"] == "sent" and out["discovery"]["pulled"]["upserted"] == len(ASSETS)
    q = mock.searches[0]["queries"]
    assert "青岚剑录 剧照" in q and "青岚剑录 官方剧照" in q and "青岚 剧照" in q and "青岚剑录 林墨 剧照" in q
    assert "青岚剑录 演员甲 剧照" in q and "青岚剑录 名场面" in q
    with session_scope() as db:
        refs = {r.media_asset_id: r for r in db.scalars(select(MediaRef)).all()}
        assert refs["a2"].duplicate_of_id == refs["a1"].id and refs["a2"].lifecycle == "rejected"
        assert refs["a3"].quality["reasons"] == ["low_resolution"]
        assert refs["a1"].novel_id == world["nid"] and refs["a1"].watermark is True  # watermark kept as metadata
        assert media.rights_ok(refs["a4"]) == (False, "rights_discovered")  # discovery is not permission
        prof = db.get(IllustrationProfile, world["nid"])
        assert prof.mode == "stills_first" and prof.frequency == "key_events" and prof.budget_usd == 0
        lm = db.scalar(select(Entity).where(Entity.novel_id == world["nid"], Entity.name_zh == "林墨"))
        cv = db.get(CharacterVisual, lm.id)
        assert cv.drama_character_zh == "林墨" and cv.actor == "演员甲" and not cv.actor_likeness_permitted
        # a second confirmation inside the cache window reuses the request
        d = db.scalar(select(DramaAdaptation))
        c = clusters.find(db, novel_id=world["nid"])
        from app.services.illustration import discovery

        assert discovery.start(db, c, d, by="t")["reused"] is True
    with session_scope() as db:
        srcs = {s["key"]: s for s in sources.all_sources(db)}
    assert srcs["bing_images"]["availability"] == "no_public_api" and not srcs["bing_images"]["usable"]
    assert srcs["drama_library"]["usable"]


def test_analysis_runs_once_and_is_shared_with_drama(world):
    with session_scope() as db:
        r = analysis.tick(db)
    assert r["analysed"] == 4, r  # a1, a4, a5, a6 (duplicate and low-res skipped)
    n_calls = CALLS["analysis"]
    with session_scope() as db:
        assert analysis.tick(db)["analysed"] == 0  # once per image
        a1 = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == "a1"))
        assert a1.analysis["location"] == "迷雾谷" and a1.lifecycle == "analyzed" and a1.embedding is not None
        outbox.dispatch_pending(db)
    assert CALLS["analysis"] == n_calls
    sent = [e for e in world["mock"].events if e["event_type"] == "media.asset.analyzed"]
    assert {e["payload"]["media_asset_id"] for e in sent} == {"a1", "a4", "a5", "a6"}
    # Drama sends an asset that already carries Factory's analysis: reused, not analysed again
    a7 = asset("a7", "x", analysis={**ANALYSIS["苏晚晴在迷雾谷相遇"], "analysis_version": 1})
    assert signed(world["client"], ev("media.asset.upserted", a7)).status_code == 202
    run_jobs()
    with session_scope() as db:
        r7 = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == "a7"))
        assert r7.analysis_source == "drama" and r7.lifecycle == "analyzed"
        assert analysis.tick(db)["analysed"] == 0


def _plan_and_match(world):
    with session_scope() as db:
        analysis.tick(db)
        r = planner.tick(db)
        assert r["planned"] >= 2, r
    with session_scope() as db:
        ch2 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == world["nid"], SourceChapter.sequence == 2))
        slots = db.scalars(select(IllustrationSlot).where(IllustrationSlot.chapter_id == ch2.id)
                           .order_by(IllustrationSlot.importance.desc())).all()
        assert len(slots) == 2  # key events only; the weak landscape is not illustrated
        for s in slots:
            matching.match_slot(db, s)
        return ch2.id, [s.id for s in slots]


def test_planning_matching_spoilers_and_rights(world):
    ch2, (s1, s2) = _plan_and_match(world)
    with session_scope() as db:
        a = {r.media_asset_id: r for r in db.scalars(select(MediaRef)).all()}
        slot = db.get(IllustrationSlot, s1)
        assert slot.spoiler_unlock_chapter == 2 and slot.alt_ru and len(slot.character_ids) == 2
        assert slot.media_ref_id == a["a1"].id and slot.match_type == "exact_scene", slot.candidates
        assert slot.status == "pending_review"
        a6 = matching.score(db, slot, a["a6"])
        assert "shows_character_not_met_yet" in a6["excluded"] and a6["match_type"] is None  # 周元 appears in ch. 5
        a5 = matching.score(db, slot, a["a5"])
        assert "contradicts_text:wedding_not_in_scene" in a5["excluded"]
        a4 = next(c for c in slot.candidates if c["media_ref_id"] == str(a["a4"].id))
        assert a4["rights_ok"] is False  # listed, but never chosen
        placement.approve(db, slot, "editor")
        assert a["a1"].lifecycle == "approved"
        ev_ = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "chapter.illustrations.updated")).all()[-1]
        pl = ev_.payload["placements"]
        assert pl[0]["media_asset_id"] == "a1" and pl[0]["after_segment_id"] == slot.after_block_id
        assert pl[0]["attribution"] == "© Studio" and pl[0]["spoiler_unlock_chapter"] == 2
        # the second place: nothing fits -> one targeted search at Drama
        s = db.get(IllustrationSlot, s2)
        assert s.status == "searching" and s.targeted_search_id
        rid = str(s.targeted_search_id)
    assert any("赵峰" not in q and q.startswith("青岚剑录") for q in world["mock"].searches[-1]["queries"])
    # Drama withdraws the rights of a1 -> the image leaves the chapter, the place is matched again
    assert signed(world["client"], ev("media.asset.rights_changed",
                                      {"media_asset_id": "a1", "rights": {"status": "denied"}})).status_code == 202
    # Drama finished the targeted search without new images -> AI generation is next (stills_first)
    assert signed(world["client"], ev("media.search.completed", {"request_id": rid, "found": 0, "new_assets": 0})
                  ).status_code == 202
    run_jobs()
    with session_scope() as db:
        assert db.get(IllustrationSlot, s1).status == "planned" and db.get(IllustrationSlot, s1).media_ref_id is None
        assert db.get(IllustrationSlot, s2).status == "needs_generation"
        assert db.get(VisualSearchRequest, uuid.UUID(rid)).status == "completed"
        last = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "chapter.illustrations.updated")
                          .order_by(OutboxEvent.created_at)).all()[-1]
        assert last.payload["placements"] == []


def test_generation_after_stills_budget_and_mock_label(world):
    _, (_, s2) = _plan_and_match(world)
    with session_scope() as db:
        s = db.get(IllustrationSlot, s2)
        s.status = "needs_generation"
        prof = db.get(IllustrationProfile, world["nid"])
        prof.style_bible = {"art_style": "ink wash", "negative_rules": []}
        # a paid image model: no budget -> refused before any call
        p = AIProvider(name="img", kind="openai_compatible", base_url="https://img.test/v1", enabled=True)
        db.add(p)
        db.flush()
        m = AIModel(provider_id=p.id, model_name="img-1", display_name="img", input_price_per_mtok=0,
                    output_price_per_mtok=0, price_rules={"per_image": 0.04})
        db.add(m)
        db.flush()
        prof.generation_model_id = m.id
        with pytest.raises(costs.IllustrationBudgetExceeded):
            generation.generate(db, s, by="t")
        prof.budget_usd = Decimal("1.00")
        costs.check(db, world["nid"], "image_generation", m.id)  # budget left -> allowed
        prof.generation_model_id = None  # back to the mock route for the run
        prompt = generation.prompt_for(db, s, prof)
        assert "演员甲" not in prompt and "real actor" in prompt and "ink wash" in prompt
        r = generation.generate(db, s, by="t")
        assert r["is_mock"] is True
        ref = db.get(MediaRef, uuid.UUID(r["media_ref_id"]))
        assert ref.origin == "generated" and ref.rights["status"] == "restricted"  # a mock placeholder never ships
        assert imaging.path_of(ref.storage_key).exists() and s.status == "pending_review"
        with pytest.raises(ValidationFailed):
            placement.approve(db, s, "editor")
    # stills_only: no AI art at all
    with session_scope() as db:
        prof = db.get(IllustrationProfile, world["nid"])
        prof.mode = "stills_only"
        s = db.get(IllustrationSlot, s2)
        s.status = "needs_generation"
        with pytest.raises(ValidationFailed):
            generation.generate(db, s, by="t")


def test_router_embed_image_and_price_gate(seeded):
    r = router.complete(AIRequest(task_type="embedding", messages=[], operation="embed", inputs=["迷雾谷", "大殿"]))
    assert len(r.embeddings) == 2 and r.is_mock
    img = router.complete(AIRequest(task_type="image_generation", messages=[], operation="image", inputs=["a"],
                                    image_size="64x32"))
    assert imaging.inspect(img.images[0])["width"] == 64
    with session_scope() as db:
        p = AIProvider(name="img", kind="openai_compatible", base_url="https://img.test/v1", enabled=True)
        db.add(p)
        db.flush()
        m = AIModel(provider_id=p.id, model_name="img-1", display_name="img", input_price_per_mtok=0,
                    output_price_per_mtok=0, price_rules={})
        db.add(m)
        db.flush()
        db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == "image_generation")).primary_model_id = m.id
    with pytest.raises(ProviderError) as e:
        router.complete(AIRequest(task_type="image_generation", messages=[], operation="image", inputs=["a"]))
    assert "live calls disabled" in str(e.value) or "per-image price" in str(e.value)
    assert router._image_cost({"per_image": 0.04, "per_image_by_size": {"1536x1024": 0.06}}, 2, "1536x1024") == Decimal("0.12")


def test_placement_never_inside_dialogue():
    blocks = [{"block_id": "x1", "text": "他走进山谷。"}, {"block_id": "x2", "text": "“你是谁？”"},
              {"block_id": "x3", "text": "「我是苏晚晴。」"}, {"block_id": "x4", "text": "雾散了。"}]
    assert planner.place_after(blocks, 0) == 2  # after the exchange, not between its lines
    assert planner.place_after(blocks, 3) == 3
    a = Image.new("RGB", (800, 600), (10, 120, 200))
    b = a.copy()
    b.putpixel((5, 5), (0, 0, 0))
    assert imaging.hamming(imaging.phash(a), imaging.phash(b)) <= 2


def _png(w=900, h=600):
    img = Image.linear_gradient("L").resize((w, h)).convert("RGB")  # a real picture: varied tones, no blank page
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_studio_api(world):
    c, nid = world["client"], world["nid"]
    assert c.get("/api/v1/illustration/overview").json()["items"][0]["mode"] == "stills_first"
    det = c.get(f"/api/v1/illustration/novels/{nid}").json()
    assert det["estimate"]["parts"]["planning"]["per_chapter"] is not None and "generation" in det["estimate"]["parts"]
    assert det["costs"]["images_found"] >= 5
    srcs = c.get("/api/v1/illustration/sources").json()["items"]
    assert [s["key"] for s in srcs][0] == "drama_library"
    r = c.put(f"/api/v1/illustration/novels/{nid}/profile", json={"mode": "premium", "budget_usd": 2.5})
    assert r.status_code == 200 and r.json()["budget_usd"] == 2.5
    # manual upload with provenance -> interim asset offered to Drama; the same file twice is one asset
    up = c.post(f"/api/v1/illustration/novels/{nid}/media/upload", files={"file": ("x.png", _png(), "image/png")},
                data={"kind": "landscape", "page_url": "https://official.test/gallery", "holder": "Studio",
                      "rights_status": "cleared"})
    assert up.status_code == 200, up.text
    up2 = c.post(f"/api/v1/illustration/novels/{nid}/media/upload", files={"file": ("y.png", _png(), "image/png")})
    assert up2.json()["id"] == up.json()["id"]
    assert up.json()["origin"] == "interim" and up.json()["preview"].endswith("/file")
    assert c.get(up.json()["preview"]).status_code == 200
    with session_scope() as db:
        assert db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "media.asset.contributed"))
    # rights recorded by an admin
    r = c.put(f"/api/v1/illustration/media/{up.json()['id']}/rights",
              json={"status": "cleared", "allowed_uses": ["web_reading"], "attribution": "© Studio"})
    assert r.json()["rights_ok"] is True
    # spoiler-safe character card
    with session_scope() as db:
        swq = db.scalar(select(Entity).where(Entity.novel_id == nid, Entity.name_zh == "苏晚晴"))
    assert c.get(f"/api/v1/illustration/novels/{nid}/characters/{swq.id}/card?through=1").status_code == 404
    card = c.get(f"/api/v1/illustration/novels/{nid}/characters/{swq.id}/card?through=2").json()
    assert card["first_appearance_chapter"] == 2 and card["drama_character_zh"] == "苏晚晴"
    chars = c.get(f"/api/v1/illustration/novels/{nid}/characters").json()["items"]
    assert any(x["actor"] == "演员乙" for x in chars)
    for path in ("costs", "rights", "failed", "searches", "slots?status=needs_generation", "settings",
                 f"novels/{nid}/chapters", f"novels/{nid}/locations", "media?lifecycle=rejected"):
        assert c.get(f"/api/v1/illustration/{path}").status_code == 200, path
    assert c.post("/api/v1/illustration/tick").status_code == 200
    with session_scope() as db:
        ch2 = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 2))
        sid = db.scalars(select(IllustrationSlot).where(IllustrationSlot.chapter_id == ch2.id)).first().id
    view = c.get(f"/api/v1/illustration/chapters/{ch2.id}").json()
    assert view["slots"] and "candidates" in view["slots"][0]
    r = c.post(f"/api/v1/illustration/slots/{sid}/replace", json={"media_ref_id": up.json()["id"]})
    assert r.status_code == 200 and r.json()["manual"] is True
    ap = c.post(f"/api/v1/illustration/slots/{sid}/approve")
    assert ap.status_code == 200, ap.text
    r = c.post(f"/api/v1/illustration/slots/{sid}/reject", json={"reason": "wrong mood"})
    assert r.status_code == 200
    assert c.get("/api/v1/illustration/slots?status=rejected").json()["items"]
    with session_scope() as db:
        assert settings_store.get(db, "illustration_auto_approve") is False
