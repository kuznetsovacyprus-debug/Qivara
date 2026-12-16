import csv
import io
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import admin, operator, viewer
from app.core.config import get_settings
from app.core.crypto import encrypt, mask
from app.core.db import get_db
from app.core.errors import BudgetExceeded, ProviderError, ValidationFailed
from app.models import AIModel, AIModelFamily, AIProvider, AITaskRoute, Budget, UsageLedger
from app.models.ai import (
    AUTH_TYPES,
    BENCHMARK_STATUSES,
    BUDGET_SCOPES,
    MODEL_TYPES,
    PROVIDER_KINDS,
    TASK_TYPES,
)
from app.services import audit
from app.services.ai import budget as budget_svc
from app.services.ai import families, registry
from app.services.ai import router as ai_router
from app.services.ai.base import AIMessage, AIRequest
from app.services.audit import Actor

router = APIRouter(prefix="/api/ai", tags=["ai"])


class ProviderIn(BaseModel):
    name: str
    kind: str
    base_url: str | None = None
    api_key_env: str | None = None
    api_key: str | None = Field(None, description="Write-only. Stored encrypted.")
    enabled: bool = True
    extra: dict = {}
    timeout_seconds: int | None = None
    auth_type: str = "bearer"
    rate_limits: dict = {}
    data_policy: dict = {}


def provider_out(p: AIProvider) -> dict:
    from app.services.ai.router import provider_api_key

    try:
        key_present = bool(provider_api_key(p))
    except RuntimeError:
        key_present = False
    return {"id": str(p.id), "name": p.name, "kind": p.kind, "base_url": p.base_url, "api_key_env": p.api_key_env,
            "api_key_stored": bool(p.api_key_enc), "api_key_masked": mask("x" * 12) if p.api_key_enc else None,
            "api_key_available": key_present, "enabled": p.enabled, "is_mock": p.is_mock or p.kind == "mock",
            "extra": p.extra, "timeout_seconds": p.timeout_seconds, "auth_type": p.auth_type,
            "rate_limits": p.rate_limits or {}, "data_policy": p.data_policy or {}, **registry.provider_status(p)}


@router.get("/meta")
def meta(actor: Actor = Depends(viewer)):
    return {"provider_kinds": PROVIDER_KINDS, "task_types": TASK_TYPES, "auth_types": AUTH_TYPES,
            "budget_scopes": BUDGET_SCOPES, "model_types": MODEL_TYPES}


