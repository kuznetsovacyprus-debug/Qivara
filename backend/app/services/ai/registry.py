"""AI Provider Registry (Translation Lab & Multi-Model AI Engine, phase A).

Everything here is free: it reads the provider's own model list (no tokens generated, nothing billed).

- check_connection: is the provider reachable, is the key there and accepted; stored on the provider row.
- remote_models: what the provider offers now (ids, prices, limits as the provider publishes them), marked
  with what is already in the registry.
- import_models: add chosen models from that list. Imported models start DISABLED: a person enables them after
  reviewing price and terms (and, per the owner's rules, after a benchmark). Ids, prices and limits come only
  from the provider's list; nothing is invented. A model without a published price cannot be enabled until a
  person enters its prices (the router refuses paid models without a price).

The owner's rule of 2026-12-11: new models are connected through the Atlas Cloud key, so Atlas Cloud is the
default provider for imports. 2026-12-16 the owner added OpenRouter (key OPENROUTER_API_KEY) for models Atlas does
not offer (Tencent Hy-MT), custom OpenAI-compatible endpoints and, later, self-hosted GPU endpoints.
Family and model type (general_llm / machine_translation) come from the dynamic registry in families.py.
"""
import json
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, ValidationFailed
from app.models import AIModel, AIModelPrice, AIProvider
from app.models.base import utcnow
from app.services.ai.families import apply_spec
from app.services.ai.families import detect as family_detect

PRESETS = [
    {"key": "atlas_cloud", "name": "Atlas Cloud", "kind": "openai_compatible", "base_url": "https://api.atlascloud.ai/v1",
     "api_key_env": "ATLASCLOUD_API_KEY", "auth_type": "bearer",
     "extra": {"public_models_url": "https://api.atlascloud.ai/api/v1/models"},
     "note": "Primary gateway: all new models are connected through this key (owner's rule, 2026-12-11)."},
    {"key": "openrouter", "name": "OpenRouter", "kind": "openai_compatible", "base_url": "https://openrouter.ai/api/v1",
     "api_key_env": "OPENROUTER_API_KEY", "auth_type": "bearer",
     "extra": {"public_models_url": "https://openrouter.ai/api/v1/models"},
     "note": "OpenAI-compatible gateway, added by the owner 2026-12-16 for models Atlas Cloud does not offer "
             "(Tencent Hy-MT2). Public model list with prices; the key is checked against /models."},
    {"key": "custom", "name": "", "kind": "openai_compatible", "base_url": "", "api_key_env": "", "auth_type": "bearer",
     "extra": {}, "note": "Any OpenAI-compatible API: base URL and auth from the provider's own documentation."},
    {"key": "self_hosted", "name": "", "kind": "openai_compatible", "base_url": "", "api_key_env": "", "auth_type": "none",
     "extra": {"self_hosted": True},
     "note": "Own GPU endpoint (vLLM / SGLang / TensorRT-LLM serve an OpenAI-compatible /v1). Register only an "
             "endpoint that already runs: nothing is rented or deployed from here. GPU-hour accounting: stage 4."},
]


def direct_presets(db: Session) -> list[dict]:
    """Direct connections to model vendors, from the family registry (editable data, not code)."""
    from app.services.ai.families import list_families

    out = []
    for f in list_families(db):
        d = f.direct_api or {}
        if not d or not f.enabled:
            continue
        out.append({"key": f"direct:{f.key}", "name": f.vendor or f.title, "kind": d.get("kind", "openai_compatible"),
                    "base_url": d.get("base_url") or "", "api_key_env": d.get("api_key_env") or "", "auth_type": "bearer",
                    "extra": {}, "family": f.key, "docs_url": f.docs_url,
                    "note": "Direct API of the vendor. Confirm base URL and auth in the vendor's documentation; the "
                            "free connection check verifies the key before any model is enabled."})
    return out


def _cfg(p: AIProvider):
    from app.services.ai.router import _cfg as cfg

    return cfg(p)


def _status_from_error(e: FactoryError) -> str:
    if e.code == "no_key":
        return "no_key"
    if e.code in ("http_401", "http_403"):
        return "key_rejected"
    return "error"


