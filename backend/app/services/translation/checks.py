"""Deterministic checks on a translated chapter (Phase 4). Each finding names a block, so a failure is repaired
block by block instead of re-translating the chapter. Semantic QA (omissions, numbers, negation, gender) is
Phase 5; these checks are the structural and Identity Lock minimum a draft must pass.
"""
import re

HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿\U00020000-\U0002fa1f]")
MIN_RATIO = {"ru": 0.6, "en": 0.6}  # target chars per source char below which a block looks cut


def name_forms(name: str | None, variants: list | None, declension: dict | None) -> list[str]:
    forms = [name] if name else []
    forms += [v for v in (variants or []) if v]
    forms += [v for v in (declension or {}).values() if isinstance(v, str) and v]
    return forms


def _stem(word: str) -> str:
    return word[:-2] if len(word) > 4 else word[:-1] if len(word) > 3 else word


def name_present(text: str, forms: list[str], locale: str) -> bool:
    low = text.lower()
    for f in forms:
        if f.lower() in low:
            return True
    if locale == "ru" and forms:
        # Russian inflects names: accept the locked name when every word appears with its ending changed.
        words = [w for w in re.split(r"[\s\-]+", forms[0]) if w]
        if words and all(_stem(w).lower() in low for w in words):
            return True
    return False


def check_blocks(source: list[dict], out: dict[str, str], mentions: list[dict], locale: str,
                 only: set | None = None) -> list[dict]:
    """source: [{block_id, text}] in order; out: block_id -> translated text; mentions: identity-lock items."""
    findings = []
    ids = [b["block_id"] for b in source]
    for b in source:
        bid = b["block_id"]
        if only is not None and bid not in only:
            continue
        t = out.get(bid)
        if t is None:
            findings.append({"block_id": bid, "code": "missing_block"})
            continue
        if b["text"].strip() and not t.strip():
            findings.append({"block_id": bid, "code": "empty_text"})
            continue
        if HAN.search(t):
            findings.append({"block_id": bid, "code": "chinese_remnant", "sample": "".join(HAN.findall(t))[:20]})
        src_len = len(re.sub(r"\s", "", b["text"]))
        if src_len >= 20 and len(t.strip()) < MIN_RATIO.get(locale, 0.6) * src_len:
            findings.append({"block_id": bid, "code": "too_short", "source_chars": src_len, "chars": len(t.strip())})
    seen = set()
    for m in mentions:
        bid = m["block_id"]
        if (only is not None and bid not in only) or bid not in out or (bid, m["entity_id"]) in seen:
            continue
        seen.add((bid, m["entity_id"]))
        forms = name_forms(m.get("name"), m.get("variants"), m.get("declension"))
        if forms and not name_present(out[bid], forms, locale):
            findings.append({"block_id": bid, "code": "name_mismatch", "entity_id": m["entity_id"],
                             "expected": m.get("name"), "surface": m["surface"]})
    if only is None:
        for bid in out:
            if bid not in ids:
                findings.append({"block_id": bid, "code": "unknown_block"})
    return findings
