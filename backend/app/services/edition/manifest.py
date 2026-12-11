"""Edition Manifest, edition state and the build of a whole edition.

An edition is rebuilt as material arrives; its version goes up only when the manifest changes. Reader data
(progress, bookmarks, comments) lives on the Website keyed by chapter_id/segment_id and is never part of an
edition, so updating an edition never touches it."""
import hashlib
import json
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.models import (
    ChapterPresentation,
    ClusterMember,
    ContentCluster,
    DramaAdaptation,
    Edition,
    EditionAsset,
    IllustrationProfile,
    IllustrationSlot,
    MediaRef,
    QuoteCard,
    SourceChapter,
    UsageLedger,
)
from app.models.base import utcnow
from app.models.edition import EDITION_STATES
from app.services import audit, outbox, settings_store
from app.services.edition import assets, collections, design, presentation, quotes, readiness

DEFAULT_READING = {"modes": ["immersive", "classic", "text_only"], "default_mode": "immersive",
                   "themes": ["light", "dark", "parchment", "cinematic"], "default_theme": "light",
                   "font_scale": {"min": 0.85, "max": 1.6, "step": 0.05}, "allow_hide_illustrations": True,
                   "allow_hide_decorations": True, "music": {"enabled": False, "collections": []}}


def ensure(db: Session, c: ContentCluster, by: str) -> Edition:
    ed = db.scalar(select(Edition).where(Edition.cluster_id == c.id))
    if ed is None:
        ed = Edition(cluster_id=c.id, novel_id=c.novel_id, edition_version=0, manifest={}, readiness={},
                     reading_config=DEFAULT_READING, production_cost=Decimal(0), updated_by=by)
        db.add(ed)
        db.flush()
    return ed


def production_cost(db: Session, novel_id) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(UsageLedger.actual_cost), 0)).where(
        UsageLedger.novel_id == novel_id, UsageLedger.status == "settled", UsageLedger.purpose == "production")) or 0)


def derive_state(db: Session, ed: Edition, rd: dict) -> str:
    tr = rd["translations"]
    published = db.scalar(select(func.count()).select_from(ClusterMember).where(
        ClusterMember.cluster_id == ed.cluster_id, ClusterMember.kind.in_(("translation_en", "translation_ru")),
        ClusterMember.status == "published")) or 0
    if not published:
        editing = any(t["by_status"].get(s) for t in tr.values() for s in ("editing", "qa", "review_required"))
        return "editorial_review" if editing else "translation_in_progress"
    prof = db.get(IllustrationProfile, ed.novel_id)
    complete_at = float(settings_store.get(db, "edition_complete_threshold") or 90)
    if rd["score"] is not None and rd["score"] >= complete_at and rd["rights"]["status"] == "cleared" \
            and rd["coverage"] >= 0.8:
        return "collector_complete"
    if prof is None or prof.mode == "text_only":
        return "published"
    slots = db.scalars(select(IllustrationSlot.status).where(IllustrationSlot.novel_id == ed.novel_id,
                                                             IllustrationSlot.status != "skipped")).all()
    if not slots:
        return "published"
    done = sum(1 for s in slots if s in ("approved", "published"))
    return "illustrated_edition" if done / len(slots) >= 0.8 else "visual_enhancement_in_progress"