def record_check(p: AIProvider, remote: list | None, error: FactoryError | None, now: datetime | None = None) -> None:
    """Store the result of a free model-list call on the provider row (also used by the catalog check)."""
    p.last_connection_check = now or utcnow()
    if error is not None:
        p.connection_status, p.connection_error = _status_from_error(error), f"{error.code}: {str(error)[:300]}"
        return
    p.remote_model_count = len({r.get("id") for r in remote or [] if r.get("id")})
    key_check = (remote[0].get("key_check") if remote else None)
    cfg_key = bool(_cfg(p).api_key)
    if not p.enabled:
        p.connection_status = "disabled"
    elif not cfg_key and not p.is_mock and p.kind != "mock":
        p.connection_status = "no_key"  # the public list answered, but calls would need a key
    else:
        p.connection_status = "ok"
    p.connection_error = None if key_check in (None, "valid") else f"key {key_check}"


def check_connection(db: Session, p: AIProvider, transport=None) -> dict:
    from app.services.ai.providers import list_models

    remote, err = None, None
    try:
        remote = list_models(p.kind, _cfg(p), transport=transport)
    except FactoryError as e:
        err = e
    record_check(p, remote, err)
    db.flush()
    return provider_status(p)


def provider_status(p: AIProvider) -> dict:
    return {"provider": p.name, "connection_status": p.connection_status, "connection_error": p.connection_error,
            "last_connection_check": p.last_connection_check.isoformat() if p.last_connection_check else None,
            "remote_model_count": p.remote_model_count}


def remote_models(db: Session, p: AIProvider, match: str | None = None, transport=None) -> dict:
    """The provider's current list, each entry marked in_registry. match: comma-separated substrings."""
    from app.services.ai.providers import list_models

    try:
        remote = list_models(p.kind, _cfg(p), transport=transport)
    except FactoryError as e:
        record_check(p, None, e)
        db.flush()
        raise
    record_check(p, remote, None)
    have = {m.model_name: m for m in db.scalars(select(AIModel).where(AIModel.provider_id == p.id)).all()}
    words = [w.strip().lower() for w in (match or "").split(",") if w.strip()]
    out = []
    for r in remote:
        rid = r.get("id")
        if not rid:
            continue
        hay = f"{rid} {r.get('display_name') or ''}".lower()
        if words and not any(w in hay for w in words):
            continue
        m = have.get(rid)
        out.append({"external_model_id": rid, "display_name": r.get("display_name"),
                    "input_price_per_million": r.get("input"), "output_price_per_million": r.get("output"),
                    "cached_input_price": r.get("cached"), "context_window": r.get("context_window"),
                    "max_output_tokens": r.get("max_output_tokens"), "features": r.get("features"),
                    "priced": r.get("input") is not None and r.get("output") is not None,
                    "family": family_detect(rid, r.get("display_name"), db)[0],
                    "model_type": family_detect(rid, r.get("display_name"), db)[1],
                    "in_registry": m is not None, "model_id": str(m.id) if m else None,
                    "enabled": m.enabled if m else None})
    out.sort(key=lambda x: x["external_model_id"])
    db.flush()
    return {**provider_status(p), "price_source": (p.extra or {}).get("public_models_url") or p.base_url,
            "models": out}


