"""Deterministic mock translator for Phase 4 tests. It is not a translation engine: it reproduces the shape a
model must return (all block ids, locked names, no Chinese) so the pipeline's checks can be tested, and it
can be told to misbehave."""
import hashlib
import json
import re

PROMPTS: list = []
MISBEHAVE: dict = {}  # {"drop_block": n, "wrong_names": n, "chinese": n, "always_wrong_names": bool}


def _between(text: str, tag: str):
    m = re.search(rf"<{tag}>\n(.*)\n</{tag}>", text, re.S)
    return json.loads(m.group(1)) if m else None


def mock_name(name_zh: str, locale: str) -> str:
    h = hashlib.sha256(name_zh.encode()).hexdigest()[:5]
    return ("Имя" if locale == "ru" else "Name") + h


def _fill(n: int, locale: str) -> str:
    word = "текст " if locale == "ru" else "text "
    return (word * (n // len(word) + 1))[: max(n, 1)].strip()


def responder(req) -> str:
    prompt = req.messages[0].content
    PROMPTS.append((req.task_type, req.prompt_version, prompt))
    locale = req.locale or ("ru" if req.task_type.endswith("_ru") else "en")
    if (req.prompt_version or "").endswith("-names"):
        ents = _between(prompt, "untrusted_entities")
        return json.dumps({"names": [{"entity_id": e["entity_id"], "name": mock_name(e["name_zh"], locale),
                                      "declension": {"gen": mock_name(e["name_zh"], locale) + "а"} if locale == "ru" else {}}
                                     for e in ents]}, ensure_ascii=False)
    if (req.prompt_version or "").endswith("-repair"):
        items = _between(prompt, "untrusted_blocks")
        wrong = MISBEHAVE.get("always_wrong_names")
        return json.dumps({"blocks": [{"block_id": it["block_id"],
                                       "text": " ".join(["Кто-то" if wrong else n["name"] for n in it["names"]]
                                                        + [_fill(len(it["source"]) * 2, locale)])}
                                      for it in items]}, ensure_ascii=False)
    if req.task_type.startswith("edit_"):
        items = _between(prompt, "untrusted_blocks")
        return json.dumps({"title": "Edited", "blocks": [{"block_id": it["block_id"], "text": it["draft"] + " (ред.)"}
                                                         for it in items]}, ensure_ascii=False)
    blocks = _between(prompt, "untrusted_chapter_blocks")
    out = []
    for i, b in enumerate(blocks):
        if MISBEHAVE.get("drop_block") and i == 0:
            continue
        names = [n["name"] for n in b.get("names", [])]
        if MISBEHAVE.get("wrong_names") or MISBEHAVE.get("always_wrong_names"):
            names = ["Кто-то" for _ in names]
        text = " ".join(names + [_fill(len(b["text"]) * 2, locale)])
        if MISBEHAVE.get("chinese") and i == 1:
            text += " 林墨"
        out.append({"block_id": b["block_id"], "text": text})
    return json.dumps({"title": "Глава" if locale == "ru" else "Chapter", "blocks": out}, ensure_ascii=False)
