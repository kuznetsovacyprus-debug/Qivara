"""Milestone C: drift detection, self-healing of declarative adapters, activation and rollback.

Flow (spec §10): a structure failure during sync, or a failed periodic health check, classified as selector
drift pauses the adapter (status `broken`, source `broken`) and opens an AdapterHeal attempt. The attempt
captures sanitized DOM skeletons, builds candidate revisions (1. deterministic repair of the selectors that
stopped matching, 2. heuristic rebuild, 3. AI proposal through the router, which stays blocked while live
calls are off), tests each with the same engine and regression-compares it to the last good structure
signature. A passing candidate becomes a new adapter version in `validated` state. It is activated
automatically only if the owner enabled `adapter_auto_activate` AND the adapter has fixture tests that all
pass; a post-activation health check then confirms it or rolls it back. Otherwise it waits for review.
Access restrictions (401/403/451, CAPTCHA, robots) and transient failures are never treated as drift.
"""
from datetime import timedelta
from urllib.parse import urljoin

from lxml.cssselect import CSSSelector, SelectorError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.errors import FactoryError, FetchBlocked, ValidationFailed
from app.core.logging import get_logger
from app.models import AdapterHeal, AdapterTest, Novel, Source, SourceAdapter
from app.models.base import utcnow
from app.services import audit, notify, outbox, settings_store
from app.services.sources import analyzer
from app.services.sources.config_schema import validate_config
from app.services.sources.extract import parse_html
from app.services.sources.fetcher import SOURCE_ACCESS_DENIED_CODES, SafeFetcher

log = get_logger(__name__)

ACCESS_CODES = SOURCE_ACCESS_DENIED_CODES | {"access_restricted_402", "robots_disallowed", "blocked_marker",
                                             "host_not_allowed", "path_not_allowed", "rights_blocked"}
TRANSIENT_CODES = {"timeout", "network", "dns", "http_429", "rate_limited", "source_cooldown", "host_busy",
                   "circuit_open", "too_large"}
OPEN_HEAL = ("running", "awaiting_review")
SYSTEM = audit.Actor.system("self-healing")


# ---------------------------------------------------------------- classification and regression

def _transient(code: str) -> bool:
    return code in TRANSIENT_CODES or code.startswith("http_5")


def metric_drift(sig: dict, baseline: dict) -> list[str]:
    """Extraction-metric drift: the page still parses but yields far less than the last good version."""
    out = []
    if baseline.get("chapters") and sig.get("chapters", 0) < baseline["chapters"] * 0.5:
        out.append(f"chapter list shrank from {baseline['chapters']} to {sig.get('chapters', 0)}")
    if baseline.get("avg_paragraphs") and sig.get("avg_paragraphs") is not None and \
            0 < baseline["avg_paragraphs"] and sig["avg_paragraphs"] < baseline["avg_paragraphs"] * 0.5:
        out.append(f"paragraphs per chapter dropped from {baseline['avg_paragraphs']:.1f} "
                   f"to {sig['avg_paragraphs']:.1f}")
    if baseline.get("avg_chars") and sig.get("avg_chars") is not None and sig["avg_chars"] < baseline["avg_chars"] * 0.4:
        out.append(f"text per chapter dropped from {baseline['avg_chars']:.0f} to {sig['avg_chars']:.0f} chars")
    return out


def classify(rep: dict, baseline: dict | None) -> tuple[str, list[str]]:
    """Return (ok | access | transient | drift, reasons)."""
    codes = rep.get("error_codes") or []
    if any(c in ACCESS_CODES or c.startswith("access_restricted") or c.startswith("rights_") for c in codes):
        return "access", rep.get("errors", [])
    structural = [c for c in codes if not _transient(c)]
    if codes and not structural:
        return "transient", rep.get("errors", [])
    if rep.get("ok"):
        drift = metric_drift(rep.get("structure_signature") or {}, baseline or {})
        return ("drift", drift) if drift else ("ok", [])
    return "drift", rep.get("errors", []) or ["test run failed"]


