"""Milestone E: integration events, Telegram reports and alerts, security and end-to-end checks."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.errors import BudgetExceeded, FetchBlocked
from app.models import Budget, FetchValidator, Notification, Novel, OutboxEvent, SourceChapter, StoryIntake
from app.models.base import utcnow
from app.services import notify, outbox, reports, rights
from app.services.ai import router
from app.services.jobs import engine
from app.services.outbox import EVENT_TYPES, FORBIDDEN_KEYS
from app.services.sources import ingest
from app.services.sources.fetcher import SafeFetcher
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_NOVEL_URL
from tests.test_ai import _req, _setup

ENVELOPE = {"event_id", "event_type", "schema_version", "occurred_at"}


def _full_import() -> str:
    with session_scope() as db:
        n, _ = ingest.add_novel(db, FIXTURE_NOVEL_URL, "test")
        engine.enqueue(db, "novel.sync", {"novel_id": str(n.id)}, novel_id=n.id)
        nid = n.id
    run_jobs()
    with session_scope() as db:
        outbox.dispatch_pending(db)
    return nid


def _walk(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


# ------------------------------------------------------------------ integration events

def test_event_envelope_provenance_rights_and_no_text(seeded):
    nid = _full_import()
    with session_scope() as db:
        evs = db.scalars(select(OutboxEvent)).all()
        types = {e.event_type for e in evs}
        assert {"chapter.ingested", "novel.imported"} <= types and types <= set(EVENT_TYPES)
        assert sum(1 for e in evs if e.event_type == "novel.imported") == 1  # only on the transition to ready
        for e in evs:
            assert ENVELOPE <= set(e.payload) and e.payload["schema_version"] == 1
            assert not (FORBIDDEN_KEYS & set(_walk(e.payload)))  # no text anywhere in the payload
            assert e.status == "delivered"
        imported = next(e for e in evs if e.event_type == "novel.imported").payload
        assert imported["novel_id"] == str(nid) and imported["provenance"]["source_url"] == FIXTURE_NOVEL_URL
        assert set(imported["rights_state"]) == set(rights.LOCALES)
        ch = next(e for e in evs if e.event_type == "chapter.ingested").payload
        assert ch["provenance"]["source_urls"] and "text_ingestion" in ch["rights_state"]
        text = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 1))
        para = db.execute(select(OutboxEvent.payload)).all()
        assert all("青岚山下" not in str(p) for p in para)  # first sentence of chapter 1 never leaves as an event
        assert text is not None
    with pytest.raises(ValueError):
        with session_scope() as db:
            outbox.emit(db, "chapter.ingested", "chapter", nid, {"text": "原文"})


def test_reorder_emits_revised_event_and_flags_spoiler_review(seeded):
    nid = _full_import()
    with session_scope() as db:
        a = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 2))
        b = db.scalar(select(SourceChapter).where(SourceChapter.novel_id == nid, SourceChapter.sequence == 3))
        a.sequence, b.sequence = 3, 2  # stored order differs from the source: next sync sees a reorder
        aid = a.id
        db.query(FetchValidator).delete()  # force a real TOC read instead of a 304
    with session_scope() as db:
        ingest.sync_novel(db, nid)
    with session_scope() as db:
        outbox.dispatch_pending(db)
    with session_scope() as db:
        evs = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "chapter.revised")).all()
        assert len(evs) == 2 and all(e.payload["spoiler_review_required"] for e in evs)
        moved = next(e for e in evs if e.payload["chapter_id"] == str(aid))
        assert moved.payload["reordered"] == {"from": 3, "to": 2}
        row = db.scalar(select(StoryIntake).where(StoryIntake.chapter_id == aid))
        assert row.spoiler_review_required and row.sequence == 2 and row.status == "ready"
        assert db.query(StoryIntake).count() == 11  # no new intake rows: the text did not change


def test_rights_expiring_and_expired_events():
    with session_scope() as db:
        soon, gone = Novel(title_zh="将到期"), Novel(title_zh="已到期")
        db.add_all([soon, gone])
        db.flush()
        base = {"status": "approved", "evidence_ref": "contract", "locales": ["ru", "en"], "territories": ["WORLD"],
                "formats": ["web"], "commercial_allowed": True, "translation_allowed": True}
        rights.upsert(db, soon.id, {**base, "valid_until": date.today() + timedelta(days=10)}, "t")
        rights.upsert(db, gone.id, {**base, "valid_until": date.today() - timedelta(days=1)}, "t")
        rights.expire_due(db)
        evs = {e.payload["novel_id"]: e.payload for e in
               db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "rights.expiring")).all()}
        assert evs[str(soon.id)]["state"] == "expiring" and evs[str(soon.id)]["days_left"] == 10
        assert evs[str(gone.id)]["state"] == "expired"
        rights.expire_due(db)
        assert db.query(OutboxEvent).filter_by(event_type="rights.expiring").count() == 2  # once each


# ------------------------------------------------------------------ alerts and reports

def test_budget_breach_sends_one_immediate_critical_alert():
    _setup(prices=((1000, 1000),))
    with session_scope() as db:
        db.add(Budget(scope="global", period="day", currency="USD", limit_amount=Decimal("0.01")))
    for _ in range(2):
        with pytest.raises(BudgetExceeded):
            router.complete(_req(max_output_tokens=1000))
    with session_scope() as db:
        rows = db.query(Notification).filter_by(category="budget", severity="critical").all()
        assert len([r for r in rows if r.status == "pending"]) == 1  # second breach is deduplicated


def test_daily_report_has_si_summary_links_and_no_text_or_secrets(seeded, monkeypatch):
    monkeypatch.setenv("QF_TELEGRAM_BOT_TOKEN", "123456:ABCdefGHIjklMNOpqrSTUvwx")
    get_settings.cache_clear()
    try:
        _full_import()
        with session_scope() as db:
            from app.services import discovery

            discovery.upsert_candidate(db, {"title_zh": "测试候选", "popularity": {"favorites": 10}}, origin="manual")
            today = utcnow().astimezone(reports.report_tz(db))
            text = reports.build_daily_report(db, datetime(today.year, today.month, today.day))
        assert "11 imported" in text and "Novels finished importing: 1" in text
        assert "1 locked/VIP not fetched" in text and "Discovery: 1 new candidate" in text
        assert "/discovery" in text and "测试候选" in text
        assert "青岚山下" not in text and "ABCdefGHI" not in text
    finally:
        get_settings.cache_clear()


def test_telegram_delivery_escapes_and_scrubs(monkeypatch):
    monkeypatch.setenv("QF_TELEGRAM_BOT_TOKEN", "123456:SECRETtokenVALUE")
    monkeypatch.setenv("QF_TELEGRAM_CHAT_ID", "42")
    get_settings.cache_clear()
    sent = []

    def handler(req: httpx.Request):
        sent.append(req.read().decode())
        return httpx.Response(200, json={"ok": True})

    try:
        with session_scope() as db:
            notify.alert(db, "critical", "parser", "Source blocked <b>x</b>",
                         "failed with bot123456:SECRETtokenVALUE and api_key=abc123", link="/sources/1")
        with session_scope() as db:
            res = notify.deliver_pending(db, client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert res["sent"] == 1
        body = sent[0]
        assert "SECRETtokenVALUE" not in body and "abc123" not in body
        assert "&lt;b&gt;x&lt;/b&gt;" in body and "/sources/1" in body
    finally:
        get_settings.cache_clear()


# ------------------------------------------------------------------ security

def test_redirect_to_registered_host_resolving_private_is_refused():
    """Host names, schemes, userinfo and metadata IPs are covered in test_sources; this is the rebinding case:
    a redirect to an allowed sub-domain whose DNS answer is a private address."""
    def handler(req: httpx.Request):
        if req.url.host == "example.com":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/x"})
        return httpx.Response(200, text="internal")

    f = SafeFetcher(domain="example.com", transport=httpx.MockTransport(handler), respect_robots=False,
                    resolver=lambda h: ["10.0.0.5"] if h == "cdn.example.com" else ["93.184.216.34"])
    with pytest.raises(FetchBlocked) as e:
        f.get("https://example.com/start")
    assert e.value.code == "ssrf_private_ip"
    f.close()