def import_models(db: Session, p: AIProvider, external_ids: list[str], by: str, transport=None) -> dict:
    """Add models from the provider's list. New rows are disabled; existing rows are left as they are."""
    from app.services.ai.providers import list_models

    ids = [x.strip() for x in external_ids if x and x.strip()]
    if not ids:
        raise ValidationFailed("no model ids given")
    remote = list_models(p.kind, _cfg(p), transport=transport)
    record_check(p, remote, None)
    by_id = {r["id"]: r for r in remote if r.get("id")}
    now = utcnow()
    source = (p.extra or {}).get("public_models_url") or (p.base_url or "").rstrip("/") + "/models"
    report = {"imported": [], "already_present": [], "not_offered": [], "unpriced": []}
    for rid in ids:
        if db.scalar(select(AIModel).where(AIModel.provider_id == p.id, AIModel.model_name == rid)):
            report["already_present"].append(rid)
            continue
        r = by_id.get(rid)
        if r is None:
            report["not_offered"].append(rid)
            continue
        priced = r.get("input") is not None and r.get("output") is not None
        fam, mtype = family_detect(rid, r.get("display_name"), db)
        m = AIModel(provider_id=p.id, model_name=rid, model_type=mtype, display_name=r.get("display_name") or rid, currency="USD",
                    input_price_per_mtok=Decimal(str(r["input"])) if priced else Decimal(0),
                    output_price_per_mtok=Decimal(str(r["output"])) if priced else Decimal(0),
                    cached_input_price_per_mtok=Decimal(str(r["cached"])) if r.get("cached") is not None else None,
                    context_window=int(r.get("context_window") or 0) or 128000,
                    max_output_tokens=int(r.get("max_output_tokens") or 0) or 8192,
                    default_params={}, enabled=False, price_rules={}, reasoning_params={},
                    price_source=source if priced else None, price_checked_on=now.date().isoformat() if priced else None,
                    available=True, availability_checked_at=now,
                    availability_note=(f"imported from the provider's list by {by}; disabled until reviewed and benchmarked"
                                       + ("" if priced else "; NO PRICE in the provider's list: enter prices before enabling")),
                    model_family=fam,
                    supported_features=list(r.get("features") or []) if isinstance(r.get("features"), list) else [],
                    benchmark_status="untested")
        if apply_spec(m, r):
            report.setdefault("machine_translation", []).append(rid)
        db.add(m)
        db.flush()
        from app.services.translation.engine import capabilities

        capabilities.seed_from_sources(db, m, r, by=by)
        if priced:
            record_price(db, m, source, by)
        report["imported"].append(rid)
        if not priced:
            report["unpriced"].append(rid)
    db.flush()
    return report


def unpriced(m: AIModel) -> bool:
    """A paid model whose cost cannot be reserved: no input and no output price."""
    return not (m.input_price_per_mtok or 0) and not (m.output_price_per_mtok or 0) and not (m.price_rules or {}).get("per_image")


def family_of(model_id: str, display_name: str | None = None, db: Session | None = None) -> str | None:
    """Family only where the provider's own id or name says it; otherwise None (set by a person)."""
    return family_detect(model_id, display_name, db)[0]


def _price_tuple(m) -> tuple:
    def d(x):
        return None if x is None else Decimal(str(x)).quantize(Decimal("0.000001"))
    rules = {k: v for k, v in (m.price_rules or {}).items() if k != "match_names"}
    return (d(m.input_price_per_mtok or 0), d(m.output_price_per_mtok or 0), d(m.cached_input_price_per_mtok),
            d(m.reasoning_price_per_mtok), m.currency, json.dumps(rules, sort_keys=True))


def record_price(db: Session, m: AIModel, source: str | None, by: str | None) -> AIModelPrice | None:
    """Append a price-history row when the model's tariff differs from the last recorded one."""
    db.flush()
    last = db.scalar(select(AIModelPrice).where(AIModelPrice.model_id == m.id)
                     .order_by(AIModelPrice.recorded_at.desc()).limit(1))
    if last is not None and _price_tuple(last) == _price_tuple(m):
        return None
    row = AIModelPrice(model_id=m.id, currency=m.currency, input_price_per_mtok=m.input_price_per_mtok or 0,
                       output_price_per_mtok=m.output_price_per_mtok or 0,
                       cached_input_price_per_mtok=m.cached_input_price_per_mtok,
                       reasoning_price_per_mtok=m.reasoning_price_per_mtok,
                       price_rules={k: v for k, v in (m.price_rules or {}).items() if k != "match_names"},
                       source=(source or m.price_source or "manual")[:500], recorded_at=utcnow(), recorded_by=by)
    db.add(row)
    db.flush()
    return row


def price_history(db: Session, model_id) -> list[dict]:
    rows = db.scalars(select(AIModelPrice).where(AIModelPrice.model_id == model_id)
                      .order_by(AIModelPrice.recorded_at.desc())).all()
    f = lambda x: None if x is None else float(x)  # noqa: E731
    return [{"id": str(r.id), "recorded_at": r.recorded_at.isoformat(), "recorded_by": r.recorded_by, "source": r.source,
             "currency": r.currency, "input": f(r.input_price_per_mtok), "output": f(r.output_price_per_mtok),
             "cached": f(r.cached_input_price_per_mtok), "reasoning": f(r.reasoning_price_per_mtok),
             "price_rules": r.price_rules or {}} for r in rows]
