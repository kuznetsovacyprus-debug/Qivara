"""Users, API keys, settings, audit log, system info."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import admin, viewer
from app.api.routes.auth import user_out
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import ROLE_RANK, generate_api_key, hash_password
from app.models import ApiKey, AuditLog, User
from app.models.base import utcnow
from app.services import audit, notify, settings_store
from app.services.audit import Actor

router = APIRouter(prefix="/api", tags=["admin"])


class UserIn(BaseModel):
    email: EmailStr
    password: str
    role: str = "viewer"
    display_name: str | None = None


class UserPatch(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    display_name: str | None = None
    password: str | None = None
    locale: str | None = None


@router.get("/users")
def list_users(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.created_at)).all()]


@router.post("/users", status_code=201)
def create_user(body: UserIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if body.role not in ROLE_RANK:
        raise HTTPException(400, "Invalid role")
    if db.scalar(select(User).where(User.email == body.email.lower())):
        raise HTTPException(409, "Email already exists")
    try:
        u = User(email=body.email.lower(), password_hash=hash_password(body.password), role=body.role,
                 display_name=body.display_name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.add(u)
    db.flush()
    audit.record(db, actor, "user.created", "user", u.id, {"email": u.email, "role": u.role})
    db.commit()
    return user_out(u)


@router.patch("/users/{user_id}")
def update_user(user_id: uuid.UUID, body: UserPatch, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "User not found")
    changes = body.model_dump(exclude_none=True)
    if "role" in changes and changes["role"] not in ROLE_RANK:
        raise HTTPException(400, "Invalid role")
    if str(u.id) == actor.id and (changes.get("role", "admin") != "admin" or changes.get("is_active") is False):
        raise HTTPException(400, "You cannot demote or deactivate yourself")
    if "password" in changes:
        try:
            u.password_hash = hash_password(changes.pop("password"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        u.token_version += 1
        changes["password"] = "changed"  # noqa: S105 - audit marker, not a secret
    for k, v in changes.items():
        if k != "password":
            setattr(u, k, v)
    if "role" in changes or changes.get("is_active") is False:
        u.token_version += 1
    audit.record(db, actor, "user.updated", "user", u.id, changes)
    db.commit()
    return user_out(u)


class ApiKeyIn(BaseModel):
    name: str
    role: str = "viewer"
    scopes: list[str] = []
    expires_at: datetime | None = None


def key_out(k: ApiKey) -> dict:
    return {"id": str(k.id), "name": k.name, "prefix": k.prefix, "role": k.role, "scopes": k.scopes,
            "created_at": k.created_at.isoformat(), "expires_at": k.expires_at.isoformat() if k.expires_at else None,
            "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None}


@router.get("/api-keys")
def list_keys(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    return [key_out(k) for k in db.scalars(select(ApiKey).order_by(ApiKey.created_at.desc())).all()]


@router.post("/api-keys", status_code=201)
def create_key(body: ApiKeyIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if body.role not in ROLE_RANK:
        raise HTTPException(400, "Invalid role")
    raw, prefix, h = generate_api_key()
    k = ApiKey(name=body.name, prefix=prefix, key_hash=h, role=body.role, scopes=body.scopes,
               expires_at=body.expires_at, created_by_id=uuid.UUID(actor.id) if actor.type == "user" else None)
    db.add(k)
    db.flush()
    audit.record(db, actor, "api_key.created", "api_key", k.id, {"name": k.name, "role": k.role})
    db.commit()
    return {**key_out(k), "key": raw, "warning": "Store this key now. It cannot be shown again."}


@router.post("/api-keys/{key_id}/revoke")
def revoke_key(key_id: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if k is None:
        raise HTTPException(404, "Key not found")
    k.revoked_at = utcnow()
    audit.record(db, actor, "api_key.revoked", "api_key", k.id)
    db.commit()
    return key_out(k)


@router.get("/settings")
def get_settings_api(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return settings_store.all_settings(db)


@router.put("/settings/{key}")
def put_setting(key: str, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    if key == "operating_mode" and body.get("value") not in ("manual", "semi_automatic", "automatic"):
        raise HTTPException(400, "operating_mode must be manual | semi_automatic | automatic")
    try:
        settings_store.set_value(db, key, body.get("value"), actor.label)
    except KeyError as e:
        raise HTTPException(404, "Unknown setting") from e
    audit.record(db, actor, "settings.updated", "setting", key, {"value": body.get("value")})
    db.commit()
    return settings_store.all_settings(db)


@router.get("/system/config")
def system_config(actor: Actor = Depends(viewer)):
    s = get_settings()
    return {
        "env": s.env, "ai_live_calls_enabled": s.ai_live_calls_enabled,
        "telegram_configured": notify.telegram_configured(), "report_timezone": s.report_timezone,
        "daily_report_hour": s.daily_report_hour, "require_admin_mfa": s.require_admin_mfa,
        "fetch_allow_private_hosts": s.fetch_allow_private_hosts, "monitor_tick_seconds": s.monitor_tick_seconds,
    }


@router.get("/audit")
def audit_log(action: str | None = None, target_id: str | None = None, limit: int = 200,
              actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    q = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(min(limit, 1000))
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    if target_id:
        q = q.where(AuditLog.target_id == target_id)
    return [{"id": str(a.id), "created_at": a.created_at.isoformat(), "actor": a.actor_label, "actor_type": a.actor_type,
             "action": a.action, "target_type": a.target_type, "target_id": a.target_id, "details": a.details,
             "ip": a.ip} for a in db.scalars(q).all()]
