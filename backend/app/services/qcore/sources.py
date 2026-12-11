"""Metadata source adapters for literary-source discovery (spec §5).

Pluggable: every adapter declares how access is permitted. Only adapters with an open API (or a key the owner
configured) make network calls; catalogs whose terms forbid automated access are `manual_only`: an operator
pastes the page URL and the relevant text as evidence, and the text goes through the same AI extraction.
Nothing here scrapes, bypasses a login, a CAPTCHA or robots.txt.

| adapter          | access        | why                                                                    |
|------------------|---------------|------------------------------------------------------------------------|
| wikidata         | open_api      | SPARQL endpoint, CC0 data; P144 "based on", P50 author, P4983 TMDB id   |
| web_search       | requires_key  | search API (Brave Search API format), key in env QC_SEARCH_API_KEY      |
| baidu_baike      | manual_only   | no public content API; crawling not permitted                           |
| douban           | manual_only   | public API closed                                                       |
| mydramalist      | manual_only   | API closed (private beta), ToS forbids scraping                         |
| novelupdates     | manual_only   | ToS forbids scraping                                                     |
| jjwxc / qidian   | manual_only   | no public API                                                            |
| official_platform| manual_only   | iQIYI / Tencent Video / Youku / Mango TV pages: no open metadata API     |
"""
import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import MetadataCache
from app.models.base import utcnow
from app.services import settings_store
from app.services.qcore import costs
from app.services.qcore import normalize as nz

log = get_logger(__name__)
USER_AGENT = "QivaraMetadataBot/0.1 (adaptation matching; metadata only)"
ZH_LANGS = ("zh", "zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh-hk", "zh-sg")
SCREEN_TYPES = {  # Wikidata P31 values -> adaptation type
    "Q5398426": "drama", "Q1259759": "drama", "Q526877": "drama", "Q21191270": "drama", "Q15416": "drama",
    "Q11424": "film", "Q24862": "film", "Q506240": "film", "Q202866": "animation", "Q581714": "animation",
    "Q117467246": "animation", "Q1107": "animation", "Q63952888": "drama",
}
NOVEL_PLATFORM_HOSTS = {"jjwxc.net": "jjwxc", "qidian.com": "qidian", "zongheng.com": "zongheng",
                        "17k.com": "17k", "faloo.com": "faloo", "fanqienovel.com": "fanqie", "qq.com": "yuewen"}

_transports: dict[str, httpx.BaseTransport | None] = {}


def set_transport(adapter: str, transport: httpx.BaseTransport | None) -> None:
    """Tests inject a mock transport; production uses the network."""
    _transports[adapter] = transport


@dataclass
class SourceFact:
    """One statement found in a source: adaptation X is based on novel Y (by Z)."""

    adapter: str
    url: str | None = None
    structured: bool = False  # from structured data (an id-to-id statement), not read from text
    quote: str | None = None  # exact text the statement was extracted from
    novel_title: str | None = None
    novel_titles_alt: list = field(default_factory=list)
    author: str | None = None
    platform: str | None = None
    novel_external_ids: dict = field(default_factory=dict)
    adaptation_title_zh: str | None = None
    adaptation_title_en: str | None = None
    adaptation_titles_alt: list = field(default_factory=list)
    adaptation_type: str | None = None
    year: int | None = None
    release_status: str | None = None
    premiere_date: str | None = None
    adaptation_external_ids: dict = field(default_factory=dict)
    characters: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], {})}

    @classmethod
    def from_dict(cls, d: dict) -> "SourceFact":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


class AdapterUnavailable(Exception):
    pass


class SourceRateLimited(AdapterUnavailable):
    """The source asked us to slow down (HTTP 429) or our own per-source rate limit is used up."""


