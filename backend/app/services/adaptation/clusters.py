"""Content clusters: one per original work, holding the novel, its language editions and every adaptation or
item other modules register. The cluster id is the shared work_id."""
import hashlib
import json
import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import (
    ChapterTranslation,
    ClusterMember,
    Collection,
    CollectionItem,
    ContentCluster,
    DiscoveryCandidate,
    DramaAdaptation,
    Novel,
    SourceChapter,
)
from app.models.adaptation import DRAMA_KIND_TO_MEMBER, MEMBER_KINDS, MEMBER_SYSTEMS
from app.models.base import utcnow
from app.services import outbox, settings_store

LOCALES = ("en", "ru")
READY_STATUSES = ("approved", "exported")  # translated, QA'd and approved in Factory
ADAPTATION_KINDS = ("drama_series", "short_drama", "film", "animation")


def _slug(text: str | None) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:80]


def unique_slug(db: Session, *candidates: str | None) -> str:
    base = next((_slug(c) for c in candidates if _slug(c)), "") or f"work-{uuid.uuid4().hex[:8]}"
    slug, i = base, 2
    while db.scalar(select(ContentCluster.id).where(ContentCluster.slug == slug)):
        slug, i = f"{base}-{i}", i + 1
    return slug


def find(db: Session, *, candidate_id=None, novel_id=None) -> ContentCluster | None:
    if candidate_id:
        c = db.scalar(select(ContentCluster).where(ContentCluster.candidate_id == candidate_id))
        if c:
            return c
    if novel_id:
        return db.scalar(select(ContentCluster).where(ContentCluster.novel_id == novel_id))
    return None


def ensure(db: Session, *, candidate: DiscoveryCandidate | None = None, novel: Novel | None = None,
           drama: DramaAdaptation | None = None) -> tuple[ContentCluster, bool]:
    """Find or create the cluster of a work. Never creates a second cluster for a known candidate or novel;
    a provisional cluster (drama whose original is not known yet) is merged once the work is identified."""
    novel = novel or (db.get(Novel, candidate.novel_id) if candidate is not None and candidate.novel_id else None)
    c = find(db, candidate_id=candidate.id if candidate else None, novel_id=novel.id if novel else None)
    provisional = db.get(ContentCluster, drama.cluster_id) if drama is not None and drama.cluster_id else None
    if c is not None and provisional is not None and provisional.id != c.id and provisional.candidate_id is None \
            and provisional.novel_id is None:
        merge(db, keep=c, drop=provisional)
    elif c is None and provisional is not None and provisional.candidate_id is None and provisional.novel_id is None:
        c = provisional  # the drama's provisional cluster becomes the work's cluster
    created = c is None
    if created:
        w = _canonical_work(db, candidate=candidate, novel=novel, drama=drama)
        existing = db.get(ContentCluster, w.id)
        if existing is not None:  # the registry already knows this work under a cluster: reuse it
            c, created = existing, False
        else:
            ttl_en = (drama.title_en if drama else None)
            c = ContentCluster(id=w.id, slug=unique_slug(db, ttl_en, drama.title_ru if drama else None),
                               availability={}, priority_breakdown={}, translation_approval={},
                               original_status="unknown", priority_queue="general", has_confirmed_adaptation=False)
            db.add(c)
    elif candidate is not None or novel is not None:
        _attach_work(db, c, candidate=candidate, novel=novel)
    if candidate is not None and c.candidate_id is None:
        c.candidate_id = candidate.id
    if novel is not None and c.novel_id is None and not find(db, novel_id=novel.id):
        c.novel_id = novel.id
    src = candidate or novel
    if src is not None:
        c.title_zh = c.title_zh or src.title_zh
        c.author_zh = c.author_zh or src.author_zh
        c.original_status = "identified" if c.title_zh and c.author_zh else c.original_status
    if drama is not None:
        c.title_en = c.title_en or drama.title_en
        c.title_ru = c.title_ru or drama.title_ru
    db.flush()
    if candidate is not None:
        add_member(db, c, "novel_original", "factory", "discovery_candidate", str(candidate.id),
                   title=candidate.title_zh, status=candidate.review_status)
    if novel is not None:
        add_member(db, c, "novel_original", "factory", "novel", str(novel.id), title=novel.title_zh,
                   status=novel.import_status)
    if drama is not None:
        drama.cluster_id = c.id
        add_member(db, c, DRAMA_KIND_TO_MEMBER.get(drama.kind, "drama_series"), "drama", "drama",
                   drama.external_ref or str(drama.id),
                   title=drama.title_en or drama.title_ru or drama.title_zh, status=drama.match_status,
                   url=(drama.snapshot or {}).get("url"),
                   meta={"factory_drama_id": str(drama.id), "match_status": drama.match_status})
    return c, created


