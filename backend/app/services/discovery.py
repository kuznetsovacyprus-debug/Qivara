"""Milestone D: Discovery Engine, Drama Intelligence, translation observations, scoring, CSV.

Everything here is metadata. Collection reads only listing pages that an approved source's adapter declares
under `discovery.lists`, through the same SafeFetcher (allowlist, robots.txt, rate limits, no bypass) and the
metadata gate. Missing values stay unknown (NULL), never zero. A high score never buys rights or starts paid
work: approval only adds the work to the library for an owner-started import.
"""
import csv
import io
import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.errors import FactoryError, FetchBlocked, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.models import (
    DiscoveryCandidate,
    DiscoveryScore,
    DramaAdaptation,
    Source,
    TranslationObservation,
)
from app.models.base import utcnow
from app.models.discovery import MATCH_STATUSES, PREMIERE_STATUSES, RELATIONSHIPS, REVIEW_STATUSES
from app.services import notify, outbox, rights, settings_store
from app.services.sources import policy
from app.services.sources.config_schema import DiscoveryList, validate_config
from app.services.sources.extract import next_page_url, normalize_ws, parse_html, select_value

log = get_logger(__name__)

DEFAULT_WEIGHTS = {"demand": 30, "adaptation": 25, "translation_gap": 20, "catalog_fit": 15, "feasibility": 10}
_BRACKETS = re.compile(r"[（(【\[《〈]([^）)】\]》〉]*)[）)】\]》〉]")
_PUNCT = re.compile(r"[\s·・•,，.。:：;；!！?？'\"“”‘’、\-—_~～]+")
MAX_EVIDENCE = 60


# ---------------------------------------------------------------- identity and dedup

def split_title(title: str) -> tuple[str, list[str]]:
    """'逐玉（侯夫人与杀猪刀）' -> ('逐玉', ['侯夫人与杀猪刀']): bracketed parts are kept as aliases."""
    t = unicodedata.normalize("NFC", normalize_ws(title or ""))
    aliases = [normalize_ws(a) for a in _BRACKETS.findall(t) if normalize_ws(a)]
    main = normalize_ws(_BRACKETS.sub("", t)) or t
    return main, aliases


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).lower()
    return _PUNCT.sub("", s)


def dedup_key(title: str, author: str | None) -> str:
    return f"{norm(split_title(title)[0])}|{norm(author) or '?'}"[:300]


def find_candidate(db: Session, title: str, author: str | None, source_id=None,
                   publisher_id: str | None = None) -> DiscoveryCandidate | None:
    if source_id and publisher_id:
        c = db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.source_id == source_id,
                                                       DiscoveryCandidate.publisher_id == publisher_id))
        if c:
            return c
    c = db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.dedup_key == dedup_key(title, author)))
    if c or not author:
        return c
    # an earlier observation without an author: same title, author unknown -> same work, upgrade it
    return db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.dedup_key == dedup_key(title, None)))


VOLATILE = ("publication_status", "chapter_count", "popularity", "completeness_evidence")  # latest wins
STABLE = ("author_zh", "source_url", "publisher_id")  # first wins; a different value is a conflict