class MetadataAdapter:
    name = "base"
    title = "base"
    access = "manual_only"  # open_api | requires_key | manual_only
    default_enabled = False
    docs_url: str | None = None
    notes = ""
    key_env: str | None = None

    def configured(self) -> bool:
        return self.key_env is None or bool(os.environ.get(self.key_env))

    def novel_for_drama(self, titles: list[str]) -> list[SourceFact]:
        raise AdapterUnavailable(f"{self.name}: {self.access}")

    def adaptations_for_work(self, titles: list[str], author: str | None) -> list[SourceFact]:
        raise AdapterUnavailable(f"{self.name}: {self.access}")

    def search(self, query: str) -> list[dict]:
        """Text search results [{url, title, snippet}] for AI extraction (search adapters only)."""
        raise AdapterUnavailable(f"{self.name}: no search")

    def info(self, db: Session | None = None) -> dict:
        return {"name": self.name, "title": self.title, "access": self.access, "default_enabled": self.default_enabled,
                "enabled": is_enabled(db, self) if db is not None else self.default_enabled,
                "configured": self.configured(), "key_env": self.key_env, "docs_url": self.docs_url, "notes": self.notes}


class ManualAdapter(MetadataAdapter):
    def __init__(self, name: str, title: str, notes: str, docs_url: str | None = None):
        self.name, self.title, self.notes, self.docs_url = name, title, notes, docs_url


class WikidataAdapter(MetadataAdapter):
    name = "wikidata"
    title = "Wikidata (SPARQL)"
    access = "open_api"
    default_enabled = True
    docs_url = "https://www.wikidata.org/wiki/Wikidata:Data_access"
    notes = "CC0. P144 based on, P50 author, P4983 TMDB TV id, P4947 TMDB movie id, P31 type."
    endpoint = "https://query.wikidata.org/sparql"

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT,
                                                 "Accept": "application/sparql-results+json"},
                            transport=_transports.get(self.name))

    @staticmethod
    def _values(titles: list[str]) -> str:
        vals: list[str] = []
        for t in titles:
            t = (t or "").strip().replace("\\", "").replace('"', "")
            if not t:
                continue
            if nz.has_cjk(t):
                for v in {t, nz.to_simplified(t), nz.to_traditional(t)}:
                    vals += [f'"{v}"@{lang}' for lang in ZH_LANGS]
            else:
                vals.append(f'"{t}"@en')
        return " ".join(dict.fromkeys(vals))

    rate_per_minute = 20  # local politeness limit per minute (Redis); HTTP 429 from Wikimedia also backs off

    def _query(self, sparql: str) -> list[dict]:
        from app.core import ratelimit

        if _transports.get(self.name) is None and not ratelimit.hit(f"qcore:{self.name}", self.rate_per_minute):
            raise SourceRateLimited("wikidata: local rate limit")
        with self._client() as c:
            r = c.get(self.endpoint, params={"query": sparql})
        if r.status_code == 429:
            raise SourceRateLimited("wikidata: rate limited by the server (HTTP 429)")
        r.raise_for_status()
        return [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]

    _LABELS = """
      OPTIONAL {{ ?{v} rdfs:label ?{v}Zh FILTER(lang(?{v}Zh) IN ("zh","zh-hans","zh-cn","zh-hant","zh-tw","zh-hk")) }}
      OPTIONAL {{ ?{v} rdfs:label ?{v}En FILTER(lang(?{v}En) = "en") }}"""

    def novel_for_drama(self, titles: list[str]) -> list[SourceFact]:
        values = self._values(titles)
        if not values:
            return []
        q = ("SELECT ?item ?src ?type ?tmdb ?srcZh ?srcEn ?authorZh ?itemZh ?itemEn WHERE { VALUES ?t { " + values +
             " } ?item rdfs:label|skos:altLabel ?t . ?item wdt:P144 ?src . OPTIONAL { ?item wdt:P31 ?type } "
             "OPTIONAL { ?item wdt:P4983 ?tmdb } " + self._LABELS.format(v="src") + self._LABELS.format(v="item") +
             ' OPTIONAL { ?src wdt:P50 ?author . ?author rdfs:label ?authorZh FILTER(lang(?authorZh) IN '
             '("zh","zh-hans","zh-cn","zh-hant","zh-tw","zh-hk")) } } LIMIT 200')
        return self._facts(self._query(q))

    def adaptations_for_work(self, titles: list[str], author: str | None) -> list[SourceFact]:
        values = self._values(titles)
        if not values:
            return []
        q = ("SELECT ?item ?src ?type ?tmdb ?tmdbm ?date ?srcZh ?srcEn ?authorZh ?itemZh ?itemEn WHERE { VALUES ?t { " +
             values + " } ?src rdfs:label|skos:altLabel ?t . ?item wdt:P144 ?src . OPTIONAL { ?item wdt:P31 ?type } "
             "OPTIONAL { ?item wdt:P4983 ?tmdb } OPTIONAL { ?item wdt:P4947 ?tmdbm } "
             "OPTIONAL { ?item wdt:P580|wdt:P577 ?date } " + self._LABELS.format(v="src") + self._LABELS.format(v="item") +
             ' OPTIONAL { ?src wdt:P50 ?author . ?author rdfs:label ?authorZh FILTER(lang(?authorZh) IN '
             '("zh","zh-hans","zh-cn","zh-hant","zh-tw","zh-hk")) } } LIMIT 300')
        return self._facts(self._query(q))

    def _facts(self, rows: list[dict]) -> list[SourceFact]:
        items: dict[tuple, SourceFact] = {}
        for r in rows:
            qid = r["item"].rsplit("/", 1)[-1]
            src = r["src"].rsplit("/", 1)[-1]
            f = items.get((qid, src))
            if f is None:
                f = items[(qid, src)] = SourceFact(
                    adapter=self.name, url=f"https://www.wikidata.org/wiki/{qid}", structured=True,
                    novel_external_ids={"wikidata": src}, adaptation_external_ids={"wikidata": qid})
            if r.get("srcZh") and not f.novel_title:
                f.novel_title = r["srcZh"]
            elif r.get("srcZh") and nz.norm_key(r["srcZh"]) != nz.norm_key(f.novel_title):
                f.novel_titles_alt = list(dict.fromkeys([*f.novel_titles_alt, r["srcZh"]]))
            if r.get("srcEn"):
                f.novel_titles_alt = list(dict.fromkeys([*f.novel_titles_alt, r["srcEn"]]))
            if r.get("authorZh") and not f.author:
                f.author = r["authorZh"]
            if r.get("itemZh") and not f.adaptation_title_zh:
                f.adaptation_title_zh = r["itemZh"]
            if r.get("itemEn") and not f.adaptation_title_en:
                f.adaptation_title_en = r["itemEn"]
            if r.get("type"):
                t = SCREEN_TYPES.get(r["type"].rsplit("/", 1)[-1])
                if t and (f.adaptation_type is None or (f.adaptation_type == "drama" and t != "drama")):
                    f.adaptation_type = t
            if r.get("tmdb"):
                f.adaptation_external_ids["tmdb"] = r["tmdb"]
            if r.get("tmdbm"):
                f.adaptation_external_ids["tmdb_movie"] = r["tmdbm"]
            if r.get("date") and not f.year:
                try:
                    f.year = int(r["date"][:4])
                    f.premiere_date = r["date"][:10]
                except ValueError:
                    pass
        out = []
        for f in items.values():
            if not f.novel_title and f.novel_titles_alt:
                f.novel_title = f.novel_titles_alt.pop(0)
            # an item that is not a known screen work and carries no screen id is not trusted as an adaptation
            if f.adaptation_type is None and not f.adaptation_external_ids.get("tmdb") \
                    and not f.adaptation_external_ids.get("tmdb_movie"):
                f.structured = False
            out.append(f)
        return out


