"""Media references: Drama's assets as seen by Factory, interim assets until Drama's library is connected,
and Factory's generated art. Rights gate, technical quality filter and de-duplication live here."""
import uuid
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError, ValidationFailed
from app.models import ContentCluster, DramaAdaptation, IllustrationSlot, MediaRef, VisualSearchRequest
from app.models.base import utcnow
from app.models.illustration import MEDIA_KINDS, RIGHTS_STATUSES
from app.services import audit, outbox, settings_store
from app.services.illustration import imaging, sources

# ---------------------------------------------------------------- rights


def rights_ok(ref: MediaRef, use: str = "web_reading") -> tuple[bool, str]:
    r = ref.rights or {}
    if ref.origin == "generated" and r.get("status") == "cleared":
        return True, "generated"
    if r.get("status") != "cleared":
        return False, f"rights_{r.get('status') or 'unknown'}"
    if use not in (r.get("allowed_uses") or []):
        return False, f"use_not_allowed:{use}"
    exp = r.get("expires_at")
    if exp:
        try:
            if datetime.fromisoformat(str(exp).replace("Z", "+00:00")) < datetime.now(UTC):
                return False, "rights_expired"
        except ValueError:
            return False, "rights_expiry_unreadable"
    return True, "cleared"


def _clean_rights(r: dict | None) -> dict:
    r = dict(r or {})
    st = r.get("status") or "discovered"
    if st not in RIGHTS_STATUSES:
        raise ValidationFailed("rights.status must be one of " + ", ".join(RIGHTS_STATUSES), code="invalid_rights")
    return {"status": st, "holder": r.get("holder"), "allowed_uses": list(r.get("allowed_uses") or []),
            "attribution": r.get("attribution"), "territories": list(r.get("territories") or []),
            "expires_at": r.get("expires_at"), "licence_url": r.get("licence_url"), "note": r.get("note")}


# ---------------------------------------------------------------- dedupe and quality


def dedupe(db: Session, ref: MediaRef) -> MediaRef | None:
    """Mark `ref` as a duplicate of an earlier asset of the same adaptation (same bytes or near-identical
    perceptual hash). The earlier asset wins; returns it."""
    if not (ref.sha256 or ref.phash):
        return None
    scope = [MediaRef.id != ref.id, MediaRef.duplicate_of_id.is_(None), MediaRef.lifecycle != "rejected"]
    if ref.cluster_id:
        scope.append(MediaRef.cluster_id == ref.cluster_id)
    elif ref.drama_id:
        scope.append(MediaRef.drama_id == ref.drama_id)
    limit = int(settings_store.get(db, "illustration_dedupe_phash_distance") or 6)
    for other in db.scalars(select(MediaRef).where(*scope).order_by(MediaRef.created_at)).all():
        same = (ref.sha256 and other.sha256 == ref.sha256) or imaging.hamming(ref.phash, other.phash) <= limit
        if same:
            ref.duplicate_of_id = other.id
            ref.lifecycle = "rejected"
            ref.quality = {**(ref.quality or {}), "ok": False,
                           "reasons": sorted(set((ref.quality or {}).get("reasons", []) + ["duplicate"]))}
            return other
    return None


def apply_quality(db: Session, ref: MediaRef, reasons: list[str]) -> None:
    rs = sorted(set((ref.quality or {}).get("reasons", []) + reasons))
    ref.quality = {"ok": not rs, "reasons": rs}
    if rs and ref.lifecycle in ("discovered", "analyzed"):
        ref.lifecycle = "rejected"


def _dims_quality(db: Session, ref: MediaRef) -> list[str]:
    if not (ref.width and ref.height):
        return []
    return imaging.technical_quality({"width": ref.width, "height": ref.height},
                                     settings_store.get(db, "illustration_quality_rules") or {})


# ---------------------------------------------------------------- Drama events


def _cluster_for(db: Session, p: dict) -> tuple[ContentCluster | None, DramaAdaptation | None]:
    d = None
    if p.get("drama_id"):
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == str(p["drama_id"])))
    wid = p.get("canonical_work_id") or p.get("work_id")
    if wid:
        try:
            c = db.get(ContentCluster, uuid.UUID(str(wid)))
        except ValueError:
            raise ValidationFailed("canonical_work_id must be a UUID", code="invalid_payload") from None
        if c is not None:
            return c, d
    if d is not None and d.cluster_id and d.match_status == "confirmed":
        return db.get(ContentCluster, d.cluster_id), d
    return None, d


