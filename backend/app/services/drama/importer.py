"""Drama list import: TXT / CSV / JSON / manual entry. Idempotent, exact identity, never merges by similarity.

Identity, in order:
1. tmdb_id when given (unique in the catalog);
2. import_key = country|type|exact normalized title|year (see normalize.import_key).
A row whose title matches an existing drama only approximately creates a new drama: similar is not same.
Existing values are never overwritten by a different import value; the conflict is recorded for review.
"""
import csv
import hashlib
import io
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import Drama, DramaImportJob
from app.models.drama import DRAMA_STATUSES, DRAMA_TYPES
from app.services import audit
from app.services.audit import Actor
from app.services.drama.normalize import import_key, norm_title, strip_numbering

MAX_ROWS = 5000
FIELDS = ("title_ru", "title_en", "title_original", "drama_type", "country", "year", "tmdb_id", "episode_count",
          "status", "genres", "alt_titles", "imdb", "kinopoisk", "mdl")


def _decode(content: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1251"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValidationFailed("file is not UTF-8/UTF-16/CP1251 text", code="encoding")


def detect_format(filename: str | None, text: str) -> str:
    name = (filename or "").lower()
    for ext in ("csv", "json", "txt"):
        if name.endswith("." + ext):
            return ext
    s = text.lstrip()
    return "json" if s.startswith(("[", "{")) else "txt"


def parse_txt(text: str, title_field: str) -> list[dict]:
    """One title per line. Numbered lines ("1. Title") win over free text, so headers/notes are skipped.
    Optional attributes after '|': `Title | year=2026 | tmdb=12345 | type=short | en=English title`."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    numbered = [ln for ln in lines if strip_numbering(ln) != ln]
    rows = []
    for ln in numbered or lines:
        parts = [p.strip() for p in strip_numbering(ln).split("|")]
        row: dict = {title_field: parts[0]}
        for p in parts[1:]:
            if "=" in p:
                k, v = (x.strip() for x in p.split("=", 1))
                k = {"tmdb": "tmdb_id", "type": "drama_type", "en": "title_en", "ru": "title_ru",
                     "original": "title_original", "zh": "title_original", "ko": "title_original",
                     "episodes": "episode_count"}.get(k, k)
                row[k] = v
        rows.append(row)
    return rows


def parse_csv(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationFailed("CSV has no header row", code="csv_header")
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]


def parse_json(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValidationFailed(f"invalid JSON: {e}", code="json_invalid") from e
    if isinstance(data, dict):
        data = data.get("items", [])
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise ValidationFailed("JSON must be a list of objects or {\"items\": [...]}", code="json_shape")
    return data


def _int(v, field: str, lo: int, hi: int) -> int | None:
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except ValueError as e:
        raise ValidationFailed(f"{field} must be an integer", code="row_invalid") from e
    if not lo <= n <= hi:
        raise ValidationFailed(f"{field} out of range", code="row_invalid")
    return n


def _list(v) -> list[str]:
    if v in (None, ""):
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(";") if x.strip()]


def clean_row(raw: dict, defaults: dict) -> dict:
    r = {k: raw.get(k) for k in FIELDS if raw.get(k) not in (None, "")}
    for k in ("title_ru", "title_en", "title_original"):
        if k in r:
            r[k] = str(r[k]).strip()[:500]
    if not any(r.get(k) for k in ("title_ru", "title_en", "title_original")):
        raise ValidationFailed("row has no title", code="row_no_title")
    dtype = str(r.get("drama_type") or defaults.get("drama_type") or "long").lower()
    if dtype not in DRAMA_TYPES:
        raise ValidationFailed(f"drama_type must be one of {DRAMA_TYPES}", code="row_invalid")
    country = str(r.get("country") or defaults.get("country") or "CN").upper()
    if len(country) != 2 or not country.isalpha():
        raise ValidationFailed("country must be an ISO 3166-1 alpha-2 code", code="row_invalid")
    status = str(r.get("status") or "unknown").lower()
    if status not in DRAMA_STATUSES:
        raise ValidationFailed(f"status must be one of {DRAMA_STATUSES}", code="row_invalid")
    year = _int(r.get("year", defaults.get("year")), "year", 1950, 2100)
    ext = {k: str(r[k]).strip() for k in ("imdb", "kinopoisk", "mdl") if r.get(k)}
    return {"title_ru": r.get("title_ru"), "title_en": r.get("title_en"), "title_original": r.get("title_original"),
            "drama_type": dtype, "country": country, "year": year,
            "year_verified": bool(defaults.get("year_verified", False)),  # verified only by an explicit decision
            "tmdb_id": _int(r.get("tmdb_id"), "tmdb_id", 1, 10**9),
            "episode_count": _int(r.get("episode_count"), "episode_count", 1, 10000),
            "status": status, "genres": _list(r.get("genres")), "alt_titles": _list(r.get("alt_titles")),
            "external_ids": ext}


def key_title(row: dict) -> str:
    return row.get("title_ru") or row.get("title_en") or row.get("title_original")


def upsert(db: Session, row: dict, origin: str) -> tuple[Drama, str]:
    """Returns (drama, created|updated|unchanged). Raises ValidationFailed on an identity conflict."""
    key = import_key(row["country"], row["drama_type"], key_title(row), row["year"])
    by_key = db.scalar(select(Drama).where(Drama.import_key == key))
    by_tmdb = db.scalar(select(Drama).where(Drama.tmdb_id == row["tmdb_id"])) if row["tmdb_id"] else None
    if by_key and by_tmdb and by_key.id != by_tmdb.id:
        raise ValidationFailed(f"tmdb_id {row['tmdb_id']} belongs to another drama than this title/year",
                               code="identity_conflict")
    if by_key and by_key.tmdb_id and row["tmdb_id"] and by_key.tmdb_id != row["tmdb_id"]:
        raise ValidationFailed(f"drama already has tmdb_id {by_key.tmdb_id}, row says {row['tmdb_id']}",
                               code="identity_conflict")
    d = by_tmdb or by_key
    if d is None:
        d = Drama(import_key=key, drama_type=row["drama_type"], country=row["country"], year=row["year"],
                  year_verified=row["year_verified"], status=row["status"], title_ru=row["title_ru"],
                  title_en=row["title_en"], title_original=row["title_original"], alt_titles=row["alt_titles"],
                  tmdb_id=row["tmdb_id"], external_ids=row["external_ids"], genres=row["genres"],
                  episode_count=row["episode_count"], episode_count_source="import" if row["episode_count"] else None,
                  origin=origin[:100], synopsis={}, poster_provenance={}, review_notes=[])
        db.add(d)
        db.flush()
        _emit(db, "drama.imported", d, origin)
        return d, "created"
    changed = False
    notes = list(d.review_notes or [])
    for f in ("title_ru", "title_en", "title_original", "tmdb_id", "episode_count"):
        new, old = row.get(f), getattr(d, f)
        if new in (None, ""):
            continue
        if old in (None, ""):
            setattr(d, f, new)
            if f == "episode_count":
                d.episode_count_source = "import"
            changed = True
        elif old != new and not (f.startswith("title_") and norm_title(old) == norm_title(new)):
            note = {"field": f, "existing": old, "import": new, "origin": origin}
            if note not in notes:
                notes.append(note)
                d.needs_review = True
                changed = True
    ext = dict(d.external_ids or {})
    for k, v in row["external_ids"].items():
        if k not in ext:
            ext[k] = v
            changed = True
    d.external_ids = ext
    for f in ("alt_titles", "genres"):
        merged = list(dict.fromkeys([*(getattr(d, f) or []), *row[f]]))
        if merged != (getattr(d, f) or []):
            setattr(d, f, merged)
            changed = True
    d.review_notes = notes
    if changed:
        _emit(db, "drama.metadata.updated", d, origin)
    return d, "updated" if changed else "unchanged"


def _emit(db: Session, event_type: str, d: Drama, origin: str) -> None:
    """Qivara Core: a new or changed catalog entry starts the search for its literary source (outbox event)."""
    from app.services.qcore import events

    events.emit(db, event_type, "drama", d.id, {"drama_id": str(d.id), "title_original": d.title_original,
                                                "title_en": d.title_en, "title_ru": d.title_ru, "tmdb_id": d.tmdb_id,
                                                "drama_type": d.drama_type, "origin": origin[:100]})


def run_import(db: Session, content: bytes, filename: str | None, actor: Actor, defaults: dict | None = None,
               fmt: str | None = None) -> DramaImportJob:
    defaults = dict(defaults or {})
    text = _decode(content)
    fmt = fmt or detect_format(filename, text)
    title_field = defaults.get("title_field", "title_ru")
    if title_field not in ("title_ru", "title_en", "title_original"):
        raise ValidationFailed("title_field must be title_ru, title_en or title_original", code="bad_defaults")
    rows = {"txt": lambda: parse_txt(text, title_field), "csv": lambda: parse_csv(text),
            "json": lambda: parse_json(text)}.get(fmt, lambda: (_ for _ in ()).throw(
                ValidationFailed("format must be txt, csv or json", code="format")))()
    if len(rows) > MAX_ROWS:
        raise ValidationFailed(f"too many rows ({len(rows)} > {MAX_ROWS})", code="too_many_rows")
    origin = defaults.get("origin") or f"import:{(filename or fmt)[:80]}"
    job = DramaImportJob(filename=(filename or None) and filename[:300], file_format=fmt,
                         content_sha256=hashlib.sha256(content).hexdigest(), defaults=defaults, total=len(rows),
                         errors=[], drama_ids=[], created_by=actor.label)
    db.add(job)
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    ids, errors = [], []
    for i, raw in enumerate(rows, 1):
        try:
            with db.begin_nested():
                d, res = upsert(db, clean_row(raw, defaults), origin)
            counts[res] += 1
            if str(d.id) not in ids:
                ids.append(str(d.id))
        except ValidationFailed as e:
            errors.append({"row": i, "code": e.code, "error": str(e), "title": str(
                raw.get("title_ru") or raw.get("title_en") or raw.get("title_original") or "")[:200]})
    job.created, job.updated, job.unchanged = counts["created"], counts["updated"], counts["unchanged"]
    job.errors, job.drama_ids = errors, ids
    db.flush()
    audit.record(db, actor, "drama.import", "drama_import_job", job.id,
                 {"format": fmt, "rows": len(rows), **counts, "errors": len(errors)})
    return job
