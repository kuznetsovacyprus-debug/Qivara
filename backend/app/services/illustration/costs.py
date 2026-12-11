"""Illustration spend per novel and per collection, and the budget gate for paid illustration work.

Every paid call goes through the AI router (global budgets, ledger, live-call switch). On top of that, paid
illustration work for a novel runs only while that novel's illustration budget (and its collections' budgets)
has money left. A budget of 0 means: no paid illustration work for this novel.
"""
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ProviderError
from app.models import (
    Collection,
    CollectionItem,
    ContentCluster,
    IllustrationProfile,
    IllustrationSlot,
    MediaRef,
    UsageLedger,
    VisualSearchRequest,
)
from app.services import settings_store

TASKS = ("image_analysis", "illustration_planning", "image_generation", "embedding", "visual_bible", "book_design",
         "quote_selection")


class IllustrationBudgetExceeded(ProviderError):
    def __init__(self, msg: str):
        super().__init__(msg, code="illustration_budget")


def route_is_free(db: Session, task_type: str, model_id=None) -> bool:
    """True when every model the call could use is the labelled mock provider (no money is spent)."""
    from app.models import AIModel, AIProvider
    from app.services.ai.router import _candidates

    try:
        if model_id:
            m = db.get(AIModel, model_id)
            pairs = [(m, db.get(AIProvider, m.provider_id))] if m else []
        else:
            _, pairs = _candidates(db, task_type)
    except ProviderError:
        return False
    from app.services.ai.providers import ADAPTERS

    return bool(pairs) and all(ADAPTERS.get(p.kind) is not None and ADAPTERS[p.kind].is_mock for _, p in pairs)


def ai_spent(db: Session, novel_ids, tasks=TASKS) -> dict:
    rows = db.execute(select(UsageLedger.task_type, func.coalesce(func.sum(UsageLedger.actual_cost), 0),
                             func.count()).where(UsageLedger.novel_id.in_(list(novel_ids)),
                                                 UsageLedger.task_type.in_(tasks),
                                                 UsageLedger.status == "settled")
                      .group_by(UsageLedger.task_type)).all() if novel_ids else []
    return {t: {"cost": Decimal(c), "calls": n} for t, c, n in rows}


def search_spent(db: Session, cluster_ids) -> Decimal:
    if not cluster_ids:
        return Decimal(0)
    return Decimal(db.scalar(select(func.coalesce(func.sum(VisualSearchRequest.cost), 0))
                             .where(VisualSearchRequest.cluster_id.in_(list(cluster_ids)))) or 0)


def novel_total(db: Session, novel_id) -> Decimal:
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    ai = sum((v["cost"] for v in ai_spent(db, [novel_id]).values()), Decimal(0))
    return ai + search_spent(db, [c.id] if c else [])


def check(db: Session, novel_id, task_type: str, model_id=None) -> None:
    """Raise IllustrationBudgetExceeded unless paid work for this novel may run now."""
    if route_is_free(db, task_type, model_id):
        return
    prof = db.get(IllustrationProfile, novel_id)
    budget = Decimal(prof.budget_usd if prof else 0)
    spent = novel_total(db, novel_id)
    if budget <= 0:
        raise IllustrationBudgetExceeded("no illustration budget set for this novel (paid work is off)")
    if spent >= budget:
        raise IllustrationBudgetExceeded(f"illustration budget used: {spent:.4f} of {budget:.4f} USD")
    caps = settings_store.get(db, "illustration_collection_budgets") or {}
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    if c is None or not caps:
        return
    for col in db.scalars(select(Collection).join(CollectionItem, CollectionItem.collection_id == Collection.id)
                          .where(CollectionItem.cluster_id == c.id)).all():
        cap = caps.get(col.slug)
        if cap is None:
            continue
        if collection_total(db, col) >= Decimal(str(cap)):
            raise IllustrationBudgetExceeded(f"collection {col.slug} illustration budget used ({cap} USD)")


def collection_total(db: Session, col: Collection) -> Decimal:
    cids = db.scalars(select(CollectionItem.cluster_id).where(CollectionItem.collection_id == col.id)).all()
    nids = [n for n in db.scalars(select(ContentCluster.novel_id).where(ContentCluster.id.in_(cids))).all() if n]
    ai = sum((v["cost"] for v in ai_spent(db, nids).values()), Decimal(0))
    return ai + search_spent(db, cids)


def report(db: Session, novel_id) -> dict:
    c = db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    refs = db.scalars(select(MediaRef).where(MediaRef.novel_id == novel_id)).all()
    ai = ai_spent(db, [novel_id])
    slots = db.scalars(select(IllustrationSlot).where(IllustrationSlot.novel_id == novel_id)).all()
    used = [s for s in slots if s.media_ref_id and s.status in ("approved", "published")]
    used_refs = {s.media_ref_id for s in used}
    by_id = {r.id: r for r in refs}
    stills_used = sum(1 for i in used_refs if by_id.get(i) and by_id[i].origin != "generated")
    generated = [r for r in refs if r.origin == "generated"]
    gen_cost = ai.get("image_generation", {}).get("cost", Decimal(0))
    per_image = (gen_cost / len(generated)) if generated else None
    stored = sum((r.bytes or 0) for r in refs if r.storage_key)
    price = Decimal(str(settings_store.get(db, "illustration_storage_price_gb_month") or 0))
    storage_month = price * Decimal(stored) / Decimal(1024 ** 3)
    search = search_spent(db, [c.id] if c else [])
    total = sum((v["cost"] for v in ai.values()), Decimal(0)) + search
    prof = db.get(IllustrationProfile, novel_id)
    return {
        "images_found": sum(1 for r in refs if r.origin != "generated"),
        "images_analyzed": sum(1 for r in refs if r.analysis),
        "stills_used": stills_used,
        "ai_generations": len(generated),
        "cost_search": float(search),
        "cost_analysis": float(ai.get("image_analysis", {}).get("cost", 0) + ai.get("embedding", {}).get("cost", 0)),
        "cost_planning": float(ai.get("illustration_planning", {}).get("cost", 0)
                               + ai.get("visual_bible", {}).get("cost", 0)),
        "cost_generation": float(gen_cost),
        "storage_bytes": stored,
        "cost_storage_month": float(storage_month),
        "total": float(total),
        # saving = stills placed instead of generated, valued at this novel's measured price per generated image
        "generation_saving": float(per_image * stills_used) if per_image is not None else None,
        "generation_saving_basis": "measured price per generated image" if per_image is not None else
        "no generated image yet to measure a price",
        "budget_usd": float(prof.budget_usd) if prof else 0.0,
        "budget_left": float(Decimal(prof.budget_usd) - total) if prof else 0.0,
    }