def asset_upserted(db: Session, p: dict) -> MediaRef:
    mid = str(p.get("media_asset_id") or "")
    if not mid or not p.get("drama_id"):
        raise ValidationFailed("media_asset_id and drama_id are required", code="invalid_payload")
    kind = p.get("kind") or "unknown"
    if kind not in MEDIA_KINDS:
        raise ValidationFailed(f"unknown media kind {kind}", code="invalid_payload")
    ref = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == mid))
    new = ref is None
    if new:
        ref = MediaRef(id=uuid.uuid4(), media_asset_id=mid, origin="drama", lifecycle="discovered", quality={},
                       analysis_version=0)
        db.add(ref)
    c, _ = _cluster_for(db, p)
    ref.drama_id = str(p["drama_id"])
    if c is not None:
        ref.cluster_id, ref.novel_id = c.id, c.novel_id
    ref.kind, ref.caption = kind, p.get("caption")
    ref.characters = [x for x in (p.get("characters") or []) if isinstance(x, dict)]
    ref.width, ref.height = p.get("width"), p.get("height")
    ref.sha256, ref.phash = p.get("sha256"), (p.get("phash") or None)
    ref.source = {k: (p.get("source") or {}).get(k) for k in ("adapter", "page_url", "original_url", "discovered_at")}
    ref.rights = _clean_rights(p.get("rights"))
    ref.watermark = p.get("watermark")
    ref.preview_url = p.get("preview_url") or (p.get("variants") or {}).get("thumb")
    ref.snapshot, ref.synced_at = p, utcnow()
    if p.get("lifecycle") == "rejected":
        ref.lifecycle = "rejected"
    # Drama keeps Factory's analysis with the asset: reuse it instead of analysing again
    a = p.get("analysis")
    cur = int(settings_store.get(db, "illustration_analysis_version") or 1)
    if isinstance(a, dict) and int(a.get("analysis_version") or 0) >= cur and ref.analysis_version < cur:
        ref.analysis = {k: v for k, v in a.items() if k != "embedding_ref"}
        ref.analysis_version, ref.analysis_source, ref.analyzed_at = int(a["analysis_version"]), "drama", utcnow()
        if ref.lifecycle == "discovered":
            ref.lifecycle = "analyzed"
    db.flush()
    if new:
        apply_quality(db, ref, _dims_quality(db, ref))
        dedupe(db, ref)
    return ref


def rights_changed(db: Session, p: dict) -> MediaRef:
    ref = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == str(p.get("media_asset_id") or "")))
    if ref is None:
        raise ValidationFailed("unknown media_asset_id", code="unknown_media")
    ref.rights = _clean_rights(p.get("rights"))
    ok, why = rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")
    if not ok:
        _withdraw(db, ref, f"rights changed: {why}")
    return ref


def removed(db: Session, p: dict) -> MediaRef | None:
    ref = db.scalar(select(MediaRef).where(MediaRef.media_asset_id == str(p.get("media_asset_id") or "")))
    if ref is None:
        return None
    ref.lifecycle = "rejected"
    ref.quality = {**(ref.quality or {}), "ok": False,
                   "reasons": sorted(set((ref.quality or {}).get("reasons", []) + ["removed_by_drama"]))}
    _withdraw(db, ref, "removed from the Drama library")
    return ref


def _withdraw(db: Session, ref: MediaRef, reason: str) -> None:
    """Take an image out of every chapter that used it; those places go back to matching."""
    from app.services.illustration import placement

    for s in db.scalars(select(IllustrationSlot).where(IllustrationSlot.media_ref_id == ref.id)).all():
        was_public = s.status in ("approved", "published")
        s.media_ref_id, s.match_type, s.match_score, s.status = None, None, None, "planned"
        s.error = reason
        if was_public:
            placement.emit_chapter(db, s.chapter_id, reason=reason)
    if ref.lifecycle in ("approved", "published", "matched"):
        ref.lifecycle = "analyzed" if ref.analysis else "discovered"


def search_completed(db: Session, p: dict) -> VisualSearchRequest | None:
    try:
        rid = uuid.UUID(str(p.get("request_id")))
    except ValueError:
        raise ValidationFailed("request_id must be a UUID", code="invalid_payload") from None
    r = db.get(VisualSearchRequest, rid)
    if r is None:
        raise ValidationFailed("unknown request_id", code="unknown_request")
    r.status, r.completed_at = "completed", utcnow()
    r.found, r.new_assets = int(p.get("found") or 0), int(p.get("new_assets") or 0)
    if r.slot_id:
        from app.services.jobs import engine

        engine.enqueue(db, "illustration.match_slot", {"slot_id": str(r.slot_id)},
                       idempotency_key=f"match:{r.slot_id}:{r.id}", priority=50, created_by="drama")
    return r


