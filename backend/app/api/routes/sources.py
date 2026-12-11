import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import admin, editor, operator, viewer
from app.core.db import get_db
from app.core.errors import FactoryError
from app.models import AdapterHeal, AdapterTest, ParserReport, Source, SourceAdapter, SourceHealthCheck
from app.models.base import utcnow
from app.services import audit
from app.services.audit import Actor
from app.services.jobs import engine
from app.services.sources import analyzer, healing
from app.services.sources.config_schema import validate_config
from app.services.sources.fetcher import SafeFetcher

router = APIRouter(prefix="/api/sources", tags=["sources"])


class SourceIn(BaseModel):
    name: str
    domain: str
    extra_domains: list[str] = []
    base_url: str | None = None
    collection_allowed: bool = False
    permission_evidence: str | None = None
    respect_robots_txt: bool = True
    store_raw_html: bool = True
    rate_limit_per_minute: int = 20
    monitor_interval_minutes: int = 360
    monitor_jitter_minutes: int = 30
    request_headers: dict = {}
    notes: str | None = None
    # Source Intelligence policy
    source_kind: str = "web"
    roles: list[str] = []
    allowed_paths: list[str] = []
    metadata_allowed: bool = False
    work_rights_required: bool = True
    terms_url: str | None = None
    terms_reviewed_at: date | None = None
    contact: str | None = None
    max_concurrency: int = 1


POLICY_FIELDS = ("source_kind", "roles", "is_candidate", "allowed_paths", "metadata_allowed", "work_rights_required",
                 "terms_url", "terms_reviewed_at", "contact", "max_concurrency", "health_status", "blocked_reason")
ROLES = {"text", "metadata", "drama_discovery", "translation_discovery"}
KINDS = {"web", "publisher_api", "file", "manual"}


def _validate_policy(data: dict) -> None:
    if "roles" in data and not set(data["roles"] or []) <= ROLES:
        raise HTTPException(400, f"roles must be among {sorted(ROLES)}")
    if "source_kind" in data and data["source_kind"] not in KINDS:
        raise HTTPException(400, f"source_kind must be one of {sorted(KINDS)}")
    for p in data.get("allowed_paths") or []:
        if not isinstance(p, str) or not p.startswith("/") or ".." in p:
            raise HTTPException(400, "allowed_paths must be absolute path prefixes like /book/")
    if "max_concurrency" in data and not 1 <= int(data["max_concurrency"]) <= 4:
        raise HTTPException(400, "max_concurrency must be 1..4")


def source_out(s: Source, db: Session | None = None) -> dict:
    d = {k: getattr(s, k) for k in ("name", "domain", "extra_domains", "base_url", "status", "collection_allowed",
                                    "permission_evidence", "respect_robots_txt", "store_raw_html",
                                    "rate_limit_per_minute", "monitor_interval_minutes", "monitor_jitter_minutes",
                                    "request_headers", "notes", "consecutive_failures")}
    for k in POLICY_FIELDS:
        v = getattr(s, k)
        d[k] = v.isoformat() if isinstance(v, date) else v
    d["blocked_until"] = s.blocked_until.isoformat() if s.blocked_until else None
    d.update(id=str(s.id), active_adapter_id=str(s.active_adapter_id) if s.active_adapter_id else None,
             last_success_at=s.last_success_at.isoformat() if s.last_success_at else None,
             last_failure_at=s.last_failure_at.isoformat() if s.last_failure_at else None)
    if db is not None:
        d["open_reports"] = db.scalar(select(func.count()).select_from(ParserReport).where(
            ParserReport.source_id == s.id, ParserReport.resolved.is_(False))) or 0
    return d


def adapter_out(a: SourceAdapter) -> dict:
    return {"id": str(a.id), "source_id": str(a.source_id), "version": a.version, "kind": a.kind, "config": a.config,
            "status": a.status, "origin": a.origin, "validation_report": a.validation_report,
            "structure_signature": a.structure_signature, "created_by": a.created_by, "notes": a.notes,
            "previous_adapter_id": str(a.previous_adapter_id) if a.previous_adapter_id else None,
            "activated_at": a.activated_at.isoformat() if a.activated_at else None,
            "created_at": a.created_at.isoformat()}


def heal_out(h: AdapterHeal, with_samples: bool = False) -> dict:
    d = {"id": str(h.id), "status": h.status, "reason": h.reason, "novel_url": h.novel_url,
         "failed_adapter_id": str(h.failed_adapter_id) if h.failed_adapter_id else None,
         "new_adapter_id": str(h.new_adapter_id) if h.new_adapter_id else None, "candidates": h.candidates,
         "baseline": h.baseline, "error": h.error, "ai_cost": float(h.ai_cost) if h.ai_cost is not None else None,
         "has_samples": h.samples is not None,
         "samples_expire_at": h.samples_expire_at.isoformat() if h.samples_expire_at else None,
         "created_at": h.created_at.isoformat(), "finished_at": h.finished_at.isoformat() if h.finished_at else None}
    if with_samples:
        d["samples"] = h.samples
    return d


