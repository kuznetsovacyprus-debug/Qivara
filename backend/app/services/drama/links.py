"""Drama ↔ novel links (Drama Intelligence). Suggestions only: exact title equality creates a pending link
for human review; nothing is merged or approved automatically."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Drama, DramaAdaptation, DramaNovelLink
from app.services.drama.normalize import same_title


def suggest(db: Session) -> int:
    adaptations = db.scalars(select(DramaAdaptation)).all()
    created = 0
    for d in db.scalars(select(Drama)).all():
        for a in adaptations:
            hit = (same_title(d.title_ru, a.title_ru) or same_title(d.title_en, a.title_en)
                   or same_title(d.title_original, a.title_zh))
            if not hit:
                continue
            if db.scalar(select(DramaNovelLink).where(DramaNovelLink.drama_id == d.id,
                                                      DramaNovelLink.adaptation_id == a.id)):
                continue
            urls = [e.get("url") for e in (a.evidence or []) if isinstance(e, dict) and e.get("url")]
            db.add(DramaNovelLink(drama_id=d.id, adaptation_id=a.id, novel_id=a.novel_id,
                                  novel_title_zh=a.source_novel_title_zh, evidence_urls=urls,
                                  confidence=0.5, method="exact_title", review_status="pending"))
            created += 1
    db.flush()
    return created
