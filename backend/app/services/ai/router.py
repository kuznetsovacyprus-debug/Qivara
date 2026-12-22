"""Model router: task type -> configured route -> primary model, then fallbacks.

Every call: hold if paused / kill switch -> resolve model -> skip open circuits -> answer from the response cache
if the identical request was already paid -> estimate -> atomically reserve budget (and refuse a duplicate still
in flight) -> call -> settle the ledger with the provider's usage at the price in force.

Retries (phase B): only where a retry cannot pay twice: HTTP 429/5xx and connections that were never made, with
exponential backoff (Retry-After honoured), a limited number of times, then the next fallback. A timeout or a
dropped connection after the request was sent leaves the outcome unknown: the call is recorded as "unknown",
its estimated cost stays counted against the budgets, and it is NOT repeated (neither on this model nor on a
fallback) until a person settles it. Nothing about models or prices is hardcoded; all comes from the DB.
"""
import hashlib
import json
import os
import random
import time
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.core.crypto import decrypt
from app.core.db import session_scope
from app.core.errors import AIHeld, BudgetExceeded, LiveCallsDisabled, ProviderError
from app.core.logging import get_logger
from app.models import (
    AICircuit,
    AIEvent,
    AIModel,
    AIModelPrice,
    AIPromptVersion,
    AIProvider,
    AIResponseCache,
    AITaskRoute,
    UsageLedger,
)
from app.models.base import utcnow
from app.services import notify, settings_store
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
        if (p.is_mock or p.kind == "mock") and get_settings().env == "production":
            continue  # mock providers never answer production routes (A1)
        out.append((m, p))
    if not out:
        raise ProviderError(f"Route '{task_type}' has no enabled models", code="no_model")
    return route, out


def _record_prompt(task_type: str, version: str | None, system: str | None) -> None:
    """Prompt version registry. INSERT .. ON CONFLICT: two workers registering the same new version at the same time
    both succeed (A11); the text is stored once with its SHA-256."""
    from sqlalchemy.dialects.postgresql import insert

    if not system:
        return
    sha = hashlib.sha256(system.encode()).hexdigest()
    now = utcnow()
    stmt = insert(AIPromptVersion).values(id=uuid.uuid4(), task_type=task_type,
                                          prompt_version=version or "unversioned", system_sha256=sha,
                                          system_text=system, first_seen_at=now, last_seen_at=now, uses=1)
    stmt = stmt.on_conflict_do_update(index_elements=["task_type", "prompt_version", "system_sha256"],
                                      set_={"last_seen_at": now, "uses": AIPromptVersion.uses + 1})
    with session_scope() as db:
        db.execute(stmt)


def _price_row(db, m: AIModel):
    return db.scalar(select(AIModelPrice).where(AIModelPrice.model_id == m.id)
                     .order_by(AIModelPrice.recorded_at.desc()).limit(1))


def _snap(db, m: AIModel, p: AIProvider) -> dict:
    pr = _price_row(db, m)
    return {"model_id": m.id, "model_name": m.model_name, "currency": m.currency, "pin": m.input_price_per_mtok,
            "pout": m.output_price_per_mtok, "pcached": m.cached_input_price_per_mtok,
            "preason": m.reasoning_price_per_mtok, "mmax": m.max_output_tokens,
            "mparams": dict(m.default_params or {}), "is_mock": p.is_mock or p.kind == "mock", "cfg": _cfg(p),
            "kind": p.kind, "rules": dict(m.price_rules or {}), "rparams": dict(m.reasoning_params or {}),
            "price_id": pr.id if pr else None, "provider": p.name, "mtype": m.model_type or "general_llm"}


