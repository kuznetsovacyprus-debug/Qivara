"""Provider Tester: check runs (drama × provider), budgets, persistence of found sources, reports, exports."""
import csv
import io
import os
from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt
from app.core.errors import FactoryError, NotFound, ValidationFailed
from app.models import (
    Drama,
    Episode,
    ProviderCheckResult,
    ProviderCheckRun,
    ProviderReport,
    VideoProvider,
    VideoSource,
)
from app.models.base import utcnow
from app.services import audit
from app.services.audit import Actor
from app.services.drama.adapters import REGISTRY
from app.services.drama.adapters.base import (
    UNKNOWN,
    Adapter,
    CheckOutcome,
    DramaQuery,
    Meter,
    ProviderBlocked,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
    scrub,
)
from app.services.drama.normalize import norm_title
from app.services.drama.urls import validate_embed_url

RETRY_STATUSES = ("rate_limited", "timeout")
_transport_override: dict[str, httpx.BaseTransport] = {}  # tests: adapter key -> MockTransport


def set_transport(adapter_key: str, transport: httpx.BaseTransport | None) -> None:
    if transport is None:
        _transport_override.pop(adapter_key, None)
    else:
        _transport_override[adapter_key] = transport


def provider_credential(p: VideoProvider) -> str | None:
    if p.credential_enc:
        return decrypt(p.credential_enc)
    if p.credential_env:
        return os.environ.get(p.credential_env) or None
    return None


def build_adapter(p: VideoProvider) -> Adapter:
    cls = REGISTRY.get(p.adapter)
    if cls is None:
        raise ValidationFailed(f"unknown adapter {p.adapter}", code="unknown_adapter")
    return cls(p, provider_credential(p), transport=_transport_override.get(p.adapter))


def readiness(p: VideoProvider) -> dict:
    try:
        a = build_adapter(p)
        ready, reason = a.readiness()
    except (ValidationFailed, RuntimeError) as e:
        ready, reason = False, str(e)
    if ready and not p.enabled:
        ready, reason = False, "provider is disabled"
    return {"ready": ready, "status": "READY" if ready else "BLOCKED", "reason": reason}


def query_for(d: Drama) -> DramaQuery:
    return DramaQuery(drama_id=str(d.id), drama_type=d.drama_type, country=d.country, year=d.year,
                      title_ru=d.title_ru, title_en=d.title_en, title_original=d.title_original,
                      alt_titles=list(d.alt_titles or []), tmdb_id=d.tmdb_id, external_ids=dict(d.external_ids or {}),
                      expected_episodes=d.episode_count)


def units_used_today(db: Session, provider_id) -> int:
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(db.scalar(select(func.coalesce(func.sum(ProviderCheckResult.cost_units), 0)).where(
        ProviderCheckResult.provider_id == provider_id, ProviderCheckResult.created_at >= start)) or 0)


# ------------------------------------------------------------------ runs

def create_run(db: Session, actor: Actor, provider_ids: list[str] | None = None, drama_ids: list[str] | None = None,
               segment: str = "both", name: str | None = None, country: str | None = None) -> ProviderCheckRun:
    if segment not in ("long", "short", "both"):
        raise ValidationFailed("segment must be long, short or both", code="segment")
    pq = select(VideoProvider)
    if provider_ids:
        pq = pq.where(VideoProvider.id.in_(provider_ids))
    else:
        pq = pq.where(VideoProvider.enabled.is_(True))
    providers = db.scalars(pq.order_by(VideoProvider.priority, VideoProvider.slug)).all()
    if not providers:
        raise ValidationFailed("no providers selected (enable at least one provider)", code="no_providers")
    dq = select(Drama)
    if drama_ids:
        dq = dq.where(Drama.id.in_(drama_ids))
    if segment != "both":
        dq = dq.where(Drama.drama_type == segment)
    if country:
        dq = dq.where(Drama.country == country.upper())
    dramas = db.scalars(dq.order_by(Drama.created_at)).all()
    if not dramas:
        raise ValidationFailed("no dramas match the selection", code="no_dramas")
    run = ProviderCheckRun(name=name, provider_ids=[str(p.id) for p in providers],
                           drama_ids=[str(d.id) for d in dramas], segment=segment, status="queued",
                           pairs_total=len(providers) * len(dramas), includes_mock=any(p.is_mock for p in providers),
                           created_by=actor.label)
    db.add(run)
    db.flush()
    from app.services.jobs import engine

    job, _ = engine.enqueue(db, "drama.check_run", {"run_id": str(run.id)}, idempotency_key=f"drama.check_run:{run.id}",
                            created_by=actor.label)
    run.job_id = job.id
    audit.record(db, actor, "drama.check_run_created", "provider_check_run", run.id,
                 {"providers": [p.slug for p in providers], "dramas": len(dramas), "segment": segment})
    return run