def regression(rep: dict, baseline: dict | None) -> dict:
    """Compare a candidate's test report with the last good structure signature."""
    sig = rep.get("structure_signature") or {}
    b = baseline or {}
    checks: list[dict] = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check("test_run", rep.get("ok"), "; ".join(rep.get("errors", []))[:500] or "ok")
    if b.get("chapters"):
        check("chapter_count", sig.get("chapters", 0) >= b["chapters"] * 0.9,
              f"{sig.get('chapters', 0)} vs baseline {b['chapters']}")
    if b.get("locked"):
        check("locked_count", sig.get("locked", 0) >= b["locked"] * 0.9,
              f"{sig.get('locked', 0)} vs baseline {b['locked']}")
    for key, label in (("avg_paragraphs", "paragraphs per chapter"), ("avg_chars", "chars per chapter")):
        if b.get(key):
            ratio = (sig.get(key) or 0) / b[key]
            check(key, 0.6 <= ratio <= 1.6, f"{label}: {sig.get(key, 0):.1f} vs baseline {b[key]:.1f}")
    fx_total, fx_pass = sig.get("fixture_tests", 0), sig.get("fixture_passed", 0)
    check("fixture_tests", fx_pass == fx_total, f"{fx_pass}/{fx_total} passed")
    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks, "auto_eligible": ok and fx_total > 0 and fx_pass == fx_total}


def baseline_for(db: Session, adapter: SourceAdapter) -> dict:
    if adapter.structure_signature:
        return dict(adapter.structure_signature)
    t = db.scalar(select(AdapterTest).where(AdapterTest.adapter_id == adapter.id, AdapterTest.ok.is_(True))
                  .order_by(AdapterTest.created_at.desc()).limit(1))
    return dict(t.metrics) if t else {}


def record_test(db: Session, source_id, adapter_id, kind: str, rep: dict, *, classification: str | None = None,
                regression_result: dict | None = None, heal_id=None, by: str | None = None) -> AdapterTest:
    t = AdapterTest(source_id=source_id, adapter_id=adapter_id, heal_id=heal_id, kind=kind, ok=bool(rep.get("ok")),
                    classification=classification or ("ok" if rep.get("ok") else "error"),
                    novel_url=rep.get("novel_url"), metrics=rep.get("structure_signature") or {},
                    regression=regression_result or {}, errors=list(rep.get("errors") or [])[:50],
                    created_by=by, created_at=utcnow())
    db.add(t)
    return t


# ---------------------------------------------------------------- activation and rollback

def activate(db: Session, source: Source, adapter: SourceAdapter, actor: audit.Actor, *, auto: bool = False) -> None:
    prev_id = source.active_adapter_id if source.active_adapter_id != adapter.id else adapter.previous_adapter_id
    for other in db.scalars(select(SourceAdapter).where(SourceAdapter.source_id == source.id,
                                                        SourceAdapter.status == "active",
                                                        SourceAdapter.id != adapter.id)).all():
        other.status = "archived"
    adapter.previous_adapter_id = prev_id
    adapter.status, adapter.activated_at = "active", utcnow()
    source.active_adapter_id = adapter.id
    if source.status == "broken":
        source.status = "active" if auto else "paused"
    for h in db.scalars(select(AdapterHeal).where(AdapterHeal.new_adapter_id == adapter.id,
                                                  AdapterHeal.status == "awaiting_review")).all():
        h.status, h.finished_at = "confirmed", utcnow()
    audit.record(db, actor, "adapter.activated", "source_adapter", adapter.id,
                 {"version": adapter.version, "auto": auto, "previous_adapter_id": str(prev_id) if prev_id else None})


