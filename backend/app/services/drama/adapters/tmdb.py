"""TMDB API v3 (official, documented): https://developer.themoviedb.org/reference

Metadata provider: exact-title matching, TMDB id, episode count, official watch providers.
Auth: API Read Access Token as Bearer header (preferred) or v3 api_key query parameter.
Watch-provider data comes from JustWatch and must be attributed to JustWatch wherever it is shown.
TMDB terms require attribution and, for commercial use, a commercial agreement: owner decision needed.
"""
from app.services.drama.adapters.base import Adapter, CheckOutcome, DramaQuery, HttpApi, Meter
from app.services.drama.normalize import norm_title

BASE = "https://api.themoviedb.org/3"
POSTER = "https://image.tmdb.org/t/p/w500"
LOGO = "https://image.tmdb.org/t/p/w92"
TITLE_LANGS = ("zh", "en", "ru")
TITLE_REGIONS = ("CN", "TW", "HK", "SG", "US", "GB", "RU")


def title_in(tv: dict, lang: str) -> str | None:
    for t in (tv.get("translations") or {}).get("translations", []):
        if t.get("iso_639_1") == lang and (t.get("data") or {}).get("name"):
            return t["data"]["name"]
    return None


def alt_titles(tv: dict) -> list[str]:
    """Every Chinese, English and Russian name TMDB knows (translations + alternative titles), deduplicated."""
    out, seen = [], {norm_title(tv.get("name")), norm_title(tv.get("original_name"))}
    names = [(t.get("data") or {}).get("name") for t in (tv.get("translations") or {}).get("translations", [])
             if t.get("iso_639_1") in TITLE_LANGS]
    names += [a.get("title") for a in (tv.get("alternative_titles") or {}).get("results", [])
              if a.get("iso_3166_1") in TITLE_REGIONS]
    for n in names:
        k = norm_title(n)
        if n and k and k not in seen:
            seen.add(k)
            out.append(n.strip())
    return out[:20]


class TmdbAdapter(Adapter):
    key = "tmdb"
    kind = "metadata"
    docs_status = "confirmed"
    docs_url = "https://developer.themoviedb.org/reference"
    setup_fields = [
        {"name": "credential", "label": "TMDB API Read Access Token or v3 API key", "secret": True},
        {"name": "watch_regions", "label": "Regions for official watch providers, e.g. RU, US"},
    ]

    def _api(self) -> tuple[HttpApi, dict]:
        token = self.credential or ""
        if token.startswith("eyJ"):
            return HttpApi(BASE, secret=token, transport=self.transport,
                           headers={"Authorization": f"Bearer {token}"}), {}
        return HttpApi(BASE, secret=token, transport=self.transport), {"api_key": token}

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        api, auth = self._api()
        try:
            return self._check(api, auth, q, meter)
        finally:
            api.close()

    def _check(self, api: HttpApi, auth: dict, q: DramaQuery, meter: Meter) -> CheckOutcome:
        tmdb_id = q.tmdb_id
        ev: dict = {}
        if tmdb_id is None:
            hits: dict[int, dict] = {}
            cands = []
            for t in q.titles():
                params = {"query": t, "language": "ru-RU", **auth}
                if q.year:
                    params["first_air_date_year"] = q.year
                data = api.get_json("/search/tv", params, meter)
                nt = norm_title(t)
                for r in data.get("results", []):
                    c = {"external_id": str(r["id"]), "title": r.get("name"), "original": r.get("original_name"),
                         "first_air_date": r.get("first_air_date"), "origin_country": r.get("origin_country")}
                    if c not in cands:
                        cands.append(c)
                    names = {norm_title(r.get("name")), norm_title(r.get("original_name"))}
                    if nt in names and q.country in (r.get("origin_country") or []):
                        hits[r["id"]] = r
            ev["searched_titles"] = q.titles()
            if not hits:
                return CheckOutcome(status="ambiguous" if cands else "not_found", exact_match=False,
                                    candidates=cands[:10], evidence=ev)
            if len(hits) > 1:
                return CheckOutcome(status="ambiguous", exact_match=False, evidence=ev,
                                    candidates=[c for c in cands if int(c["external_id"]) in hits])
            tmdb_id = next(iter(hits))
            ev["matched_by"] = "exact_title+country"
        else:
            ev["matched_by"] = "tmdb_id"
        tv = api.get_json(f"/tv/{tmdb_id}", {"language": "ru-RU", "append_to_response": "alternative_titles,translations",
                                             **auth}, meter)
        links = []
        regions = self.config.get("watch_regions") or []
        if regions:
            wp = api.get_json(f"/tv/{tmdb_id}/watch/providers", dict(auth), meter)
            for reg in regions:
                r = (wp.get("results") or {}).get(reg)
                if not r:
                    continue
                for kind in ("flatrate", "free", "ads", "rent", "buy"):
                    for p in r.get(kind, []):
                        links.append({"region": reg, "provider": p.get("provider_name"), "type": kind,
                                      "provider_id": p.get("provider_id"), "url": r.get("link"),
                                      "logo": (LOGO + p["logo_path"]) if p.get("logo_path") else None,
                                      "attribution": "JustWatch"})
        meta = {"tmdb_id": tmdb_id, "name_ru": tv.get("name"), "original_name": tv.get("original_name"),
                "name_en": title_in(tv, "en"), "alt_titles": alt_titles(tv),
                "number_of_episodes": tv.get("number_of_episodes"), "number_of_seasons": tv.get("number_of_seasons"),
                "first_air_date": tv.get("first_air_date"), "status": tv.get("status"),
                "origin_country": tv.get("origin_country"), "genres": [g.get("name") for g in tv.get("genres", [])],
                "poster": ({"url": POSTER + tv["poster_path"], "source": "tmdb", "licence": "TMDB terms, attribution required"}
                           if tv.get("poster_path") else None)}
        return CheckOutcome(status="found", exact_match=True, matched_external_id=str(tmdb_id),
                            matched_title=tv.get("name"), expected_episodes=tv.get("number_of_episodes"),
                            official_links=links, evidence=ev, metadata=meta)
