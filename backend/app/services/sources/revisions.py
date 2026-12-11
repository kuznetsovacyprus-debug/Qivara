"""Chapter revisions with stable semantic block IDs (Source Intelligence spec §6, §7).

Each paragraph of the original text is a block. A block keeps its ID across revisions while it is unchanged
or replaced 1:1 in place (an edit), so translations, glossary hits, facts and audio aligned to a block can be
invalidated precisely. New paragraphs get new IDs; deleted paragraphs are recorded as removed.
IDs are uuid5(chapter_id, "<revision>:<index>") at the revision that introduced the block: deterministic and
reproducible, shared with the translation system.
"""
import difflib
import hashlib
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Novel, Source, SourceChapter, SourceRevision
from app.models.base import utcnow
from app.services import outbox
from app.services.sources.extract import checksum


def _sha(p: str) -> str:
    return hashlib.sha256(p.encode("utf-8")).hexdigest()


def new_block_id(chapter_id, revision: int, index: int) -> str:
    return str(uuid.uuid5(uuid.UUID(str(chapter_id)), f"{revision}:{index}"))


def align_blocks(chapter_id, revision: int, paragraphs: list[str], prev_blocks: list[dict] | None) -> dict:
    """Return {"blocks": [{block_id, sha256, index}], "changed": [...], "added": [...], "removed": [...]}.

    `changed` holds IDs whose text changed in place; `added` new IDs; `removed` IDs that disappeared.
    """
    new_sha = [_sha(p) for p in paragraphs]
    if not prev_blocks:
        blocks = [{"block_id": new_block_id(chapter_id, revision, i), "sha256": h, "index": i}
                  for i, h in enumerate(new_sha)]
        return {"blocks": blocks, "changed": [], "added": [], "removed": []}
    old_sha = [b["sha256"] for b in prev_blocks]
    ids: list[str | None] = [None] * len(new_sha)
    changed, added, removed = [], [], []
    sm = difflib.SequenceMatcher(a=old_sha, b=new_sha, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ids[j1 + k] = prev_blocks[i1 + k]["block_id"]
        elif tag == "replace":
            pairs = min(i2 - i1, j2 - j1)  # edited in place: keep identity, mark changed
            for k in range(pairs):
                ids[j1 + k] = prev_blocks[i1 + k]["block_id"]
                changed.append(prev_blocks[i1 + k]["block_id"])
            for k in range(pairs, j2 - j1):
                ids[j1 + k] = new_block_id(chapter_id, revision, j1 + k)
                added.append(ids[j1 + k])
            removed.extend(b["block_id"] for b in prev_blocks[i1 + pairs:i2])
        elif tag == "insert":
            for k in range(j2 - j1):
                ids[j1 + k] = new_block_id(chapter_id, revision, j1 + k)
                added.append(ids[j1 + k])
        elif tag == "delete":
            removed.extend(b["block_id"] for b in prev_blocks[i1:i2])
    blocks = [{"block_id": ids[i], "sha256": h, "index": i} for i, h in enumerate(new_sha)]
    return {"blocks": blocks, "changed": changed, "added": added, "removed": removed}


def previous_revision(db: Session, chapter: SourceChapter) -> SourceRevision | None:
    if chapter.current_revision <= 0:
        return None
    return db.scalar(select(SourceRevision).where(SourceRevision.chapter_id == chapter.id,
                                                  SourceRevision.revision == chapter.current_revision))


def create_revision(db: Session, chapter: SourceChapter, *, paragraphs: list[str], title: str | None, reason: str,
                    source_urls: list[str], evidence: dict, raw_sha256: str | None = None,
                    raw_html_gz: bytes | None = None, adapter=None, diff_summary: dict | None = None) -> SourceRevision:
    prev = previous_revision(db, chapter)
    rev_no = chapter.current_revision + 1
    al = align_blocks(chapter.id, rev_no, paragraphs, (prev.blocks or None) if prev else None)
    if prev is not None and not prev.blocks:  # legacy revision without blocks: all blocks are new
        al["removed"] = []
    text = "\n".join(paragraphs)
    rev = SourceRevision(
        chapter_id=chapter.id, novel_id=chapter.novel_id, revision=rev_no, created_at=utcnow(), title_zh=title,
        content_text=text, paragraphs=paragraphs, checksum=checksum(paragraphs), char_count=len(text),
        source_urls=source_urls, adapter_id=adapter.id if adapter else None,
        adapter_version=adapter.version if adapter else None, reason=reason, diff_summary=diff_summary,
        raw_html_gz=raw_html_gz, raw_sha256=raw_sha256, blocks=al["blocks"],
        changed_block_ids=al["changed"] + al["added"], removed_block_ids=al["removed"], evidence=evidence,
    )
    db.add(rev)
    chapter.current_revision = rev_no
    chapter.checksum = rev.checksum
    chapter.char_count = rev.char_count
    return rev


VALIDATION_BLOCKING = {"empty", "too_short", "continuation_missing", "abnormally_short", "duplicate_content",
                       "access_restricted", "pagination_limit", "error_page", "unexpected_language",
                       "repeated_text"}


def validation_state(chapter: SourceChapter) -> str:
    """valid | needs_review | rejected | invalid. A manual review decision applies to one revision only."""
    marks = set(chapter.anomalies or [])
    if f"review_rejected:r{chapter.current_revision}" in marks:
        return "rejected"
    if chapter.status not in ("fetched", "incomplete"):
        return "invalid"
    if f"review_approved:r{chapter.current_revision}" in marks:
        return "valid"
    return "needs_review" if marks & VALIDATION_BLOCKING or chapter.status == "incomplete" else "valid"


def emit_chapter_event(db: Session, chapter: SourceChapter, rev: SourceRevision, extra: dict | None = None) -> None:
    """chapter.ingested for the first revision, chapter.revised afterwards. Metadata only, never text.
    `extra` (e.g. a reorder notice) forces chapter.revised: downstream must re-check spoiler boundaries."""
    from app.services import rights
    from app.services.sources import policy

    novel = db.get(Novel, chapter.novel_id)
    source = db.get(Source, novel.source_id) if novel.source_id else None
    chapter.validation_state = validation_state(chapter)
    ingest_ok = (policy.work_text_rights(db, novel.id).allowed if source is None or source.work_rights_required
                 else True)
    payload = {
        "novel_id": str(novel.id), "chapter_id": str(chapter.id), "sequence": chapter.sequence,
        "order_key": chapter.order_key, "chapter_number": chapter.chapter_number, "revision": rev.revision,
        "checksum": rev.checksum, "char_count": rev.char_count, "block_count": len(rev.blocks or []),
        "changed_block_ids": list(rev.changed_block_ids or []), "removed_block_ids": list(rev.removed_block_ids or []),
        "validation_state": chapter.validation_state, "anomalies": list(chapter.anomalies or []),
        "provenance": {"source_id": str(source.id) if source else None,
                       "source_kind": source.source_kind if source else "file",
                       "source_urls": list(rev.source_urls or []), "adapter_version": rev.adapter_version,
                       "retrieved_at": rev.created_at.isoformat(), "reason": rev.reason,
                       "evidence_ref": (rev.evidence or {}).get("evidence_ref")},
        "rights_state": {"text_ingestion": ingest_ok,
                         **{loc: rights.check(db, novel.id, locale=loc).allowed for loc in rights.LOCALES}},
    }
    etype = "chapter.ingested" if rev.revision == 1 and not extra else "chapter.revised"
    outbox.emit(db, etype, "chapter", chapter.id, {**payload, **(extra or {})})


def emit_reorder_event(db: Session, chapter: SourceChapter, old_sequence: int, new_sequence: int) -> None:
    rev = db.scalar(select(SourceRevision).where(SourceRevision.chapter_id == chapter.id,
                                                 SourceRevision.revision == chapter.current_revision))
    if rev is not None:
        emit_chapter_event(db, chapter, rev, {"reordered": {"from": old_sequence, "to": new_sequence},
                                              "spoiler_review_required": True})
