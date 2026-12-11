"""Novel import, chapter list synchronisation, chapter fetching, revisioning and anomaly detection."""
import gzip
import hashlib
import re
import statistics
import uuid
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, FetchBlocked, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.models import (
    Novel,
    ParserReport,
    Source,
    SourceAdapter,
    SourceChapter,
    SourceHealthCheck,
    SourceRevision,
)
from app.models.base import utcnow
from app.services import notify, settings_store
from app.services.sources import conditional, policy
from app.services.sources.config_schema import AdapterConfig, validate_config
from app.services.sources.extract import (
    chapter_number,
    checksum,
    extract_chapter_links,
    extract_chapter_page,
    extract_novel,
    next_page_url,
    parse_html,
    select_value,
)
from app.services.sources.fetcher import SafeFetcher, host_allowed
from app.services.sources.revisions import create_revision, emit_chapter_event

log = get_logger(__name__)


class StructureChanged(FactoryError):
    code = "structure_changed"
    retryable = False


# ---------------------------------------------------------------- lookup helpers

def source_for_url(db: Session, url: str) -> Source:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        raise ValidationFailed("URL has no host")
    for s in db.scalars(select(Source)).all():
        if host_allowed(host, s.domain, list(s.extra_domains or [])):
            return s
    raise NotFound(f"No registered source for host {host}. Add the website in Sources first.", code="unknown_source")


def active_adapter(db: Session, source: Source) -> tuple[SourceAdapter, AdapterConfig]:
    if not source.active_adapter_id:
        raise ValidationFailed(f"Source {source.name} has no active adapter", code="no_adapter")
    ad = db.get(SourceAdapter, source.active_adapter_id)
    if ad is None or ad.status not in ("active", "validated"):
        raise ValidationFailed(f"Adapter for {source.name} is not active (status {ad.status if ad else 'missing'})",
                               code="adapter_inactive")
    return ad, validate_config(ad.config)


def ensure_collectable(source: Source) -> None:
    """Metadata/TOC gate (kept for callers from Phase 2). Text uses policy.ensure_text_allowed."""
    policy.ensure_metadata_allowed(source)


def report(db: Session, severity: str, kind: str, message: str, *, source_id=None, novel_id=None, chapter_id=None,
           adapter_id=None, url=None, **details) -> ParserReport:
    r = ParserReport(created_at=utcnow(), severity=severity, kind=kind, message=message[:4000], source_id=source_id,
                     novel_id=novel_id, chapter_id=chapter_id, adapter_id=adapter_id, url=url, details=details)
    db.add(r)
    return r


def health(db: Session, source_id, ok: bool, kind: str, *, url=None, status=None, latency=None, error=None, **details):
    db.add(SourceHealthCheck(source_id=source_id, checked_at=utcnow(), ok=ok, kind=kind, url=url, http_status=status,
                             latency_ms=latency, error=error, details=details))


def mark_source_result(db: Session, source: Source, ok: bool, error: str | None = None) -> None:
    if ok:
        source.consecutive_failures = 0
        source.last_success_at = utcnow()
    else:
        source.consecutive_failures += 1
        source.last_failure_at = utcnow()
        if source.consecutive_failures in (3, 10):
            notify.alert(db, "critical" if source.consecutive_failures >= 10 else "warning", "parser",
                         f"Source {source.domain}: {source.consecutive_failures} consecutive failures",
                         error or "", dedup_key=f"source_fail:{source.id}:{source.consecutive_failures}",
                         link=f"/sources/{source.id}")


def break_adapter(db: Session, source: Source, adapter: SourceAdapter, message: str, url: str | None) -> None:
    """Selector drift: pause the adapter and the source, alert, and open a self-healing attempt (once)."""
    first = adapter.status != "broken"
    adapter.status = "broken"
    source.status = "broken"
    report(db, "critical", "structure_changed", message, source_id=source.id, adapter_id=adapter.id, url=url)
    notify.alert(db, "critical", "parser", f"Parser stopped: structure changed on {source.domain}", message,
                 dedup_key=f"structure:{source.id}", link=f"/sources/{source.id}")
    if first:
        from app.services.sources import healing

        healing.on_drift(db, source, adapter, message, url)


# ---------------------------------------------------------------- core parsing (no DB)