def rollback(db: Session, source: Source, actor: audit.Actor, reason: str, target_id=None) -> SourceAdapter:
    """Re-activate the version that was active before the current one (or `target_id`)."""
    current = db.get(SourceAdapter, source.active_adapter_id) if source.active_adapter_id else None
    target = db.get(SourceAdapter, target_id) if target_id else \
        (db.get(SourceAdapter, current.previous_adapter_id) if current and current.previous_adapter_id else None)
    if target is None or target.source_id != source.id:
        raise ValidationFailed("No previous adapter version to roll back to", code="no_rollback_target")
    if current is not None and current.id != target.id:
        current.status = "rolled_back"
    source.active_adapter_id = target.id
    if target.status == "broken":  # the previous version is known not to work: keep the source stopped
        source.status = "broken"
    else:
        target.status, target.activated_at = "active", utcnow()
        if source.status == "broken":
            source.status = "paused"
    if current is not None:
        for h in db.scalars(select(AdapterHeal).where(AdapterHeal.new_adapter_id == current.id,
                                                      AdapterHeal.status.in_(("auto_activated", "confirmed")))).all():
            h.status, h.finished_at, h.error = "rolled_back", utcnow(), reason[:2000]
    audit.record(db, actor, "adapter.rolled_back", "source_adapter", target.id,
                 {"from": str(current.id) if current else None, "from_version": current.version if current else None,
                  "to_version": target.version, "reason": reason[:500]})
    notify.alert(db, "critical" if target.status == "broken" else "warning", "parser",
                 f"Parser rolled back on {source.domain}: v{current.version if current else '?'} → v{target.version}",
                 reason[:500] + (" Source stays stopped until a working version is activated."
                                 if target.status == "broken" else ""),
                 dedup_key=f"rollback:{source.id}:{current.id if current else ''}", link=f"/sources/{source.id}")
    return target


# ---------------------------------------------------------------- starting a heal

def on_drift(db: Session, source: Source, adapter: SourceAdapter, reason: str, url: str | None) -> AdapterHeal | None:
    """Called when the adapter is paused for drift (ingest.break_adapter). Emits adapter.failed, opens a heal."""
    outbox.emit(db, "adapter.failed", "source_adapter", adapter.id,
                {"source_id": str(source.id), "domain": source.domain, "adapter_id": str(adapter.id),
                 "version": adapter.version, "reason": reason[:300], "url": url})
    return start_heal(db, source, adapter, reason, url)


def start_heal(db: Session, source: Source, adapter: SourceAdapter, reason: str, url: str | None = None,
               by: str = "self-healing") -> AdapterHeal | None:
    from app.services.jobs import engine

    if not settings_store.get(db, "adapter_self_healing_enabled"):
        return None
    existing = db.scalar(select(AdapterHeal).where(AdapterHeal.failed_adapter_id == adapter.id,
                                                   AdapterHeal.status.in_(OPEN_HEAL)))
    if existing:
        return existing
    novel_url = db.scalar(select(Novel.source_url).where(Novel.source_id == source.id, Novel.source_url.isnot(None))
                          .order_by(Novel.created_at.asc()).limit(1))
    heal = AdapterHeal(source_id=source.id, failed_adapter_id=adapter.id, status="running", reason=reason[:4000],
                       novel_url=novel_url, baseline=baseline_for(db, adapter), candidates=[])
    db.add(heal)
    db.flush()
    engine.enqueue(db, "adapter.heal", {"heal_id": str(heal.id)}, idempotency_key=f"adapter.heal:{heal.id}",
                   priority=60, created_by=by)
    log.info("adapter_heal_started", source=source.domain, adapter_version=adapter.version)
    return heal


# ---------------------------------------------------------------- candidate construction

def _count(root, css: str | None) -> int:
    if not css:
        return 0
    try:
        return len(CSSSelector(css)(root))
    except SelectorError:
        return 0


