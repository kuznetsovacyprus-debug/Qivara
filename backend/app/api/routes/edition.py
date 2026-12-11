"""Edition Studio admin API (/api/v1/edition): Book Design System, covers and banners, chapter presentation
packages, quote cards, collections, Edition Manifest, readiness and the 3-work pilot. Plus the internal
endpoints the Website reads (registered on the /internal/v1 router)."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.api.routes.adaptation import internal, service
from app.core.db import get_db
from app.core.errors import FactoryError, NotFound
from app.models import (
    BookDesignSystem,
    ChapterPresentation,
    ContentCluster,
    DesignTemplate,
    Edition,
    EditionAsset,
    MediaRef,
    QuoteCard,
    SourceChapter,
)
from app.models.edition import EDITION_STATES, QUOTE_LAYOUTS
from app.services import audit, settings_store
from app.services.audit import Actor
from app.services.edition import assets, collections, design, presentation, quotes, readiness, templates
from app.services.edition import manifest as em
from app.services.illustration import imaging, media

router = APIRouter(prefix="/api/v1/edition", tags=["edition"])

SETTING_KEYS = tuple(k for k in settings_store.DEFAULTS if k.startswith("edition_"))


def _err(e: FactoryError) -> HTTPException:
    return HTTPException(404 if isinstance(e, NotFound) else 400, {"code": e.code, "message": str(e)})


def _get(db: Session, model, id_, what: str):
    try:
        obj = db.get(model, uuid.UUID(str(id_)))
    except ValueError:
        obj = None
    if obj is None:
        raise HTTPException(404, f"{what} not found")
    return obj


def _edition(db: Session, work_id, by: str = "api") -> Edition:
    c = _get(db, ContentCluster, work_id, "work")
    if c.novel_id is None:
        raise HTTPException(400, "work has no novel yet")
    return em.ensure(db, c, by)


def design_out(d: BookDesignSystem | None) -> dict | None:
    if d is None:
        return None
    return {"id": str(d.id), "novel_id": str(d.novel_id), "template_key": d.template_key, "version": d.version,
            "design": d.design, "readability": d.readability, "status": d.status, "origin": d.origin,
            "approved_by": d.approved_by, "updated_by": d.updated_by}


def template_out(t: DesignTemplate) -> dict:
    return {"key": t.key, "name": t.name, "genre_tags": t.genre_tags, "base": t.base, "version": t.version,
            "origin": t.origin, "updated_by": t.updated_by}


def row_out(db: Session, ed: Edition) -> dict:
    """One Edition Studio row: everything the owner needs to judge a work at a glance."""
    c = db.get(ContentCluster, ed.cluster_id)
    d = design.get(db, ed.novel_id)
    rd = ed.readiness or {}
    cover = db.scalar(select(EditionAsset).where(EditionAsset.edition_id == ed.id, EditionAsset.role == "cover",
                                                 EditionAsset.status != "rejected"))
    comps = rd.get("components") or {}
    return {"edition_id": str(ed.id), "work_id": str(c.id), "novel_id": str(ed.novel_id), "title_zh": c.title_zh,
            "title_en": c.title_en, "title_ru": c.title_ru, "has_confirmed_adaptation": c.has_confirmed_adaptation,
            "priority": c.priority_effective, "pilot": ed.pilot, "state": ed.state, "state_manual": ed.state_manual,
            "edition_version": ed.edition_version, "readiness_score": ed.readiness_score,
            "coverage": rd.get("coverage"), "components": comps, "translations": rd.get("translations"),
            "rights_status": ed.rights_status, "rights_blockers": (rd.get("rights") or {}).get("reasons") or [],
            "editorial_quality_score": ed.editorial_quality_score, "visual_quality_score": ed.visual_quality_score,
            "production_cost": float(ed.production_cost or 0), "publication_status": ed.publication_status,
            "design": {"template": d.template_key, "status": d.status, "origin": d.origin,
                       "palette": (d.design or {}).get("palette"), "concept": (d.design or {}).get("concept"),
                       "readability_ok": (d.readability or {}).get("ok")} if d else None,
            "cover": assets.public(db, cover) if cover else None,
            "built_at": ed.built_at.isoformat() if ed.built_at else None}


# ---------------------------------------------------------------- settings, templates

@router.get("/settings")
def get_settings_(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"settings": {k: settings_store.get(db, k) for k in SETTING_KEYS},
            "default_weights": readiness.DEFAULT_WEIGHTS, "states": EDITION_STATES, "quote_layouts": QUOTE_LAYOUTS,
            "safe_themes": templates.SAFE_THEMES}


@router.put("/settings")
def put_settings(body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    for k, v in body.items():
        if k not in SETTING_KEYS:
            raise HTTPException(400, f"unknown setting {k}")
        if k == "edition_readiness_weights":
            if not isinstance(v, dict) or any(x not in readiness.DEFAULT_WEIGHTS for x in v) \
                    or any(not isinstance(n, (int, float)) or n < 0 for n in v.values()):
                raise HTTPException(400, "weights: known components, non-negative numbers")
        settings_store.set_value(db, k, v, by=actor.label)
    audit.record(db, actor, "edition.settings", None, None, body)
    db.commit()
    return get_settings_(actor, db)


@router.get("/templates")
def list_templates(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    templates.seed(db)
    db.commit()
    return {"templates": [template_out(t) for t in templates.all_templates(db)]}


@router.put("/templates/{key}")
def put_template(key: str, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Admin edits a template's art concept (palette/typography still pass the readability check)."""
    t = db.get(DesignTemplate, key)
    if t is None:
        raise HTTPException(404, "template not found")
    merged = design._merge(t.base, body.get("base") or {})
    rd = design.readability(merged)
    if not rd["ok"]:
        raise HTTPException(400, {"code": "readability", "message": "readability checks fail", "readability": rd})
    t.base, t.version, t.origin, t.updated_by = merged, t.version + 1, "admin", actor.label
    if body.get("name"):
        t.name = str(body["name"])[:120]
    audit.record(db, actor, "edition.template_edited", "design_template", key, {"version": t.version})
    db.commit()
    return template_out(t)


