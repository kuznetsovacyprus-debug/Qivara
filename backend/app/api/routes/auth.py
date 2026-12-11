from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import CSRF_COOKIE, SESSION_COOKIE, client_ip, current_actor
from app.core import ratelimit
from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt
from app.core.db import get_db
from app.core.security import (
    create_session_token,
    hash_password,
    new_csrf_token,
    new_totp_secret,
    totp_uri,
    verify_password,
    verify_totp,
)
from app.models import User
from app.models.base import utcnow
from app.services import audit
from app.services.audit import Actor

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    totp: str | None = None


def user_out(u: User) -> dict:
    return {"id": str(u.id), "email": u.email, "display_name": u.display_name, "role": u.role,
            "mfa_enabled": u.mfa_enabled, "locale": u.locale, "is_active": u.is_active,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


def _set_session(resp: Response, token: str) -> None:
    s = get_settings()
    kw = {"secure": s.cookie_secure, "samesite": "lax", "domain": s.cookie_domain, "path": "/"}
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, max_age=s.access_token_minutes * 60, **kw)
    resp.set_cookie(CSRF_COOKIE, new_csrf_token(), httponly=False, max_age=s.access_token_minutes * 60, **kw)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip = client_ip(request) or "unknown"
    s = get_settings()
    if not ratelimit.hit(f"login:{ip}", s.login_rate_limit_per_minute) or \
            not ratelimit.hit(f"login:{body.email.lower()}", s.login_rate_limit_per_minute):
        raise HTTPException(429, "Too many login attempts")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    now = utcnow()
    if user and user.locked_until and user.locked_until > now:
        raise HTTPException(423, "Account temporarily locked")
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        if user:
            user.failed_logins += 1
            if user.failed_logins >= 10:
                user.locked_until = now + timedelta(minutes=15)
                user.failed_logins = 0
            audit.record(db, Actor("user", str(user.id), user.email, ip=ip), "auth.login_failed", "user", user.id)
            db.commit()
        raise HTTPException(401, "Invalid email or password")
    mfa_ok = False
    if user.mfa_enabled:
        if not body.totp:
            raise HTTPException(401, detail={"code": "mfa_required", "message": "Enter the 6-digit code"})
        if not verify_totp(decrypt(user.totp_secret_enc), body.totp):
            user.failed_logins += 1
            db.commit()
            raise HTTPException(401, "Invalid MFA code")
        mfa_ok = True
    user.failed_logins, user.last_login_at = 0, now
    audit.record(db, Actor("user", str(user.id), user.email, ip=ip), "auth.login", "user", user.id)
    db.commit()
    _set_session(response, create_session_token(str(user.id), user.role, user.token_version, mfa_ok))
    return {"user": user_out(user), "mfa_enrolment_required": user.role == "admin" and s.require_admin_mfa and not mfa_ok}


@router.post("/logout")
def logout(response: Response, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    if actor.type == "user":
        u = db.get(User, actor.id)
        u.token_version += 1  # invalidates all sessions of this user
        audit.record(db, actor, "auth.logout", "user", actor.id)
        db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    if actor.type != "user":
        return {"api_key": actor.label, "role": actor.role, "scopes": actor.scopes}
    return {"user": user_out(db.get(User, actor.id)), "mfa_session": actor.mfa,
            "require_admin_mfa": get_settings().require_admin_mfa}


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/password")
def change_password(body: PasswordIn, response: Response, actor: Actor = Depends(current_actor),
                    db: Session = Depends(get_db)):
    if actor.type != "user":
        raise HTTPException(400, "Only users have passwords")
    u = db.get(User, actor.id)
    if not verify_password(body.old_password, u.password_hash):
        raise HTTPException(400, "Current password is wrong")
    try:
        u.password_hash = hash_password(body.new_password)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    u.token_version += 1
    audit.record(db, actor, "auth.password_changed", "user", u.id)
    db.commit()
    _set_session(response, create_session_token(str(u.id), u.role, u.token_version, actor.mfa))
    return {"ok": True}


@router.post("/mfa/setup")
def mfa_setup(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    if actor.type != "user":
        raise HTTPException(400, "Only users can enrol MFA")
    u = db.get(User, actor.id)
    if u.mfa_enabled:
        raise HTTPException(400, "MFA already enabled")
    secret = new_totp_secret()
    u.totp_secret_enc = encrypt(secret)
    db.commit()
    return {"secret": secret, "otpauth_uri": totp_uri(secret, u.email)}


class CodeIn(BaseModel):
    code: str


@router.post("/mfa/enable")
def mfa_enable(body: CodeIn, response: Response, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    u = db.get(User, actor.id)
    if not u.totp_secret_enc or not verify_totp(decrypt(u.totp_secret_enc), body.code):
        raise HTTPException(400, "Invalid code")
    u.mfa_enabled = True
    u.token_version += 1
    audit.record(db, actor, "auth.mfa_enabled", "user", u.id)
    db.commit()
    _set_session(response, create_session_token(str(u.id), u.role, u.token_version, True))
    return {"ok": True}


@router.post("/mfa/disable")
def mfa_disable(body: CodeIn, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    u = db.get(User, actor.id)
    if not u.mfa_enabled or not verify_totp(decrypt(u.totp_secret_enc), body.code):
        raise HTTPException(400, "Invalid code")
    if u.role == "admin" and get_settings().require_admin_mfa:
        raise HTTPException(400, "MFA is mandatory for administrators")
    u.mfa_enabled, u.totp_secret_enc = False, None
    audit.record(db, actor, "auth.mfa_disabled", "user", u.id)
    db.commit()
    return {"ok": True}