def _save_result(db: Session, run: ProviderCheckRun, d: Drama, p: VideoProvider, out: CheckOutcome, meter: Meter | None,
                 status: str | None = None) -> ProviderCheckResult:
    r = db.scalar(select(ProviderCheckResult).where(ProviderCheckResult.run_id == run.id,
                                                    ProviderCheckResult.drama_id == d.id,
                                                    ProviderCheckResult.provider_id == p.id))
    if r is None:
        r = ProviderCheckResult(run_id=run.id, drama_id=d.id, provider_id=p.id, api_calls=0, cost_units=0)
        db.add(r)
    r.status = status or out.status
    r.exact_match = out.exact_match
    r.matched_external_id, r.matched_title, r.candidates = out.matched_external_id, out.matched_title, out.candidates
    r.full_episodes = out.full_episodes
    r.expected_episodes = out.expected_episodes if out.expected_episodes is not None else d.episode_count
    r.audio_languages = out.audio_languages or [UNKNOWN]
    r.subtitle_languages = out.subtitle_languages or [UNKNOWN]
    r.dubbing_studios, r.qualities = out.dubbing_studios, out.qualities
    r.geo_restrictions, r.embed_available, r.official_links = out.geo_restrictions, out.embed_available, out.official_links
    r.error_code, r.error_message = out.error_code, out.error_message
    r.is_mock = p.is_mock
    r.evidence = {**out.evidence, **({"metadata": out.metadata} if out.metadata else {})}
    if meter is not None:  # a retried check accumulates its calls and cost
        r.latency_ms = meter.latency_ms
        r.api_calls = (r.api_calls or 0) + meter.calls
        r.cost_units = (r.cost_units or 0) + meter.units
    r.cost_amount = round(r.cost_units * p.cost_per_unit, 6) if p.cost_per_unit is not None else None
    db.flush()
    return r


def _persist_sources(db: Session, d: Drama, p: VideoProvider, out: CheckOutcome) -> dict:
    """Store episodes and embed sources found by a video provider. Invalid embed URLs are dropped."""
    stored, rejected = 0, []
    hosts = list(p.allowed_embed_hosts or [])
    for e in out.episodes:
        try:
            url = validate_embed_url(e.embed_url, hosts)
        except ValidationFailed as ex:
            rejected.append({"episode": e.number, "code": ex.code})
            continue
        ep = db.scalar(select(Episode).where(Episode.drama_id == d.id, Episode.season == e.season,
                                             Episode.number == e.number))
        if ep is None:
            ep = Episode(drama_id=d.id, season=e.season, number=e.number, title={})
            db.add(ep)
            db.flush()
        vs = db.scalar(select(VideoSource).where(VideoSource.episode_id == ep.id, VideoSource.provider_id == p.id,
                                                 VideoSource.external_id == e.external_id))
        if vs is None:
            vs = VideoSource(episode_id=ep.id, provider_id=p.id, external_id=e.external_id)
            db.add(vs)
        vs.embed_url, vs.official_url = url, e.official_url
        vs.audio_languages, vs.subtitle_languages = e.audio_languages or [UNKNOWN], e.subtitle_languages or [UNKNOWN]
        vs.dubbing_studio, vs.quality, vs.region_rules, vs.player_api = e.dubbing_studio, e.quality, e.region_rules, e.player_api
        vs.health_status, vs.checked_at, vs.last_error, vs.is_mock = "ok", utcnow(), None, p.is_mock
        stored += 1
    db.flush()
    return {"sources_stored": stored, "sources_rejected": rejected}


