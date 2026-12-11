"""RU/EN glossary of entities and the Character Identity Lock (FACTORY_SPEC §5).

A localization is `proposed` (by a person, a rule or a model) or `locked` (approved by an editor). A locked
name is never replaced by a model proposal; changing it takes an explicit editor re-lock, which creates a new
version and bumps the glossary version. The identity lock for a chapter lists every mention, its entity and
the locked name; a chapter whose mentions are unresolved, ambiguous or lack a locked name is not ready for
translation in that locale.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import Entity, EntityLocalization, EntityMention, ReviewItem, SourceChapter
from app.models.base import utcnow
from app.services.knowledge.memory import review, state

LOCALES = ("ru", "en")


def current(db: Session, entity_id, locale: str) -> EntityLocalization | None:
    return db.scalar(select(EntityLocalization).where(EntityLocalization.entity_id == entity_id,
                                                      EntityLocalization.locale == locale,
                                                      EntityLocalization.is_current.is_(True)))


def propose(db: Session, entity_id, locale: str, name: str, by: str, origin: str = "manual",
            variants: list | None = None, declension: dict | None = None) -> EntityLocalization:
    if locale not in LOCALES:
        raise ValidationFailed("locale must be ru or en", code="invalid_locale")
    e = db.get(Entity, entity_id)
    if e is None:
        raise ValidationFailed("entity not found", code="not_found")
    cur = current(db, entity_id, locale)
    if cur is not None and cur.status == "locked":
        if origin != "manual":
            raise ValidationFailed("name is locked; a model or rule cannot change it", code="name_locked")
        raise ValidationFailed("name is locked; use relock to change it", code="name_locked")
    if cur is not None:
        cur.canonical_name, cur.variants, cur.declension, cur.origin = name, variants or [], declension or {}, origin
        return cur
    loc = EntityLocalization(novel_id=e.novel_id, entity_id=e.id, locale=locale, canonical_name=name,
                             variants=variants or [], declension=declension or {}, status="proposed", version=1,
                             is_current=True, origin=origin, created_at=utcnow())
    db.add(loc)
    db.flush()
    return loc


def lock(db: Session, entity_id, locale: str, by: str, name: str | None = None, variants: list | None = None,
         declension: dict | None = None) -> EntityLocalization:
    """Approve the current proposal, or (re)lock with a new name: a new version, glossary version + 1."""
    cur = current(db, entity_id, locale)
    e = db.get(Entity, entity_id)
    if e is None:
        raise ValidationFailed("entity not found", code="not_found")
    if cur is None and not name:
        raise ValidationFailed("no proposal to lock; give a name", code="name_required")
    if cur is not None and cur.status == "proposed" and (name is None or name == cur.canonical_name):
        loc = cur
    else:
        if cur is not None:
            cur.is_current = False
        loc = EntityLocalization(novel_id=e.novel_id, entity_id=e.id, locale=locale,
                                 canonical_name=name or cur.canonical_name,
                                 variants=variants if variants is not None else (cur.variants if cur else []),
                                 declension=declension if declension is not None else (cur.declension if cur else {}),
                                 version=(cur.version + 1) if cur else 1, is_current=True, origin="manual",
                                 created_at=utcnow())
        db.add(loc)
    if variants is not None:
        loc.variants = variants
    if declension is not None:
        loc.declension = declension
    loc.status, loc.approved_by, loc.approved_at = "locked", by, utcnow()
    ks = state(db, e.novel_id)
    ks.glossary_version += 1
    db.flush()
    return loc


def identity_lock(db: Session, chapter_id, locale: str) -> dict:
    """Context for translating one chapter: every mention with its entity and locked name, plus blockers."""
    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise ValidationFailed("chapter not found", code="not_found")
    mentions = db.scalars(select(EntityMention).where(EntityMention.chapter_id == ch.id,
                                                      EntityMention.source_revision == ch.current_revision,
                                                      EntityMention.stale.is_(False))
                          .order_by(EntityMention.block_order, EntityMention.start_cp)).all()
    blockers, items, names = [], [], {}
    for m in mentions:
        if m.entity_id is None:
            blockers.append({"kind": m.resolution, "surface": m.surface, "block_id": m.block_id})
            continue
        if m.entity_id not in names:
            loc = current(db, m.entity_id, locale)
            names[m.entity_id] = loc if loc is not None and loc.status == "locked" else None
            if names[m.entity_id] is None:
                e = db.get(Entity, m.entity_id)
                blockers.append({"kind": "name_not_locked", "entity_id": str(m.entity_id), "name_zh": e.name_zh})
        loc = names[m.entity_id]
        items.append({"block_id": m.block_id, "start_cp": m.start_cp, "end_cp": m.end_cp, "surface": m.surface,
                      "entity_id": str(m.entity_id), "name": loc.canonical_name if loc else None,
                      "variants": loc.variants if loc else [], "declension": loc.declension if loc else {}})
    ks = state(db, ch.novel_id)
    if blockers:
        open_item = db.scalar(select(ReviewItem).where(ReviewItem.novel_id == ch.novel_id, ReviewItem.kind == "new_name",
                                                       ReviewItem.chapter_id == ch.id, ReviewItem.status == "open",
                                                       ReviewItem.details["locale"].astext == locale))
        if open_item is None:
            review(db, ch.novel_id, "new_name", chapter_id=ch.id, details={"locale": locale, "blockers": blockers[:50]})
        else:
            open_item.details = {"locale": locale, "blockers": blockers[:50]}
    return {"chapter_id": str(ch.id), "locale": locale, "source_revision": ch.current_revision,
            "glossary_version": ks.glossary_version, "knowledge_revision": ks.knowledge_revision,
            "ready": not blockers, "blockers": blockers, "mentions": items}
