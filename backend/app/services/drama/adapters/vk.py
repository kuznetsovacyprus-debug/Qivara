"""VK Video (official API docs: https://dev.vk.com/ru/method/video.get, checked 2026-12-11).

video.search and video.get need a *user* access token with the `video` permission, which VK issues "only in
exceptional cases on request to devsupport@corp.vk.com". So there is no automatic search: episodes are
entered by a person (manual_links) and embedded with the documented player https://vkvideo.ru/video_ext.php.

- Without a token the links are only shape-checked and reported as found with evidence verified=false.
- With a token (QD_VK_TOKEN) each video is checked with video.get: exists, not private/restricted, long
  enough, owner in config.official_owner_ids (if set); the embed URL is taken from the API's `player` field.
"""
from urllib.parse import parse_qs, urlsplit

from app.services.drama.adapters.base import (
    UNKNOWN,
    Adapter,
    CheckOutcome,
    DramaQuery,
    EpisodeSource,
    HttpApi,
    Meter,
)
from app.services.drama.manual_links import VK_ID

BASE = "https://api.vk.com/method"
API_VERSION = "5.199"


def embed_url(vid: str) -> str:
    parts = vid.split("_")
    url = f"https://vkvideo.ru/video_ext.php?oid={parts[0]}&id={parts[1]}"
    return url + (f"&hash={parts[2]}" if len(parts) > 2 else "")


class VkVideoAdapter(Adapter):
    key = "vk"
    requires_credential = False  # works in unverified mode without a token
    docs_status = "confirmed"
    docs_url = "https://dev.vk.com/ru/method/video.get"
    default_embed_hosts = ["vkvideo.ru", "vk.com"]
    setup_fields = [
        {"name": "credential", "label": "VK user token with 'video' permission (from VK devsupport)", "secret": True},
        {"name": "official_owner_ids", "label": "Allowed owner ids (groups are negative, e.g. -12345)"},
    ]

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        links = {int(k): v for k, v in ((q.external_ids or {}).get(self.provider.slug) or {}).items()
                 if str(k).isdigit() and VK_ID.match(str(v))}
        if not links:
            return CheckOutcome(status="not_found", exact_match=False, expected_episodes=q.expected_episodes,
                                evidence={"mode": "manual_links", "note": "VK has no search without a special token: "
                                          "add episode links on the drama page."})
        if not self.credential:
            eps = [EpisodeSource(season=1, number=n, external_id=links[n], embed_url=embed_url(links[n]),
                                 official_url=f"https://vkvideo.ru/video{'_'.join(links[n].split('_')[:2])}",
                                 player_api="vk_iframe") for n in sorted(links)]
            return CheckOutcome(status="found", exact_match=None, full_episodes=len(eps),
                                expected_episodes=q.expected_episodes, episodes=eps,
                                evidence={"mode": "manual_links", "verified": False,
                                          "note": "no VK token: links were shape-checked only"})
        return self._verify(q, links, meter)

    def _verify(self, q: DramaQuery, links: dict[int, str], meter: Meter) -> CheckOutcome:
        api = HttpApi(BASE, secret=self.credential, transport=self.transport,
                      timeout=float(self.config.get("timeout_seconds", 15)))
        owners = {str(x) for x in (self.config.get("official_owner_ids") or [])}
        min_s = int(self.config.get("min_episode_seconds_long", 900)) if q.drama_type != "short" else 45
        try:
            data = api.get_json("/video.get", {"videos": ",".join(links.values()), "access_token": self.credential,
                                               "v": API_VERSION, "count": 200}, meter)
        finally:
            api.close()
        if "error" in data:
            err = data["error"] or {}
            return CheckOutcome(status="blocked", error_code=f"vk_{err.get('error_code')}",
                                error_message=str(err.get("error_msg"))[:300])
        items = {f"{v.get('owner_id')}_{v.get('id')}": v for v in (data.get("response") or {}).get("items", [])}
        eps, rejected = [], []
        for n in sorted(links):
            key = "_".join(links[n].split("_")[:2])
            v = items.get(key)
            reason = None
            if v is None:
                reason = "not_returned"
            elif v.get("content_restricted") or v.get("is_private"):
                reason = "restricted"
            elif owners and str(v.get("owner_id")) not in owners:
                reason = "owner_not_allowed"
            elif v.get("duration") is not None and int(v["duration"]) < min_s:
                reason = "too_short"
            player = (v or {}).get("player") or ""
            if not reason and not player:
                reason = "no_player"
            if reason:
                rejected.append({"episode": n, "reason": reason})
                continue
            pq = parse_qs(urlsplit(player).query)
            h = (pq.get("hash") or [""])[0]
            vid = key + (f"_{h}" if h else "")
            eps.append(EpisodeSource(season=1, number=n, external_id=vid, embed_url=embed_url(vid),
                                     official_url=f"https://vkvideo.ru/video{key}", audio_languages=[UNKNOWN],
                                     player_api="vk_iframe"))
        ev = {"mode": "manual_links", "verified": True, "links": len(links), "rejected": rejected}
        if not eps:
            return CheckOutcome(status="not_found", exact_match=False, expected_episodes=q.expected_episodes, evidence=ev)
        return CheckOutcome(status="found", exact_match=True, full_episodes=len(eps), expected_episodes=q.expected_episodes,
                            embed_available=True, episodes=eps, evidence=ev)