# ---------------------------------------------------------------- editions (Studio)

@router.get("/editions")
def list_editions(pilot: bool | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(Edition)
    if pilot is not None:
        q = q.where(Edition.pilot.is_(pilot))
    rows = [row_out(db, ed) for ed in db.scalars(q).all()]
    rows.sort(key=lambda r: (not r["pilot"], -(r["priority"] or 0)))
    return {"editions": rows}


@router.get("/works/{work_id}")
def get_edition(work_id: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    db.commit()
    return {**row_out(db, ed), "manifest": ed.manifest, "readiness": ed.readiness,
            "reading_config": ed.reading_config, "design_system": design_out(design.get(db, ed.novel_id)),
            "assets": [assets.public(db, a) for a in db.scalars(select(EditionAsset).where(
                EditionAsset.edition_id == ed.id, EditionAsset.status != "rejected")).all()]}


@router.post("/works/{work_id}/build")
def build_edition(work_id: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    try:
        out = em.build(db, ed, by=actor.label)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return out


@router.put("/works/{work_id}/state")
def put_state(work_id: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    try:
        em.set_state(db, ed, body.get("state"), actor.label)
        if body.get("state") is None:
            em.build(db, ed, by=actor.label, chapters=False)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return row_out(db, ed)


@router.put("/works/{work_id}/reading")
def put_reading(work_id: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Reading modes and themes are presentation settings: changing them never regenerates content."""
    ed = _edition(db, work_id, actor.label)
    cfg = {**em.DEFAULT_READING, **(ed.reading_config or {})}
    for k in ("default_mode", "default_theme"):
        if k in body:
            allowed = cfg["modes"] if k == "default_mode" else cfg["themes"]
            if body[k] not in allowed:
                raise HTTPException(400, f"{k} must be one of {allowed}")
            cfg[k] = body[k]
    for k in ("allow_hide_illustrations", "allow_hide_decorations"):
        if k in body:
            cfg[k] = bool(body[k])
    if "music" in body:
        m = body["music"] or {}
        if m.get("enabled") and not settings_store.get(db, "edition_music_enabled"):
            raise HTTPException(400, "music is off (setting edition_music_enabled); only licensed metadata is allowed")
        cfg["music"] = {"enabled": bool(m.get("enabled")), "collections": [
            {k: str(x.get(k) or "")[:300] for k in ("title", "artist", "license", "license_url", "provider_url")}
            for x in (m.get("collections") or []) if isinstance(x, dict) and x.get("license")]}
    ed.reading_config = cfg
    audit.record(db, actor, "edition.reading_config", "edition", str(ed.id), body)
    db.commit()
    return cfg


@router.get("/works/{work_id}/readiness")
def get_readiness(work_id: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    rd = readiness.edition(db, ed)
    db.commit()
    return rd


# ---------------------------------------------------------------- Book Design System

@router.post("/works/{work_id}/design/build")
def build_design(work_id: uuid.UUID, body: dict | None = None, actor: Actor = Depends(operator),
                 db: Session = Depends(get_db)):
    body = body or {}
    ed = _edition(db, work_id, actor.label)
    templates.seed(db)
    try:
        row = design.build(db, ed.novel_id, by=actor.label, template_key=body.get("template_key"),
                           use_ai=bool(body.get("use_ai", True)))
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "edition.design_built", "novel", str(ed.novel_id), {"origin": row.origin})
    db.commit()
    return design_out(row)


@router.put("/works/{work_id}/design")
def edit_design(work_id: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    row = design.get(db, ed.novel_id)
    if row is None:
        raise HTTPException(404, "no design system yet")
    design.edit(db, row, body, actor.label)
    db.commit()
    return design_out(row)


@router.post("/works/{work_id}/design/approve")
def approve_design(work_id: uuid.UUID, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    row = design.get(db, ed.novel_id)
    if row is None:
        raise HTTPException(404, "no design system yet")
    try:
        design.approve(db, row, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return design_out(row)


# ---------------------------------------------------------------- covers and banners

@router.get("/works/{work_id}/assets/candidates")
def asset_candidates(work_id: uuid.UUID, role: str = "cover", actor: Actor = Depends(viewer),
                     db: Session = Depends(get_db)):
    if role not in assets.RATIOS:
        raise HTTPException(400, "unknown role")
    ed = _edition(db, work_id, actor.label)
    out = assets.candidates(db, ed, role)
    refs = {str(r.id): r for r in db.scalars(select(MediaRef).where(
        MediaRef.id.in_([uuid.UUID(x["media_ref_id"]) for x in out]))).all()} if out else {}
    db.commit()
    return {"role": role, "candidates": [{**x, "image": media.public(refs[x["media_ref_id"]])} for x in out]}


@router.post("/works/{work_id}/assets")
def choose_asset(work_id: uuid.UUID, body: dict, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    chapter_id = uuid.UUID(body["chapter_id"]) if body.get("chapter_id") else None
    try:
        a = assets.choose(db, ed, body.get("role") or "cover", body.get("media_ref_id"), actor.label,
                          chapter_id=chapter_id, alt_en=body.get("alt_en"), alt_ru=body.get("alt_ru"))
    except (FactoryError, ValueError) as e:
        raise _err(e) if isinstance(e, FactoryError) else HTTPException(400, "bad id") from e
    db.commit()
    return assets.public(db, a)


def _variant_file(db: Session, ref_id, name: str) -> FileResponse:
    ref = _get(db, MediaRef, ref_id, "image")
    v = (ref.variants or {}).get(name)
    if not v:
        raise HTTPException(404, "no such variant")
    return FileResponse(imaging.path_of(v["key"]), media_type="image/" + name.rsplit("_", 1)[-1])


@router.get("/media/{ref_id}/variants/{name}")
def variant_file(ref_id: uuid.UUID, name: str, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return _variant_file(db, ref_id, name)


@router.post("/assets/{aid}/approve")
def approve_asset(aid: uuid.UUID, body: dict | None = None, actor: Actor = Depends(editor),
                  db: Session = Depends(get_db)):
    a = _get(db, EditionAsset, aid, "asset")
    body = body or {}
    if "alt_en" in body:
        a.alt_en = body["alt_en"]
    if "alt_ru" in body:
        a.alt_ru = body["alt_ru"]
    try:
        assets.approve(db, a, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    audit.record(db, actor, "edition.asset_approved", "edition_asset", str(a.id), {"role": a.role})
    db.commit()
    return assets.public(db, a)


@router.post("/assets/{aid}/reject")
def reject_asset(aid: uuid.UUID, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    a = _get(db, EditionAsset, aid, "asset")
    a.status = "rejected"
    audit.record(db, actor, "edition.asset_rejected", "edition_asset", str(a.id), {})
    db.commit()
    return assets.public(db, a)


# ---------------------------------------------------------------- chapters and quotes

@router.get("/works/{work_id}/chapters")
def chapters(work_id: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    out = []
    for ch in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == ed.novel_id)
                         .order_by(SourceChapter.sequence)).all():
        cp = db.get(ChapterPresentation, ch.id)
        pkg = cp.package if cp else {}
        out.append({"chapter_id": str(ch.id), "sequence": ch.sequence, "title_zh": ch.title_zh,
                    "readiness": readiness.chapter(db, ch), "package_version": cp.version if cp else 0,
                    "images": len(pkg.get("placements") or []), "separators": len(pkg.get("separators") or []),
                    "quotes": len(pkg.get("quotes") or []), "banner": bool(pkg.get("banner"))})
    db.commit()
    return {"chapters": out}


@router.get("/chapters/{cid}/presentation")
def chapter_presentation(cid: uuid.UUID, rebuild: bool = False, actor: Actor = Depends(viewer),
                         db: Session = Depends(get_db)):
    ch = _get(db, SourceChapter, cid, "chapter")
    cp = db.get(ChapterPresentation, ch.id)
    if cp is None or rebuild:
        cp = presentation.build(db, ch)
    db.commit()
    return {"version": cp.version, "package": cp.package, "readiness": readiness.chapter(db, ch)}


@router.post("/chapters/{cid}/quotes/select")
def select_quotes(cid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    ch = _get(db, SourceChapter, cid, "chapter")
    try:
        cards = quotes.select_for_chapter(db, ch, actor.label)
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return {"quotes": [quotes.public(c) for c in cards]}


@router.get("/works/{work_id}/quotes")
def list_quotes(work_id: uuid.UUID, status: str | None = None, actor: Actor = Depends(viewer),
                db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    q = select(QuoteCard).where(QuoteCard.novel_id == ed.novel_id)
    if status:
        q = q.where(QuoteCard.status == status)
    rows = db.scalars(q.order_by(QuoteCard.sequence)).all()
    db.commit()
    return {"quotes": [{**quotes.public(c), "reason": c.reason, "sequence": c.sequence} for c in rows]}


@router.post("/quotes/{qid}/{action}")
def quote_action(qid: uuid.UUID, action: str, body: dict | None = None, actor: Actor = Depends(editor),
                 db: Session = Depends(get_db)):
    card = _get(db, QuoteCard, qid, "quote")
    body = body or {}
    try:
        if action == "approve":
            quotes.approve(db, card, actor.label)
        elif action == "reject":
            card.status, card.reviewed_by = "rejected", actor.label
        elif action == "background":
            ref = _get(db, MediaRef, body.get("media_ref_id"), "image")
            if not media.rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")[0]:
                raise HTTPException(400, "image rights do not allow this use")
            card.background_media_ref_id = ref.id
        else:
            raise HTTPException(404, "unknown action")
    except FactoryError as e:
        raise _err(e) from e
    db.commit()
    return quotes.public(card)


# ---------------------------------------------------------------- collections (spoiler-safe with ?through=)

def _through(items: list[dict], through: int | None) -> list[dict]:
    return items if through is None else collections._prune(items, through)


@router.get("/works/{work_id}/collections")
def get_collections(work_id: uuid.UUID, through: int | None = None, actor: Actor = Depends(viewer),
                    db: Session = Depends(get_db)):
    ed = _edition(db, work_id, actor.label)
    out = collections.for_reader(db, ed.novel_id, through)
    db.commit()
    return out


# ---------------------------------------------------------------- pilot

@router.get("/pilot")
def pilot(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"candidates": em.pilot_candidates(db), **em.pilot_report(db), "size": em.PILOT_SIZE}


@router.post("/pilot/start")
def pilot_start(body: dict | None = None, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    templates.seed(db)
    out = em.start_pilot(db, (body or {}).get("work_ids"), actor.label)
    if not out:
        raise HTTPException(400, "no confirmed drama-novel pair with imported chapters yet")
    db.commit()
    return {"started": out}


@router.post("/tick")
def run_tick(actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    out = em.tick(db)
    db.commit()
    return out


# ---------------------------------------------------------------- internal (Website)

@internal.get("/editions/{work_id}")
def internal_edition(work_id: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    ed = db.scalar(select(Edition).where(Edition.cluster_id == work_id))
    if ed is None or not ed.manifest:
        raise HTTPException(404, "no edition yet")
    return ed.manifest


@internal.get("/chapters/{cid}/presentation")
def internal_presentation(cid: uuid.UUID, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    cp = db.get(ChapterPresentation, cid)
    if cp is None or not cp.version:
        raise HTTPException(404, "no presentation package yet")
    return {"version": cp.version, **cp.package}


@internal.get("/works/{work_id}/collections")
def internal_collections(work_id: uuid.UUID, through: int, svc: tuple = Depends(service),
                         db: Session = Depends(get_db)):
    """Characters, world entries and relationships unlocked up to chapter `through` (the reader's progress)."""
    c = _get(db, ContentCluster, work_id, "work")
    if c.novel_id is None:
        raise HTTPException(404, "no novel")
    return {"through": through, **collections.for_reader(db, c.novel_id, through)}


@internal.get("/media-variants/{ref_id}/{name}")
def internal_variant(ref_id: uuid.UUID, name: str, svc: tuple = Depends(service), db: Session = Depends(get_db)):
    """Optimised cover/banner files (thumb|mobile|desktop x webp|avif) for images Factory stores."""
    return _variant_file(db, ref_id, name)


@internal.get("/works/{work_id}/quotes")
def internal_quotes(work_id: uuid.UUID, through: int | None = None, svc: tuple = Depends(service),
                    db: Session = Depends(get_db)):
    """Approved quote cards (also for Growth: shareable cards in 4 layouts, EN/RU)."""
    c = _get(db, ContentCluster, work_id, "work")
    rows = db.scalars(select(QuoteCard).where(QuoteCard.novel_id == c.novel_id, QuoteCard.status == "approved")
                      .order_by(QuoteCard.sequence)).all()
    return {"quotes": _through([quotes.public(q) for q in rows], through)}