def relaxations(css: str) -> list[str]:
    """Shorter variants of a descendant selector: 'ul.chapter-list li.chapter' -> ['li.chapter']."""
    parts = [p for p in css.replace(">", " > ").split()]
    out = []
    for i in range(1, len(parts)):
        tail = parts[i:]
        while tail and tail[0] == ">":
            tail = tail[1:]
        if tail:
            v = " ".join(tail)
            if v not in out:
                out.append(v)
    return out


def _repair_sel(sel: dict | None, root, alternatives: list[str], changes: list, path: str, required: bool,
                prefer_max: bool = False) -> dict | None:
    if not sel or not sel.get("css") or root is None:
        return sel
    if _count(root, sel["css"]):
        return sel
    options = [c for c in relaxations(sel["css"]) + [a for a in alternatives if a] if _count(root, c)]
    if prefer_max and options:
        options.sort(key=lambda c: -_count(root, c))
    if options:
        changes.append({"field": path, "from": sel["css"], "to": options[0]})
        return {**sel, "css": options[0]}
    if required:
        changes.append({"field": path, "from": sel["css"], "to": None, "unresolved": True})
        return sel
    changes.append({"field": path, "from": sel["css"], "to": None, "dropped": True})
    return None


def repair_config(old: dict, novel_html: str, chapter_html: str | None, na: dict, ca: dict | None) -> tuple[dict, list]:
    """Keep every rule that still matches; replace only selectors that match nothing on the new pages."""
    import copy

    cfg = copy.deepcopy(old)
    changes: list[dict] = []
    nroot = parse_html(novel_html)
    croot = parse_html(chapter_html) if chapter_html else None
    meta = na.get("metadata_candidates") or {}
    novel = cfg["novel"]
    novel["title"] = _repair_sel(novel.get("title"), nroot, [c.get("css") for c in na.get("title_candidates", [])],
                                 changes, "novel.title", True)
    for key in ("author", "description", "genres", "cover", "status", "tags", "declared_chapter_count"):
        if key in novel:
            alt = [(meta.get(key) or {}).get("css")]
            novel[key] = _repair_sel(novel.get(key), nroot, alt, changes, f"novel.{key}", False)
            if novel[key] is None:
                novel.pop(key)
    cl = cfg["chapter_list"]
    if cl.get("mode", "toc") == "toc":
        cl["item"] = _repair_sel(cl.get("item"), nroot, [c["css"] for c in na.get("chapter_list_candidates", [])],
                                 changes, "chapter_list.item", True, prefer_max=True)
        for key in ("volume",):
            if key in cl:
                cl[key] = _repair_sel(cl.get(key), nroot, [], changes, f"chapter_list.{key}", False)
                if cl[key] is None:
                    cl.pop(key)
        if cl.get("next_page") and not _count(nroot, cl["next_page"].get("css")):
            nxt = [n.get("css") for n in na.get("next_page_candidates", []) if n.get("css")]
            cl["next_page"] = _repair_sel(cl["next_page"], nroot, nxt, changes, "chapter_list.next_page", True)
    else:
        cl["first_chapter"] = _repair_sel(cl.get("first_chapter"), nroot, [], changes, "chapter_list.first_chapter",
                                          True)
    ch = cfg["chapter"]
    if croot is not None:
        content_alt = [((ca or {}).get("content_candidate") or {}).get("css")]
        ch["content"] = _repair_sel(ch.get("content"), croot, content_alt, changes, "chapter.content", True)
        title_alt = [c.get("css") for c in (ca or {}).get("title_candidates", [])]
        if ch.get("title"):
            ch["title"] = _repair_sel(ch.get("title"), croot, title_alt, changes, "chapter.title", False)
            if ch["title"] is None:
                ch.pop("title")
        for key in ("next_page", "next_chapter"):  # may legitimately be absent on the sampled page: keep
            if ch.get(key) and not _count(croot, ch[key].get("css")):
                ch[key] = _repair_sel(ch[key], croot, [], changes, f"chapter.{key}", True)
    validate_config(cfg)
    return cfg, changes


