"""Model router: task type -> configured route -> primary model, then fallbacks.

Every call is: resolve model -> refuse if live calls disabled -> estimate -> reserve budget -> call ->
settle ledger with actual usage. Nothing about models or prices is hardcoded; all comes from the DB.
"""
import hashlib
import json
import os
import uuid
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.core.crypto import decrypt
from app.core.db import session_scope
from app.core.errors import BudgetExceeded, LiveCallsDisabled, ProviderError
from app.core.logging import get_logger
from app.models import AIModel, AIPromptVersion, AIProvider, AITaskRoute, UsageLedger
from app.models.base import utcnow
from app.services import notify
from app.services.ai import budget
from app.services.ai.base import AIRequest, AIResponse, ProviderConfig
from app.services.ai.pricing import cost, effective_prices, estimate_tokens
from app.services.ai.providers import ADAPTERS

log = get_logger(__name__)


def provider_api_key(p: AIProvider) -> str | None:
    if p.api_key_enc:
        return decrypt(p.api_key_enc)
    if p.api_key_env:
        return os.environ.get(p.api_key_env)
    return None


def _cfg(p: AIProvider) -> ProviderConfig:
    return ProviderConfig(name=p.name, kind=p.kind, base_url=p.base_url, api_key=provider_api_key(p),
                          timeout=float(p.timeout_seconds or get_settings().ai_default_timeout_seconds),
                          extra=dict(p.extra or {}), auth_type=p.auth_type or "bearer")


def _candidates(db, task_type: str) -> tuple[AITaskRoute, list[tuple[AIModel, AIProvider]]]:
    route = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == task_type))
    if route is None or not route.enabled:
        raise ProviderError(f"No enabled AI route configured for task '{task_type}'", code="no_route")
    ids = [route.primary_model_id] + [uuid.UUID(str(x)) for x in (route.fallback_model_ids or [])]
    out = []
    for mid in ids:
        m = db.get(AIModel, mid)
        if m is None or not m.enabled:
            continue
        p = db.get(AIProvider, m.provider_id)
        if p is None or not p.enabled:
            continue
        out.append((m, p))
    if not out:
        raise ProviderError(f"Route '{task_type}' has no enabled models", code="no_model")
    return route, out


def _record_prompt(task_type: str, version: str | None, system: str | None) -> None:
    if not system:
        return
    sha = hashlib.sha256(system.encode()).hexdigest()
    now = utcnow()
    with session_scope() as db:
        row = db.scalar(select(AIPromptVersion).where(AIPromptVersion.task_type == task_type,
                                                      AIPromptVersion.prompt_version == (version or "unversioned"),
                                                      AIPromptVersion.system_sha256 == sha))
        if row is None:
            db.add(AIPromptVersion(task_type=task_type, prompt_version=version or "unversioned", system_sha256=sha,
                                   system_text=system, first_seen_at=now, last_seen_at=now, uses=1))
        else:
            row.last_seen_at, row.uses = now, row.uses + 1


def _snap(m: AIModel, p: AIProvider) -> tuple:
    return (m.id, m.model_name, m.currency, m.input_price_per_mtok, m.output_price_per_mtok,
            m.cached_input_price_per_mtok, m.max_output_tokens, dict(m.default_params or {}),
            p.is_mock or p.kind == "mock", _cfg(p), p.kind, dict(m.price_rules or {}), dict(m.reasoning_params or {}))


def complete_with_model(model_id, req: AIRequest, purpose: str = "benchmark") -> AIResponse:
    """One call to one specific model (Benchmark Lab, model tests): same budget, ledger and live-call rules."""
    with session_scope() as db:
        m = db.get(AIModel, model_id)
        p = db.get(AIProvider, m.provider_id) if m else None
        if m is None or p is None or not m.enabled or not p.enabled:
            raise ProviderError("model not found or disabled", code="no_model")
        snapshot = [_snap(m, p)]
    return _run(req, snapshot, {}, None, req.prompt_version, purpose, "default")


REASONING_RESERVE_TOKENS = 16000


def _image_cost(rules: dict | None, n: int, size: str | None) -> Decimal:
    """Image models are priced per image in the catalog: price_rules {"per_image": 0.04,
    "per_image_by_size": {"1536x1024": 0.06}}. No price -> no paid call (see _run)."""
    r = rules or {}
    unit = (r.get("per_image_by_size") or {}).get(size or "") or r.get("per_image") or 0
    return Decimal(str(unit)) * n


def _empty(req: AIRequest, resp: AIResponse) -> bool:
    if req.operation == "embed":
        return not resp.embeddings or not all(resp.embeddings)
    if req.operation == "image":
        return not resp.units
    return not (resp.text or "").strip()


def complete(req: AIRequest) -> AIResponse:
    """Run a request through the configured route. Raises BudgetExceeded / ProviderError."""
    with session_scope() as db:
        route, cands = _candidates(db, req.task_type)
        route_params = dict(route.params or {})
        route_max = route.max_output_tokens
        prompt_version = req.prompt_version or route.prompt_version
        snapshot = [_snap(m, p) for m, p in cands]
        route_reasoning = route.reasoning or "default"
    return _run(req, snapshot, route_params, route_max, prompt_version, "production", route_reasoning)


