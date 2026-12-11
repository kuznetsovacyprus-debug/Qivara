"""Character, relationship and world collections of an edition, built from Story Intelligence (approved,
non-secret facts only). Everything carries spoiler_unlock_chapter so the Website never shows a reader more
than they have read."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CharacterVisual,
    Entity,
    EntityAlias,
    EntityLocalization,
    Fact,
    IllustrationSlot,
    MediaRef,
)
from app.services.illustration import media

REL_TYPES = {"parent_of": "family", "child_of": "family", "sibling_of": "family", "ally_of": "alliance",
             "enemy_of": "conflict", "master_of": "mentor", "disciple_of": "mentor"}
WORLD_KINDS = ("place", "location", "faction", "organization", "artifact", "technique", "clan", "sect", "country")


def _names(db: Session, eid) -> dict:
    out = {}
    for loc in db.scalars(select(EntityLocalization).where(EntityLocalization.entity_id == eid,
                                                           EntityLocalization.is_current.is_(True),
                                                           EntityLocalization.status == "locked")).all():
        out[loc.locale] = loc.canonical_name
    return out


def _facts(db: Session, novel_id) -> list[Fact]:
    return db.scalars(select(Fact).where(Fact.novel_id == novel_id, Fact.is_current.is_(True),
                                         Fact.review_status == "approved", Fact.hidden.is_(False))
                      .order_by(Fact.reveal_sequence)).all()


def characters(db: Session, novel_id) -> list[dict]:
    facts = _facts(db, novel_id)
    out = []
    for e in db.scalars(select(Entity).where(Entity.novel_id == novel_id, Entity.kind == "character",
                                             Entity.status == "active").order_by(Entity.first_sequence)).all():
        cv = db.get(CharacterVisual, e.id)
        names = _names(db, e.id)
        aliases = [{"alias_zh": a.alias_zh, "kind": a.kind, "spoiler_unlock_chapter": a.reveal_sequence}
                   for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id == e.id,
                                                                 EntityAlias.review_status == "approved")).all()]
        portraits = [m for m in (cv.portrait_media_ids or [])] if cv else []
        allowed = [p for p in portraits if (r := db.get(MediaRef, uuid.UUID(p))) is not None and media.rights_ok(r)[0]]
        out.append({"character_id": str(e.id), "name_zh": e.name_zh, "pinyin": e.pinyin, "name_en": names.get("en"),
                    "name_ru": names.get("ru"), "aliases": [a for a in aliases if a["kind"] != "title"],
                    "titles": [a for a in aliases if a["kind"] == "title"],
                    "facets": [{"predicate": f.predicate, "value": f.value, "spoiler_unlock_chapter": f.reveal_sequence,
                                "valid_to_chapter": f.valid_to_sequence}
                               for f in facts if f.subject_entity_id == e.id and f.object_entity_id is None],
                    "first_appearance_chapter": e.first_sequence, "spoiler_unlock_chapter": e.first_sequence,
                    "drama_character": cv.drama_character_zh if cv else None, "actor": cv.actor if cv else None,
                    "portrait_media_ids": allowed})
    return out


def relationship_graph(db: Session, novel_id) -> dict:
    ids = {e.id for e in db.scalars(select(Entity).where(Entity.novel_id == novel_id, Entity.kind == "character",
                                                         Entity.status == "active")).all()}
    edges: dict = {}
    for f in _facts(db, novel_id):
        t = REL_TYPES.get(f.predicate)
        if t is None or f.subject_entity_id not in ids or f.object_entity_id not in ids:
            continue
        key = (str(f.subject_entity_id), str(f.object_entity_id), t)
        e = edges.setdefault(key, {"from": key[0], "to": key[1], "type": t, "history": []})
        e["history"].append({"chapter": f.reveal_sequence, "state": f.predicate,
                             "until_chapter": f.valid_to_sequence})
    out = list(edges.values())
    for e in out:
        e["spoiler_unlock_chapter"] = min(h["chapter"] for h in e["history"])
    return {"nodes": [str(i) for i in ids], "edges": out}


def world(db: Session, novel_id) -> list[dict]:
    facts = _facts(db, novel_id)
    out = []
    for e in db.scalars(select(Entity).where(Entity.novel_id == novel_id, Entity.kind.in_(WORLD_KINDS),
                                             Entity.status == "active").order_by(Entity.first_sequence)).all():
        rel = [f for f in facts if f.subject_entity_id == e.id or f.object_entity_id == e.id]
        imgs = []
        for s in db.scalars(select(IllustrationSlot).where(IllustrationSlot.novel_id == novel_id,
                                                           IllustrationSlot.status.in_(("approved", "published")))).all():
            if (s.scene or {}).get("location") == e.name_zh and s.media_ref_id:
                imgs.append({"media_ref_id": str(s.media_ref_id), "spoiler_unlock_chapter": s.spoiler_unlock_chapter})
        names = _names(db, e.id)
        out.append({"entity_id": str(e.id), "kind": e.kind, "name_zh": e.name_zh, "name_en": names.get("en"),
                    "name_ru": names.get("ru"), "spoiler_unlock_chapter": e.first_sequence,
                    "facts": [{"predicate": f.predicate, "value": f.value, "subject": str(f.subject_entity_id),
                               "object": str(f.object_entity_id) if f.object_entity_id else None,
                               "spoiler_unlock_chapter": f.reveal_sequence} for f in rel],
                    "images": imgs})
    return out


def _prune(x, through: int):
    """Drop anything (at any depth) that unlocks after chapter `through`."""
    if isinstance(x, list):
        return [_prune(i, through) for i in x
                if not (isinstance(i, dict) and (i.get("spoiler_unlock_chapter") or 0) > through)]
    if isinstance(x, dict):
        return {k: _prune(v, through) for k, v in x.items()}
    return x


def for_reader(db: Session, novel_id, through: int | None) -> dict:
    chars, wld, g = characters(db, novel_id), world(db, novel_id), relationship_graph(db, novel_id)
    if through is None:
        return {"characters": chars, "world": wld, "relationships": g}
    chars, wld = _prune(chars, through), _prune(wld, through)
    edges = _prune(g["edges"], through)
    for e in edges:  # a relation that has changed shows only the states the reader has reached
        e["history"] = [h for h in e["history"] if (h.get("chapter") or 0) <= through]
    met = {c["character_id"] for c in chars}
    edges = [e for e in edges if e["from"] in met and e["to"] in met and e["history"]]
    return {"characters": chars, "world": wld, "relationships": {"nodes": [n for n in g["nodes"] if n in met],
                                                                  "edges": edges}}
