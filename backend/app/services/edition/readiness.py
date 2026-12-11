"""Readiness of a chapter, of a translation and of the whole collector's edition (0-100).

Only measured components count; unknown ones are left out and the coverage is shown. Rights are a separate,
mandatory gate: no score can make up for a missing permission. Missing optional visuals never block the
publication of a ready chapter."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    BookDesignSystem,
    ChapterPresentation,
    ChapterTranslation,
    Edition,
    EditionAsset,
    Entity,
    EntityLocalization,
    Fact,
    IllustrationProfile,
    IllustrationSlot,
    MediaRef,
    SourceChapter,
    TranslationRevision,
)
from app.services import settings_store
from app.services.adaptation.clusters import READY_STATUSES
from app.services.edition.collections import WORLD_KINDS
from app.services.illustration import media

DEFAULT_WEIGHTS = {"translation_quality": 25, "editorial": 15, "terminology": 10, "art_direction": 15,
                   "illustration_quality": 15, "character_encyclopedia": 10, "world_encyclopedia": 5, "technical": 5}


def _ratio(a, b):
    return (a / b) if b else None


def chapter(db: Session, ch: SourceChapter) -> dict:
    """A chapter is ready to read in a language when its translation is approved; visuals are extras."""
    out = {"chapter_id": str(ch.id), "sequence": ch.sequence, "has_text": ch.current_revision > 0, "locales": {}}
    for ct in db.scalars(select(ChapterTranslation).where(ChapterTranslation.chapter_id == ch.id)).all():
        out["locales"][ct.locale] = {"status": ct.status, "ready": ct.status in READY_STATUSES}
    slots = db.scalars(select(IllustrationSlot).where(IllustrationSlot.chapter_id == ch.id)).all()
    out["visual"] = {"planned": len(slots), "approved": sum(1 for s in slots if s.status in ("approved", "published")),
                     "optional": True}
    out["presentation_built"] = db.get(ChapterPresentation, ch.id) is not None
    return out


def translation(db: Session, novel_id, locale: str) -> dict:
    total = db.scalar(select(func.count()).select_from(SourceChapter).where(SourceChapter.novel_id == novel_id,
                                                                           SourceChapter.current_revision > 0)) or 0
    rows = db.execute(select(ChapterTranslation.status, func.count()).where(
        ChapterTranslation.novel_id == novel_id, ChapterTranslation.locale == locale)
        .group_by(ChapterTranslation.status)).all()
    st = dict(rows)
    ready = sum(v for k, v in st.items() if k in READY_STATUSES)
    edited = db.scalar(select(func.count()).select_from(ChapterTranslation).join(
        TranslationRevision, TranslationRevision.id == ChapterTranslation.current_revision_id).where(
        ChapterTranslation.novel_id == novel_id, ChapterTranslation.locale == locale,
        TranslationRevision.stage.in_(("edit", "manual")))) or 0
    return {"locale": locale, "chapters_with_text": total, "ready": ready, "by_status": st,
            "ready_ratio": _ratio(ready, total), "edited_ratio": _ratio(edited, total)}


def rights(db: Session, ed: Edition) -> dict:
    """Mandatory gate: the work's text rights per locale and every image placed or chosen for the edition."""
    from app.models import ContentCluster
    from app.services.adaptation import premiere

    reasons = []
    c = db.get(ContentCluster, ed.cluster_id)
    text = premiere.rights_state(db, c) if c else {}
    for loc, r in text.items():
        if not r.get("allowed"):
            reasons.append(f"text_{loc}: {', '.join(r.get('reasons') or [])}")
    use = settings_store.get(db, "illustration_use") or "web_reading"
    used = set(db.scalars(select(IllustrationSlot.media_ref_id).where(
        IllustrationSlot.novel_id == ed.novel_id, IllustrationSlot.status.in_(("approved", "published")))).all())
    used |= set(db.scalars(select(EditionAsset.media_ref_id).where(EditionAsset.edition_id == ed.id,
                                                                   EditionAsset.status == "approved")).all())
    for mid in used:
        ref = db.get(MediaRef, mid)
        ok, why = media.rights_ok(ref, use) if ref else (False, "missing")
        if not ok:
            reasons.append(f"image {ref.media_asset_id if ref else mid}: {why}")
    return {"status": "cleared" if not reasons else "blocked", "reasons": reasons, "text": text}