class WebSearchAdapter(MetadataAdapter):
    """Search API in the Brave Search API format. Results are only snippets for AI extraction."""

    name = "web_search"
    title = "Web search API (Brave Search API format)"
    access = "requires_key"
    default_enabled = False
    key_env = "QC_SEARCH_API_KEY"
    docs_url = "https://api-dashboard.search.brave.com/app/documentation/web-search/get-started"
    notes = "Uses the Chinese query templates from Matching Settings. Off until the owner adds a key and enables it."
    endpoint = "https://api.search.brave.com/res/v1/web/search"

    def search(self, query: str) -> list[dict]:
        key = os.environ.get(self.key_env or "")
        if not key:
            raise AdapterUnavailable("search API key not configured")
        with httpx.Client(timeout=20, transport=_transports.get(self.name),
                          headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                                   "X-Subscription-Token": key}) as c:
            r = c.get(self.endpoint, params={"q": query, "count": 8, "search_lang": "zh-hans"})
        r.raise_for_status()
        return [{"url": x.get("url"), "title": x.get("title"), "snippet": x.get("description")}
                for x in (r.json().get("web") or {}).get("results", [])][:8]


ADAPTERS: dict[str, MetadataAdapter] = {a.name: a for a in [
    WikidataAdapter(),
    WebSearchAdapter(),
    ManualAdapter("baidu_baike", "Baidu Baike", "No public content API; automated crawling not permitted. "
                  "Paste the 原著/改编 lines from the article as evidence.", "https://baike.baidu.com"),
    ManualAdapter("douban", "Douban", "Public API closed. Manual evidence only.", "https://movie.douban.com"),
    ManualAdapter("mydramalist", "MyDramaList", "API closed (private beta); ToS forbids scraping. Manual evidence only.",
                  "https://mydramalist.com"),
    ManualAdapter("novelupdates", "Novel Updates", "ToS forbids scraping. Manual evidence only.",
                  "https://www.novelupdates.com"),
    ManualAdapter("jjwxc", "JJWXC (晋江文学城)", "No public API. Manual evidence only.", "https://www.jjwxc.net"),
    ManualAdapter("qidian", "Qidian (起点中文网)", "No public API. Manual evidence only.", "https://www.qidian.com"),
    ManualAdapter("official_platform", "Official video platform pages",
                  "iQIYI / Tencent Video / Youku / Mango TV: no open metadata API. Manual evidence only."),
    ManualAdapter("manual", "Manual entry", "Evidence entered by an editor."),
]}