def upsert_candidate(db: Session, obs: dict, *, origin: str, url: str | None = None,
                     observed_at: datetime | None = None) -> tuple[DiscoveryCandidate, bool]:
    """Merge one observation. Conflicting stable facts are kept in `conflicts`, never silently overwritten."""
    now = observed_at or utcnow()
    title = obs.get("title_zh")
    if not title or not normalize_ws(title):
        raise ValidationFailed("title_zh is required", code="title_required")
    main, aliases = split_title(title)
    aliases = sorted(set(aliases) | set(obs.get("aliases") or []))
    author = normalize_ws(obs.get("author_zh") or "") or None
    c = find_candidate(db, main, author, obs.get("source_id"), obs.get("publisher_id"))
    created = c is None
    if created:
        c = DiscoveryCandidate(dedup_key=dedup_key(main, author), title_zh=main, author_zh=author, aliases=aliases,
                               origin=origin, first_seen_at=now, last_seen_at=now, evidence=[], conflicts=[],
                               genres=[], popularity={}, completeness_evidence={}, review_status="new")
        db.add(c)
    else:
        c.last_seen_at = max(c.last_seen_at, now)
        c.aliases = sorted(set(c.aliases or []) | set(aliases) | ({title} if norm(main) != norm(c.title_zh) else set()))
        if author and not c.author_zh:
            c.author_zh = author
            c.dedup_key = dedup_key(c.title_zh, author)
        elif author and norm(author) != norm(c.author_zh):
            c.conflicts = (c.conflicts or []) + [{"field": "author_zh", "kept": c.author_zh, "observed": author,
                                                   "url": url, "observed_at": now.isoformat()}]
    for f in STABLE[1:]:
        v = obs.get(f)
        if v is None:
            continue
        cur = getattr(c, f)
        if cur is None:
            setattr(c, f, v)
        elif str(cur) != str(v):
            c.conflicts = (c.conflicts or []) + [{"field": f, "kept": cur, "observed": v, "url": url,
                                                   "observed_at": now.isoformat()}]
    if obs.get("source_id") and not c.source_id:
        c.source_id = obs["source_id"]
    if obs.get("publication_status") and obs["publication_status"] != "unknown":
        c.publication_status = obs["publication_status"]
    if obs.get("chapter_count") is not None:
        c.chapter_count = int(obs["chapter_count"])
    if obs.get("genres"):
        c.genres = sorted(set(c.genres or []) | set(obs["genres"]))
    if obs.get("popularity"):
        c.popularity = {**(c.popularity or {}), **{k: v for k, v in obs["popularity"].items() if v is not None}}
    if obs.get("completeness_evidence"):
        c.completeness_evidence = {**(c.completeness_evidence or {}), **obs["completeness_evidence"]}
    if obs.get("estimated_cost"):
        c.estimated_cost = obs["estimated_cost"]
    observed = {k: obs[k] for k in ("title_zh", "author_zh", *VOLATILE, "genres") if obs.get(k) not in (None, {}, [])}
    c.evidence = ((c.evidence or []) + [{"origin": origin, "url": url, "observed_at": now.isoformat(),
                                         "fields": observed}])[-MAX_EVIDENCE:]
    if created:
        db.flush()
        outbox.emit(db, "novel.discovered", "discovery_candidate", c.id,
                    {"candidate_id": str(c.id), "title_zh": c.title_zh, "author_zh": c.author_zh,
                     "source_url": c.source_url, "origin": origin})
    return c, created


# ---------------------------------------------------------------- collection from approved sources

def parse_listing(html: str, lst: DiscoveryList, page_url: str) -> list[dict]:
    root = parse_html(html)
    out = []
    for node in select_value_nodes(root, lst.item)[: lst.max_items]:
        title = select_value(node, lst.title)
        if not title:
            continue
        link = select_value(node, lst.link)
        url = urljoin(page_url, link) if link else None
        obs: dict = {"title_zh": normalize_ws(title), "source_url": url}
        if lst.author:
            a = select_value(node, lst.author)
            obs["author_zh"] = normalize_ws(a) if a else None
        if lst.status:
            raw = select_value(node, lst.status)
            obs["publication_status"] = next((v for p, v in lst.status.map.items() if raw and re.search(p, raw)),
                                             "unknown")
        if lst.chapter_count:
            obs["chapter_count"] = _int(select_value(node, lst.chapter_count))
        if lst.genres:
            g = select_value(node, lst.genres)
            obs["genres"] = [normalize_ws(x) for x in (g if isinstance(g, list) else re.split(r"[/|,，、]", g or ""))
                             if normalize_ws(x)]
        pop = {name: _int(select_value(node, sel)) for name, sel in lst.metrics.items()}
        obs["popularity"] = {k: v for k, v in pop.items() if v is not None}  # missing metric = unknown
        if lst.publisher_id_regex and url:
            m = re.search(lst.publisher_id_regex, url)
            obs["publisher_id"] = (m.group(1) if m.groups() else m.group(0)) if m else None
        out.append(obs)
    return out


def select_value_nodes(root, sel):
    from app.services.sources.extract import _nodes

    return _nodes(root, sel)