def _apply_metadata(d: Drama, out: CheckOutcome) -> None:
    """Metadata from a provider is applied only when the drama's TMDB id was set by a person (confirmed id);
    a search match stays a suggestion in the result evidence."""
    m = out.metadata or {}
    if not m or d.tmdb_id is None or str(d.tmdb_id) != str(m.get("tmdb_id")):
        return
    if d.episode_count is None and m.get("number_of_episodes"):
        d.episode_count, d.episode_count_source = int(m["number_of_episodes"]), "tmdb"
    if not d.title_original and m.get("original_name"):
        d.title_original = m["original_name"]
    if not d.title_en and m.get("name_en") and m["name_en"] != d.title_original:
        d.title_en = m["name_en"]
    known = {norm_title(t) for t in [d.title_ru, d.title_en, d.title_original, *(d.alt_titles or [])] if t}
    extra = [t for t in (m.get("alt_titles") or []) if norm_title(t) not in known]
    if extra:
        d.alt_titles = [*(d.alt_titles or []), *extra][:30]
    if not d.poster_url and m.get("poster"):
        d.poster_url, d.poster_provenance = m["poster"]["url"], m["poster"]


def check_pair(db: Session, run: ProviderCheckRun, d: Drama, p: VideoProvider, adapter: Adapter) -> ProviderCheckResult:
    budget = p.daily_unit_budget
    if budget is not None and units_used_today(db, p.id) >= budget:
        return _save_result(db, run, d, p, CheckOutcome(status="budget_exhausted", error_code="budget_exhausted",
                                                        error_message=f"daily unit budget {budget} reached"), None)
    meter = Meter()
    q = query_for(d)
    try:
        out = adapter.check(q, meter)
    except ProviderRateLimited as e:
        out = CheckOutcome(status="rate_limited", error_code="rate_limited", error_message=str(e)[:500],
                           evidence={"retry_after": e.retry_after})
    except ProviderTimeout as e:
        out = CheckOutcome(status="timeout", error_code="timeout", error_message=str(e)[:500])
    except ProviderBlocked as e:
        out = CheckOutcome(status="blocked", error_code=e.code, error_message=str(e)[:500])
    except ProviderHTTPError as e:
        out = CheckOutcome(status="error", error_code=e.code, error_message=str(e)[:500])
    except Exception as e:  # noqa: BLE001 - adapter bug must not stop the run; message is scrubbed
        out = CheckOutcome(status="error", error_code="adapter_exception",
                           error_message=scrub(f"{type(e).__name__}: {e}", [adapter.credential]))
    if out.status == "found" and p.kind == "video" and out.episodes:
        out.evidence = {**out.evidence, **_persist_sources(db, d, p, out)}
    if out.status == "found" and p.kind == "metadata":
        _apply_metadata(d, out)
    return _save_result(db, run, d, p, out, meter)


