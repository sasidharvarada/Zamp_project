"""Pure text helpers: name normalisation, money and date parsing. No domain knowledge."""

from __future__ import annotations

import re
from datetime import date, timedelta

from .models import Money

LEGAL_SUFFIXES = frozenset(
    "PVT PRIVATE LTD LIMITED LLP LLC SAS CORP CORPORATION INC CO COMPANY GMBH PLC".split()
)

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")
_WORD = re.compile(r"[A-Za-z]+")


def compact(text: str) -> str:
    """'Zenith Logistics Pvt. Ltd' -> 'ZENITHLOGISTICSPVTLTD'."""
    return _NON_ALNUM.sub("", text.upper())


def name_words(text: str) -> list[str]:
    return [w.upper() for w in _WORD.findall(text)]


def core_name(text: str) -> str:
    """Compact name without legal-form suffixes: 'Zenith Logistics Pvt Ltd' -> 'ZENITHLOGISTICS'."""
    return "".join(w for w in name_words(text) if w not in LEGAL_SUFFIXES)


# --------------------------------------------------------------------------- money

_CURRENCY = r"(?:INR|Rs\.?|₹|RS\.?)"
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_MONEY = re.compile(
    rf"(?P<cur>{_CURRENCY})\s*(?P<num>{_NUMBER})\s*(?P<unit>lakhs?|lacs?|crores?|cr\b)?"
    rf"|(?P<num2>{_NUMBER})\s*(?P<unit2>lakhs?|lacs?|crores?)",
    re.IGNORECASE,
)
_UNIT = {"lakh": 1e5, "lac": 1e5, "crore": 1e7, "cr": 1e7}


def parse_inr_amounts(text: str) -> list[Money]:
    """Find rupee amounts: 'INR 1,45,768.94', 'Rs.15,930.00', '₹0.52 lakh', '1.2 crore'.

    Amounts in lakh/crore are rounded by the writer, so they carry a tolerance of half
    their last stated digit.
    """
    out: list[Money] = []
    for m in _MONEY.finditer(text):
        num = m.group("num") or m.group("num2")
        unit = (m.group("unit") or m.group("unit2") or "").lower().rstrip("s")
        try:
            value = float(num.replace(",", ""))
        except ValueError:
            continue
        if unit:
            scale = _UNIT[unit]
            decimals = len(num.split(".")[1]) if "." in num else 0
            out.append(Money(value * scale, tolerance=0.5 * scale / 10**decimals))
        elif value > 0:
            out.append(Money(value))
    return out


# --------------------------------------------------------------------------- dates

_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_WEEKDAYS = {d: i for i, d in enumerate(
    "monday tuesday wednesday thursday friday saturday sunday".split())}
_DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_D_MON = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*\.?(?:\s+(\d{4}))?\b")
_RELATIVE = re.compile(r"\b(today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
                       re.IGNORECASE)


def parse_date(text: str) -> date | None:
    """An absolute date: ISO first (the kit's format), then 23/07/2026, '3 Aug 2026', or an
    RFC 2822 email header ('Mon, 03 Aug 2026 10:00:00 +0530')."""
    text = text or ""
    m = _ISO.search(text)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DMY.search(text)
    if m:
        return _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    for m in _D_MON.finditer(text):
        month = _MONTHS.get(m.group(2).lower())
        if month and m.group(3):
            return _safe_date(int(m.group(3)), month, int(m.group(1)))
    return None


_AMOUNT_NOISE = re.compile(r"[₹,\s]|INR|Rs\.?", re.IGNORECASE)


def parse_amount(text: str) -> float | None:
    """'123880.00', '1,23,880.00', '₹ 1,23,880', '(14,750.00)' -> float; junk -> None."""
    raw = (text or "").strip()
    negative = raw.startswith("(") and raw.endswith(")")
    raw = _AMOUNT_NOISE.sub("", raw.strip("()"))
    try:
        value = float(raw)
    except ValueError:
        return None
    return -value if negative else value


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def find_payment_date(text: str, sent: date) -> date | None:
    """The first date-like expression in `text`, resolved relative to the email date."""
    candidates: list[tuple[int, date]] = []
    for m in _DMY.finditer(text):
        d = _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d:
            candidates.append((m.start(), d))
    for m in _D_MON.finditer(text):
        month = _MONTHS.get(m.group(2).lower())
        if not month:
            continue
        year = int(m.group(3)) if m.group(3) else sent.year
        d = _safe_date(year, month, int(m.group(1)))
        if d and not m.group(3) and d > sent + timedelta(days=31):
            d = _safe_date(year - 1, month, int(m.group(1)))
        if d:
            candidates.append((m.start(), d))
    for m in _RELATIVE.finditer(text):
        word = m.group(1).lower()
        if word == "today":
            d = sent
        elif word == "yesterday":
            d = sent - timedelta(days=1)
        else:  # most recent such weekday, on or before the email date
            d = sent - timedelta(days=(sent.weekday() - _WEEKDAYS[word]) % 7)
        candidates.append((m.start(), d))
    plausible = [(pos, d) for pos, d in candidates if sent - timedelta(days=60) <= d <= sent + timedelta(days=7)]
    return min(plausible)[1] if plausible else None