def merge_revision(old: dict, new: dict) -> dict:
    """Take revised selectors from `new`, keep fetch policy, fixture tests and markers from `old`."""
    out = {**{k: v for k, v in old.items() if k not in analyzer.REVISABLE},
           **{k: v for k, v in new.items() if k in analyzer.REVISABLE}}
    ch_old, ch_new = old.get("chapter", {}), dict(out.get("chapter", {}))
    for key in ("remove", "remove_text_patterns", "incomplete_markers", "error_markers", "same_chapter_regex"):
        if ch_old.get(key):
            ch_new[key] = sorted(set(ch_new.get(key) or []) | set(ch_old[key])) if isinstance(ch_old[key], list) \
                else ch_old[key]
    out["chapter"] = ch_new
    if old.get("novel", {}).get("external_id_regex"):
        out["novel"] = {**out["novel"], "external_id_regex": old["novel"]["external_id_regex"]}
    validate_config(out)
    return out


def _sample_chapter_url(cfg: dict, novel_html: str, novel_url: str, na: dict) -> str | None:
    """An authorized fixture chapter if configured, else the first chapter link found by the old selector,
    a relaxed form of it, or the analyzer's chapter-list candidate."""
    if cfg.get("fixture_tests"):
        return cfg["fixture_tests"][0]["url"]
    cl = cfg.get("chapter_list", {})
    css = ((cl.get("first_chapter") if cl.get("mode") == "next_link" else cl.get("item")) or {}).get("css")
    root = parse_html(novel_html)
    options = ([css, *relaxations(css)] if css else []) + [c["css"] for c in na.get("chapter_list_candidates", [])]
    for option in options:
        try:
            els = CSSSelector(option)(root)
        except SelectorError:
            continue
        for el in els:
            a = el if el.tag == "a" else el.find(".//a")
            if a is not None and a.get("href"):
                return urljoin(novel_url, a.get("href"))
    return None


# ---------------------------------------------------------------- the heal job