def complete_with_model(model_id, req: AIRequest, purpose: str = "benchmark", allow_disabled: bool = False) -> AIResponse:
    """One call to one specific model (Benchmark Lab, Translation Lab, model tests): same budget, ledger, kill switch
    and live-call rules. allow_disabled: a Lab benchmark may test a model that is not enabled for production routes
    (imported models start disabled); its provider must be enabled and it still needs a price to be called."""
    with session_scope() as db:
        m = db.get(AIModel, model_id)
        p = db.get(AIProvider, m.provider_id) if m else None
        if m is None or p is None or not p.enabled or (not m.enabled and not (allow_disabled and purpose == "benchmark")):
            raise ProviderError("model not found or disabled", code="no_model")
        snapshot = [_snap(db, m, p)]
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
    """Run a request through the configured route. Raises AIHeld / BudgetExceeded / ProviderError."""
    with session_scope() as db:
        route, cands = _candidates(db, req.task_type)
        route_params = dict(route.params or {})
        route_max = route.max_output_tokens
        prompt_version = req.prompt_version or route.prompt_version
        snapshot = [_snap(db, m, p) for m, p in cands]
        route_reasoning = route.reasoning or "default"
    return _run(req, snapshot, route_params, route_max, prompt_version, "production", route_reasoning)


# ---------------------------------------------------------------- controls, journal, circuits

def event(kind: str, message: str, *, severity: str = "info", req: AIRequest | None = None, provider: str | None = None,
          model: str | None = None, ledger_id=None, **details) -> None:
    """AI error / stop journal. Own transaction, so it survives the caller's rollback. No keys, no prompt text."""
    with session_scope() as db:
        db.add(AIEvent(created_at=utcnow(), kind=kind, severity=severity, provider_name=provider, model_name=model,
                       task_type=req.task_type if req else None, novel_id=req.novel_id if req else None,
                       chapter_id=req.chapter_id if req else None, locale=req.locale if req else None,
                       job_id=req.job_id if req else None, ledger_id=ledger_id, message=message[:2000],
                       details={k: (str(v) if not isinstance(v, int | float | bool | str | None) else v)
                                for k, v in details.items()}))


def controls() -> dict:
    with session_scope() as db:
        return {"paused": bool(settings_store.get(db, "ai_paused")),
                "kill_switch": bool(settings_store.get(db, "ai_kill_switch")),
                "live_calls_enabled": get_settings().ai_live_calls_enabled}


def _check_hold(req: AIRequest, any_paid: bool) -> None:
    c = controls()
    if c["paused"]:
        event("held", "AI paused: request not sent, job keeps its place in the queue", severity="warning", req=req)
        raise AIHeld("AI calls are paused (Pause). The request was not sent.", code="ai_paused")
    if c["kill_switch"] and any_paid:
        event("held", "Global AI kill switch: paid request not sent", severity="warning", req=req)
        raise AIHeld("Global AI kill switch is on. No paid AI call is sent.", code="ai_kill_switch")


def _setting(key: str):
    with session_scope() as db:
        return settings_store.get(db, key)


def _circuit_keys(snap: dict) -> list[str]:
    return [f"provider:{snap['provider']}", f"model:{snap['model_id']}"]


def _circuit_open(snap: dict) -> str | None:
    """Reason if an open circuit blocks this model; an expired open circuit lets one trial through (half-open)."""
    now = utcnow()
    with session_scope() as db:
        for key in _circuit_keys(snap):
            c = db.get(AICircuit, key)
            if c is None or c.state == "closed":
                continue
            if c.state == "open" and c.open_until and c.open_until > now:
                return f"circuit open for {key} until {c.open_until.isoformat()} ({c.last_error})"
            c.state, c.updated_at = "half_open", now  # cooldown over: one trial call
    return None


