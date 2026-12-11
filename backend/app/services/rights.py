"""Rights and licensing. Every change creates a new immutable version; only the current version counts.
Open access to a text is never treated as a licence."""
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import RightsViolation
from app.models import Novel, RightsRecord
from app.models.base import utcnow
from app.services import notify

LOCALES = ("ru", "en")
FORMATS = ("web", "epub", "pdf", "audio", "marketing")
STATUSES = ("pending", "approved", "revoked", "expired")
EDITABLE = ("status", "author", "rights_holder", "evidence_ref", "locales", "territories", "formats",
            "commercial_allowed", "translation_allowed", "text_ingestion_allowed", "media_allowed", "valid_from",
            "valid_until", "notes")


@dataclass
class RightsDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    rights_id: str | None = None
    version: int | None = None
    basis: str = "record"  # record | default (owner setting rights_granted_by_default)


def current(db: Session, novel_id) -> RightsRecord | None:
    return db.scalar(select(RightsRecord).where(RightsRecord.novel_id == novel_id, RightsRecord.is_current.is_(True))
                     .order_by(RightsRecord.version.desc()).limit(1))


def history(db: Session, novel_id) -> list[RightsRecord]:
    return list(db.scalars(select(RightsRecord).where(RightsRecord.novel_id == novel_id)
                           .order_by(RightsRecord.version.desc())).all())


def upsert(db: Session, novel_id, data: dict, changed_by: str) -> RightsRecord:
    if db.get(Novel, novel_id) is None:
        raise RightsViolation("Novel not found", code="not_found")
    if data.get("status") and data["status"] not in STATUSES:
        raise RightsViolation(f"Invalid status {data['status']}", code="invalid")
    for loc in data.get("locales") or []:
        if loc not in LOCALES:
            raise RightsViolation(f"Unsupported locale {loc}", code="invalid")
    for f in data.get("formats") or []:
        if f not in FORMATS:
            raise RightsViolation(f"Unsupported format {f}", code="invalid")
    vf, vu = data.get("valid_from"), data.get("valid_until")
    if vf and vu and vu < vf:
        raise RightsViolation("valid_until is before valid_from", code="invalid")
    if data.get("status") == "approved" and not (data.get("evidence_ref") or (current(db, novel_id) or RightsRecord()).evidence_ref):
        raise RightsViolation("Approval requires an evidence reference (contract, licence id, written permission)",
                              code="evidence_required")
    prev = current(db, novel_id)
    rec = RightsRecord(id=uuid.uuid4(), rights_id=prev.rights_id if prev else uuid.uuid4(),
                       version=(prev.version + 1) if prev else 1, is_current=True, novel_id=novel_id,
                       changed_by=changed_by)
    for k in EDITABLE:
        if k in data:
            setattr(rec, k, data[k])
        elif prev is not None:
            setattr(rec, k, getattr(prev, k))
    if rec.status is None:
        rec.status = "pending"
    if prev is not None:
        prev.is_current = False
    db.add(rec)
    db.flush()
    from app.services import story_intake

    story_intake.reevaluate_novel(db, novel_id)  # RU/EN readiness follows the current rights version
    return rec


def check(db: Session, novel_id, *, locale: str, fmt: str = "web", territory: str = "WORLD",
          commercial: bool = True, on: date | None = None) -> RightsDecision:
    on = on or utcnow().date()
    rec = current(db, novel_id)
    if rec is None:
        if granted_by_default(db):
            return RightsDecision(True, [], basis="default")
        return RightsDecision(False, ["no rights record"])
    d = RightsDecision(True, [], str(rec.rights_id), rec.version)
    if rec.status != "approved":
        d.reasons.append(f"rights status is {rec.status}")
    if rec.valid_from and on < rec.valid_from:
        d.reasons.append(f"rights start on {rec.valid_from}")
    if rec.valid_until and on > rec.valid_until:
        d.reasons.append(f"rights expired on {rec.valid_until}")
    if locale not in (rec.locales or []):
        d.reasons.append(f"locale {locale} not licensed")
    if fmt not in (rec.formats or []):
        d.reasons.append(f"format {fmt} not licensed")
    terr = rec.territories or []
    if "WORLD" not in terr and territory not in terr:
        d.reasons.append(f"territory {territory} not licensed")
    if commercial and not rec.commercial_allowed:
        d.reasons.append("commercial use not allowed")
    if not rec.translation_allowed:
        d.reasons.append("translation not allowed")
    d.allowed = not d.reasons
    return d


def granted_by_default(db: Session) -> bool:
    from app.services import settings_store

    return bool(settings_store.get(db, "rights_granted_by_default"))


def assert_publication_allowed(db: Session, novel_id, **kw) -> RightsDecision:
    d = check(db, novel_id, **kw)
    if not d.allowed:
        raise RightsViolation("Publication blocked: " + "; ".join(d.reasons), details={"reasons": d.reasons})
    return d


def expire_due(db: Session, today: date | None = None) -> int:
    """Create an `expired` version for approved rights past valid_until, and alert."""
    today = today or utcnow().date()
    rows = db.scalars(select(RightsRecord).where(RightsRecord.is_current.is_(True), RightsRecord.status == "approved",
                                                 RightsRecord.valid_until.is_not(None),
                                                 RightsRecord.valid_until < today)).all()
    for r in rows:
        upsert(db, r.novel_id, {"status": "expired", "notes": f"auto-expired on {today}"}, changed_by="system")
        novel = db.get(Novel, r.novel_id)
        notify.alert(db, "critical", "rights", f"Rights expired: {novel.title_zh if novel else r.novel_id}",
                     f"Valid until {r.valid_until}. New exports are blocked.", dedup_key=f"rights_expired:{r.rights_id}",
                     link=f"/novels/{r.novel_id}")
        _emit_expiring(db, r, today, "expired")
    # warn 30 days ahead, once per version
    soon = db.scalars(select(RightsRecord).where(RightsRecord.is_current.is_(True), RightsRecord.status == "approved",
                                                 RightsRecord.valid_until.is_not(None),
                                                 RightsRecord.expiry_notified_at.is_(None))).all()
    for r in soon:
        if (r.valid_until - today).days <= 30:
            r.expiry_notified_at = utcnow()
            notify.alert(db, "warning", "rights", "Rights expire within 30 days",
                         f"novel {r.novel_id}, valid until {r.valid_until}", dedup_key=f"rights_soon:{r.rights_id}",
                         link=f"/novels/{r.novel_id}")
            _emit_expiring(db, r, today, "expiring")
    return len(rows)


def _emit_expiring(db: Session, r: RightsRecord, today: date, state: str) -> None:
    from app.services import outbox

    outbox.emit(db, "rights.expiring", "novel", r.novel_id,
                {"novel_id": str(r.novel_id), "rights_id": str(r.rights_id), "version": r.version, "state": state,
                 "valid_until": r.valid_until.isoformat() if r.valid_until else None,
                 "days_left": (r.valid_until - today).days if r.valid_until else None,
                 "locales": list(r.locales or [])})