def run_heal(heal_id) -> dict:
    """Executed by the `adapter.heal` job. Fetches happen outside DB transactions."""
    from app.core.errors import LiveCallsDisabled

    with session_scope() as db:
        heal = db.get(AdapterHeal, heal_id)
        if heal is None or heal.status != "running":
            return {"skipped": "not running"}
        src = db.get(Source, heal.source_id)
        failed = db.get(SourceAdapter, heal.failed_adapter_id)
        old_cfg, novel_url, baseline = dict(failed.config), heal.novel_url, dict(heal.baseline or {})
        src_id, reason = src.id, heal.reason or ""
        use_ai = bool(settings_store.get(db, "adapter_heal_ai_enabled"))
        retention = int(settings_store.get(db, "diagnostic_sample_retention_days") or 30)
        fetcher = SafeFetcher.for_source(src, old_cfg)
    if not novel_url:
        return _finish(heal_id, "failed", error="No novel of this source to sample; add one or fix the adapter manually")
    candidates: list[dict] = []
    chosen = None
    try:
        try:
            novel_html = fetcher.get(novel_url).text
            na = analyzer.analyze_page(novel_html, novel_url)
            chapter_url = _sample_chapter_url(old_cfg, novel_html, novel_url, na)
            chapter_html = fetcher.get(chapter_url).text if chapter_url else None
            ca = analyzer.analyze_page(chapter_html, chapter_url) if chapter_html else None
        except FetchBlocked as e:
            with session_scope() as db:
                from app.services.sources import policy

                policy.handle_fetch_error(db, db.get(Source, src_id), e, novel_url)
            return _finish(heal_id, "failed", error=f"Access restricted ({e.code}); this is not selector drift and "
                                                    "no workaround is attempted")
        except FactoryError as e:
            if e.retryable:
                raise  # transient: the job engine retries with backoff
            return _finish(heal_id, "failed", error=f"{e.code}: {e}")
        with session_scope() as db:
            heal = db.get(AdapterHeal, heal_id)
            heal.samples = {"novel_url": novel_url, "chapter_url": chapter_url,
                            "novel_skeleton": analyzer.skeleton(novel_html, 8000),
                            "chapter_skeleton": analyzer.skeleton(chapter_html, 8000) if chapter_html else None}
            heal.samples_expire_at = utcnow() + timedelta(days=retention)

        def attempt(origin: str, build):
            nonlocal chosen
            entry: dict = {"origin": origin}
            try:
                cfg, extra = build()
                entry.update(extra)
                rep = analyzer.test_config(fetcher, cfg, novel_url, sample_chapters=3)
                reg = regression(rep, baseline)
                entry.update(ok=reg["ok"], auto_eligible=reg["auto_eligible"], checks=reg["checks"],
                             errors=rep.get("errors", [])[:10], signature=rep.get("structure_signature"))
                with session_scope() as db:
                    record_test(db, src_id, None, "heal_candidate", rep, heal_id=heal_id, regression_result=reg,
                                classification="ok" if reg["ok"] else "drift", by=origin)
                if reg["ok"] and chosen is None:
                    chosen = {"origin": origin, "config": cfg, "report": rep, "regression": reg, **extra}
            except LiveCallsDisabled as e:
                entry.update(ok=False, skipped=f"live AI calls are disabled: {e}")
            except FactoryError as e:
                entry.update(ok=False, errors=[f"{e.code}: {e}"])
            except Exception as e:  # noqa: BLE001 - a broken candidate must not abort the attempt
                entry.update(ok=False, errors=[f"{type(e).__name__}: {e}"])
            candidates.append({k: v for k, v in entry.items() if k not in ("config",)})

        attempt("repair", lambda: (lambda r: (r[0], {"changes": r[1]}))(
            repair_config(old_cfg, novel_html, chapter_html, na, ca)))
        if chosen is None:
            attempt("heuristic", lambda: (merge_revision(old_cfg, analyzer.heuristic_config(na, ca)), {}))
        if chosen is None and use_ai:
            def ai_build():
                res = analyzer.ai_config(novel_html, chapter_html, novel_url, previous_config=old_cfg, failure=reason)
                return merge_revision(old_cfg, res["config"]), {"ai_model": res["model"], "ai_cost": float(res["cost"] or 0),
                                                                "ai_is_mock": res["is_mock"]}
            attempt("ai", ai_build)
    finally:
        fetcher.close()
    return _conclude(heal_id, candidates, chosen)


def _finish(heal_id, status: str, error: str | None = None, candidates: list | None = None) -> dict:
    with session_scope() as db:
        heal = db.get(AdapterHeal, heal_id)
        src = db.get(Source, heal.source_id)
        heal.status, heal.error, heal.finished_at = status, error, utcnow()
        if candidates is not None:
            heal.candidates = candidates
        if status == "failed":
            notify.alert(db, "critical", "parser", f"Parser self-repair failed: {src.domain}",
                         (error or "no candidate passed the regression checks")[:500] +
                         " The source stays paused; the adapter needs a manual fix.",
                         dedup_key=f"heal_failed:{heal.id}", link=f"/sources/{src.id}")
    return {"status": status, "error": error}


