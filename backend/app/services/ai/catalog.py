"""AI provider catalog, free availability check and production profiles (Economy / Balanced / Premium).

The catalog (providers, models, prices, price rules, proposed profiles) is data in backend/data/, loaded into
the DB and editable in the admin. Keys are never stored here: providers name the environment variable that
holds their key on the server, and nothing in this module returns or logs a key.
"""
import json
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, ValidationFailed
from app.models import AIModel, AIProfile, AIProvider, AITaskRoute
from app.models.ai import TASK_TYPES
from app.models.base import utcnow
from app.services import settings_store
from app.services.ai import families, registry

DATA = Path(__file__).resolve().parents[3] / "data"


def latest_catalog_file() -> Path:
    files = sorted(DATA.glob("ai_catalog_*.json"))
    if not files:
        raise FactoryError("no AI catalog file in backend/data", code="no_catalog")
    return files[-1]


def _d(x):
    return None if x is None else Decimal(str(x))


def seed_catalog(db: Session, path: Path | None = None) -> dict:
    """Idempotent. New providers/models are added; catalog prices update a model only when the file is newer
    than the date its prices were last checked (admin edits made later are kept)."""
    data = json.loads((path or latest_catalog_file()).read_text(encoding="utf-8"))
    families.seed_families(db)
    day = data["checked_on"]
    stats = {"providers_added": 0, "models_added": 0, "models_repriced": 0, "profiles": 0}
    provs = {}
    for p in data["providers"]:
        row = db.scalar(select(AIProvider).where(AIProvider.name == p["name"]))
        if row is None:
            row = AIProvider(name=p["name"], kind=p["kind"], base_url=p.get("base_url"), api_key_env=p.get("api_key_env"),
                             enabled=True, is_mock=False, extra=p.get("extra") or {}, timeout_seconds=p.get("timeout_seconds"))
            db.add(row)
            db.flush()
            stats["providers_added"] += 1
        else:
            row.extra = {**(p.get("extra") or {}), **(row.extra or {})}
        provs[p["name"]] = row
    by_name = {}
    for m in data["models"]:
        prov = provs[m["provider"]]
        row = db.scalar(select(AIModel).where(AIModel.provider_id == prov.id, AIModel.model_name == m["model_name"]))
        fields = dict(input_price_per_mtok=_d(m["input"]), output_price_per_mtok=_d(m["output"]),
                      cached_input_price_per_mtok=_d(m.get("cached")), price_rules=m.get("price_rules") or {},
                      price_source=m.get("source"), price_checked_on=day, currency="USD",
                      reasoning_params=m.get("reasoning_params") or {})
        if m.get("match_names"):
            fields["price_rules"] = {**fields["price_rules"], "match_names": m["match_names"]}
        if row is None:
            row = AIModel(provider_id=prov.id, model_name=m["model_name"], display_name=m.get("display_name"),
                          context_window=m.get("context_window") or 128000,
                          max_output_tokens=m.get("max_output_tokens") or 8192, tier=m.get("tier"),
                          default_params=m.get("default_params") or {}, enabled=True,
                          model_family=registry.family_of(m["model_name"], m.get("display_name"), db),
                          model_type=m.get("model_type") or "general_llm", **fields)
            families.apply_spec(row, m)
            db.add(row)
            db.flush()
            registry.record_price(db, row, m.get("source") or "catalog " + day, "catalog")
            stats["models_added"] += 1
        elif (row.price_checked_on or "") < day:
            for k, v in fields.items():
                setattr(row, k, v)
            row.tier = row.tier or m.get("tier")
            registry.record_price(db, row, m.get("source") or "catalog " + day, "catalog")
            stats["models_repriced"] += 1
        elif not row.reasoning_params and fields["reasoning_params"]:  # new switch in the catalog, admin set none
            row.reasoning_params = fields["reasoning_params"]
        by_name[m["model_name"]] = row
    for name, prof in data.get("profiles", {}).items():
        routes = {}
        for t in TASK_TYPES:
            r = prof["routes"].get(t) or prof["default"]
            routes[t] = {"primary": str(by_name[r["primary"]].id),
                         "fallbacks": [str(by_name[f].id) for f in r.get("fallbacks", []) if f in by_name],
                         "reasoning": r.get("reasoning", "default")}
        row = db.scalar(select(AIProfile).where(AIProfile.name == name))
        if row is None:
            db.add(AIProfile(name=name, title=prof["title"], description=prof.get("description"), routes=routes))
        else:
            # the definition follows the catalog even while active: re-applying the profile then gives the owner's
            # current choice (applying is a separate, explicit step; live routes do not change here)
            row.title, row.description, row.routes = prof["title"], prof.get("description"), routes
        stats["profiles"] += 1
    db.flush()
    return stats


