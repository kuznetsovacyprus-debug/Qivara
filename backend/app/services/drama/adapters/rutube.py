"""Rutube: official embed player, no public search API (checked 2026-12-11).

Official page https://rutube.ru/info/embed/ documents the iframe player https://rutube.ru/play/embed/{id}
and a per-video attributes endpoint /api/play/options/{id}. There is no documented search or channel
listing API, so episodes are entered by a person (manual_links) and this adapter only verifies them:
the video exists, is public, is not adult, is long enough, and (if config.official_author_ids is set)
was uploaded by an allowed channel. Stream URLs in the response are never read or stored.
"""
from app.services.drama.adapters.base import (
    UNKNOWN,
    Adapter,
    CheckOutcome,
    DramaQuery,
    EpisodeSource,
    HttpApi,
    Meter,
    ProviderHTTPError,
)
from app.services.drama.manual_links import RUTUBE_ID

BASE = "https://rutube.ru/api"


class RutubeAdapter(Adapter):
    key = "rutube"
    requires_credential = False
    docs_status = "confirmed"
    docs_url = "https://rutube.ru/info/embed/"
    default_embed_hosts = ["rutube.ru"]
    setup_fields = [
        {"name": "official_author_ids", "label": "Allowed Rutube channel (author) ids; empty = any channel"},
    ]

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        links = {int(k): v for k, v in ((q.external_ids or {}).get(self.provider.slug) or {}).items()
                 if str(k).isdigit() and RUTUBE_ID.match(str(v))}
        if not links:
            return CheckOutcome(status="not_found", exact_match=False, expected_episodes=q.expected_episodes,
                                evidence={"mode": "manual_links", "note": "Rutube has no search API: add episode "
                                          "links on the drama page, the next check verifies them."})
        api = HttpApi(BASE, secret=None, transport=self.transport, timeout=float(self.config.get("timeout_seconds", 15)))
        allowed_authors = {str(x) for x in (self.config.get("official_author_ids") or [])}
        min_s = int(self.config.get("min_episode_seconds_short" if q.drama_type == "short"
                                    else "min_episode_seconds_long", 45 if q.drama_type == "short" else 900))
        eps, rejected, authors = [], [], set()
        try:
            for n in sorted(links):
                vid = links[n]
                try:
                    o = api.get_json(f"/play/options/{vid}/", {}, meter)
                except ProviderHTTPError as e:
                    rejected.append({"episode": n, "reason": e.code})
                    continue
                author = o.get("author") or {}
                dur_s = int(o.get("duration") or 0) // 1000 if o.get("duration") else None
                reason = None
                if o.get("is_adult"):
                    reason = "adult"
                elif o.get("is_hidden"):
                    reason = "hidden"
                elif o.get("has_video") is False:
                    reason = "no_video"
                elif allowed_authors and str(author.get("id")) not in allowed_authors:
                    reason = "author_not_allowed"
                elif dur_s is not None and dur_s < min_s:
                    reason = "too_short"
                if reason:
                    rejected.append({"episode": n, "reason": reason})
                    continue
                authors.add(f"{author.get('id')}:{author.get('name')}")
                eps.append(EpisodeSource(season=1, number=n, external_id=vid,
                                         embed_url=f"https://rutube.ru/play/embed/{vid}",
                                         official_url=f"https://rutube.ru/video/{vid}/",
                                         audio_languages=[UNKNOWN], player_api="rutube_postmessage"))
        finally:
            api.close()
        ev = {"mode": "manual_links", "links": len(links), "rejected": rejected, "authors": sorted(authors)}
        if not eps:
            return CheckOutcome(status="not_found", exact_match=False, expected_episodes=q.expected_episodes, evidence=ev)
        return CheckOutcome(status="found", exact_match=True, matched_external_id=eps[0].external_id,
                            full_episodes=len(eps), expected_episodes=q.expected_episodes, embed_available=True,
                            episodes=eps, evidence=ev)
