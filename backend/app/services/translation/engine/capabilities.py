"""Model Capability Registry: what a concrete model can do on a concrete endpoint, with how we know it.

Resolution order for a capability: a row in ai_model_capabilities (status confirmed > declared > unverified, set
by a person, a provider list or our tests) wins; otherwise what the provider list stored on the model row says
(context window, max output: confirmed when the import read them from the provider); otherwise the model
author's spec (declared, only for the exact model the spec matches); otherwise a conservative default
(unverified). Limits are never copied from another generation or endpoint.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import AIModel, AIProvider
from app.models.translation_engine import CAPABILITY_KEYS, CAPABILITY_STATUSES, AIModelCapability
from app.services.ai import families

RANK = {"confirmed": 3, "declared": 2, "unverified": 1}

# Conservative defaults when nothing is known: the adapter then uses the safest behaviour.
DEFAULTS_GENERAL = {"system_prompt": True, "structured_output": False, "terminology": True, "glossary": True,
                    "context": True, "formatting_preservation": False, "batch": False, "streaming": False,
                    "reasoning": False, "embedding": False, "sampling_params": ["temperature", "max_tokens"]}
DEFAULTS_MT = {"system_prompt": False, "structured_output": False, "terminology": False, "glossary": False,
               "context": False, "formatting_preservation": False, "batch": False, "streaming": False,
               "reasoning": False, "embedding": False, "sampling_params": ["temperature", "max_tokens"]}


def _today() -> str:
    return date.today().isoformat()


def set_capability(db: Session, model: AIModel, key: str, value, status: str, source: str | None, by: str | None,
                   note: str | None = None, checked_on: str | None = None, only_if_stronger: bool = False) -> AIModelCapability:
    if key not in CAPABILITY_KEYS:
        raise ValidationFailed(f"unknown capability {key}; known: {CAPABILITY_KEYS}")
    if status not in CAPABILITY_STATUSES:
        raise ValidationFailed(f"status must be one of {CAPABILITY_STATUSES}")
    row = db.scalar(select(AIModelCapability).where(AIModelCapability.model_id == model.id, AIModelCapability.key == key))
    if row is not None and only_if_stronger and RANK[row.status] > RANK[status]:
        return row
    if row is None:
        row = AIModelCapability(model_id=model.id, key=key)
        db.add(row)
    row.value, row.status, row.source, row.set_by = {"v": value}, status, (source or "")[:500] or None, by
    row.note, row.checked_on = note, checked_on or _today()
    db.flush()
    return row


def seed_from_sources(db: Session, model: AIModel, provider_reported: dict | None = None, by: str = "import") -> list[str]:
    """Record what an import learned: provider-list facts as confirmed for this endpoint, the author's spec as
    declared. Never overwrites a stronger status set earlier."""
    p = db.get(AIProvider, model.provider_id)
    src = ((p.extra or {}).get("public_models_url") if p else None) or (p.base_url if p else None)
    done = []
    rep = provider_reported or {}
    for key, rk in (("context_window", "context_window"), ("max_output_tokens", "max_output_tokens")):
        if rep.get(rk):
            set_capability(db, model, key, int(rep[rk]), "confirmed", src, by, "provider model list", only_if_stronger=True)
            done.append(key)
    feats = rep.get("features")
    if isinstance(feats, list) and feats:
        params = [f for f in feats if f in ("temperature", "top_p", "top_k", "repetition_penalty", "max_tokens",
                                            "frequency_penalty", "presence_penalty", "min_p", "seed", "stop")]
        set_capability(db, model, "sampling_params", params, "confirmed", src, by, "provider supported_parameters",
                       only_if_stronger=True)
        set_capability(db, model, "structured_output", bool({"response_format", "structured_outputs"} & set(feats)),
                       "confirmed", src, by, "provider supported_parameters", only_if_stronger=True)
        done += ["sampling_params", "structured_output"]
    spec = families.match_spec(model.model_name, model.display_name)
    if spec:
        ssrc = f"{spec['source']['repo']} @{spec['source']['commit']} {spec['source']['file']}"
        ts = families.template_set(spec["template_set"]) or {}
        declared = {"system_prompt": ts.get("system_prompt") is not None,
                    "terminology": "terminology" in ts.get("modes", []), "glossary": "terminology" in ts.get("modes", []),
                    "context": "context" in ts.get("modes", []),
                    "formatting_preservation": bool({"formatted", "delimiters"} & set(ts.get("modes", []))),
                    "source_languages": ["zh", "en", "ru"], "target_languages": ["zh", "en", "ru"]}
        if spec.get("context_window"):
            declared["context_window"] = spec["context_window"]
        if spec.get("max_output_tokens"):
            declared["max_output_tokens"] = spec["max_output_tokens"]
        for k, v in declared.items():
            set_capability(db, model, k, v, "declared", ssrc, by, f"model author's spec {spec['key']}", only_if_stronger=True)
            done.append(k)
    if p is not None and (p.extra or {}).get("self_hosted"):
        set_capability(db, model, "deployment_type", "self_hosted", "confirmed", p.base_url, by, only_if_stronger=True)
    elif p is not None and (p.extra or {}).get("public_models_url"):
        set_capability(db, model, "deployment_type", "gateway", "declared", src, by, only_if_stronger=True)
    return sorted(set(done))


def resolve(db: Session, model: AIModel) -> dict:
    """{key: {"value", "status", "source", "checked_on"}} for every capability key."""
    rows = {r.key: r for r in db.scalars(select(AIModelCapability).where(AIModelCapability.model_id == model.id)).all()}
    mt = families.is_mt(model)
    defaults = DEFAULTS_MT if mt else DEFAULTS_GENERAL
    out = {}
    for k in CAPABILITY_KEYS:
        r = rows.get(k)
        if r is not None:
            out[k] = {"value": (r.value or {}).get("v"), "status": r.status, "source": r.source, "checked_on": r.checked_on}
        elif k == "context_window" and model.context_window:
            out[k] = {"value": model.context_window, "status": "unverified", "source": "model row", "checked_on": None}
        elif k == "max_output_tokens" and model.max_output_tokens:
            out[k] = {"value": model.max_output_tokens, "status": "unverified", "source": "model row", "checked_on": None}
        elif k in defaults:
            out[k] = {"value": defaults[k], "status": "unverified", "source": "conservative default", "checked_on": None}
        else:
            out[k] = {"value": None, "status": "unverified", "source": None, "checked_on": None}
    return out


def value(caps: dict, key: str, default=None):
    v = (caps.get(key) or {}).get("value")
    return default if v is None else v
