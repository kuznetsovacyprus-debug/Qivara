"""Source policy and rights gates (Source Intelligence spec §2, §5).

Every network request for a source goes through one of these gates first:
  * metadata gate  - novel page / table of contents (metadata discovery permission);
  * text gate      - chapter bodies (source collection permission + work rights when the source requires them).

Both refuse candidate (unreviewed) sources, disabled/paused/broken sources, paths outside the permitted
prefixes and sources in an access-denial or rate-limit cooldown. Access restrictions are never worked around:
401/403/451 and CAPTCHA pages pause the source, cancel queued fetches and raise an alert.
"""
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FetchBlocked, FetchFailed, RightsViolation
from app.core.logging import get_logger
from app.models import ImportRun, Job, Novel, ParserReport, RightsRecord, Source
from app.models.base import utcnow
from app.services import notify, outbox

log = get_logger(__name__)


@dataclass
class GateDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    code: str | None = None

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "reasons": self.reasons, "code": self.code}


def path_allowed(source: Source, url: str) -> bool:
    prefixes = list(source.allowed_paths or [])
    if not prefixes:
        return True
    path = urlsplit(url).path or "/"
    return any(path.startswith(p) for p in prefixes)


def _common(source: Source, url: str | None) -> GateDecision:
    if source.is_candidate:
        return GateDecision(False, [f"{source.domain} is an unreviewed candidate source"], "candidate_not_reviewed")
    if source.health_status == "blocked_access":
        return GateDecision(False, [f"{source.domain} denied access: {source.blocked_reason or 'blocked'}; "
                                    "re-review required"], "source_blocked_access")
    if source.status != "active":
        return GateDecision(False, [f"Source {source.domain} is {source.status}"], f"source_{source.status}")
    if source.blocked_until and source.blocked_until > utcnow():
        return GateDecision(False, [f"{source.domain} is cooling down until {source.blocked_until.isoformat()}"],
                            "source_cooldown")
    if url and not path_allowed(source, url):
        return GateDecision(False, [f"Path of {url} is outside the permitted paths of {source.domain}"],
                            "path_not_allowed")
    return GateDecision(True)


def _candidate(source: Source) -> GateDecision | None:
    if source.is_candidate:
        return GateDecision(False, [f"{source.domain} is an unreviewed candidate source"], "candidate_not_reviewed")
    return None


def metadata_decision(source: Source, url: str | None = None) -> GateDecision:
    if (c := _candidate(source)) is not None:
        return c
    if not (source.metadata_allowed or source.collection_allowed):
        return GateDecision(False, [f"Collection from {source.domain} is not permitted (no recorded permission)"],
                            "collection_not_allowed")
    return _common(source, url)


def work_text_rights(db: Session, novel_id, on=None) -> GateDecision:
    """Work-level authorization to ingest the original text (not translation or publication)."""
    on = on or utcnow().date()
    rec = db.scalar(select(RightsRecord).where(RightsRecord.novel_id == novel_id, RightsRecord.is_current.is_(True))
                    .order_by(RightsRecord.version.desc()).limit(1))
    if rec is None:
        from app.services.rights import granted_by_default

        if granted_by_default(db):
            return GateDecision(True, ["rights granted by default (owner setting)"])
        return GateDecision(False, ["no rights record for this work (unknown rights block text ingestion)"],
                            "rights_unknown")
    reasons = []
    if rec.status != "approved":
        reasons.append(f"rights status is {rec.status}")
    if not rec.text_ingestion_allowed:
        reasons.append("text ingestion is not granted")
    if rec.valid_from and on < rec.valid_from:
        reasons.append(f"rights start on {rec.valid_from}")
    if rec.valid_until and on > rec.valid_until:
        reasons.append(f"rights expired on {rec.valid_until}")
    return GateDecision(not reasons, reasons, None if not reasons else "rights_text_not_granted")


def text_decision(db: Session, source: Source, novel: Novel | None, url: str | None = None) -> GateDecision:
    if (c := _candidate(source)) is not None:
        return c
    if not source.collection_allowed:
        return GateDecision(False, [f"Collection from {source.domain} is not permitted (no recorded permission)"],
                            "collection_not_allowed")
    d = _common(source, url)
    if not d.allowed:
        return d
    if source.work_rights_required and novel is not None:
        return work_text_rights(db, novel.id)
    return GateDecision(True)


def _raise(d: GateDecision) -> None:
    msg = "; ".join(d.reasons)
    if d.code == "source_cooldown":
        raise FetchFailed(msg, code="source_cooldown", retryable=True)
    if d.code and d.code.startswith("rights_"):
        raise RightsViolation(msg, code=d.code, details={"reasons": d.reasons})
    raise FetchBlocked(msg, code=d.code or "policy_blocked", details={"reasons": d.reasons})


def ensure_metadata_allowed(source: Source, url: str | None = None) -> None:
    d = metadata_decision(source, url)
    if not d.allowed:
        _raise(d)


def ensure_text_allowed(db: Session, source: Source, novel: Novel | None, url: str | None = None) -> None:
    d = text_decision(db, source, novel, url)
    if not d.allowed:
        _raise(d)


# ---------------------------------------------------------------- reactions to the source's answers