def manifest(db: Session, ed: Edition, rd: dict) -> dict:
    c = db.get(ContentCluster, ed.cluster_id)
    ds = design.get(db, ed.novel_id)
    prof = db.get(IllustrationProfile, ed.novel_id)
    asts = db.scalars(select(EditionAsset).where(EditionAsset.edition_id == ed.id,
                                                 EditionAsset.status == "approved")).all()
    dramas = db.scalars(select(DramaAdaptation).where(DramaAdaptation.cluster_id == c.id,
                                                      DramaAdaptation.match_status == "confirmed")).all()
    chapters = db.scalars(select(ChapterPresentation).where(ChapterPresentation.novel_id == ed.novel_id,
                                                            ChapterPresentation.version > 0)).all()
    media_used = set(db.scalars(select(IllustrationSlot.media_ref_id).where(
        IllustrationSlot.novel_id == ed.novel_id, IllustrationSlot.status.in_(("approved", "published")))).all())
    mm = []
    for mid in media_used:
        r = db.get(MediaRef, mid)
        if r is not None:
            mm.append({"media_asset_id": r.media_asset_id, "origin": r.origin, "kind": r.kind,
                       "attribution": (r.rights or {}).get("attribution")})
    langs = [loc for loc, t in rd["translations"].items() if t["ready"]]
    return {
        "edition_id": str(ed.id), "canonical_work_id": str(c.id), "edition_version": ed.edition_version,
        "visual_bible_id": f"vb-{ed.novel_id}-v{prof.style_bible_version}" if prof and prof.style_bible_version else None,
        "design_system_id": f"ds-{ds.id}-v{ds.version}" if ds else None,
        "design_system": {"template": ds.template_key, "status": ds.status, **(ds.design or {})} if ds else None,
        "book_identity": {"title_zh": c.title_zh, "title_en": c.title_en, "title_ru": c.title_ru,
                          "author_zh": c.author_zh,
                          "adaptations": [{"drama_id": d.external_ref, "title_zh": d.title_zh} for d in dramas]},
        "supported_languages": langs,
        "cover_assets": [assets.public(db, a) for a in asts if a.role == "cover"],
        "banner_assets": [assets.public(db, a) for a in asts if a.role == "banner"],
        "chapter_packages": [{"chapter_id": str(p.chapter_id), "version": p.version, "sha256": p.package_sha256}
                             for p in sorted(chapters, key=lambda p: p.package.get("sequence", 0))],
        "character_collection": collections.characters(db, ed.novel_id),
        "world_collection": collections.world(db, ed.novel_id),
        "relationship_graph": collections.relationship_graph(db, ed.novel_id),
        "quote_collection": [quotes.public(q) for q in db.scalars(select(QuoteCard).where(
            QuoteCard.novel_id == ed.novel_id, QuoteCard.status == "approved")).all()],
        "multimedia_collection": {"images": mm, "music": (ed.reading_config or {}).get("music") or {"enabled": False}},
        "reading_theme_config": ed.reading_config or DEFAULT_READING,
        "rights_status": rd["rights"]["status"],
        "editorial_quality_score": rd["editorial_quality_score"],
        "visual_quality_score": rd["visual_quality_score"],
        "edition_readiness_score": rd["score"], "readiness_coverage": rd["coverage"],
        "production_cost": float(ed.production_cost or 0),
        "state": ed.state, "publication_status": ed.publication_status,
    }


def build(db: Session, ed: Edition, *, by: str, chapters: bool = True, emit: bool = True) -> dict:
    """Assemble everything Factory already has into the edition (no paid calls here)."""
    if chapters:
        for ch in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == ed.novel_id,
                                                         SourceChapter.current_revision > 0)).all():
            presentation.build(db, ch, emit=emit)
    rd = readiness.edition(db, ed)
    ed.readiness, ed.readiness_score = rd, rd["score"]
    ed.editorial_quality_score, ed.visual_quality_score = rd["editorial_quality_score"], rd["visual_quality_score"]
    ed.rights_status, ed.production_cost = rd["rights"]["status"], production_cost(db, ed.novel_id)
    if not ed.state_manual:
        ed.state = derive_state(db, ed, rd)
    published = db.scalar(select(func.count()).select_from(ClusterMember).where(
        ClusterMember.cluster_id == ed.cluster_id, ClusterMember.status == "published",
        ClusterMember.kind.in_(("translation_en", "translation_ru"))))
    ed.publication_status = "published" if published else "unpublished"
    m = manifest(db, ed, rd)
    body = {k: v for k, v in m.items() if k not in ("edition_version", "production_cost")}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    if digest != ed.manifest_sha256:
        ed.edition_version += 1
        m["edition_version"] = ed.edition_version
        ed.manifest, ed.manifest_sha256 = m, digest
        if emit:
            outbox.emit(db, "edition.manifest.upserted", "edition", ed.id, m)
    ed.built_at, ed.updated_by = utcnow(), by
    return {"edition_id": str(ed.id), "edition_version": ed.edition_version, "state": ed.state,
            "readiness": ed.readiness_score, "rights": ed.rights_status}


