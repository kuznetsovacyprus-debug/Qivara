"""Review and publication of chosen images, and the chapter's placement list for the Website.

Approval needs cleared rights for the intended use: a high match score never replaces a permission."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import IllustrationSlot, MediaRef, SourceChapter
from app.models.base import utcnow
from app.services import audit, outbox, settings_store
from app.services.illustration import media


def approve(db: Session, slot: IllustrationSlot, by: str) -> IllustrationSlot:
    if slot.media_ref_id is None:
        raise ValidationFailed("no image chosen for this place", code="no_image")
    ref = db.get(MediaRef, slot.media_ref_id)
    ok, why = media.rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")
    if not ok:
        raise ValidationFailed(f"image cannot be approved: {why}", code="rights_not_cleared")
    if (ref.analysis or {}).get("spoiler_risk", {}).get("level") == "high" and slot.match_type != "exact_scene":
        raise ValidationFailed("image has a high spoiler risk for this place", code="spoiler")
    slot.status, slot.reviewed_by, slot.reviewed_at, slot.error = "approved", by, utcnow(), None
    if ref.lifecycle in ("discovered", "analyzed", "matched"):
        ref.lifecycle = "approved"
    audit.record(db, audit.Actor.system(by), "illustration.approved", "illustration_slot", str(slot.id),
                 {"media_ref_id": str(ref.id), "match_type": slot.match_type, "score": slot.match_score})
    emit_chapter(db, slot.chapter_id, reason="approved")
    return slot


def reject(db: Session, slot: IllustrationSlot, by: str, reason: str | None, *, rematch: bool = True) -> dict:
    """Reject the chosen image for this place; it is never offered here again. Then look for another one."""
    if slot.media_ref_id is None:
        raise ValidationFailed("no image chosen for this place", code="no_image")
    was_public = slot.status in ("approved", "published")
    mb = dict(slot.match_breakdown or {})
    mb["rejected_media"] = sorted(set(mb.get("rejected_media") or []) | {str(slot.media_ref_id)})
    mb["rejections"] = (mb.get("rejections") or []) + [{"media_ref_id": str(slot.media_ref_id), "by": by,
                                                        "reason": reason, "at": utcnow().isoformat()}]
    slot.match_breakdown = mb
    slot.media_ref_id, slot.match_type, slot.match_score = None, None, None
    slot.status, slot.reject_reason, slot.reviewed_by, slot.reviewed_at = "rejected", reason, by, utcnow()
    slot.manual = False
    audit.record(db, audit.Actor.system(by), "illustration.rejected", "illustration_slot", str(slot.id),
                 {"reason": reason})
    if was_public:
        emit_chapter(db, slot.chapter_id, reason="rejected")
    out = {"status": slot.status}
    if rematch:
        from app.services.illustration import matching

        slot.status = "planned"
        slot.targeted_search_id = None
        out = matching.match_slot(db, slot, by=by)
    return out


def replace(db: Session, slot: IllustrationSlot, media_ref_id, by: str, match_type: str = "atmospheric") -> IllustrationSlot:
    """Editor picks the image by hand (still subject to the rights gate on approval)."""
    if match_type not in ("exact_scene", "atmospheric"):
        raise ValidationFailed("match_type must be exact_scene or atmospheric", code="invalid")
    ref = db.get(MediaRef, uuid.UUID(str(media_ref_id)))
    if ref is None or ref.lifecycle == "rejected":
        raise ValidationFailed("unknown or rejected image", code="unknown_media")
    was_public = slot.status in ("approved", "published")
    slot.media_ref_id, slot.match_type, slot.match_score, slot.manual = ref.id, match_type, None, True
    slot.status = "pending_review"
    audit.record(db, audit.Actor.system(by), "illustration.replaced", "illustration_slot", str(slot.id),
                 {"media_ref_id": str(ref.id), "match_type": match_type})
    if was_public:
        emit_chapter(db, slot.chapter_id, reason="replaced")
    return slot


def chapter_placements(db: Session, chapter_id) -> list[dict]:
    out = []
    for s in db.scalars(select(IllustrationSlot).where(IllustrationSlot.chapter_id == chapter_id,
                                                       IllustrationSlot.status.in_(("approved", "published")))
                        .order_by(IllustrationSlot.created_at)).all():
        ref = db.get(MediaRef, s.media_ref_id) if s.media_ref_id else None
        if ref is None:
            continue
        out.append({"scene_id": s.scene_id, "after_segment_id": s.after_block_id, "media_asset_id": ref.media_asset_id,
                    "origin": ref.origin, "match_type": s.match_type, "alt_en": s.alt_en, "alt_ru": s.alt_ru,
                    "spoiler_unlock_chapter": s.spoiler_unlock_chapter,
                    "attribution": (ref.rights or {}).get("attribution"), "watermark": ref.watermark})
    return out


def emit_chapter(db: Session, chapter_id, reason: str) -> None:
    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        return
    db.flush()
    outbox.emit(db, "chapter.illustrations.updated", "source_chapter", ch.id,
                {"novel_id": str(ch.novel_id), "chapter_id": str(ch.id), "sequence": ch.sequence, "reason": reason,
                 "placements": chapter_placements(db, ch.id)})


def mark_published(db: Session, novel_id, through_sequence: int) -> int:
    n = 0
    for s in db.scalars(select(IllustrationSlot).where(IllustrationSlot.novel_id == novel_id,
                                                       IllustrationSlot.status == "approved",
                                                       IllustrationSlot.sequence <= through_sequence)).all():
        s.status = "published"
        ref = db.get(MediaRef, s.media_ref_id)
        if ref is not None:
            ref.lifecycle = "published"
        n += 1
    return n