def _canonical_work(db: Session, *, candidate=None, novel=None, drama=None):
    """The Core registry work (canonical_work_id) a new cluster stands for. Core owns the registry."""
    from app.models.qcore import Work
    from app.services.qcore import registry

    if candidate is not None:
        return registry.ensure_work_for_candidate(db, candidate)
    if novel is not None and novel.title_zh:
        return registry.ensure_work_for_novel(db, novel)
    # a drama whose source novel is not known yet: a provisional work, merged once the original is identified
    w = Work(id=uuid.uuid4(), work_type="novel", title_en=drama.title_en if drama else None,
             title_ru=drama.title_ru if drama else None, description={}, genres=[], character_names=[],
             metadata_sources=[], conflicts=[], priority_breakdown={},
             notes="provisional: source novel of an adaptation not identified yet (Adaptation-First)")
    db.add(w)
    db.flush()
    return w


def _attach_work(db: Session, c: ContentCluster, *, candidate=None, novel=None) -> None:
    """A provisional cluster learns its original: the registry work found for it is merged into the cluster's."""
    from app.models.qcore import Work
    from app.services.qcore import registry

    own = db.get(Work, c.id)
    if own is None or own.candidate_id or own.novel_id:
        return  # already identified (or a pre-0017 row): nothing to attach
    w = _canonical_work(db, candidate=candidate, novel=novel)
    if w is not None and w.id != c.id and db.get(ContentCluster, w.id) is None:
        registry.merge_works(db, c.id, w.id, by="adaptation-first")


def merge(db: Session, *, keep: ContentCluster, drop: ContentCluster) -> None:
    for m in db.scalars(select(ClusterMember).where(ClusterMember.cluster_id == drop.id)).all():
        dup = db.scalar(select(ClusterMember).where(ClusterMember.cluster_id == keep.id, ClusterMember.kind == m.kind,
                                                    ClusterMember.system == m.system, ClusterMember.ref_id == m.ref_id))
        if dup:
            db.delete(m)
        else:
            m.cluster_id = keep.id
    for d in db.scalars(select(DramaAdaptation).where(DramaAdaptation.cluster_id == drop.id)).all():
        d.cluster_id = keep.id
    for it in db.scalars(select(CollectionItem).where(CollectionItem.cluster_id == drop.id)).all():
        if db.scalar(select(CollectionItem.id).where(CollectionItem.collection_id == it.collection_id,
                                                     CollectionItem.cluster_id == keep.id)):
            db.delete(it)
        else:
            it.cluster_id = keep.id
    keep.title_en = keep.title_en or drop.title_en
    keep.title_ru = keep.title_ru or drop.title_ru
    keep.manual_priority = keep.manual_priority if keep.manual_priority is not None else drop.manual_priority
    db.flush()
    drop_id = drop.id
    db.delete(drop)
    db.flush()
    from app.services.qcore import registry

    registry.merge_works(db, keep.id, drop_id, by="adaptation-first")  # the old id answers through merged_into


def add_member(db: Session, c: ContentCluster, kind: str, system: str, ref_type: str, ref_id: str, *,
               locale: str | None = None, status: str = "active", url: str | None = None, title: str | None = None,
               meta: dict | None = None) -> ClusterMember:
    if kind not in MEMBER_KINDS:
        raise ValidationFailed(f"kind must be one of {', '.join(MEMBER_KINDS)}", code="invalid_kind")
    if system not in MEMBER_SYSTEMS:
        raise ValidationFailed(f"system must be one of {', '.join(MEMBER_SYSTEMS)}", code="invalid_system")
    now = utcnow()
    m = db.scalar(select(ClusterMember).where(ClusterMember.cluster_id == c.id, ClusterMember.kind == kind,
                                              ClusterMember.system == system, ClusterMember.ref_id == str(ref_id)))
    if m is None:
        m = ClusterMember(cluster_id=c.id, kind=kind, system=system, ref_type=ref_type, ref_id=str(ref_id),
                          added_at=now, updated_at=now, meta={})
        db.add(m)
    m.locale, m.status, m.updated_at = locale or m.locale, status, now
    m.url, m.title = url or m.url, title or m.title
    if meta:
        m.meta = {**(m.meta or {}), **meta}
    db.flush()
    return m


def collection(db: Session, slug: str, name: str | None = None, boost: float | None = None) -> Collection:
    col = db.scalar(select(Collection).where(Collection.slug == slug))
    if col is None:
        col = Collection(slug=slug, name=name or slug, priority_boost=boost or 0.0, active=True)
        db.add(col)
        db.flush()
    return col


def add_to_collection(db: Session, col: Collection, c: ContentCluster, by: str | None) -> bool:
    if db.scalar(select(CollectionItem.id).where(CollectionItem.collection_id == col.id,
                                                 CollectionItem.cluster_id == c.id)):
        return False
    db.add(CollectionItem(collection_id=col.id, cluster_id=c.id, added_at=utcnow(), added_by=by))
    db.flush()
    return True