def _circuit_result(snap: dict, ok: bool, error: str | None = None, provider_wide: bool = False) -> None:
    now = utcnow()
    threshold = int(_setting("ai_circuit_failure_threshold") or 5)
    cooldown = int(_setting("ai_circuit_cooldown_seconds") or 300)
    opened = None
    with session_scope() as db:
        keys = _circuit_keys(snap) if (ok or provider_wide) else [f"model:{snap['model_id']}"]
        for key in keys:
            c = db.get(AICircuit, key)
            if c is None:
                if ok:
                    continue
                c = AICircuit(key=key, state="closed", consecutive_failures=0, updated_at=now)
                db.add(c)
            if ok:
                c.state, c.consecutive_failures, c.open_until, c.updated_at = "closed", 0, None, now
                continue
            c.consecutive_failures = (c.consecutive_failures or 0) + 1
            c.last_error, c.updated_at = (error or "")[:500], now
            if provider_wide or c.state == "half_open" or c.consecutive_failures >= threshold:
                if c.state != "open":
                    opened = key
                c.state, c.opened_at, c.open_until = "open", now, now + timedelta(seconds=cooldown)
        if opened:
            notify.alert(db, "critical" if provider_wide else "warning", "api", f"AI circuit opened: {opened}",
                         f"{error}"[:300], dedup_key=f"circuit:{opened}:{now.date()}", link="/ai/operations")
    if opened:
        event("circuit_open", f"{opened}: {error}", severity="warning", provider=snap["provider"],
              model=snap["model_name"], cooldown_seconds=cooldown)


def _backoff(n: int, retry_after: float | None) -> float:
    base = float(_setting("ai_backoff_base_seconds") or 0)
    cap = float(_setting("ai_backoff_max_seconds") or 0)
    delay = min(cap, base * (2 ** n)) if base else 0.0
    delay += random.uniform(0, delay * 0.25) if delay else 0.0
    if retry_after:
        delay = max(delay, min(float(retry_after), cap or float(retry_after)))
    return delay


_sleep = time.sleep  # tests replace this


