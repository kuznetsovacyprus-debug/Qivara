"""Completeness and integrity checks of machine output, per segment. Deterministic and free.

Builds on the Phase 4 checks (missing / empty / Chinese left / too short / Character Identity Lock name) and adds
what MT models typically get wrong: repeated sentences (decoding loops), a segment repeated from its neighbour,
commentary instead of translation, answers cut by the output limit, too long answers (hallucinated additions),
and lost dialogue structure. Each finding names a segment, so only failing segments are retried.
"""
import re

from app.services.translation.checks import HAN, check_blocks

EXPLANATION = re.compile(r"^\s*(translation|перевод|note|примечание|explanation|here is|вот перевод)\s*[:：]", re.I)
SENT = re.compile(r"[^.!?…。！？]+[.!?…。！？]+")
MAX_RATIO = {"ru": 6.0, "en": 5.0}  # target chars per source CJK char above which an answer looks padded
QUOTES = ("“", "«", "\"", "„", "—", "–", "‘", "'")


def repetition(text: str) -> str | None:
    """A sentence (>= 12 chars) occurring 3+ times, or a long tail repeated: typical decoding loop."""
    sents = [s.strip().lower() for s in SENT.findall(text) if len(s.strip()) >= 12]
    for s in set(sents):
        if sents.count(s) >= 3:
            return s[:60]
    t = text.strip()
    for n in (80, 40):
        if len(t) > 3 * n and t[-n:] == t[-2 * n:-n] == t[-3 * n:-2 * n]:
            return t[-n:][:60]
    return None


def check_segments(source: list[dict], out: dict[str, str], locale: str, mentions: list[dict] | None = None,
                   only: set | None = None) -> list[dict]:
    """source: [{block_id, text, kind}] in order (translatable ones). Returns findings with block_id."""
    findings = check_blocks(source, out, mentions or [], locale, only=only)
    prev_src, prev_out = None, None
    for b in source:
        bid = b["block_id"]
        if only is not None and bid not in only:
            prev_src, prev_out = b["text"], out.get(bid)
            continue
        t = out.get(bid)
        if not t:
            prev_src, prev_out = b["text"], t
            continue
        rep = repetition(t)
        if rep:
            findings.append({"block_id": bid, "code": "repetition", "sample": rep})
        if prev_out and t.strip() == prev_out.strip() and b["text"].strip() != (prev_src or "").strip():
            findings.append({"block_id": bid, "code": "duplicate_of_previous"})
        if EXPLANATION.match(t):
            findings.append({"block_id": bid, "code": "commentary"})
        src_cjk = len(HAN.findall(b["text"]))
        if src_cjk >= 10 and len(t) > MAX_RATIO.get(locale, 6.0) * src_cjk:
            findings.append({"block_id": bid, "code": "too_long", "source_chars": src_cjk, "chars": len(t)})
        if b.get("kind") == "dialogue" and not t.lstrip().startswith(QUOTES):
            findings.append({"block_id": bid, "code": "dialogue_marker_lost", "severity": "warning"})
        prev_src, prev_out = b["text"], t
    return findings


def blocking(findings: list[dict]) -> list[dict]:
    """Findings that make a segment fail (warnings are kept for the editor and the Lab, but do not retry)."""
    return [f for f in findings if f.get("severity") != "warning"]