def _int(v) -> int | None:
    if v is None:
        return None
    if isinstance(v, list):
        v = v[0] if v else None
        if v is None:
            return None
    s = str(v).replace(",", "").replace("，", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(万|w|W|千|k|K)?", s)
    if not m:
        return None
    n = float(m.group(1))
    mult = {"万": 10000, "w": 10000, "W": 10000, "千": 1000, "k": 1000, "K": 1000}.get(m.group(2) or "", 1)
    return int(n * mult)


def collect(source_id, list_name: str | None = None) -> dict:
    """Run a source's discovery listings. Metadata gate only: no chapter page is ever requested."""
    from app.services.sources.fetcher import SafeFetcher
    from app.services.sources.ingest import active_adapter

    with session_scope() as db:
        src = db.get(Source, source_id)
        if src is None:
            raise NotFound("Source not found")
        policy.ensure_metadata_allowed(src)
        ad, cfg = active_adapter(db, src)
        lists = [lst for lst in (cfg.discovery.lists if cfg.discovery else [])
                 if list_name is None or lst.name == list_name]
        if not lists:
            return {"skipped": "source has no discovery listings"}
        fetcher = SafeFetcher.for_source(src, ad.config)
        sid = src.id
    stats = {"lists": 0, "pages": 0, "items": 0, "created": 0, "updated": 0}
    try:
        for lst in lists:
            url, seen = lst.url, set()
            max_pages = lst.next_page.max_pages if lst.next_page else 1
            while url and url not in seen and len(seen) < max_pages:
                seen.add(url)
                try:
                    res = fetcher.get(url)
                except FactoryError as e:
                    with session_scope() as db:
                        policy.handle_fetch_error(db, db.get(Source, sid), e, url)
                    if isinstance(e, FetchBlocked):
                        raise
                    log.warning("discovery_page_failed", url=url, code=e.code)
                    break
                items = parse_listing(res.text, lst, res.final_url)
                stats["pages"] += 1
                now = utcnow()
                with session_scope() as db:
                    for obs in items:
                        obs["source_id"] = sid
                        _, created = upsert_candidate(db, obs, origin=f"discovery:{lst.name}", url=res.final_url,
                                                      observed_at=now)
                        stats["created" if created else "updated"] += 1
                stats["items"] += len(items)
                url = next_page_url(parse_html(res.text), lst.next_page, res.final_url) if lst.next_page else None
            stats["lists"] += 1
    finally:
        fetcher.close()
    with session_scope() as db:
        rescore_all(db)
    return stats


def discovery_tick(db: Session) -> int:
    """Queue discovery.collect for approved sources with listings, every `discovery_interval_hours`."""
    from app.services.jobs import engine

    hours = int(settings_store.get(db, "discovery_interval_hours") or 0)
    if hours <= 0:
        return 0
    slot = int(utcnow().timestamp() // (hours * 3600))
    n = 0
    for src in db.scalars(select(Source).where(Source.status == "active", Source.metadata_allowed.is_(True),
                                               Source.active_adapter_id.isnot(None))).all():
        from app.models import SourceAdapter

        ad = db.get(SourceAdapter, src.active_adapter_id)
        if not (ad and (ad.config or {}).get("discovery", {}).get("lists")):
            continue
        _, created = engine.enqueue(db, "discovery.collect", {"source_id": str(src.id)},
                                    idempotency_key=f"discovery:{src.id}:{slot}", priority=170, created_by="scheduler")
        n += int(created)
    return n


# ---------------------------------------------------------------- drama intelligence

def drama_key(d: dict) -> str:
    t = d.get("title_zh") or d.get("title_en") or d.get("title_ru") or ""
    return norm(t)[:300]


def find_drama(db: Session, data: dict) -> DramaAdaptation | None:
    """Same drama if any of its titles matches (a moved premiere date or an added translation of the title
    must update the record, not create a second one)."""
    d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.dedup_key == drama_key(data)))
    if d:
        return d
    for f in ("title_zh", "title_en", "title_ru"):
        if data.get(f):
            d = db.scalar(select(DramaAdaptation).where(getattr(DramaAdaptation, f) == data[f]))
            if d:
                return d
    return None


def evaluate_match(d: DramaAdaptation, cand: DiscoveryCandidate | None) -> str:
    """unverified | probable | confirmed | disputed. Never on title alone (spec §9)."""
    ev = d.evidence or []
    if any(e.get("contradicts") for e in ev):
        return "disputed"
    if d.relationship == "original_screenplay":
        return "disputed" if cand else "unverified"
    title_ok = cand is not None and norm(split_title(d.source_novel_title_zh or "")[0]) in \
        {norm(cand.title_zh), *[norm(a) for a in cand.aliases or []]}
    author_ok = cand is not None and bool(d.source_novel_author_zh) and bool(cand.author_zh) and \
        norm(d.source_novel_author_zh) == norm(cand.author_zh)
    if cand is not None and d.source_novel_author_zh and cand.author_zh and not author_ok:
        return "disputed"  # same title, different author: a homonym, not this work
    official = [e for e in ev if e.get("credits_novel") and e.get("credits_author") and (
        (e.get("kind") in ("official_credits", "official_announcement", "publisher") and e.get("url"))
        or (e.get("kind") == "editor_review" and e.get("reviewed_by")))]  # a person checked the credits
    if title_ok and author_ok and official:
        return "confirmed"
    # probable: title AND author agree, and someone claims the adaptation (a dated source or the relationship
    # recorded as an adaptation). An owner's to-check list alone stays unverified.
    claimed = d.relationship == "confirmed_adaptation" or any(e.get("url") for e in ev)
    if title_ok and author_ok and claimed:
        return "probable"
    return "unverified"


