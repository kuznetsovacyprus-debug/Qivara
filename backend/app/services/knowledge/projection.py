"""Spoiler-safe knowledge projection (STORY_INTELLIGENCE.md, "Серверная политика доступа").

`knowledge_at` returns only what a reader at position (sequence, block_order) may know:
* entities the reader has met (first appearance at or before the cutoff), under a public name;
* approved, current facts revealed at or before the cutoff whose subject, object and evidence are all visible;
* per state predicate, the latest revealed version (flashbacks never override the present state), never a
  later change even if it is already recorded;
* aliases revealed by the cutoff (a secret identity only after its reveal).
Hidden entities and facts are absent, not counted and not hinted at. Unknown is not negation.
An unknown position inside a chapter means the end of the previous chapter.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Entity, EntityAlias, EntityLocalization, Fact
from app.services.knowledge.memory import state

INF = 10 ** 9


def cutoff(sequence: int, block_order: int | None) -> tuple[int, int]:
    if sequence <= 0:
        return (0, INF)  # guest before the start: nothing revealed
    if block_order is None:
        return (sequence - 1, INF)
    return (sequence, block_order)


def _le(pos: tuple[int, int], c: tuple[int, int]) -> bool:
    return pos <= c


def public_names(db: Session, entity_ids, locale: str) -> dict:
    rows = db.scalars(select(EntityLocalization).where(EntityLocalization.entity_id.in_(entity_ids),
                                                       EntityLocalization.locale == locale,
                                                       EntityLocalization.is_current.is_(True),
                                                       EntityLocalization.status == "locked")).all() if entity_ids else []
    return {r.entity_id: r for r in rows}


def knowledge_at(db: Session, novel_id, sequence: int, block_order: int | None = None, locale: str = "ru",
                 published_through: int | None = None) -> dict:
    """`published_through`: the last chapter published in this locale (the Website passes it); the cutoff
    never goes past it."""
    if published_through is not None:
        sequence = min(sequence, published_through + 1) if block_order is None else min(sequence, published_through)
    c = cutoff(sequence, block_order)
    ents = [e for e in db.scalars(select(Entity).where(Entity.novel_id == novel_id, Entity.status == "active")).all()
            if _le((e.first_sequence, e.first_block_order), c)]
    visible = {e.id: e for e in ents}
    names = public_names(db, list(visible), locale)
    facts = [f for f in db.scalars(select(Fact).where(Fact.novel_id == novel_id, Fact.is_current.is_(True),
                                                      Fact.review_status == "approved")).all()
             if _le((f.reveal_sequence, f.reveal_block_order), c)
             and f.subject_entity_id in visible
             and (f.object_entity_id is None or f.object_entity_id in visible)
             and all((e.get("sequence") or 0) <= c[0] for e in f.evidence or [])]
    # current state: latest revealed present-tense version per (subject, predicate)
    states: dict = {}
    for f in sorted((f for f in facts if f.is_state and f.narrative_mode == "present"),
                    key=lambda f: (f.reveal_sequence, f.reveal_block_order)):
        states[(f.subject_entity_id, f.predicate)] = f
    aliases: dict = {}
    for a in db.scalars(select(EntityAlias).where(EntityAlias.novel_id == novel_id,
                                                  EntityAlias.review_status == "approved")).all():
        if a.entity_id in visible and _le((a.reveal_sequence, a.reveal_block_order), c):
            aliases.setdefault(a.entity_id, []).append({"alias_zh": a.alias_zh, "kind": a.kind})

    def name(eid):
        loc = names.get(eid)
        if loc:
            return {"name": loc.canonical_name, "name_status": "locked"}
        return {"name": visible[eid].name_zh, "name_status": "original_fallback"}  # explicitly marked fallback

    out_entities = []
    for e in sorted(ents, key=lambda e: (e.first_sequence, e.first_block_order)):
        st = {}
        for (sid, pred), f in states.items():
            if sid == e.id:
                st[pred] = {"fact_id": str(f.fact_id), "since_sequence": f.reveal_sequence,
                            **({"entity_id": str(f.object_entity_id)} if f.object_entity_id else {"value": f.value})}
        out_entities.append({"entity_id": str(e.id), "kind": e.kind, **name(e.id), "gender": e.gender,
                             "first_sequence": e.first_sequence, "aliases": aliases.get(e.id, []), "state": st})
    out_facts = [{"fact_id": str(f.fact_id), "revision": f.revision, "subject_id": str(f.subject_entity_id),
                  "predicate": f.predicate, "object_id": str(f.object_entity_id) if f.object_entity_id else None,
                  "value": f.value, "narrative_mode": f.narrative_mode, "event_time": f.event_time,
                  "reveal_sequence": f.reveal_sequence, "reveal_block_id": f.reveal_block_id,
                  "evidence": [{"chapter_id": e.get("chapter_id"), "block_id": e.get("block_id")} for e in f.evidence or []]}
                 for f in sorted(facts, key=lambda f: (f.reveal_sequence, f.reveal_block_order))]
    ks = state(db, novel_id)
    return {"novel_id": str(novel_id), "locale": locale, "cutoff": {"sequence": c[0], "block_order": None if c[1] == INF else c[1]},
            "knowledge_revision": ks.knowledge_revision, "glossary_version": ks.glossary_version,
            "entities": out_entities, "facts": out_facts}