def collections_of(db: Session, c: ContentCluster) -> list[Collection]:
    return list(db.scalars(select(Collection).join(CollectionItem, CollectionItem.collection_id == Collection.id)
                           .where(CollectionItem.cluster_id == c.id)).all())


# ---------------------------------------------------------------- availability in Qivara

def availability(db: Session, c: ContentCluster) -> dict:
    """Per locale: chapters ready in Factory and chapters published on the Website (as the Website reports)."""
    out: dict = {}
    free_total = total = 0
    if c.novel_id:
        total = db.scalar(select(func.count()).select_from(SourceChapter).where(SourceChapter.novel_id == c.novel_id)) or 0
        free_total = db.scalar(select(func.count()).select_from(SourceChapter).where(
            SourceChapter.novel_id == c.novel_id, SourceChapter.is_paid_or_locked.is_(False))) or 0
    for loc in LOCALES:
        ready = in_progress = 0
        if c.novel_id:
            rows = db.execute(select(ChapterTranslation.status, func.count()).where(
                ChapterTranslation.novel_id == c.novel_id, ChapterTranslation.locale == loc)
                .group_by(ChapterTranslation.status)).all()
            for st, n in rows:
                if st in READY_STATUSES:
                    ready += n
                elif st in ("translating", "editing", "qa", "analyzed", "parsed"):
                    in_progress += n
        pub = db.scalar(select(ClusterMember).where(ClusterMember.cluster_id == c.id,
                                                    ClusterMember.kind == f"translation_{loc}",
                                                    ClusterMember.system == "website"))
        published = int((pub.meta or {}).get("published_chapters") or 0) if pub else 0
        if published and free_total and published >= free_total:
            state = "published_complete"
        elif published:
            state = "published_partial"
        elif ready:
            state = "ready_unpublished"
        elif in_progress:
            state = "in_progress"
        else:
            state = "none"
        out[loc] = {"state": state, "ready_chapters": ready, "in_progress_chapters": in_progress,
                    "published_chapters": published, "url": pub.url if pub else None,
                    "published_at": (pub.meta or {}).get("published_at") if pub else None}
    out["chapters_total"] = total or None
    out["chapters_free"] = free_total or None
    return out


def adaptations(db: Session, c: ContentCluster) -> list[DramaAdaptation]:
    return list(db.scalars(select(DramaAdaptation).where(DramaAdaptation.cluster_id == c.id)
                           .order_by(DramaAdaptation.premiere_date.desc().nulls_last())).all())


def queue_statuses(db: Session) -> set:
    return set(settings_store.get(db, "adaptation_queue_match_statuses") or ["confirmed"])


def public(db: Session, c: ContentCluster) -> dict:
    """Event/API payload: identifiers, titles, link and availability state. Never chapter text."""
    return {"work_id": str(c.id), "slug": c.slug, "title_zh": c.title_zh, "author_zh": c.author_zh,
            "title_en": c.title_en, "title_ru": c.title_ru, "original_status": c.original_status,
            "novel_id": str(c.novel_id) if c.novel_id else None,
            "has_confirmed_adaptation": c.has_confirmed_adaptation,
            "availability": c.availability or {},
            "adaptations": [{"drama_id": d.external_ref, "factory_drama_id": str(d.id), "kind": d.kind,
                             "match_status": d.match_status, "relationship": d.relationship}
                            for d in adaptations(db, c)],
            "priority": effective_priority(c), "priority_queue": c.priority_queue}


def effective_priority(c: ContentCluster) -> float | None:
    return c.manual_priority if c.manual_priority is not None else c.priority_effective


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def refresh(db: Session, c: ContentCluster, *, reason: str) -> bool:
    """Recompute derived state; emit work.upserted / work.availability.changed only when something changed."""
    before_av = dict(c.availability or {})
    before = _digest(public(db, c))
    c.availability = availability(db, c)
    ds = adaptations(db, c)
    c.has_confirmed_adaptation = any(d.match_status == "confirmed" and d.relationship != "original_screenplay" for d in ds)
    if c.title_zh and c.author_zh:
        c.original_status = "identified"
    db.flush()
    after = public(db, c)
    changed = _digest(after) != before
    if changed:
        outbox.emit(db, "work.upserted", "content_cluster", c.id, {**after, "reason": reason})
    if {k: before_av.get(k) for k in LOCALES} != {k: c.availability.get(k) for k in LOCALES}:
        outbox.emit(db, "work.availability.changed", "content_cluster", c.id,
                    {"work_id": str(c.id), "availability": c.availability,
                     "drama_ids": [d.external_ref for d in ds if d.external_ref], "reason": reason})
    return changed
