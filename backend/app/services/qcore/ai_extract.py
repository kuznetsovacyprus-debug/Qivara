"""AI extraction of "based on novel" statements from Chinese source text (spec §5, §13).

The model only reads text we already have (search snippets, pasted evidence) and must quote it. Every extracted
item is verified against the text: the quote must occur verbatim and the novel title (and author, when given)
must occur in the text. Anything the text does not state is dropped, so the model cannot add facts.
Route: AI task type `adaptation_matching` (configure Qwen via Atlas Cloud in AI routing). Paid calls obey the
router's kill switch and budgets plus the matching daily/monthly limits; results are cached by input hash.
"""
import hashlib
import json
import re

from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.core.logging import get_logger
from app.services.qcore import costs
from app.services.qcore import normalize as nz
from app.services.qcore.sources import ADAPTERS, SourceFact, cached

log = get_logger(__name__)
PROMPT_VERSION = "adaptation_extract.v1"
MAX_TEXT = 6000
SYSTEM = (
    "You extract facts about literary sources of Chinese screen adaptations. Use ONLY the numbered texts. "
    "Never use outside knowledge and never guess. For each text that explicitly states that a drama/film/animation "
    "is adapted from (改编自 / 原著 / 根据...小说改编) a novel, output one item. Copy titles and names exactly as "
    "written (without 《》). `quote` must be an exact substring of that text containing the statement. "
    "If nothing is stated, return {\"items\": []}. Answer with JSON only: "
    "{\"items\": [{\"text_index\": 1, \"adaptation_title\": \"\", \"novel_title\": \"\", \"author\": \"\", "
    "\"platform\": \"\", \"adaptation_type\": \"drama|short_drama|film|animation|unknown\", \"quote\": \"\"}]}"
)
_JSON = re.compile(r"\{.*\}", re.S)


def _clean(s) -> str | None:
    if not isinstance(s, str):
        return None
    s = s.strip().strip("《》「」\"' ")
    return s or None


def _present(needle: str | None, text: str) -> bool:
    if not needle:
        return False
    return needle in text or nz.to_simplified(needle) in nz.to_simplified(text)


def verify(items: list[dict], texts: list[dict]) -> list[SourceFact]:
    out = []
    for it in items:
        try:
            idx = int(it.get("text_index", 0)) - 1
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(texts):
            continue
        body = texts[idx]["text"]
        quote, novel, author = _clean(it.get("quote")), _clean(it.get("novel_title")), _clean(it.get("author"))
        if not quote or not _present(quote, body) or not _present(novel, body):
            continue  # not stated in the text: dropped
        if author and not _present(author, body):
            author = None
        atype = it.get("adaptation_type")
        out.append(SourceFact(adapter=texts[idx].get("adapter") or "ai", url=texts[idx].get("url"), structured=False,
                              quote=quote[:500], novel_title=novel, author=author, platform=_clean(it.get("platform")),
                              adaptation_title_zh=_clean(it.get("adaptation_title")),
                              adaptation_type=atype if atype in ("drama", "short_drama", "film", "animation") else None))
    return out


def extract(db: Session, texts: list[dict], *, job_id=None) -> tuple[list[SourceFact], dict]:
    """texts: [{text, url, adapter}]. Returns (verified facts, info). Never raises for AI unavailability."""
    texts = [t for t in texts if (t.get("text") or "").strip()][:10]
    if not texts:
        return [], {"skipped": "no text"}
    try:
        costs.check_ai(db)
    except costs.LimitReached as e:
        return [], {"skipped": e.what}
    numbered = "\n\n".join(f"[{i + 1}] ({t.get('url') or 'no url'})\n{t['text'][:MAX_TEXT]}" for i, t in enumerate(texts))
    payload = {"h": hashlib.sha256(numbered.encode()).hexdigest(), "v": PROMPT_VERSION}
    info: dict = {}

    def call() -> list:
        from app.services.ai import router
        from app.services.ai.base import AIMessage, AIRequest

        resp = router.complete(AIRequest(task_type="adaptation_matching", system=SYSTEM, json_mode=True,
                                         max_output_tokens=1200, prompt_version=PROMPT_VERSION, job_id=job_id,
                                         messages=[AIMessage("user", numbered)], reasoning="off"))
        costs.count(db, "ai_calls", "ai", cost=float(resp.cost or 0))
        info.update({"model": resp.model_name, "cost": resp.cost, "mock": resp.is_mock})
        m = _JSON.search(resp.text or "")
        data = json.loads(m.group(0)) if m else {}
        return [x for x in (data.get("items") or []) if isinstance(x, dict)]

    try:
        items, from_cache = cached(db, _AI, "extract", payload, call, metric=None)
    except (FactoryError, ValueError) as e:  # no route, live calls disabled, budget, bad JSON
        log.info("adaptation_ai_unavailable", error=str(e)[:200])
        return [], {"skipped": f"ai: {type(e).__name__}: {str(e)[:200]}"}
    info["from_cache"] = from_cache
    facts = verify(items, texts)
    info["items"], info["verified"] = len(items), len(facts)
    return facts, info


class _AIAdapter(ADAPTERS["manual"].__class__):
    pass


_AI = _AIAdapter("ai", "AI extraction", "Cached AI extraction results")
