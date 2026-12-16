"""Dynamic model registry: families, model types and machine-translation model specs (HY-MT stage 1).

Nothing here names a model in code. Families live in the table ai_model_families (seeded once from
data/ai_model_families.json, then edited by the admin). Dedicated machine-translation models are recognised by
the family's mt_patterns; their official facts (context, recommended sampling, prompt template set) come from
data/mt_model_specs.json, read from the model authors' own repositories.

A provider's own model list always wins for ids, prices and limits. A spec only fills what the provider does not
publish and tells the specialized adapter (stage 2) which official prompt set the model takes.
"""
import json
import re
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import AIModel, AIModelFamily
from app.models.ai import MODEL_TYPES

DATA = Path(__file__).resolve().parents[3] / "data"
FAMILIES_FILE = DATA / "ai_model_families.json"
SPECS_FILE = DATA / "mt_model_specs.json"
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9.\-_]{0,39}$")


def _hay(model_id: str, display_name: str | None) -> str:
    return f"{model_id} {display_name or ''}".lower()


# ---------------------------------------------------------------- families

def seed_families(db: Session, path: Path | None = None) -> dict:
    """Add families the table does not have yet. Existing rows (admin edits) are never overwritten."""
    data = json.loads((path or FAMILIES_FILE).read_text(encoding="utf-8"))
    have = {f.key for f in db.scalars(select(AIModelFamily)).all()}
    added = []
    for i, f in enumerate(data["families"]):
        if f["key"] in have:
            continue
        db.add(AIModelFamily(key=f["key"], title=f["title"], vendor=f.get("vendor"),
                             patterns=[p.lower() for p in f.get("patterns") or []],
                             mt_patterns=[p.lower() for p in f.get("mt_patterns") or []], position=(i + 1) * 10,
                             docs_url=f.get("docs"), direct_api=f.get("direct_api") or {}, enabled=True, source="seed"))
        added.append(f["key"])
    db.flush()
    return {"added": added, "kept": sorted(have)}


def list_families(db: Session) -> list[AIModelFamily]:
    rows = db.scalars(select(AIModelFamily).order_by(AIModelFamily.position, AIModelFamily.key)).all()
    if not rows:  # a fresh database: start from the seed file
        seed_families(db)
        rows = db.scalars(select(AIModelFamily).order_by(AIModelFamily.position, AIModelFamily.key)).all()
    return rows


def _file_families() -> list[dict]:
    data = json.loads(FAMILIES_FILE.read_text(encoding="utf-8"))
    return [{"key": f["key"], "patterns": [p.lower() for p in f.get("patterns") or []],
             "mt_patterns": [p.lower() for p in f.get("mt_patterns") or []]} for f in data["families"]]


def detect(model_id: str, display_name: str | None = None, db: Session | None = None) -> tuple[str | None, str]:
    """(family key, model type) from the provider's own id or name. Family None when no pattern matches: a person
    sets it. Uses the admin-edited table when a session is given, the seed file otherwise."""
    hay = _hay(model_id, display_name)
    fams = ([{"key": f.key, "patterns": f.patterns or [], "mt_patterns": f.mt_patterns or []}
             for f in list_families(db) if f.enabled] if db is not None else _file_families())
    for f in fams:
        if any(p and p in hay for p in f["mt_patterns"]):
            return f["key"], "machine_translation"
    for f in fams:
        if any(p and p in hay for p in f["patterns"]):
            return f["key"], "general_llm"
    return None, "general_llm"


def family_out(f: AIModelFamily, model_count: int | None = None) -> dict:
    return {"id": str(f.id), "key": f.key, "title": f.title, "vendor": f.vendor, "patterns": f.patterns or [],
            "mt_patterns": f.mt_patterns or [], "position": f.position, "docs_url": f.docs_url,
            "direct_api": f.direct_api or {}, "enabled": f.enabled, "source": f.source, "note": f.note,
            "model_count": model_count}


