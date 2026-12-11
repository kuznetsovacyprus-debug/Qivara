"""Password hashing, session tokens, API keys, TOTP, CSRF."""
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError

from app.core.config import get_settings

_ph = PasswordHasher()
API_KEY_PREFIX = "qf_"
ROLE_RANK = {"viewer": 0, "operator": 1, "editor": 2, "admin": 3}


def hash_password(pw: str) -> str:
    if len(pw) < 10:
        raise ValueError("Password must be at least 10 characters")
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, VerificationError):
        return False


def create_session_token(user_id: str, role: str, token_version: int, mfa: bool) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": user_id, "role": role, "tv": token_version, "mfa": mfa,
        "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=s.access_token_minutes)).timestamp()),
        "typ": "session",
    }
    return jwt.encode(payload, s.secret_key, algorithm="HS256")


def create_mfa_challenge_token(user_id: str) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    return jwt.encode({"sub": user_id, "typ": "mfa_challenge", "exp": int((now + timedelta(minutes=5)).timestamp())},
                      s.secret_key, algorithm="HS256")


def decode_token(token: str, typ: str = "session") -> dict | None:
    try:
        data = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if data.get("typ") != typ:
        return None
    return data


def generate_api_key() -> tuple[str, str, str]:
    """Returns (plaintext, prefix, sha256 hash)."""
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:10], hash_api_key(raw)


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Qivara Factory")


def verify_totp(secret: str, code: str) -> bool:
    return pyotp.TOTP(secret).verify(code.strip(), valid_window=1)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def csrf_matches(cookie_val: str | None, header_val: str | None) -> bool:
    return bool(cookie_val and header_val and hmac.compare_digest(cookie_val, header_val))


def role_at_least(role: str, required: str) -> bool:
    return ROLE_RANK.get(role, -1) >= ROLE_RANK[required]
