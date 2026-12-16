"""Domain Profiles. Only LITERARY is implemented; the others are reserved names (docs/TRANSLATION_ROADMAP.md).

A profile supplies what is specific to a kind of text: style instructions, expected answer length per language
pair, chunk size, terminology and background context. The engine itself (segments, adapters, checks, jobs) knows
nothing about novels.
"""
from dataclasses import dataclass, field

from app.core.errors import ValidationFailed

DOMAINS = ("literary", "technical", "financial", "scientific", "legal", "business", "software", "general")
IMPLEMENTED = ("literary",)


@dataclass(frozen=True)
class DomainProfile:
    name: str
    version: str
    style: dict = field(default_factory=dict)  # target lang -> style instruction (GENERAL_LLM only)
    output_ratio: dict = field(default_factory=dict)  # target lang -> expected output tokens per source token
    max_chunk_tokens: int = 1200
    previous_segments_as_context: int = 2  # source segments before the chunk given as background (MT context mode)
    max_context_tokens: int = 400
    max_terms: int = 60


def literary() -> DomainProfile:
    from app.services.translation.pipeline import STYLE

    return DomainProfile(name="literary", version="lit-1", style=dict(STYLE), output_ratio={"ru": 2.0, "en": 1.6})


def get(name: str) -> DomainProfile:
    if name not in DOMAINS:
        raise ValidationFailed(f"unknown domain profile {name}; known: {DOMAINS}")
    if name not in IMPLEMENTED:
        raise ValidationFailed(f"domain profile {name.upper()} is on the roadmap, not implemented yet (only LITERARY)")
    return literary()


# ---------------------------------------------------------------- LITERARY inputs for a novel chapter

def chapter_inputs(db, chapter, locale: str) -> dict:
    """Source segments of the chapter's current revision, approved names (Character Identity Lock) as terminology,
    spoiler-safe work memory as background. Refuses unless the chapter passed the Phase 4 gates."""
    from app.services.knowledge import glossary
    from app.services.translation import pipeline

    status, reason, blockers = pipeline.gate(db, chapter, locale)
    if status != "analyzed":
        raise ValidationFailed(f"chapter not ready for translation: {status} ({reason})")
    rev, source = pipeline._source(db, chapter)
    lock = glossary.identity_lock(db, chapter.id, locale)
    ctx, names = pipeline._context(db, chapter, locale, lock)
    terms, seen = [], set()
    for m in lock["mentions"]:
        if m.get("name") and m["surface"] not in seen:
            seen.add(m["surface"])
            terms.append({"source": m["surface"], "target": m["name"], "kind": "identity_lock",
                          "entity_id": str(m["entity_id"])})
    genders = [f"{e['name']}: {e['gender']}" for e in ctx["known_entities"] if e.get("gender") and e.get("locked")][:30]
    return {"segments": [{"id": b["block_id"], "text": b["text"]} for b in source], "terminology": terms,
            "mentions": lock["mentions"], "source_revision": chapter.current_revision,
            "context": {"background": ctx, "gender_notes": genders, "knowledge_revision": ctx["knowledge_revision"],
                        "glossary_version": ctx["glossary_version"]}}