def execute_run(db: Session, run_id, attempt: int, max_attempts: int, heartbeat=None) -> dict:
    run = db.get(ProviderCheckRun, run_id)
    if run is None:
        raise NotFound("check run not found")
    if run.status == "cancelled":
        return {"status": "cancelled"}
    run.status = "running"
    run.started_at = run.started_at or utcnow()
    db.commit()
    providers = [db.get(VideoProvider, pid) for pid in run.provider_ids]
    dramas = [db.get(Drama, did) for did in run.drama_ids]
    pending_retry = 0
    for p in [x for x in providers if x is not None]:
        ready = readiness(p)
        adapter = build_adapter(p) if ready["ready"] else None
        stop_provider = False
        done = {r.drama_id: r for r in db.scalars(select(ProviderCheckResult).where(
            ProviderCheckResult.run_id == run.id, ProviderCheckResult.provider_id == p.id)).all()}
        todo = [d for d in dramas if d is not None
                and (d.id not in done or done[d.id].status in RETRY_STATUSES)]
        # never-attempted pairs first, earlier failures last: one persistently failing title cannot starve the rest
        todo.sort(key=lambda d: 0 if d.id not in done or done[d.id].error_code == "not_attempted" else 1)
        for d in todo:
            if heartbeat:
                heartbeat()
            existing = done.get(d.id)
            if adapter is None:
                _save_result(db, run, d, p, CheckOutcome(status="blocked", error_code="provider_blocked",
                                                         error_message=ready["reason"]), None)
            elif stop_provider:
                if existing is None:
                    _save_result(db, run, d, p, CheckOutcome(status="rate_limited", error_code="not_attempted",
                                                             error_message="not attempted: provider rate limited"), None)
                pending_retry += 1
            else:
                r = check_pair(db, run, d, p, adapter)
                if r.status in RETRY_STATUSES:
                    pending_retry += 1
                    stop_provider = r.status == "rate_limited"  # back off from this provider for this attempt
            db.commit()
    run.pairs_done = db.scalar(select(func.count()).select_from(ProviderCheckResult).where(
        ProviderCheckResult.run_id == run.id, ProviderCheckResult.status.notin_(RETRY_STATUSES))) or 0
    if pending_retry and attempt < max_attempts:
        db.commit()
        raise FactoryError(f"{pending_retry} checks rate limited or timed out; retrying with backoff",
                           code="drama_check_retry", retryable=True)
    run.status = "partial" if pending_retry else "done"
    run.finished_at = utcnow()
    rep = ProviderReport(run_id=run.id, generated_at=utcnow(), summary=build_report(db, run.id))
    db.add(rep)
    db.commit()
    return {"status": run.status, "pairs_done": run.pairs_done, "pairs_total": run.pairs_total,
            "pending_retry": pending_retry}


# ------------------------------------------------------------------ reports

def _title(d: Drama) -> str:
    return d.title_ru or d.title_en or d.title_original or str(d.id)


def _has(langs: list, code: str) -> bool:
    return code in (langs or [])


def _stats(rows: list[tuple[ProviderCheckResult, Drama]]) -> dict:
    n = len(rows)
    by = {}
    for r, _ in rows:
        by[r.status] = by.get(r.status, 0) + 1
    found = [r for r, _ in rows if r.status == "found" and r.exact_match]
    attempted = n - by.get("blocked", 0) - by.get("budget_exhausted", 0) - by.get("skipped", 0)
    errors = by.get("error", 0) + by.get("timeout", 0) + by.get("rate_limited", 0)
    full_known = [r for r in found if r.expected_episodes and r.full_episodes is not None]
    full_complete = [r for r in full_known if r.full_episodes >= r.expected_episodes]
    lat = [r.latency_ms for r, _ in rows if r.latency_ms is not None and r.status not in ("blocked",)]
    costs = [r.cost_amount for r, _ in rows if r.cost_amount is not None]
    return {
        "checked": n, "by_status": by, "exact_found": len(found),
        "found_share": round(len(found) / attempted, 4) if attempted else None,
        "full_series_complete": len(full_complete), "full_series_incomplete": len(full_known) - len(full_complete),
        "full_series_unknown_expected": len(found) - len(full_known),
        "episodes_found": sum(r.full_episodes or 0 for r in found),
        "audio": {"ru": sum(_has(r.audio_languages, "ru") for r in found),
                  "en": sum(_has(r.audio_languages, "en") for r in found),
                  "unknown": sum(_has(r.audio_languages, UNKNOWN) for r in found)},
        "subtitles": {"ru": sum(_has(r.subtitle_languages, "ru") for r in found),
                      "en": sum(_has(r.subtitle_languages, "en") for r in found),
                      "unknown": sum(_has(r.subtitle_languages, UNKNOWN) for r in found)},
        "embed": {"yes": sum(1 for r in found if r.embed_available is True),
                  "no": sum(1 for r in found if r.embed_available is False),
                  "unknown": sum(1 for r in found if r.embed_available is None)},
        "error_rate": round(errors / attempted, 4) if attempted else None,
        "avg_latency_ms": int(sum(lat) / len(lat)) if lat else None,
        "api_calls": sum(r.api_calls or 0 for r, _ in rows), "cost_units": sum(r.cost_units or 0 for r, _ in rows),
        "cost_amount": round(sum(costs), 6) if costs else None,
    }