def _get(db, sid) -> Source:
    s = db.get(Source, sid)
    if s is None:
        raise HTTPException(404, "Source not found")
    return s


def _domain(d: str) -> str:
    d = d.strip().lower()
    if "://" in d or "/" in d or not d or " " in d:
        raise HTTPException(400, "domain must be a bare hostname, e.g. example.com")
    return d


@router.get("")
def list_sources(candidates: bool | None = None, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(Source).order_by(Source.is_candidate, Source.name)
    if candidates is not None:
        q = q.where(Source.is_candidate.is_(candidates))
    return [source_out(s, db) for s in db.scalars(q).all()]


@router.post("", status_code=201)
def create_source(body: SourceIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    data = body.model_dump()
    data["domain"] = _domain(data["domain"])
    data["extra_domains"] = [_domain(x) for x in data["extra_domains"]]
    _validate_policy(data)
    if data["metadata_allowed"] and not data.get("terms_reviewed_at"):
        raise HTTPException(400, "Record the terms review date before allowing metadata collection")
    if db.scalar(select(Source).where(Source.domain == data["domain"])):
        raise HTTPException(409, "Source with this domain exists")
    if data["collection_allowed"] and not data.get("permission_evidence"):
        raise HTTPException(400, "Record the permission evidence when allowing collection")
    s = Source(**data, status="paused")
    db.add(s)
    db.flush()
    audit.record(db, actor, "source.created", "source", s.id, {"domain": s.domain})
    db.commit()
    return source_out(s, db)


@router.get("/{sid}")
def get_source(sid: uuid.UUID, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    s = _get(db, sid)
    adapters = db.scalars(select(SourceAdapter).where(SourceAdapter.source_id == sid)
                          .order_by(SourceAdapter.version.desc())).all()
    checks = db.scalars(select(SourceHealthCheck).where(SourceHealthCheck.source_id == sid)
                        .order_by(SourceHealthCheck.checked_at.desc()).limit(50)).all()
    heals = db.scalars(select(AdapterHeal).where(AdapterHeal.source_id == sid)
                       .order_by(AdapterHeal.created_at.desc()).limit(20)).all()
    return {**source_out(s, db), "adapters": [adapter_out(a) for a in adapters],
            "heals": [heal_out(h) for h in heals],
            "health": [{"checked_at": c.checked_at.isoformat(), "ok": c.ok, "kind": c.kind, "url": c.url,
                        "http_status": c.http_status, "latency_ms": c.latency_ms, "error": c.error} for c in checks]}


@router.patch("/{sid}")
def update_source(sid: uuid.UUID, body: dict, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    s = _get(db, sid)
    allowed = set(SourceIn.model_fields) | {"status", "is_candidate"}
    _validate_policy(body)
    if "terms_reviewed_at" in body and body["terms_reviewed_at"]:
        try:
            body["terms_reviewed_at"] = date.fromisoformat(str(body["terms_reviewed_at"]))
        except ValueError as e:
            raise HTTPException(400, "terms_reviewed_at must be YYYY-MM-DD") from e
    reviewed = body.get("terms_reviewed_at", s.terms_reviewed_at)
    if body.get("is_candidate") is False and not reviewed:
        raise HTTPException(400, "A candidate source needs a recorded terms review (terms_reviewed_at) first")
    if body.get("is_candidate") is True and actor.role != "admin":
        raise HTTPException(403, "Admin only")
    if (body.get("metadata_allowed") or body.get("collection_allowed")) and not reviewed:
        raise HTTPException(400, "Record the terms review date before granting permissions")
    if body.get("status") == "active" and body.get("is_candidate", s.is_candidate):
        raise HTTPException(400, "Review the candidate source (is_candidate=false) before activating it")
    if body.get("status") == "active" and s.health_status == "blocked_access" and not body.get("clear_block"):
        raise HTTPException(400, "The source denied access. Confirm with clear_block=true after obtaining "
                                 "permission or switching to an authorized feed")
    if "status" in body and body["status"] not in ("active", "paused", "disabled"):
        raise HTTPException(400, "status must be active | paused | disabled")
    if body.get("status") == "active":
        if not (body.get("collection_allowed", s.collection_allowed)):
            raise HTTPException(400, "Cannot activate a source without collection permission")
        if not s.active_adapter_id:
            raise HTTPException(400, "Activate a tested adapter first")
    if body.get("collection_allowed") and not (body.get("permission_evidence") or s.permission_evidence):
        raise HTTPException(400, "Record the permission evidence when allowing collection")
    if "domain" in body:
        body["domain"] = _domain(body["domain"])
    if "extra_domains" in body:
        body["extra_domains"] = [_domain(x) for x in body["extra_domains"]]
    for k, v in body.items():
        if k in allowed:
            setattr(s, k, v)
    if body.get("status") == "active":
        s.consecutive_failures = 0
        if body.get("clear_block"):
            s.health_status, s.blocked_reason, s.blocked_until = "unknown", None, None
    audit.record(db, actor, "source.updated", "source", s.id,
                 jsonable_encoder({k: v for k, v in body.items() if k in allowed}))
    db.commit()
    return source_out(s, db)


@router.post("/{sid}/approve")
def approve_source(sid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Owner attestation in one step: review recorded, metadata + text collection allowed, evidence = this
    attestation (account and date). If a reviewed preset exists for the domain it is added as a draft adapter
    to test. robots.txt, rate limits and the no-bypass rule are unchanged; the source stays paused until an
    adapter is tested, activated and the source is switched to active."""
    from app.services.sources import owner_ops

    s = _get(db, sid)
    adapter = owner_ops.approve(db, s, actor)
    db.commit()
    out = source_out(s, db)
    out["preset_adapter_id"] = str(adapter.id) if adapter else None
    return out


class AnalyzeIn(BaseModel):
    novel_url: str
    chapter_url: str | None = None
    use_ai: bool = False


@router.post("/{sid}/analyze")
def analyze(sid: uuid.UUID, body: AnalyzeIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    """Fetch sample pages (subject to SSRF/robots/rate limits) and propose a parser configuration."""
    s = _get(db, sid)
    if not s.collection_allowed:
        raise HTTPException(400, "Collection is not permitted for this source")
    fx = None
    if s.active_adapter_id:
        fx = (db.get(SourceAdapter, s.active_adapter_id).config or {}).get("fixture_root")
    try:
        with SafeFetcher.for_source(s, {"fixture_root": fx}) as f:
            novel_html = f.get(body.novel_url).text
            na = analyzer.analyze_page(novel_html, body.novel_url)
            chapter_url = body.chapter_url
            if not chapter_url and na["chapter_list_candidates"]:
                from urllib.parse import urljoin

                from lxml.cssselect import CSSSelector

                from app.services.sources.extract import parse_html
                links = CSSSelector(na["chapter_list_candidates"][0]["css"])(parse_html(novel_html))
                chapter_url = urljoin(body.novel_url, links[0].get("href")) if links else None
            chapter_html = f.get(chapter_url).text if chapter_url else None
            ca = analyzer.analyze_page(chapter_html, chapter_url) if chapter_html else None
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    out = {"novel_analysis": na, "chapter_analysis": ca, "chapter_url": chapter_url}
    try:
        out["heuristic_config"] = analyzer.heuristic_config(na, ca)
    except Exception as e:  # noqa: BLE001
        out["heuristic_error"] = str(e)
    if body.use_ai:
        try:
            out["ai"] = analyzer.ai_config(novel_html, chapter_html, body.novel_url)
        except FactoryError as e:
            out["ai_error"] = {"code": e.code, "message": str(e)}
    return out


class AdapterIn(BaseModel):
    config: dict
    origin: str = "manual"
    notes: str | None = None


@router.post("/{sid}/adapters", status_code=201)
def create_adapter(sid: uuid.UUID, body: AdapterIn, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    s = _get(db, sid)
    try:
        cfg = validate_config(body.config)
    except Exception as e:
        raise HTTPException(422, f"Invalid adapter config: {e}") from e
    if cfg.fixture_root and actor.role != "admin":
        raise HTTPException(403, "Only admins may create fixture adapters")
    version = (db.scalar(select(func.max(SourceAdapter.version)).where(SourceAdapter.source_id == sid)) or 0) + 1
    a = SourceAdapter(source_id=s.id, version=version, kind="fixture" if cfg.fixture_root else "declarative_html",
                      config=cfg.model_dump(exclude_none=True), status="draft", origin=body.origin,
                      created_by=actor.label, notes=body.notes)
    db.add(a)
    db.flush()
    audit.record(db, actor, "adapter.created", "source_adapter", a.id, {"version": version})
    db.commit()
    return adapter_out(a)


class TestIn(BaseModel):
    novel_url: str
    sample_chapters: int = 3


@router.post("/{sid}/adapters/{aid}/test")
def test_adapter(sid: uuid.UUID, aid: uuid.UUID, body: TestIn, actor: Actor = Depends(editor),
                 db: Session = Depends(get_db)):
    s = _get(db, sid)
    a = db.get(SourceAdapter, aid)
    if a is None or a.source_id != s.id:
        raise HTTPException(404, "Adapter not found")
    if not s.collection_allowed:
        raise HTTPException(400, "Collection is not permitted for this source")
    from app.services.sources import owner_ops

    rep = owner_ops.test_adapter(db, s, a, body.novel_url, body.sample_chapters, actor)
    db.commit()
    return rep


@router.post("/{sid}/adapters/{aid}/activate")
def activate_adapter(sid: uuid.UUID, aid: uuid.UUID, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    s = _get(db, sid)
    a = db.get(SourceAdapter, aid)
    if a is None or a.source_id != s.id:
        raise HTTPException(404, "Adapter not found")
    if a.status not in ("validated", "active"):
        raise HTTPException(400, "Adapter must pass a test run before activation")
    healing.activate(db, s, a, actor)
    db.commit()
    return adapter_out(a)


class RollbackIn(BaseModel):
    target_adapter_id: uuid.UUID | None = None
    reason: str = "Manual rollback"


@router.post("/{sid}/adapters/rollback")
def rollback_adapter(sid: uuid.UUID, body: RollbackIn, actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    """Re-activate the previously active version (or the one given). The rolled-back version is kept."""
    s = _get(db, sid)
    try:
        target = healing.rollback(db, s, actor, body.reason, body.target_adapter_id)
    except FactoryError as e:
        raise HTTPException(400, {"code": e.code, "message": str(e)}) from e
    db.commit()
    return {"active_adapter": adapter_out(target), "source_status": s.status}


@router.post("/{sid}/heal", status_code=202)
def heal(sid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    """Start a self-healing attempt for the current adapter (normally started automatically on drift)."""
    s = _get(db, sid)
    if not s.collection_allowed:
        raise HTTPException(400, "Collection is not permitted for this source")
    a = db.get(SourceAdapter, s.active_adapter_id) if s.active_adapter_id else None
    if a is None:
        raise HTTPException(400, "Source has no adapter to repair")
    h = healing.start_heal(db, s, a, f"Started manually by {actor.label}", by=actor.label)
    if h is None:
        raise HTTPException(400, "Self-healing is disabled in settings")
    audit.record(db, actor, "adapter.heal_started", "adapter_heal", h.id, {"adapter_version": a.version})
    db.commit()
    return heal_out(h)


@router.get("/{sid}/heals/{hid}")
def get_heal(sid: uuid.UUID, hid: uuid.UUID, actor: Actor = Depends(editor), db: Session = Depends(get_db)):
    h = db.get(AdapterHeal, hid)
    if h is None or h.source_id != sid:
        raise HTTPException(404, "Healing attempt not found")
    return heal_out(h, with_samples=True)


@router.get("/{sid}/adapter-tests")
def adapter_tests(sid: uuid.UUID, limit: int = 50, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(AdapterTest).where(AdapterTest.source_id == sid)
                      .order_by(AdapterTest.created_at.desc()).limit(min(limit, 500))).all()
    return [{"id": str(t.id), "adapter_id": str(t.adapter_id) if t.adapter_id else None,
             "heal_id": str(t.heal_id) if t.heal_id else None, "kind": t.kind, "ok": t.ok,
             "classification": t.classification, "metrics": t.metrics, "regression": t.regression,
             "errors": t.errors, "created_by": t.created_by, "created_at": t.created_at.isoformat()} for t in rows]


@router.post("/{sid}/health-check", status_code=202)
def health_check(sid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    _get(db, sid)
    j, _ = engine.enqueue(db, "source.health_check", {"source_id": str(sid)}, created_by=actor.label)
    db.commit()
    engine.dispatch(j)
    return {"job_id": str(j.id)}


@router.get("/-/reports")
def reports(source_id: uuid.UUID | None = None, novel_id: uuid.UUID | None = None, resolved: bool | None = False,
            limit: int = 200, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    q = select(ParserReport).order_by(ParserReport.created_at.desc()).limit(min(limit, 1000))
    if source_id:
        q = q.where(ParserReport.source_id == source_id)
    if novel_id:
        q = q.where(ParserReport.novel_id == novel_id)
    if resolved is not None:
        q = q.where(ParserReport.resolved.is_(resolved))
    return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "severity": r.severity, "kind": r.kind,
             "message": r.message, "url": r.url, "details": r.details, "resolved": r.resolved,
             "source_id": str(r.source_id) if r.source_id else None, "novel_id": str(r.novel_id) if r.novel_id else None,
             "chapter_id": str(r.chapter_id) if r.chapter_id else None} for r in db.scalars(q).all()]


@router.post("/-/reports/{rid}/resolve")
def resolve_report(rid: uuid.UUID, actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    r = db.get(ParserReport, rid)
    if r is None:
        raise HTTPException(404, "Report not found")
    r.resolved, r.resolved_by = True, actor.label
    audit.record(db, actor, "parser_report.resolved", "parser_report", r.id)
    db.commit()
    return {"ok": True, "at": utcnow().isoformat()}
