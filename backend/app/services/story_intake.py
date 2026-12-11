"""Story Intelligence intake (Source Intelligence spec §11): consumes chapter.ingested / chapter.revised.

Only validated, authorized originals become `ready`. Each row records which RU/EN translation queues the
chapter may enter according to the current rights; unknown rights never allow translation. A newer revision
supersedes older, unconsumed intake rows and lists the affected block IDs so downstream artefacts
(translations, glossary, summaries, facts, audio) aligned to those blocks can be invalidated.
Phase 3 (Story Intelligence) reads `ready` rows from this queue.
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Novel, OutboxEvent, Source, SourceChapter, StoryIntake
from app.models.base import utcnow
from app.services import rights
from app.services.outbox import consumer
from app.services.sources import policy
from app.services.sources.revisions import validation_state

CONSUMER = "story_intelligence.intake"


def evaluate(db: Session, chapter: SourceChapter) -> tuple[str, str | None, dict]:
    novel = db.get(Novel, chapter.novel_id)
    source = db.get(Source, novel.source_id) if novel.source_id else None
    ready = {loc: rights.check(db, novel.id, locale=loc).allowed for loc in rights.LOCALES}
    if source is not None and source.work_rights_required:
        d = policy.work_text_rights(db, novel.id)
        if not d.allowed:
            return "blocked_rights", "; ".join(d.reasons), {k: False for k in ready}
    state = validation_state(chapter)
    chapter.validation_state = state
    if state != "valid":  # needs_review, rejected or invalid: Story Intelligence does not consume it
        return "needs_review", f"validation {state}: {', '.join(chapter.anomalies or []) or chapter.status}", \
            {k: False for k in ready}
    return "ready", None, ready


@consumer(CONSUMER, "chapter.ingested", "chapter.revised")
def handle(db: Session, ev: OutboxEvent) -> None:
    p = ev.payload
    chapter = db.get(SourceChapter, uuid.UUID(p["chapter_id"]))
    if chapter is None:
        return  # chapter deleted since: nothing to hand over
    revision = int(p["revision"])
    if p.get("reordered"):  # same text, new position: open rows move and need a spoiler-boundary review
        for row in db.scalars(select(StoryIntake).where(StoryIntake.chapter_id == chapter.id,
                                                        StoryIntake.status.in_(("ready", "needs_review",
                                                                                "blocked_rights")))).all():
            row.sequence = int(p["reordered"]["to"])
            row.spoiler_review_required = True
        return
    if db.scalar(select(StoryIntake.id).where(StoryIntake.chapter_id == chapter.id,
                                              StoryIntake.revision == revision)):
        return
    status, reason, ready = evaluate(db, chapter)
    if revision < chapter.current_revision:
        status, reason = "superseded", f"revision {chapter.current_revision} already exists"
    for old in db.scalars(select(StoryIntake).where(StoryIntake.chapter_id == chapter.id,
                                                    StoryIntake.revision < revision,
                                                    StoryIntake.status.in_(("ready", "needs_review",
                                                                            "blocked_rights")))).all():
        old.status, old.reason = "superseded", f"replaced by revision {revision}"
    db.add(StoryIntake(id=uuid.uuid4(), novel_id=chapter.novel_id, chapter_id=chapter.id, revision=revision,
                       sequence=chapter.sequence, status=status, reason=reason,
                       changed_block_ids=list(p.get("changed_block_ids") or []),
                       removed_block_ids=list(p.get("removed_block_ids") or []), translation_ready=ready,
                       event_id=ev.event_id, created_at=utcnow()))


def reevaluate_novel(db: Session, novel_id) -> int:
    """Re-check open intake rows after rights or validation changes. Returns rows changed."""
    changed = 0
    rows = db.scalars(select(StoryIntake).where(StoryIntake.novel_id == novel_id,
                                                StoryIntake.status.in_(("ready", "needs_review", "blocked_rights"))))
    for row in rows.all():
        ch = db.get(SourceChapter, row.chapter_id)
        if ch is None or ch.current_revision != row.revision:
            continue
        status, reason, ready = evaluate(db, ch)
        if (status, reason, ready) != (row.status, row.reason, row.translation_ready):
            row.status, row.reason, row.translation_ready = status, reason, ready
            changed += 1
    return changed
