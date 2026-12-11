"""Image source adapters for Drama Visual Discovery.

Drama's media library is the primary source; the other entries describe where Drama (or Factory, until Drama's
library is connected) may get images. Only real, permitted access methods are implemented. Sources without a
public API are listed with the reason and stay unavailable until a partner/API key and its documentation exist:
nothing here pretends to search them.
"""
from sqlalchemy.orm import Session

from app.services import settings_store

# availability: implemented | needs_partner_access | no_public_api
REGISTRY: dict[str, dict] = {
    "drama_library": {"label": "Qivara Drama media library", "availability": "implemented", "priority": 1,
                      "note": "Pull and targeted search requests over the internal API (QIVARA_INTEGRATION_API §9)."},
    "official_gallery": {"label": "Official site / photo gallery of the adaptation", "availability": "implemented",
                         "priority": 2,
                         "note": "An editor adds the official gallery URL; images on that page are read through the "
                                 "safe fetcher (robots.txt, rate limits, same host). Rights default to discovered."},
    "manual": {"label": "Manual upload / URL by an editor", "availability": "implemented", "priority": 3,
               "note": "With provenance fields (page, holder, licence)."},
    "mydramalist": {"label": "MyDramaList", "availability": "needs_partner_access", "priority": 5,
                    "note": "API keys are issued privately by MyDramaList; not callable without one."},
    "douban": {"label": "Douban", "availability": "needs_partner_access", "priority": 6,
               "note": "Open API closed to new developers; needs a partner agreement."},
    "weibo": {"label": "Weibo", "availability": "needs_partner_access", "priority": 7,
              "note": "Weibo Open Platform app review required; content search scopes are restricted."},
    "tencent_video": {"label": "Tencent Video", "availability": "needs_partner_access", "priority": 8,
                      "note": "No public stills API; press kits via the rights holder."},
    "iqiyi": {"label": "iQIYI", "availability": "needs_partner_access", "priority": 8,
              "note": "No public stills API; press kits via the rights holder."},
    "youku": {"label": "Youku", "availability": "needs_partner_access", "priority": 8,
              "note": "No public stills API; press kits via the rights holder."},
    "mango_tv": {"label": "Mango TV", "availability": "needs_partner_access", "priority": 8,
                 "note": "No public stills API; press kits via the rights holder."},
    "baidu_images": {"label": "Baidu Images", "availability": "no_public_api", "priority": 9,
                     "note": "Baidu offers no public web image search API (only third-party scrapers, not used)."},
    "bing_images": {"label": "Bing Images", "availability": "no_public_api", "priority": 9,
                    "note": "Bing Search APIs were retired by Microsoft on 2025-08-11."},
}

DEFAULT_OPTIONS = {"enabled": True, "daily_limit": 200, "cost_per_request": 0.0, "cache_hours": 168}


def all_sources(db: Session) -> list[dict]:
    over = settings_store.get(db, "illustration_media_sources") or {}
    out = []
    for key, meta in REGISTRY.items():
        opts = {**DEFAULT_OPTIONS, "priority": meta["priority"], **(over.get(key) or {})}
        usable = meta["availability"] == "implemented" and bool(opts.get("enabled"))
        out.append({"key": key, **meta, **opts, "usable": usable})
    return sorted(out, key=lambda s: (s["priority"], s["key"]))


def source(db: Session, key: str) -> dict | None:
    return next((s for s in all_sources(db) if s["key"] == key), None)


def configure(db: Session, key: str, opts: dict, by: str) -> dict:
    if key not in REGISTRY:
        from app.core.errors import ValidationFailed

        raise ValidationFailed("unknown media source", code="unknown_source")
    allowed = {k: opts[k] for k in ("enabled", "priority", "daily_limit", "cost_per_request", "cache_hours") if k in opts}
    over = dict(settings_store.get(db, "illustration_media_sources") or {})
    over[key] = {**(over.get(key) or {}), **allowed}
    settings_store.set_value(db, "illustration_media_sources", over, by=by)
    return source(db, key)


QUERY_TEMPLATES = ("{t} 剧照", "{t} 官方剧照", "{t} 高清剧照", "{t} 角色剧照", "{t} 双人剧照", "{t} 名场面",
                   "{t} 剧情截图", "{t} 场景图", "{t} 剧照合集", "{t} 官方宣传图")


def queries(titles: list[str], characters: list[str] | None = None, actors: list[str] | None = None,
            scene: str | None = None) -> list[str]:
    """Search phrases for one adaptation: every Chinese title x templates, then per character/actor and scene."""
    out: list[str] = []
    titles = [t for t in dict.fromkeys(t.strip() for t in titles if t and t.strip())]
    for t in titles:
        out += [q.format(t=t) for q in QUERY_TEMPLATES]
    main = titles[0] if titles else ""
    for c in characters or []:
        out.append(f"{main} {c} 剧照".strip())
    for a in actors or []:
        out.append(f"{main} {a} 剧照".strip())
    if scene:
        out.append(f"{main} {scene} 剧照".strip())
    return list(dict.fromkeys(out))
