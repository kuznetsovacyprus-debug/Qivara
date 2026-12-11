"""Episode links entered by a person for providers without a search API (Rutube, VK Video, ...).

Links are stored as video ids in drama.external_ids[<provider slug>] = {"<episode>": "<id>"}; the provider's
adapter verifies them on the next tester run and only then are they stored as playable sources. Only
recognised URL shapes on the provider's own hosts are accepted: the server never fetches a pasted URL.
"""
import re
from urllib.parse import parse_qs, urlsplit

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.errors import ValidationFailed
from app.models import Drama, VideoProvider
from app.services import audit
from app.services.audit import Actor
from app.services.drama.urls import host_in

RUTUBE_ID = re.compile(r"^[0-9a-f]{32}$")
VK_ID = re.compile(r"^-?\d{1,20}_\d{1,20}(?:_[0-9a-f]{1,40})?$")  # owner_video[_hash]


def parse_rutube(url: str) -> str:
    p = urlsplit(url.strip())
    if p.scheme != "https" or not host_in(p.hostname or "", ["rutube.ru"]):
        raise ValidationFailed("Rutube link must be https://rutube.ru/...", code="manual_link_host")
    m = re.search(r"/(?:video|play/embed|shorts)/([0-9a-f]{32})", p.path)
    if not m:
        raise ValidationFailed("Rutube link must look like https://rutube.ru/video/<32 hex>/", code="manual_link_shape")
    return m.group(1)


def parse_vk(url: str) -> str:
    p = urlsplit(url.strip())
    if p.scheme != "https" or not host_in(p.hostname or "", ["vk.com", "vkvideo.ru", "vk.ru"]):
        raise ValidationFailed("VK link must be https://vkvideo.ru/... or https://vk.com/...", code="manual_link_host")
    if p.path.endswith("video_ext.php"):
        qs = parse_qs(p.query)
        oid, vid, h = (qs.get("oid") or [""])[0], (qs.get("id") or [""])[0], (qs.get("hash") or [""])[0]
        vid_s = f"{oid}_{vid}" + (f"_{h}" if h else "")
    else:
        m = re.search(r"video(-?\d+_\d+)", p.path + "?" + p.query)
        if not m:
            raise ValidationFailed("VK link must look like https://vkvideo.ru/video-123_456", code="manual_link_shape")
        vid_s = m.group(1)
    if not VK_ID.match(vid_s):
        raise ValidationFailed("VK video id not recognised", code="manual_link_shape")
    return vid_s


PARSERS = {"rutube": parse_rutube, "vk": parse_vk}


def set_links(db: Session, actor: Actor, d: Drama, p: VideoProvider, links: dict) -> dict:
    """links: {"1": "https://...", "2": "..."}; an empty value removes that episode."""
    parser = PARSERS.get(p.adapter)
    if parser is None:
        raise ValidationFailed(f"manual links are not supported for adapter {p.adapter}", code="manual_link_adapter")
    if p.rights_status == "denied":
        raise ValidationFailed("rights_status is 'denied' for this provider", code="rights_denied")
    current = dict((d.external_ids or {}).get(p.slug) or {})
    for ep, url in links.items():
        try:
            n = int(ep)
        except (TypeError, ValueError):
            raise ValidationFailed(f"episode number must be an integer: {ep!r}", code="manual_link_episode") from None
        if not 1 <= n <= 2000:
            raise ValidationFailed("episode number out of range", code="manual_link_episode")
        if not url:
            current.pop(str(n), None)
            continue
        current[str(n)] = parser(str(url))
    d.external_ids = {**(d.external_ids or {}), p.slug: current}
    flag_modified(d, "external_ids")
    audit.record(db, actor, "drama.manual_links", "drama", d.id, {"provider": p.slug, "episodes": sorted(current, key=int)})
    db.flush()
    return current
