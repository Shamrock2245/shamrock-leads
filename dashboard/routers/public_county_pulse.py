"""Zero-PII Public Live County Pulse API for www.shamrockbailbonds.biz.

Provides fast, 5-minute cached aggregate statistics for Florida county landing
pages and the website bail calculator so public pages stay fresh with live
local booking volume, typical bond ranges, and verified jail/courthouse info.

SOC II / Privacy Guarantee:
  - Strictly ZERO PII: never queries or returns defendant names, booking
    numbers, case numbers, charges, DOBs, phones, emails, or individual rows.
  - Only aggregate counts and rounded median/percentile bond amounts (when >=3
    numeric bonds exist in the window) plus public county directory facts.
"""
from __future__ import annotations

import logging
import re
import time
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
_CORE_SWFL_COUNTIES = ("lee", "collier", "charlotte", "sarasota", "manatee", "hendry", "desoto", "glades")
_ALLOWED_PUBLIC_ORIGINS = frozenset(
    {
        "https://www.shamrockbailbonds.biz",
        "https://shamrockbailbonds.biz",
        "https://paperwork.shamrockbailbonds.biz",
        "https://leads.shamrockbailbonds.biz",
    }
)


def _cors_headers(request: Request) -> dict[str, str]:
    headers = {"Cache-Control": "public, max-age=300"}
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin in _ALLOWED_PUBLIC_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"
    return headers


def _round_250(val: float) -> int:
    return int(round(val / 250.0) * 250)


async def _compute_county_pulse(county_raw: str) -> dict[str, Any]:
    county_key, county_display = _clean_county_key(county_raw)
    if not county_key:
        county_key, county_display = "lee", "Lee"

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
        county_pat = {"$regex": f"^{re.escape(county_display)}$", "$options": "i"}
        # Projection excludes ALL PII fields — only scraped_at and numeric bond amount!
        rows = await arrests.find(
            {"county": county_pat, "scraped_at": {"$gte": since_7d.isoformat()}},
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

    bond_range = None
    if len(bond_values) >= 3:
        bond_values.sort()
        p25 = bond_values[len(bond_values) // 4]
        p75 = bond_values[(len(bond_values) * 3) // 4]
        bond_range = {
            "median_bond": _round_250(float(median(bond_values))),
            "typical_min": _round_250(float(p25)),
            "typical_max": _round_250(float(p75)),
            "sample_size": len(bond_values),
        }

    jail = FL_COUNTY_JAIL_INFO.get(county_key) or {}
    court = FL_COUNTY_COURTHOUSE_INFO.get(county_key) or {}
    payload = {
        "success": True,
        "county": county_display,
        "county_slug": county_key.replace(" ", "-"),
        "state": "FL",
        "updated_at": now.isoformat(),
        "bookings_24h": bookings_24h,
        "bookings_7d": bookings_7d,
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


@public_county_pulse_bp.get("/county-pulse")
async def public_county_pulse_summary(request: Request):
    """Zero-PII aggregate pulse for core SWFL counties."""
    results = [await _compute_county_pulse(c) for c in _CORE_SWFL_COUNTIES]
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
    data = await _compute_county_pulse(county)
    return JSONResponse(data, headers=_cors_headers(request))