def toc_url(cfg: AdapterConfig, novel_url: str, external_id: str | None) -> str:
    t = cfg.chapter_list.url_template
    if not t:
        return novel_url
    p = urlsplit(novel_url)
    return (t.replace("{novel_url}", novel_url).replace("{external_id}", external_id or "")
            .replace("{origin}", f"{p.scheme}://{p.netloc}"))


def read_novel_page(fetcher: SafeFetcher, cfg: AdapterConfig, novel_url: str,
                    stats: dict | None = None, known_links: list[dict] | None = None,
                    discover_limit: int = 200) -> tuple[dict, list[dict], list[str]]:
    """Return (metadata, chapter links in reading order, list of TOC page urls). Raises StructureChanged.

    `stats` (optional) receives fetch results and pagination diagnostics (cycle, truncated)."""
    stats = stats if stats is not None else {}
    stats.setdefault("results", [])
    res = fetcher.get(novel_url)
    stats["results"].append(res)
    root = parse_html(res.text)
    meta = extract_novel(root, cfg, res.final_url)
    if not meta.get("title_zh"):
        raise StructureChanged(f"Novel title selector matched nothing at {novel_url}")
    if cfg.chapter_list.mode == "next_link":
        first = select_value(root, cfg.chapter_list.first_chapter.model_copy(
            update={"attr": cfg.chapter_list.first_chapter.attr or "href", "all": False}))
        if not first:
            raise StructureChanged(f"First-chapter link selector matched nothing at {novel_url}")
        links = walk_next_links(fetcher, cfg, urljoin(res.final_url, first), known_links or [], discover_limit,
                                stats)
        return meta, links, [res.final_url]
    url = toc_url(cfg, res.final_url, meta.get("external_id"))
    links: list[dict] = []
    pages: list[str] = []
    seen_pages: set[str] = set()
    max_pages = cfg.chapter_list.next_page.max_pages if cfg.chapter_list.next_page else 1
    page_root = root if url == res.final_url else None
    while url and url not in seen_pages and len(pages) < max_pages:
        seen_pages.add(url)
        if page_root is None:
            r = fetcher.get(url)
            stats["results"].append(r)
            page_root = parse_html(r.text)
        found = extract_chapter_links(page_root, cfg, url)
        if not found and not pages:
            raise StructureChanged(f"Chapter list selector matched nothing at {url}")
        links.extend(found)
        pages.append(url)
        url = next_page_url(page_root, cfg.chapter_list.next_page, url) if cfg.chapter_list.next_page else None
        page_root = None
    if url and url in seen_pages:
        stats["toc_cycle"] = url
    elif url and len(pages) >= max_pages:
        stats["toc_truncated"] = True
    if cfg.chapter_list.reverse:
        links.reverse()
    return meta, links, pages


def walk_next_links(fetcher: SafeFetcher, cfg: AdapterConfig, first_url: str, known: list[dict], limit: int,
                    stats: dict) -> list[dict]:
    """next_link mode: chapters already known, then new ones found by following "next chapter" links.

    The walk starts at the last known readable chapter (or chapter 1), passes through chapters it already
    knows, and appends new ones. Locked pages (login/paywall marker) are recorded as locked and never read;
    only their navigation link is used to continue. Stops at `limit` new chapters, a loop or a dead end."""
    links = [dict(k) for k in known]
    pos = {k["url"]: i for i, k in enumerate(links)}
    readable = [k for k in links if not k.get("locked")]
    start = readable[-1]["url"] if readable else first_url
    if not links:
        links.append({"url": first_url, "title": None, "volume": None, "locked": False})
        pos[first_url] = 0
    current, visited = start, set()
    new = 0 if known else 1  # the first chapter counts towards the limit
    while current:
        if current in visited:
            stats["chapter_cycle"] = current
            break
        visited.add(current)
        here = pos[current]
        try:
            data = read_chapter(fetcher, cfg, current)
            if not links[here].get("title"):
                links[here]["title"] = data["title"]
            nxt = data.get("next_chapter_url")
        except FetchBlocked as e:
            if e.code != "blocked_marker":
                raise
            links[here]["locked"] = True
            page = (e.details or {}).get("html")
            nxt = None
            if page and cfg.chapter.next_chapter:
                proot = parse_html(page)
                if not links[here].get("title") and cfg.chapter.title:
                    links[here]["title"] = select_value(proot, cfg.chapter.title)
                nxt = next_page_url(proot, cfg.chapter.next_chapter, (e.details or {}).get("final_url") or current)
        if not nxt:
            break
        if nxt in pos:
            if pos[nxt] == here + 1:  # the known next chapter: keep walking
                current = nxt
                continue
            stats["chapter_cycle"] = nxt
            break
        if new >= limit:
            stats["discovery_truncated"] = True
            break
        links.append({"url": nxt, "title": None, "volume": None, "locked": False})
        pos[nxt] = len(links) - 1
        new += 1
        current = nxt
    for link in links:
        link["title"] = link["title"] or ""
    return links