@router.get("/provider-presets")
def provider_presets(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    out = registry.PRESETS + registry.direct_presets(db)
    db.commit()  # list_families may have seeded an empty table
    return out


# ---------------------------------------------------------------- dynamic family registry, MT specs

@router.get("/families")
def model_families(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = families.list_families(db)
    counts = dict(db.execute(select(AIModel.model_family, func.count()).group_by(AIModel.model_family)).all())
    db.commit()
    return [families.family_out(f, counts.get(f.key, 0)) for f in rows]


@router.post("/families", status_code=201)
def create_family(body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    try:
        f = families.upsert_family(db, body)
    except ValidationFailed as e:
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "ai.family_created", "ai_model_family", f.id, {"key": f.key})
    db.commit()
    return families.family_out(f)


@router.patch("/families/{fid}")
def update_family(fid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    f = db.get(AIModelFamily, fid)
    if f is None:
        raise HTTPException(404, "Family not found")
    try:
        families.upsert_family(db, body, f)
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(400, str(e)) from e
    audit.record(db, actor, "ai.family_updated", "ai_model_family", f.id, {"fields": sorted(body)})
    db.commit()
    return families.family_out(f)


@router.post("/families/reclassify")
def reclassify_models(only_unset: bool = True, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Re-run family / model-type detection over the registry (free, no provider call)."""
    rep = families.reclassify(db, only_unset=only_unset)
    audit.record(db, actor, "ai.models_reclassified", "ai_model", None, {"changed": len(rep["changed"])})
    db.commit()
    return rep


@router.get("/mt-specs")
def mt_specs(actor: Actor = Depends(viewer)):
    """Official facts of dedicated machine-translation models (Hy-MT 1.5 / 2 / 3) and their prompt template sets."""
    return families.specs()


@router.get("/providers")
def providers(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [provider_out(p) for p in db.scalars(select(AIProvider).order_by(AIProvider.name)).all()]


@router.post("/providers", status_code=201)
def create_provider(body: ProviderIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if body.kind not in PROVIDER_KINDS:
        raise HTTPException(400, f"kind must be one of {PROVIDER_KINDS}")
    if body.auth_type not in AUTH_TYPES:
        raise HTTPException(400, f"auth_type must be one of {AUTH_TYPES}")
    if db.scalar(select(AIProvider).where(AIProvider.name == body.name)):
        raise HTTPException(409, "A provider with this name exists")
    p = AIProvider(name=body.name, kind=body.kind, base_url=body.base_url, api_key_env=body.api_key_env,
                   api_key_enc=encrypt(body.api_key) if body.api_key else None, enabled=body.enabled,
                   extra=body.extra, timeout_seconds=body.timeout_seconds, is_mock=body.kind == "mock",
                   auth_type=body.auth_type, rate_limits=body.rate_limits, data_policy=body.data_policy)
    db.add(p)
    db.flush()
    audit.record(db, actor, "ai.provider_created", "ai_provider", p.id, {"name": p.name, "kind": p.kind})
    db.commit()
    return provider_out(p)


@router.patch("/providers/{pid}")
def update_provider(pid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    p = db.get(AIProvider, pid)
    if p is None:
        raise HTTPException(404, "Provider not found")
    changed = []
    if "auth_type" in body and body["auth_type"] not in AUTH_TYPES:
        raise HTTPException(400, f"auth_type must be one of {AUTH_TYPES}")
    for k in ("name", "base_url", "api_key_env", "enabled", "extra", "timeout_seconds", "auth_type", "rate_limits",
              "data_policy"):
        if k in body:
            setattr(p, k, body[k])
            changed.append(k)
    if "api_key" in body:
        p.api_key_enc = encrypt(body["api_key"]) if body["api_key"] else None
        changed.append("api_key")
    audit.record(db, actor, "ai.provider_updated", "ai_provider", p.id, {"fields": changed})
    db.commit()
    return provider_out(p)


def _provider(db: Session, pid: uuid.UUID) -> AIProvider:
    p = db.get(AIProvider, pid)
    if p is None:
        raise HTTPException(404, "Provider not found")
    return p


@router.post("/providers/{pid}/check")
def check_provider(pid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Free connection check: the provider's model list only, nothing is generated or billed."""
    p = _provider(db, pid)
    out = registry.check_connection(db, p)
    audit.record(db, actor, "ai.provider_checked", "ai_provider", p.id, {"status": p.connection_status})
    db.commit()
    return out


@router.get("/providers/{pid}/remote-models")
def provider_remote_models(pid: uuid.UUID, match: str | None = None, actor: Actor = Depends(operator),
                           db: Session = Depends(get_db)):
    p = _provider(db, pid)
    try:
        out = registry.remote_models(db, p, match)
    except ProviderError as e:
        db.commit()  # keep the recorded connection status
        raise HTTPException(502, f"{e.code}: {str(e)[:300]}") from e
    db.commit()
    return out


class ImportIn(BaseModel):
    external_model_ids: list[str] = Field(..., min_length=1, max_length=100)


@router.post("/providers/{pid}/import-models")
def provider_import_models(pid: uuid.UUID, body: ImportIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    p = _provider(db, pid)
    try:
        rep = registry.import_models(db, p, body.external_model_ids, by=actor.label or "admin")
    except ProviderError as e:
        raise HTTPException(502, f"{e.code}: {str(e)[:300]}") from e
    audit.record(db, actor, "ai.models_imported", "ai_provider", p.id, rep)
    db.commit()
    return rep


class ModelIn(BaseModel):
    provider_id: uuid.UUID
    model_name: str
    display_name: str | None = None
    currency: str = "USD"
    input_price_per_mtok: Decimal = Decimal(0)
    output_price_per_mtok: Decimal = Decimal(0)
    cached_input_price_per_mtok: Decimal | None = None
    context_window: int = 128000
    max_output_tokens: int = 8192
    default_params: dict = {}
    enabled: bool = True
    model_family: str | None = None
    reasoning_price_per_mtok: Decimal | None = None
    supported_features: list = []
    supported_languages: list = []
    benchmark_status: str = "untested"
    model_type: str | None = None  # None: detected from the id/name (family registry, MT specs)
    prompt_template_set: str | None = None
    spec_key: str | None = None


def model_out(m: AIModel) -> dict:
    return {"id": str(m.id), "provider_id": str(m.provider_id), "model_name": m.model_name,
            "display_name": m.display_name, "currency": m.currency, "input_price_per_mtok": float(m.input_price_per_mtok),
            "output_price_per_mtok": float(m.output_price_per_mtok),
            "cached_input_price_per_mtok": float(m.cached_input_price_per_mtok) if m.cached_input_price_per_mtok is not None else None,
            "context_window": m.context_window, "max_output_tokens": m.max_output_tokens,
            "default_params": m.default_params, "enabled": m.enabled, "price_rules": m.price_rules or {},
            "price_source": m.price_source, "price_checked_on": m.price_checked_on, "tier": m.tier,
            "reasoning_params": m.reasoning_params or {},
            "available": m.available, "availability_note": m.availability_note,
            "availability_checked_at": m.availability_checked_at.isoformat() if m.availability_checked_at else None,
            "model_family": m.model_family, "supported_features": m.supported_features or [],
            "supported_languages": m.supported_languages or [], "benchmark_status": m.benchmark_status,
            "model_type": m.model_type or "general_llm", "spec_key": m.spec_key,
            "prompt_template_set": m.prompt_template_set,
            "reasoning_price_per_mtok": float(m.reasoning_price_per_mtok) if m.reasoning_price_per_mtok is not None else None}


@router.get("/models")
def models(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [model_out(m) for m in db.scalars(select(AIModel).order_by(AIModel.model_name)).all()]


@router.post("/models", status_code=201)
def create_model(body: ModelIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if db.get(AIProvider, body.provider_id) is None:
        raise HTTPException(404, "Provider not found")
    if body.benchmark_status not in BENCHMARK_STATUSES:
        raise HTTPException(400, f"benchmark_status must be one of {BENCHMARK_STATUSES}")
    data = body.model_dump()
    if data.get("model_type"):
        try:
            families.validate_model_type(data["model_type"], data.get("prompt_template_set"))
        except ValidationFailed as e:
            raise HTTPException(400, str(e)) from e
    fam, mtype = families.detect(body.model_name, body.display_name, db)
    data["model_family"] = data.get("model_family") or fam
    data["model_type"] = data.get("model_type") or mtype
    m = AIModel(**data, price_source="manual", price_checked_on=date.today().isoformat())
    if data["model_type"] == "machine_translation" or families.match_spec(m.model_name, m.display_name):
        families.apply_spec(m, {"context_window": "context_window" in body.model_fields_set,
                                "max_output_tokens": "max_output_tokens" in body.model_fields_set})
    db.add(m)
    db.flush()
    registry.record_price(db, m, "manual", actor.label)
    from app.services.translation.engine import capabilities

    capabilities.seed_from_sources(db, m, None, by=actor.label or "admin")
    audit.record(db, actor, "ai.model_created", "ai_model", m.id, {"model": m.model_name})
    db.commit()
    return model_out(m)


@router.patch("/models/{mid}")
def update_model(mid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    m = db.get(AIModel, mid)
    if m is None:
        raise HTTPException(404, "Model not found")
    allowed = set(ModelIn.model_fields) - {"provider_id"}
    for k, v in body.items():
        if k in allowed:
            setattr(m, k, v)
    p = db.get(AIProvider, m.provider_id)
    if m.enabled and not (p.is_mock or p.kind == "mock") and registry.unpriced(m):
        db.rollback()
        raise HTTPException(400, "Enter the model's input/output prices (from the provider) before enabling it")
    if m.benchmark_status not in BENCHMARK_STATUSES:
        db.rollback()
        raise HTTPException(400, f"benchmark_status must be one of {BENCHMARK_STATUSES}")
    try:
        families.validate_model_type(m.model_type or "general_llm", m.prompt_template_set)
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(400, str(e)) from e
    if families.is_mt(m) and db.scalar(select(AITaskRoute).where(
            (AITaskRoute.primary_model_id == m.id) | AITaskRoute.fallback_model_ids.contains([str(m.id)]))):
        db.rollback()
        raise HTTPException(400, "This model is in a general task route: remove it from the route before marking it "
                                 "MACHINE_TRANSLATION")
    if {"input_price_per_mtok", "output_price_per_mtok", "cached_input_price_per_mtok", "price_rules",
            "reasoning_price_per_mtok"} & set(body):
        if "price_checked_on" not in body:
            m.price_checked_on = date.today().isoformat()  # a manual price edit is newer than the catalog file
        m.price_source = "manual"
        registry.record_price(db, m, "manual", actor.label)
    audit.record(db, actor, "ai.model_updated", "ai_model", m.id, {k: str(v) for k, v in body.items() if k in allowed})
    db.commit()
    return model_out(m)


class RouteIn(BaseModel):
    task_type: str
    primary_model_id: uuid.UUID
    fallback_model_ids: list[uuid.UUID] = []
    max_output_tokens: int | None = None
    params: dict = {}
    prompt_version: str = "v1"
    enabled: bool = True
    reasoning: str = Field("default", pattern="^(default|off|on)$")


def route_out(r: AITaskRoute) -> dict:
    return {"id": str(r.id), "task_type": r.task_type, "primary_model_id": str(r.primary_model_id),
            "fallback_model_ids": r.fallback_model_ids, "max_output_tokens": r.max_output_tokens, "params": r.params,
            "prompt_version": r.prompt_version, "enabled": r.enabled, "reasoning": r.reasoning}


@router.get("/routes")
def routes(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [route_out(r) for r in db.scalars(select(AITaskRoute).order_by(AITaskRoute.task_type)).all()]


@router.put("/routes")
def upsert_route(body: RouteIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if body.task_type not in TASK_TYPES:
        raise HTTPException(400, f"task_type must be one of {TASK_TYPES}")
    for mid in [body.primary_model_id, *body.fallback_model_ids]:
        mm = db.get(AIModel, mid)
        if mm is None:
            raise HTTPException(404, f"Model {mid} not found")
        pp = db.get(AIProvider, mm.provider_id)
        if pp is not None and (pp.is_mock or pp.kind == "mock") and get_settings().env == "production":
            raise HTTPException(400, f"{mm.model_name} is a mock model: mock models are never used by production "
                                     "routes (audit A1)")
        if families.is_mt(mm):
            raise HTTPException(400, f"{mm.model_name} is a MACHINE_TRANSLATION model: it takes only its official "
                                     "prompt templates and is used through the specialized translation adapter, not "
                                     "in general task routes")
    r = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == body.task_type))
    if r is None:
        r = AITaskRoute(task_type=body.task_type, primary_model_id=body.primary_model_id)
        db.add(r)
    r.primary_model_id = body.primary_model_id
    r.fallback_model_ids = [str(x) for x in body.fallback_model_ids]
    r.max_output_tokens, r.params, r.prompt_version, r.enabled = (body.max_output_tokens, body.params,
                                                                   body.prompt_version, body.enabled)
    r.reasoning = body.reasoning
    db.flush()
    audit.record(db, actor, "ai.route_upserted", "ai_route", r.id, {"task_type": r.task_type})
    db.commit()
    return route_out(r)


class TestIn(BaseModel):
    task_type: str
    prompt: str = "Reply with the single word: ok"
    system: str | None = None


@router.post("/test")
def test_call(body: TestIn, actor: Actor = Depends(admin)):
    """Runs a real request through the route (paid if the route uses a real provider and live calls are on)."""
    try:
        r = ai_router.complete(AIRequest(task_type=body.task_type, system=body.system,
                                         messages=[AIMessage("user", body.prompt)], max_output_tokens=200))
    except BudgetExceeded as e:
        raise HTTPException(402, str(e)) from e
    except ProviderError as e:
        raise HTTPException(502, {"code": e.code, "message": str(e)}) from e
    return {"text": r.text[:2000], "provider": r.provider_name, "model": r.model_name, "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens, "cost": r.cost, "currency": r.currency, "is_mock": r.is_mock,
            "latency_ms": r.latency_ms}


# ---- budgets ----
class BudgetIn(BaseModel):
    scope: str
    scope_value: str | None = None
    period: str
    currency: str = "USD"
    limit_amount: Decimal
    alert_threshold_pct: int = 80
    enabled: bool = True


@router.get("/budgets")
def budgets(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return budget_svc.budget_status(db)


@router.post("/budgets", status_code=201)
def create_budget(body: BudgetIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if body.scope not in BUDGET_SCOPES or body.period not in ("day", "month", "total"):
        raise HTTPException(400, "Invalid scope or period")
    if body.scope != "global" and not body.scope_value:
        raise HTTPException(400, "scope_value required")
    b = Budget(**body.model_dump())
    db.add(b)
    db.flush()
    audit.record(db, actor, "budget.created", "budget", b.id, {k: str(v) for k, v in body.model_dump().items()})
    db.commit()
    return {"id": str(b.id)}


@router.patch("/budgets/{bid}")
def update_budget(bid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    b = db.get(Budget, bid)
    if b is None:
        raise HTTPException(404, "Budget not found")
    for k in ("limit_amount", "alert_threshold_pct", "enabled"):
        if k in body:
            setattr(b, k, body[k])
    audit.record(db, actor, "budget.updated", "budget", b.id, {k: str(v) for k, v in body.items()})
    db.commit()
    return {"ok": True}


@router.delete("/budgets/{bid}")
def delete_budget(bid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    b = db.get(Budget, bid)
    if b is None:
        raise HTTPException(404, "Budget not found")
    db.delete(b)
    audit.record(db, actor, "budget.deleted", "budget", bid)
    db.commit()
    return {"ok": True}


# ---- usage & costs ----
@router.get("/usage")
def usage(limit: int = 200, novel_id: uuid.UUID | None = None, actor: Actor = Depends(viewer),
          db: Session = Depends(get_db)):
    q = select(UsageLedger).order_by(UsageLedger.created_at.desc()).limit(min(limit, 1000))
    if novel_id:
        q = q.where(UsageLedger.novel_id == novel_id)
    return [_usage_out(u) for u in db.scalars(q).all()]


def _usage_out(u: UsageLedger) -> dict:
    return {"id": str(u.id), "created_at": u.created_at.isoformat(), "status": u.status, "provider": u.provider_name,
            "model": u.model_name, "task_type": u.task_type, "novel_id": str(u.novel_id) if u.novel_id else None,
            "chapter_id": str(u.chapter_id) if u.chapter_id else None, "locale": u.locale, "currency": u.currency,
            "estimated_cost": float(u.estimated_cost), "actual_cost": float(u.actual_cost) if u.actual_cost is not None else None,
            "input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "latency_ms": u.latency_ms,
            "cached_input_tokens": u.cached_input_tokens, "fallback_index": u.fallback_index, "purpose": u.purpose,
            "prompt_version": u.prompt_version, "is_mock": u.is_mock, "error": u.error}


@router.get("/costs")
def costs(days: int = 30, group_by: str = "day", actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    since = datetime.now().astimezone() - timedelta(days=days)
    col = {"day": func.date_trunc("day", UsageLedger.created_at), "provider": UsageLedger.provider_name,
           "model": UsageLedger.model_name, "task_type": UsageLedger.task_type, "locale": UsageLedger.locale,
           "novel": UsageLedger.novel_id, "chapter": UsageLedger.chapter_id, "purpose": UsageLedger.purpose}.get(group_by)
    if col is None:
        raise HTTPException(400, "group_by must be day|provider|model|task_type|locale|novel|chapter|purpose")
    rows = db.execute(
        select(col, UsageLedger.currency, func.coalesce(func.sum(UsageLedger.actual_cost), 0), func.count(),
               func.coalesce(func.sum(UsageLedger.input_tokens), 0), func.coalesce(func.sum(UsageLedger.output_tokens), 0),
               func.avg(UsageLedger.latency_ms), func.count().filter(UsageLedger.status == "failed"))
        .where(UsageLedger.created_at >= since).group_by(col, UsageLedger.currency).order_by(col)
    ).all()
    return [{"key": (k.isoformat() if isinstance(k, (date, datetime)) else (str(k) if k is not None else None)),
             "currency": c, "cost": float(a), "calls": n, "input_tokens": int(i), "output_tokens": int(o),
             "avg_latency_ms": float(lat) if lat is not None else None, "failed": int(f or 0)}
            for k, c, a, n, i, o, lat, f in rows]


@router.get("/costs.csv")
def costs_csv(days: int = 30, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    since = datetime.now().astimezone() - timedelta(days=days)
    rows = db.scalars(select(UsageLedger).where(UsageLedger.created_at >= since).order_by(UsageLedger.created_at)).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["created_at", "status", "provider", "model", "task_type", "novel_id", "chapter_id", "locale",
                "input_tokens", "cached_input_tokens", "output_tokens", "estimated_cost", "actual_cost", "currency",
                "is_mock", "latency_ms", "purpose", "fallback_index", "prompt_version"])
    for u in rows:
        w.writerow([u.created_at.isoformat(), u.status, u.provider_name, u.model_name, u.task_type, u.novel_id or "",
                    u.chapter_id or "", u.locale or "", u.input_tokens or 0, u.cached_input_tokens or 0,
                    u.output_tokens or 0, u.estimated_cost, u.actual_cost if u.actual_cost is not None else "",
                    u.currency, u.is_mock, u.latency_ms or "", u.purpose or "", u.fallback_index
                    if u.fallback_index is not None else "", u.prompt_version or ""])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=qivara-costs.csv"})
