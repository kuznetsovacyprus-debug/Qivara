"""Image bytes: hashes, perceptual hash, technical quality checks and Factory's own media storage.

Only interim and generated files are stored here; Drama stills stay in Drama's library."""
import hashlib
import io
import os
import uuid
from pathlib import Path

import numpy as np
from PIL import Image, UnidentifiedImageError

from app.core.config import get_settings
from app.core.errors import ValidationFailed

MAX_BYTES = 25 * 1024 * 1024


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dct_matrix(n: int) -> np.ndarray:
    k = np.arange(n)
    m = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / (2 * n)) * np.sqrt(2 / n)
    m[0, :] = np.sqrt(1 / n)
    return m


_D32 = _dct_matrix(32)


def phash(img: Image.Image) -> str:
    """64-bit DCT perceptual hash (32x32 greyscale, top-left 8x8 low frequencies vs their median)."""
    g = np.asarray(img.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    low = (_D32 @ g @ _D32.T)[:8, :8].flatten()
    med = np.median(low[1:])
    bits = 0
    for v in low:
        bits = (bits << 1) | int(v > med)
    return f"{bits:016x}"


def hamming(a: str | None, b: str | None) -> int:
    if not a or not b:
        return 64
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def inspect(data: bytes) -> dict:
    """Decode and describe an image. Raises ValidationFailed for non-images / broken files."""
    if len(data) > MAX_BYTES:
        raise ValidationFailed("image too large", code="image_too_large")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ValidationFailed(f"not a readable image: {e}", code="image_unreadable") from None
    return {"width": img.width, "height": img.height, "format": (img.format or "").lower(), "bytes": len(data),
            "sha256": sha256(data), "phash": phash(img), "_img": img}


def technical_quality(info: dict, rules: dict) -> list[str]:
    """Reasons to reject on technical grounds only (content checks come from the AI analysis)."""
    reasons = []
    w, h = info.get("width") or 0, info.get("height") or 0
    if min(w, h) < int(rules.get("min_short_side", 480)):
        reasons.append("low_resolution")
    if w and h and max(w / h, h / w) > float(rules.get("max_aspect", 3.2)):
        reasons.append("extreme_aspect")  # long strips are usually collages or banners with text
    img = info.get("_img")
    if img is not None:
        g = np.asarray(img.convert("L").resize((64, 64)), dtype=np.float64)
        if g.std() < float(rules.get("min_contrast_std", 6)):
            reasons.append("blank_or_damaged")
    return reasons


def storage_root() -> Path:
    return Path(get_settings().media_storage_dir)


def store(data: bytes, ext: str = "png") -> str:
    key = f"{uuid.uuid4().hex[:2]}/{uuid.uuid4().hex}.{ext.strip('.') or 'bin'}"
    p = storage_root() / key
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)
    return key


def path_of(key: str) -> Path:
    root = storage_root().resolve()
    p = (root / key).resolve()
    if root not in p.parents:
        raise ValidationFailed("bad storage key", code="bad_key")
    return p


def thumbnail(data: bytes, max_side: int = 512) -> bytes:
    img = Image.open(io.BytesIO(data))
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "WEBP", quality=80)
    return buf.getvalue()


def data_url(data: bytes, fmt: str = "png") -> str:
    import base64

    mime = {"jpg": "jpeg"}.get(fmt, fmt) or "png"
    return f"data:image/{mime};base64," + base64.b64encode(data).decode()