def read_chapter(fetcher: SafeFetcher, cfg: AdapterConfig, url: str) -> dict:
    rules = cfg.chapter
    paragraphs: list[str] = []
    urls, raws, title = [], [], None
    current: str | None = url
    max_pages = rules.next_page.max_pages if rules.next_page else 1
    incomplete_marker_hit = False
    results = []
    visited: set[str] = set()
    while current and current not in visited and len(urls) < max_pages:
        visited.add(current)
        res = fetcher.get(current)
        results.append(res)
        root = parse_html(res.text)
        page = extract_chapter_page(root, rules)
        if not page["found"]:
            raise StructureChanged(f"Chapter content selector matched nothing at {current}")
        title = title or page["title"]
        urls.append(res.final_url)
        raws.append(res.content_bytes)
        next_chapter = next_page_url(root, rules.next_chapter, res.final_url) if rules.next_chapter else None
        nxt = next_page_url(root, rules.next_page, res.final_url) if rules.next_page else None
        if nxt and rules.same_chapter_regex:
            import re
            if not re.search(rules.same_chapter_regex, nxt):
                nxt = None
        page_paras = page["paragraphs"]
        if rules.incomplete_markers:
            kept = []
            for p in page_paras:
                if any(m in p for m in rules.incomplete_markers):
                    if not nxt:
                        incomplete_marker_hit = True
                    continue
                kept.append(p)
            page_paras = kept
        paragraphs.extend(page_paras)
        current = nxt
    cycle = bool(current and (current in visited or current in urls))
    return {"title": title, "paragraphs": paragraphs, "urls": urls, "raw": raws, "next_chapter_url": next_chapter,
            "incomplete_marker": incomplete_marker_hit, "results": results,
            "pagination_limit": bool(current) and not cycle, "pagination_cycle": cycle}


# ---------------------------------------------------------------- DB operations

def add_novel(db: Session, url: str, added_by: str | None, monitoring: bool = True) -> tuple[Novel, bool]:
    source = source_for_url(db, url)
    policy.ensure_metadata_allowed(source, url)
    active_adapter(db, source)
    existing = db.scalar(select(Novel).where(Novel.source_id == source.id, Novel.source_url == url))
    if existing:
        return existing, False
    n = Novel(id=uuid.uuid4(), source_id=source.id, source_url=url, added_by=added_by, monitoring_enabled=monitoring,
              import_status="pending")
    db.add(n)
    db.flush()
    return n, True


def _apply_metadata(db: Session, novel: Novel, meta: dict) -> dict:
    fields = ["title_zh", "author_zh", "description_zh", "genres_zh", "tags_zh", "cover_url", "publication_status",
              "external_id", "aliases_zh"]
    changes = {}
    for f in fields:
        new = meta.get(f)
        if new in (None, [], "") and f != "publication_status":
            continue
        if f == "publication_status" and new == "unknown" and novel.publication_status != "unknown":
            continue
        old = getattr(novel, f)
        if old != new:
            changes[f] = [old, new]
            setattr(novel, f, new)
    if changes:
        novel.metadata_revision += 1
        if novel.metadata_revision > 1:
            hist = list(novel.metadata_history or [])
            hist.append({"revision": novel.metadata_revision, "at": utcnow().isoformat(), "changes": changes})
            novel.metadata_history = hist[-50:]
    return changes


