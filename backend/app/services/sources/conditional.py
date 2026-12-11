"""Conditional re-checks (ETag / Last-Modified): pages the source reports unchanged are not downloaded again."""
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FetchValidator
from app.models.base import utcnow
from app.services.sources.fetcher import FetchResult, SafeFetcher


def _sha(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def lookup(db: Session, source_id, url: str) -> FetchValidator | None:
    return db.scalar(select(FetchValidator).where(FetchValidator.source_id == source_id,
                                                  FetchValidator.url_sha256 == _sha(url)))


def remember(db: Session, source_id, adapter_version: int | None, results: list[FetchResult]) -> None:
    for r in results:
        if not (r.etag or r.last_modified):
            continue
        v = lookup(db, source_id, r.url)
        if v is None:
            v = FetchValidator(source_id=source_id, url_sha256=_sha(r.url), url=r.url[:1000], not_modified_count=0)
            db.add(v)
        v.etag, v.last_modified = r.etag, r.last_modified
        v.content_sha256 = hashlib.sha256(r.content_bytes).hexdigest() if r.content_bytes else v.content_sha256
        v.adapter_version, v.checked_at = adapter_version, utcnow()
    db.flush()


def all_not_modified(db: Session, fetcher: SafeFetcher, source_id, adapter_version: int | None,
                     urls: list[str]) -> bool:
    """True only if every URL has validators from the same adapter version and the source answers 304 for all.
    Stops at the first changed page (the caller then does a normal full fetch)."""
    if not urls:
        return False
    vals = [lookup(db, source_id, u) for u in urls]
    if any(v is None or v.adapter_version != adapter_version for v in vals):
        return False
    for u, v in zip(urls, vals, strict=True):
        res = fetcher.get(u, validators={"etag": v.etag, "last_modified": v.last_modified})
        if not res.not_modified:
            return False
        v.checked_at = utcnow()
        v.not_modified_count += 1
    return True