def check_availability(db: Session, transport=None) -> dict:
    """Ask each provider for its model list (no tokens generated, nothing billed) and mark catalog models."""
    from app.services.ai.providers import list_models
    from app.services.ai.router import _cfg

    report = []
    now = utcnow()
    for p in db.scalars(select(AIProvider).where(AIProvider.is_mock.is_(False)).order_by(AIProvider.name)).all():
        cfg = _cfg(p)
        models = db.scalars(select(AIModel).where(AIModel.provider_id == p.id).order_by(AIModel.model_name)).all()
        entry = {"provider": p.name, "kind": p.kind, "enabled": p.enabled, "key_configured": bool(cfg.api_key),
                 "key_source": f"env {p.api_key_env}" if p.api_key_env else ("stored (encrypted)" if p.api_key_enc else None),
                 "ok": False, "error": None, "remote_count": 0, "remote_models": [], "models": []}
        remote_ids: set = set()
        remote: list = []
        try:
            remote = list_models(p.kind, cfg, transport=transport)
            remote_ids = {r["id"] for r in remote if r.get("id")}
            entry.update(ok=True, remote_count=len(remote_ids), remote_models=sorted(remote_ids)[:300])
            if remote and "key_check" in remote[0]:
                entry["key_check"] = remote[0]["key_check"] or "no key"
            registry.record_check(p, remote, None, now)
        except FactoryError as e:
            entry["error"] = f"{e.code}: {str(e)[:200]}"
            registry.record_check(p, None, e, now)
        entry["connection_status"] = p.connection_status
        by_id = {r["id"]: r for r in remote if r.get("id")}
        by_display = {(r.get("display_name") or "").strip().lower(): r for r in remote if r.get("display_name")}
        for m in models:
            if entry["ok"] and m.model_name not in by_id:
                # gateways name models by their own ids: resolve the catalog entry by its display name
                hit = None
                for alias in [m.display_name or "", *((m.price_rules or {}).get("match_names") or [])]:
                    hit = by_display.get(alias.strip().lower())
                    if hit:
                        break
                if hit and not db.scalar(select(AIModel).where(AIModel.provider_id == p.id, AIModel.model_name == hit["id"])):
                    entry.setdefault("renamed", []).append({"from": m.model_name, "to": hit["id"]})
                    m.model_name = hit["id"]
            r = by_id.get(m.model_name)
            if r and r.get("input") is not None and r.get("output") is not None:
                # live prices published by the gateway itself replace the catalog file's copy
                changed = (float(m.input_price_per_mtok or 0), float(m.output_price_per_mtok or 0)) != (r["input"], r["output"])
                m.input_price_per_mtok, m.output_price_per_mtok = Decimal(str(r["input"])), Decimal(str(r["output"]))
                if r.get("cached") is not None:
                    m.cached_input_price_per_mtok = Decimal(str(r["cached"]))
                if r.get("context_window"):
                    m.context_window = int(r["context_window"])
                if r.get("max_output_tokens"):
                    m.max_output_tokens = int(r["max_output_tokens"])
                m.price_source, m.price_checked_on = cfg.extra["public_models_url"], now.date().isoformat()
                registry.record_price(db, m, cfg.extra["public_models_url"], "availability-check")
                if changed:
                    entry.setdefault("repriced", []).append(m.model_name)
            if entry["ok"]:
                kc = entry.get("key_check")
                if m.model_name not in remote_ids:
                    m.available, m.availability_note = False, "not in the provider's model list"
                elif not cfg.api_key:
                    m.available, m.availability_note = False, "listed by the provider, but no API key on the server"
                else:
                    m.available = True
                    m.availability_note = None if kc in (None, "valid") else f"listed; key {kc}"
            else:
                m.available = False if not cfg.api_key else None
                m.availability_note = entry["error"]
            m.availability_checked_at = now
            entry["models"].append(model_summary(m))
        report.append(entry)
    out = {"checked_at": now.isoformat(), "providers": report}
    settings_store.set_value(db, "ai_last_availability", out, by="availability-check")
    return out