def upsert_drama(db: Session, data: dict, by: str) -> tuple[DramaAdaptation, bool]:
    for f, allowed in (("relationship", RELATIONSHIPS), ("premiere_status", PREMIERE_STATUSES)):
        if data.get(f) and data[f] not in allowed:
            raise ValidationFailed(f"{f} must be one of {allowed}", code="invalid_value")
    if not (data.get("title_zh") or data.get("title_en") or data.get("title_ru")):
        raise ValidationFailed("a drama title is required", code="title_required")
    if isinstance(data.get("premiere_date"), str) and data["premiere_date"]:
        data["premiere_date"] = date.fromisoformat(data["premiere_date"])
    d = find_drama(db, data)
    created = d is None
    if created:
        d = DramaAdaptation(dedup_key=drama_key(data), alt_titles=[], evidence=[], alerts_sent=[], history=[])
        db.add(d)
    changes = {}
    for f in ("title_zh", "title_ru", "title_en", "premiere_date", "premiere_status", "official_url", "publisher_url",
              "source_novel_title_zh", "source_novel_author_zh", "relationship", "notes"):
        if f in data and data[f] not in (None, "") and getattr(d, f) != data[f]:
            if not created:
                changes[f] = {"from": str(getattr(d, f)) if getattr(d, f) is not None else None, "to": str(data[f])}
            setattr(d, f, data[f])
    if data.get("alt_titles"):
        d.alt_titles = sorted(set(d.alt_titles or []) | set(data["alt_titles"]))
    if data.get("evidence"):
        d.evidence = (d.evidence or []) + [{**e, "added_by": by, "added_at": utcnow().isoformat()}
                                           for e in data["evidence"]]
    if changes:
        d.history = (d.history or []) + [{"at": utcnow().isoformat(), "by": by, "changes": changes}]
        if "premiere_date" in changes:
            d.alerts_sent = []  # a moved premiere re-arms the reminders
    db.flush()
    link_drama(db, d)
    if created or changes:
        outbox.emit(db, "drama.updated", "drama", d.id, drama_public(d))
    return d, created


def drama_public(d: DramaAdaptation) -> dict:
    """Spoiler-free metadata for Website / Growth Studio: titles, dates, status and relationship only."""
    return {"drama_id": str(d.id), "title_zh": d.title_zh, "title_ru": d.title_ru, "title_en": d.title_en,
            "premiere_date": d.premiere_date.isoformat() if d.premiere_date else None,
            "premiere_status": d.premiere_status, "relationship": d.relationship, "match_status": d.match_status,
            "official_url": d.official_url, "novel_id": str(d.novel_id) if d.novel_id else None,
            "candidate_id": str(d.candidate_id) if d.candidate_id else None}


def link_drama(db: Session, d: DramaAdaptation) -> None:
    """Attach the drama to the candidate whose title AND author match; recompute the match status."""
    cand = db.get(DiscoveryCandidate, d.candidate_id) if d.candidate_id else None
    if cand is None and d.source_novel_title_zh:
        cand = find_candidate(db, split_title(d.source_novel_title_zh)[0], d.source_novel_author_zh)
        if cand is None:  # alias match, still requiring the author
            for c in db.scalars(select(DiscoveryCandidate).where(
                    DiscoveryCandidate.aliases.contains([split_title(d.source_novel_title_zh)[0]]))).all():
                cand = c
                break
    status = evaluate_match(d, cand)
    d.match_status = status
    if cand is not None and status != "disputed":
        d.candidate_id = cand.id
        d.novel_id = d.novel_id or cand.novel_id
    elif status == "disputed":
        d.candidate_id = d.candidate_id if d.relationship != "original_screenplay" else None


