"""YouTube Data API v3 (official, documented): https://developers.google.com/youtube/v3/docs

Endpoints used (API key, read-only, public data): search.list (type=playlist), playlistItems.list, videos.list.
Quota (checked 2026-12-10, https://developers.google.com/youtube/v3/determine_quota_cost): videos.list and
playlistItems.list 1 unit; search.list 100 units (seeded as search_units=100); 10,000 units/day
otherwise. Values are configurable in the provider config because Google changes them.

Embeds use the documented IFrame player URL on youtube-nocookie.com; the IFrame Player API reports the
playback position, so progress can be stored for these sources (stage 3).

Matching is conservative: a playlist counts as an exact match only when its title contains one of the
drama's exact titles AND its channel is in config.official_channel_ids. Without that allowlist every hit is
reported as 'ambiguous' for manual review, because YouTube has many unofficial uploads.
Subtitle languages need captions.list (50 units, not called by default), so they stay 'unknown'.
"""
import re

from app.services.drama.adapters.base import (
    UNKNOWN,
    Adapter,
    CheckOutcome,
    DramaQuery,
    EpisodeSource,
    HttpApi,
    Meter,
)
from app.services.drama.normalize import norm_title

BASE = "https://www.googleapis.com/youtube/v3"
_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def iso_duration_seconds(v: str | None) -> int | None:
    m = _DUR.match(v or "")
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def lang2(code: str | None) -> str:
    if not code:
        return UNKNOWN
    return code.split("-")[0].lower()