def _idem_key(req: AIRequest, snap: dict, params: dict, max_tokens: int, req_hash: str, purpose: str) -> str:
    raw = json.dumps([req.task_type, str(snap["model_id"]), req_hash, params, max_tokens, req.operation, purpose,
                      req.locale, str(req.chapter_id) if req.chapter_id else None, req.json_mode],
                     ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _cached(key: str) -> AIResponse | None:
    hours = int(_setting("ai_response_cache_hours") or 0)
    if not hours:
        return None
    with session_scope() as db:
        row = db.get(AIResponseCache, key)
        if row is None or row.created_at < utcnow() - timedelta(hours=hours):
            return None
        meta = row.meta or {}
        return AIResponse(text=row.text, input_tokens=0, output_tokens=0, model_name=row.model_name,
                          provider_name=row.provider_name, stop_reason=meta.get("stop_reason"), cost=0.0,
                          from_cache=True, ledger_id=row.ledger_id)


def _cost(resp: AIResponse, snap: dict, req: AIRequest, rules: dict) -> Decimal:
    pin, pout, pcached = effective_prices(snap["pin"], snap["pout"], snap["pcached"], rules, resp.input_tokens)
    if req.operation == "image":
        return _image_cost(rules, resp.units, req.image_size)
    out_tokens, extra = resp.output_tokens, Decimal(0)
    if snap["preason"] is not None and resp.reasoning_tokens:
        # thinking tokens billed at their own rate where the provider publishes one
        r = min(resp.reasoning_tokens, resp.output_tokens)
        out_tokens -= r
        extra = (Decimal(r) * Decimal(snap["preason"]) / Decimal(1_000_000)).quantize(Decimal("0.000001"))
    return cost(resp.input_tokens, out_tokens, pin, pout, resp.cached_input_tokens, pcached) + extra


# ---------------------------------------------------------------- the call loop

def _run(req: AIRequest, snapshot: list, route_params: dict, route_max, prompt_version, purpose: str,
         route_reasoning: str = "default") -> AIResponse:
    mode = req.reasoning or route_reasoning
    _check_hold(req, any_paid=any(not s["is_mock"] for s in snapshot))
    _record_prompt(req.task_type, prompt_version, req.system)
    prompt_text = (req.system or "") + "\n".join(m.content for m in req.messages)
    req_hash = hashlib.sha256(json.dumps([req.system, [m.content for m in req.messages], req.inputs],
                                         ensure_ascii=False).encode()).hexdigest()
    errors: list[str] = []
    etypes: list[str] = []  # error class per failed model (e.g. context_overflow), for callers that can react
    spent = Decimal(0)  # paid calls that produced nothing usable (empty output), reported with the failure
    spent_tokens = {"input": 0, "output": 0}
    max_retries = int(_setting("ai_max_retries") or 0)
    dedup_minutes = int(_setting("ai_inflight_dedup_minutes") or 0)
    for idx, snap in enumerate(snapshot):
        cfg, model_name, is_mock, rules, rp = snap["cfg"], snap["model_name"], snap["is_mock"], snap["rules"], snap["rparams"]
        label = f"{cfg.name}/{model_name}"
        if snap["mtype"] == "machine_translation" and req.adapter != "mt":
            # a dedicated MT model takes only its authors' prompt templates, never our long LLM prompts
            errors.append(f"{label}: machine-translation model, callable only through the specialized MT adapter")
            event("mt_guard", "machine-translation model skipped: request did not come from the MT adapter",
                  severity="warning", req=req, provider=cfg.name, model=model_name)
            continue
        if not is_mock and not get_settings().ai_live_calls_enabled:
            errors.append(f"{label}: live calls disabled")
            continue
        if not is_mock and not cfg.api_key:
            errors.append(f"{label}: API key not configured")
            continue
        if not is_mock and req.operation != "image" and not (snap["pin"] or 0) and not (snap["pout"] or 0):
            # imported without a published price: its cost could not be reserved against the budgets
            errors.append(f"{label}: no price in the catalog")
            continue
        if not is_mock and req.operation == "image" and not (rules or {}).get("per_image"):
            errors.append(f"{label}: no per-image price in the catalog")
            continue  # never run a paid generation whose cost cannot be reserved
        blocked = None if is_mock else _circuit_open(snap)
        if blocked:
            errors.append(f"{label}: {blocked}")
            continue
        want = req.max_output_tokens
        # thinking tokens count as output. Models that think by default get the headroom in every mode, because
        # a gateway may ignore the off switch; the reserve is only a ceiling, unused tokens are not billed
        if want and ((mode == "on" and rp.get("on")) or rp.get("thinks_by_default")):
            want += REASONING_RESERVE_TOKENS
        limits = [x for x in (want, route_max, snap["mmax"]) if x]
        max_tokens = min(limits) if (req.operation == "chat" and limits) else 0
        params = {**snap["mparams"], **(rp.get(mode) or {} if mode in ("off", "on") else {}), **route_params, **req.params}
        key = _idem_key(req, snap, params, max_tokens, req_hash, purpose)
        if not is_mock and req.use_cache and req.operation == "chat":
            hit = _cached(key)
            if hit is not None:
                event("cache_hit", "identical request already paid: stored answer returned, nothing sent", req=req,
                      provider=cfg.name, model=model_name, ledger_id=hit.ledger_id)
                return hit
        strict = req.strict_budget or bool(req.scope_limits) or purpose == "benchmark"
        if strict and req.operation == "chat" and not max_tokens and not is_mock:
            errors.append(f"{label}: no output limit, so the cost upper bound is unknown; not sent")
            continue
        if strict:
            # upper bound, not an average: every token is at least one byte, plus chat template overhead
            est_in = len((prompt_text + "\n".join(req.inputs)).encode()) + 16 * (len(req.messages) + 1) + 32
        else:
            est_in = estimate_tokens(prompt_text + "\n".join(req.inputs))
        pin, pout, _ = effective_prices(snap["pin"], snap["pout"], snap["pcached"], rules, est_in)
        if strict and snap["preason"] is not None:
            pout = max(Decimal(str(pout)), Decimal(str(snap["preason"])))
        est = _image_cost(rules, len(req.inputs), req.image_size) if req.operation == "image" else cost(est_in, max_tokens, pin, pout)
        price_snapshot = {"input": str(snap["pin"]), "output": str(snap["pout"]),
                          "cached": None if snap["pcached"] is None else str(snap["pcached"]),
                          "reasoning": None if snap["preason"] is None else str(snap["preason"]), "rules": rules,
                          "effective_input": str(pin), "effective_output": str(pout), "currency": snap["currency"]}
        first_id = None
        attempt = 0
        while True:
            if attempt:
                _check_hold(req, any_paid=not is_mock)  # Pause / kill switch stop retries too
            ledger = UsageLedger(
                id=uuid.uuid4(), created_at=utcnow(), status="reserved", provider_name=cfg.name, model_name=model_name,
                model_id=snap["model_id"], task_type=req.task_type, novel_id=req.novel_id, chapter_id=req.chapter_id,
                locale=req.locale, job_id=req.job_id, currency=snap["currency"], estimated_cost=est, is_mock=is_mock,
                prompt_version=prompt_version, request_hash=req_hash, fallback_index=idx, purpose=purpose,
                price_id=snap["price_id"], price_snapshot=price_snapshot, attempt=attempt, first_attempt_id=first_id,
                idempotency_key=None if is_mock else key, scopes=sorted(req.scope_limits) or None,
            )
            first_id = first_id or ledger.id
            with session_scope() as db:
                try:
                    # atomic: limits and the duplicate check run under one advisory lock, so parallel jobs can neither
                    # overrun a budget nor send the same paid request twice
                    budget.reserve(db, ledger, dedup_minutes=dedup_minutes if not is_mock else 0,
                                   scope_limits=req.scope_limits)
                except BudgetExceeded as e:
                    db.rollback()
                    event("budget_block", str(e), severity="warning", req=req, provider=cfg.name, model=model_name)
                    raise  # no fallback: limits apply to every model
                except ProviderError as e:
                    db.rollback()
                    event("duplicate_blocked", str(e), severity="warning", req=req, provider=cfg.name, model=model_name)
                    raise
            try:
                ad = ADAPTERS[snap["kind"]]
                if req.operation == "embed":
                    resp = ad.embed(cfg, model_name, req, params)
                elif req.operation == "image":
                    resp = ad.image(cfg, model_name, req, params)
                else:
                    resp = ad.complete(cfg, model_name, req, params, max_tokens)
            except ProviderError as e:
                etype = (e.details or {}).get("error_type") or e.code
                unknown = etype == "outcome_unknown"
                with session_scope() as db:
                    row = db.get(UsageLedger, ledger.id)
                    row.error, row.error_type = str(e)[:1000], etype[:40]
                    if unknown:
                        # may have been processed and billed: keep the estimate counted, wait for a person
                        row.status, row.cost_basis = "unknown", "estimate"
                    else:
                        row.status, row.settled_at, row.actual_cost, row.cost_basis = "failed", utcnow(), Decimal(0), "none"
                    if e.code in ("http_401", "http_403", "config"):
                        notify.alert(db, "critical", "api", f"AI provider {cfg.name} rejected credentials/config",
                                     str(e)[:300], dedup_key=f"provider_auth:{cfg.name}")
                log.warning("ai_call_failed", provider=cfg.name, model=model_name, code=e.code, attempt=attempt)
                if unknown:
                    event("outcome_unknown", f"{label}: {e}. Not repeated: the request may have been processed "
                          "and billed. Settle it in AI Operations after checking the provider's usage.",
                          severity="critical", req=req, provider=cfg.name, model=model_name, ledger_id=ledger.id)
                    if not is_mock:
                        _circuit_result(snap, ok=False, error=str(e))
                    raise ProviderError(f"{label}: outcome unknown after sending; not repeated automatically",
                                        code="outcome_unknown", retryable=False,
                                        details={"ledger_id": str(ledger.id), "spent_cost": str(spent + est)}) from e
                provider_wide = e.code in ("http_401", "http_403") or etype == "insufficient_balance"
                retry_safe = e.retryable and etype not in ("insufficient_balance", "context_overflow")
                if not is_mock:
                    _circuit_result(snap, ok=False, error=f"{e.code}: {str(e)[:200]}", provider_wide=provider_wide)
                if retry_safe and attempt < max_retries and (is_mock or not _circuit_open(snap)):
                    delay = _backoff(attempt, (e.details or {}).get("retry_after"))
                    event("retry", f"{label}: {e.code}; retry {attempt + 1}/{max_retries} in {delay:.1f}s",
                          severity="info", req=req, provider=cfg.name, model=model_name, ledger_id=ledger.id)
                    _sleep(delay)
                    attempt += 1
                    continue
                errors.append(f"{label}: {e.code}" + (f" ({etype})" if etype != e.code else ""))
                etypes.append(etype)
                if idx + 1 < len(snapshot):
                    event("fallback", f"{label} failed ({e.code}); next model in the route", severity="warning",
                          req=req, provider=cfg.name, model=model_name, ledger_id=ledger.id)
                break
            actual = _cost(resp, snap, req, rules)
            basis = "provider_usage" if resp.usage_reported else "estimate"
            if not resp.usage_reported and not is_mock:
                actual = est  # no usage from the provider: our estimate stands, marked as such
            with session_scope() as db:
                row = db.get(UsageLedger, ledger.id)
                row.status, row.settled_at, row.actual_cost, row.cost_basis = "settled", utcnow(), actual, basis
                row.input_tokens, row.output_tokens, row.latency_ms = resp.input_tokens, resp.output_tokens, resp.latency_ms
                row.cached_input_tokens, row.reasoning_tokens = resp.cached_input_tokens, resp.reasoning_tokens or None
                if _empty(req, resp):  # paid but unusable (e.g. the whole limit went to reasoning)
                    row.error, row.error_type = f"empty_output: {resp.output_tokens} output tokens, no answer text", "empty_output"
            if not is_mock:
                _circuit_result(snap, ok=True)
            if _empty(req, resp):
                errors.append(f"{label}: empty_output ({resp.output_tokens} output tokens)")
                spent += actual
                spent_tokens["input"] += resp.input_tokens
                spent_tokens["output"] += resp.output_tokens
                log.warning("ai_empty_output", provider=cfg.name, model=model_name, output_tokens=resp.output_tokens)
                event("empty_output", f"{label}: paid answer without text ({resp.output_tokens} output tokens)",
                      severity="warning", req=req, provider=cfg.name, model=model_name, ledger_id=ledger.id)
                break
            if not is_mock and req.operation == "chat":
                with session_scope() as db:
                    row = db.get(AIResponseCache, key) or AIResponseCache(key=key)
                    row.created_at, row.ledger_id, row.model_name, row.provider_name = utcnow(), ledger.id, model_name, cfg.name
                    row.text, row.meta = resp.text, {"stop_reason": resp.stop_reason, "input_tokens": resp.input_tokens,
                                                     "output_tokens": resp.output_tokens}
                    db.merge(row)
            resp.cost, resp.currency, resp.is_mock, resp.ledger_id = float(actual), snap["currency"], is_mock, ledger.id
            return resp
    event("all_failed", "All models of the route failed: " + "; ".join(errors)[:1500], severity="warning", req=req)
    raise ProviderError("All models for route failed: " + "; ".join(errors),
                        code="all_providers_failed" if not all("disabled" in e for e in errors) else "ai_live_calls_disabled",
                        retryable=any("http_" in e or "connect_failed" in e or "circuit open" in e for e in errors),
                        details={"spent_cost": str(spent), "spent_tokens": spent_tokens, "error_types": etypes,
                                 **({"error_type": etypes[0]} if etypes and len(set(etypes)) == 1 else {})})


__all__ = ["complete", "complete_with_model", "controls", "event", "BudgetExceeded", "LiveCallsDisabled", "AIHeld"]
