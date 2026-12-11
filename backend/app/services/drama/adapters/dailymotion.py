"""Dailymotion Data API (official, documented): https://developers.dailymotion.com/api/platform-api/reference

Public data is read without a key (checked live 2026-12-11): GET https://api.dailymotion.com/videos with
`search`, `owners` (comma-separated user xIDs) and `fields`. Embeds use the documented player URL
https://www.dailymotion.com/embed/video/{xid}.

Matching is conservative, like YouTube: only videos uploaded by an owner in config.official_owner_ids count,
and only when the video title contains one of the drama's exact titles and carries an episode number
(第N集 / EP N / Episode N / N серия / N-я серия / N-ая серия / N-ья серия). Trailers, OST,
behind-the-scenes clips and short clips are skipped.
Without an owner allowlist every hit is 'ambiguous' for manual review.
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

BASE = "https://api.dailymotion.com"
FIELDS = "id,title,duration,allow_embed,geoblocking,language,owner,owner.username,private,status"
_EP = [re.compile(p, re.I) for p in (
    r"第\s*(\d{1,3})\s*[集话話]", r"\bEP\.?\s*(\d{1,3})\b", r"\bEpisode\s*(\d{1,3})\b",
    r"\b(\d{1,3})(?:-(?:ая|ья|я))?\s*сери[яи]",
    r"сери[яи]\s*(\d{1,3})\b", r"\bE(\d{1,3})\b")]
_SKIP = re.compile(r"预告|片花|花絮|彩蛋|主题曲|插曲|\bOST\b|\bMV\b|trailer|teaser|preview|behind the scenes|"
                   r"трейлер|тизер", re.I)


def episode_number(title: str | None) -> int | None:
    for rx in _EP:
        m = rx.search(title or "")
        if m:
            n = int(m.group(1))
            return n if n > 0 else None
    return None


def geo_rules(geoblocking: list | None) -> dict:
    """Dailymotion geoblocking: ["allow"] = everywhere, ["allow", "ru", ...] = only these, ["deny", "cn"] = not these."""
    g = [str(x).lower() for x in (geoblocking or [])]
    if not g or g == ["allow"]:
        return {}
    mode, countries = g[0], sorted(c.upper() for c in g[1:])
    if mode == "allow":
        return {"allowed": countries}
    if mode == "deny":
        return {"blocked": countries}
    return {}


class DailymotionAdapter(Adapter):
    key = "dailymotion"
    requires_credential = False
    docs_status = "confirmed"
    docs_url = "https://developers.dailymotion.com/api/platform-api/reference"
    default_embed_hosts = ["dailymotion.com"]
    setup_fields = [
        {"name": "official_owner_ids", "label": "Official channel xIDs (exact match requires one of them)"},
        {"name": "max_pages", "label": "Result pages per title (100 videos each)"},
    ]

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        api = HttpApi(BASE, secret=None, transport=self.transport,
                      timeout=float(self.config.get("timeout_seconds", 15)))
        try:
            return self._check(api, q, meter)
        finally:
            api.close()

    def _check(self, api: HttpApi, q: DramaQuery, meter: Meter) -> CheckOutcome:
        owners = [str(x) for x in (self.config.get("official_owner_ids") or [])]
        titles = q.titles()[: int(self.config.get("max_title_searches", 3))]
        min_s = int(self.config.get("min_episode_seconds_short" if q.drama_type == "short"
                                    else "min_episode_seconds_long", 45 if q.drama_type == "short" else 900))
        candidates: list[dict] = []
        by_ep: dict[int, dict] = {}
        matched_title = None
        for t in titles:
            nt = norm_title(t)
            for page in range(1, int(self.config.get("max_pages", 2)) + 1):
                params = {"search": t, "fields": FIELDS, "limit": 100, "page": page}
                if owners:
                    params["owners"] = ",".join(owners)
                data = api.get_json("/videos", params, meter)
                for v in data.get("list", []):
                    c = {"external_id": v.get("id"), "title": v.get("title"), "owner": v.get("owner.username")}
                    if len(candidates) < 10 and c not in candidates:
                        candidates.append(c)
                    if not owners or v.get("owner") not in owners:
                        continue
                    vt = v.get("title") or ""
                    if not nt or nt not in norm_title(vt) or _SKIP.search(vt):
                        continue
                    if v.get("private") or (v.get("status") not in (None, "published")):
                        continue
                    if v.get("duration") is not None and int(v["duration"]) < min_s:
                        continue
                    n = episode_number(vt)
                    if n is None or n in by_ep:
                        continue
                    by_ep[n] = v
                    matched_title = matched_title or t
                if not data.get("has_more"):
                    break
            if by_ep:
                break
        ev = {"searched_titles": titles, "official_owner_allowlist": owners}
        if not by_ep:
            return CheckOutcome(status="ambiguous" if candidates else "not_found", exact_match=False,
                                candidates=candidates, expected_episodes=q.expected_episodes, evidence=ev)
        eps, audio, embeddable, allowed, blocked = [], set(), [], None, set()
        for n in sorted(by_ep):
            v = by_ep[n]
            rr = geo_rules(v.get("geoblocking"))
            if "allowed" in rr:
                allowed = set(rr["allowed"]) if allowed is None else allowed & set(rr["allowed"])
            blocked |= set(rr.get("blocked") or [])
            a = (v.get("language") or UNKNOWN).split("-")[0].lower()
            audio.add(a)
            embeddable.append(bool(v.get("allow_embed")))
            eps.append(EpisodeSource(season=1, number=n, external_id=v["id"],
                                     embed_url=f"https://www.dailymotion.com/embed/video/{v['id']}",
                                     official_url=f"https://www.dailymotion.com/video/{v['id']}",
                                     audio_languages=[a], region_rules=rr, player_api="dailymotion_player"))
        geo = {}
        if allowed is not None:
            geo["allowed"] = sorted(allowed)
        if blocked:
            geo["blocked"] = sorted(blocked)
        owner = by_ep[min(by_ep)].get("owner")
        ev.update({"owner_id": owner, "numbering": "title_episode_number", "episode_numbers": sorted(by_ep),
                   "min_episode_seconds": min_s})
        return CheckOutcome(
            status="found", exact_match=True, matched_external_id=f"{owner}:{matched_title}", matched_title=matched_title,
            full_episodes=len(eps), expected_episodes=q.expected_episodes, audio_languages=sorted(audio) or [UNKNOWN],
            geo_restrictions=geo, embed_available=(all(embeddable) if embeddable else None), episodes=eps,
            evidence=ev, official_links=[{"kind": "dailymotion_channel",
                                          "url": f"https://www.dailymotion.com/{by_ep[min(by_ep)].get('owner.username')}"}])
