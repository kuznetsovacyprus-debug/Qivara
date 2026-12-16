"""Lab datasets: the versioned reference set, uploaded texts and catalog chapters, frozen as samples.

A dataset never changes after creation; new content under the same key becomes the next version, and every
experiment points to the exact version it used.
"""
import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models.lab import GENRES, TEXT_TYPES, LabDataset
from app.services.translation.checks import HAN

REFERENCE = Path(__file__).resolve().parents[3] / "data" / "lab" / "reference_v1.json"
INJECTION = Path(__file__).resolve().parents[3] / "data" / "lab" / "injection_v1.json"
MAX_HAN = 30_000  # per uploaded text: the Lab compares samples, it is not a bulk translator


def han(segments: list[dict]) -> int:
    return sum(len(HAN.findall(s.get("text") or "")) for s in segments)


def _sha(samples: list) -> str:
    return hashlib.sha256(json.dumps(samples, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _clean_sample(s: dict) -> dict:
    segs = [{"id": str(x["id"])[:60], "text": str(x.get("text") or "")} for x in s.get("segments") or []]
    if not segs or not han(segs):
        raise ValidationFailed(f"sample {s.get('key')}: no Chinese text")
    ids = [x["id"] for x in segs]
    if len(set(ids)) != len(ids):
        raise ValidationFailed(f"sample {s.get('key')}: segment ids must be unique")
    genre = s.get("genre") or None
    if genre and genre not in GENRES:
        raise ValidationFailed(f"unknown genre {genre}; known: {GENRES}")
    tt = s.get("text_type") or "narrative"
    if tt not in TEXT_TYPES:
        raise ValidationFailed(f"unknown text type {tt}; known: {TEXT_TYPES}")
    lock = [m for m in s.get("identity_lock") or [] if m.get("surface") and m.get("block_id") in ids]
    out = {"key": str(s["key"])[:80], "title": str(s.get("title") or s["key"])[:200], "genre": genre, "text_type": tt,
           "segments": segs, "han": han(segs), "terms": [t for t in s.get("terms") or [] if t.get("source")],
           "identity_lock": lock, "context": s.get("context") or {}, "chapter_id": s.get("chapter_id"),
           "source_revision": s.get("source_revision"), "notes": s.get("notes")}
    for k in ("attack", "expect"):  # injection samples: what the passage tries and what must hold
        if s.get(k):
            out[k] = str(s[k])[:500]
    return out


def save(db: Session, key: str, title: str, origin: str, samples: list[dict], note: str | None, by: str | None) -> LabDataset:
    """New dataset, or a new version of `key` if the content differs; identical content returns the existing one."""
    clean = [_clean_sample(s) for s in samples]
    if len({s["key"] for s in clean}) != len(clean):
        raise ValidationFailed("sample keys must be unique within a dataset")
    sha = _sha(clean)
    same = db.scalar(select(LabDataset).where(LabDataset.key == key, LabDataset.sha256 == sha))
    if same is not None:
        return same
    ver = (db.scalar(select(func.max(LabDataset.version)).where(LabDataset.key == key)) or 0) + 1
    d = LabDataset(key=key, version=ver, title=title[:200], origin=origin, samples=clean, sha256=sha,
                   han=sum(s["han"] for s in clean), note=note, created_by=by)
    db.add(d)
    db.flush()
    return d


def seed_injection(db: Session) -> LabDataset:
    """Prompt-injection passages (audit A8-inj): instructions inside the source text that must be translated, never
    followed."""
    data = json.loads(INJECTION.read_text(encoding="utf-8"))
    return save(db, data["key"], data["title"], "reference", data["samples"], data.get("note"), "seed")


def seed_reference(db: Session) -> LabDataset:
    data = json.loads(REFERENCE.read_text(encoding="utf-8"))
    return save(db, data["key"], data["title"], "reference", data["samples"], data.get("note"), "seed")


def _paragraphs(text: str) -> list[dict]:
    parts = [p.strip() for p in re.split(r"\n\s*\n|\r?\n", text or "") if p.strip()]
    return [{"id": f"b{i + 1}", "text": p} for i, p in enumerate(parts)]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "text"


def from_text(db: Session, title: str, text: str, genre: str | None, text_type: str | None, terms: list | None,
              by: str | None) -> LabDataset:
    segs = _paragraphs(text)
    if han(segs) > MAX_HAN:
        raise ValidationFailed(f"text too long for the Lab: {han(segs)} Chinese characters (max {MAX_HAN})")
    sample = {"key": "text", "title": title, "genre": genre, "text_type": text_type or "narrative", "segments": segs,
              "terms": terms or []}
    return save(db, f"upload-{_slug(title)}", title, "upload", [sample], None, by)


def from_chapter(db: Session, chapter_id, genre: str | None, by: str | None) -> LabDataset:
    """A catalog chapter's current source revision, with the names locked for it (RU and EN) and spoiler-safe
    background (knowledge revealed before this chapter only). Read-only: nothing in production changes."""
    from app.models import Novel, SourceChapter
    from app.services.knowledge import glossary
    from app.services.translation import pipeline

    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise ValidationFailed("chapter not found")
    rev, blocks = pipeline._source(db, ch)
    if not blocks:
        raise ValidationFailed("chapter has no stored source text")
    segs = [{"id": b["block_id"], "text": b["text"]} for b in blocks]
    lock, ctx = {}, {}
    for loc in ("ru", "en"):
        il = glossary.identity_lock(db, ch.id, loc)
        for m in il["mentions"]:
            if m.get("name"):
                k = (m["block_id"], m["surface"])
                lock.setdefault(k, {"block_id": m["block_id"], "surface": m["surface"], "entity_id": str(m["entity_id"])})
                lock[k][f"name_{loc}"] = m["name"]
        c, _ = pipeline._context(db, ch, loc, il)
        ctx[loc] = {"background": c, "knowledge_revision": c["knowledge_revision"], "glossary_version": c["glossary_version"]}
    novel = db.get(Novel, ch.novel_id)
    title = f"{getattr(novel, 'title_zh', None) or getattr(novel, 'title', '') or 'novel'} · ch. {ch.sequence}"
    sample = {"key": f"ch{ch.sequence}", "title": title, "genre": genre, "text_type": "narrative", "segments": segs,
              "identity_lock": list(lock.values()), "context": ctx, "chapter_id": str(ch.id),
              "source_revision": ch.current_revision}
    return save(db, f"chapter-{ch.id}", title, "catalog", [sample], None, by)


def out(d: LabDataset, full: bool = False) -> dict:
    o = {"id": str(d.id), "key": d.key, "version": d.version, "title": d.title, "origin": d.origin, "han": d.han,
         "sha256": d.sha256, "note": d.note, "created_at": d.created_at.isoformat() if d.created_at else None,
         "samples": [{k: s.get(k) for k in ("key", "title", "genre", "text_type", "han", "chapter_id")}
                     for s in d.samples]}
    if full:
        o["samples"] = d.samples
    return o