def upsert_family(db: Session, body: dict, family: AIModelFamily | None = None) -> AIModelFamily:
    """Create (family None) or edit a family. Patterns are lowercase substrings; empty patterns are dropped."""
    if family is None:
        key = (body.get("key") or "").strip().lower()
        if not KEY_RE.match(key):
            raise ValidationFailed("key: lowercase letters, digits, . - _ (up to 40)")
        if db.scalar(select(AIModelFamily).where(AIModelFamily.key == key)):
            raise ValidationFailed(f"family {key} exists")
        if not (body.get("title") or "").strip():
            raise ValidationFailed("title is required")
        family = AIModelFamily(key=key, title=body["title"].strip(), source="manual", position=body.get("position") or 500)
        db.add(family)
    for k in ("title", "vendor", "docs_url", "enabled", "note", "position", "direct_api"):
        if k in body and k != "key":
            setattr(family, k, body[k])
    for k in ("patterns", "mt_patterns"):
        if k in body:
            vals = body[k] or []
            if not isinstance(vals, list) or not all(isinstance(v, str) for v in vals):
                raise ValidationFailed(f"{k} must be a list of strings")
            setattr(family, k, sorted({v.strip().lower() for v in vals if v.strip()}))
    if not family.patterns and not family.mt_patterns:
        raise ValidationFailed("give at least one pattern")
    db.flush()
    return family


def reclassify(db: Session, only_unset: bool = True) -> dict:
    """Re-run detection over registry models (after families change). only_unset: touch only models without a
    family; model_type changes only from general_llm to machine_translation when a spec or mt_pattern says so."""
    changed = []
    for m in db.scalars(select(AIModel)).all():
        fam, typ = detect(m.model_name, m.display_name, db)
        upd = {}
        if fam and (not m.model_family or not only_unset) and m.model_family != fam:
            upd["model_family"] = fam
        if typ == "machine_translation" and m.model_type == "general_llm":
            upd["model_type"] = typ
        spec = match_spec(m.model_name, m.display_name)
        if spec and not m.spec_key:
            upd.update(spec_key=spec["key"], prompt_template_set=m.prompt_template_set or spec["template_set"],
                       model_type="machine_translation")
        for k, v in upd.items():
            setattr(m, k, v)
        if upd:
            changed.append({"model": m.model_name, **upd})
    db.flush()
    return {"changed": changed}


# ---------------------------------------------------------------- machine-translation specs

@lru_cache(maxsize=1)
def _specs_cached(mtime: float) -> dict:
    return json.loads(SPECS_FILE.read_text(encoding="utf-8"))


def specs() -> dict:
    return _specs_cached(SPECS_FILE.stat().st_mtime)


def match_spec(model_id: str, display_name: str | None = None) -> dict | None:
    """The MT spec whose pattern occurs in the id/name. Longest pattern wins (hy-mt2-30b-a3b before hy-mt2-3...)."""
    hay = _hay(model_id, display_name)
    best, best_len = None, 0
    for s in specs()["models"]:
        for p in s["match"]:
            if p.lower() in hay and len(p) > best_len:
                best, best_len = s, len(p)
    return best


def template_set(key: str | None) -> dict | None:
    return specs()["template_sets"].get(key) if key else None


def apply_spec(m: AIModel, provider_reported: dict | None = None) -> dict | None:
    """Mark a model from its MT spec. Provider-reported context/max output win; the spec fills the gaps."""
    spec = match_spec(m.model_name, m.display_name)
    if spec is None:
        return None
    rep = provider_reported or {}
    m.model_type = "machine_translation"
    m.spec_key = spec["key"]
    m.prompt_template_set = m.prompt_template_set or spec["template_set"]
    m.model_family = m.model_family or spec["family"]
    if not rep.get("context_window") and spec.get("context_window"):
        m.context_window = spec["context_window"]
    if not rep.get("max_output_tokens") and spec.get("max_output_tokens"):
        m.max_output_tokens = spec["max_output_tokens"]
    if not m.supported_languages:
        m.supported_languages = ["zh", "en", "ru"]  # the pairs Qivara uses; all three are in the authors' list
    return spec


def validate_model_type(model_type: str, template_set_key: str | None) -> None:
    if model_type not in MODEL_TYPES:
        raise ValidationFailed(f"model_type must be one of {MODEL_TYPES}")
    if template_set_key and template_set_key not in specs()["template_sets"]:
        raise ValidationFailed(f"unknown prompt_template_set {template_set_key}; known: {sorted(specs()['template_sets'])}")


def is_mt(m: AIModel) -> bool:
    return (m.model_type or "general_llm") == "machine_translation"