def edition(db: Session, ed: Edition) -> dict:
    w = {**DEFAULT_WEIGHTS, **(settings_store.get(db, "edition_readiness_weights") or {})}
    nid = ed.novel_id
    tr = {loc: translation(db, nid, loc) for loc in ("en", "ru")}
    comps: dict = {}
    ratios = [t["ready_ratio"] for t in tr.values() if t["ready_ratio"] is not None]
    comps["translation_quality"] = {"value": max(ratios) if ratios else None,
                                    "basis": "share of chapters with an approved translation (best language); "
                                             "QA scores are added when the QA phase is built"}
    eds = [t["edited_ratio"] for t in tr.values() if t["edited_ratio"] is not None]
    comps["editorial"] = {"value": max(eds) if eds else None, "basis": "share of chapters past literary editing"}
    chars = db.scalars(select(Entity.id).where(Entity.novel_id == nid, Entity.kind == "character",
                                               Entity.status == "active")).all()
    locked = {loc: db.scalar(select(func.count(func.distinct(EntityLocalization.entity_id))).where(
        EntityLocalization.entity_id.in_(chars), EntityLocalization.locale == loc,
        EntityLocalization.status == "locked", EntityLocalization.is_current.is_(True))) or 0 for loc in ("en", "ru")}
    comps["terminology"] = {"value": _ratio(max(locked.values()), len(chars)),
                            "basis": "characters with a locked name (best language)"}
    ds = db.scalar(select(BookDesignSystem).where(BookDesignSystem.novel_id == nid))
    cover = db.scalar(select(EditionAsset).where(EditionAsset.edition_id == ed.id, EditionAsset.role == "cover",
                                                 EditionAsset.status == "approved"))
    art = (0.6 if ds and ds.status == "approved" else 0.3 if ds else 0.0) + (0.4 if cover else 0.0)
    comps["art_direction"] = {"value": art, "basis": "design system approved 60%, approved cover 40%"}
    prof = db.get(IllustrationProfile, nid)
    if prof is None or prof.mode == "text_only":
        comps["illustration_quality"] = {"value": None, "basis": "text-only edition: not applicable"}
    else:
        slots = db.scalars(select(IllustrationSlot).where(IllustrationSlot.novel_id == nid,
                                                          IllustrationSlot.status != "skipped")).all()
        ok = [s for s in slots if s.status in ("approved", "published")]
        q = [s.match_score for s in ok if s.match_score is not None]
        comps["illustration_quality"] = {
            "value": (_ratio(len(ok), len(slots)) or 0) * ((sum(q) / len(q)) if q else 1.0) if slots else None,
            "basis": f"{len(ok)} of {len(slots)} planned places approved x average match score"}
    with_facts = db.scalar(select(func.count(func.distinct(Fact.subject_entity_id))).where(
        Fact.subject_entity_id.in_(chars), Fact.review_status == "approved", Fact.is_current.is_(True))) or 0
    comps["character_encyclopedia"] = {"value": _ratio(with_facts, len(chars)),
                                       "basis": "characters with at least one approved fact"}
    world_ids = db.scalars(select(Entity.id).where(Entity.novel_id == nid, Entity.kind.in_(WORLD_KINDS),
                                                   Entity.status == "active")).all()
    wf = db.scalar(select(func.count(func.distinct(Fact.subject_entity_id))).where(
        Fact.subject_entity_id.in_(world_ids), Fact.review_status == "approved", Fact.is_current.is_(True))) or 0
    comps["world_encyclopedia"] = {"value": _ratio(wf, len(world_ids)), "basis": "world entries with approved facts"}
    total_ch = tr["en"]["chapters_with_text"]
    built = db.scalar(select(func.count()).select_from(ChapterPresentation).where(ChapterPresentation.novel_id == nid,
                                                                                ChapterPresentation.version > 0)) or 0
    comps["technical"] = {"value": _ratio(built, total_ch), "basis": "chapters with a built presentation package"}
    known = {k: v for k, v in comps.items() if v["value"] is not None and w.get(k)}
    tw = sum(w[k] for k in known)
    score = round(100 * sum(w[k] * known[k]["value"] for k in known) / tw, 1) if tw else None
    coverage = round(tw / sum(w.values()), 2) if sum(w.values()) else 0
    gate = rights(db, ed)
    vis = [comps[k]["value"] for k in ("art_direction", "illustration_quality") if comps[k]["value"] is not None]
    return {"score": score, "coverage": coverage, "weights": w, "components": comps, "translations": tr,
            "rights": gate, "editorial_quality_score": round(100 * comps["editorial"]["value"], 1)
            if comps["editorial"]["value"] is not None else None,
            "visual_quality_score": round(100 * sum(vis) / len(vis), 1) if vis else None}
