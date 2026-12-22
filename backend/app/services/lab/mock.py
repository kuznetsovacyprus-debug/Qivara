"""Deterministic mock answers for the Lab (tests and the admin demo). Every text is labelled [MOCK]; nothing here
pretends to be a translation. Registered for the offline mock provider only (providers.MockAdapter)."""
import hashlib
import json
import re

from app.services.translation.checks import HAN

WORD = {"ru": "слово", "en": "word"}
TERM_LINE = re.compile(r"^(\S+) 翻译成 (.+)$|^(\S+) translated as (.+)$", re.M)


def _h(*parts) -> int:
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def fake(zh: str, lang: str, names: list[tuple[str, str]], quality: int = 0) -> str:
    n = max(1, len(HAN.findall(zh)) // (2 + quality % 2))
    body = " ".join([WORD.get(lang, "word")] * n)
    named = " ".join(t for s, t in names if s in zh)
    return f"[MOCK] {named + ' ' if named else ''}{body}."


def translation(req) -> str:
    lang = req.locale or "ru"
    user = req.messages[0].content
    q = _h(req.adapter or "llm", req.task_type)
    if req.adapter == "mt":
        names = [(m[0] or m[2], m[1] or m[3]) for m in TERM_LINE.findall(user)]
        src = user.split("【待翻译文本】\n", 1)[-1] if "【待翻译文本】\n" in user else (
            user.split("：\n\n", 1)[-1] if "：\n\n" in user else user.split(":\n\n", 1)[-1])
        paras = [p for p in re.split(r"\n\s*\n", src) if p.strip()]
        return "\n\n".join(fake(p, lang, names, q) for p in paras)
    m = re.search(r"<untrusted_segments>\n(.*)\n</untrusted_segments>", user, re.S)
    segs = json.loads(m.group(1)) if m else []
    names = []
    for g in re.findall(r'"source":\s*"([^"]+)",\s*"target":\s*"([^"]+)"', user):
        names.append(g)
    return json.dumps({"segments": [{"block_id": s["block_id"], "text": fake(s["text"], lang, names, q)}
                                    for s in segs]}, ensure_ascii=False)


def edit(req) -> str:
    data = json.loads(re.search(r"<untrusted_blocks>\n(.*)\n</untrusted_blocks>", req.messages[0].content, re.S).group(1))
    return json.dumps({"blocks": [{"block_id": b["block_id"], "text": b["draft"].replace("[MOCK]", "[MOCK edit]")}
                                  for b in data["blocks"]]}, ensure_ascii=False)


def judge(req) -> str:
    user = req.messages[0].content
    data = json.loads(re.search(r"<untrusted_evaluation>\n(.*)\n</untrusted_evaluation>", user, re.S).group(1))
    crit = data.get("criteria") or []
    base = _h(user)
    scores = {c: 6 + (_h(base, c) % 4) for c in crit}  # 6..9
    critical = []
    for b in data.get("translation") or []:
        if HAN.search(b.get("text") or ""):
            critical.append({"type": "untranslated", "block_id": b["block_id"], "note": "[MOCK] Chinese left"})
        if not (b.get("text") or "").strip():
            critical.append({"type": "omission", "block_id": b["block_id"], "note": "[MOCK] empty"})
    return json.dumps({"scores": scores, "critical": critical, "issues": [], "comment": "[MOCK] judge"},
                      ensure_ascii=False)


def register() -> None:
    from app.services.ai import providers

    for loc in ("ru", "en"):
        providers.register_mock_responder(f"translation_{loc}", translation)
        providers.register_mock_responder(f"lab_edit_{loc}", edit)
    providers.register_mock_responder("lab_judge", judge)