def premiere_alerts(db: Session, today: date | None = None) -> int:
    """Alerts N days before a confirmed adaptation's premiere (setting drama_alert_days, default 90/30/7)."""
    today = today or utcnow().date()
    days = sorted({int(x) for x in (settings_store.get(db, "drama_alert_days") or [])}, reverse=True)
    n = 0
    for d in db.scalars(select(DramaAdaptation).where(DramaAdaptation.match_status == "confirmed",
                                                      DramaAdaptation.premiere_date.isnot(None),
                                                      DramaAdaptation.premiere_date >= today)).all():
        left = (d.premiere_date - today).days
        due = [x for x in days if left <= x]
        if not due:
            continue
        threshold = min(due)
        tag = f"{d.premiere_date.isoformat()}:{threshold}"
        if tag in (d.alerts_sent or []):
            continue
        d.alerts_sent = (d.alerts_sent or []) + [tag]
        cand = db.get(DiscoveryCandidate, d.candidate_id) if d.candidate_id else None
        title = d.title_ru or d.title_en or d.title_zh
        notify.alert(db, "info", "drama", f"Premiere in {left} days: {title}",
                     f"{d.premiere_date.isoformat()} · novel {cand.title_zh if cand else d.source_novel_title_zh} "
                     f"({cand.review_status if cand else 'not in discovery'})",
                     dedup_key=f"premiere:{d.id}:{tag}", link="/discovery")
        n += 1
    return n


# ---------------------------------------------------------------- translation observations

def add_observation(db: Session, candidate_id, data: dict, by: str) -> TranslationObservation:
    if data.get("language") not in ("ru", "en"):
        raise ValidationFailed("language must be ru or en", code="invalid_language")
    found = data.get("found", "yes")
    if found not in ("yes", "none"):
        raise ValidationFailed("found must be yes or none", code="invalid_value")
    if found == "yes" and not data.get("url"):
        raise ValidationFailed("url is required for an observed translation", code="url_required")
    comp = data.get("completeness")
    if comp is not None and not 0 <= float(comp) <= 1:
        raise ValidationFailed("completeness must be between 0 and 1", code="invalid_value")
    cand = db.get(DiscoveryCandidate, candidate_id)
    if cand is None:
        raise NotFound("Candidate not found")
    lu = data.get("last_update_at")
    o = TranslationObservation(candidate_id=cand.id, novel_id=cand.novel_id, language=data["language"],
                               url=data.get("url"), site=data.get("site"), found=found,
                               observed_chapters=data.get("observed_chapters"),
                               last_update_at=date.fromisoformat(lu) if isinstance(lu, str) and lu else lu,
                               completeness=float(comp) if comp is not None else None,
                               confidence=data.get("confidence") or "low", observed_at=utcnow(), observed_by=by,
                               notes=data.get("notes"))
    db.add(o)
    db.flush()
    rescore(db, cand)
    return o


# ---------------------------------------------------------------- scoring

def weights(db: Session) -> dict:
    w = settings_store.get(db, "discovery_score_weights") or DEFAULT_WEIGHTS
    return {k: float(w.get(k, 0)) for k in DEFAULT_WEIGHTS}


def _demand(db, c, ctx) -> tuple[float | None, list, float]:
    vals, ev = [], []
    for name, v in (c.popularity or {}).items():
        pool = ctx["metrics"].get(name) or []
        if v is None or not pool:
            continue
        below = sum(1 for x in pool if x < v)
        equal = sum(1 for x in pool if x == v)
        pct = (below + 0.5 * equal) / len(pool)
        vals.append(pct)
        ev.append(f"{name}={v} (percentile {pct:.0%} of {len(pool)} candidates)")
    return (sum(vals) / len(vals) if vals else None), ev, 1.0


def _adaptation(db, c, ctx) -> tuple[float | None, list, float]:
    today = utcnow().date()
    best, ev = None, []
    for d in ctx["dramas"].get(c.id, []):
        if d.match_status == "disputed" or d.relationship == "original_screenplay":
            ev.append(f"{d.title_ru or d.title_zh}: {d.match_status}/{d.relationship} (ignored)")
            continue
        base = 0.7
        if d.premiere_date:
            delta = (d.premiere_date - today).days
            if 0 <= delta <= 365 or d.premiere_status == "airing":
                base = 1.0
            elif -730 <= delta < 0:
                base = 0.85
        elif d.premiere_status in ("announced", "filming", "post_production", "scheduled", "airing"):
            base = 0.9
        mult = {"confirmed": 1.0, "probable": 0.7, "unverified": 0.35}[d.match_status]
        if d.relationship == "loose_inspiration":
            mult *= 0.5
        v = base * mult
        ev.append(f"{d.title_ru or d.title_en or d.title_zh}: {d.match_status}, "
                  f"premiere {d.premiere_date or d.premiere_status} → {v:.2f}")
        best = v if best is None else max(best, v)
    return best, ev, 1.0


