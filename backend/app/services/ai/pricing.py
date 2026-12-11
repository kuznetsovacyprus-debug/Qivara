import re
from decimal import Decimal

_CJK = re.compile(r"[㐀-鿿豈-﫿　-〿＀-￯]")


def estimate_tokens(text: str) -> int:
    """Conservative estimate when the provider has not reported usage yet.

    CJK characters are counted as ~1 token each; other text as ~1 token per 3.5 chars. Real usage reported by
    the provider always replaces this estimate in the ledger.
    """
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    other = len(text) - cjk
    return int(cjk * 1.0 + other / 3.5) + 1


def cost(input_tokens: int, output_tokens: int, in_price_mtok, out_price_mtok, cached_tokens: int = 0,
         cached_price_mtok=None) -> Decimal:
    inp = Decimal(input_tokens - cached_tokens) * Decimal(in_price_mtok)
    if cached_tokens:
        cp = Decimal(cached_price_mtok) if cached_price_mtok is not None else Decimal(in_price_mtok)
        inp += Decimal(cached_tokens) * cp
    return ((inp + Decimal(output_tokens) * Decimal(out_price_mtok)) / Decimal(1_000_000)).quantize(Decimal("0.000001"))


def effective_prices(pin, pout, pcached, rules: dict | None, input_tokens: int, at=None) -> tuple:
    """Prices for one request: a tier by input size (the whole request is billed at that tier, as Qwen and
    Claude Haiku price it) and a time-of-day multiplier (DeepSeek peak hours). Stored prices are the base
    (lowest) rates; rules come from the model's catalog entry, never from code."""
    from datetime import UTC, datetime

    rules = rules or {}
    for t in sorted(rules.get("tiers") or [], key=lambda t: t.get("max_input_tokens") or 10**12):
        if input_tokens <= (t.get("max_input_tokens") or 10**12):
            pin = t.get("input", pin)
            pout = t.get("output", pout)
            pcached = t.get("cached", pcached)
            break
    peak = rules.get("peak")
    if peak:
        now = at or datetime.now(UTC)
        hm = now.strftime("%H:%M")
        if now.weekday() in (peak.get("weekdays") or [0, 1, 2, 3, 4]) and any(
                a <= hm < b for a, b in peak.get("utc_windows") or []):
            m = Decimal(str(peak.get("multiplier", 1)))
            pin, pout = Decimal(str(pin)) * m, Decimal(str(pout)) * m
            pcached = Decimal(str(pcached)) * m if pcached is not None else None
    return pin, pout, pcached
