"""Content, Title, Author and External ID registries (Qivara Core).

Every import goes through `upsert_work`: the registry is searched first (external ids, then every known title
in any script/language with the author), so a new translation of a title never creates a second work.
Conflicting stable facts are recorded in `conflicts`, never silently overwritten.
"""
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import (
    AdaptationLink,
    Author,
    DiscoveryCandidate,
    Drama,
    ExternalId,
    Novel,
    RegistryTitle,
    Work,
    WorkLocalization,
)
from app.models.base import utcnow
from app.services import outbox
from app.services.qcore import normalize as nz

log = get_logger(__name__)

STABLE_FIELDS = ("title_original", "original_url", "origin_platform")
FILL_FIELDS = ("title_zh_hans", "title_zh_hant", "title_pinyin", "title_en", "title_ru", "cover_url")
MAX_SOURCES = 50


# ---------------------------------------------------------------- authors

def get_or_create_author(db: Session, name: str | None, aliases: list[str] | None = None,
                         source: str | None = None) -> Author | None:
    if not name or not nz.author_key(name):
        return None
    keys = {nz.author_key(name), *[nz.author_key(a) for a in aliases or [] if nz.author_key(a)]}
    a = db.scalar(select(Author).where(Author.name_norm.in_(keys)).limit(1))
    if a is None:
        for k in keys:
            a = db.scalar(select(Author).where(Author.aliases_norm.contains([k])).limit(1))
            if a:
                break
    if a is None:
        a = Author(name_original=name.strip(), name_norm=nz.author_key(name), aliases=[], aliases_norm=[],
                   name_pinyin=nz.pinyin_display(name), metadata_sources=[])
        db.add(a)
        db.flush()
    new_aliases = [x.strip() for x in [name, *(aliases or [])] if x and nz.author_key(x) != a.name_norm]
    if new_aliases:
        a.aliases = list(dict.fromkeys([*(a.aliases or []), *new_aliases]))
        a.aliases_norm = sorted({*(a.aliases_norm or []), *[nz.author_key(x) for x in new_aliases]})
    if source and source not in (a.metadata_sources or []):
        a.metadata_sources = [*(a.metadata_sources or []), source][-MAX_SOURCES:]
    return a


def author_keys(db: Session, author_id) -> set[str]:
    a = db.get(Author, author_id) if author_id else None
    return {a.name_norm, *(a.aliases_norm or [])} if a else set()


# ---------------------------------------------------------------- titles & external ids

def add_title(db: Session, entity_type: str, entity_id, kind: str, title: str | None, source: str | None = None) -> bool:
    key = nz.norm_key(title)
    if not key:
        return False
    exists = db.scalar(select(RegistryTitle.id).where(
        RegistryTitle.entity_type == entity_type, RegistryTitle.entity_id == entity_id,
        RegistryTitle.kind == kind, RegistryTitle.norm_key == key))
    if exists:
        return False
    db.add(RegistryTitle(entity_type=entity_type, entity_id=entity_id, kind=kind, title=title.strip()[:800],
                         norm_key=key, source=source, created_at=utcnow()))
    db.flush()
    return True


def add_titles_with_variants(db: Session, entity_type: str, entity_id, kind: str, title: str | None,
                             source: str | None = None) -> None:
    if not title:
        return
    add_title(db, entity_type, entity_id, kind, title, source)
    for vkind, v in nz.script_variants(title).items():
        if vkind != "pinyin":
            add_title(db, entity_type, entity_id, vkind, v, source)
        else:
            add_title(db, entity_type, entity_id, "pinyin", v, source)


def titles_of(db: Session, entity_type: str, entity_id) -> list[RegistryTitle]:
    return list(db.scalars(select(RegistryTitle).where(RegistryTitle.entity_type == entity_type,
                                                       RegistryTitle.entity_id == entity_id)).all())


def title_keys_of(db: Session, entity_type: str, entity_id, *, include_pinyin: bool = False) -> set[str]:
    return {t.norm_key for t in titles_of(db, entity_type, entity_id) if include_pinyin or t.kind != "pinyin"}