def priority_score(s: dict) -> float | None:
    """Test-based ranking: exact matches, complete series, RU/EN availability, minus errors."""
    if not s["checked"] or s["found_share"] is None:
        return None
    found = max(s["exact_found"], 1)
    lang = (s["audio"]["ru"] + s["audio"]["en"] + s["subtitles"]["ru"] + s["subtitles"]["en"]) / (4 * found)
    complete = s["full_series_complete"] / found
    return round(0.5 * s["found_share"] + 0.3 * complete + 0.2 * lang - 0.2 * (s["error_rate"] or 0), 4)


def build_report(db: Session, run_id) -> dict:
    run = db.get(ProviderCheckRun, run_id)
    if run is None:
        raise NotFound("check run not found")
    rows = db.execute(select(ProviderCheckResult, Drama).join(Drama, Drama.id == ProviderCheckResult.drama_id)
                      .where(ProviderCheckResult.run_id == run.id)).all()
    providers = {str(p.id): p for p in db.scalars(select(VideoProvider).where(
        VideoProvider.id.in_(run.provider_ids))).all()}
    prov_out = []
    for pid in run.provider_ids:
        p = providers.get(pid)
        if p is None:
            continue
        mine = [(r, d) for r, d in rows if str(r.provider_id) == pid]
        segs = {seg: _stats([(r, d) for r, d in mine if d.drama_type == seg]) for seg in ("long", "short")}
        total = _stats(mine)
        prov_out.append({"id": pid, "slug": p.slug, "name": p.name, "kind": p.kind, "is_mock": p.is_mock,
                         "docs_status": p.docs_status, "rights_status": p.rights_status, "priority": p.priority,
                         "total": total, "segments": segs,
                         "suggested_score": None if p.kind == "metadata" else priority_score(total)})
    matrix: dict[str, dict] = {}
    for r, d in rows:
        m = matrix.setdefault(str(d.id), {"drama_id": str(d.id), "title": _title(d), "title_en": d.title_en,
                                          "title_original": d.title_original, "type": d.drama_type,
                                          "country": d.country, "year": d.year, "year_verified": d.year_verified,
                                          "cells": {}})
        p = providers.get(str(r.provider_id))
        m["cells"][p.slug if p else str(r.provider_id)] = {
            "status": r.status, "exact": r.exact_match, "external_id": r.matched_external_id,
            "episodes": r.full_episodes, "expected": r.expected_episodes, "audio": r.audio_languages,
            "subtitles": r.subtitle_languages, "studios": r.dubbing_studios, "qualities": r.qualities,
            "geo": r.geo_restrictions, "embed": r.embed_available, "ads": r.ads, "mobile": r.mobile_playback,
            "latency_ms": r.latency_ms, "cost_units": r.cost_units, "error": r.error_code, "is_mock": r.is_mock}
    video_live = [p.slug for p in providers.values() if p.kind == "video" and not p.is_mock]
    video_all = [p.slug for p in providers.values() if p.kind == "video"]
    gaps = []
    for m in matrix.values():
        found_live = [s for s in video_live if m["cells"].get(s, {}).get("status") == "found"]
        found_any = [s for s in video_all if m["cells"].get(s, {}).get("status") == "found"]
        if not found_live:
            gaps.append({"drama_id": m["drama_id"], "title": m["title"], "type": m["type"],
                         "found_only_in_mock": bool(found_any)})
    ranking = sorted([p for p in prov_out if p["suggested_score"] is not None and not p["is_mock"]],
                     key=lambda p: -p["suggested_score"])
    return {
        "run": {"id": str(run.id), "name": run.name, "status": run.status, "segment": run.segment,
                "pairs_total": run.pairs_total, "includes_mock": run.includes_mock,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None},
        "providers": prov_out,
        "matrix": sorted(matrix.values(), key=lambda m: m["title"]),
        "gaps": sorted(gaps, key=lambda g: g["title"]),
        "suggested_priority": [{"slug": p["slug"], "score": p["suggested_score"]} for p in ranking],
        "notes": [
            "MOCK results (is_mock=true) are test fixtures and are excluded from gaps and priority suggestions.",
            "'unknown' means not determined, never 'absent'. Ads and mobile playback are checked manually.",
            "BLOCKED means the provider is not usable yet (no verified contract, key or permission).",
        ],
    }


