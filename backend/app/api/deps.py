from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import csrf_matches, decode_token, hash_api_key, role_at_least
from app.models import ApiKey, User
from app.models.base import utcnow
from app.services.audit import Actor

SESSION_COOKIE = "qf_session"
CSRF_COOKIE = "qf_csrf"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def client_ip(request: Request) -> str | None:
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None)


def current_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
        key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(raw)))
        now = datetime.now(UTC)
        if key is None or key.revoked_at or (key.expires_at and key.expires_at < now):
            raise HTTPException(401, "Invalid API key")
        key.last_used_at = utcnow()
        db.commit()
        return Actor("api_key", str(key.id), f"key:{key.name}", role=key.role, ip=client_ip(request),
                     scopes=list(key.scopes or []))
    token = request.cookies.get(SESSION_COOKIE)
    data = decode_token(token) if token else None
    if not data:
        raise HTTPException(401, "Not authenticated")
    user = db.get(User, data["sub"])
    if user is None or not user.is_active or user.token_version != data.get("tv"):
        raise HTTPException(401, "Session expired")
    if request.method not in SAFE_METHODS and not csrf_matches(request.cookies.get(CSRF_COOKIE),
                                                                request.headers.get("x-csrf-token")):
        raise HTTPException(403, "CSRF token missing or invalid")
    if user.role == "admin" and get_settings().require_admin_mfa and not data.get("mfa"):
        # admins without MFA may only reach MFA enrolment endpoints
        if not request.url.path.startswith(("/api/auth/mfa", "/api/auth/me", "/api/auth/logout")):
            raise HTTPException(403, "MFA enrolment required for administrators")
    return Actor("user", str(user.id), user.email, role=user.role, ip=client_ip(request), mfa=bool(data.get("mfa")))


def require(role: str, scope: str | None = None):
    def dep(actor: Actor = Depends(current_actor)) -> Actor:
        if not role_at_least(actor.role, role):
            raise HTTPException(403, f"Requires role {role}")
        if actor.type == "api_key" and scope and scope not in actor.scopes and "*" not in actor.scopes:
            raise HTTPException(403, f"API key lacks scope {scope}")
        return actor
    return dep


viewer = require("viewer")
operator = require("operator")
editor = require("editor")
admin = require("admin")
