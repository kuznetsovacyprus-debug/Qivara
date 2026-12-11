"""Fallback channel: import an authorised TXT or EPUB file as a novel's original text."""
import io
import re
import uuid
import zipfile
from xml.etree import ElementTree as ET  # noqa: S405 - parsing local EPUB metadata, no entities resolved

from bs4 import BeautifulSoup
from charset_normalizer import from_bytes
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.models import Novel, SourceChapter
from app.models.base import utcnow
from app.services.sources.extract import chapter_number, checksum, normalize_ws

HEADING = re.compile(r"^\s*(第\s*[0-9零〇一二两三四五六七八九十百千万]+\s*[章节回][^\n]{0,40})\s*$", re.M)
MAX_FILE = 50_000_000


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    best = from_bytes(data).best()
    if best is None:
        raise ValidationFailed("Cannot detect text encoding")
    return str(best)


def split_txt(text: str) -> list[tuple[str, list[str]]]:
    matches = list(HEADING.finditer(text))
    if not matches:
        raise ValidationFailed("No chapter headings (第N章) found in text file")
    chapters = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end]
        paras = [normalize_ws(x) for x in body.splitlines()]
        chapters.append((normalize_ws(m.group(1)), [p for p in paras if p]))
    return chapters


def split_epub(data: bytes) -> tuple[dict, list[tuple[str, list[str]]]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValidationFailed("Not a valid EPUB (zip) file") from e
    if sum(i.file_size for i in z.infolist()) > 10 * MAX_FILE:
        raise ValidationFailed("EPUB too large when uncompressed")
    container = ET.fromstring(z.read("META-INF/container.xml"))  # noqa: S314
    ns = {"c": "urn:oasis:names:tc:opendocument:xmlns:container"}
    opf_path = container.find(".//c:rootfile", ns).get("full-path")
    opf = ET.fromstring(z.read(opf_path))  # noqa: S314
    o = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}
    meta = {
        "title_zh": (opf.findtext(".//dc:title", default="", namespaces=o) or "").strip() or None,
        "author_zh": (opf.findtext(".//dc:creator", default="", namespaces=o) or "").strip() or None,
        "description_zh": (opf.findtext(".//dc:description", default="", namespaces=o) or "").strip() or None,
    }
    base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
    manifest = {i.get("id"): i.get("href") for i in opf.findall(".//opf:manifest/opf:item", o)}
    chapters = []
    for ref in opf.findall(".//opf:spine/opf:itemref", o):
        href = manifest.get(ref.get("idref"))
        if not href:
            continue
        soup = BeautifulSoup(z.read(base + href), "lxml")
        for t in soup(["script", "style"]):
            t.decompose()
        heading = soup.find(["h1", "h2", "h3"])
        title = normalize_ws(heading.get_text()) if heading else None
        if heading:
            heading.decompose()
        paras = [normalize_ws(p.get_text()) for p in soup.find_all("p")]
        paras = [p for p in paras if p]
        if not paras or not title:
            continue
        chapters.append((title, paras))
    if not chapters:
        raise ValidationFailed("EPUB contains no chapters with headings and paragraphs")
    return meta, chapters