CSV_COLUMNS = ["drama_id", "title", "title_en", "title_original", "type", "country", "year", "year_verified",
               "provider", "is_mock", "status", "exact", "external_id", "episodes", "expected", "audio", "subtitles",
               "studios", "qualities", "geo", "embed", "ads", "mobile", "latency_ms", "cost_units", "error"]


def report_csv(report: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for m in report["matrix"]:
        for slug, c in sorted(m["cells"].items()):
            w.writerow([m["drama_id"], m["title"], m["title_en"] or "", m["title_original"] or "", m["type"],
                        m["country"], m["year"] or "", m["year_verified"], slug, c["is_mock"], c["status"],
                        "" if c["exact"] is None else c["exact"], c["external_id"] or "",
                        "" if c["episodes"] is None else c["episodes"], "" if c["expected"] is None else c["expected"],
                        ";".join(c["audio"] or []), ";".join(c["subtitles"] or []), ";".join(c["studios"] or []),
                        ";".join(c["qualities"] or []), "" if c["geo"] is None else str(c["geo"]),
                        "" if c["embed"] is None else c["embed"], c["ads"], c["mobile"],
                        "" if c["latency_ms"] is None else c["latency_ms"], c["cost_units"], c["error"] or ""])
    return buf.getvalue()


def latest_report(db: Session, run_id) -> dict:
    rep = db.scalar(select(ProviderReport).where(ProviderReport.run_id == run_id)
                    .order_by(ProviderReport.generated_at.desc()))
    return rep.summary if rep else build_report(db, run_id)


def record_manual(db: Session, actor: Actor, result_id, ads: str | None, mobile: str | None) -> ProviderCheckResult:
    """Ads / mobile playback are verified by a person (or an allowed browser test) and recorded here."""
    r = db.get(ProviderCheckResult, result_id)
    if r is None:
        raise NotFound("result not found")
    for v in (ads, mobile):
        if v is not None and v not in ("unknown", "none", "present", "works", "broken"):
            raise ValidationFailed("value must be unknown/none/present/works/broken", code="manual_value")
    if ads is not None:
        r.ads = ads
    if mobile is not None:
        r.mobile_playback = mobile
    audit.record(db, actor, "drama.manual_check", "provider_check_result", r.id, {"ads": ads, "mobile": mobile})
    return r