def _translation_gap(db, c, ctx) -> tuple[float | None, list, float]:
    gaps, ev = {}, []
    for o in ctx["translations"].get(c.id, []):
        if o.found == "none":
            g = 1.0
            ev.append(f"{o.language.upper()}: searched {o.observed_at.date()}, none found")
        else:
            comp = o.completeness
            if comp is None and o.observed_chapters is not None and c.chapter_count:
                comp = min(o.observed_chapters / c.chapter_count, 1.0)
            g = 1.0 - comp if comp is not None else 0.5
            ev.append(f"{o.language.upper()}: {o.site or o.url} {o.observed_chapters or '?'} ch, "
                      f"completeness {comp if comp is not None else 'unknown'} ({o.confidence}), seen {o.observed_at.date()}")
        gaps[o.language] = min(gaps.get(o.language, 1.0), g)  # the most complete translation counts
    if not gaps:
        return None, [], 0.0
    return sum(gaps.values()) / len(gaps), ev, len(gaps) / 2


def _catalog_fit(db, c, ctx) -> tuple[float | None, list, float]:
    wanted = {norm(g) for g in ctx["catalog_genres"]}
    if not c.genres or not wanted:
        return None, [], 1.0
    hit = [g for g in c.genres if any(w in norm(g) or norm(g) in w for w in wanted)]
    return (1.0 if hit else 0.2), [f"genres {', '.join(c.genres)}" + (f"; matches {', '.join(hit)}" if hit else "")], 1.0


def _feasibility(db, c, ctx) -> tuple[float | None, list, float]:
    parts, ev = [], []
    if c.chapter_count is not None:
        n = c.chapter_count
        v = 1.0 if n <= 200 else max(0.3, 1.0 - (n - 200) / 2800 * 0.7)
        parts.append(v)
        ev.append(f"{n} chapters")
    if c.publication_status in ("completed", "ongoing", "hiatus"):
        parts.append({"completed": 1.0, "ongoing": 0.7, "hiatus": 0.3}[c.publication_status])
        ev.append(c.publication_status)
    if c.source_url:
        src = ctx["sources"].get(c.source_id)
        if src is not None:
            ready = src.active_adapter_id is not None and src.status == "active"
            parts.append(1.0 if ready else 0.5)
            ev.append(f"source {src.domain}: {'parser active' if ready else 'parser not active'}")
    return (sum(parts) / len(parts) if parts else None), ev, 1.0


COMPONENTS = {"demand": _demand, "adaptation": _adaptation, "translation_gap": _translation_gap,
              "catalog_fit": _catalog_fit, "feasibility": _feasibility}


def rights_gate(db: Session, c: DiscoveryCandidate, ctx: dict | None = None) -> dict:
    """Hard gate shown next to the score, never part of it."""
    src = (ctx or {}).get("sources", {}).get(c.source_id) if ctx else (db.get(Source, c.source_id) if c.source_id else None)
    if src is not None and (src.is_candidate or not src.metadata_allowed):
        return {"status": "blocked", "detail": f"source {src.domain} is not approved"}
    if c.novel_id:
        ru = rights.check(db, c.novel_id, locale="ru")
        en = rights.check(db, c.novel_id, locale="en")
        if ru.allowed and en.allowed:
            return {"status": "granted_by_default" if ru.basis == "default" else "granted",
                    "detail": "owner default (rights_granted_by_default)" if ru.basis == "default" else "rights record"}
        return {"status": "blocked", "detail": "; ".join(ru.reasons + en.reasons)}
    if rights.granted_by_default(db):
        return {"status": "granted_by_default", "detail": "owner default; record a rights version to restrict"}
    return {"status": "unknown", "detail": "no rights record"}


def _context(db: Session) -> dict:
    cands = db.scalars(select(DiscoveryCandidate)).all()
    metrics: dict[str, list] = {}
    for c in cands:
        for k, v in (c.popularity or {}).items():
            if v is not None:
                metrics.setdefault(k, []).append(v)
    dramas: dict = {}
    for d in db.scalars(select(DramaAdaptation).where(DramaAdaptation.candidate_id.isnot(None))).all():
        dramas.setdefault(d.candidate_id, []).append(d)
    translations: dict = {}
    for o in db.scalars(select(TranslationObservation).where(TranslationObservation.candidate_id.isnot(None))).all():
        translations.setdefault(o.candidate_id, []).append(o)
    return {"metrics": metrics, "dramas": dramas, "translations": translations,
            "catalog_genres": settings_store.get(db, "catalog_genres") or [],
            "sources": {s.id: s for s in db.scalars(select(Source)).all()}}