def split_json(data: bytes) -> tuple[dict, list[tuple[str, list[str]]]]:
    """Authorized JSON feed: {"title_zh", "author_zh", "description_zh"?, "aliases_zh"?, "external_id"?,
    "chapters": [{"title": str, "paragraphs": [str]} | {"title": str, "text": str}, ...]}"""
    import json

    try:
        doc = json.loads(decode_text(data))
    except ValueError as e:
        raise ValidationFailed(f"Invalid JSON: {e}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("chapters"), list) or not doc["chapters"]:
        raise ValidationFailed("JSON must be an object with a non-empty 'chapters' list")
    chapters = []
    for i, c in enumerate(doc["chapters"], start=1):
        if not isinstance(c, dict) or not isinstance(c.get("title"), str) or not c["title"].strip():
            raise ValidationFailed(f"Chapter {i}: 'title' is required")
        if isinstance(c.get("paragraphs"), list):
            raw = c["paragraphs"]
            if not all(isinstance(p, str) for p in raw):
                raise ValidationFailed(f"Chapter {i}: paragraphs must be strings")
        elif isinstance(c.get("text"), str):
            raw = c["text"].splitlines()
        else:
            raise ValidationFailed(f"Chapter {i}: 'paragraphs' or 'text' is required")
        paras = [p for p in (normalize_ws(x) for x in raw) if p]
        if not paras:
            raise ValidationFailed(f"Chapter {i} has no text")  # never invent missing text
        chapters.append((normalize_ws(c["title"]), paras))
    meta = {k: doc.get(k) for k in ("title_zh", "author_zh", "description_zh", "external_id")
            if isinstance(doc.get(k), str)}
    if isinstance(doc.get("aliases_zh"), list):
        meta["aliases_zh"] = [a for a in doc["aliases_zh"] if isinstance(a, str)]
    return meta, chapters


def import_file(db: Session, *, filename: str, data: bytes, novel_id=None, added_by: str, evidence_ref: str | None,
                title_zh: str | None = None, author_zh: str | None = None) -> dict:
    """Import an authorized TXT/EPUB/JSON file. `evidence_ref` (licence, contract, written permission) is required.

    Idempotent: chapters are matched by position; identical text creates no revision and no event.
    """
    import hashlib

    from app.models import ImportRun
    from app.services.sources.revisions import create_revision, emit_chapter_event

    if not (evidence_ref or "").strip():
        raise ValidationFailed("evidence_ref is required: reference the licence, contract or written permission "
                               "that authorizes importing this file", code="evidence_required")
    if len(data) > MAX_FILE:
        raise ValidationFailed("File too large")
    meta: dict = {}
    low = filename.lower()
    if low.endswith(".epub"):
        meta, chapters = split_epub(data)
    elif low.endswith(".txt"):
        chapters = split_txt(decode_text(data))
    elif low.endswith(".json"):
        meta, chapters = split_json(data)
    else:
        raise ValidationFailed("Only .txt, .epub and .json are supported")
    file_sha = hashlib.sha256(data).hexdigest()
    provenance = {"kind": "file", "filename": filename, "sha256": file_sha, "evidence_ref": evidence_ref.strip(),
                  "imported_by": added_by, "imported_at": utcnow().isoformat()}
    if novel_id:
        novel = db.get(Novel, novel_id)
        if novel is None:
            raise ValidationFailed("Novel not found")
    else:
        novel = Novel(id=uuid.uuid4(), title_zh=title_zh or meta.get("title_zh") or filename,
                      author_zh=author_zh or meta.get("author_zh"), description_zh=meta.get("description_zh"),
                      external_id=meta.get("external_id"), aliases_zh=meta.get("aliases_zh") or [],
                      added_by=added_by, import_status="importing", source_url=None)
        db.add(novel)
        db.flush()
    hist = list((novel.provenance or {}).get("files", []))
    hist.append(provenance)
    novel.provenance = {**(novel.provenance or {}), "kind": (novel.provenance or {}).get("kind", "file"),
                        "files": hist[-20:]}
    existing = {c.sequence: c for c in db.scalars(select(SourceChapter).where(SourceChapter.novel_id == novel.id))}
    created = modified = unchanged = 0
    for seq, (title, paras) in enumerate(chapters, start=1):
        digest = checksum(paras)
        ch = existing.get(seq)
        if ch is None:
            ch = SourceChapter(id=uuid.uuid4(), novel_id=novel.id, sequence=seq, chapter_number=chapter_number(title),
                               source_url=f"file://{filename}#{seq}", title_zh=title, status="pending",
                               order_key=f"{seq:08d}")
            db.add(ch)
            db.flush()
        if ch.checksum == digest:
            unchanged += 1
            continue
        reason = "manual_import" if ch.current_revision == 0 else "source_modified"
        rev = create_revision(db, ch, paragraphs=paras, title=title, reason=reason, source_urls=[ch.source_url],
                              evidence=provenance, raw_sha256=file_sha)
        ch.status, ch.fetched_at, ch.page_count, ch.title_zh = "fetched", utcnow(), 1, title
        ch.anomalies = []
        db.flush()
        emit_chapter_event(db, ch, rev)
        if reason == "manual_import":
            created += 1
        else:
            modified += 1
    novel.chapter_count = max(len(chapters), novel.chapter_count or 0)
    novel.import_status = "ready"
    counts = {"chapters": len(chapters), "created": created, "modified": modified, "unchanged": unchanged}
    run = ImportRun(novel_id=novel.id, source_id=None, mode="all", status="completed", requested_by=added_by,
                    estimate={"chapters_to_import": len(chapters), "basis": "file"}, counts=counts,
                    finished_at=utcnow())
    db.add(run)
    db.flush()
    return {"novel_id": str(novel.id), "import_run_id": str(run.id), **counts}