def is_enabled(db: Session | None, a: MetadataAdapter) -> bool:
    if a.access == "manual_only":
        return False  # never called automatically
    conf = (settings_store.get(db, "metadata_adapters") or {}).get(a.name, {}) if db is not None else {}
    enabled = conf.get("enabled", a.default_enabled)
    return bool(enabled) and a.configured()


def enabled_adapters(db: Session) -> list[MetadataAdapter]:
    return [a for a in ADAPTERS.values() if is_enabled(db, a)]


def platform_of(url: str | None) -> str | None:
    if not url:
        return None
    host = httpx.URL(url).host.lower() if "://" in url else ""
    for h, name in NOVEL_PLATFORM_HOSTS.items():
        if host == h or host.endswith("." + h):
            return name
    return None


# ---------------------------------------------------------------- cached calls

def _key(method: str, payload) -> str:
    return hashlib.sha256(json.dumps([method, payload], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def cached(db: Session, adapter: MetadataAdapter, method: str, payload: dict, fn, *,
           metric: str | None = "search_queries") -> tuple[list, bool]:
    """Return (result, from_cache). Counts queries, cache hits and errors; enforces search limits."""
    k = _key(method, payload)
    now = utcnow()
    row = db.scalar(select(MetadataCache).where(MetadataCache.adapter == adapter.name, MetadataCache.query_key == k))
    if row is not None and row.expires_at > now and row.status != "error":
        costs.count(db, "cache_hits", adapter.name)
        return list(row.result or []), True
    if metric == "search_queries":
        costs.check_search(db)
    if metric:
        costs.count(db, metric, adapter.name)
    try:
        result = fn()
        status = "ok" if result else "empty"
    except AdapterUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 - recorded, the caller decides
        costs.count(db, "errors", adapter.name)
        log.warning("metadata_adapter_failed", adapter=adapter.name, error=f"{type(e).__name__}: {e}"[:300])
        raise
    days = int(settings_store.get(db, "matching_cache_days") or 30)
    if row is None:
        row = MetadataCache(adapter=adapter.name, query_key=k, query={"method": method, **payload}, status=status,
                            result=result, fetched_at=now, expires_at=now + timedelta(days=days))
        db.add(row)
    else:
        row.status, row.result, row.fetched_at, row.expires_at = status, result, now, now + timedelta(days=days)
    db.flush()
    return result, False


def query_templates(db: Session) -> dict[str, list[str]]:
    return settings_store.get(db, "matching_query_templates") or {}


def build_queries(db: Session, title: str, direction: str) -> list[str]:
    """direction: 'drama' (find the novel of a drama) | 'novel' (find adaptations of a novel)."""
    return [t.replace("{title}", title) for t in query_templates(db).get(direction, [])]
