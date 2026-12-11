"""'Where to watch' fallback for a drama that has no playable source on the site.

Two kinds of links, never mixed up:
- official: confirmed availability from TMDB watch providers (data by JustWatch, attribution required);
- search: a link to the service's own search page for the drama's title. It does NOT claim the drama is
  there; the UI must say "Поискать на …". Templates are best-effort (several services geo-block checks from
  outside Russia) and can be overridden in the tmdb provider config under `search_services`.
"""
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Drama, Episode, ProviderCheckResult, VideoProvider, VideoSource

SEARCH_SERVICES = [
    {"slug": "kinopoisk", "name": "Кинопоиск", "region": "RU", "url": "https://www.kinopoisk.ru/index.php?kp_query={q}"},
    {"slug": "okko", "name": "Okko", "region": "RU", "url": "https://okko.tv/search?q={q}"},
    {"slug": "wink", "name": "Wink", "region": "RU", "url": "https://wink.ru/search?query={q}"},
    {"slug": "ivi", "name": "Иви", "region": "RU", "url": "https://www.ivi.ru/search?q={q}"},
    {"slug": "premier", "name": "Premier", "region": "RU", "url": "https://premier.one/search?query={q}"},
    {"slug": "kion", "name": "KION", "region": "RU", "url": "https://kion.ru/search?q={q}"},
    {"slug": "iqiyi", "name": "iQIYI", "region": "INT", "url": "https://www.iq.com/search?query={q}", "title": "original"},
    {"slug": "wetv", "name": "WeTV", "region": "INT", "url": "https://wetv.vip/en/search/{q}", "title": "en"},
    {"slug": "viki", "name": "Rakuten Viki", "region": "INT", "url": "https://www.viki.com/search?q={q}", "title": "en"},
]


def _title_for(d: Drama, which: str | None) -> str | None:
    if which == "original":
        return d.title_original or d.title_en or d.title_ru
    if which == "en":
        return d.title_en or d.title_original or d.title_ru
    return d.title_ru or d.title_en or d.title_original


def where_to_watch(db: Session, d: Drama) -> dict:
    playable = db.scalar(
        select(VideoSource.id).join(Episode, Episode.id == VideoSource.episode_id)
        .join(VideoProvider, VideoProvider.id == VideoSource.provider_id)
        .where(Episode.drama_id == d.id, VideoSource.is_mock.is_(False), VideoSource.health_status == "ok",
               VideoProvider.enabled.is_(True), VideoProvider.rights_status != "denied").limit(1)) is not None
    tmdb = db.scalar(select(VideoProvider).where(VideoProvider.adapter == "tmdb"))
    official, seen = [], set()
    if tmdb is not None:
        r = db.scalar(select(ProviderCheckResult).where(ProviderCheckResult.drama_id == d.id,
                                                        ProviderCheckResult.provider_id == tmdb.id,
                                                        ProviderCheckResult.status == "found",
                                                        ProviderCheckResult.is_mock.is_(False))
                      .order_by(ProviderCheckResult.created_at.desc()).limit(1))
        for link in (r.official_links if r else None) or []:
            k = (link.get("region"), link.get("provider"), link.get("type"))
            if k not in seen:
                seen.add(k)
                official.append(link)
    templates = ((tmdb.config or {}).get("search_services") if tmdb is not None else None) or SEARCH_SERVICES
    search = []
    for s in templates:
        t = _title_for(d, s.get("title"))
        if t:
            search.append({"service": s["slug"], "name": s["name"], "region": s.get("region"),
                           "url": s["url"].replace("{q}", quote(t)), "query": t, "kind": "search"})
    from app.services import settings_store

    if not settings_store.get(db, "drama_video_providers_enabled"):
        # ADR-0002: no full-episode playback and no unconfirmed search links; only confirmed official platforms
        playable, search = False, []
    return {"drama_id": str(d.id), "playable_on_site": playable, "show_fallback": not playable,
            "official": official, "official_attribution": "JustWatch" if official else None, "search": search}