def sync_novel(db: Session, novel_id, fetcher: SafeFetcher | None = None, discover_limit: int | None = None) -> dict:
    """Fetch metadata + chapter list, reconcile chapters. Does NOT fetch chapter bodies."""
    novel = db.get(Novel, novel_id)
    if novel is None:
        raise NotFound("Novel not found")
    source = db.get(Source, novel.source_id)
    policy.ensure_metadata_allowed(source, novel.source_url)
    adapter, cfg = active_adapter(db, source)
    own = fetcher is None
    fetcher = fetcher or SafeFetcher.for_source(source, cfg.model_dump())
    stats: dict = {}
    known_pages = list((novel.provenance or {}).get("toc_pages") or [])
    next_link = cfg.chapter_list.mode == "next_link"
    known_links: list[dict] = []
    if next_link:  # discovery reads chapter pages, so it needs the text permission too
        policy.ensure_text_allowed(db, source, novel, novel.source_url)
        known_links = [{"url": c.source_url, "title": c.title_zh, "volume": c.volume_title_zh,
                        "locked": c.is_paid_or_locked}
                       for c in db.scalars(select(SourceChapter).where(
                           SourceChapter.novel_id == novel.id, SourceChapter.status != "removed_at_source")
                           .order_by(SourceChapter.sequence)).all()]
    limit = discover_limit or int(settings_store.get(db, "next_link_discovery_limit") or 200)
    try:
        if not next_link and cfg.conditional_requests and known_pages and novel.chapter_count and \
                conditional.all_not_modified(db, fetcher, source.id, adapter.version,
                                             [novel.source_url, *[p for p in known_pages if p != novel.source_url]]):
            mark_source_result(db, source, True)
            policy.mark_healthy(source)
            health(db, source.id, True, "fetch", url=novel.source_url, not_modified=True)
            novel.last_checked_at, novel.check_failures = utcnow(), 0
            return {"novel_id": str(novel.id), "not_modified": True, "chapters_listed": novel.chapter_count,
                    "new_chapters": 0, "updated_chapters": 0, "removed_chapters": 0, "toc_pages": len(known_pages),
                    "metadata_changes": [], "numbering": {"gaps": [], "duplicates": [], "out_of_order": []}}
        meta, links, pages = read_novel_page(fetcher, cfg, novel.source_url, stats, known_links, limit)
    except StructureChanged as e:
        break_adapter(db, source, adapter, str(e), novel.source_url)
        health(db, source.id, False, "structure", url=novel.source_url, error=str(e),
               failure_class="schema_drift")
        raise
    except FactoryError as e:
        health(db, source.id, False, "fetch", url=novel.source_url, error=str(e),
               failure_class=policy.classify_failure(e))
        mark_source_result(db, source, False, str(e))
        policy.handle_fetch_error(db, source, e, novel.source_url)
        raise
    finally:
        if own:
            fetcher.close()
    health(db, source.id, True, "fetch", url=novel.source_url, toc_pages=len(pages), chapters=len(links))
    mark_source_result(db, source, True)
    policy.mark_healthy(source)
    conditional.remember(db, source.id, adapter.version, stats.get("results", []))
    prov = dict(novel.provenance or {})
    if not prov:
        prov = {"kind": "source", "source_id": str(source.id), "source_url": novel.source_url,
                "first_synced_at": utcnow().isoformat()}
    prov.update(toc_pages=pages, adapter_version=adapter.version, jsonld_fields=meta.get("jsonld_fields") or [])
    novel.provenance = prov
    if stats.get("toc_cycle"):
        report(db, "warning", "toc_pagination_cycle", f"TOC pagination loops back to {stats['toc_cycle']}; stopped",
               source_id=source.id, novel_id=novel.id, url=stats["toc_cycle"])
    if stats.get("toc_truncated"):
        report(db, "warning", "toc_truncated", f"TOC has more than {len(pages)} pages (max_pages); list may be "
               "incomplete", source_id=source.id, novel_id=novel.id, url=novel.source_url)
    if stats.get("chapter_cycle"):
        report(db, "warning", "next_link_cycle", f"'Next chapter' links loop back to {stats['chapter_cycle']}",
               source_id=source.id, novel_id=novel.id, url=stats["chapter_cycle"])
    if stats.get("discovery_truncated"):
        report(db, "info", "discovery_limit", f"Stopped after {limit} new chapters; the next sync continues",
               source_id=source.id, novel_id=novel.id, url=novel.source_url)
    declared = meta.get("declared_chapter_count")
    if declared is not None and declared != len({x["url"] for x in links}):
        report(db, "warning", "toc_count_mismatch", f"Site declares {declared} chapters, TOC lists "
               f"{len({x['url'] for x in links})}", source_id=source.id, novel_id=novel.id, url=novel.source_url,
               declared=declared)
    meta_changes = _apply_metadata(db, novel, meta)

    # dedupe links by URL
    seen: dict[str, int] = {}
    unique = []
    for link in links:
        if link["url"] in seen:
            report(db, "warning", "duplicate_link", f"Chapter link listed twice: {link['title']}",
                   source_id=source.id, novel_id=novel.id, url=link["url"])
            continue
        seen[link["url"]] = len(unique)
        unique.append(link)

    existing = {c.source_url: c for c in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == novel.id))}
    had_chapters = bool(existing)
    new_ids, updated = [], 0
    reordered: list = []
    for i, link in enumerate(unique, start=1):
        num = link.get("number") or chapter_number(link["title"])
        ch = existing.get(link["url"])
        if ch is None:
            ch = SourceChapter(id=uuid.uuid4(), novel_id=novel.id, sequence=i, chapter_number=num,
                               source_url=link["url"], title_zh=link["title"], volume_title_zh=link["volume"],
                               status="pending", is_paid_or_locked=link["locked"], order_key=f"{i:08d}")
            if link["locked"]:
                ch.status = "missing"
                ch.anomalies = ["locked_at_source"]
            db.add(ch)
            new_ids.append(ch.id)
        else:
            if not link["title"] and ch.title_zh:
                link["title"] = ch.title_zh
                num = link.get("number") or chapter_number(link["title"])
            if (ch.sequence, ch.title_zh, ch.volume_title_zh) != (i, link["title"], link["volume"]):
                if ch.sequence != i and ch.current_revision > 0:
                    report(db, "warning", "chapter_reordered",
                           f"'{link['title']}' moved from position {ch.sequence} to {i}; review spoiler boundaries",
                           source_id=source.id, novel_id=novel.id, chapter_id=ch.id, url=ch.source_url)
                    reordered.append((ch, ch.sequence, i))
                ch.sequence, ch.title_zh, ch.volume_title_zh, ch.chapter_number = i, link["title"], link["volume"], num
                ch.order_key = f"{i:08d}"
                updated += 1
            was_locked = ch.is_paid_or_locked
            ch.is_paid_or_locked = link["locked"]
            if was_locked and not link["locked"] and ch.status == "missing":
                ch.status = "pending"
                ch.anomalies = [a for a in (ch.anomalies or []) if a != "locked_at_source"]
            if ch.status == "removed_at_source":
                ch.status = "pending" if ch.current_revision == 0 else "fetched"
    removed = []
    for url, ch in existing.items():
        if url not in seen and ch.status != "removed_at_source":
            ch.status = "removed_at_source"
            removed.append(ch.title_zh)
    if removed:
        report(db, "warning", "chapters_removed", f"{len(removed)} chapter(s) no longer listed at source",
               source_id=source.id, novel_id=novel.id, titles=removed[:50])
    db.flush()
    if reordered:  # Story Intelligence must re-check spoiler boundaries for moved chapters
        from app.services.sources.revisions import emit_reorder_event

        for ch, old_seq, new_seq in reordered:
            emit_reorder_event(db, ch, old_seq, new_seq)
    numbering = check_numbering(db, novel.id)
    novel.chapter_count = len(unique)
    novel.last_checked_at = utcnow()
    novel.check_failures = 0
    if novel.import_status in ("pending", "importing", "error"):
        novel.import_status = "importing"
    if had_chapters and new_ids:
        notify.alert(db, "info", "parser", f"{len(new_ids)} new chapter(s): {novel.title_zh}",
                     f"Detected by monitoring at {source.domain}", link=f"/novels/{novel.id}")
    return {"novel_id": str(novel.id), "chapters_listed": len(unique), "new_chapters": len(new_ids),
            "updated_chapters": updated, "removed_chapters": len(removed), "toc_pages": len(pages),
            "metadata_changes": list(meta_changes.keys()), "numbering": numbering}