def _run(req: AIRequest, snapshot: list, route_params: dict, route_max, prompt_version, purpose: str,
         route_reasoning: str = "default") -> AIResponse:
    mode = req.reasoning or route_reasoning
    _record_prompt(req.task_type, prompt_version, req.system)
    prompt_text = (req.system or "") + "\n".join(m.content for m in req.messages)
    req_hash = hashlib.sha256(json.dumps([req.system, [m.content for m in req.messages]], ensure_ascii=False)
                              .encode()).hexdigest()
    errors: list[str] = []
    spent = Decimal(0)  # paid calls that produced nothing usable (empty output), reported with the failure
    spent_tokens = {"input": 0, "output": 0}
    for idx, (model_id, model_name, currency, pin0, pout0, pcached0, mmax, mparams, is_mock, cfg, kind, rules,
              rparams) in enumerate(snapshot):
        if not is_mock and not get_settings().ai_live_calls_enabled:
            errors.append(f"{cfg.name}/{model_name}: live calls disabled")
            continue
        if not is_mock and not cfg.api_key:
            errors.append(f"{cfg.name}/{model_name}: API key not configured")
            continue
        if not is_mock and req.operation != "image" and not (pin0 or 0) and not (pout0 or 0):
            # imported without a published price: its cost could not be reserved against the budgets
            errors.append(f"{cfg.name}/{model_name}: no price in the catalog")
            continue
        want = req.max_output_tokens
        rp = rparams or {}
        # thinking tokens count as output. Models that think by default get the headroom in every mode, because
        # a gateway may ignore the off switch; the reserve is only a ceiling, unused tokens are not billed
        if want and ((mode == "on" and rp.get("on")) or rp.get("thinks_by_default")):
            want += REASONING_RESERVE_TOKENS
        max_tokens = min(x for x in (want, route_max, mmax) if x) if req.operation == "chat" else 0
        est_in = estimate_tokens(prompt_text + "\n".join(req.inputs))
        pin, pout, pcached = effective_prices(pin0, pout0, pcached0, rules, est_in)
        if req.operation == "image":
            if not is_mock and not (rules or {}).get("per_image"):
                errors.append(f"{cfg.name}/{model_name}: no per-image price in the catalog")
                continue  # never run a paid generation whose cost cannot be reserved
            est = _image_cost(rules, len(req.inputs), req.image_size)
        else:
            est = cost(est_in, max_tokens, pin, pout)
        ledger = UsageLedger(
            id=uuid.uuid4(), created_at=utcnow(), status="reserved", provider_name=cfg.name, model_name=model_name,
            model_id=model_id, task_type=req.task_type, novel_id=req.novel_id, chapter_id=req.chapter_id,
            locale=req.locale, job_id=req.job_id, currency=currency, estimated_cost=est, is_mock=is_mock,
            prompt_version=prompt_version, request_hash=req_hash, fallback_index=idx, purpose=purpose,
        )
        with session_scope() as db:
            budget.reserve(db, ledger)  # raises BudgetExceeded -> no fallback: limits apply to every model
        # reasoning switch: only where the model's catalog entry says how (models without a switch run as they are)
        params = {**mparams, **(rparams.get(mode) or {} if mode in ("off", "on") else {}), **route_params, **req.params}
        try:
            ad = ADAPTERS[kind]
            if req.operation == "embed":
                resp = ad.embed(cfg, model_name, req, params)
            elif req.operation == "image":
                resp = ad.image(cfg, model_name, req, params)
            else:
                resp = ad.complete(cfg, model_name, req, params, max_tokens)
        except ProviderError as e:
            with session_scope() as db:
                row = db.get(UsageLedger, ledger.id)
                row.status, row.error, row.settled_at, row.actual_cost = "failed", str(e)[:1000], utcnow(), Decimal(0)
                if e.code in ("http_401", "http_403", "config"):
                    notify.alert(db, "critical", "api", f"AI provider {cfg.name} rejected credentials/config",
                                 str(e)[:300], dedup_key=f"provider_auth:{cfg.name}")
            errors.append(f"{cfg.name}/{model_name}: {e.code}")
            log.warning("ai_call_failed", provider=cfg.name, model=model_name, code=e.code)
            continue
        pin, pout, pcached = effective_prices(pin0, pout0, pcached0, rules, resp.input_tokens)
        if req.operation == "image":
            actual = _image_cost(rules, resp.units, req.image_size)
        else:
            actual = cost(resp.input_tokens, resp.output_tokens, pin, pout, resp.cached_input_tokens, pcached)
        with session_scope() as db:
            row = db.get(UsageLedger, ledger.id)
            row.status, row.settled_at, row.actual_cost = "settled", utcnow(), actual
            row.input_tokens, row.output_tokens, row.latency_ms = resp.input_tokens, resp.output_tokens, resp.latency_ms
            row.cached_input_tokens = resp.cached_input_tokens
            if _empty(req, resp):  # paid but unusable (e.g. the whole limit went to reasoning)
                row.error = f"empty_output: {resp.output_tokens} output tokens, no answer text"
        if _empty(req, resp):
            errors.append(f"{cfg.name}/{model_name}: empty_output ({resp.output_tokens} output tokens)")
            spent += actual
            spent_tokens["input"] += resp.input_tokens
            spent_tokens["output"] += resp.output_tokens
            log.warning("ai_empty_output", provider=cfg.name, model=model_name, output_tokens=resp.output_tokens)
            continue
        resp.cost, resp.currency, resp.is_mock, resp.ledger_id = float(actual), currency, is_mock, ledger.id
        return resp
    raise ProviderError("All models for route failed: " + "; ".join(errors),
                        code="all_providers_failed" if not all("disabled" in e for e in errors) else "ai_live_calls_disabled",
                        retryable=any("http_" in e or "timeout" in e or "network" in e for e in errors),
                        details={"spent_cost": str(spent), "spent_tokens": spent_tokens})


__all__ = ["complete", "complete_with_model", "BudgetExceeded", "LiveCallsDisabled"]