def add_external_id(db: Session, entity_type: str, entity_id, namespace: str, value, url: str | None = None,
                    source: str | None = None) -> uuid.UUID | None:
    """Register an id. Returns the id of another entity that already owns it (a conflict), else None."""
    if value in (None, "") or isinstance(value, dict | list):
        return None
    value = str(value).strip()[:300]
    row = db.scalar(select(ExternalId).where(ExternalId.entity_type == entity_type, ExternalId.namespace == namespace,
                                             ExternalId.value == value))
    if row is not None:
        return None if row.entity_id == entity_id else row.entity_id
    db.add(ExternalId(entity_type=entity_type, entity_id=entity_id, namespace=namespace, value=value, url=url,
                      source=source, created_at=utcnow()))
    db.flush()
    return None


def external_ids_of(db: Session, entity_type: str, entity_id) -> dict[str, str]:
    return {r.namespace: r.value for r in db.scalars(select(ExternalId).where(
        ExternalId.entity_type == entity_type, ExternalId.entity_id == entity_id)).all()}


def entity_by_external_id(db: Session, entity_type: str, namespace: str, value) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    return db.scalar(select(ExternalId.entity_id).where(ExternalId.entity_type == entity_type,
                                                        ExternalId.namespace == namespace,
                                                        ExternalId.value == str(value)))


# ---------------------------------------------------------------- works

def _live(db: Session, work_id) -> Work | None:
    """Follow merges: a duplicate resolved into another work answers with the surviving work."""
    w = db.get(Work, work_id) if work_id else None
    hops = 0
    while w is not None and w.merged_into_id and hops < 5:
        w = db.get(Work, w.merged_into_id)
        hops += 1
    return w


def works_by_title(db: Session, titles: list[str], *, include_pinyin: bool = False) -> dict[uuid.UUID, set[str]]:
    keys = {nz.norm_key(t) for t in titles if nz.norm_key(t)}
    if not keys:
        return {}
    q = select(RegistryTitle).where(RegistryTitle.entity_type == "work", RegistryTitle.norm_key.in_(keys))
    if not include_pinyin:
        q = q.where(RegistryTitle.kind != "pinyin")
    out: dict[uuid.UUID, set[str]] = {}
    for r in db.scalars(q).all():
        out.setdefault(r.entity_id, set()).add(r.kind)
    return out


def find_work(db: Session, *, titles: list[str], author: str | None = None, author_aliases: list[str] | None = None,
              external_ids: dict | None = None) -> tuple[Work | None, str]:
    """Same work if an external id matches, or a title matches and the authors do not contradict.
    Returns (work, reason). A title shared by works of different authors is a homonym, not a match."""
    for ns, v in (external_ids or {}).items():
        wid = entity_by_external_id(db, "work", ns, v)
        if wid:
            w = _live(db, wid)
            if w is not None:
                return w, f"external_id:{ns}"
    hits = works_by_title(db, titles)
    if not hits:
        return None, "no_title_match"
    akeys = {nz.author_key(x) for x in [author, *(author_aliases or [])] if nz.author_key(x)}
    agree, unknown = [], []
    for wid in hits:
        w = _live(db, wid)
        if w is None:
            continue
        wkeys = author_keys(db, w.author_id)
        if akeys and wkeys:
            if akeys & wkeys:
                agree.append(w)
        else:
            unknown.append(w)
    if agree:
        return agree[0], "title+author"
    uniq = {w.id: w for w in unknown}
    if len(uniq) == 1:
        return next(iter(uniq.values())), "title"
    return None, "ambiguous" if uniq else "author_mismatch"


def _record_source(w: Work, source: str | None, url: str | None, fields: list[str]) -> None:
    if not source:
        return
    entry = {"source": source, "url": url, "fields": sorted(fields), "observed_at": utcnow().isoformat()}
    w.metadata_sources = [*(w.metadata_sources or []), entry][-MAX_SOURCES:]


