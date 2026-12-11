"""AI illustrations for places no allowed still fits. Runs only after allowed stills are exhausted
(Drama Stills First), only in modes that allow AI art, and only within the novel's illustration budget."""
import hashlib
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, ValidationFailed
from app.models import CharacterVisual, ContentCluster, IllustrationProfile, IllustrationSlot, MediaRef
from app.models.base import utcnow
from app.services import settings_store
from app.services.ai import router
from app.services.ai.base import AIRequest
from app.services.illustration import bible, costs, imaging

GEN_MODES = ("stills_first", "ai_illustrated", "premium")


def prompt_for(db: Session, slot: IllustrationSlot, prof: IllustrationProfile) -> str:
    b = prof.style_bible or {}
    sc = slot.scene or {}
    actors = []
    chars = []
    for cid in slot.character_ids or []:
        cv = db.get(CharacterVisual, uuid.UUID(cid))
        if cv is None:
            continue
        if cv.actor and not cv.actor_likeness_permitted:
            actors.append(cv.actor)
        if cv.consistency_prompt:
            chars.append(cv.consistency_prompt)
    parts = [
        f"Illustration for a Chinese novel. Style: {b.get('art_style') or 'painterly book illustration'}.",
        f"Era: {sc.get('era') or b.get('era') or 'unknown'}. Palette: {', '.join(b.get('palette') or []) or 'harmonious'}.",
        f"Lighting: {b.get('lighting') or 'soft'}. Atmosphere: {b.get('atmosphere') or ''}.",
        f"Architecture: {b.get('architecture') or ''}. Costumes: {b.get('costumes') or ''}.",
        f"Scene: {sc.get('visual_zh') or slot.event_zh or ''}",
        f"Place: {sc.get('location') or ''}. Time: {sc.get('time_of_day') or ''}, {sc.get('season') or ''}.",
        f"Mood: {sc.get('emotion') or ''}. Clothing: {', '.join(sc.get('clothing') or [])}.",
        *[f"Character: {c}" for c in chars],
        "Rules: " + "; ".join([*(b.get("generation_rules") or []), *(b.get("negative_rules") or []),
                               bible.ACTOR_RULE, "No text, captions, logos or watermarks."]),
    ]
    return bible.scrub("\n".join(p for p in parts if p.strip()), actors)


def generate(db: Session, slot: IllustrationSlot, *, by: str, force: bool = False) -> dict:
    prof = db.get(IllustrationProfile, slot.novel_id)
    if prof is None or prof.mode not in GEN_MODES:
        raise ValidationFailed("AI illustrations are off in this novel's mode", code="mode_forbids_generation")
    if slot.status not in ("needs_generation",) and not force:
        raise ValidationFailed(f"place is {slot.status}, not waiting for generation", code="not_waiting")
    costs.check(db, slot.novel_id, "image_generation", prof.generation_model_id)
    prompt = prompt_for(db, slot, prof)
    size = settings_store.get(db, "illustration_image_size") or "1536x1024"
    req = AIRequest(task_type="image_generation", messages=[], operation="image", inputs=[prompt], image_size=size,
                    novel_id=slot.novel_id, chapter_id=slot.chapter_id, prompt_version=f"style-v{prof.style_bible_version}")
    slot.status = "generating"
    db.flush()
    try:
        resp = router.complete_with_model(prof.generation_model_id, req, purpose="production") \
            if prof.generation_model_id else router.complete(req)
    except FactoryError as e:
        slot.status, slot.error = "needs_generation", f"{e.code}: {str(e)[:300]}"
        raise
    data = (resp.images or [b""])[0]
    info = imaging.inspect(data)
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == slot.novel_id))
    rights = ({"status": "restricted", "note": "mock placeholder, not an illustration", "allowed_uses": []}
              if resp.is_mock else
              {"status": "cleared", "holder": "Qivara (AI-generated)", "allowed_uses": ["web_reading", "social"],
               "attribution": "AI illustration, Qivara"})
    ref = MediaRef(id=uuid.uuid4(), media_asset_id=f"fx-{uuid.uuid4()}", origin="generated", cluster_id=c.id if c else None,
                   novel_id=slot.novel_id, kind="unknown", caption=(slot.scene or {}).get("visual_zh"),
                   characters=[], width=info["width"], height=info["height"], bytes=info["bytes"],
                   sha256=info["sha256"], phash=info["phash"],
                   source={"adapter": "ai_generation", "discovered_at": utcnow().isoformat()}, rights=rights,
                   watermark=False, lifecycle="matched", quality={"ok": True, "reasons": []}, analysis_version=0,
                   storage_key=imaging.store(data, info["format"] or "png"),
                   generation={"provider": resp.provider_name, "model": resp.model_name, "is_mock": resp.is_mock,
                               "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                               "style_bible_version": prof.style_bible_version, "size": size,
                               "cost": str(Decimal(str(resp.cost))), "for_slot": str(slot.id), "by": by})
    db.add(ref)
    db.flush()
    slot.media_ref_id, slot.match_type, slot.match_score = ref.id, "exact_scene", None
    slot.status, slot.error = "pending_review", None
    return {"media_ref_id": str(ref.id), "cost": resp.cost, "is_mock": resp.is_mock}


def tick(db: Session) -> dict:
    n = int(settings_store.get(db, "illustration_tick_batch") or 10)
    done, errors = 0, []
    for slot in db.scalars(select(IllustrationSlot).where(IllustrationSlot.status == "needs_generation",
                                                          IllustrationSlot.error.is_(None))
                           .order_by(IllustrationSlot.sequence).limit(n)).all():
        prof = db.get(IllustrationProfile, slot.novel_id)
        if prof is None or prof.mode not in GEN_MODES:
            continue
        try:
            costs.check(db, slot.novel_id, "image_generation", prof.generation_model_id)
        except FactoryError:
            continue  # no budget: waits in the AI Generation Queue
        try:
            generate(db, slot, by="scheduler")
            done += 1
        except FactoryError as e:
            errors.append(f"{slot.id}: {e.code}")
    return {"generated": done, "errors": errors[:5]}