def pull(db: Session, c: ContentCluster, drama_id: str | None = None, limit_pages: int = 20) -> dict:
    """Pull Drama's assets for a work (when Drama's library exists); idempotent."""
    from app.services.adaptation.integration import DramaClient

    client = DramaClient.from_settings()
    if client is None:
        return {"status": "not_configured"}
    n, cursor = 0, None
    for _ in range(limit_pages):
        try:
            page = client.list_media(drama_id=drama_id, work_id=None if drama_id else str(c.id), cursor=cursor)
        except Exception as e:  # noqa: BLE001 - report, the scheduler retries
            return {"status": "failed", "error": str(e)[:300], "upserted": n}
        for item in page.get("items") or []:
            try:
                asset_upserted(db, {**item, "canonical_work_id": item.get("canonical_work_id") or str(c.id)})
                n += 1
            except ValidationFailed:
                continue
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return {"status": "ok", "upserted": n}


# ---------------------------------------------------------------- interim assets (until Drama's library exists)


def add_interim(db: Session, c: ContentCluster, data: bytes, *, adapter: str, by: str, page_url: str | None = None,
                original_url: str | None = None, kind: str = "unknown", caption: str | None = None,
                rights: dict | None = None, characters: list | None = None) -> MediaRef:
    if kind not in MEDIA_KINDS:
        raise ValidationFailed("unknown kind", code="invalid_kind")
    info = imaging.inspect(data)
    dup = db.scalar(select(MediaRef).where(MediaRef.sha256 == info["sha256"],
                                           or_(MediaRef.cluster_id == c.id, MediaRef.cluster_id.is_(None))))
    if dup is not None:
        return dup  # same bytes: reuse the existing reference, never a second copy
    d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.cluster_id == c.id,
                                                DramaAdaptation.match_status == "confirmed"))
    ref = MediaRef(id=uuid.uuid4(), media_asset_id=f"fx-{uuid.uuid4()}", origin="interim",
                   drama_id=d.external_ref if d else None, cluster_id=c.id, novel_id=c.novel_id, kind=kind,
                   caption=caption, characters=list(characters or []), width=info["width"], height=info["height"],
                   bytes=info["bytes"], sha256=info["sha256"], phash=info["phash"],
                   source={"adapter": adapter, "page_url": page_url, "original_url": original_url,
                           "discovered_at": utcnow().isoformat(), "added_by": by},
                   rights=_clean_rights(rights), lifecycle="discovered", quality={}, analysis_version=0,
                   storage_key=imaging.store(data, info["format"] or "bin"))
    db.add(ref)
    db.flush()
    apply_quality(db, ref, imaging.technical_quality(info, settings_store.get(db, "illustration_quality_rules") or {}))
    if dedupe(db, ref) is None:
        outbox.emit(db, "media.asset.contributed", "media_ref", ref.id, contribution(ref))
    audit.record(db, audit.Actor.system(by), "illustration.media_added", "media_ref", str(ref.id),
                 {"adapter": adapter, "page_url": page_url, "kind": kind})
    return ref


def contribution(ref: MediaRef) -> dict:
    return {"media_asset_id": ref.media_asset_id, "drama_id": ref.drama_id,
            "canonical_work_id": str(ref.cluster_id) if ref.cluster_id else None, "kind": ref.kind,
            "caption": ref.caption, "characters": ref.characters, "width": ref.width, "height": ref.height,
            "sha256": ref.sha256, "phash": ref.phash, "source": ref.source, "rights": ref.rights,
            "watermark": ref.watermark, "download_path": f"/internal/v1/media/{ref.media_asset_id}/file"}


def add_from_url(db: Session, c: ContentCluster, url: str, *, by: str, page_url: str | None = None, **kw) -> MediaRef:
    """Editor-provided image URL, fetched through the safe fetcher (robots.txt, public hosts only)."""
    from app.services.sources.fetcher import SafeFetcher

    host = urlsplit(url).hostname
    if not host:
        raise ValidationFailed("bad URL", code="bad_url")
    with SafeFetcher(domain=host, rate_limit_per_minute=10) as f:
        res = f.get(url)
    if res.status != 200 or not res.content_bytes:
        raise FactoryError(f"image fetch answered {res.status}", code="fetch_failed")
    return add_interim(db, c, res.content_bytes, adapter="manual", by=by, page_url=page_url, original_url=url, **kw)


