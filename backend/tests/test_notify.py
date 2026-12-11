import json

import httpx

from app.core.config import get_settings
from app.core.db import session_scope
from app.models import Notification
from app.services import notify


def test_dedup_and_scrub():
    with session_scope() as db:
        notify.alert(db, "critical", "api", "Provider failed", "key sk-abcdefghijklmnop leaked? bot123:ABC", dedup_key="x")
        notify.alert(db, "critical", "api", "Provider failed", "again", dedup_key="x")
    with session_scope() as db:
        rows = db.query(Notification).order_by(Notification.created_at).all()
        assert [r.status for r in rows] == ["pending", "suppressed"]
        assert "sk-abcdefghijklmnop" not in rows[0].body and "bot123:ABC" not in rows[0].body


def test_disabled_without_token():
    with session_scope() as db:
        notify.alert(db, "critical", "api", "t", "b")
    with session_scope() as db:
        assert notify.deliver_pending(db)["disabled"] == 1


def test_telegram_delivery(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "telegram_bot_token", "123:TEST")
    monkeypatch.setattr(s, "telegram_chat_id", "-100")
    sent = []

    def handle(req):
        sent.append((str(req.url), json.loads(req.content)))
        return httpx.Response(200, json={"ok": True})

    with session_scope() as db:
        notify.alert(db, "critical", "parser", "Parser <stopped>", "details", link="/sources/1")
    with session_scope() as db:
        assert notify.deliver_pending(db, client=httpx.Client(transport=httpx.MockTransport(handle)))["sent"] == 1
    url, body = sent[0]
    assert url.endswith("/bot123:TEST/sendMessage") and body["chat_id"] == "-100"
    assert "&lt;stopped&gt;" in body["text"] and "/sources/1" in body["text"]


def test_daily_report_job_idempotent():
    from datetime import UTC, datetime

    from app.services import monitor
    from tests.conftest import run_jobs

    with session_scope() as db:
        late = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # 15:00 in the default report timezone
        assert monitor.daily_report_tick(db, late) is not None
        assert monitor.daily_report_tick(db, late) is None
    assert run_jobs() == ["succeeded"]
    with session_scope() as db:
        n = db.query(Notification).filter(Notification.category == "report").one()
        assert "Chapters fetched" in n.body