def check_numbering(db: Session, novel_id) -> dict:
    chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == novel_id,
                                                 SourceChapter.status != "removed_at_source")
                     .order_by(SourceChapter.sequence)).all()
    nums = [c.chapter_number for c in chs if c.chapter_number is not None]
    out = {"gaps": [], "duplicates": [], "out_of_order": []}
    if nums:
        seen = set()
        for n in nums:
            if n in seen:
                out["duplicates"].append(n)
            seen.add(n)
        lo, hi = min(nums), max(nums)
        out["gaps"] = [n for n in range(lo, hi + 1) if n not in seen][:200]
        out["out_of_order"] = [b for a, b in zip(nums, nums[1:], strict=False) if b < a][:50]
    novel = db.get(Novel, novel_id)
    if out["gaps"]:
        report(db, "warning", "missing_chapters", f"Chapter numbers missing at source: {out['gaps'][:20]}",
               source_id=novel.source_id, novel_id=novel_id, gaps=out["gaps"])
    if out["duplicates"]:
        report(db, "warning", "duplicate_chapter_numbers", f"Chapter numbers listed twice: {out['duplicates'][:20]}",
               source_id=novel.source_id, novel_id=novel_id, duplicates=out["duplicates"])
    return out


def chapters_to_fetch(db: Session, novel_id, recheck: bool = False) -> list:
    q = select(SourceChapter.id).where(SourceChapter.novel_id == novel_id, SourceChapter.is_paid_or_locked.is_(False))
    if recheck:
        q = q.where(SourceChapter.status.in_(("pending", "error", "fetched", "incomplete")))
    else:
        q = q.where(SourceChapter.status.in_(("pending", "error")))
    return [r[0] for r in db.execute(q.order_by(SourceChapter.sequence)).all()]


