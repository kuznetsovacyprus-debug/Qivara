"""Edition assets: cover (vertical) and banners (horizontal) without burned-in text, crops for mobile and
desktop, and optimised variants (WebP, AVIF, sizes, tiny placeholder) for the images Factory stores.
Drama's stills get their variants from Drama's library (QIVARA_INTEGRATION_API §10)."""
import base64
import io
import uuid

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import Edition, EditionAsset, MediaRef
from app.services import audit, settings_store
from app.services.illustration import imaging, media

RATIOS = {"cover": {"desktop": (2, 3), "mobile": (2, 3)}, "banner": {"desktop": (21, 9), "mobile": (16, 9)},
          "chapter_banner": {"desktop": (21, 9), "mobile": (16, 9)}}
SIZES = {"thumb": 320, "mobile": 828, "desktop": 1600}
COVER_KINDS = ("landscape", "location", "palace_scene", "romantic_scene", "character_pair", "character_portrait",
               "emotional_scene", "costume", "unknown")  # posters and promo art carry text: never a cover


def crop_box(w: int, h: int, ratio: tuple[int, int]) -> list[int]:
    """Largest centred box of the ratio (x, y, w, h)."""
    rw, rh = ratio
    if w * rh > h * rw:
        cw = h * rw // rh
        return [(w - cw) // 2, 0, cw, h]
    ch = w * rh // rw
    return [0, (h - ch) // 2, w, ch]


def make_variants(db: Session, ref: MediaRef) -> dict:
    if not ref.storage_key:
        return {}
    data = imaging.path_of(ref.storage_key).read_bytes()
    img = Image.open(io.BytesIO(data)).convert("RGB")
    out = {}
    for name, side in SIZES.items():
        im = img.copy()
        im.thumbnail((side, side * 4))
        for fmt in ("webp", "avif"):
            buf = io.BytesIO()
            try:
                im.save(buf, fmt.upper(), quality=80)
            except (OSError, KeyError, ValueError):
                continue  # format not available in this Pillow build: skip, never fake
            out[f"{name}_{fmt}"] = {"key": imaging.store(buf.getvalue(), fmt), "width": im.width, "height": im.height,
                                    "bytes": buf.tell()}
    tiny = img.copy()
    tiny.thumbnail((16, 16))
    buf = io.BytesIO()
    tiny.save(buf, "WEBP", quality=40)
    ref.variants, ref.lqip = out, "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()
    return out


def candidates(db: Session, ed: Edition, role: str) -> list[dict]:
    """Allowed, analysed, text-free images of this work, best first (stills before generated art)."""
    refs = db.scalars(select(MediaRef).where(MediaRef.cluster_id == ed.cluster_id, MediaRef.lifecycle != "rejected",
                                             MediaRef.duplicate_of_id.is_(None))).all()
    use = settings_store.get(db, "illustration_use") or "web_reading"
    out = []
    for r in refs:
        a = r.analysis or {}
        if r.kind not in COVER_KINDS or a.get("text_heavy") or not media.rights_ok(r, use)[0]:
            continue
        if (a.get("spoiler_risk") or {}).get("level") == "high":
            continue  # a cover is seen before chapter 1
        w, h = r.width or 0, r.height or 0
        want = RATIOS[role]["desktop"]
        fit = min(w / want[0], h / want[1]) * min(want) if w and h else 0
        out.append({"media_ref_id": str(r.id), "origin": r.origin, "kind": r.kind,
                    "score": round((1.0 if r.origin != "generated" else 0.8) * min(1.0, fit / 1200), 3)})
    return sorted(out, key=lambda x: -x["score"])


def choose(db: Session, ed: Edition, role: str, media_ref_id, by: str, chapter_id=None, alt_en=None,
           alt_ru=None) -> EditionAsset:
    if role not in RATIOS:
        raise ValidationFailed("unknown role", code="invalid")
    ref = db.get(MediaRef, uuid.UUID(str(media_ref_id)))
    if ref is None or ref.cluster_id != ed.cluster_id:
        raise ValidationFailed("image does not belong to this work", code="unknown_media")
    if (ref.analysis or {}).get("text_heavy") or ref.kind in ("poster", "promotional"):
        raise ValidationFailed("covers and banners must not carry burned-in text", code="text_in_image")
    for old in db.scalars(select(EditionAsset).where(EditionAsset.edition_id == ed.id, EditionAsset.role == role,
                                                     EditionAsset.chapter_id == chapter_id,
                                                     EditionAsset.status != "rejected")).all():
        old.status = "rejected"
    w, h = ref.width or 0, ref.height or 0
    crops = {k: crop_box(w, h, r) for k, r in RATIOS[role].items()} if w and h else {}
    a = EditionAsset(id=uuid.uuid4(), edition_id=ed.id, role=role, chapter_id=chapter_id, media_ref_id=ref.id,
                     crops=crops, status="proposed", alt_en=alt_en, alt_ru=alt_ru)
    db.add(a)
    if ref.storage_key and not ref.variants:
        make_variants(db, ref)
    audit.record(db, audit.Actor.system(by), "edition.asset_chosen", "edition", str(ed.id), {"role": role})
    return a


def approve(db: Session, a: EditionAsset, by: str) -> EditionAsset:
    ref = db.get(MediaRef, a.media_ref_id)
    ok, why = media.rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")
    if not ok:
        raise ValidationFailed(f"image cannot be approved: {why}", code="rights_not_cleared")
    a.status, a.approved_by = "approved", by
    return a


def public(db: Session, a: EditionAsset) -> dict:
    ref = db.get(MediaRef, a.media_ref_id)
    return {"id": str(a.id), "role": a.role, "chapter_id": str(a.chapter_id) if a.chapter_id else None,
            "status": a.status, "media_asset_id": ref.media_asset_id if ref else None,
            "media_ref_id": str(ref.id) if ref else None, "crops": a.crops,
            "variants": {k: {kk: vv for kk, vv in v.items() if kk != "key"} for k, v in (ref.variants or {}).items()}
            if ref else {}, "lqip": ref.lqip if ref else None, "alt_en": a.alt_en, "alt_ru": a.alt_ru,
            "attribution": (ref.rights or {}).get("attribution") if ref else None}