def set_state(db: Session, ed: Edition, state: str | None, by: str) -> Edition:
    if state is None:
        ed.state_manual = False
    else:
        if state not in EDITION_STATES:
            from app.core.errors import ValidationFailed

            raise ValidationFailed("unknown state", code="invalid")
        if state == "collector_complete" and ed.rights_status != "cleared":
            from app.core.errors import ValidationFailed

            raise ValidationFailed("rights are not cleared", code="rights_not_cleared")
        ed.state, ed.state_manual = state, True
    audit.record(db, audit.Actor.system(by), "edition.state", "edition", str(ed.id), {"state": state})
    return ed


def tick(db: Session) -> dict:
    if not settings_store.get(db, "edition_enabled"):
        return {"skipped": "disabled"}
    n = 0
    for c in db.scalars(select(ContentCluster).where(ContentCluster.novel_id.isnot(None))).all():
        ed = ensure(db, c, "scheduler")
        if not settings_store.get(db, "edition_bulk_enabled") and not ed.pilot:
            continue  # pilot first: the rest of the catalogue waits for the owner's go
        try:
            with db.begin_nested():
                build(db, ed, by="scheduler")
            n += 1
        except FactoryError:
            continue
    return {"built": n}


PILOT_SIZE = 3


def pilot_candidates(db: Session) -> list[dict]:
    """Confirmed drama <-> novel pairs with imported text, highest priority first."""
    out = []
    confirmed = select(DramaAdaptation.id).where(DramaAdaptation.cluster_id == ContentCluster.id,
                                                 DramaAdaptation.match_status == "confirmed").exists()
    for c in db.scalars(select(ContentCluster).where(ContentCluster.novel_id.isnot(None), confirmed)
                        .order_by(ContentCluster.priority_effective.desc().nullslast())).all():
        chs = db.scalar(select(func.count()).select_from(SourceChapter).where(
            SourceChapter.novel_id == c.novel_id, SourceChapter.current_revision > 0)) or 0
        out.append({"work_id": str(c.id), "novel_id": str(c.novel_id), "title_zh": c.title_zh,
                    "priority": c.priority_effective, "chapters_with_text": chs, "eligible": chs > 0})
    return out


def start_pilot(db: Session, work_ids: list[str] | None, by: str) -> list[dict]:
    import uuid

    cands = [x for x in pilot_candidates(db) if x["eligible"]]
    chosen = [x for x in cands if x["work_id"] in (work_ids or [])] if work_ids else cands[:PILOT_SIZE]
    out = []
    for x in chosen[:PILOT_SIZE]:
        c = db.get(ContentCluster, uuid.UUID(x["work_id"]))
        ed = ensure(db, c, by)
        ed.pilot = True
        if design.get(db, c.novel_id) is None:
            design.safe_build(db, c.novel_id, by)
        out.append({**x, **build(db, ed, by=by)})
    audit.record(db, audit.Actor.system(by), "edition.pilot_started", None, None, {"works": [o["work_id"] for o in out]})
    return out


def pilot_report(db: Session) -> dict:
    rows = []
    for ed in db.scalars(select(Edition).where(Edition.pilot.is_(True))).all():
        rd = ed.readiness or {}
        ds = design.get(db, ed.novel_id)
        chs = db.scalar(select(func.count()).select_from(SourceChapter).where(
            SourceChapter.novel_id == ed.novel_id, SourceChapter.current_revision > 0)) or 0
        cost = float(ed.production_cost or 0)
        rows.append({"edition_id": str(ed.id), "title_zh": (ed.manifest.get("book_identity") or {}).get("title_zh"),
                     "state": ed.state, "readiness": ed.readiness_score, "coverage": rd.get("coverage"),
                     "rights": ed.rights_status, "readability_ok": (ds.readability or {}).get("ok") if ds else None,
                     "design_status": ds.status if ds else None, "visual_quality": ed.visual_quality_score,
                     "editorial_quality": ed.editorial_quality_score, "production_cost": cost,
                     "cost_per_chapter": round(cost / chs, 5) if chs else None, "chapters": chs})
    return {"pilot": rows, "bulk_enabled": bool(settings_store.get(db, "edition_bulk_enabled"))}