def upsert_work(db: Session, data: dict, *, source: str, url: str | None = None, emit: bool = True,
                hops: int = 0) -> tuple[Work, bool]:
    """Create or enrich a work. `data` keys: title_original, title_zh_hans, title_zh_hant, title_pinyin, title_en,
    title_ru, alt_titles, author, author_aliases, original_url, origin_platform, description {lang: text},
    genres, character_names, external_ids {ns: id}, cover_url, novel_id, candidate_id, work_type."""
    w = None
    if data.get("novel_id"):
        w = db.scalar(select(Work).where(Work.novel_id == data["novel_id"]))
    if w is None and data.get("candidate_id"):
        w = db.scalar(select(Work).where(Work.candidate_id == data["candidate_id"]))
    titles = [t for t in [data.get("title_original"), data.get("title_zh_hans"), data.get("title_zh_hant"),
                          data.get("title_en"), data.get("title_ru"), *(data.get("alt_titles") or [])] if t]
    if w is None:
        w, _reason = find_work(db, titles=titles, author=data.get("author"),
                               author_aliases=data.get("author_aliases"), external_ids=data.get("external_ids"))
    w = _live(db, w.id) if w is not None else None
    created = w is None
    if created:
        w = Work(id=uuid.uuid4(), work_type=data.get("work_type") or "novel", description={}, genres=[],
                 character_names=[], metadata_sources=[], conflicts=[], priority_breakdown={},
                 discovery_status="discovered", match_status="none", translation_rights_status="unknown",
                 publication_permission_status="unknown")
        db.add(w)
        db.flush()
    changed: list[str] = []
    original = data.get("title_original") or data.get("title_zh_hans") or data.get("title_zh_hant")
    derived = nz.script_variants(original) if original else {}
    values = {"title_original": original, "title_zh_hans": data.get("title_zh_hans") or derived.get("zh_hans"),
              "title_zh_hant": data.get("title_zh_hant") or derived.get("zh_hant"),
              "title_pinyin": data.get("title_pinyin") or derived.get("pinyin"),
              "title_en": data.get("title_en"), "title_ru": data.get("title_ru"),
              "original_url": data.get("original_url"), "origin_platform": data.get("origin_platform"),
              "cover_url": data.get("cover_url")}
    for f, v in values.items():
        if not v:
            continue
        cur = getattr(w, f)
        if cur in (None, ""):
            setattr(w, f, v)
            changed.append(f)
        elif f in STABLE_FIELDS and nz.norm_key(cur) != nz.norm_key(v):
            _conflict(w, f, cur, v, source, url)
    # Factory objects
    for f in ("novel_id", "candidate_id"):
        v = data.get(f)
        if v and getattr(w, f) is None:
            other = db.scalar(select(Work).where(getattr(Work, f) == v, Work.id != w.id))
            if other is None:
                setattr(w, f, v)
                changed.append(f)
            else:
                _conflict(w, f, str(other.id), str(v), source, url)
    if w.novel_id and w.discovery_status != "in_factory":
        w.discovery_status = "in_factory"
    elif w.candidate_id and w.discovery_status == "discovered":
        w.discovery_status = "candidate"
    # author
    if data.get("author"):
        a = get_or_create_author(db, data["author"], data.get("author_aliases"), source)
        if w.author_id is None:
            w.author_id = a.id
            changed.append("author")
        elif a is not None and a.id != w.author_id and not (author_keys(db, w.author_id) & author_keys(db, a.id)):
            _conflict(w, "author", (db.get(Author, w.author_id).name_original), data["author"], source, url)
    # lists and descriptions
    for f in ("genres", "character_names"):
        if data.get(f):
            merged = list(dict.fromkeys([*(getattr(w, f) or []), *[x for x in data[f] if x]]))[:200]
            if merged != (getattr(w, f) or []):
                setattr(w, f, merged)
                changed.append(f)
    for lang, text in (data.get("description") or {}).items():
        if text and not (w.description or {}).get(lang):
            w.description = {**(w.description or {}), lang: text[:5000]}
            changed.append(f"description.{lang}")
    # registries
    for kind, t in (("original", w.title_original), ("zh_hans", w.title_zh_hans), ("zh_hant", w.title_zh_hant),
                    ("pinyin", w.title_pinyin), ("en", w.title_en), ("ru", w.title_ru)):
        add_title(db, "work", w.id, kind, t, source)
    for t in data.get("alt_titles") or []:
        add_titles_with_variants(db, "work", w.id, "alias", t, source)
    for ns, v in (data.get("external_ids") or {}).items():
        owner = add_external_id(db, "work", w.id, ns, v, source=source)
        if owner:
            _conflict(w, f"external_id.{ns}", str(owner), str(v), source, url)
    _record_source(w, source, url, changed)
    db.flush()
    if emit and changed and not created:
        outbox.emit(db, "novel.metadata.updated", "work", w.id,
                    {"work_id": str(w.id), "fields": sorted(set(changed)), "source": source, "hops": hops + 1})
    return w, created


