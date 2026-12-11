"""Illustration Engine inside the Factory pipeline. Text and translation never wait for it: everything here is
asynchronous and only adds images to chapters as they become ready."""
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.models import (
    ContentCluster,
    DramaAdaptation,
    IllustrationProfile,
    IllustrationSlot,
    MediaRef,
    SourceChapter,
    UsageLedger,
)
from app.services import settings_store
from app.services.illustration import analysis, bible, discovery, generation, matching, planner


def enabled(db: Session) -> bool:
    return bool(settings_store.get(db, "illustration_enabled"))


def ensure_profile(db: Session, novel_id, cluster: ContentCluster | None, *, adapted: bool, by: str) -> IllustrationProfile:
    prof = db.get(IllustrationProfile, novel_id)
    if prof is None:
        key = "illustration_default_mode_adapted" if adapted else "illustration_default_mode_other"
        prof = IllustrationProfile(novel_id=novel_id, cluster_id=cluster.id if cluster else None,
                                   mode=settings_store.get(db, key) or "text_only", frequency="key_events",
                                   custom_chapters=[], max_per_chapter=2, key_chapter_max=4,
                                   target_collection_size=int(settings_store.get(db, "illustration_target_images_per_drama") or 200),
                                   budget_usd=Decimal(0), style_bible={}, style_bible_version=0,
                                   planned_through_sequence=0, updated_by=by)
        db.add(prof)
        db.flush()
    elif adapted and prof.mode == settings_store.get(db, "illustration_default_mode_other") and prof.updated_by == "illustration":
        prof.mode = settings_store.get(db, "illustration_default_mode_adapted") or "stills_first"  # never overrides an editor
    if cluster is not None and prof.cluster_id is None:
        prof.cluster_id = cluster.id
    return prof


def on_link_confirmed(db: Session, c: ContentCluster, d: DramaAdaptation, *, by: str) -> dict:
    """Step 12 of Adaptation-First: visual discovery, character and location collections, plan, estimate."""
    if not enabled(db):
        return {"skipped": "illustration disabled"}
    out: dict = {"discovery": discovery.start(db, c, d, by=by)}
    # link stills Drama already sent for this drama to the work
    for ref in db.scalars(select(MediaRef).where(MediaRef.drama_id == d.external_ref, MediaRef.cluster_id.is_(None))).all():
        ref.cluster_id, ref.novel_id = c.id, c.novel_id
    if c.novel_id:
        prof = ensure_profile(db, c.novel_id, c, adapted=True, by="illustration")
        out["profile"] = {"mode": prof.mode, "frequency": prof.frequency}
        out["characters_added"] = bible.ensure_characters(db, c.novel_id, by)
        out["estimate"] = estimate(db, c.novel_id)
    return out


def _route_unit(db: Session, task: str, tin: int, tout: int):
    from app.services.adaptation.premiere import _route_price

    p = _route_price(db, task)
    if p is None:
        return None, f"no AI route for {task}"
    pin, pout, name = p
    return (Decimal(tin) * pin + Decimal(tout) * pout) / Decimal(1_000_000), name


def _measured(db: Session, novel_id, task: str):
    rows = db.execute(select(func.avg(UsageLedger.actual_cost), func.count()).where(
        UsageLedger.novel_id == novel_id, UsageLedger.task_type == task, UsageLedger.status == "settled")).one()
    return (Decimal(rows[0]), rows[1]) if rows[1] >= 3 else (None, rows[1])


def estimate(db: Session, novel_id) -> dict:
    """Preliminary illustration estimate: measured averages when there are enough calls, otherwise route prices.
    Unknown parts are reported as unknown, never guessed."""
    prof = db.get(IllustrationProfile, novel_id)
    n_ch, chars = db.execute(select(func.count(), func.coalesce(func.avg(SourceChapter.char_count), 0))
                             .where(SourceChapter.novel_id == novel_id)).one()
    chars = int(chars or 3000)
    sel = sum(1 for s in range(1, (n_ch or 0) + 1) if prof and planner.frequency_selects(prof, s))
    out: dict = {"chapters": n_ch, "chapters_planned_by_frequency": sel, "parts": {}}
    m, cnt = _measured(db, novel_id, "illustration_planning")
    unit, basis = (m, f"measured over {cnt} chapters") if m is not None else _route_unit(
        db, "illustration_planning", int(chars * 1.05) + 1500, 1500)
    out["parts"]["planning"] = {"per_chapter": float(unit) if unit is not None else None, "basis": basis,
                                "total": float(unit * sel) if unit is not None else None}
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    pending = db.scalar(select(func.count()).select_from(MediaRef).where(
        MediaRef.cluster_id == c.id, MediaRef.analysis.is_(None), MediaRef.lifecycle != "rejected")) if c else 0
    target = prof.target_collection_size if prof else 200
    m, cnt = _measured(db, novel_id, "image_analysis")
    unit, basis = (m, f"measured over {cnt} images") if m is not None else _route_unit(db, "image_analysis", 1800, 800)
    imgs = max(pending or 0, 0) or target
    out["parts"]["image_analysis"] = {"per_image": float(unit) if unit is not None else None, "basis": basis,
                                      "images": imgs, "images_basis": "waiting in library" if pending else "collection target",
                                      "total": float(unit * imgs) if unit is not None else None}
    slots_expected = None
    have = db.scalar(select(func.count()).select_from(IllustrationSlot).where(IllustrationSlot.novel_id == novel_id))
    planned_ch = prof.planned_through_sequence if prof else 0
    if have and planned_ch:
        slots_expected = round(have / planned_ch * sel)
    gen_note = "upper bound: every planned place generated" if prof and prof.mode in generation.GEN_MODES else \
        "mode does not allow AI art"
    per_image = _gen_price(db, prof)
    out["parts"]["generation"] = {"per_image": per_image, "places_expected": slots_expected,
                                  "places_basis": "measured planning density" if slots_expected is not None else
                                  "unknown until the first chapters are planned",
                                  "upper_bound": (per_image * slots_expected) if (per_image is not None and slots_expected
                                                                                 and prof.mode in generation.GEN_MODES) else None,
                                  "note": gen_note}
    known = [v.get("total") for v in out["parts"].values() if v.get("total") is not None]
    out["known_total"] = round(sum(known), 4) if known else None
    out["budget_usd"] = float(prof.budget_usd) if prof else 0.0
    return out


def _gen_price(db: Session, prof: IllustrationProfile | None) -> float | None:
    from app.models import AIModel, AITaskRoute

    mid = prof.generation_model_id if prof else None
    if mid is None:
        r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == "image_generation"))
        mid = r.primary_model_id if r else None
    m = db.get(AIModel, mid) if mid else None
    if m is None:
        return None
    rules = m.price_rules or {}
    size = settings_store.get(db, "illustration_image_size") or ""
    v = (rules.get("per_image_by_size") or {}).get(size) or rules.get("per_image")
    return float(v) if v is not None else None


def tick(db: Session) -> dict:
    """Scheduler: retry unsent searches, analyse, plan, match, generate (each bounded per tick)."""
    if not enabled(db):
        return {"skipped": "disabled"}
    out = {"searches_sent": discovery.retry_failed(db)}
    for name, fn in (("analysis", analysis.tick), ("planning", planner.tick), ("matching", matching.tick),
                     ("generation", generation.tick)):
        try:
            with db.begin_nested():
                out[name] = fn(db)
        except FactoryError as e:
            out[name] = {"error": e.code}
    return out
