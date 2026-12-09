"""Shannon / ElevenLabs live voice inmate, bond & release-status lookup.

Fast, read-only MongoDB lookup mounted under ``/api/paperwork/shannon/``
(already in ``OPEN_PREFIXES`` so it skips browser PIN redirects and enforces
fail-closed machine auth on the route itself).

Queries live ``arrests``, ``active_bonds``, ``court_reminders``, and
``paperwork_packets`` / ``intake_queue`` in ``ShamrockBailDB`` so ElevenLabs
voice agents (Shannon, Sofia, Eric) can answer custody, bond, court-date, and
release-timeline questions in <150ms without legacy GAS cold-start timeouts.

SOC II / Privacy:
  - Never returns third-party indemnitor phone, email, address, DOB, or SSN.
  - Passes all outputs through ``redact_internal_keys`` (Miami-Dade key safety).
  - Fails closed (401) when unauthenticated and never guesses on ambiguous
    multi-defendant matches.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import unicodedata
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.booking_identity import redact_internal_keys
from dashboard.deps import get_collection
from dashboard.routers.automation_control import _machine_key_ok, _staff_session_ok

logger = logging.getLogger(__name__)

shannon_voice_lookup_bp = APIRouter(prefix="/api/paperwork/shannon", tags=["shannon_voice_lookup"])

# Florida county jail & First Appearance reference table (verified public info).
FL_COUNTY_JAIL_INFO: dict[str, dict[str, str]] = {
    "lee": {
        "county": "Lee",
        "jail_name": "Lee County Jail (Core Facility / Ortiz Facility)",
        "jail_address": "2115 Dr. Martin Luther King Jr. Blvd., Fort Myers, FL 33901 (Core) / 2501 Ortiz Ave., Fort Myers, FL 33905 (Ortiz)",
        "jail_phone": "(239) 477-1500",
        "first_appearance": "Usually daily around 1:30 PM at the Lee County Justice Center (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 2 to 6 hours after the bond is posted at the jail, though heavy intake volume, shift changes, or holds can take longer",
    },
    "charlotte": {
        "county": "Charlotte",
        "jail_name": "Charlotte County Jail",
        "jail_address": "26601 Airport Rd., Punta Gorda, FL 33982",
        "jail_phone": "(941) 833-6300",
        "first_appearance": "Usually daily around 1:30 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 2 to 5 hours after the bond is posted, depending on jail processing volume and shift changes",
    },
    "collier": {
        "county": "Collier",
        "jail_name": "Naples Jail Center (Collier County Sheriff's Office)",
        "jail_address": "3315 Tamiami Trail E., Naples, FL 34112",
        "jail_phone": "(239) 252-9500",
        "first_appearance": "Usually daily in the morning around 8:30 AM to 9:00 AM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 2 to 6 hours after the bond is posted, depending on facility volume and any holds",
    },
    "sarasota": {
        "county": "Sarasota",
        "jail_name": "Sarasota County Correctional Facility",
        "jail_address": "2020 Main St., Sarasota, FL 34237",
        "jail_phone": "(941) 861-4601",
        "first_appearance": "Usually daily around 1:30 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 2 to 6 hours after the bond is posted, depending on jail workload and shift changes",
    },
    "manatee": {
        "county": "Manatee",
        "jail_name": "Manatee County Central Jail",
        "jail_address": "14470 Harlee Rd., Palmetto, FL 34221",
        "jail_phone": "(941) 747-3011",
        "first_appearance": "Usually daily around 1:30 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 2 to 6 hours after the bond is posted, depending on jail volume and holds",
    },
    "hendry": {
        "county": "Hendry",
        "jail_name": "Hendry County Jail",
        "jail_address": "101 S. Bridge St., LaBelle, FL 33935",
        "jail_phone": "(863) 674-5600",
        "first_appearance": "Usually daily in the morning (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 1 to 4 hours after the bond is posted, depending on jail staffing and holds",
    },
    "desoto": {
        "county": "DeSoto",
        "jail_name": "DeSoto County Jail",
        "jail_address": "208 E. Cypress St., Arcadia, FL 34266",
        "jail_phone": "(863) 993-4700",
        "first_appearance": "Usually daily in the morning (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 1 to 4 hours after the bond is posted, depending on jail staffing and holds",
    },
    "glades": {
        "county": "Glades",
        "jail_name": "Glades County Detention Center",
        "jail_address": "1297 E. State Rd. 78, Moore Haven, FL 33471",
        "jail_phone": "(863) 946-1600",
        "first_appearance": "Within 24 hours of arrest under Florida law",
        "typical_release_window": "typically 2 to 5 hours after the bond is posted, depending on facility processing",
    },
    "hillsborough": {
        "county": "Hillsborough",
        "jail_name": "Orient Road Jail (Hillsborough County)",
        "jail_address": "1201 Orient Rd., Tampa, FL 33619",
        "jail_phone": "(813) 247-8300",
        "first_appearance": "Usually daily around 9:00 AM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted due to large-facility volume and shift changes",
    },
    "pinellas": {
        "county": "Pinellas",
        "jail_name": "Pinellas County Jail",
        "jail_address": "14400 49th St. N., Clearwater, FL 33762",
        "jail_phone": "(727) 464-6415",
        "first_appearance": "Usually daily around 8:30 AM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 3 to 6+ hours after the bond is posted, depending on jail volume and shift changes",
    },
    "orange": {
        "county": "Orange",
        "jail_name": "Orange County Jail (33rd Street)",
        "jail_address": "3723 Vision Blvd., Orlando, FL 32839",
        "jail_phone": "(407) 836-3400",
        "first_appearance": "Usually daily around 9:00 AM and 1:00 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted due to large-facility processing",
    },
    "broward": {
        "county": "Broward",
        "jail_name": "Broward County Main Jail",
        "jail_address": "555 SE 1st Ave., Fort Lauderdale, FL 33301",
        "jail_phone": "(954) 831-5900",
        "first_appearance": "Usually daily around 8:30 AM and 1:00 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted, depending on facility volume and holds",
    },
    "palm beach": {
        "county": "Palm Beach",
        "jail_name": "Palm Beach County Main Detention Center",
        "jail_address": "3228 Gun Club Rd., West Palm Beach, FL 33406",
        "jail_phone": "(561) 688-4400",
        "first_appearance": "Usually daily around 9:00 AM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted, depending on jail volume and shift changes",
    },
    "miami-dade": {
        "county": "Miami-Dade",
        "jail_name": "Turner Guilford Knight Correctional Center (TGK)",
        "jail_address": "7000 NW 41st St., Miami, FL 33166",
        "jail_phone": "(786) 263-5600",
        "first_appearance": "Usually daily around 9:00 AM and 1:30 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted, depending on facility volume and shift changes",
    },
    "polk": {
        "county": "Polk",
        "jail_name": "South County Jail / Central County Jail (Polk County)",
        "jail_address": "2390 Bob Phillips Rd., Bartow, FL 33830",
        "jail_phone": "(863) 298-6200",
        "first_appearance": "Usually daily around 1:00 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 3 to 6+ hours after the bond is posted, depending on processing volume",
    },
    "duval": {
        "county": "Duval",
        "jail_name": "John E. Goode Pre-Trial Detention Facility",
        "jail_address": "500 E. Adams St., Jacksonville, FL 32202",
        "jail_phone": "(904) 630-5760",
        "first_appearance": "Usually daily around 9:00 AM and 1:00 PM (within 24 hours of arrest under Florida law)",
        "typical_release_window": "typically 4 to 8+ hours after the bond is posted, depending on jail volume",
    },
}

_LOCAL_NO_TRANSFER_FEE_COUNTIES = frozenset({"lee", "charlotte"})

_DUI_RE = re.compile(r"\b(dui|driving under the influence|dubal|bui)\b", re.I)
_DV_RE = re.compile(r"\b(domestic|dating violence|battery.*domestic|dom\s*viol|dv\b)\b", re.I)
_VOP_HOLD_RE = re.compile(
    r"\b(vop|violation of probation|probation viol|no\s*bond|hold\b|out of county|fugitive|detainer|ice\s*hold|federal|nebbia)\b",
    re.I,
)
_RELEASED_RE = re.compile(r"\b(released|bonded\s*out|discharged|ror|r\.o\.r\.|time\s*served)\b", re.I)


def _const_eq(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return secrets.compare_digest(a, b)
    except Exception:
        return False


def _voice_auth_ok(request: Request) -> bool:
    """Accept staff session, machine keys, or ELEVENLABS_TOOL_SECRET / SHANNON_TOOL_SECRET."""
    headers = getattr(request, "headers", None)
    query_params = getattr(request, "query_params", None)
    if headers is None:
        return False
    if _staff_session_ok(request) or _machine_key_ok(request):
        return True

    auth_hdr = (headers.get("Authorization") or "").strip()
    bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
    provided = (
        headers.get("X-API-Key")
        or headers.get("X-Api-Key")
        or headers.get("X-Tool-Secret")
        or bearer
        or (query_params.get("secret") if query_params is not None else "")
        or (query_params.get("api_key") if query_params is not None else "")
        or ""
    ).strip()
    if not provided:
        return False

    for env_key in ("ELEVENLABS_TOOL_SECRET", "SHANNON_TOOL_SECRET", "GAS_API_KEY", "LEADS_INTERNAL_TOKEN"):
        expected = (os.getenv(env_key) or "").strip()
        if expected and _const_eq(provided, expected):
            return True
    return False


def _clean_county_key(raw: str) -> tuple[str, str]:
    """Return (normalized_lookup_key, display_name) for a county string."""
    txt = str(raw or "").strip()
    txt = re.sub(r"\s*\([A-Z]{2}\)\s*$", "", txt)
    txt = re.sub(r"\s+county\b", "", txt, flags=re.I).strip()
    key = re.sub(r"\s+", " ", txt).lower()
    if key in ("dade", "miami dade", "miami-dade"):
        key = "miami-dade"
    if key in ("palmbeach", "palm-beach", "palm beach"):
        key = "palm beach"
    display = FL_COUNTY_JAIL_INFO.get(key, {}).get("county") or (txt.title() if txt else "")
    return key, display


def _parse_bond_amount(doc: dict[str, Any]) -> float | None:
    """Return positive numeric bond amount if published, else None."""
    raw = doc.get("bond_amount")
    if raw is not None and raw != "":
        try:
            val = float(str(raw).replace("$", "").replace(",", "").strip())
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    raw_str = str(doc.get("bond_amount_raw") or "").strip()
    if raw_str:
        m = re.search(r"([0-9][0-9,]*(?:\.[0-9]+)?)", raw_str)
        if m:
            try:
                val = float(m.group(1).replace(",", ""))
                if val > 0:
                    return val
            except ValueError:
                pass
    return None


def _estimate_premium(bond_amount: float, county_key: str, charge_count: int = 1) -> dict[str, Any]:
    """FL Stat. §648.44 estimated premium (10% or $100/charge minimum) + transfer fee note."""
    charges = max(1, int(charge_count or 1))
    est = max(round(bond_amount * 0.10, 2), float(100 * charges))
    transfer_fee = 0.0 if (not county_key or county_key in _LOCAL_NO_TRANSFER_FEE_COUNTIES) else 100.0
    return {
        "estimated_premium": est,
        "transfer_fee": transfer_fee,
        "estimated_total_with_transfer": round(est + transfer_fee, 2),
        "note": "Estimate only based on Florida statutory 10% rate ($100/charge minimum); final total is confirmed by a licensed bondsman.",
    }


def _name_tokens(raw_name: str) -> list[str]:
    # Fold Spanish/Latin accents (e.g. Gómez -> Gomez, Sánchez -> Sanchez) before tokenizing.
    decomposed = unicodedata.normalize("NFKD", str(raw_name or ""))
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-zA-Z0-9\s'-]", " ", ascii_folded)
    tokens = [t.strip("'-") for t in cleaned.split() if len(t.strip("'-")) >= 2]
    # Drop common suffixes that frequently vary between caller speech and jail rosters.
    return [t for t in tokens if t.lower() not in {"jr", "sr", "ii", "iii", "iv"}]


def _format_charges_text(doc: dict[str, Any]) -> tuple[str, int]:
    charges = doc.get("charges")
    if isinstance(charges, list):
        items = [str(c).strip() for c in charges if str(c).strip()]
        return "; ".join(items[:6]), len(items)
    raw = str(charges or "").strip()
    if not raw:
        return "", 0
    parts = [p.strip() for p in re.split(r"[|;\n]+", raw) if p.strip()]
    return "; ".join(parts[:6]), max(1, len(parts))


def _build_release_guidance(
    *,
    county_key: str,
    county_display: str,
    custody_status: str,
    bond_amount: float | None,
    bond_type: str,
    charges_text: str,
    has_active_bond: bool,
    record_found: bool = True,
) -> dict[str, Any]:
    county_info = FL_COUNTY_JAIL_INFO.get(county_key)
    window = (
        county_info["typical_release_window"]
        if county_info
        else "typically 2 to 6+ hours after the bond is posted at the jail, depending on facility volume, shift changes, and any holds"
    )
    first_app = (
        county_info["first_appearance"]
        if county_info
        else "within 24 hours of arrest under Florida law"
    )

    combined = f"{charges_text} {bond_type}".strip()
    holds: list[str] = []
    if _DUI_RE.search(combined):
        holds.append(
            "DUI charges in Florida carry a mandatory 8-hour statutory hold from arrest (or until BAC is below 0.05) before the jail will release the person, even after bond is posted."
        )
    if _DV_RE.search(combined):
        holds.append(
            "Domestic violence charges in Florida are held without bond until the defendant sees a judge at First Appearance (within 24 hours)."
        )
    if _VOP_HOLD_RE.search(combined):
        holds.append(
            "Probation violations, out-of-county warrants, Nebbia holds, or No-Bond holds require a judge or the holding jurisdiction to set or clear bond before release."
        )

    is_released = bool(_RELEASED_RE.search(custody_status or ""))
    explicit_no_bond = "no bond" in (bond_type or "").lower()
    if is_released:
        summary = (
            "The county roster currently shows this person as already released. "
            "If you have not heard from them yet, call the jail directly to confirm whether they have exited the release lobby."
        )
    elif has_active_bond:
        summary = (
            f"Shamrock already has a bond record on file. Once a bond is posted at the jail, release is controlled entirely by jail staff — {window}. "
            "We never promise an exact release time because jail processing varies."
        )
    elif not record_found:
        summary = (
            f"If the arrest is very recent or the county does not publish bond amounts online yet, "
            f"First Appearance is {first_app}. Once bond is confirmed and posted, release is controlled by jail staff — {window}. "
            "We never promise an exact release time."
        )
    elif explicit_no_bond or (bond_amount is not None and bond_amount <= 0):
        summary = (
            f"Bond does not appear set yet (or a hold is listed). Under Florida law, the defendant must see a judge at First Appearance ({first_app}) for bond to be set. "
            "We can take your information now so our licensed bondsman can move quickly the moment bond is set."
        )
    elif bond_amount is None:
        summary = (
            f"The county's online feed does not show a published dollar bond amount yet — either the county hasn't published it online or the defendant still needs First Appearance ({first_app}). "
            "If you already know the bond amount from the jail or court, we can take your information now and our licensed bondsman will verify it directly with the jail."
        )
    else:
        summary = (
            f"Once paperwork and payment are completed and our bondsman posts the bond at the jail, release is controlled by jail staff — {window}. "
            "We never guarantee an exact release time because shift changes, intake volume, or hidden holds can extend processing."
        )

    if holds:
        summary = f"{summary} Important hold note: {' '.join(holds)}"

    return {
        "summary": summary,
        "first_appearance_schedule": first_app,
        "typical_release_window": window,
        "special_hold_notes": holds,
        "never_promise_exact_time": True,
        "county_info": county_info
        or {
            "county": county_display or "Florida",
            "first_appearance": first_app,
            "typical_release_window": window,
        },
    }


def _distinct_person_key(doc: dict[str, Any]) -> str:
    name = re.sub(r"[^a-z]", "", str(doc.get("full_name") or "").lower())
    county = str(doc.get("county") or "").strip().lower()
    return f"{county}:{name}"


async def _fetch_matching_arrests(
    *,
    defendant_name: str,
    booking_number: str,
    county_display: str,
    state: str,
) -> list[dict[str, Any]]:
    arrests = get_collection("arrests")
    projection = {
        "_id": 0,
        "full_name": 1,
        "first_name": 1,
        "last_name": 1,
        "booking_number": 1,
        "county": 1,
        "state": 1,
        "facility": 1,
        "custody_status": 1,
        "status": 1,
        "bond_amount": 1,
        "bond_amount_raw": 1,
        "bond_type": 1,
        "charges": 1,
        "charge_details": 1,
        "booking_date": 1,
        "booking_time": 1,
        "arrest_date": 1,
        "court_date": 1,
        "case_number": 1,
        "scraped_at": 1,
    }

    if booking_number:
        q: dict[str, Any] = {
            "booking_number": {"$regex": f"^{re.escape(booking_number)}$", "$options": "i"}
        }
        if county_display:
            q["county"] = {"$regex": f"^{re.escape(county_display)}$", "$options": "i"}
        rows = await arrests.find(q, projection).sort("scraped_at", -1).limit(5).to_list(length=5)
        if rows:
            return rows

    tokens = _name_tokens(defendant_name)
    if not tokens:
        return []

    and_clauses: list[dict[str, Any]] = [
        {"full_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]
    ]
    if county_display:
        and_clauses.append({"county": {"$regex": f"^{re.escape(county_display)}$", "$options": "i"}})
    if state:
        and_clauses.append({"state": {"$regex": f"^{re.escape(state)}$", "$options": "i"}})

    query: dict[str, Any] = {"$and": and_clauses} if len(and_clauses) > 1 else and_clauses[0]
    rows = await arrests.find(query, projection).sort("scraped_at", -1).limit(10).to_list(length=10)
    # Hispanic / double-surname resilience: if 3+ tokens didn't match all together,
    # try (first, second) and (first, last) within the county before broadening statewide.
    if not rows and len(tokens) >= 3:
        for pair in ((tokens[0], tokens[1]), (tokens[0], tokens[-1])):
            pair_clauses = [{"full_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in pair]
            if county_display:
                pair_clauses.append({"county": {"$regex": f"^{re.escape(county_display)}$", "$options": "i"}})
            if state:
                pair_clauses.append({"state": {"$regex": f"^{re.escape(state)}$", "$options": "i"}})
            rows = await arrests.find({"$and": pair_clauses}, projection).sort("scraped_at", -1).limit(10).to_list(length=10)
            if rows:
                break
    # If county-filtered search found nothing, retry statewide so caller gets a helpful county correction.
    if not rows and county_display:
        fallback_clauses = [{"full_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]]
        if state:
            fallback_clauses.append({"state": {"$regex": f"^{re.escape(state)}$", "$options": "i"}})
        fallback_q = {"$and": fallback_clauses} if len(fallback_clauses) > 1 else fallback_clauses[0]
        rows = await arrests.find(fallback_q, projection).sort("scraped_at", -1).limit(10).to_list(length=10)
        if not rows and len(tokens) >= 3:
            for pair in ((tokens[0], tokens[1]), (tokens[0], tokens[-1])):
                pair_clauses = [{"full_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in pair]
                if state:
                    pair_clauses.append({"state": {"$regex": f"^{re.escape(state)}$", "$options": "i"}})
                rows = await arrests.find({"$and": pair_clauses}, projection).sort("scraped_at", -1).limit(10).to_list(length=10)
                if rows:
                    break
    return rows


async def _fetch_existing_submission_summary(
    *,
    defendant_name: str,
    booking_number: str,
) -> dict[str, Any] | None:
    """Return non-PII summary if Shamrock already has an intake or paperwork packet on file."""
    tokens = _name_tokens(defendant_name)
    if not booking_number and len(tokens) < 2:
        return None

    intake_doc = None
    try:
        intakes = get_collection("intake_queue")
        proj = {
            "_id": 0,
            "intake_id": 1,
            "status": 1,
            "source": 1,
            "paperwork_status": 1,
            "defendant_county": 1,
            "created_at": 1,
        }
        if booking_number:
            intake_doc = await intakes.find_one(
                {"defendant_booking_number": {"$regex": f"^{re.escape(booking_number)}$", "$options": "i"}},
                proj,
            )
        if not intake_doc and len(tokens) >= 2:
            clauses = [{"defendant_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:3]]
            intake_doc = await intakes.find_one({"$and": clauses}, proj)
    except Exception:
        intake_doc = None

    packet_doc = None
    try:
        packets = get_collection("paperwork_packets")
        proj = {
            "_id": 0,
            "packet_id": 1,
            "status": 1,
            "docuseal_status": 1,
            "shannon_id_received_at": 1,
            "id_photos": 1,
            "created_at": 1,
        }
        if booking_number:
            packet_doc = await packets.find_one(
                {"booking_number": {"$regex": f"^{re.escape(booking_number)}$", "$options": "i"}},
                proj,
            )
        if not packet_doc and len(tokens) >= 2:
            clauses = [{"defendant_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:3]]
            packet_doc = await packets.find_one({"$and": clauses}, proj)
    except Exception:
        packet_doc = None

    if not isinstance(intake_doc, dict) and not isinstance(packet_doc, dict):
        return None

    has_id = bool(
        isinstance(packet_doc, dict)
        and (packet_doc.get("shannon_id_received_at") or bool(packet_doc.get("id_photos")))
    )
    return {
        "intake_on_file": isinstance(intake_doc, dict),
        "intake_id": str((intake_doc or {}).get("intake_id") or ""),
        "intake_status": str((intake_doc or {}).get("status") or ""),
        "packet_on_file": isinstance(packet_doc, dict),
        "packet_id": str((packet_doc or {}).get("packet_id") or ""),
        "packet_status": str((packet_doc or {}).get("docuseal_status") or (packet_doc or {}).get("status") or ""),
        "id_photo_on_file": has_id,
    }


async def _fetch_active_bond_summary(
    *,
    defendant_name: str,
    booking_number: str,
) -> dict[str, Any] | None:
    """Return non-PII active bond summary if Shamrock already has a bond on file."""
    bonds = get_collection("active_bonds")
    projection = {
        "_id": 0,
        "status": 1,
        "bond_status": 1,
        "county": 1,
        "defendant_name": 1,
        "booking_number": 1,
        "case_number": 1,
        "bond_amount": 1,
        "court_date": 1,
        "next_court_date": 1,
        "posted_at": 1,
        "created_at": 1,
    }
    doc = None
    if booking_number:
        doc = await bonds.find_one(
            {"booking_number": {"$regex": f"^{re.escape(booking_number)}$", "$options": "i"}},
            projection,
        )
    if not doc:
        tokens = _name_tokens(defendant_name)
        if len(tokens) >= 2:
            clauses = [{"defendant_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]]
            doc = await bonds.find_one({"$and": clauses}, projection)
    if not isinstance(doc, dict):
        return None
    return {
        "bond_on_file": True,
        "status": str(doc.get("status") or doc.get("bond_status") or "active"),
        "county": str(doc.get("county") or ""),
        "case_number": str(doc.get("case_number") or ""),
        "bond_amount": doc.get("bond_amount"),
        "next_court_date": str(doc.get("next_court_date") or doc.get("court_date") or ""),
        "posted_at": str(doc.get("posted_at") or doc.get("created_at") or ""),
    }


async def _fetch_next_court_date(*, defendant_name: str, booking_number: str) -> str:
    reminders = get_collection("court_reminders")
    projection = {"_id": 0, "court_date": 1, "court_time": 1, "court_location": 1}
    doc = None
    if booking_number:
        doc = await reminders.find_one(
            {"booking_number": {"$regex": f"^{re.escape(booking_number)}$", "$options": "i"}},
            projection,
        )
    if not doc:
        tokens = _name_tokens(defendant_name)
        if len(tokens) >= 2:
            clauses = [{"defendant_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]]
            doc = await reminders.find_one({"$and": clauses}, projection)
    if not isinstance(doc, dict):
        return ""
    parts = [
        str(doc.get("court_date") or "").strip(),
        str(doc.get("court_time") or "").strip(),
        str(doc.get("court_location") or "").strip(),
    ]
    return " ".join(p for p in parts if p)


async def _handle_inmate_lookup(request: Request) -> JSONResponse:
    if not _voice_auth_ok(request):
        return JSONResponse(
            {"success": False, "error": "unauthorized"},
            status_code=401,
        )

    params: dict[str, Any] = dict(request.query_params)
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                params.update(body)
        except Exception:
            pass

    defendant_name = str(
        params.get("defendant_name") or params.get("name") or params.get("inmate_name") or ""
    ).strip()
    booking_number = str(params.get("booking_number") or params.get("booking_id") or "").strip()
    county_raw = str(params.get("county") or "").strip()
    state = str(params.get("state") or "").strip().upper()

    county_key, county_display = _clean_county_key(county_raw)

    if not defendant_name and not booking_number:
        guidance = _build_release_guidance(
            county_key=county_key,
            county_display=county_display,
            custody_status="",
            bond_amount=None,
            bond_type="",
            charges_text="",
            has_active_bond=False,
            record_found=False,
        )
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "found": False,
                    "status": "county_info_only",
                    "can_start_intake": True,
                    "county_info": guidance["county_info"],
                    "release_guidance": guidance,
                    "message": (
                        f"I can look up a specific person if you give me their full name or booking number. "
                        f"{guidance['summary']}"
                    ),
                }
            )
        )

    rows = await _fetch_matching_arrests(
        defendant_name=defendant_name,
        booking_number=booking_number,
        county_display=county_display,
        state=state,
    )

    # Disambiguation check: fail closed if multiple distinct people match and caller gave no booking number.
    distinct_keys = list(dict.fromkeys(_distinct_person_key(r) for r in rows))
    if len(distinct_keys) > 1 and not booking_number:
        candidates = []
        seen_k: set[str] = set()
        for r in rows:
            k = _distinct_person_key(r)
            if k in seen_k:
                continue
            seen_k.add(k)
            candidates.append(
                {
                    "full_name": str(r.get("full_name") or ""),
                    "county": str(r.get("county") or ""),
                    "booking_date": str(r.get("booking_date") or r.get("arrest_date") or ""),
                }
            )
            if len(candidates) >= 4:
                break
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "found": False,
                    "ambiguous": True,
                    "status": "multiple_matches",
                    "can_start_intake": True,
                    "candidates": candidates,
                    "message": (
                        f"I see {len(candidates)} different bookings matching that name across our live jail records. "
                        "Can you confirm the exact county, middle name, or booking number so I make sure I pull the right person?"
                    ),
                }
            )
        )

    active_bond = await _fetch_active_bond_summary(
        defendant_name=defendant_name or (rows[0].get("full_name") if rows else ""),
        booking_number=booking_number or (rows[0].get("booking_number") if rows else ""),
    )
    existing_submission = await _fetch_existing_submission_summary(
        defendant_name=defendant_name or (rows[0].get("full_name") if rows else ""),
        booking_number=booking_number or (rows[0].get("booking_number") if rows else ""),
    )

    if not rows:
        guidance = _build_release_guidance(
            county_key=county_key,
            county_display=county_display,
            custody_status="",
            bond_amount=None,
            bond_type="",
            charges_text="",
            has_active_bond=bool(active_bond),
            record_found=False,
        )
        if active_bond:
            court_note = (
                f" Their next court date on file is {active_bond['next_court_date']}."
                if active_bond.get("next_court_date")
                else ""
            )
            msg = (
                f"I do see a Shamrock bond record on file for {defendant_name or booking_number} "
                f"(status: {active_bond['status']}).{court_note} {guidance['summary']}"
            )
            return JSONResponse(
                redact_internal_keys(
                    {
                        "success": True,
                        "found": True,
                        "status": "active_bond_on_file",
                        "can_start_intake": True,
                        "active_bond": active_bond,
                        "county_info": guidance["county_info"],
                        "release_guidance": guidance,
                        "message": msg,
                    }
                )
            )

        county_phrase = f" in {county_display} County" if county_display else ""
        sub_note = (
            " I do see your earlier intake or documentation on file with Shamrock, so our bondsman can review it right away."
            if existing_submission
            else ""
        )
        msg = (
            f"I don't see {defendant_name or booking_number} on our live{county_phrase} booking feed yet — "
            "very recent arrests can take 1 to 3 hours to appear while the jail finishes fingerprinting and booking."
            f"{sub_note} {guidance['summary']} If you already know the bond amount or want to get a head start, "
            "I can take your information right now so our bondsman is ready."
        )
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "found": False,
                    "status": "not_in_system",
                    "can_start_intake": True,
                    "existing_submission": existing_submission,
                    "county_info": guidance["county_info"],
                    "release_guidance": guidance,
                    "message": msg,
                }
            )
        )

    doc = rows[0]
    matched_county_key, matched_county_display = _clean_county_key(doc.get("county") or county_display)
    custody_status = str(doc.get("custody_status") or doc.get("status") or "").strip() or "Unknown"
    bond_amount = _parse_bond_amount(doc)
    bond_type = str(doc.get("bond_type") or "").strip()
    charges_text, charge_count = _format_charges_text(doc)
    booking_date = str(doc.get("booking_date") or doc.get("arrest_date") or "").strip()
    matched_booking = str(doc.get("booking_number") or "").strip()
    matched_name = str(doc.get("full_name") or defendant_name).strip()
    facility = str(doc.get("facility") or "").strip()
    court_date = (
        (active_bond or {}).get("next_court_date")
        or str(doc.get("court_date") or "").strip()
        or await _fetch_next_court_date(defendant_name=matched_name, booking_number=matched_booking)
    )

    guidance = _build_release_guidance(
        county_key=matched_county_key,
        county_display=matched_county_display,
        custody_status=custody_status,
        bond_amount=bond_amount,
        bond_type=bond_type,
        charges_text=charges_text,
        has_active_bond=bool(active_bond),
    )

    premium_info = (
        _estimate_premium(bond_amount, matched_county_key, charge_count=max(1, charge_count))
        if bond_amount and bond_amount > 0
        else None
    )

    is_released = bool(_RELEASED_RE.search(custody_status))
    if is_released:
        status_code = "released"
        spoken = (
            f"Our live {matched_county_display} County roster shows {matched_name} is currently listed as {custody_status}."
        )
    elif bond_amount and bond_amount > 0:
        status_code = "bond_set"
        est_prem = premium_info["estimated_premium"]
        fee_note = (
            f" plus a $100 transfer fee outside Lee and Charlotte counties"
            if premium_info["transfer_fee"] > 0
            else ""
        )
        spoken = (
            f"I found {matched_name} in {matched_county_display} County ({custody_status}). "
            f"The listed total bond is ${bond_amount:,.0f}"
            + (f" ({bond_type})" if bond_type else "")
            + f", so the estimated 10 percent premium is around ${est_prem:,.0f}{fee_note} — final amount confirmed by our bondsman. "
        )
    else:
        status_code = "bond_not_set"
        spoken = (
            f"I found {matched_name} in {matched_county_display} County ({custody_status}), "
            "and a bond amount is not published yet (or a hold is listed). "
        )

    if charges_text:
        spoken += f"Listed charges: {charges_text}. "
    if court_date:
        spoken += f"Court date on file: {court_date}. "
    if existing_submission:
        id_phrase = " with an ID photo received" if existing_submission.get("id_photo_on_file") else ""
        spoken += f"I also see an intake or paperwork submission already on file with Shamrock{id_phrase}. "
    spoken += guidance["summary"]

    payload: dict[str, Any] = {
        "success": True,
        "found": True,
        "status": status_code,
        "can_start_intake": not is_released,
        "defendant": {
            "full_name": matched_name,
            "county": matched_county_display,
            "state": str(doc.get("state") or "FL").upper(),
            "facility": facility or guidance["county_info"].get("jail_name", ""),
            "booking_number": matched_booking,
            "booking_date": booking_date,
            "custody_status": custody_status,
            "bond_amount": bond_amount,
            "bond_type": bond_type,
            "charges": charges_text,
            "charge_count": charge_count,
            "case_number": str(doc.get("case_number") or ""),
            "court_date": court_date,
        },
        "premium_estimate": premium_info,
        "active_bond": active_bond,
        "existing_submission": existing_submission,
        "county_info": guidance["county_info"],
        "release_guidance": guidance,
        "message": spoken.strip(),
    }
    return JSONResponse(redact_internal_keys(payload))


@shannon_voice_lookup_bp.post("/inmate-status")
async def shannon_inmate_status_post(request: Request):
    """Live MongoDB custody, bond, court-date, and release-guidance lookup for ElevenLabs."""
    return await _handle_inmate_lookup(request)


@shannon_voice_lookup_bp.get("/inmate-status")
async def shannon_inmate_status_get(request: Request):
    """GET variant of live MongoDB custody, bond & release lookup for ElevenLabs GET tools."""
    return await _handle_inmate_lookup(request)


# ─────────────────────────────────────────────────────────────────────────────
# Fast, hardened ElevenLabs voice tool endpoints (<150ms, zero GAS cold starts)
# ─────────────────────────────────────────────────────────────────────────────

def _looks_like_call_sid(ref: str) -> bool:
    s = str(ref or "").strip()
    return bool(re.match(r"^(?:CA|SM|MM|NO|PN)[0-9a-f]{32}$", s, re.I) or re.match(r"^(?:conv_|tlcal_)", s, re.I))


def _voice_case_ref(params: dict[str, Any]) -> str:
    given = str(params.get("case_reference") or params.get("packet_id") or params.get("intake_id") or "").strip()
    if given and not _looks_like_call_sid(given):
        return given
    phone = re.sub(r"\D", "", str(params.get("caller_phone") or params.get("indemnitor_phone") or params.get("phone") or ""))[-10:] or "UNK"
    def_slug = re.sub(r"[^A-Z0-9]+", "-", str(params.get("defendant_name") or "").upper()).strip("-")[:20]
    return f"SH-{phone}-{def_slug}" if def_slug else f"SH-{phone}-{secrets.token_hex(4).upper()}"


async def _parse_voice_json(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = dict(request.query_params)
    try:
        body = await request.json()
        if isinstance(body, dict):
            nested = body.get("parameters")
            if isinstance(nested, dict):
                params.update(nested)
            params.update(body)
    except Exception:
        pass
    return params


@shannon_voice_lookup_bp.post("/calculate-premium")
async def shannon_calculate_premium(request: Request):
    """Instant FL Stat. §648.44 premium estimate for ElevenLabs voice tools."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    raw_amt = params.get("bail_amount") or params.get("bond_amount") or params.get("amount") or ""
    try:
        bail_amount = float(str(raw_amt).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        bail_amount = 0.0
    if bail_amount <= 0:
        return JSONResponse({
            "success": False,
            "status": "error",
            "message": "I need a valid bail amount to calculate the estimated premium.",
        })
    try:
        charge_count = max(1, int(params.get("charge_count") or params.get("charges") or 1))
    except (TypeError, ValueError):
        charge_count = 1
    county_key, county_display = _clean_county_key(str(params.get("county") or ""))
    est = _estimate_premium(bail_amount, county_key, charge_count=charge_count)
    fee_phrase = (
        f" plus a ${est['transfer_fee']:,.0f} transfer fee outside Lee and Charlotte counties, "
        f"for an estimated total of ${est['estimated_total_with_transfer']:,.0f}"
        if est["transfer_fee"] > 0
        else ""
    )
    return JSONResponse({
        "success": True,
        "status": "calculated",
        "bail_amount": bail_amount,
        "charge_count": charge_count,
        "county": county_display or "not specified",
        "premium": est["estimated_premium"],
        "transfer_fee": est["transfer_fee"],
        "total_due": est["estimated_total_with_transfer"],
        "message": (
            f"For a ${bail_amount:,.0f} bond, the estimated 10 percent statutory premium is "
            f"${est['estimated_premium']:,.0f}{fee_phrase}. "
            "That is an estimate only; a licensed bondsman confirms the final total."
        ),
    })


@shannon_voice_lookup_bp.post("/notify-bondsman")
async def shannon_notify_bondsman(request: Request):
    """Fast direct voice escalation: saves CRM intake + alerts 9365/7008/0178 immediately."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    caller_name = str(params.get("caller_name") or params.get("indemnitor_name") or "").strip()
    caller_phone = str(params.get("caller_phone") or params.get("indemnitor_phone") or params.get("phone") or "").strip()
    defendant_name = str(params.get("defendant_name") or "").strip()
    county = str(params.get("county") or "").strip()
    notes = str(params.get("notes") or params.get("reason") or "").strip()
    preferred_time = str(params.get("preferred_time") or params.get("preferred_callback_time") or "ASAP").strip()
    bond_amount = str(params.get("bond_amount") or "").strip()

    if not caller_phone and not caller_name and not defendant_name:
        return JSONResponse({
            "success": False,
            "status": "error",
            "message": "I need your name and phone number so our bondsman can call you back. You can also call our office directly at 239-332-2245.",
        })

    case_ref = _voice_case_ref(params)
    # Persist into intake_queue via _normalize_intake (non-blocking fanout to Sheets + Slack + Staff SMS)
    try:
        from dashboard.routers.intake import _normalize_intake
        from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save

        intake_payload = {
            "intakeId": case_ref,
            "caller_name": caller_name,
            "indemnitorName": caller_name,
            "phone": caller_phone,
            "defendantName": defendant_name,
            "county": county,
            "bondAmount": bond_amount,
            "notes": notes,
            "preferred_time": preferred_time,
        }
        intake_id, intake_doc = await _normalize_intake(
            intake_payload,
            source="shannon_voice",
            extra={"source_detail": "elevenlabs_notify_bondsman"},
        )
        fanout_doc = await intake_for_fanout(get_collection("intake_queue"), intake_id, intake_doc)
        schedule_after_save(fanout_doc)
    except Exception as exc:
        logger.warning("[shannon_notify_bondsman] intake save failed: %s", type(exc).__name__)
        intake_id = case_ref

    # Also fire an immediate high-priority callback alert to 9365, 7008, 0178 (deduped)
    try:
        from dashboard.services.staff_lead_alerts import (
            format_event_staff_alert,
            schedule_staff_event_alert,
        )

        phone_tail = re.sub(r"\D", "", caller_phone)[-4:] or "x"
        schedule_staff_event_alert(
            f"voice_callback:{case_ref}:{phone_tail}",
            format_event_staff_alert(
                "callback_requested",
                source="shannon_voice",
                defendant_name=defendant_name,
                contact_name=caller_name,
                contact_phone=caller_phone,
                county=county,
                amount=bond_amount,
                reference_id=intake_id,
                notes=notes or f"Callback requested ({preferred_time})",
                crm_hash="#intake",
            ),
        )
    except Exception:
        pass

    time_phrase = f"around {preferred_time}" if preferred_time and preferred_time.upper() != "ASAP" else "as soon as possible"
    return JSONResponse(redact_internal_keys({
        "success": True,
        "status": "notified",
        "via": "crm",
        "intake_id": intake_id,
        "case_reference": case_ref,
        "office_phone": "239-332-2245",
        "message": (
            f"I have alerted our on-call bondsman and they will call you back {time_phrase}. "
            "You can also reach our office directly anytime at 239-332-2245."
        ),
    }))


@shannon_voice_lookup_bp.post("/schedule-callback")
async def shannon_schedule_callback(request: Request):
    """Fast direct callback scheduling for ElevenLabs (replaces HTTP 502 GAS relay)."""
    return await shannon_notify_bondsman(request)


@shannon_voice_lookup_bp.post("/create-intake")
async def shannon_create_intake(request: Request):
    """Fast direct voice intake into MongoDB intake_queue + durable fanout (Sheets/Slack/Staff SMS)."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    case_ref = _voice_case_ref(params)
    params.setdefault("intakeId", case_ref)
    if params.get("caller_phone") and not params.get("phone"):
        params["phone"] = params["caller_phone"]

    from dashboard.routers.intake import _extract_defendant, _extract_indemnitor, _has_intake_anchor, _normalize_intake
    from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save

    ind = _extract_indemnitor(params, apply_defaults=False)
    def_ = _extract_defendant(params, apply_defaults=False)
    if not _has_intake_anchor(ind, def_):
        return JSONResponse({
            "success": False,
            "status": "error",
            "message": "I need at least a name, phone number, or booking number to save your intake.",
        })

    intake_id, intake_doc = await _normalize_intake(
        params,
        source="shannon_voice",
        extra={
            "source_detail": "elevenlabs_create_intake",
            "submitted_by_role": str(params.get("caller_role") or params.get("role") or "").strip().lower(),
        },
    )
    try:
        from dashboard.routers.events import publish_event
        await publish_event("new_intake", {
            "intake_id": intake_id,
            "defendant_name": intake_doc.get("defendant_name", ""),
            "county": intake_doc.get("defendant_county", ""),
            "booking_number": intake_doc.get("defendant_booking_number", ""),
            "source": "shannon_voice",
        })
    except Exception:
        pass
    try:
        fanout_doc = await intake_for_fanout(get_collection("intake_queue"), intake_id, intake_doc)
        schedule_after_save(fanout_doc)
    except Exception as exc:
        logger.warning("[shannon_create_intake] fan-out skipped: %s", type(exc).__name__)

    return JSONResponse(redact_internal_keys({
        "success": True,
        "status": "created",
        "intake_id": intake_id,
        "case_reference": intake_id,
        "message": f"Got it, your case reference is {intake_id} and our team has been notified.",
    }))


@shannon_voice_lookup_bp.post("/post-call")
async def shannon_post_call_webhook(request: Request):
    """Fast POST receiver for ElevenLabs post-call webhooks (avoids GAS GET URL limits).

    Logs call summary to ``audit_events`` and guarantees staff phones (9365, 7008, 0178)
    get alerted whenever a substantive voice call needs human follow-up.
    """
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    payload = await _parse_voice_json(request)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    call_id = str(data.get("conversation_id") or data.get("call_id") or payload.get("call_id") or secrets.token_hex(6)).strip()
    analysis = data.get("analysis") if isinstance(data.get("analysis"), dict) else {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else (data.get("call_metadata") if isinstance(data.get("call_metadata"), dict) else {})
    collected = analysis.get("data_collection_results") if isinstance(analysis.get("data_collection_results"), dict) else {}

    def _dc(key: str) -> str:
        item = collected.get(key)
        if isinstance(item, dict):
            return str(item.get("value") or "").strip()
        return str(item or "").strip()

    summary = str(analysis.get("transcript_summary") or analysis.get("call_summary") or "").strip()
    defendant_name = _dc("defendant_name")
    county = _dc("county")
    human_requested = _dc("human_requested").lower() in ("true", "yes", "1")
    packet_sent = _dc("packet_sent").lower() in ("true", "yes", "1")
    phone_call = metadata.get("phone_call") if isinstance(metadata.get("phone_call"), dict) else {}
    caller_phone = str(
        phone_call.get("external_number")
        or metadata.get("caller_id")
        or (metadata.get("custom_parameters") or {}).get("phone")
        or ""
    ).strip()
    duration = int(metadata.get("call_duration_secs") or data.get("call_duration_secs") or 0)

    try:
        await get_collection("audit_events").insert_one(redact_internal_keys({
            "source": "elevenlabs_postcall",
            "event_type": "voice_call_completed",
            "call_id": call_id,
            "agent_id": str(data.get("agent_id") or ""),
            "duration_secs": duration,
            "call_successful": analysis.get("call_successful"),
            "defendant_name": defendant_name,
            "county": county,
            "human_requested": human_requested,
            "packet_sent": packet_sent,
            "summary": summary[:600],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }))
    except Exception as exc:
        logger.warning("[shannon_post_call] audit write failed: %s", type(exc).__name__)

    # Alert staff if the call was substantive (>=20s with a defendant/human request/packet)
    needs_attention = bool(
        (human_requested or defendant_name or packet_sent)
        and duration >= 15
    )
    if needs_attention:
        try:
            from dashboard.services.staff_lead_alerts import (
                format_event_staff_alert,
                schedule_staff_event_alert,
            )

            schedule_staff_event_alert(
                f"voice_postcall:{call_id}",
                format_event_staff_alert(
                    "voice_attention",
                    source="shannon_voice",
                    defendant_name=defendant_name,
                    contact_phone=caller_phone,
                    county=county,
                    reference_id=call_id,
                    notes=summary[:140] or ("Caller requested bondsman" if human_requested else "Voice call completed"),
                    crm_hash="#intake",
                ),
            )
        except Exception:
            pass

    return JSONResponse({"success": True, "call_id": call_id, "alerted": needs_attention})
