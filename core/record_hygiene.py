"""Single source of truth for detecting HTML-chrome & synthetic-junk arrest records.

Used in two places:
1. ``BaseScraper.run()`` — prevents broken legacy parsers (e.g. SmartCOP /
   InteropWeb / XML feed layout-table scrapes) from writing junk rows into
   MongoDB in the first place.
2. ``dashboard/routers/stats.py`` (``/api/leads?exclude_junk=true``) — hides
   historical junk rows already present in MongoDB from the Defendants Desk
   and Lead Explorer without deleting data unexpectedly.
"""
from __future__ import annotations

import re
from typing import Any

# Exact placeholder names that are never a real defendant.
_PLACEHOLDER_NAMES = frozenset({
    "",
    "-",
    "--",
    "—",
    "unknown",
    "n/a",
    "na",
    "none",
    "null",
    "tbd",
    "inmate",
    "inmate name",
    "defendant",
    "name",
    "full name",
    "booking",
    "booking number",
    "sorted by",
    "sorted by:",
    "sort by",
    "sort by:",
    "order",
    "order:",
    "search",
    "filter",
    "actions",
    "details",
    "statute",
    "offense",
    "warrant",
    "bond",
    "court",
    "city/state/zip",
    "city/state/zip:",
})

# Regex matching HTML navigation/table UI chrome mistakenly parsed as a name.
_JUNK_NAME_PATTERN = (
    r"^(?:sorted\s*by|sort\s*by|order\s*:|skip\s+to\s+(?:main|content)"
    r"|logout|log\s+out|my\s+account|search\s+results|no\s+(?:records|inmates|results)"
    r"|inmate\s+name|booking\s+(?:number|date|#)|select\s+all|click\s+here"
    r"|previous\s+page|next\s+page|page\s+\d+\s+of\s+\d+|city/state(?:/zip)?\s*:?"
    r"|(?:statute|offense|warrant|bond|court)\s*$)\b"
    r"|^\d+$"
    r"|:\s*$"
    r"|skip\s+to\s+main\s+content"
    r"|logout\s+my\s+account"
    r"|ascending\s+descending"
    r"|https?://"
    r"|<\/?(?:html|div|table|tr|td|script|style|a)\b"
)
JUNK_NAME_RE = re.compile(_JUNK_NAME_PATTERN, re.IGNORECASE)

# Regex matching broken/synthetic booking keys invented by legacy scrapers
# when a portal table didn't match or had no source booking ID.
_JUNK_BOOKING_PATTERN = (
    r"[\r\n]"                                # Multiline scraped HTML table stuffed into booking key
    r"|^_\d{9,11}$"                          # XMLFeedBaseScraper empty-name unix ts (e.g. _1776021045)
    r"|^(?:SORTED_BY|SORT_BY|ORDER)[:_]"     # SmartCOPBaseScraper layout-table key
    r"|SKIP[\s_]+TO[\s_]+MAIN"               # InteropWeb/nav chrome key
    r"|LOGOUT[\s_]+MY[\s_]+ACCOUNT"
    r"|:\s*_\d{8}$"                          # e.g. SORTED_BY:_20261211
    r"|\s.*_\d{8}$"                          # multi-word phrase + _YYYYMMDD
)
JUNK_BOOKING_RE = re.compile(_JUNK_BOOKING_PATTERN, re.IGNORECASE)

_JUNK_CHARGES_PATTERN = r"^Order:\s*\|\s*Ascending\s+Descending$"
JUNK_CHARGES_RE = re.compile(_JUNK_CHARGES_PATTERN, re.IGNORECASE)


def is_junk_name(name: Any, *, allow_blank: bool = False) -> bool:
    """Return True if ``name`` is a placeholder or scraped UI chrome.

    When ``allow_blank=True`` (used by ``BaseScraper.run()``), an empty name on
    a record with a verified source booking number is allowed through so
    listing-only or PII-free synthetic fixtures are not dropped.
    """
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    if not text:
        return not allow_blank
    if text.lower() in _PLACEHOLDER_NAMES:
        return True
    if "|" in text:
        return True
    if JUNK_NAME_RE.search(text):
        return True
    # More than 8 space-separated tokens is almost certainly scraped page chrome,
    # never a defendant's name.
    if len(text.split()) > 8:
        return True
    return False


def is_junk_booking_number(booking_number: Any) -> bool:
    """Return True if ``booking_number`` is an obvious synthetic/chrome fallback."""
    text = str(booking_number or "").strip()
    if not text:
        return True
    return bool(JUNK_BOOKING_RE.search(text))


def is_junk_arrest_record(
    *,
    full_name: Any = "",
    booking_number: Any = "",
    charges: Any = "",
    allow_blank_name: bool = False,
) -> bool:
    """Return True if a scraped arrest row is HTML UI chrome or broken placeholder data."""
    if is_junk_name(full_name, allow_blank=allow_blank_name):
        return True
    if booking_number and is_junk_booking_number(booking_number):
        return True
    if charges and JUNK_CHARGES_RE.match(str(charges).strip()):
        return True
    return False


def junk_arrest_mongo_nor_clauses() -> list[dict]:
    """Return MongoDB ``$nor`` clauses that hide UI-chrome and placeholder junk rows.

    Designed to be combined with any existing ``$nor`` list (e.g. fail-closed
    counties) without clobbering it.
    """
    return [
        {"full_name": None},
        {"full_name": ""},
        {"full_name": {"$exists": False}},
        {"full_name": {"$regex": r"^\s*(?:unknown|n/?a|none|null|-+|—)\s*$", "$options": "i"}},
        {"full_name": {"$regex": _JUNK_NAME_PATTERN, "$options": "i"}},
        {"booking_number": {"$regex": _JUNK_BOOKING_PATTERN, "$options": "i"}},
        {"charges": {"$regex": _JUNK_CHARGES_PATTERN, "$options": "i"}},
    ]