def rescore(db: Session, c: DiscoveryCandidate, ctx: dict | None = None) -> dict:
    ctx = ctx or _context(db)
    w = weights(db)
    total_w = sum(w.values()) or 1.0
    num = den = cov = 0.0
    breakdown: dict = {}
    for name, fn in COMPONENTS.items():
        value, ev, known_fraction = fn(db, c, ctx)
        breakdown[name] = {"weight": w[name], "value": round(value, 4) if value is not None else None,
                           "evidence": ev, "known": value is not None}
        if value is not None:
            eff = w[name] * known_fraction
            num += eff * value
            den += eff
            cov += eff
    score = round(100 * num / den, 1) if den else None
    coverage = round(cov / total_w, 3)
    breakdown["rights"] = rights_gate(db, c, ctx)
    breakdown["sources"] = [{"url": e.get("url"), "observed_at": e.get("observed_at"), "origin": e.get("origin")}
                            for e in (c.evidence or [])[-5:]]
    c.score, c.score_coverage, c.score_breakdown, c.scored_at = score, coverage, breakdown, utcnow()
    last = db.scalar(select(DiscoveryScore).where(DiscoveryScore.candidate_id == c.id)
                     .order_by(DiscoveryScore.computed_at.desc()).limit(1)) if c.id else None
    if c.id and (last is None or last.score != score or last.coverage != coverage):
        db.add(DiscoveryScore(candidate_id=c.id, score=score, coverage=coverage, weights=w, breakdown=breakdown,
                              computed_at=utcnow()))
    return breakdown


def rescore_all(db: Session) -> int:
    ctx = _context(db)
    cands = db.scalars(select(DiscoveryCandidate)).all()
    for d in db.scalars(select(DramaAdaptation)).all():
        link_drama(db, d)
    db.flush()
    ctx = _context(db)
    for c in cands:
        rescore(db, c, ctx)
    return len(cands)


# ---------------------------------------------------------------- review

def review(db: Session, candidate_id, decision: str, by: str, note: str | None = None) -> DiscoveryCandidate:
    """approve | reject | hold. Approval adds the work to the library (metadata only) if its source is
    registered; it never starts an import, buys rights or starts paid translation."""
    status = {"approve": "approved", "reject": "rejected", "hold": "hold"}.get(decision)
    if status is None or status not in REVIEW_STATUSES:
        raise ValidationFailed("decision must be approve, reject or hold", code="invalid_decision")
    c = db.get(DiscoveryCandidate, candidate_id)
    if c is None:
        raise NotFound("Candidate not found")
    c.review_status, c.review_note, c.reviewed_by, c.reviewed_at = status, note, by, utcnow()
    if status == "approved" and c.source_url and not c.novel_id:
        from app.services.sources import ingest

        try:
            novel, _ = ingest.add_novel(db, c.source_url, by, monitoring=False)
            c.novel_id = novel.id
            for d in db.scalars(select(DramaAdaptation).where(DramaAdaptation.candidate_id == c.id)).all():
                d.novel_id = novel.id
        except FactoryError as e:  # unregistered or unapproved source: approval stands, library add waits
            c.review_note = ((note or "") + f" [library: {e.code}]").strip()
    return c


# ---------------------------------------------------------------- CSV

EXPORT_COLUMNS = ["id", "title_zh", "author_zh", "aliases", "source_url", "publication_status", "chapter_count",
                  "genres", "popularity", "score", "score_coverage", "demand", "adaptation", "translation_gap",
                  "catalog_fit", "feasibility", "rights", "dramas", "translations_ru", "translations_en",
                  "review_status", "review_note", "first_seen_at", "last_seen_at", "origin"]


