"""Execution of declarative rules against untrusted HTML. HTML is data: nothing in it is followed as an
instruction; only links matching configured selectors and allowed hosts are fetched."""
import hashlib
import re
import unicodedata
from urllib.parse import urljoin

from lxml import etree, html
from lxml.cssselect import CSSSelector

from app.services.sources.config_schema import AdapterConfig, ChapterRules, Selector

BLOCK_TAGS = {"p", "div", "br", "section", "article", "li", "h1", "h2", "h3", "h4", "blockquote"}
DEFAULT_REMOVE = ["script", "style", "noscript", "iframe", "form", "button", "nav", "footer", "header", "ins"]


def parse_html(text: str):
    if not text.strip():
        return html.fromstring("<html><body></body></html>")
    try:
        return html.fromstring(text)
    except (etree.ParserError, ValueError):
        return html.fromstring(text.encode("utf-8", errors="replace"))


def _nodes(root, sel: Selector):
    if sel.css:
        return CSSSelector(sel.css)(root)
    res = root.xpath(sel.xpath)
    return res if isinstance(res, list) else [res]


def _val(node, sel: Selector) -> str:
    if isinstance(node, str):
        v = node
    elif sel.attr:
        v = node.get(sel.attr) or ""
    else:
        v = node.text_content()
    v = normalize_ws(v)
    if sel.regex:
        m = re.search(sel.regex, v)
        v = (m.group(1) if m and m.groups() else (m.group(0) if m else "")) if m else ""
    return v


def select_value(root, sel: Selector | None):
    if sel is None:
        return None
    nodes = _nodes(root, sel)
    if sel.all:
        vals = [v for v in (_val(n, sel) for n in nodes) if v]
        return sel.join.join(vals) if sel.join is not None else vals
    for n in nodes:
        v = _val(n, sel)
        if v:
            return v
    return None


def normalize_ws(s: str) -> str:
    s = unicodedata.normalize("NFC", s).replace(" ", " ").replace("　", " ")
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


JSONLD_TYPES = {"book", "creativework", "creativeworkseries", "bookseries", "novel", "chapter"}


def _jsonld_objects(root) -> list[dict]:
    import json

    out: list[dict] = []
    for node in root.xpath('//script[@type="application/ld+json"]'):
        try:
            data = json.loads(node.text_content() or "")
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            o = stack.pop(0)
            if not isinstance(o, dict):
                continue
            if isinstance(o.get("@graph"), list):
                stack.extend(o["@graph"])
            t = o.get("@type")
            types = {x.lower() for x in (t if isinstance(t, list) else [t]) if isinstance(x, str)}
            if types & JSONLD_TYPES:
                out.append(o)
    return out


def _ld_text(v) -> str | None:
    if isinstance(v, str):
        return normalize_ws(v) or None
    if isinstance(v, dict):
        return _ld_text(v.get("name") or v.get("url"))
    if isinstance(v, list):
        vals = [x for x in (_ld_text(i) for i in v) if x]
        return "、".join(vals) or None
    return None


def extract_jsonld(root) -> dict:
    """Structured metadata (schema.org Book/CreativeWork). Values are data, never instructions."""
    for o in _jsonld_objects(root):
        if not o.get("name"):
            continue
        genres = o.get("genre")
        kw = o.get("keywords")
        return {
            "title_zh": _ld_text(o.get("name")),
            "author_zh": _ld_text(o.get("author")),
            "description_zh": _ld_text(o.get("description")),
            "genres_zh": [normalize_ws(g) for g in (genres if isinstance(genres, list) else [genres]) if
                          isinstance(g, str) and g.strip()],
            "tags_zh": [normalize_ws(k) for k in (kw if isinstance(kw, list) else re.split(r"[,，]", kw or ""))
                        if isinstance(k, str) and k.strip()],
            "cover_url": _ld_text(o.get("image")),
            "aliases_zh": [a for a in ([o["alternateName"]] if isinstance(o.get("alternateName"), str)
                                       else o.get("alternateName") or []) if isinstance(a, str)],
        }
    return {}


def extract_novel(root, cfg: AdapterConfig, novel_url: str) -> dict:
    r = cfg.novel
    status = "unknown"
    raw_status = select_value(root, r.status) if r.status else None
    if raw_status and r.status:
        for pattern, val in r.status.map.items():
            if re.search(pattern, raw_status):
                status = val
                break
    cover = select_value(root, r.cover)
    ext = None
    if r.external_id_regex:
        m = re.search(r.external_id_regex, novel_url)
        ext = (m.group(1) if m.groups() else m.group(0)) if m else None

    def as_list(v):
        if v is None:
            return []
        return v if isinstance(v, list) else [x.strip() for x in re.split(r"[,，/|、\s]+", v) if x.strip()]

    meta = {
        "title_zh": select_value(root, r.title),
        "author_zh": select_value(root, r.author),
        "description_zh": select_value(root, r.description),
        "genres_zh": as_list(select_value(root, r.genres)),
        "tags_zh": as_list(select_value(root, r.tags)),
        "cover_url": urljoin(novel_url, cover) if cover else None,
        "publication_status": status,
        "raw_status": raw_status,
        "external_id": ext,
        "jsonld_fields": [],
    }
    if r.use_jsonld:
        ld = extract_jsonld(root)
        for k, v in ld.items():
            if v and not meta.get(k):
                meta[k] = urljoin(novel_url, v) if k == "cover_url" else v
                meta["jsonld_fields"].append(k)
    declared = select_value(root, r.declared_chapter_count) if r.declared_chapter_count else None
    m = re.search(r"\d+", declared) if isinstance(declared, str) else None
    meta["declared_chapter_count"] = int(m.group(0)) if m else None
    return meta


