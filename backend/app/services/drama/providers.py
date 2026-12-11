"""Provider registry seed and admin operations. Idempotent; never overwrites admin-edited values."""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt
from app.core.errors import ValidationFailed
from app.models import VideoProvider
from app.models.drama import RIGHTS_STATUSES
from app.services import audit
from app.services.audit import Actor
from app.services.drama.adapters import REGISTRY

RESEARCHED = date(2026, 12, 11)

SEED = [
    {"slug": "mock", "name": "MOCK provider (test fixtures)", "adapter": "mock", "is_mock": True, "enabled": True,
     "segment": "both", "priority": 900, "allowed_embed_hosts": ["player.mock-provider.test"],
     "notes": "Offline fixture adapter. Results are labelled MOCK and never mixed with live results."},
    {"slug": "youtube", "name": "YouTube (official channels)", "adapter": "youtube", "segment": "both",
     "credential_env": "QD_YOUTUBE_API_KEY", "priority": 100,
     "allowed_embed_hosts": ["youtube-nocookie.com", "youtube.com"], "daily_unit_budget": 9000,
     "cost_per_unit": 0.0, "cost_currency": "USD",
     "config": {"official_channel_ids": [], "region_code": None, "search_units": 100, "max_title_searches": 2},
     "notes": "Free quota (10,000 units/day; search.list limited to 100 calls/day). Add official channel IDs "
              "(e.g. Youku, iQIYI, Tencent Video, Mango TV, CCTV channels) to get exact matches."},
    {"slug": "tmdb", "name": "TMDB (metadata, official watch links)", "adapter": "tmdb", "kind": "metadata",
     "segment": "both", "credential_env": "QD_TMDB_TOKEN", "priority": 10,
     "config": {"watch_regions": ["RU", "US"]},
     "notes": "Metadata only. Commercial use needs a TMDB agreement. Watch-provider data must credit JustWatch."},
    {"slug": "dailymotion", "name": "Dailymotion (official channels)", "adapter": "dailymotion", "segment": "both",
     "priority": 110, "allowed_embed_hosts": ["dailymotion.com"], "cost_per_unit": 0.0, "cost_currency": "USD",
     "config": {"official_owner_ids": ["x1lcmoe", "x61dzce"], "max_title_searches": 3, "max_pages": 2},
     "notes": "Public Data API, no key. Owner allowlist: China Huace Group (x1lcmoe, verified), "
              "MangoTV-Official (x61dzce, verified). Matching needs the drama title + an episode number in the video title."},
    {"slug": "rutube", "name": "Rutube (manual links)", "adapter": "rutube", "segment": "both", "priority": 120,
     "allowed_embed_hosts": ["rutube.ru"], "config": {"official_author_ids": []},
     "notes": "Official embed player; no public search API. Episodes are added as links on the drama page and "
              "verified by the tester (exists, public, not adult, long enough, allowed author)."},
    {"slug": "vk", "name": "VK Video (manual links)", "adapter": "vk", "segment": "both", "priority": 130,
     "credential_env": "QD_VK_TOKEN", "allowed_embed_hosts": ["vkvideo.ru", "vk.com"],
     "config": {"official_owner_ids": []},
     "notes": "Search needs a VK user token with 'video' permission, issued on request to devsupport@corp.vk.com. "
              "Until then episode links are added by hand and only shape-checked."},
    {"slug": "kodik", "name": "Kodik (RU)", "adapter": "kodik", "segment": "long", "credential_env": "QD_KODIK_TOKEN"},
    {"slug": "mostream", "name": "MoStream (EN)", "adapter": "mostream", "segment": "long"},
    {"slug": "dramabos", "name": "DramaBos (short drama)", "adapter": "dramabos", "segment": "short"},
    {"slug": "movies_nexus", "name": "Movies Nexus", "adapter": "movies_nexus", "segment": "long"},
    {"slug": "dramaapi", "name": "DramaAPI", "adapter": "dramaapi", "segment": "both"},
]


def seed(db: Session) -> list[str]:
    created = []
    for s in SEED:
        if db.scalar(select(VideoProvider).where(VideoProvider.slug == s["slug"])):
            continue
        cls = REGISTRY[s["adapter"]]
        p = VideoProvider(slug=s["slug"], name=s["name"], adapter=s["adapter"], kind=s.get("kind", cls.kind),
                          segment=s.get("segment", "both"), is_mock=s.get("is_mock", False),
                          enabled=s.get("enabled", False), priority=s.get("priority", 500),
                          credential_env=s.get("credential_env"), rights_status="assumed",
                          allowed_embed_hosts=s.get("allowed_embed_hosts", list(cls.default_embed_hosts)),
                          docs_url=cls.docs_url, docs_status=cls.docs_status, docs_checked_at=RESEARCHED,
                          config=s.get("config", {}), daily_unit_budget=s.get("daily_unit_budget"),
                          cost_per_unit=s.get("cost_per_unit"), cost_currency=s.get("cost_currency"),
                          notes=s.get("notes") or cls.blocked_reason)
        db.add(p)
        created.append(s["slug"])
    db.flush()
    return created


EDITABLE = ("name", "enabled", "priority", "segment", "credential_env", "rights_status", "rights_evidence",
            "allowed_embed_hosts", "docs_url", "config", "daily_unit_budget", "cost_per_unit", "cost_currency",
            "paid_plan_allowed", "notes")


def update(db: Session, p: VideoProvider, body: dict, actor: Actor) -> VideoProvider:
    changed = []
    if "rights_status" in body and body["rights_status"] not in RIGHTS_STATUSES:
        raise ValidationFailed(f"rights_status must be one of {RIGHTS_STATUSES}", code="rights_status")
    if body.get("rights_status") == "confirmed" and not (body.get("rights_evidence") or p.rights_evidence):
        raise ValidationFailed("confirmed rights need rights_evidence (agreement reference)", code="rights_evidence")
    if "segment" in body and body["segment"] not in ("long", "short", "both"):
        raise ValidationFailed("segment must be long, short or both", code="segment")
    if "allowed_embed_hosts" in body:
        hosts = body["allowed_embed_hosts"] or []
        if not isinstance(hosts, list) or not all(isinstance(h, str) and "." in h and "/" not in h and ":" not in h
                                                  for h in hosts):
            raise ValidationFailed("allowed_embed_hosts must be a list of bare host names", code="hosts")
    if "config" in body and not isinstance(body["config"], dict):
        raise ValidationFailed("config must be an object", code="config")
    if body.get("paid_plan_allowed") and actor.role != "admin":
        raise ValidationFailed("only an admin may allow paid plans", code="paid_plan")
    for k in EDITABLE:
        if k in body:
            setattr(p, k, body[k])
            changed.append(k)
    if body.get("credential"):
        p.credential_enc = encrypt(str(body["credential"]))
        changed.append("credential")
    if body.get("clear_credential"):
        p.credential_enc = None
        changed.append("credential_cleared")
    audit.record(db, actor, "drama.provider_updated", "video_provider", p.id, {"fields": changed})
    return p
