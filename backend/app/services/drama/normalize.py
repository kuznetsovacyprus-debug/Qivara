"""Title normalization for exact (never fuzzy) identity keys."""
import re
import unicodedata

_NUM_PREFIX = re.compile(r"^\s*\d{1,4}\s*[.)]\s+")
_SPACES = re.compile(r"\s+")
_PUNCT = re.compile(r"[\"'«»“”„‘’`´.,!?:;…\-–—()\[\]{}·/\\|]+")


def strip_numbering(line: str) -> str:
    return _NUM_PREFIX.sub("", line).strip()


def norm_title(title: str | None) -> str:
    """Case/width/punctuation-insensitive form of one exact title. Different words stay different."""
    if not title:
        return ""
    t = unicodedata.normalize("NFKC", title).casefold().replace("ё", "е")
    t = _PUNCT.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


def import_key(country: str, drama_type: str, title: str, year: int | None) -> str:
    return f"{country.upper()}|{drama_type}|{norm_title(title)}|{year if year else '?'}"[:600]


def same_title(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and norm_title(a) == norm_title(b)