class YouTubeAdapter(Adapter):
    key = "youtube"
    docs_status = "confirmed"
    docs_url = "https://developers.google.com/youtube/v3/docs"
    default_embed_hosts = ["youtube-nocookie.com", "youtube.com"]
    setup_fields = [
        {"name": "credential", "label": "YouTube Data API key (Google Cloud console)", "secret": True},
        {"name": "official_channel_ids", "label": "Official channel IDs (exact match requires one of them)"},
        {"name": "region_code", "label": "Region code for search, e.g. RU or US"},
    ]

    def _api(self) -> HttpApi:
        return HttpApi(BASE, secret=self.credential, transport=self.transport,
                       timeout=float(self.config.get("timeout_seconds", 15)))

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        api = self._api()
        try:
            return self._check(api, q, meter)
        finally:
            api.close()

    def _check(self, api: HttpApi, q: DramaQuery, meter: Meter) -> CheckOutcome:
        official = set(self.config.get("official_channel_ids") or [])
        search_units = int(self.config.get("search_units", 1))
        titles = q.titles()[: int(self.config.get("max_title_searches", 2))]
        candidates, exact = [], []
        for t in titles:
            params = {"part": "snippet", "q": t, "type": "playlist", "maxResults": 10, "key": self.credential}
            if self.config.get("region_code"):
                params["regionCode"] = self.config["region_code"]
            data = api.get_json("/search", params, meter, units=search_units)
            nt = norm_title(t)
            for it in data.get("items", []):
                pid = (it.get("id") or {}).get("playlistId")
                sn = it.get("snippet") or {}
                if not pid:
                    continue
                c = {"external_id": pid, "title": sn.get("title"), "channel_id": sn.get("channelId"),
                     "channel_title": sn.get("channelTitle")}
                if c not in candidates:
                    candidates.append(c)
                if nt and nt in norm_title(sn.get("title")) and sn.get("channelId") in official:
                    if pid not in [e["external_id"] for e in exact]:
                        exact.append(c)
            if exact:
                break
        ev = {"searched_titles": titles, "official_channel_allowlist": sorted(official)}
        if not exact:
            st = "ambiguous" if candidates else "not_found"
            return CheckOutcome(status=st, exact_match=False, candidates=candidates[:10],
                                expected_episodes=q.expected_episodes, evidence=ev)
        if len(exact) > 1:
            return CheckOutcome(status="ambiguous", exact_match=False, candidates=exact, evidence=ev,
                                expected_episodes=q.expected_episodes)
        pl = exact[0]
        video_ids: list[tuple[int, str]] = []
        token = None
        for _ in range(int(self.config.get("max_playlist_pages", 4))):
            params = {"part": "snippet,contentDetails", "playlistId": pl["external_id"], "maxResults": 50,
                      "key": self.credential}
            if token:
                params["pageToken"] = token
            data = api.get_json("/playlistItems", params, meter)
            for it in data.get("items", []):
                vid = (it.get("contentDetails") or {}).get("videoId")
                pos = (it.get("snippet") or {}).get("position")
                if vid:
                    video_ids.append((int(pos) if pos is not None else len(video_ids), vid))
            token = data.get("nextPageToken")
            if not token:
                break
        videos: dict[str, dict] = {}
        ids = [v for _, v in video_ids]
        for i in range(0, len(ids), 50):
            data = api.get_json("/videos", {"part": "snippet,contentDetails,status", "id": ",".join(ids[i:i + 50]),
                                            "key": self.credential}, meter)
            for v in data.get("items", []):
                videos[v["id"]] = v
        min_s = int(self.config.get("min_episode_seconds_short" if q.drama_type == "short"
                                    else "min_episode_seconds_long", 45 if q.drama_type == "short" else 900))
        eps, audio, quals, embeddable, allowed, blocked = [], set(), set(), [], None, set()
        captions_any = False
        for _pos, vid in sorted(video_ids):
            v = videos.get(vid)
            if v is None:  # private/deleted
                continue
            cd, st, sn = v.get("contentDetails") or {}, v.get("status") or {}, v.get("snippet") or {}
            dur = iso_duration_seconds(cd.get("duration"))
            if st.get("privacyStatus") != "public" or (dur is not None and dur < min_s):
                continue
            rr = cd.get("regionRestriction") or {}
            if "allowed" in rr:
                allowed = set(rr["allowed"]) if allowed is None else allowed & set(rr["allowed"])
            blocked |= set(rr.get("blocked") or [])
            a = lang2(sn.get("defaultAudioLanguage"))
            audio.add(a)
            if cd.get("definition"):
                quals.add(cd["definition"].upper())
            captions_any = captions_any or cd.get("caption") == "true"
            embeddable.append(bool(st.get("embeddable")))
            eps.append(EpisodeSource(season=1, number=len(eps) + 1, external_id=vid,
                                     embed_url=f"https://www.youtube-nocookie.com/embed/{vid}",
                                     official_url=f"https://www.youtube.com/watch?v={vid}",
                                     audio_languages=[a], subtitle_languages=[UNKNOWN],
                                     quality=(cd.get("definition") or "").upper() or None,
                                     region_rules={k: sorted(x) for k, x in rr.items()}, player_api="youtube_iframe"))
        geo = {}
        if allowed is not None:
            geo["allowed"] = sorted(allowed)
        if blocked:
            geo["blocked"] = sorted(blocked)
        ev.update({"playlist_id": pl["external_id"], "channel_id": pl["channel_id"], "videos_listed": len(video_ids),
                   "numbering": "playlist_position", "uploaded_captions_present": captions_any,
                   "min_episode_seconds": min_s})
        return CheckOutcome(
            status="found", exact_match=True, matched_external_id=pl["external_id"], matched_title=pl["title"],
            full_episodes=len(eps), expected_episodes=q.expected_episodes,
            audio_languages=sorted(audio) or [UNKNOWN], subtitle_languages=[UNKNOWN],
            qualities=sorted(quals), geo_restrictions=geo,
            embed_available=(all(embeddable) if embeddable else None), episodes=eps, evidence=ev,
            official_links=[{"kind": "youtube_playlist",
                             "url": f"https://www.youtube.com/playlist?list={pl['external_id']}"}])