def scan_official_gallery(db: Session, c: ContentCluster, page_url: str, *, by: str, limit: int = 40,
                          image_hosts: list[str] | None = None, rights: dict | None = None) -> dict:
    """Read the images of an official gallery page an editor named (same host or the hosts they list)."""
    from bs4 import BeautifulSoup

    from app.services.sources.fetcher import SafeFetcher

    src = sources.source(db, "official_gallery")
    if not src or not src["usable"]:
        raise ValidationFailed("official_gallery source is disabled", code="source_disabled")
    req = VisualSearchRequest(id=uuid.uuid4(), cluster_id=c.id, purpose="collection", adapter="official_gallery",
                              queries=[page_url], status="sent", created_by=by, sent_at=utcnow())
    db.add(req)
    host = urlsplit(page_url).hostname or ""
    hosts = [host, *(image_hosts or [])]
    added, errors = 0, []
    with SafeFetcher(domain=host, extra_domains=image_hosts or [], rate_limit_per_minute=20) as f:
        page = f.get(page_url)
        if page.status != 200:
            req.status, req.error = "failed", f"page answered {page.status}"
            return {"request_id": str(req.id), "added": 0, "error": req.error}
        soup = BeautifulSoup(page.text, "lxml")
        urls = []
        for img in soup.find_all("img"):
            u = img.get("data-src") or img.get("data-original") or img.get("src")
            if u and not u.startswith("data:"):
                full = urljoin(page.final_url or page_url, u)
                if (urlsplit(full).hostname or "") in hosts:
                    urls.append(full)
        urls = list(dict.fromkeys(urls))[: min(limit, int(src.get("daily_limit") or limit))]
        req.found = len(urls)
        for u in urls:
            try:
                res = f.get(u)
                if res.status == 200 and res.content_bytes:
                    before = db.scalar(select(MediaRef.id).where(MediaRef.sha256 == imaging.sha256(res.content_bytes)))
                    add_interim(db, c, res.content_bytes, adapter="official_gallery", by=by, page_url=page_url,
                                original_url=u, rights=rights)
                    added += int(before is None)
            except FactoryError as e:
                errors.append(f"{u}: {e.code}")
    req.status, req.completed_at, req.new_assets = "completed", utcnow(), added
    req.error = "; ".join(errors)[:1000] or None
    return {"request_id": str(req.id), "found": req.found, "added": added, "errors": errors[:10]}


# ---------------------------------------------------------------- views


def image_url(db: Session, ref: MediaRef) -> str | None:
    """A URL a multimodal model (or the admin) can open: Drama's signed URL, or our own file as a data URL."""
    if ref.storage_key:
        p = imaging.path_of(ref.storage_key)
        if p.exists():
            return imaging.data_url(p.read_bytes(), p.suffix.lstrip(".") or "png")
        return None
    if ref.origin == "drama":
        from app.services.adaptation.integration import DramaClient

        client = DramaClient.from_settings()
        if client is not None:
            try:
                return client.media_download_url(ref.media_asset_id).get("url")
            except Exception:  # noqa: BLE001
                return None
    return None


def public(ref: MediaRef, use: str = "web_reading") -> dict:
    ok, why = rights_ok(ref, use)
    return {"id": str(ref.id), "media_asset_id": ref.media_asset_id, "origin": ref.origin, "drama_id": ref.drama_id,
            "work_id": str(ref.cluster_id) if ref.cluster_id else None, "kind": ref.kind, "caption": ref.caption,
            "characters": ref.characters, "width": ref.width, "height": ref.height, "lifecycle": ref.lifecycle,
            "quality": ref.quality, "duplicate_of": str(ref.duplicate_of_id) if ref.duplicate_of_id else None,
            "rights": ref.rights, "rights_ok": ok, "rights_reason": why, "watermark": ref.watermark,
            "source": ref.source, "analysis": ref.analysis, "analysis_source": ref.analysis_source,
            "analyzed_at": ref.analyzed_at.isoformat() if ref.analyzed_at else None,
            "has_embedding": ref.embedding is not None,
            "preview": f"/api/v1/illustration/media/{ref.id}/file" if ref.storage_key else ref.preview_url,
            "generation": ref.generation, "error": ref.error}


def set_rights(db: Session, ref: MediaRef, rights: dict, by: str) -> MediaRef:
    """Editor records the permission (or its absence) for an interim/drama asset."""
    ref.rights = _clean_rights({**(ref.rights or {}), **rights})
    audit.record(db, audit.Actor.system(by), "illustration.rights_set", "media_ref", str(ref.id), {"status": ref.rights["status"]})
    ok, why = rights_ok(ref, settings_store.get(db, "illustration_use") or "web_reading")
    if not ok:
        _withdraw(db, ref, f"rights set: {why}")
    return ref
