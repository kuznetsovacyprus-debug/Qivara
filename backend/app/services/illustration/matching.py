"""Scene <-> image matching (Illustration Match Score, 0-1).

An image is not used just because the right actors are in it: the event, place and mood must fit too. An
approximate frame is offered only as an "atmospheric" illustration, never as the picture of the exact event.
Images that reveal later plot, show characters the reader has not met yet, or contradict the text are
excluded.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.models import CharacterVisual, Entity, IllustrationProfile, IllustrationSlot, MediaRef
from app.services import settings_store
from app.services.illustration import analysis, media

EVENT_KINDS = {  # kinds that depict a specific event; the text must contain that event
    "wedding_scene": ("婚", "嫁", "娶", "拜堂", "喜堂", "成亲", "大礼"),
    "action_scene": ("打", "战", "杀", "剑", "刀", "斗", "厮", "交手", "出手", "伤"),
    "romantic_scene": ("吻", "抱", "情", "心悦", "相拥", "牵手", "爱"),
}
UNKNOWN = {"", "unknown", None}


def _bigrams(s: str) -> set:
    s = re.sub(r"[\s\W_]+", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


def sim(a, b) -> float | None:
    """Character-bigram overlap of two short texts (Chinese or other); None when either side is unknown."""
    a = " ".join(a) if isinstance(a, list) else a
    b = " ".join(b) if isinstance(b, list) else b
    if a in UNKNOWN or b in UNKNOWN:
        return None
    x, y = _bigrams(str(a)), _bigrams(str(b))
    if not x or not y:
        return None
    return len(x & y) / min(len(x), len(y))


def _asset_entities(db: Session, ref: MediaRef, novel_id, sequence: int) -> tuple[set, set]:
    """Novel characters shown in the image: (entity ids, plain names), via drama character -> novel character.
    A name shared by two characters resolves to the one the reader has met by `sequence` (else the earliest)."""
    names = {c.get("name_zh") for c in (ref.analysis or {}).get("characters") or [] if c.get("confidence", 0) >= 0.5}
    names |= {c.get("character_zh") for c in ref.characters or [] if c.get("character_zh")}
    names.discard(None)
    ids = set()
    for cv in db.scalars(select(CharacterVisual).where(CharacterVisual.novel_id == novel_id)).all():
        if cv.drama_character_zh and cv.drama_character_zh in names:
            ids.add(str(cv.entity_id))
    by_name: dict = {}
    for e in db.scalars(select(Entity).where(Entity.novel_id == novel_id, Entity.name_zh.in_(list(names)),
                                             Entity.status.in_(("active", "candidate")))
                        .order_by(Entity.first_sequence)).all() if names else []:
        by_name.setdefault(e.name_zh, []).append(e)
    for es in by_name.values():
        met = [e for e in es if e.first_sequence <= sequence]
        ids.add(str((met or es)[0].id))
    # a drama mapping that points at a later namesake is resolved the same way
    return ids, names


def score(db: Session, slot: IllustrationSlot, ref: MediaRef, *, slot_vec=None) -> dict:
    a = ref.analysis or {}
    sc = slot.scene or {}
    w = dict(settings_store.get(db, "illustration_match_weights") or {})
    th = settings_store.get(db, "illustration_match_thresholds") or {"exact_scene": 0.75, "atmospheric": 0.5}
    reasons: list[str] = []
    # --- hard exclusions
    sp = (a.get("spoiler_risk") or {}).get("level")
    ids, names = _asset_entities(db, ref, slot.novel_id, slot.sequence)
    later = [str(e.id) for e in db.scalars(select(Entity).where(Entity.id.in_(list(ids)))).all()
             if e.first_sequence > slot.sequence] if ids else []
    if later:
        reasons.append("shows_character_not_met_yet")
    text = " ".join(x for x in [slot.event_zh or "", sc.get("visual_zh") or "", " ".join(sc.get("actions") or [])])
    kind = ref.kind if ref.kind in EVENT_KINDS else (a.get("kind") if a.get("kind") in EVENT_KINDS else None)
    if kind == "wedding_scene" and not any(k in text for k in EVENT_KINDS[kind]):
        reasons.append("contradicts_text:wedding_not_in_scene")
    # --- components (None = unknown, its weight is redistributed)
    want = set(slot.character_ids or [])
    want_names = set(sc.get("characters") or [])
    if want:
        overlap = len(want & ids) / len(want)
        extra = len(ids - want) / max(1, len(ids))
        comp_chars = overlap * (1 - 0.5 * extra)
    elif want_names:
        overlap = len(want_names & names) / len(want_names)
        extra = len(names - want_names) / max(1, len(names))
        comp_chars = overlap * (1 - 0.5 * extra)
    else:
        comp_chars = 1.0 if not names else 0.5  # a place/mood picture: people in it are neither good nor bad
    comps = {
        "characters": comp_chars,
        "location": sim(sc.get("location"), a.get("location")),
        "event": sim(text, (a.get("description_zh") or "") + " " + " ".join(a.get("actions") or [])),
        "emotion": sim(sc.get("emotion"), a.get("emotion")),
        "costume_era": sim((sc.get("clothing") or []) + [sc.get("era") or ""], (a.get("clothing") or []) + [a.get("era") or ""]),
        "time": _time(sc, a),
        "quality": min(1.0, (min(ref.width or 0, ref.height or 0) or 720) / 1080),
        "semantic": analysis.cosine(slot_vec, ref.embedding) if slot_vec is not None and ref.embedding is not None else None,
    }
    if kind in ("action_scene", "romantic_scene") and not any(k in text for k in EVENT_KINDS[kind]):
        comps["event"] = min(comps["event"] or 0.0, 0.2)
    known = {k: v for k, v in comps.items() if v is not None and w.get(k)}
    tw = sum(w[k] for k in known) or 1.0
    total = sum(w[k] * v for k, v in known.items()) / tw
    # "not only because the actors are in it": something besides the people must fit
    non_people = max([comps[k] or 0 for k in ("location", "event", "emotion", "semantic")])
    if sp == "high" and not (slot.key_event and (comps["event"] or 0) >= 0.5):
        reasons.append("spoiler_risk_high")
    match_type = None
    if not reasons and non_people >= 0.25:
        if total >= th.get("exact_scene", 0.75) and comp_chars >= 0.8 and (comps["event"] or 0) >= 0.4:
            match_type = "exact_scene"
        elif total >= th.get("atmospheric", 0.5):
            match_type = "atmospheric"
    ok, why = media.rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")
    return {"media_ref_id": str(ref.id), "score": round(total, 4), "match_type": match_type,
            "components": {k: (round(v, 3) if v is not None else None) for k, v in comps.items()},
            "excluded": reasons, "rights_ok": ok, "rights_reason": why, "origin": ref.origin, "kind": ref.kind}


def _time(sc: dict, a: dict) -> float | None:
    vals = []
    for k in ("time_of_day", "season"):
        x, y = sc.get(k), a.get(k)
        if x not in UNKNOWN and y not in UNKNOWN:
            vals.append(1.0 if x == y else 0.0)
    return sum(vals) / len(vals) if vals else None


def pool(db: Session, slot: IllustrationSlot) -> list[MediaRef]:
    from app.models import ContentCluster

    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == slot.novel_id))
    q = select(MediaRef).where(MediaRef.lifecycle.in_(("analyzed", "matched", "approved", "published")),
                               MediaRef.duplicate_of_id.is_(None), MediaRef.analysis.isnot(None))
    q = q.where((MediaRef.novel_id == slot.novel_id) | (MediaRef.cluster_id == c.id)) if c else \
        q.where(MediaRef.novel_id == slot.novel_id)
    return [r for r in db.scalars(q).all() if (r.quality or {}).get("ok", True)]


def _slot_vector(db: Session, slot: IllustrationSlot, refs: list[MediaRef]):
    if not any(r.embedding is not None for r in refs):
        return None
    sc = dict(slot.scene or {})
    if sc.get("embedding") is not None:
        return sc["embedding"]
    from app.services.illustration import costs

    try:
        costs.check(db, slot.novel_id, "embedding")
    except FactoryError:
        return None
    text = " | ".join(x for x in [slot.event_zh, sc.get("visual_zh"), sc.get("location"), sc.get("emotion")] if x)
    vecs, _ = analysis.embed(db, [text], novel_id=slot.novel_id)
    if vecs:
        sc["embedding"] = vecs[0]
        slot.scene = sc
        return vecs[0]
    return None


def match_slot(db: Session, slot: IllustrationSlot, *, by: str = "matcher") -> dict:
    """Score the adaptation's analysed images for one place; choose the best allowed one or decide what next."""
    if slot.status in ("approved", "published") or slot.manual:
        return {"skipped": slot.status}
    prof = db.get(IllustrationProfile, slot.novel_id)
    mode = prof.mode if prof else "text_only"
    if mode == "text_only":
        slot.status = "skipped"
        return {"status": "skipped", "reason": "text_only"}
    excluded = set((slot.match_breakdown or {}).get("rejected_media") or [])
    refs = [] if mode == "ai_illustrated" else [r for r in pool(db, slot) if str(r.id) not in excluded]
    vec = _slot_vector(db, slot, refs)
    scored = sorted((score(db, slot, r, slot_vec=vec) for r in refs), key=lambda s: -s["score"])
    slot.candidates = [s for s in scored if s["match_type"]][:8]
    best = next((s for s in slot.candidates if s["rights_ok"]), None)
    blocked = next((s for s in slot.candidates if not s["rights_ok"]), None)
    slot.match_breakdown = {**(slot.match_breakdown or {}), "evaluated": len(scored),
                            "best_blocked_by_rights": blocked}
    if best:
        old = slot.media_ref_id
        slot.media_ref_id = best["media_ref_id"]
        slot.match_type, slot.match_score = best["match_type"], best["score"]
        slot.status = "pending_review"
        ref = db.get(MediaRef, best["media_ref_id"])
        if ref.lifecycle == "analyzed":
            ref.lifecycle = "matched"
        if settings_store.get(db, "illustration_auto_approve"):
            from app.services.illustration import placement

            placement.approve(db, slot, "auto-approve")
        return {"status": slot.status, "media_ref_id": best["media_ref_id"], "score": best["score"],
                "match_type": best["match_type"], "replaced": str(old) if old else None}
    slot.media_ref_id, slot.match_type, slot.match_score = None, None, None
    if mode != "ai_illustrated" and slot.targeted_search_id is None:
        from app.services.illustration import discovery

        r = discovery.targeted(db, slot, by=by)
        if r is not None and r.status == "sent":
            slot.status = "searching"
            return {"status": "searching", "request_id": str(r.id)}
    if mode in ("stills_first", "ai_illustrated", "premium"):
        slot.status = "needs_generation"
    else:  # stills_only: no AI art; the chapter is published without this image
        slot.status = "skipped"
        slot.error = "no suitable allowed still"
    return {"status": slot.status}


def tick(db: Session) -> dict:
    n = int(settings_store.get(db, "illustration_tick_batch") or 10)
    done = 0
    for slot in db.scalars(select(IllustrationSlot).where(IllustrationSlot.status == "planned")
                           .order_by(IllustrationSlot.sequence).limit(n)).all():
        with db.begin_nested():
            match_slot(db, slot)
        done += 1
    return {"matched": done}


