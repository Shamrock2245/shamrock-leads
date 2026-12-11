"""Zero-PII Public Live County Pulse API for www.shamrockbailbonds.biz.

Provides fast, 5-minute cached aggregate statistics for Florida county landing
pages and the website bail calculator so public pages stay fresh with live
local booking volume, typical bond ranges, and verified jail/courthouse info.

SOC II / Privacy Guarantee:
  - Strictly ZERO PII: never queries or returns defendant names, booking
    numbers, case numbers, charges, DOBs, phones, emails, or individual rows.
  - Counts below 5 are suppressed. Published counts are floored to a multiple
    of 5. Bond percentiles are published only when at least 8 numeric bonds
    exist, and the exact sample size is not returned.
  - Only Florida counties in the public jail directory are accepted.
  - Unauthenticated. Per-IP and process-wide rate limits apply.
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from dashboard.deps import get_collection
from dashboard.routers.shannon_voice_lookup import FL_COUNTY_JAIL_INFO, _clean_county_key, _parse_bond_amount
from dashboard.routers.shannon_voice_tools import FL_COUNTY_COURTHOUSE_INFO

logger = logging.getLogger(__name__)

public_county_pulse_bp = APIRouter(prefix="/api/public", tags=["public_county_pulse"])

_PULSE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PULSE_TTL_SECS = 300.0
_MIN_PUBLIC_COUNT = 5
_MIN_BOND_SAMPLE = 8
_CORE_SWFL_COUNTIES = ("lee", "collier", "charlotte", "sarasota", "manatee", "hendry", "desoto", "glades")
_ALLOWED_COUNTY_KEYS = frozenset(FL_COUNTY_JAIL_INFO)
_ALLOWED_PUBLIC_ORIGINS = frozenset(
    {
        "https://www.shamrockbailbonds.biz",
        "https://shamrockbailbonds.biz",
        "https://paperwork.shamrockbailbonds.biz",
        "https://leads.shamrockbailbonds.biz",
    }
)
_RATE_WINDOW_SECS = 60.0
_RATE_MAX_PER_IP = 30
_RATE_MAX_GLOBAL = 120
_RATE_HITS: dict[str, deque[float]] = defaultdict(deque)
_RATE_GLOBAL: deque[float] = deque()


def _cors_headers(request: Request) -> dict[str, str]:
    headers = {"Cache-Control": "public, max-age=300"}
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin in _ALLOWED_PUBLIC_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"
    return headers


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "unknown"


def _prune(bucket: deque[float], now: float) -> None:
    cutoff = now - _RATE_WINDOW_SECS
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


def pulse_rate_allowed(ip: str, *, now: float | None = None) -> bool:
    """Token bucket. False when this IP or the process is over the public cap."""
    stamp = time.monotonic() if now is None else now
    ip_bucket = _RATE_HITS[ip or "unknown"]
    _prune(ip_bucket, stamp)
    _prune(_RATE_GLOBAL, stamp)
    if len(ip_bucket) >= _RATE_MAX_PER_IP or len(_RATE_GLOBAL) >= _RATE_MAX_GLOBAL:
        return False
    ip_bucket.append(stamp)
    _RATE_GLOBAL.append(stamp)
    return True


def reset_pulse_limits() -> None:
    """Test helper."""
    _RATE_HITS.clear()
    _RATE_GLOBAL.clear()


def _round_250(val: float) -> int:
    return int(round(val / 250.0) * 250)


def _publish_count(n: int) -> int | None:
    """Suppress 1–4. Floor larger counts to a multiple of 5. Zero stays zero."""
    if n <= 0:
        return 0
    if n < _MIN_PUBLIC_COUNT:
        return None
    return (n // _MIN_PUBLIC_COUNT) * _MIN_PUBLIC_COUNT


def _resolve_public_county(county_raw: str) -> tuple[str, str] | None:
    county_key, _display = _clean_county_key(county_raw)
    if county_key not in _ALLOWED_COUNTY_KEYS:
        return None
    display = str((FL_COUNTY_JAIL_INFO.get(county_key) or {}).get("county") or "").strip()
    if not display:
        return None
    return county_key, display


def _unavailable(county_display: str, county_key: str) -> dict[str, Any]:
    return {
        "success": False,
        "unavailable": True,
        "county": county_display,
        "county_slug": county_key.replace(" ", "-"),
        "state": "FL",
        "bookings_24h": None,
        "bookings_7d": None,
        "counts_suppressed": True,
        "bond_range": None,
    }


async def _compute_county_pulse(county_raw: str) -> dict[str, Any] | None:
    resolved = _resolve_public_county(county_raw)
    if resolved is None:
        return None
    county_key, county_display = resolved

    now_mono = time.monotonic()
    cached = _PULSE_CACHE.get(county_key)
    if cached and (now_mono - cached[0]) < _PULSE_TTL_SECS:
        return cached[1]

    now = datetime.now(timezone.utc)
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)

    bookings_24h = 0
    bookings_7d = 0
    bond_values: list[float] = []

    try:
        arrests = get_collection("arrests")
        # Legacy FL arrest records frequently omit "state" (or store ""/None/"Florida"),
        # while non-FL counties (e.g. Lee GA, Lee SC, Charlotte NC) explicitly set "state".
        rows = await arrests.find(
            {
                "$or": [
                    {"state": {"$in": ["FL", "fl", "Florida", "FLORIDA"]}},
                    {"state": None},
                    {"state": ""},
                    {"state": {"$exists": False}},
                ],
                "county": {"$regex": f"^{re.escape(county_display)}$", "$options": "i"},
                "scraped_at": {"$gte": since_7d.isoformat()},
            },
            {"_id": 0, "scraped_at": 1, "bond_amount": 1, "bond_amount_raw": 1},
        ).limit(1500).to_list(length=1500)

        for r in rows:
            bookings_7d += 1
            raw_ts = r.get("scraped_at")
            dt = None
            if isinstance(raw_ts, datetime):
                dt = raw_ts if raw_ts.tzinfo else raw_ts.replace(tzinfo=timezone.utc)
            elif isinstance(raw_ts, str) and raw_ts.strip():
                try:
                    dt = datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    dt = None
            if dt and dt >= since_24h:
                bookings_24h += 1

            amt = _parse_bond_amount(r)
            if amt and 100.0 <= amt <= 500000.0:
                bond_values.append(amt)
    except Exception as exc:
        logger.warning("[county_pulse] aggregate query failed for %s: %s", county_key, type(exc).__name__)
        return _unavailable(county_display, county_key)

    published_24h = _publish_count(bookings_24h)
    published_7d = _publish_count(bookings_7d)
    suppressed = published_24h is None or published_7d is None

    bond_range = None
    if len(bond_values) >= _MIN_BOND_SAMPLE:
        bond_values.sort()
        p25 = bond_values[len(bond_values) // 4]
        p75 = bond_values[(len(bond_values) * 3) // 4]
        bond_range = {
            "median_bond": _round_250(float(median(bond_values))),
            "typical_min": _round_250(float(p25)),
            "typical_max": _round_250(float(p75)),
            "sample_at_least": (len(bond_values) // _MIN_PUBLIC_COUNT) * _MIN_PUBLIC_COUNT,
        }

    jail = FL_COUNTY_JAIL_INFO.get(county_key) or {}
    court = FL_COUNTY_COURTHOUSE_INFO.get(county_key) or {}
    payload = {
        "success": True,
        "unavailable": False,
        "county": county_display,
        "county_slug": county_key.replace(" ", "-"),
        "state": "FL",
        "updated_at": now.isoformat(),
        "bookings_24h": published_24h,
        "bookings_7d": published_7d,
        "counts_suppressed": suppressed,
        "bond_range": bond_range,
        "jail_name": jail.get("jail_name", ""),
        "jail_address": jail.get("jail_address", ""),
        "jail_phone": jail.get("jail_phone", ""),
        "courthouse_name": court.get("name", ""),
        "courthouse_address": court.get("address", ""),
        "first_appearance_schedule": jail.get(
            "first_appearance", "Within 24 hours of arrest under Florida law"
        ),
        "typical_release_window": jail.get(
            "typical_release_window",
            "typically 2 to 6 hours after bond is posted, depending on jail processing volume",
        ),
        "office_phone": "(239) 332-2245",
        "available_24_7": True,
    }
    _PULSE_CACHE[county_key] = (now_mono, payload)
    return payload


def _limited(request: Request) -> JSONResponse | None:
    if pulse_rate_allowed(_client_ip(request)):
        return None
    return JSONResponse(
        {"success": False, "error": "rate_limited"},
        status_code=429,
        headers=_cors_headers(request),
    )


@public_county_pulse_bp.get("/county-pulse")
async def public_county_pulse_summary(request: Request):
    """Zero-PII aggregate pulse for core SWFL counties."""
    limited = _limited(request)
    if limited is not None:
        return limited
    results = []
    for county in _CORE_SWFL_COUNTIES:
        row = await _compute_county_pulse(county)
        if row is not None:
            results.append(row)
    return JSONResponse(
        {
            "success": True,
            "state": "FL",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "counties": results,
        },
        headers=_cors_headers(request),
    )


@public_county_pulse_bp.get("/county-pulse/{county}")
async def public_county_pulse_one(county: str, request: Request):
    """Zero-PII aggregate live pulse for one Florida county."""
    limited = _limited(request)
    if limited is not None:
        return limited
    if _resolve_public_county(county) is None:
        return JSONResponse(
            {"success": False, "error": "unknown_county"},
            status_code=404,
            headers=_cors_headers(request),
        )
    data = await _compute_county_pulse(county)
    if data is None:
        return JSONResponse(
            {"success": False, "error": "unknown_county"},
            status_code=404,
            headers=_cors_headers(request),
        )
    status = 200 if data.get("success") else 503
    return JSONResponse(data, status_code=status, headers=_cors_headers(request))