def model_summary(m: AIModel) -> dict:
    return {"id": str(m.id), "model_name": m.model_name, "display_name": m.display_name, "tier": m.tier,
            "enabled": m.enabled, "available": m.available, "note": m.availability_note,
            "input": float(m.input_price_per_mtok or 0), "output": float(m.output_price_per_mtok or 0),
            "cached": float(m.cached_input_price_per_mtok) if m.cached_input_price_per_mtok is not None else None,
            "price_rules": m.price_rules or {}, "reasoning_params": m.reasoning_params or {}, "price_source": m.price_source, "price_checked_on": m.price_checked_on,
            "context_window": m.context_window, "max_output_tokens": m.max_output_tokens}


def apply_profile(db: Session, name: str, by: str) -> dict:
    prof = db.scalar(select(AIProfile).where(AIProfile.name == name))
    if prof is None:
        raise ValidationFailed("profile not found", code="not_found")
    changed = []
    for task, r in prof.routes.items():
        if task not in TASK_TYPES:
            continue
        ids = [r["primary"], *r.get("fallbacks", [])]
        for mid in ids:
            if db.get(AIModel, mid) is None:
                raise ValidationFailed(f"profile {name}: model {mid} for {task} no longer exists", code="invalid_profile")
        route = db.scalar(select(AITaskRoute).where(AITaskRoute.task_type == task))
        if route is None:
            route = AITaskRoute(task_type=task, primary_model_id=r["primary"])
            db.add(route)
        route.primary_model_id, route.fallback_model_ids, route.enabled = r["primary"], r.get("fallbacks", []), True
        route.reasoning = r.get("reasoning", "default")
        if r.get("params") is not None:
            route.params = r["params"]
        if r.get("max_output_tokens"):
            route.max_output_tokens = r["max_output_tokens"]
        changed.append(task)
    for other in db.scalars(select(AIProfile)).all():
        other.is_active = other.id == prof.id
    prof.applied_at, prof.applied_by = utcnow(), by
    settings_store.set_value(db, "ai_active_profile", name, by=by)
    db.flush()
    return {"profile": name, "routes": changed}


def profile_view(db: Session, prof: AIProfile) -> dict:
    names = {str(m.id): m for m in db.scalars(select(AIModel)).all()}

    def nm(mid):
        m = names.get(str(mid))
        return {"id": str(mid), "model_name": m.model_name if m else "?", "available": m.available if m else None,
                "input": float(m.input_price_per_mtok) if m else None, "output": float(m.output_price_per_mtok) if m else None}

    return {"id": str(prof.id), "name": prof.name, "title": prof.title, "description": prof.description,
            "is_active": prof.is_active, "applied_at": prof.applied_at.isoformat() if prof.applied_at else None,
            "applied_by": prof.applied_by,
            "routes": {t: {"primary": nm(r["primary"]), "fallbacks": [nm(f) for f in r.get("fallbacks", [])],
                           "reasoning": r.get("reasoning", "default")}
                       for t, r in sorted(prof.routes.items())}}
