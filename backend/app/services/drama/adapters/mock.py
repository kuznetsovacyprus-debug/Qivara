"""MOCK adapter. Deterministic, offline, clearly labelled: every result it produces has is_mock=true and is
kept apart from live results in reports. Fixture: fixtures/drama/mock_provider_catalog.json."""
import json
import os

from app.services.drama.adapters.base import (
    Adapter,
    CheckOutcome,
    DramaQuery,
    EpisodeSource,
    Meter,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
)
from app.services.drama.normalize import norm_title

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))), "fixtures", "drama", "mock_provider_catalog.json")


def load_fixture(path: str | None = None) -> dict:
    with open(path or FIXTURE, encoding="utf-8") as f:
        return json.load(f)


class MockAdapter(Adapter):
    key = "mock"
    requires_credential = False
    docs_status = "confirmed"
    default_embed_hosts = ["player.mock-provider.test"]

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        data = load_fixture(self.config.get("fixture"))
        catalog = data["providers"].get(self.config.get("catalog", "mock_a"), {})
        meter.calls += 1
        meter.units += 1
        titles = {norm_title(t) for t in q.titles()}
        sim = {norm_title(k): v for k, v in catalog.get("simulate", {}).items()}
        for t in titles:
            if t in sim:
                kind = sim[t]
                if kind == "429":
                    raise ProviderRateLimited("MOCK HTTP 429", retry_after=1)
                if kind == "timeout":
                    raise ProviderTimeout("MOCK timeout")
                raise ProviderHTTPError("MOCK HTTP 500", retryable=False, code="http_500")
        hits = [it for it in catalog.get("items", []) if titles & {norm_title(x) for x in it["titles"]}]
        if not hits:
            return CheckOutcome(status="not_found", exact_match=False, expected_episodes=q.expected_episodes,
                                evidence={"mock": True})
        if len(hits) > 1:
            return CheckOutcome(status="ambiguous", exact_match=False, evidence={"mock": True},
                                candidates=[{"external_id": h["id"], "title": h["titles"][0]} for h in hits])
        it = hits[0]
        host = it.get("embed_host_override") or self.default_embed_hosts[0]  # fixture for allowlist tests
        eps = []
        for e in it["episodes"]:
            eps.append(EpisodeSource(
                season=e.get("season", 1), number=e["number"], external_id=f"{it['id']}:{e['number']}",
                embed_url=f"https://{host}/embed/{it['id']}/{e['number']}",
                audio_languages=e.get("audio", ["unknown"]), subtitle_languages=e.get("subs", ["unknown"]),
                dubbing_studio=e.get("studio"), quality=e.get("quality"), region_rules=it.get("region_rules", {})))
        full = [e for e in it["episodes"] if e.get("full", True)]
        return CheckOutcome(
            status="found", exact_match=True, matched_external_id=it["id"], matched_title=it["titles"][0],
            full_episodes=len(full), expected_episodes=q.expected_episodes or it.get("expected_episodes"),
            audio_languages=sorted({a for e in it["episodes"] for a in e.get("audio", ["unknown"])}),
            subtitle_languages=sorted({s for e in it["episodes"] for s in e.get("subs", ["unknown"])}),
            dubbing_studios=sorted({e["studio"] for e in it["episodes"] if e.get("studio")}),
            qualities=sorted({e["quality"] for e in it["episodes"] if e.get("quality")}),
            geo_restrictions=it.get("region_rules") if "region_rules" in it else None,
            embed_available=it.get("embed", True), episodes=eps, evidence={"mock": True, "fixture_id": it["id"]})