def _conflict(w: Work, field: str, existing, observed, source, url) -> None:
    entry = {"field": field, "existing": existing, "observed": observed, "source": source, "url": url}
    if any(all(c.get(k) == entry[k] for k in ("field", "existing", "observed")) for c in (w.conflicts or [])):
        return
    w.conflicts = [*(w.conflicts or []), {**entry, "at": utcnow().isoformat(), "status": "open"}][-100:]


def novel_data(n: Novel) -> dict:
    return {"title_original": n.title_zh, "alt_titles": list(n.aliases_zh or []), "author": n.author_zh,
            "original_url": n.source_url, "description": {"zh": n.description_zh} if n.description_zh else {},
            "genres": list(n.genres_zh or []), "cover_url": n.cover_url, "novel_id": n.id}


def candidate_data(c: DiscoveryCandidate) -> dict:
    return {"title_original": c.title_zh, "alt_titles": list(c.aliases or []), "author": c.author_zh,
            "original_url": c.source_url, "genres": list(c.genres or []), "candidate_id": c.id,
            "novel_id": c.novel_id}


def ensure_work_for_novel(db: Session, novel: Novel, hops: int = 0) -> Work | None:
    if not novel.title_zh:
        return None
    w, _ = upsert_work(db, novel_data(novel), source="factory:novel", url=novel.source_url, hops=hops)
    return w


def ensure_work_for_candidate(db: Session, cand: DiscoveryCandidate, hops: int = 0) -> Work:
    w, _ = upsert_work(db, candidate_data(cand), source=f"factory:candidate:{cand.origin}", url=cand.source_url,
                       hops=hops)
    return w


def work_for_novel(db: Session, novel_id) -> Work | None:
    return db.scalar(select(Work).where(Work.novel_id == novel_id))


# ---------------------------------------------------------------- dramas

def drama_titles(d: Drama) -> list[tuple[str, str]]:
    out = []
    if d.title_original:
        out.append(("original", d.title_original))
    if d.title_en:
        out.append(("en", d.title_en))
    if d.title_ru:
        out.append(("ru", d.title_ru))
    out += [("alias", t) for t in (d.alt_titles or []) if t]
    return out


def register_drama(db: Session, d: Drama) -> None:
    """Mirror a Drama catalog entry's titles and ids into the registries (Drama keeps its own row)."""
    for kind, t in drama_titles(d):
        add_titles_with_variants(db, "drama", d.id, kind, t, f"drama:{d.origin}"[:100])
    if d.tmdb_id:
        add_external_id(db, "drama", d.id, "tmdb", d.tmdb_id, source="drama")
    for ns, v in (d.external_ids or {}).items():
        if isinstance(v, str | int) and ns not in ("rutube", "vk"):
            add_external_id(db, "drama", d.id, ns, v, source="drama")


def dramas_by_title(db: Session, titles: list[str]) -> dict[uuid.UUID, set[str]]:
    keys = {nz.norm_key(t) for t in titles if nz.norm_key(t)}
    if not keys:
        return {}
    out: dict[uuid.UUID, set[str]] = {}
    for r in db.scalars(select(RegistryTitle).where(RegistryTitle.entity_type == "drama", RegistryTitle.norm_key.in_(keys),
                                                    RegistryTitle.kind != "pinyin")).all():
        out.setdefault(r.entity_id, set()).add(r.kind)
    return out