def fetch_chapter(db: Session, chapter_id, fetcher: SafeFetcher | None = None) -> dict:
    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise NotFound("Chapter not found")
    novel = db.get(Novel, ch.novel_id)
    source = db.get(Source, novel.source_id)
    policy.ensure_text_allowed(db, source, novel, ch.source_url)
    adapter, cfg = active_adapter(db, source)
    if ch.is_paid_or_locked:
        return {"status": "skipped_locked"}
    own = fetcher is None
    fetcher = fetcher or SafeFetcher.for_source(source, cfg.model_dump())
    ch.fetch_attempts += 1
    prev_urls: list[str] = []
    if cfg.conditional_requests and ch.current_revision > 0 and ch.status == "fetched":
        from app.services.sources.revisions import previous_revision

        prev = previous_revision(db, ch)
        prev_urls = list(prev.source_urls or []) if prev else []
    try:
        if prev_urls and conditional.all_not_modified(db, fetcher, source.id, adapter.version, prev_urls):
            mark_source_result(db, source, True)
            policy.mark_healthy(source)
            ch.fetched_at, ch.last_error = utcnow(), None
            return {"chapter_id": str(ch.id), "status": "not_modified", "pages": len(prev_urls)}
        data = read_chapter(fetcher, cfg, ch.source_url)
    except StructureChanged as e:
        break_adapter(db, source, adapter, str(e), ch.source_url)
        ch.status, ch.last_error = "error", str(e)
        raise
    except FetchBlocked as e:
        ch.status, ch.last_error = "error", str(e)
        policy.handle_fetch_error(db, source, e, ch.source_url)
        if e.code == "blocked_marker":
            ch.is_paid_or_locked = True
            ch.status = "missing"
            ch.anomalies = sorted(set((ch.anomalies or []) + ["access_restricted"]))
        report(db, "warning", "access_restricted", str(e), source_id=source.id, novel_id=novel.id,
               chapter_id=ch.id, url=ch.source_url)
        raise
    except FactoryError as e:
        ch.status, ch.last_error = "error", str(e)
        health(db, source.id, False, "fetch", url=ch.source_url, error=str(e),
               failure_class=policy.classify_failure(e))
        mark_source_result(db, source, False, str(e))
        policy.handle_fetch_error(db, source, e, ch.source_url)
        raise
    finally:
        if own:
            fetcher.close()
    mark_source_result(db, source, True)
    policy.mark_healthy(source)
    conditional.remember(db, source.id, adapter.version, data.get("results", []))
    if data["title"] and not ch.title_zh:
        ch.title_zh, ch.chapter_number = data["title"], chapter_number(data["title"])
    paras = data["paragraphs"]
    text = "\n".join(paras)
    digest = checksum(paras)
    anomalies = [a for a in (ch.anomalies or []) if a in ("locked_at_source",)]
    if not paras:
        anomalies.append("empty")
    if data["incomplete_marker"]:
        anomalies.append("continuation_missing")
    min_chars = int(settings_store.get(db, "min_chapter_chars") or 0)
    if paras and len(text) < min_chars:
        anomalies.append("too_short")
    anomalies.extend(content_anomalies(paras, data["title"], cfg))
    if data.get("pagination_limit"):
        anomalies.append("pagination_limit")
    if data.get("pagination_cycle"):
        report(db, "warning", "chapter_pagination_cycle", f"'{ch.title_zh}': continuation pages loop; stopped",
               source_id=source.id, novel_id=novel.id, chapter_id=ch.id, url=ch.source_url)
    dup = db.scalar(select(SourceChapter.title_zh).where(SourceChapter.novel_id == novel.id,
                                                         SourceChapter.checksum == digest,
                                                         SourceChapter.id != ch.id).limit(1))
    if dup and paras:
        anomalies.append("duplicate_content")
        report(db, "warning", "duplicate_content", f"'{ch.title_zh}' has identical text to '{dup}'",
               source_id=source.id, novel_id=novel.id, chapter_id=ch.id, url=ch.source_url)

    result = {"chapter_id": str(ch.id), "chars": len(text), "pages": len(data["urls"])}
    new_rev = None
    if ch.current_revision > 0 and ch.checksum == digest:
        ch.fetched_at = utcnow()
        result["status"] = "unchanged"
    else:
        reason = "initial" if ch.current_revision == 0 else "source_modified"
        diff = None
        if reason == "source_modified":
            prev = db.scalar(select(SourceRevision).where(SourceRevision.chapter_id == ch.id,
                                                          SourceRevision.revision == ch.current_revision))
            diff = paragraph_diff(prev.paragraphs if prev else [], paras)
            report(db, "info", "chapter_modified",
                   f"Source text of '{ch.title_zh}' changed (revision {ch.current_revision + 1})",
                   source_id=source.id, novel_id=novel.id, chapter_id=ch.id, url=ch.source_url, diff=diff)
        raw_joined = b"\n<!-- page break -->\n".join(data["raw"])
        new_rev = create_revision(
            db, ch, paragraphs=paras, title=data["title"] or ch.title_zh, reason=reason, source_urls=data["urls"],
            evidence={"source_id": str(source.id), "permission_evidence": source.permission_evidence,
                      "adapter_version": adapter.version, "retrieved_at": utcnow().isoformat()},
            raw_sha256=hashlib.sha256(raw_joined).hexdigest(),
            raw_html_gz=gzip.compress(raw_joined) if source.store_raw_html else None, adapter=adapter,
            diff_summary=diff)
        ch.page_count = len(data["urls"])
        ch.fetched_at = utcnow()
        result["status"] = "new_revision" if reason == "source_modified" else "fetched"
        result["revision"] = ch.current_revision
    ch.status = "incomplete" if any(a in anomalies for a in INCOMPLETE_ANOMALIES) else "fetched"
    ch.anomalies = sorted(set(anomalies))
    ch.last_error = None
    if new_rev is not None:
        db.flush()
        emit_chapter_event(db, ch, new_rev)
    else:
        from app.services.sources.revisions import validation_state

        ch.validation_state = validation_state(ch)
    db.flush()
    return result


