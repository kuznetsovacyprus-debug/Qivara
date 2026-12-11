"""Source registry: candidate sources from the Source Intelligence spec (§2).

Candidates are listed so the owner can review them; they are NOT verified integrations or grants of access.
Each is seeded disabled, is_candidate=True and with every permission off. Gates refuse all requests to a
candidate until an admin records a terms review (and, for text, collection permission with evidence).
Domains are only those given in the spec; ReadTheDrama and MyDramaNovel have no domain there and are not seeded.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Source

CANDIDATES = [
    {"domain": "jjwxc.net", "name": "Jinjiang Literature City (晋江文学城)", "roles": ["metadata", "text"]},
    {"domain": "qidian.com", "name": "Qidian (起点中文网)", "roles": ["metadata", "text"]},
    {"domain": "fanqienovel.com", "name": "Fanqie Novel (番茄小说)", "roles": ["metadata", "text"]},
    {"domain": "qimao.com", "name": "Qimao (七猫)", "roles": ["metadata", "text"]},
    {"domain": "hongxiu.com", "name": "Hongxiu (红袖添香)", "roles": ["metadata", "text"]},
    {"domain": "zongheng.com", "name": "Zongheng (纵横中文网)", "roles": ["metadata", "text"]},
    {"domain": "17k.com", "name": "17K (17K小说网)", "roles": ["metadata", "text"]},
    {"domain": "gongzicp.com", "name": "Changpei (长佩文学)", "roles": ["metadata", "text"]},
    {"domain": "vsedoramy.ru", "name": "Vsedoramy (drama discovery)", "roles": ["drama_discovery"],
     "allowed_paths": ["/chinese-drama/"]},
    {"domain": "novelupdates.com", "name": "Novel Updates (translation discovery)",
     "roles": ["translation_discovery"]},
]


def seed_candidates(db: Session) -> list[str]:
    """Insert missing candidates (idempotent). Existing rows, including reviewed ones, are never modified."""
    added = []
    for c in CANDIDATES:
        if db.scalar(select(Source.id).where(Source.domain == c["domain"])):
            continue
        db.add(Source(name=c["name"], domain=c["domain"], base_url=f"https://{c['domain']}/", status="disabled",
                      is_candidate=True, collection_allowed=False, metadata_allowed=False,
                      work_rights_required=True, roles=c["roles"], allowed_paths=c.get("allowed_paths", []),
                      source_kind="web", rate_limit_per_minute=6, max_concurrency=1, health_status="unknown",
                      notes="Candidate from Source Intelligence spec v1.0. Not reviewed; no access granted."))
        added.append(c["domain"])
    db.flush()
    return added
