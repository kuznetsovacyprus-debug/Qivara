"""Title and name normalization for the Title Registry.

Keys are exact-match keys of one spelling, made insensitive to case, width, punctuation, simplified/traditional
script and the ё/е spelling. Different words stay different. Pinyin keys are deliberately weak (homophones,
polyphonic characters) and are only ever a supporting signal, never enough to link two works.

Script conversion uses OpenCC (opencc-python-reimplemented) and pinyin uses pypinyin when installed; without
them simplified/traditional variants and pinyin are simply not derived (keys still work for the given spelling).
"""
import itertools
import re
import unicodedata
from functools import lru_cache

try:  # optional, pure Python
    from opencc import OpenCC  # type: ignore

    _T2S, _S2T = OpenCC("t2s"), OpenCC("s2t")
except Exception:  # noqa: BLE001
    _T2S = _S2T = None
try:
    from pypinyin import Style, pinyin  # type: ignore
except Exception:  # noqa: BLE001
    pinyin = None  # type: ignore

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)
_BRACKETS = re.compile(r"[（(【\[《〈「『][^）)】\]》〉」』]*[）)】\]》〉」』]")
_SEASON = re.compile(r"(第[一二三四五六七八九十百\d]+[季部]|season\s*\d+|сезон\s*\d+|\d+\s*сезон|\s[2-9]$)", re.I)
_ARTICLES = re.compile(r"^(the|a|an)\s+", re.I)
_LATIN_ONLY = re.compile(r"^[a-z\s'\-]+$", re.I)


def has_cjk(s: str | None) -> bool:
    return bool(s) and bool(_CJK.search(s))


@lru_cache(maxsize=20000)
def to_simplified(s: str) -> str:
    return _T2S.convert(s) if (_T2S and s) else s


@lru_cache(maxsize=20000)
def to_traditional(s: str) -> str:
    return _S2T.convert(s) if (_S2T and s) else s


def _base(s: str) -> str:
    t = unicodedata.normalize("NFKC", s).casefold().replace("ё", "е")
    if has_cjk(t):
        t = to_simplified(t)
    return t


def norm_key(title: str | None) -> str:
    """Exact key of one spelling: '長相思' == '长相思', 'The Legend of Shen Li' == 'legend of shen li'."""
    if not title:
        return ""
    t = _ARTICLES.sub("", _base(title).strip())
    return _NON_WORD.sub("", t)[:800]


def base_key(title: str | None) -> str:
    """norm_key without bracketed notes and season markers ('长相思 第二季' -> '长相思'). Weaker than norm_key."""
    if not title:
        return ""
    t = _BRACKETS.sub(" ", _base(title))
    t = _SEASON.sub(" ", t)
    return norm_key(t)


def pinyin_keys(title: str | None, limit: int = 8) -> set[str]:
    """Toneless pinyin letters, e.g. {'changxiangsi', 'zhangxiangsi'} for 长相思 (polyphones expanded, capped).
    A Latin-only title is its own pinyin key ('Chang Xiang Si' -> 'changxiangsi')."""
    if not title:
        return set()
    t = _base(title)
    if not has_cjk(t):
        return {_NON_WORD.sub("", t)} if _LATIN_ONLY.match(t.strip() or "-") else set()
    if pinyin is None:
        return set()
    chars = _NON_WORD.sub("", t)
    phrase = ["".join(x[0] for x in pinyin(chars, style=Style.NORMAL, errors="ignore") if x)]
    per_char = [pinyin(ch, style=Style.NORMAL, heteronym=True, errors="ignore") for ch in chars]
    options = [(p[0][:2] if p and p[0] else [ch]) for ch, p in zip(chars, per_char, strict=True)]
    combos = itertools.islice(itertools.product(*options), limit)
    return {k for k in [*phrase, *("".join(c) for c in combos)] if k}


def pinyin_display(title: str | None) -> str | None:
    if not title or pinyin is None or not has_cjk(title):
        return None
    words = pinyin(to_simplified(title), style=Style.NORMAL, errors="ignore")
    return " ".join(w[0] for w in words if w).strip() or None


def script_variants(title: str) -> dict[str, str]:
    """{'zh_hans': .., 'zh_hant': .., 'pinyin': ..} derived from a Chinese title; {} for other titles."""
    if not has_cjk(title):
        return {}
    out = {"zh_hans": to_simplified(title), "zh_hant": to_traditional(to_simplified(title))}
    p = pinyin_display(title)
    if p:
        out["pinyin"] = p
    return out


def author_key(name: str | None) -> str:
    return norm_key(name)


def text_shingles(text: str | None, n: int = 2) -> set[str]:
    """Character n-grams of a description (CJK) or word set (other scripts), for cheap similarity."""
    if not text:
        return set()
    t = _base(text)
    if has_cjk(t):
        t = "".join(_CJK.findall(t))
        return {t[i:i + n] for i in range(len(t) - n + 1)}
    return {w for w in _NON_WORD.split(t) if len(w) > 3}


def similarity(a: str | None, b: str | None) -> float | None:
    """Jaccard similarity of shingles; None when either side is unknown."""
    sa, sb = text_shingles(a), text_shingles(b)
    if not sa or not sb:
        return None
    return len(sa & sb) / len(sa | sb)
