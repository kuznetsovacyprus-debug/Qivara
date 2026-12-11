"""Chapter Presentation Package: one language-neutral package per chapter (banner, image placements, scene
separators, characters and places met, quotes, navigation), keyed by stable block ids. Visual parts are
optional and never hold back the text."""
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ChapterPresentation,
    Edition,
    EditionAsset,
    Entity,
    EntityMention,
    QuoteCard,
    SourceChapter,
)
from app.models.base import utcnow
from app.services import outbox
from app.services.edition import assets, quotes
from app.services.illustration import placement


def build(db: Session, ch: SourceChapter, *, emit: bool = True) -> ChapterPresentation:
    cp = db.get(ChapterPresentation, ch.id)
    if cp is None:
        cp = ChapterPresentation(chapter_id=ch.id, novel_id=ch.novel_id, separators=[], package={}, version=0)
        db.add(cp)
    ed = db.scalar(select(Edition).where(Edition.novel_id == ch.novel_id))
    banner = None
    if ed is not None:
        a = db.scalar(select(EditionAsset).where(EditionAsset.edition_id == ed.id, EditionAsset.role == "chapter_banner",
                                                 EditionAsset.chapter_id == ch.id, EditionAsset.status == "approved"))
        banner = assets.public(db, a) if a else None
    ids = set(db.scalars(select(EntityMention.entity_id).where(EntityMention.chapter_id == ch.id,
                                                               EntityMention.stale.is_(False),
                                                               EntityMention.entity_id.isnot(None))).all())
    ents = db.scalars(select(Entity).where(Entity.id.in_(list(ids)), Entity.status == "active",
                                           Entity.first_sequence <= ch.sequence)).all() if ids else []
    prev = db.scalar(select(SourceChapter.id).where(SourceChapter.novel_id == ch.novel_id,
                                                    SourceChapter.sequence < ch.sequence)
                     .order_by(SourceChapter.sequence.desc()).limit(1))
    nxt = db.scalar(select(SourceChapter.id).where(SourceChapter.novel_id == ch.novel_id,
                                                   SourceChapter.sequence > ch.sequence)
                    .order_by(SourceChapter.sequence).limit(1))
    pkg = {"chapter_id": str(ch.id), "novel_id": str(ch.novel_id), "sequence": ch.sequence, "title_zh": ch.title_zh,
           "source_revision": ch.current_revision, "banner": banner,
           "placements": placement.chapter_placements(db, ch.id),
           "separators": cp.separators or [],
           "characters": [str(e.id) for e in ents if e.kind == "character"],
           "locations": [str(e.id) for e in ents if e.kind in ("place", "location")],
           "quotes": [quotes.public(q) for q in db.scalars(select(QuoteCard).where(QuoteCard.chapter_id == ch.id,
                                                                                    QuoteCard.status == "approved")).all()],
           "prev_chapter_id": str(prev) if prev else None, "next_chapter_id": str(nxt) if nxt else None}
    digest = hashlib.sha256(json.dumps(pkg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if digest != cp.package_sha256:
        cp.package, cp.package_sha256, cp.version, cp.built_at = pkg, digest, (cp.version or 0) + 1, utcnow()
        cp.source_revision = ch.current_revision
        if emit:
            outbox.emit(db, "chapter.presentation.upserted", "source_chapter", ch.id, {"version": cp.version, **pkg})
    return cp
