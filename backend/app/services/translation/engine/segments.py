"""Segmentation and token-aware chunking. Universal: works on any ordered list of source segments.

A segment keeps its source id for the whole trip. A segment too long for one request is split at sentence ends
into sub-segments `<id>#1`, `<id>#2`, ... which are joined back in order after translation, so the document's
structure (paragraphs, dialogue lines, headings, blank separators) is restored exactly.

The token budget of a chunk comes from the model on its endpoint (capability registry): input fits the context
window together with the template, terminology, background context and the expected answer; the expected answer
fits the endpoint's maximum output, with a safety margin.
"""
import re
from dataclasses import dataclass, field

from app.services.ai.pricing import estimate_tokens

SENTENCE_END = re.compile(r"(?<=[。！？!?…；;])(?![”」』\"'’）)])|(?<=[”」』])(?=[^，,。！？!?、])")
DIALOGUE_OPEN = ("“", "「", "『", "\"", "‘", "——")
SEPARATORS = re.compile(r"^[\s*＊\-—=~·•※☆★◆◇○●]+$")
HEADING = re.compile(r"^\s*(第[0-9一二三四五六七八九十百千零〇两]+[章节回卷部集]|序章|楔子|尾声|番外)")


@dataclass
class Segment:
    id: str
    text: str
    kind: str = "paragraph"  # paragraph | dialogue | heading | separator | blank
    parent: str | None = None  # source id when this is a sub-segment
    tokens: int = 0

    def as_dict(self) -> dict:
        return {"id": self.id, "text": self.text, "kind": self.kind, **({"parent": self.parent} if self.parent else {})}


def classify(text: str) -> str:
    t = text.strip()
    if not t:
        return "blank"
    if SEPARATORS.match(t):
        return "separator"
    if HEADING.match(t) and len(t) <= 40:
        return "heading"
    if t.startswith(DIALOGUE_OPEN):
        return "dialogue"
    return "paragraph"


def from_blocks(blocks: list[dict]) -> list[Segment]:
    """[{block_id|id, text}] -> segments; ids are kept exactly."""
    out = []
    for b in blocks:
        sid = b.get("id") or b.get("block_id")
        text = b.get("text") or ""
        out.append(Segment(id=str(sid), text=text, kind=b.get("kind") or classify(text), tokens=estimate_tokens(text)))
    return out


def translatable(s: Segment) -> bool:
    return s.kind not in ("blank", "separator")


def split_long(seg: Segment, max_tokens: int) -> list[Segment]:
    """Split one segment at sentence ends so that each part fits max_tokens; a single sentence longer than that
    is cut at commas, then hard-cut as a last resort (never silently dropped)."""
    if seg.tokens <= max_tokens:
        return [seg]
    pieces = [p for p in SENTENCE_END.split(seg.text) if p]
    if len(pieces) <= 1:
        pieces = [p for p in re.split(r"(?<=[，,、])", seg.text) if p]
    parts, cur = [], ""
    for p in pieces:
        if cur and estimate_tokens(cur + p) > max_tokens:
            parts.append(cur)
            cur = ""
        while estimate_tokens(p) > max_tokens:  # hard cut, by characters
            n = max(1, int(len(p) * max_tokens / max(estimate_tokens(p), 1)) - 1)
            parts.append(p[:n])
            p = p[n:]
        cur += p
    if cur:
        parts.append(cur)
    root = seg.parent or seg.id
    fmt = (lambda i: f"{seg.id}.{i}") if "#" in seg.id else (lambda i: f"{seg.id}#{i}")  # L#2 -> L#2.1, L#2.2
    return [Segment(id=fmt(i + 1), text=t, kind=seg.kind, parent=root, tokens=estimate_tokens(t))
            for i, t in enumerate(parts)]


def part_key(sub_id: str) -> tuple:
    """Order of a sub-segment inside its source segment: L#2.1 -> (2, 1)."""
    return tuple(int(x) for x in sub_id.split("#", 1)[1].split("."))


@dataclass
class Budget:
    context_window: int
    max_output_tokens: int
    output_ratio: float  # expected output tokens per source token for this language pair
    overhead_tokens: int = 0  # template + terminology + background context, measured per job
    margin: float = 0.15
    max_chunk_tokens: int | None = None  # an upper bound chosen by the profile (quality, latency)

    def source_limit(self) -> int:
        """Most source tokens one request may carry."""
        k = 1 + self.margin
        by_output = self.max_output_tokens / (self.output_ratio * k)
        by_context = (self.context_window - self.overhead_tokens) / (1 + self.output_ratio * k)
        limit = int(min(by_output, by_context))
        if self.max_chunk_tokens:
            limit = min(limit, self.max_chunk_tokens)
        return limit

    def expected_output(self, source_tokens: int) -> int:
        return int(source_tokens * self.output_ratio * (1 + self.margin)) + 16


@dataclass
class Chunk:
    seq: int
    segments: list[Segment] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return sum(s.tokens for s in self.segments)

    @property
    def ids(self) -> list[str]:
        return [s.id for s in self.segments]


def plan_chunks(segments: list[Segment], budget: Budget) -> list[Chunk]:
    """Greedy packing of consecutive translatable segments; a dialogue exchange is not split from the line that
    introduces it when it can be helped; long segments are split first. Raises when even one sentence piece
    cannot fit (the model's window is too small for this text)."""
    limit = budget.source_limit()
    if limit < 32:
        from app.core.errors import ValidationFailed

        raise ValidationFailed(f"model window too small: {limit} source tokens per request")
    units: list[Segment] = []
    for s in segments:
        if translatable(s):
            units += split_long(s, limit)
    chunks: list[Chunk] = []
    cur = Chunk(seq=0)
    for u in units:
        if cur.segments and cur.tokens + u.tokens > limit:
            # keep a dialogue line with the line before it when the previous chunk can give one back
            if u.kind == "dialogue" and len(cur.segments) > 1 and cur.segments[-1].kind != "dialogue" \
                    and cur.segments[-1].tokens + u.tokens <= limit:
                carry = cur.segments.pop()
                chunks.append(cur)
                cur = Chunk(seq=len(chunks), segments=[carry])
            else:
                chunks.append(cur)
                cur = Chunk(seq=len(chunks))
        cur.segments.append(u)
    if cur.segments:
        chunks.append(cur)
    return chunks


def assemble(segments: list[Segment], results: dict[str, str], joiner: dict[str, str] | None = None) -> dict[str, str]:
    """Translated text per SOURCE id, in source order: sub-segments joined back; blank and separator segments
    carried over as they are."""
    out: dict[str, str] = {}
    for s in segments:
        if not translatable(s):
            out[s.id] = s.text
            continue
        if s.id in results:
            out[s.id] = results[s.id]
            continue
        parts = sorted(((k, v) for k, v in results.items() if k.startswith(s.id + "#")), key=lambda kv: part_key(kv[0]))
        if parts:
            sep = (joiner or {}).get(s.id, " ")  # RU / EN targets: sentences of one paragraph join with a space
            out[s.id] = sep.join(v.strip() for _, v in parts)
    return out
