"""Telegram notifications: critical alerts (deduplicated) and daily production report.

Alerts are written to the `notifications` table inside the caller's transaction, then delivered by a
periodic task. Messages never contain secrets: bodies pass through `scrub()`.
"""
import re
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models import Notification
from app.models.base import utcnow

log = get_logger(__name__)
_SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"), re.compile(r"(qf_[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), re.compile(r"(?i)(api[_-]?key[=:]\s*)\S+"),
    re.compile(r"bot\d+:[A-Za-z0-9_\-]+"),
]


def scrub(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.lastindex and m.group(1).lower().startswith(("bearer", "api")) else "") + "***", text)
    return text


def alert(db: Session, severity: str, category: str, title: str, body: str, *, dedup_key: str | None = None,
          link: str | None = None) -> Notification | None:
    """Queue an alert. Same dedup_key within QF_ALERT_DEDUP_MINUTES is recorded as suppressed."""
    s = get_settings()
    now = utcnow()
    status = "pending"
    if dedup_key:
        recent = db.scalar(
            select(Notification.id).where(
                Notification.dedup_key == dedup_key,
                Notification.created_at > now - timedelta(minutes=s.alert_dedup_minutes),
                Notification.status.in_(("pending", "sent")),
            ).limit(1)
        )
        if recent:
            status = "suppressed"
    n = Notification(created_at=now, severity=severity, category=category, title=scrub(title)[:300],
                     body=scrub(body)[:3500], dedup_key=dedup_key, link=link, status=status)
    db.add(n)
    log.warning("alert", severity=severity, category=category, title=title, status=status)
    return n


def telegram_configured() -> bool:
    s = get_settings()
    return bool(s.telegram_bot_token and s.telegram_chat_id)


def _format(n: Notification) -> str:
    icon = {"critical": "🛑", "warning": "⚠️", "info": "ℹ️"}.get(n.severity, "")
    s = get_settings()
    text = f"{icon} <b>{_esc(n.title)}</b>\n{_esc(n.body)}"
    if n.link:
        text += f"\n{_esc(s.public_base_url.rstrip('/') + n.link)}"
    return text[:4000]


def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_telegram(text: str, client: httpx.Client | None = None) -> None:
    s = get_settings()
    url = f"{s.telegram_api_base}/bot{s.telegram_bot_token}/sendMessage"
    c = client or httpx.Client(timeout=15)
    try:
        r = c.post(url, json={"chat_id": s.telegram_chat_id, "text": text, "parse_mode": "HTML",
                              "disable_web_page_preview": True})
        if r.status_code != 200:
            raise RuntimeError(f"Telegram HTTP {r.status_code}: {scrub(r.text[:200])}")
    finally:
        if client is None:
            c.close()


def deliver_pending(db: Session, client: httpx.Client | None = None, limit: int = 20) -> dict:
    from app.services import settings_store

    pending = db.scalars(select(Notification).where(Notification.status == "pending")
                         .order_by(Notification.created_at).limit(limit)).all()
    if not pending:
        return {"sent": 0}
    if not telegram_configured() or not settings_store.get(db, "telegram_enabled"):
        for n in pending:
            n.status = "disabled"
            n.error = "Telegram not configured or disabled"
        return {"sent": 0, "disabled": len(pending)}
    sent = 0
    for n in pending:
        try:
            send_telegram(_format(n), client)
            n.status, n.sent_at = "sent", utcnow()
            sent += 1
        except Exception as e:  # noqa: BLE001
            n.attempts += 1
            n.error = scrub(str(e))[:500]
            if n.attempts >= 5:
                n.status = "failed"
    return {"sent": sent}