def chinese_title(d: Drama) -> str | None:
    """The original Chinese title of a drama: title_original, else the first Chinese alternative title."""
    if d.title_original and nz.has_cjk(d.title_original):
        return d.title_original
    return next((t for t in d.alt_titles or [] if nz.has_cjk(t)), None)


# ---------------------------------------------------------------- duplicates & merging

def duplicate_groups(db: Session, limit: int = 200) -> list[dict]:
    """Works that share an original/simplified title key and whose authors do not contradict."""
    rows = db.execute(select(RegistryTitle.norm_key, func.array_agg(func.distinct(RegistryTitle.entity_id)))
                      .where(RegistryTitle.entity_type == "work", RegistryTitle.kind.in_(("original", "zh_hans")))
                      .group_by(RegistryTitle.norm_key)
                      .having(func.count(func.distinct(RegistryTitle.entity_id)) > 1).limit(limit)).all()
    out = []
    for key, ids in rows:
        works = [w for w in (db.get(Work, i) for i in ids) if w is not None and w.merged_into_id is None]
        if len(works) < 2:
            continue
        akeys = [author_keys(db, w.author_id) for w in works]
        known = [k for k in akeys if k]
        homonym = len(known) > 1 and not set.intersection(*known)
        out.append({"title_key": key, "homonym": homonym,
                    "works": [{"id": str(w.id), "title": w.title_original, "author_id": str(w.author_id) if w.author_id else None,
                               "novel_id": str(w.novel_id) if w.novel_id else None} for w in works]})
    return out


def merge_works(db: Session, keep_id, drop_id, by: str) -> Work:
    keep, drop = db.get(Work, keep_id), db.get(Work, drop_id)
    if keep is None or drop is None or keep.id == drop.id:
        raise LookupError("work not found")
    for f in ("novel_id", "candidate_id"):
        if getattr(drop, f) and getattr(keep, f) is None:
            v = getattr(drop, f)
            setattr(drop, f, None)
            db.flush()
            setattr(keep, f, v)
    for f in ("title_original", "title_zh_hans", "title_zh_hant", "title_pinyin", "title_en", "title_ru",
              "author_id", "original_url", "origin_platform", "cover_url"):
        if getattr(keep, f) in (None, "") and getattr(drop, f):
            setattr(keep, f, getattr(drop, f))
    keep.genres = list(dict.fromkeys([*(keep.genres or []), *(drop.genres or [])]))
    keep.character_names = list(dict.fromkeys([*(keep.character_names or []), *(drop.character_names or [])]))
    keep.description = {**(drop.description or {}), **(keep.description or {})}
    for t in titles_of(db, "work", drop.id):
        add_title(db, "work", keep.id, t.kind, t.title, t.source)
    for r in db.scalars(select(ExternalId).where(ExternalId.entity_type == "work", ExternalId.entity_id == drop.id)).all():
        r.entity_id = keep.id
    for link in db.scalars(select(AdaptationLink).where(AdaptationLink.work_id == drop.id)).all():
        dup = db.scalar(select(AdaptationLink).where(AdaptationLink.work_id == keep.id,
                                                     AdaptationLink.drama_id == link.drama_id,
                                                     AdaptationLink.drama_adaptation_id == link.drama_adaptation_id))
        if dup is None:
            link.work_id = keep.id
        else:
            db.delete(link)
    for loc in db.scalars(select(WorkLocalization).where(WorkLocalization.work_id == drop.id)).all():
        if db.scalar(select(WorkLocalization).where(WorkLocalization.work_id == keep.id,
                                                    WorkLocalization.locale == loc.locale)) is None:
            loc.work_id = keep.id
    drop.merged_into_id = keep.id
    drop.notes = f"merged into {keep.id} by {by} at {utcnow().isoformat()}"
    db.flush()
    return keep