INCOMPLETE_ANOMALIES = ("empty", "too_short", "continuation_missing", "pagination_limit", "error_page")
DEFAULT_ERROR_MARKERS = ["页面不存在", "章节不存在", "404 Not Found", "Page Not Found", "访问出错", "服务器错误"]
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def content_anomalies(paras: list[str], title: str | None, cfg: AdapterConfig) -> list[str]:
    """Deterministic checks on extracted text; nothing is repaired or invented, only flagged for review."""
    out = []
    text = "\n".join(paras)
    markers = DEFAULT_ERROR_MARKERS + list(cfg.chapter.error_markers or [])
    head = (title or "") + "\n" + text[:400]
    if any(m in head for m in markers) and len(text) < 2000:
        out.append("error_page")
    letters = [c for c in text if not c.isspace() and c.isalnum()]
    if len(letters) >= 50 and cfg.chapter.min_cjk_ratio > 0:
        ratio = len(_CJK.findall(text)) / len(letters)
        if ratio < cfg.chapter.min_cjk_ratio:
            out.append("unexpected_language")
    long_paras = [p for p in paras if len(p) >= 10]
    if long_paras:
        counts: dict[str, int] = {}
        for p in long_paras:
            counts[p] = counts.get(p, 0) + 1
        repeated = sum(c for c in counts.values() if c > 1)
        if max(counts.values()) >= 3 or repeated / len(long_paras) > 0.3:
            out.append("repeated_text")
    return out