def on_access_denied(db: Session, source: Source, code: str, message: str, url: str | None = None) -> int:
    """401/403/451/CAPTCHA: pause the source, cancel queued work, alert. Returns cancelled job count."""
    from app.services.jobs import engine

    first = source.health_status != "blocked_access"
    source.health_status = "blocked_access"
    source.status = "paused"
    source.blocked_reason = f"{code}: {message}"[:2000]
    source.last_failure_at = utcnow()
    novel_ids = [r[0] for r in db.execute(select(Novel.id).where(Novel.source_id == source.id)).all()]
    cancelled = 0
    if novel_ids:
        for job in db.scalars(select(Job).where(Job.novel_id.in_(novel_ids),
                                                Job.job_type.in_(("chapter.fetch", "novel.sync", "import.run")),
                                                Job.status.in_(("queued", "retry_scheduled", "paused")))).all():
            engine.cancel(db, job)
            cancelled += 1
        for run in db.scalars(select(ImportRun).where(ImportRun.novel_id.in_(novel_ids),
                                                      ImportRun.status.in_(("pending", "running", "paused")))).all():
            run.status, run.error, run.finished_at = "blocked_access", source.blocked_reason, utcnow()
    if first:
        db.add(ParserReport(created_at=utcnow(), severity="critical", kind="blocked_access", source_id=source.id,
                            url=url, message=f"Access denied by {source.domain} ({code}). Source paused; no bypass "
                            "attempted. Use an authorized feed/file or obtain permission.", details={"code": code}))
        notify.alert(db, "critical", "parser", f"Source blocked access: {source.domain}",
                     f"{code}. Source paused, {cancelled} queued fetch(es) cancelled. No workaround attempted.",
                     dedup_key=f"blocked_access:{source.id}", link=f"/sources/{source.id}")
        outbox.emit(db, "source.blocked", "source", source.id,
                    {"source_id": str(source.id), "domain": source.domain, "code": code,
                     "cancelled_jobs": cancelled, "url": url})
    log.warning("source_blocked_access", source=source.domain, code=code, cancelled=cancelled)
    return cancelled


def on_rate_limited(db: Session, source: Source, retry_after: int | None) -> None:
    seconds = max(int(retry_after or 300), 1)
    until = utcnow() + timedelta(seconds=seconds)
    if not source.blocked_until or source.blocked_until < until:
        source.blocked_until = until
    source.health_status = "cooldown"
    source.last_failure_at = utcnow()


TRANSIENT = {"timeout", "network", "server_error"}


def classify_failure(exc: Exception) -> str:
    """timeout | network | server_error | rate_limited | permission | schema_drift | not_found | policy | other"""
    from app.services.sources.fetcher import SOURCE_ACCESS_DENIED_CODES

    code = getattr(exc, "code", "") or ""
    if code == "timeout":
        return "timeout"
    if code in ("network", "dns", "host_busy"):
        return "network"
    if code.startswith("http_5"):
        return "server_error"
    if code in ("http_429", "source_cooldown", "rate_limited"):
        return "rate_limited"
    if code in SOURCE_ACCESS_DENIED_CODES or code in ("blocked_marker", "access_restricted_402"):
        return "permission"
    if code == "structure_changed":
        return "schema_drift"
    if code in ("http_404", "http_410"):
        return "not_found"
    if isinstance(exc, FetchBlocked) or code.startswith("rights_"):
        return "policy"
    return "other"


def _open_circuit(db: Session, source: Source, reason: str) -> None:
    from app.services import settings_store

    source.circuit_opens = (source.circuit_opens or 0) + 1
    base = int(settings_store.get(db, "circuit_breaker_cooldown_seconds") or 900)
    seconds = min(base * 2 ** (source.circuit_opens - 1), 24 * 3600)
    source.blocked_until = utcnow() + timedelta(seconds=seconds)
    source.health_status = "circuit_open"
    db.add(ParserReport(created_at=utcnow(), severity="warning", kind="circuit_open", source_id=source.id,
                        message=f"{source.domain}: {source.consecutive_failures} consecutive transient failures "
                        f"({reason}); requests paused for {seconds // 60} min", details={"seconds": seconds}))
    notify.alert(db, "warning", "parser", f"Source paused after repeated failures: {source.domain}",
                 f"{reason}. Automatic retry after {seconds // 60} min.",
                 dedup_key=f"circuit:{source.id}:{source.circuit_opens}", link=f"/sources/{source.id}")


def handle_fetch_error(db: Session, source: Source, exc: Exception, url: str | None = None) -> None:
    from app.services import settings_store
    from app.services.sources.fetcher import SOURCE_ACCESS_DENIED_CODES

    code = getattr(exc, "code", "")
    if isinstance(exc, FetchBlocked) and code in SOURCE_ACCESS_DENIED_CODES:
        on_access_denied(db, source, code, str(exc), url)
    elif isinstance(exc, FetchFailed) and code == "http_429":
        on_rate_limited(db, source, (getattr(exc, "details", {}) or {}).get("retry_after"))
    elif classify_failure(exc) in TRANSIENT:
        threshold = int(settings_store.get(db, "circuit_breaker_threshold") or 5)
        half_open = source.health_status == "circuit_open"  # the trial request after a cooldown failed
        if half_open or source.consecutive_failures >= threshold:
            _open_circuit(db, source, f"{code}: {str(exc)[:200]}")


def mark_healthy(source: Source) -> None:
    if source.health_status in ("unknown", "cooldown", "degraded", "circuit_open"):
        source.health_status = "ok"
        source.circuit_opens = 0
    if source.blocked_until and source.blocked_until <= utcnow():
        source.blocked_until = None