def _conclude(heal_id, candidates: list, chosen: dict | None) -> dict:
    if chosen is None:
        return _finish(heal_id, "failed", candidates=candidates)
    with session_scope() as db:
        heal = db.get(AdapterHeal, heal_id)
        src = db.get(Source, heal.source_id)
        failed = db.get(SourceAdapter, heal.failed_adapter_id)
        version = (db.scalar(select(func.max(SourceAdapter.version)).where(SourceAdapter.source_id == src.id)) or 0) + 1
        rep = {**chosen["report"], "regression": chosen["regression"]}
        a = SourceAdapter(source_id=src.id, version=version, kind=failed.kind,
                          config=validate_config(chosen["config"]).model_dump(exclude_none=True),
                          status="validated", origin="ai_suggested" if chosen["origin"] == "ai" else "auto_heal",
                          validation_report=rep, structure_signature=chosen["report"].get("structure_signature"),
                          created_by="self-healing",
                          notes=f"Self-healing revision of v{failed.version} ({chosen['origin']}): {(heal.reason or '')[:300]}")
        db.add(a)
        db.flush()
        t = db.scalar(select(AdapterTest).where(AdapterTest.heal_id == heal.id, AdapterTest.created_by == chosen["origin"],
                                                AdapterTest.ok.is_(True)).order_by(AdapterTest.created_at.desc()).limit(1))
        if t is not None:  # link the candidate's test run to the version it became
            t.adapter_id = a.id
        heal.new_adapter_id, heal.candidates = a.id, candidates
        if chosen.get("ai_cost"):
            heal.ai_cost = chosen["ai_cost"]
        auto = bool(settings_store.get(db, "adapter_auto_activate")) and chosen["regression"]["auto_eligible"]
        if auto:
            activate(db, src, a, SYSTEM, auto=True)
            a.previous_adapter_id = failed.id
            heal.status = "auto_activated"
            from app.services.jobs import engine

            minutes = int(settings_store.get(db, "adapter_post_activation_check_minutes") or 0)
            engine.enqueue(db, "source.health_check", {"source_id": str(src.id), "post_activation_heal_id": str(heal.id)},
                           idempotency_key=f"post_activation:{heal.id}", priority=60, created_by="self-healing",
                           run_at=utcnow() + timedelta(minutes=minutes))
            notify.alert(db, "warning", "parser", f"Parser auto-repaired: {src.domain} v{failed.version} → v{version}",
                         f"All {len(chosen['regression']['checks'])} checks passed ({chosen['origin']}). "
                         "A follow-up health check will confirm it or roll it back.",
                         dedup_key=f"heal_auto:{heal.id}", link=f"/sources/{src.id}")
        else:
            heal.status = "awaiting_review"
            why = "auto-activation is off" if not settings_store.get(db, "adapter_auto_activate") else \
                "the adapter has no fixture tests to confirm it" if not chosen["regression"]["auto_eligible"] else ""
            notify.alert(db, "warning", "parser", f"Parser repair ready for review: {src.domain} v{version}",
                         f"Candidate ({chosen['origin']}) passed the regression checks; {why}. "
                         "Review and activate it on the source page.",
                         dedup_key=f"heal_review:{heal.id}", link=f"/sources/{src.id}")
        audit.record(db, SYSTEM, "adapter.heal_candidate", "source_adapter", a.id,
                     {"heal_id": str(heal.id), "origin": chosen["origin"], "auto_activated": auto})
        return {"status": heal.status, "new_adapter_id": str(a.id), "version": version, "origin": chosen["origin"]}


# ---------------------------------------------------------------- periodic

def health_tick(db: Session) -> int:
    """Queue a drift check per active source every `adapter_health_check_hours`."""
    from app.services.jobs import engine

    hours = int(settings_store.get(db, "adapter_health_check_hours") or 0)
    if hours <= 0:
        return 0
    slot = int(utcnow().timestamp() // (hours * 3600))
    n = 0
    for sid in db.scalars(select(Source.id).where(Source.status == "active", Source.active_adapter_id.isnot(None),
                                                  Source.collection_allowed.is_(True))).all():
        _, created = engine.enqueue(db, "source.health_check", {"source_id": str(sid)},
                                    idempotency_key=f"health:{sid}:{slot}", priority=160, created_by="monitor")
        n += int(created)
    return n


def purge_samples(db: Session) -> int:
    rows = db.scalars(select(AdapterHeal).where(AdapterHeal.samples.isnot(None),
                                                AdapterHeal.samples_expire_at <= utcnow())).all()
    for h in rows:
        h.samples = None
    return len(rows)
