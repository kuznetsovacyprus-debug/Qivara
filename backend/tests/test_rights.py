from datetime import date, timedelta

import pytest

from app.core.db import session_scope
from app.core.errors import RightsViolation
from app.models import Notification, Novel, RightsRecord
from app.services import rights


def _novel():
    with session_scope() as db:
        n = Novel(title_zh="测试")
        db.add(n)
        db.flush()
        return n.id


def test_no_rights_blocks_publication(strict_rights):
    nid = _novel()
    with session_scope() as db:
        assert not rights.check(db, nid, locale="ru").allowed
        with pytest.raises(RightsViolation):
            rights.assert_publication_allowed(db, nid, locale="ru")


def test_approval_requires_evidence_and_versions():
    nid = _novel()
    with session_scope() as db:
        with pytest.raises(RightsViolation, match="evidence"):
            rights.upsert(db, nid, {"status": "approved"}, "t")
        r1 = rights.upsert(db, nid, {"status": "approved", "evidence_ref": "contract #12", "locales": ["ru"],
                                     "territories": ["WORLD"], "formats": ["web"], "commercial_allowed": True}, "t")
        assert rights.check(db, nid, locale="ru").allowed
        d = rights.check(db, nid, locale="en", fmt="epub")
        assert not d.allowed and "locale en not licensed" in d.reasons and "format epub not licensed" in d.reasons
        r2 = rights.upsert(db, nid, {"status": "revoked"}, "t")
        assert r2.version == 2 and r2.rights_id == r1.rights_id and r2.evidence_ref == "contract #12"
        assert not rights.check(db, nid, locale="ru").allowed
        assert db.query(RightsRecord).filter_by(novel_id=nid).count() == 2


def test_territory_and_commercial_rules():
    nid = _novel()
    with session_scope() as db:
        rights.upsert(db, nid, {"status": "approved", "evidence_ref": "x", "locales": ["en"], "territories": ["US"],
                                "formats": ["web"], "commercial_allowed": False}, "t")
        assert not rights.check(db, nid, locale="en", territory="DE", commercial=False).allowed
        assert rights.check(db, nid, locale="en", territory="US", commercial=False).allowed
        assert not rights.check(db, nid, locale="en", territory="US", commercial=True).allowed


def test_expiry_job_creates_expired_version_and_alerts():
    nid = _novel()
    with session_scope() as db:
        rights.upsert(db, nid, {"status": "approved", "evidence_ref": "x", "locales": ["ru"], "territories": ["WORLD"],
                                "formats": ["web"], "commercial_allowed": True,
                                "valid_until": date.today() - timedelta(days=1)}, "t")
        assert not rights.check(db, nid, locale="ru").allowed
        assert rights.expire_due(db) == 1
        assert rights.current(db, nid).status == "expired"
        assert db.query(Notification).filter_by(category="rights", severity="critical").count() == 1


def test_rights_api(client):
    nid = _novel()
    r = client.post(f"/api/novels/{nid}/rights", json={"status": "approved", "evidence_ref": "licence-7",
                                                       "locales": ["ru", "en"], "territories": ["WORLD"],
                                                       "formats": ["web", "epub"], "commercial_allowed": True})
    assert r.status_code == 201
    assert client.get(f"/api/novels/{nid}/rights/check?locale=en&format=epub").json()["allowed"] is True
    assert client.get(f"/api/novels/{nid}/rights/check?locale=en&format=audio").json()["allowed"] is False
    assert client.post(f"/api/novels/{nid}/rights", json={"locales": ["de"]}).status_code == 400


def test_rights_granted_by_default_unless_record_says_otherwise():
    nid = _novel()
    with session_scope() as db:
        d = rights.check(db, nid, locale="ru")
        assert d.allowed and d.basis == "default"
        rights.upsert(db, nid, {"status": "revoked"}, changed_by="t")
        assert not rights.check(db, nid, locale="ru").allowed  # an explicit record always wins