def paragraph_diff(old: list[str], new: list[str]) -> dict:
    import difflib

    sm = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    ops = [{"op": tag, "old": [i1, i2], "new": [j1, j2]} for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
    return {"old_paragraphs": len(old), "new_paragraphs": len(new),
            "char_delta": sum(map(len, new)) - sum(map(len, old)), "changes": ops[:50], "ratio": round(sm.ratio(), 4)}


def finalize_import(db: Session, novel_id) -> dict:
    """Length outlier detection across the novel and final import status."""
    novel = db.get(Novel, novel_id)
    chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == novel_id)).all()
    fetched = [c for c in chs if c.status in ("fetched", "incomplete") and c.char_count > 0]
    ratio = float(settings_store.get(db, "incomplete_chapter_ratio") or 0)
    outliers = []
    if len(fetched) >= 5 and ratio > 0:
        med = statistics.median(c.char_count for c in fetched)
        for c in fetched:
            if c.char_count < med * ratio and "abnormally_short" not in (c.anomalies or []):
                c.anomalies = sorted(set((c.anomalies or []) + ["abnormally_short"]))
                c.status = "incomplete"
                outliers.append(c.title_zh)
    if outliers:
        from app.services import story_intake

        story_intake.reevaluate_novel(db, novel_id)
        report(db, "warning", "incomplete_chapters", f"{len(outliers)} chapter(s) much shorter than median",
               source_id=novel.source_id, novel_id=novel_id, titles=outliers)
    counts: dict[str, int] = {}
    for c in chs:
        counts[c.status] = counts.get(c.status, 0) + 1
    pending = counts.get("pending", 0) + counts.get("error", 0)
    was = novel.import_status
    novel.import_status = "ready" if pending == 0 else "importing"
    if novel.import_status == "ready" and was != "ready":
        from app.services import outbox, rights

        source = db.get(Source, novel.source_id) if novel.source_id else None
        outbox.emit(db, "novel.imported", "novel", novel.id, {
            "novel_id": str(novel.id), "title_zh": novel.title_zh, "author_zh": novel.author_zh,
            "chapter_count": novel.chapter_count, "status_counts": counts,
            "metadata_revision": novel.metadata_revision,
            "provenance": {"source_id": str(source.id) if source else None,
                           "source_kind": source.source_kind if source else "file", "source_url": novel.source_url},
            "rights_state": {loc: rights.check(db, novel.id, locale=loc).allowed for loc in rights.LOCALES}})
    return {"status_counts": counts, "short_outliers": outliers}


def schedule_next_check(db: Session, novel: Novel, failed: bool = False) -> None:
    import random

    source = db.get(Source, novel.source_id) if novel.source_id else None
    interval = source.monitor_interval_minutes if source else 360
    jitter = source.monitor_jitter_minutes if source else 30
    if novel.publication_status == "completed":  # completed novels: weekly by default (setting), 0 = off
        interval = max(int(settings_store.get(db, "completed_novel_check_days") or 0), 1) * 24 * 60
    if failed:
        novel.check_failures += 1
        interval = min(interval * (2 ** min(novel.check_failures, 5)), 7 * 24 * 60)
    novel.next_check_at = utcnow() + timedelta(minutes=interval + random.uniform(0, jitter))
