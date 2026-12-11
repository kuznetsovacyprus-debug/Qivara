"""Candidates without a verified public contract (research of 2026-12-11).

Nothing here sends a request. Each adapter reports BLOCKED with the reason and what the owner needs to
provide. When official documentation and a key arrive, replace the class with a real adapter and tests.
"""
from app.services.drama.adapters.base import Adapter, CheckOutcome, DramaQuery, Meter

SETUP = [
    {"name": "docs_url", "label": "Official API documentation URL"},
    {"name": "credential", "label": "API key / token (stored encrypted)", "secret": True},
    {"name": "allowed_embed_hosts", "label": "Embed hosts allowed by the provider"},
    {"name": "rights_evidence", "label": "Written permission / partner agreement reference"},
]


class _Unverified(Adapter):
    docs_status = "missing"
    setup_fields = SETUP

    def check(self, q: DramaQuery, meter: Meter) -> CheckOutcome:
        return CheckOutcome(status="blocked", error_code="no_verified_contract", error_message=self.blocked_reason)


class KodikAdapter(_Unverified):
    key = "kodik"
    docs_status = "unofficial"
    docs_url = "https://docs.rs/crate/kodik-api/latest/source/README.md"
    blocked_reason = ("Kodik: no public official documentation found. API access and docs are issued to partners "
                      "with a token; only unofficial third-party wrappers describe the API. Needed: partner token, "
                      "official docs from the Kodik partner panel, list of allowed embed domains.")


class MoStreamAdapter(_Unverified):
    key = "mostream"
    blocked_reason = ("MoStream: no official API or embed documentation found by web search on 2026-12-11. "
                      "Needed: the provider's official site/docs URL, terms of use and a key if required.")


class DramaBosAdapter(_Unverified):
    key = "dramabos"
    blocked_reason = ("DramaBos: no official API found. Search results are third-party scrapers of short-drama "
                      "apps (DramaBox, ReelShort) that extract streams, which this project must not use. Needed: "
                      "an official partner API or embed program and written permission.")


class MoviesNexusAdapter(_Unverified):
    key = "movies_nexus"
    blocked_reason = ("Movies Nexus: no official API documentation found on 2026-12-11. Needed: official docs URL, "
                      "terms, key and allowed embed hosts.")


class DramaApiAdapter(_Unverified):
    key = "dramaapi"
    blocked_reason = ("DramaAPI: no official service with this name found; results were unofficial scrapers. "
                      "Needed: the exact service URL, official docs, terms and key.")