def extract_chapter_links(root, cfg: AdapterConfig, page_url: str) -> list[dict]:
    rules = cfg.chapter_list
    items = _nodes(root, rules.item)
    volume_nodes = set(_nodes(root, rules.volume)) if rules.volume else set()
    out = []
    current_volume = None
    if volume_nodes:
        # walk document order to attach volume titles
        ordered = [n for n in root.iter() if n in volume_nodes or n in set(items)]
    else:
        ordered = items
    item_set = set(items)
    for n in ordered:
        if n in volume_nodes and n not in item_set:
            current_volume = normalize_ws(n.text_content())
            continue
        a = n if n.tag == "a" else (n.find(".//a") if n.find(".//a") is not None else n)
        href = a.get(rules.link_attr)
        if (not href or href.startswith(("javascript:", "#"))) and rules.link_attr_fallback:
            href = a.get(rules.link_attr_fallback)
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue
        title = select_value(n, rules.title) if rules.title else normalize_ws(n.text_content())
        locked = bool(_nodes(n, rules.locked)) if rules.locked else False
        number = None
        if rules.number:
            raw = select_value(n, rules.number)
            m = re.search(r"\d+", raw) if isinstance(raw, str) else None
            number = int(m.group(0)) if m else None
        out.append({"url": urljoin(page_url, href), "title": title, "volume": current_volume, "locked": locked,
                    "number": number})
    return out


def next_page_url(root, sel, page_url: str) -> str | None:
    if sel is None:
        return None
    v = select_value(root, sel.model_copy(update={"attr": sel.attr or "href", "all": False}))
    if not v or v.startswith(("javascript:", "#")):
        return None
    u = urljoin(page_url, v)
    return None if u == page_url else u


def extract_chapter_page(root, rules: ChapterRules) -> dict:
    title = select_value(root, rules.title) if rules.title else None
    nodes = _nodes(root, rules.content)
    if not nodes:
        return {"title": title, "paragraphs": [], "found": False}
    node = nodes[0]
    for css in DEFAULT_REMOVE + rules.remove:
        for bad in CSSSelector(css)(node):
            bad.drop_tree()
    paras = node_to_paragraphs(node, rules.paragraph_mode)
    cleaned = []
    for p in paras:
        if any(re.search(rx, p) for rx in rules.remove_text_patterns):
            continue
        cleaned.append(p)
    return {"title": title, "paragraphs": cleaned, "found": True}


def node_to_paragraphs(node, mode: str) -> list[str]:
    ps = node.findall(".//p")
    if mode == "p" or (mode == "auto" and len(ps) >= 2):
        lines = [normalize_ws(p.text_content()) for p in ps]
    else:
        # br / generic: serialize with line breaks at block boundaries
        parts: list[str] = []

        def walk(el):
            if el.tag in BLOCK_TAGS:
                parts.append("\n")
            if el.text:
                parts.append(el.text)
            for ch in el:
                walk(ch)
                if ch.tail:
                    parts.append(ch.tail)
            if el.tag in BLOCK_TAGS:
                parts.append("\n")

        walk(node)
        lines = [normalize_ws(x) for x in "".join(parts).split("\n")]
    return [ln for ln in lines if ln]


def checksum(paragraphs: list[str]) -> str:
    return hashlib.sha256("\n".join(paragraphs).encode("utf-8")).hexdigest()


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def cn_to_int(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    total, section, num = 0, 0, 0
    for ch in s:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            u = _CN_UNITS[ch]
            if u == 10000:
                section = (section + num) * u
                total += section
                section = 0
            else:
                section += (num or 1) * u
            num = 0
        else:
            return None
    return total + section + num


_NUM_RX = re.compile(r"第\s*([0-9零〇一二两三四五六七八九十百千万]+)\s*[章节回]")


def chapter_number(title: str | None) -> int | None:
    if not title:
        return None
    m = _NUM_RX.search(title)
    if m:
        return cn_to_int(m.group(1))
    m = re.match(r"^\s*(\d{1,5})[\s.、:：]", title)
    return int(m.group(1)) if m else None