def export_csv(db: Session, status: str | None = None) -> str:
    q = select(DiscoveryCandidate).order_by(DiscoveryCandidate.score.desc().nulls_last(), DiscoveryCandidate.title_zh)
    if status:
        q = q.where(DiscoveryCandidate.review_status == status)
    ctx = _context(db)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLUMNS)
    for c in db.scalars(q).all():
        b = c.score_breakdown or {}

        def comp(name, b=b):
            v = (b.get(name) or {}).get("value")
            return "" if v is None else v  # unknown stays empty, not 0

        dramas = "; ".join(f"{d.title_ru or d.title_en or d.title_zh} [{d.match_status}, {d.premiere_date or d.premiere_status}]"
                           for d in ctx["dramas"].get(c.id, []))
        tr = {"ru": [], "en": []}
        for o in ctx["translations"].get(c.id, []):
            tr[o.language].append("none found" if o.found == "none" else
                                  f"{o.site or o.url} ({o.observed_chapters or '?'} ch, {o.completeness if o.completeness is not None else '?'})")
        w.writerow([c.id, c.title_zh, c.author_zh or "", "|".join(c.aliases or []), c.source_url or "",
                    c.publication_status, "" if c.chapter_count is None else c.chapter_count, "|".join(c.genres or []),
                    ";".join(f"{k}={v}" for k, v in (c.popularity or {}).items()),
                    "" if c.score is None else c.score, "" if c.score_coverage is None else c.score_coverage,
                    comp("demand"), comp("adaptation"), comp("translation_gap"), comp("catalog_fit"),
                    comp("feasibility"), (b.get("rights") or {}).get("status", ""), dramas, "; ".join(tr["ru"]),
                    "; ".join(tr["en"]), c.review_status, c.review_note or "",
                    c.first_seen_at.isoformat(), c.last_seen_at.isoformat(), c.origin])
    return buf.getvalue()


def import_csv(db: Session, text: str, by: str) -> list[dict]:
    """Columns: title_zh (required), author_zh, source_url, chapter_count, publication_status, genres (a|b),
    drama_title_ru, drama_title_en, drama_title_zh, drama_premiere_date, drama_status (unverified|probable),
    notes. Each row gets its own result. Drama rows from a list are never 'confirmed' without official credits."""
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    out = []
    for i, row in enumerate(rows, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        try:
            with db.begin_nested():
                src_id = None
                if row.get("source_url"):
                    from app.services.sources.ingest import source_for_url

                    try:
                        src_id = source_for_url(db, row["source_url"]).id
                    except FactoryError:
                        src_id = None
                obs = {"title_zh": row.get("title_zh"), "author_zh": row.get("author_zh") or None,
                       "source_url": row.get("source_url") or None, "source_id": src_id,
                       "chapter_count": _int(row.get("chapter_count")) if row.get("chapter_count") else None,
                       "publication_status": row.get("publication_status") or None,
                       "genres": [g for g in (row.get("genres") or "").split("|") if g]}
                c, created = upsert_candidate(db, obs, origin="csv", url=row.get("source_url") or None)
                if row.get("notes"):
                    c.review_note = c.review_note or row["notes"]
                drama = None
                if row.get("drama_title_ru") or row.get("drama_title_en") or row.get("drama_title_zh"):
                    drama, _ = upsert_drama(db, {
                        "title_zh": row.get("drama_title_zh") or None, "title_ru": row.get("drama_title_ru") or None,
                        "title_en": row.get("drama_title_en") or None,
                        "premiere_date": row.get("drama_premiere_date") or None,
                        "source_novel_title_zh": row.get("title_zh"), "source_novel_author_zh": row.get("author_zh") or None,
                        "relationship": "confirmed_adaptation" if row.get("drama_status") == "probable" else "unknown",
                        "notes": row.get("notes") or None,
                        "evidence": [{"kind": "owner_list", "note": row.get("drama_status") or "unverified"}],
                    }, by)
                out.append({"row": i, "ok": True, "candidate_id": str(c.id), "created": created,
                            "drama_id": str(drama.id) if drama else None,
                            "drama_match": drama.match_status if drama else None})
        except (FactoryError, ValueError) as e:
            out.append({"row": i, "ok": False, "error": str(e)})
    rescore_all(db)
    return out


def counts(db: Session) -> dict:
    rows = db.execute(select(DiscoveryCandidate.review_status, func.count()).group_by(DiscoveryCandidate.review_status)).all()
    return {k: v for k, v in rows}


def upcoming(db: Session, days: int = 120) -> list[DramaAdaptation]:
    today = utcnow().date()
    return db.scalars(select(DramaAdaptation).where(DramaAdaptation.premiere_date.isnot(None),
                                                    DramaAdaptation.premiere_date >= today,
                                                    DramaAdaptation.premiere_date <= today + timedelta(days=days))
                      .order_by(DramaAdaptation.premiere_date)).all()


__all__ = ["MATCH_STATUSES", "validate_config"]
