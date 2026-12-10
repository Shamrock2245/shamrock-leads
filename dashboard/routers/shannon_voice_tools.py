"""Migrated ElevenLabs voice tool endpoints on Hetzner FastAPI.

Replaces the remaining slow Google Apps Script (GAS) voice tool endpoints so
all live ElevenLabs voice agents (Brendan, Sofia, Eric) run directly against
MongoDB Atlas, DocuSeal, Gmail API, BlueBubbles, Mem0, and Twilio with zero
GAS cold starts.

Mounted under ``/api/paperwork/shannon/`` (already in ``OPEN_PREFIXES``; every
route enforces fail-closed ``_voice_auth_ok``).

Endpoints:
  - POST /api/paperwork/shannon/transfer-to-bondsman
  - POST /api/paperwork/shannon/check-client-account
  - POST /api/paperwork/shannon/save-paperwork-answers
  - POST /api/paperwork/shannon/email-paperwork
  - POST /api/paperwork/shannon/schedule-office-visit
  - POST /api/paperwork/shannon/send-payment-link
  - POST /api/paperwork/shannon/send-directions
  - POST /api/paperwork/shannon/send-sms
  - POST /api/paperwork/shannon/caller-history
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus
from xml.sax.saxutils import escape as xml_escape

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.booking_identity import redact_internal_keys
from dashboard.deps import get_collection
from dashboard.routers.shannon_voice_lookup import (
    FL_COUNTY_JAIL_INFO,
    _clean_county_key,
    _name_tokens,
    _parse_voice_json,
    _voice_auth_ok,
    _voice_case_ref,
)

logger = logging.getLogger(__name__)

shannon_voice_tools_bp = APIRouter(
    prefix="/api/paperwork/shannon",
    tags=["shannon_voice_tools"],
)

OFFICE_PHONE_DISPLAY = "239-332-2245"
OFFICE_ADDRESS = "1528 Broadway, Fort Myers, FL 33901"
OFFICE_HOURS = "Mon-Fri 9:00 AM - 5:00 PM walk-ins; 24/7 phone & mobile bond service"

DEFAULT_OFFICE_RING_NUMBERS: tuple[str, ...] = (
    "+12393322245",
    "+12399550301",
    "+12399550178",
    "+12399550314",
)
# Never dial or text Shannon's public Twilio voice line (loop guard).
_BLOCKED_VOICE_LAST10 = frozenset({"7272952245"})
_JAIL_EMAIL_RE = re.compile(
    r"(jail|sheriff|corrections|inmate|detention|prison|doc\.|leecountysheriff|colliersheriff|ccso\.org)",
    re.I,
)
_CALL_SID_RE = re.compile(r"^CA[0-9a-f]{32}$", re.I)

# Verified courthouse addresses for SWFL core counties (paired with FL_COUNTY_JAIL_INFO).
FL_COUNTY_COURTHOUSE_INFO: dict[str, dict[str, str]] = {
    "lee": {
        "name": "Lee County Justice Center",
        "address": "1700 Monroe St., Fort Myers, FL 33901",
    },
    "charlotte": {
        "name": "Charlotte County Justice Center",
        "address": "350 E. Marion Ave., Punta Gorda, FL 33950",
    },
    "collier": {
        "name": "Collier County Courthouse",
        "address": "3315 Tamiami Trail E., Naples, FL 34112",
    },
    "sarasota": {
        "name": "Sarasota County Historic Courthouse / Lynn N. Silvertooth Judicial Center",
        "address": "2002 Ringling Blvd., Sarasota, FL 34237",
    },
    "manatee": {
        "name": "Manatee County Judicial Center",
        "address": "1051 Manatee Ave. W., Bradenton, FL 34205",
    },
    "hendry": {
        "name": "Hendry County Courthouse",
        "address": "25 E. Hickpochee Ave., LaBelle, FL 33935",
    },
    "desoto": {
        "name": "DeSoto County Courthouse",
        "address": "115 E. Oak St., Arcadia, FL 34266",
    },
    "glades": {
        "name": "Glades County Courthouse",
        "address": "500 Ave. J, Moore Haven, FL 33471",
    },
    "hillsborough": {
        "name": "George E. Edgecomb Courthouse (Hillsborough County)",
        "address": "800 E. Twiggs St., Tampa, FL 33602",
    },
    "pinellas": {
        "name": "Pinellas County Justice Center",
        "address": "14250 49th St. N., Clearwater, FL 33762",
    },
    "orange": {
        "name": "Orange County Courthouse",
        "address": "425 N. Orange Ave., Orlando, FL 32801",
    },
    "broward": {
        "name": "Broward County Central Courthouse",
        "address": "201 SE 6th St., Fort Lauderdale, FL 33301",
    },
    "palm beach": {
        "name": "Palm Beach County Main Courthouse",
        "address": "205 N. Dixie Hwy., West Palm Beach, FL 33401",
    },
    "miami-dade": {
        "name": "Richard E. Gerstein Justice Building (Miami-Dade)",
        "address": "1351 NW 12th St., Miami, FL 33125",
    },
    "polk": {
        "name": "Polk County Courthouse",
        "address": "255 N. Broadway Ave., Bartow, FL 33830",
    },
    "duval": {
        "name": "Duval County Courthouse",
        "address": "501 W. Adams St., Jacksonville, FL 32202",
    },
}

# Field allowlist accepted by save-paperwork-answers (preserves exact schema used by email-paperwork).
_PAPERWORK_ANSWER_FIELDS: tuple[str, ...] = (
    "caller_role",
    "caller_phone",
    "surety_id",
    "state",
    "defendant_name",
    "defendant_dob",
    "defendant_phone",
    "defendant_email",
    "defendant_address",
    "defendant_employer",
    "booking_number",
    "bond_amount",
    "charges",
    "county",
    "section",
    "indemnitor_name",
    "indemnitor_email",
    "indemnitor_phone",
    "indemnitor_alternate_phone",
    "relationship",
    "indemnitor_dob",
    "indemnitor_dl",
    "indemnitor_address",
    "indemnitor_city",
    "indemnitor_state",
    "indemnitor_zip",
    "marital_status",
    "spouse_name",
    "spouse_phone",
    "spouse_dob",
    "spouse_email",
    "spouse_employer",
    "spouse_employer_address",
    "home_ownership",
    "indemnitor_mortgage_co",
    "indemnitor_vehicle",
    "indemnitor_parents_names",
    "employer_name",
    "job_title",
    "employer_phone",
    "employer_address",
    "reference_1",
    "reference_2",
    "reference_3",
    "coindemnitor_name",
    "coindemnitor_phone",
    "coindemnitor_email",
    "notes",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _phone_last10(raw: Any) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def _phone_e164(raw: Any) -> str:
    last10 = _phone_last10(raw)
    if len(last10) != 10:
        return ""
    return f"+1{last10}"


def _safe_tail(raw: Any) -> str:
    d = _phone_last10(raw)
    return f"...{d[-4:]}" if len(d) >= 4 else "none"


_TEXT_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_TEXT_LINK_HOSTS = frozenset({
    "shamrockbailbonds.biz",
    "www.shamrockbailbonds.biz",
    "paperwork.shamrockbailbonds.biz",
    "leads.shamrockbailbonds.biz",
    "sign.shamrockbailbonds.biz",
    "swipesimple.com",
    "www.swipesimple.com",
    "www.google.com",
    "google.com",
    "maps.google.com",
})


def _maps_url(address: str) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(address)}"


def _text_links_approved(text: str) -> bool:
    """Voice texts may only carry Shamrock, SwipeSimple, or Google Maps links."""
    from urllib.parse import urlparse

    for raw in _TEXT_URL_RE.findall(text or ""):
        host = (urlparse(raw).hostname or "").lower()
        if host not in _TEXT_LINK_HOSTS and not host.endswith(".shamrockbailbonds.biz"):
            return False
    return True


def _office_ring_numbers() -> list[str]:
    raw = (os.getenv("OFFICE_TRANSFER_NUMBERS") or "").strip()
    candidates = re.split(r"[\s,;]+", raw) if raw else list(DEFAULT_OFFICE_RING_NUMBERS)
    out: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        e164 = _phone_e164(item)
        if not e164:
            continue
        if _phone_last10(e164) in _BLOCKED_VOICE_LAST10:
            continue
        if e164 not in seen:
            seen.add(e164)
            out.append(e164)
    return out or list(DEFAULT_OFFICE_RING_NUMBERS)


async def _send_bounded_bb_text(phone: str, text: str, timeout_secs: float = 8.0) -> tuple[bool, str]:
    """Send a client text via BlueBubbles only with bounded timeout (never Twilio, never 727)."""
    last10 = _phone_last10(phone)
    if len(last10) != 10:
        return False, "invalid_phone"
    if last10 in _BLOCKED_VOICE_LAST10:
        return False, "shannon_public_line_blocked"
    clean_text = redact_internal_keys(str(text or "").strip())
    if not clean_text:
        return False, "empty_message"
    if not _text_links_approved(clean_text):
        return False, "unapproved_link"

    from dashboard.services.bb_client import send_shannon_voice_text

    try:
        res = await asyncio.wait_for(send_shannon_voice_text(f"+1{last10}", clean_text), timeout=timeout_secs)
        if isinstance(res, dict) and res.get("success"):
            return True, ""
        return False, str((res or {}).get("error") or "text_send_failed")
    except asyncio.TimeoutError:
        logger.warning("[shannon_voice_tools] BlueBubbles text timed out (%ss) phone=%s", timeout_secs, _safe_tail(last10))
        return False, "bluebubbles_timeout"
    except Exception as exc:
        logger.warning("[shannon_voice_tools] BlueBubbles text failed (%s) phone=%s", type(exc).__name__, _safe_tail(last10))
        return False, type(exc).__name__


def _build_transfer_twiml(ring_numbers: list[str], caller_id: str) -> str:
    number_tags = "".join(f"<Number>{xml_escape(n)}</Number>" for n in ring_numbers)
    cid_attr = f' callerId="{xml_escape(caller_id)}"' if caller_id else ""
    return (
        "<Response>"
        "<Say voice=\"Polly.Joanna\">One moment while I connect you to a Shamrock Bail Bonds agent.</Say>"
        f'<Dial timeout="28" answerOnBridge="true"{cid_attr}>{number_tags}</Dial>'
        "<Say voice=\"Polly.Joanna\">"
        "Our agents are on the other line right now. We have your number and a licensed bondsman "
        "will call you right back, or you can call our office directly at 2 3 9, 3 3 2, 2 2 4 5."
        "</Say>"
        "</Response>"
    )


async def _twilio_redirect_call(
    *,
    call_sid: str,
    caller_phone: str,
    ring_numbers: list[str],
) -> tuple[bool, str, str]:
    """Redirect an active Twilio call to parallel-ring office phones.

    Returns ``(transferred, resolved_call_sid, error_code)``.
    """
    sid = (os.getenv("TWILIO_ACCOUNT_SID") or "").strip()
    tok = (os.getenv("TWILIO_AUTH_TOKEN") or "").strip()
    if not sid or not tok:
        return False, call_sid, "twilio_not_configured"

    caller_e164 = _phone_e164(caller_phone)
    # Loop guard: if caller IS one of the office ring lines, exclude their own line.
    filtered_ring = [n for n in ring_numbers if n != caller_e164]
    if not filtered_ring:
        return False, call_sid, "transfer_loop_blocked"

    base = f"https://api.twilio.com/2010-04-01/Accounts/{sid}"
    resolved_sid = call_sid.strip() if _CALL_SID_RE.match(call_sid.strip()) else ""

    try:
        async with httpx.AsyncClient(auth=(sid, tok), timeout=6.0) as client:
            if not resolved_sid and caller_e164:
                r_list = await client.get(
                    f"{base}/Calls.json",
                    params={"Status": "in-progress", "From": caller_e164, "PageSize": "5"},
                )
                if r_list.status_code == 200:
                    calls = (r_list.json() or {}).get("calls") or []
                    if calls and isinstance(calls[0], dict):
                        resolved_sid = str(calls[0].get("sid") or "").strip()

            if not resolved_sid:
                return False, "", "no_active_call_sid"

            from_num = _phone_e164(os.getenv("TWILIO_FROM_NUMBER") or "") or filtered_ring[0]
            twiml = _build_transfer_twiml(filtered_ring, caller_e164 or from_num)
            r_upd = await client.post(
                f"{base}/Calls/{resolved_sid}.json",
                data={"Twiml": twiml},
            )
            if 200 <= r_upd.status_code < 300:
                return True, resolved_sid, ""
            logger.warning(
                "[shannon_transfer] Twilio redirect HTTP %s sid=%s",
                r_upd.status_code,
                resolved_sid[-6:],
            )
            return False, resolved_sid, f"twilio_http_{r_upd.status_code}"
    except Exception as exc:
        logger.warning("[shannon_transfer] Twilio redirect error: %s", type(exc).__name__)
        return False, resolved_sid, type(exc).__name__


@shannon_voice_tools_bp.post("/transfer-to-bondsman")
async def shannon_transfer_to_bondsman(request: Request):
    """Live Twilio warm transfer to office lines + immediate staff alert (9365/7008/0178)."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    caller_phone = str(params.get("caller_phone") or params.get("phone") or "").strip()
    reason = str(params.get("reason") or params.get("notes") or "Caller requested live bondsman").strip()
    defendant_name = str(params.get("defendant_name") or "").strip()
    county = str(params.get("county") or "").strip()
    call_sid = str(params.get("call_sid") or "").strip()

    caller_last10 = _phone_last10(caller_phone)
    ring_numbers = _office_ring_numbers()

    # Always alert 9365, 7008, 0178 immediately so even if the transfer rings out, staff has the lead!
    try:
        from dashboard.services.staff_lead_alerts import (
            format_event_staff_alert,
            schedule_staff_event_alert,
        )

        dedup_anchor = call_sid or f"{caller_last10 or 'unk'}:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}"
        schedule_staff_event_alert(
            f"voice_transfer:{dedup_anchor}",
            format_event_staff_alert(
                "transfer_requested",
                source="shannon_voice",
                defendant_name=defendant_name,
                contact_phone=caller_phone,
                county=county,
                reference_id=call_sid[-8:] if call_sid else "",
                notes=reason[:140],
                crm_hash="#intake",
            ),
        )
    except Exception:
        pass

    transferred, resolved_sid, err_code = await _twilio_redirect_call(
        call_sid=call_sid,
        caller_phone=caller_phone,
        ring_numbers=ring_numbers,
    )

    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "shannon_voice",
                    "event_type": "voice_transfer_requested",
                    "transferred": transferred,
                    "error_code": err_code,
                    "defendant_name": defendant_name,
                    "county": county,
                    "reason": reason[:200],
                    "caller_tail": _safe_tail(caller_phone),
                    "timestamp": _now_iso(),
                }
            )
        )
    except Exception:
        pass

    if transferred:
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "status": "transferring",
                    "transferred": True,
                    "call_sid": resolved_sid,
                    "office_phone": OFFICE_PHONE_DISPLAY,
                    "message": (
                        "I am connecting you to a licensed Shamrock Bail Bonds agent right now. "
                        f"If the line disconnects, call our office directly at {OFFICE_PHONE_DISPLAY}."
                    ),
                }
            )
        )

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "status": "callback_fallback",
                "transferred": False,
                "error_code": err_code,
                "office_phone": OFFICE_PHONE_DISPLAY,
                "message": (
                    f"I just alerted our on-call bondsman to call you right back, and you can also "
                    f"reach our office directly at {OFFICE_PHONE_DISPLAY} right now."
                ),
            }
        )
    )


def _match_phone_regex(last10: str) -> dict[str, Any]:
    """Match formatted or raw 10-digit US phone numbers (e.g. (239) 555-1234, +12395551234)."""
    a, b, c = last10[:3], last10[3:6], last10[6:]
    return {"$regex": f"{a}\\D*{b}\\D*{c}"}


@shannon_voice_tools_bp.post("/check-client-account")
async def shannon_check_client_account(request: Request):
    """Fast MongoDB lookup for existing clients: active bonds, court dates, balance, discharge."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    defendant_name = str(params.get("defendant_name") or params.get("name") or "").strip()
    case_number = str(params.get("case_number") or params.get("booking_number") or "").strip()
    phone_raw = str(params.get("phone") or params.get("caller_phone") or "").strip()
    query_type = str(params.get("query_type") or "all").strip().lower()
    phone_last10 = _phone_last10(phone_raw)

    if not defendant_name and not case_number and len(phone_last10) != 10:
        return JSONResponse(
            {
                "success": False,
                "found": False,
                "status": "need_identifier",
                "message": "I need the defendant's full name, case number, or the phone number on file to check an existing account.",
            }
        )

    bonds_col = get_collection("active_bonds")
    proj = {
        "_id": 0,
        "bond_case_id": 1,
        "defendant_name": 1,
        "county": 1,
        "state": 1,
        "case_number": 1,
        "booking_number": 1,
        "status": 1,
        "bond_status": 1,
        "bond_amount": 1,
        "premium_amount": 1,
        "balance_due": 1,
        "amount_paid": 1,
        "next_court_date": 1,
        "court_date": 1,
        "court_location": 1,
        "posted_at": 1,
        "swipesimple_payment_link": 1,
        "invoice_payment_link": 1,
        "share_invoice_link": 1,
        "payment_link": 1,
    }

    matches: list[dict[str, Any]] = []
    if case_number:
        pat = {"$regex": f"^{re.escape(case_number)}$", "$options": "i"}
        matches = await bonds_col.find(
            {"$or": [{"case_number": pat}, {"booking_number": pat}]},
            proj,
        ).limit(6).to_list(length=6)

    if not matches and defendant_name:
        tokens = _name_tokens(defendant_name)
        if len(tokens) >= 2:
            clauses = [{"defendant_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]]
            matches = await bonds_col.find({"$and": clauses}, proj).limit(6).to_list(length=6)

    if not matches and len(phone_last10) == 10:
        ph_q = _match_phone_regex(phone_last10)
        matches = await bonds_col.find(
            {
                "$or": [
                    {"indemnitor_phone": ph_q},
                    {"defendant_phone": ph_q},
                    {"caller_phone": ph_q},
                    {"phone": ph_q},
                ]
            },
            proj,
        ).limit(6).to_list(length=6)

    if not matches:
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "found": False,
                    "status": "not_found",
                    "office_phone": OFFICE_PHONE_DISPLAY,
                    "message": (
                        "I did not find an active Shamrock bond account matching those details. "
                        f"If you'd like a bondsman to look up an older or newly posted bond, call our office at {OFFICE_PHONE_DISPLAY}."
                    ),
                }
            )
        )

    distinct_names = list(
        dict.fromkeys(
            re.sub(r"[^a-z]", "", str(m.get("defendant_name") or "").lower())
            for m in matches
            if m.get("defendant_name")
        )
    )
    if len(distinct_names) > 1 and not case_number:
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "found": False,
                    "ambiguous": True,
                    "status": "multiple_accounts",
                    "message": (
                        "I see more than one account matching that information. "
                        "Can you give me the defendant's full name and case number so I pull the exact account?"
                    ),
                }
            )
        )

    bond = matches[0]
    def_name = str(bond.get("defendant_name") or defendant_name).strip()
    case_no = str(bond.get("case_number") or "").strip()
    booking_no = str(bond.get("booking_number") or "").strip()
    bond_status = str(bond.get("status") or bond.get("bond_status") or "active").strip()

    # Court reminders lookup (non-PII)
    court_info = ""
    try:
        rem_q: list[dict[str, Any]] = []
        if case_no:
            rem_q.append({"case_number": {"$regex": f"^{re.escape(case_no)}$", "$options": "i"}})
        if booking_no:
            rem_q.append({"booking_number": {"$regex": f"^{re.escape(booking_no)}$", "$options": "i"}})
        if not rem_q and def_name:
            toks = _name_tokens(def_name)
            if len(toks) >= 2:
                rem_q.append({"$and": [{"defendant_name": {"$regex": re.escape(t), "$options": "i"}} for t in toks[:3]]})
        if rem_q:
            rem = await get_collection("court_reminders").find_one(
                {"$or": rem_q} if len(rem_q) > 1 else rem_q[0],
                {"_id": 0, "court_date": 1, "court_time": 1, "court_location": 1},
            )
            if isinstance(rem, dict):
                court_info = " ".join(
                    p for p in (
                        str(rem.get("court_date") or "").strip(),
                        str(rem.get("court_time") or "").strip(),
                        str(rem.get("court_location") or "").strip(),
                    )
                    if p
                )
    except Exception:
        pass
    if not court_info:
        court_info = " ".join(
            p for p in (
                str(bond.get("next_court_date") or bond.get("court_date") or "").strip(),
                str(bond.get("court_location") or "").strip(),
            )
            if p
        )

    # Payment plan & payments lookup (non-PII summary only)
    balance_due = bond.get("balance_due")
    next_payment_date = ""
    total_paid = 0.0
    try:
        pay_filters: list[dict[str, Any]] = []
        if bond.get("bond_case_id"):
            pay_filters.append({"bond_case_id": bond["bond_case_id"]})
        if case_no:
            pay_filters.append({"case_number": {"$regex": f"^{re.escape(case_no)}$", "$options": "i"}})
        if pay_filters:
            pq = {"$or": pay_filters} if len(pay_filters) > 1 else pay_filters[0]
            plan = await get_collection("payment_plans").find_one(
                pq,
                {"_id": 0, "balance_remaining": 1, "balance_due": 1, "next_due_date": 1, "status": 1},
            )
            if isinstance(plan, dict):
                if plan.get("balance_remaining") is not None:
                    balance_due = plan.get("balance_remaining")
                elif plan.get("balance_due") is not None:
                    balance_due = plan.get("balance_due")
                next_payment_date = str(plan.get("next_due_date") or "").strip()

            paid_rows = await get_collection("payments").find(
                pq,
                {"_id": 0, "amount": 1, "status": 1},
            ).limit(25).to_list(length=25)
            for row in paid_rows:
                st = str(row.get("status") or "").lower()
                if st in ("", "paid", "completed", "approved", "succeeded"):
                    try:
                        total_paid += float(row.get("amount") or 0)
                    except (TypeError, ValueError):
                        pass
    except Exception:
        pass

    # Discharge status lookup
    discharge_status = ""
    try:
        if case_no:
            dq = await get_collection("discharge_queue").find_one(
                {"case_number": {"$regex": f"^{re.escape(case_no)}$", "$options": "i"}},
                {"_id": 0, "status": 1, "discharge_date": 1},
            )
            if isinstance(dq, dict):
                discharge_status = str(dq.get("status") or "recorded").strip()
    except Exception:
        pass

    from dashboard.services.payment_links import payment_link_for

    pay_link = payment_link_for("shannon", bond)
    parts = [f"I found the Shamrock account for {def_name}"]
    if case_no:
        parts.append(f"(case {case_no})")
    parts.append(f"— current bond status is {bond_status}.")
    if court_info:
        parts.append(f"Next court date on file: {court_info}.")
    if balance_due is not None and balance_due != "":
        try:
            bal_f = float(str(balance_due).replace("$", "").replace(",", ""))
            parts.append(f"Current balance showing on file is ${bal_f:,.2f}.")
        except (TypeError, ValueError):
            pass
    if next_payment_date:
        parts.append(f"Next scheduled payment date: {next_payment_date}.")
    if discharge_status:
        parts.append(f"Discharge status: {discharge_status}.")
    parts.append(f"For detailed billing or payment adjustments, our office can help at {OFFICE_PHONE_DISPLAY}.")

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "found": True,
                "status": "found",
                "query_type": query_type,
                "account": {
                    "defendant_name": def_name,
                    "county": str(bond.get("county") or ""),
                    "case_number": case_no,
                    "bond_status": bond_status,
                    "bond_amount": bond.get("bond_amount"),
                    "next_court_date": court_info,
                    "balance_due": balance_due,
                    "total_paid": round(total_paid, 2) if total_paid > 0 else None,
                    "next_payment_date": next_payment_date,
                    "discharge_status": discharge_status,
                    "payment_link": pay_link,
                },
                "office_phone": OFFICE_PHONE_DISPLAY,
                "message": " ".join(parts),
            }
        )
    )


@shannon_voice_tools_bp.post("/save-paperwork-answers")
async def shannon_save_paperwork_answers(request: Request):
    """Incrementally save voice underwriting answers to MongoDB paperwork_packets + intake_queue."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    packet_id = _voice_case_ref(params)
    now_iso = _now_iso()

    # Keep only non-empty allowlisted fields so partial saves never wipe earlier answers or OCR.
    collected: dict[str, Any] = {}
    for key in _PAPERWORK_ANSWER_FIELDS:
        val = params.get(key)
        if val is not None and str(val).strip() != "":
            collected[key] = str(val).strip()

    if not collected:
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "case_reference": packet_id,
                "message": "No answers were provided to save yet.",
            }
        )

    set_fields: dict[str, Any] = {
        "packet_id": packet_id,
        "source": "shannon_voice",
        "pending_staff_match": True,
        "updated_at": now_iso,
    }
    for k, v in collected.items():
        set_fields[k] = v
        set_fields[f"voice_answers.{k}"] = v
    if collected.get("indemnitor_name"):
        set_fields["shannon_confirmed_name"] = collected["indemnitor_name"]
    if collected.get("employer_name") and not collected.get("indemnitor_employer"):
        set_fields["indemnitor_employer"] = collected["employer_name"]

    try:
        await get_collection("paperwork_packets").update_one(
            {"packet_id": packet_id},
            {"$set": set_fields, "$setOnInsert": {"created_at": now_iso}},
            upsert=True,
        )
    except Exception as exc:
        logger.warning("[shannon_save_paperwork] packet upsert failed: %s", type(exc).__name__)
        return JSONResponse(
            {"success": False, "status": "error", "error": "db_write_failed"},
            status_code=500,
        )

    # Best-effort sync to intake_queue + durable deduped fanout if we have an identity anchor.
    intake_synced = False
    try:
        from dashboard.routers.intake import _extract_defendant, _extract_indemnitor, _has_intake_anchor, _normalize_intake
        from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save

        intake_params = dict(collected)
        intake_params["intakeId"] = packet_id
        if intake_params.get("caller_phone") and not intake_params.get("phone"):
            intake_params["phone"] = intake_params["caller_phone"]
        ind = _extract_indemnitor(intake_params, apply_defaults=False)
        def_ = _extract_defendant(intake_params, apply_defaults=False)
        if _has_intake_anchor(ind, def_):
            intake_id, intake_doc = await _normalize_intake(
                intake_params,
                source="shannon_voice",
                extra={"source_detail": "elevenlabs_save_paperwork_answers"},
            )
            fanout_doc = await intake_for_fanout(get_collection("intake_queue"), intake_id, intake_doc)
            schedule_after_save(fanout_doc)
            intake_synced = True
    except Exception as exc:
        logger.debug("[shannon_save_paperwork] intake sync skipped: %s", type(exc).__name__)

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "status": "saved",
                "case_reference": packet_id,
                "packet_id": packet_id,
                "section": collected.get("section") or "general",
                "saved_fields_count": len(collected),
                "intake_synced": intake_synced,
                "message": f"Saved {len(collected)} answers to case {packet_id}.",
            }
        )
    )


def _build_paperwork_email_bodies(
    *,
    indemnitor_name: str,
    defendant_name: str,
    county: str,
    packet_id: str,
    sign_url: str,
    payment_link: str,
    portal_url: str,
) -> tuple[str, str, str]:
    subj_def = f" for {defendant_name}" if defendant_name else ""
    subject = f"Shamrock Bail Bonds — Sign Your Bond Paperwork{subj_def} (Ref {packet_id})"
    greeting_name = indemnitor_name or "there"
    body_text = (
        f"Hi {greeting_name},\n\n"
        f"Your Shamrock Bail Bonds e-signature packet{subj_def}"
        + (f" ({county} County)" if county else "")
        + " is ready.\n\n"
        f"1. Sign your DocuSeal paperwork here:\n{sign_url}\n\n"
        f"2. Pay your bond premium online (SwipeSimple):\n{payment_link}\n\n"
        f"Paperwork Portal: {portal_url}\n"
        f"Case Reference: {packet_id}\n\n"
        f"Need help right away? Call our 24/7 office at ({OFFICE_PHONE_DISPLAY[:3]}) {OFFICE_PHONE_DISPLAY[4:]}.\n"
        f"Shamrock Bail Bonds | {OFFICE_ADDRESS}\n"
    )
    e_name = html.escape(greeting_name)
    e_def = html.escape(defendant_name or "your loved one")
    e_county = html.escape(county or "Florida")
    e_ref = html.escape(packet_id)
    e_sign = html.escape(sign_url, quote=True)
    e_pay = html.escape(payment_link, quote=True)
    body_html = (
        '<div style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 560px; margin: 0 auto; color: #111827;">'
        '<div style="background: #064e3b; color: #ffffff; padding: 18px 22px; border-radius: 10px 10px 0 0;">'
        '<h2 style="margin: 0; font-size: 20px;">Shamrock Bail Bonds</h2>'
        '<p style="margin: 4px 0 0; font-size: 13px; color: #d1fae5;">Simple. Secure. Everywhere.</p>'
        "</div>"
        '<div style="border: 1px solid #e5e7eb; border-top: none; padding: 22px; border-radius: 0 0 10px 10px;">'
        f"<p>Hi {e_name},</p>"
        f"<p>Your bond paperwork for <strong>{e_def}</strong> ({e_county} County, Ref <code>{e_ref}</code>) is ready to sign.</p>"
        '<p style="text-align: center; margin: 22px 0;">'
        f'<a href="{e_sign}" style="background: #059669; color: #ffffff; padding: 13px 24px; border-radius: 8px; text-decoration: none; font-weight: 700; display: inline-block;">'
        "Review &amp; Sign Paperwork (DocuSeal)</a></p>"
        '<p style="text-align: center; margin: 14px 0;">'
        f'<a href="{e_pay}" style="background: #1d4ed8; color: #ffffff; padding: 11px 22px; border-radius: 8px; text-decoration: none; font-weight: 600; display: inline-block;">'
        "Pay Bond Premium Online</a></p>"
        f'<p style="font-size: 12px; color: #6b7280; margin-top: 20px;">Direct signing link: <a href="{e_sign}">{e_sign}</a></p>'
        f'<p style="font-size: 12px; color: #6b7280;">24/7 Office: ({OFFICE_PHONE_DISPLAY[:3]}) {OFFICE_PHONE_DISPLAY[4:]} &middot; {html.escape(OFFICE_ADDRESS)}</p>'
        "</div></div>"
    )
    return subject, body_text, body_html


@shannon_voice_tools_bp.post("/email-paperwork")
async def shannon_email_paperwork_tool(request: Request):
    """Direct ElevenLabs voice tool: generate DocuSeal packet, email via Gmail API, text via BlueBubbles, alert staff."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)

    indemnitor_email = str(params.get("indemnitor_email") or params.get("email") or "").strip()
    coind_email = str(params.get("coindemnitor_email") or "").strip()
    indemnitor_phone = str(
        params.get("indemnitor_phone") or params.get("caller_phone") or params.get("phone") or ""
    ).strip()
    caller_role = str(params.get("caller_role") or "indemnitor").strip().lower()

    if caller_role == "defendant":
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "We never email paperwork to a jail or defendant directly. Please give me the cosigner's email address and mobile number.",
            }
        )
    if indemnitor_email and _JAIL_EMAIL_RE.search(indemnitor_email):
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "Never send bond paperwork to a jail email address. Please give me the cosigner's personal email address.",
            }
        )
    if coind_email and _JAIL_EMAIL_RE.search(coind_email):
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "Never send bond paperwork to a jail email address. Please give me the co-cosigner's personal email address.",
            }
        )
    if not indemnitor_email or "@" not in indemnitor_email:
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "I need the cosigner's email address before I can generate and send the DocuSeal paperwork packet.",
            }
        )
    defendant_email = str(params.get("defendant_email") or "").strip().lower()
    if defendant_email and defendant_email == indemnitor_email.lower():
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "error": "signer_is_defendant",
                "message": "We never email the signing packet to the defendant's own email. Please give me the cosigner's email address.",
            }
        )

    packet_id = _voice_case_ref(params)
    # Hydrate any previously saved answers from save-paperwork-answers onto the DocuSeal body!
    merged: dict[str, Any] = {}
    try:
        existing = await get_collection("paperwork_packets").find_one({"packet_id": packet_id}, {"_id": 0})
        if isinstance(existing, dict):
            for key in _PAPERWORK_ANSWER_FIELDS:
                if existing.get(key) not in (None, ""):
                    merged[key] = existing[key]
            va = existing.get("voice_answers")
            if isinstance(va, dict):
                for k, v in va.items():
                    if v not in (None, "") and k not in merged:
                        merged[k] = v
    except Exception:
        pass

    for k, v in params.items():
        if v is not None and str(v).strip() != "":
            merged[k] = v
    merged["packet_id"] = packet_id
    merged["case_reference"] = packet_id
    merged["indemnitor_email"] = indemnitor_email
    if indemnitor_phone and not merged.get("indemnitor_phone"):
        merged["indemnitor_phone"] = indemnitor_phone

    from dashboard.routers.paperwork import create_shannon_docuseal_packet

    payload, status_code = await create_shannon_docuseal_packet(merged, skip_bond_binding=True)
    if payload.get("success") and not payload.get("pending_staff_match"):
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "error": "staff_match_required",
                "message": (
                    "That packet is not in the pending staff-match state, so I will not email or text it. "
                    f"A bondsman needs to confirm the match first. Call {OFFICE_PHONE_DISPLAY}."
                ),
            }
        )
    if status_code != 200 or not payload.get("success"):
        err_msg = str(payload.get("message") or payload.get("error") or "Unable to generate paperwork right now.")
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": False,
                    "status": "error",
                    "error": payload.get("error") or "packet_creation_failed",
                    "issues": payload.get("issues"),
                    "message": (
                        f"{err_msg} Our licensed bondsman can finish this with you directly at {OFFICE_PHONE_DISPLAY}."
                    ),
                }
            ),
            status_code=200,  # Voice tools expect structured JSON so agent reads `message` cleanly.
        )

    sign_url = str(payload.get("indemnitor_sign_url") or "")
    coind_sign_url = str(payload.get("coindemnitor_sign_url") or "")
    payment_link = str(payload.get("payment_link") or "")
    portal_url = str(payload.get("portal_url") or "https://paperwork.shamrockbailbonds.biz")
    def_name = str(merged.get("defendant_name") or "").strip()
    ind_name = str(merged.get("indemnitor_name") or "").strip()
    county = str(merged.get("county") or "").strip()

    # 1) Send email directly via Gmail API (bounded 7s timeout)
    emailed = False
    email_err = ""
    if sign_url:
        try:
            from dashboard.services.gmail_reader import GmailReaderService

            subject, body_text, body_html = _build_paperwork_email_bodies(
                indemnitor_name=ind_name,
                defendant_name=def_name,
                county=county,
                packet_id=packet_id,
                sign_url=sign_url,
                payment_link=payment_link,
                portal_url=portal_url,
            )
            gmail_svc = GmailReaderService()
            mail_res = await asyncio.wait_for(
                asyncio.to_thread(
                    gmail_svc.send_email,
                    indemnitor_email,
                    subject,
                    body_text,
                    body_html=body_html,
                ),
                timeout=7.0,
            )
            emailed = bool(isinstance(mail_res, dict) and mail_res.get("success"))
            if not emailed:
                email_err = str((mail_res or {}).get("error") or "email_failed")

            if coind_email and coind_sign_url and coind_email.lower() != indemnitor_email.lower():
                c_subj, c_txt, c_html = _build_paperwork_email_bodies(
                    indemnitor_name=str(merged.get("coindemnitor_name") or "").strip(),
                    defendant_name=def_name,
                    county=county,
                    packet_id=packet_id,
                    sign_url=coind_sign_url,
                    payment_link=payment_link,
                    portal_url=portal_url,
                )
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(
                            gmail_svc.send_email,
                            coind_email,
                            c_subj,
                            c_txt,
                            body_html=c_html,
                        ),
                        timeout=6.0,
                    )
                except Exception:
                    pass
        except asyncio.TimeoutError:
            email_err = "gmail_timeout"
        except Exception as exc:
            email_err = type(exc).__name__

    # 2) Also text signing + payment links via BlueBubbles (bounded 8s timeout, never Twilio, never 727)
    texted = False
    text_err = ""
    if indemnitor_phone and sign_url:
        sms_msg = (
            f"☘️ Shamrock Bail Bonds: Your DocuSeal paperwork"
            + (f" for {def_name}" if def_name else "")
            + f" is ready to sign: {sign_url}"
            + (f"\nPay online: {payment_link}" if payment_link else "")
        )
        texted, text_err = await _send_bounded_bb_text(indemnitor_phone, sms_msg, timeout_secs=8.0)

    # 3) Alert staff phones (9365, 7008, 0178) immediately
    try:
        from dashboard.services.staff_lead_alerts import (
            format_event_staff_alert,
            schedule_staff_event_alert,
        )

        schedule_staff_event_alert(
            f"voice_paperwork_sent:{packet_id}",
            format_event_staff_alert(
                "paperwork_sent",
                source="shannon_voice",
                defendant_name=def_name,
                contact_name=ind_name,
                contact_phone=indemnitor_phone,
                county=county,
                amount=str(merged.get("bond_amount") or ""),
                reference_id=packet_id,
                notes=f"DocuSeal sent (email={'ok' if emailed else 'no'}, text={'ok' if texted else 'no'})",
                crm_hash="#paperwork",
            ),
        )
    except Exception:
        pass

    if emailed and texted:
        spoken = (
            f"I just emailed and texted your DocuSeal bond paperwork packet (reference {packet_id}) "
            "along with your online payment link. Please check your inbox and text messages to review and sign, "
            f"and call us anytime at {OFFICE_PHONE_DISPLAY} if you have questions."
        )
    elif emailed:
        spoken = (
            f"I just emailed your DocuSeal bond paperwork packet (reference {packet_id}) "
            "with your signing and payment links. Please check your inbox and spam folder, "
            f"and call us anytime at {OFFICE_PHONE_DISPLAY}."
        )
    elif texted:
        spoken = (
            f"Your DocuSeal paperwork packet (reference {packet_id}) is ready and I texted the signing link "
            "straight to your phone. Email delivery had a delay, so use the text link right away or call us "
            f"at {OFFICE_PHONE_DISPLAY}."
        )
    else:
        spoken = (
            f"I created your DocuSeal packet (reference {packet_id}) and alerted our bondsman, "
            "but automated email and text delivery hit a temporary delay. Please call our office at "
            f"{OFFICE_PHONE_DISPLAY} and our agent will hand-deliver your signing link immediately."
        )

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "status": "sent" if (emailed or texted) else "created_pending_delivery",
                "packet_id": packet_id,
                "case_reference": packet_id,
                "submission_id": payload.get("submission_id"),
                "emailed": emailed,
                "email_error": email_err,
                "texted": texted,
                "text_error": text_err,
                "surety_id": payload.get("surety_id"),
                "indemnitor_sign_url": sign_url,
                "payment_link": payment_link,
                "office_phone": OFFICE_PHONE_DISPLAY,
                "message": spoken,
            }
        )
    )


@shannon_voice_tools_bp.post("/schedule-office-visit")
async def shannon_schedule_office_visit(request: Request):
    """Schedule an in-office visit at 1528 Broadway, text directions via BB, and alert 9365/7008/0178."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    caller_name = str(params.get("caller_name") or params.get("indemnitor_name") or "").strip()
    caller_phone = str(params.get("phone") or params.get("caller_phone") or "").strip()
    defendant_name = str(params.get("defendant_name") or "").strip()
    preferred_date = str(params.get("preferred_date") or "Today").strip()
    preferred_time = str(params.get("preferred_time") or "Next available").strip()
    purpose = str(params.get("purpose") or "Post bail / sign paperwork").strip()
    notes = str(params.get("notes") or "").strip()

    if not caller_name and not caller_phone:
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "I need your name and phone number to put your office visit on the calendar.",
            }
        )

    visit_ref = f"VISIT-{secrets.token_hex(3).upper()}"
    now_iso = _now_iso()
    when_label = f"{preferred_date} at {preferred_time}".strip()

    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "shannon_voice",
                    "event_type": "office_visit_scheduled",
                    "visit_ref": visit_ref,
                    "caller_name": caller_name,
                    "caller_tail": _safe_tail(caller_phone),
                    "defendant_name": defendant_name,
                    "preferred_date": preferred_date,
                    "preferred_time": preferred_time,
                    "purpose": purpose,
                    "notes": notes[:200],
                    "timestamp": now_iso,
                }
            )
        )
    except Exception as exc:
        logger.warning("[shannon_office_visit] audit write failed: %s", type(exc).__name__)

    # Also save into intake_queue so it surfaces on the CRM intake desk.
    try:
        from dashboard.routers.intake import _normalize_intake

        await _normalize_intake(
            {
                "intakeId": visit_ref,
                "indemnitorName": caller_name,
                "phone": caller_phone,
                "defendantName": defendant_name,
                "notes": f"Office Visit ({when_label}): {purpose}. {notes}".strip(),
            },
            source="shannon_voice",
            extra={"source_detail": "elevenlabs_office_visit"},
        )
    except Exception:
        pass

    # Alert 9365, 7008, 0178 immediately
    try:
        from dashboard.services.staff_lead_alerts import (
            format_event_staff_alert,
            schedule_staff_event_alert,
        )

        schedule_staff_event_alert(
            f"office_visit:{visit_ref}",
            format_event_staff_alert(
                "office_visit",
                source="shannon_voice",
                defendant_name=defendant_name,
                contact_name=caller_name,
                contact_phone=caller_phone,
                reference_id=visit_ref,
                notes=f"{when_label} — {purpose}",
                crm_hash="#intake",
            ),
        )
    except Exception:
        pass

    maps_link = _maps_url(OFFICE_ADDRESS)
    texted = False
    if _phone_last10(caller_phone):
        sms = (
            f"☘️ Shamrock Bail Bonds — Office Visit Confirmed ({when_label})\n"
            f"Address: {OFFICE_ADDRESS}\n"
            f"Directions: {maps_link}\n"
            f"Questions? Call ({OFFICE_PHONE_DISPLAY[:3]}) {OFFICE_PHONE_DISPLAY[4:]}"
        )
        texted, _ = await _send_bounded_bb_text(caller_phone, sms, timeout_secs=8.0)

    text_note = " I also texted our address and directions to your phone." if texted else ""
    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "status": "scheduled",
                "visit_ref": visit_ref,
                "preferred_date": preferred_date,
                "preferred_time": preferred_time,
                "office_address": OFFICE_ADDRESS,
                "office_hours": OFFICE_HOURS,
                "maps_url": maps_link,
                "texted": texted,
                "office_phone": OFFICE_PHONE_DISPLAY,
                "message": (
                    f"You're all set for {when_label} at our Fort Myers office — {OFFICE_ADDRESS}. "
                    f"Our team has been notified.{text_note} Call {OFFICE_PHONE_DISPLAY} if your timing changes."
                ),
            }
        )
    )


@shannon_voice_tools_bp.post("/send-payment-link")
async def shannon_send_payment_link(request: Request):
    """Text the canonical SwipeSimple payment link via BlueBubbles (never Twilio, never 727)."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    phone = str(params.get("caller_phone") or params.get("phone") or params.get("to_phone") or "").strip()
    case_ref = str(params.get("case_reference") or params.get("packet_id") or "").strip()
    defendant_name = str(params.get("defendant_name") or "").strip()

    if len(_phone_last10(phone)) != 10:
        return JSONResponse(
            {
                "success": False,
                "status": "error",
                "message": "I need your 10-digit mobile number to text you the secure online payment link.",
            }
        )

    case_doc: dict[str, Any] | None = None
    if case_ref:
        try:
            case_doc = await get_collection("paperwork_packets").find_one(
                {"packet_id": case_ref},
                {"_id": 0, "swipesimple_payment_link": 1, "invoice_payment_link": 1, "share_invoice_link": 1, "payment_link": 1},
            )
        except Exception:
            case_doc = None

    from dashboard.services.payment_links import payment_link_for

    pay_link = payment_link_for("shannon", case_doc)
    sms = (
        f"☘️ Shamrock Bail Bonds — Secure Online Payment Link"
        + (f" ({defendant_name})" if defendant_name else "")
        + f":\n{pay_link}\n"
        f"Questions? Call ({OFFICE_PHONE_DISPLAY[:3]}) {OFFICE_PHONE_DISPLAY[4:]}"
    )
    sent, err = await _send_bounded_bb_text(phone, sms, timeout_secs=8.0)

    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "shannon_voice",
                    "event_type": "voice_payment_link_sent",
                    "sent": sent,
                    "error": err,
                    "phone_tail": _safe_tail(phone),
                    "timestamp": _now_iso(),
                }
            )
        )
    except Exception:
        pass

    if sent:
        return JSONResponse(
            redact_internal_keys(
                {
                    "success": True,
                    "status": "sent",
                    "sent": True,
                    "payment_link": pay_link,
                    "message": (
                        "I just texted our secure SwipeSimple payment link to your phone. "
                        f"If you don't see it within a minute, call our office at {OFFICE_PHONE_DISPLAY}."
                    ),
                }
            )
        )

    return JSONResponse(
        redact_internal_keys(
            {
                "success": False,
                "status": "delivery_failed",
                "sent": False,
                "error": err,
                "payment_link": pay_link,
                "office_phone": OFFICE_PHONE_DISPLAY,
                "message": (
                    "Text delivery hit a temporary delay, so you can pay directly by calling our office "
                    f"at {OFFICE_PHONE_DISPLAY} and a bondsman will take care of you right away."
                ),
            }
        )
    )


@shannon_voice_tools_bp.post("/send-directions")
async def shannon_send_directions(request: Request):
    """Look up verified Shamrock office, jail, or courthouse directions and text Google Maps link via BlueBubbles."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    phone = str(params.get("caller_phone") or params.get("phone") or params.get("to_phone") or "").strip()
    county_raw = str(params.get("county") or "Lee").strip()
    loc_type = str(params.get("location_type") or "office").strip().lower()
    county_key, county_display = _clean_county_key(county_raw)

    entries: list[tuple[str, str]] = []
    if loc_type in ("office", "shamrock", "hq", "both"):
        entries.append(("Shamrock Bail Bonds Office", OFFICE_ADDRESS))

    if loc_type in ("jail", "detention", "corrections", "both"):
        j_info = FL_COUNTY_JAIL_INFO.get(county_key)
        if j_info:
            entries.append((j_info["jail_name"], j_info["jail_address"]))
        else:
            entries.append((f"{county_display or 'County'} Jail", f"{county_display or 'Florida'} County Jail, FL"))

    if loc_type in ("court", "courthouse", "justice", "clerk"):
        c_info = FL_COUNTY_COURTHOUSE_INFO.get(county_key)
        if c_info:
            entries.append((c_info["name"], c_info["address"]))
        else:
            entries.append((f"{county_display or 'County'} Courthouse", f"{county_display or 'Florida'} County Courthouse, FL"))

    if not entries:
        entries.append(("Shamrock Bail Bonds Office", OFFICE_ADDRESS))

    primary_name, primary_addr = entries[0]
    maps_link = _maps_url(primary_addr)

    sms_lines = ["☘️ Shamrock Bail Bonds — Directions:"]
    for label, addr in entries:
        sms_lines.append(f"{label}: {addr}")
        sms_lines.append(_maps_url(addr))
    sms_lines.append(f"24/7 Office: ({OFFICE_PHONE_DISPLAY[:3]}) {OFFICE_PHONE_DISPLAY[4:]}")

    texted = False
    text_err = ""
    if len(_phone_last10(phone)) == 10:
        texted, text_err = await _send_bounded_bb_text(phone, "\n".join(sms_lines), timeout_secs=8.0)

    spoken_addrs = "; ".join(f"{label} at {addr}" for label, addr in entries)
    text_suffix = " I just texted you the Google Maps link as well." if texted else ""
    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "status": "sent" if texted else "verbal_only",
                "texted": texted,
                "text_error": text_err,
                "location_type": loc_type,
                "county": county_display or "Lee",
                "locations": [{"name": lbl, "address": addr, "maps_url": _maps_url(addr)} for lbl, addr in entries],
                "maps_url": maps_link,
                "message": f"Here is the address: {spoken_addrs}.{text_suffix}",
            }
        )
    )


@shannon_voice_tools_bp.post("/send-sms")
async def shannon_send_sms(request: Request):
    """Direct BlueBubbles-only text tool for ElevenLabs (never Twilio, never 727)."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    to_phone = str(params.get("to_phone") or params.get("phone") or params.get("caller_phone") or "").strip()
    message = str(params.get("message") or params.get("body") or "").strip()
    msg_type = str(params.get("message_type") or "general").strip()

    if len(_phone_last10(to_phone)) != 10:
        return JSONResponse(
            {"success": False, "status": "error", "message": "I need a valid 10-digit mobile number to send a text."}
        )
    if not message:
        return JSONResponse(
            {"success": False, "status": "error", "message": "No message content was provided to send."}
        )

    sent, err = await _send_bounded_bb_text(to_phone, message[:1000], timeout_secs=8.0)
    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "shannon_voice",
                    "event_type": "voice_sms_sent",
                    "message_type": msg_type,
                    "sent": sent,
                    "error": err,
                    "phone_tail": _safe_tail(to_phone),
                    "timestamp": _now_iso(),
                }
            )
        )
    except Exception:
        pass

    return JSONResponse(
        redact_internal_keys(
            {
                "success": sent,
                "status": "sent" if sent else "failed",
                "sent": sent,
                "rail": "bluebubbles",
                "error": err,
                "message": (
                    "I just sent that text to your phone."
                    if sent
                    else f"Text delivery hit a temporary delay. You can reach our office anytime at {OFFICE_PHONE_DISPLAY}."
                ),
            }
        )
    )


@shannon_voice_tools_bp.post("/caller-history")
async def shannon_caller_history(request: Request):
    """Fast MongoDB + Mem0 returning-caller lookup (replaces Netlify->GAS relay)."""
    if not _voice_auth_ok(request):
        return JSONResponse({"success": False, "error": "unauthorized"}, status_code=401)
    params = await _parse_voice_json(request)
    phone = str(params.get("caller_phone") or params.get("phone") or "").strip()
    last10 = _phone_last10(phone)
    if len(last10) != 10:
        return JSONResponse(
            {
                "success": True,
                "returning_caller": False,
                "known_defendants": [],
                "recent_memories": [],
                "message": "No caller phone number provided; treat as a new caller.",
            }
        )

    ph_q = _match_phone_regex(last10)
    intakes: list[dict[str, Any]] = []
    packets: list[dict[str, Any]] = []
    bonds: list[dict[str, Any]] = []
    memories: list[str] = []

    try:
        intakes = await get_collection("intake_queue").find(
            {"$or": [{"indemnitor_phone": ph_q}, {"phone": ph_q}, {"caller_phone": ph_q}]},
            {"_id": 0, "intake_id": 1, "defendant_name": 1, "defendant_county": 1, "status": 1, "created_at": 1},
        ).sort("created_at", -1).limit(5).to_list(length=5)
    except Exception:
        pass

    try:
        packets = await get_collection("paperwork_packets").find(
            {"$or": [{"indemnitor_phone": ph_q}, {"caller_phone": ph_q}]},
            {"_id": 0, "packet_id": 1, "defendant_name": 1, "county": 1, "docuseal_status": 1, "updated_at": 1},
        ).sort("updated_at", -1).limit(5).to_list(length=5)
    except Exception:
        pass

    try:
        bonds = await get_collection("active_bonds").find(
            {"$or": [{"indemnitor_phone": ph_q}, {"defendant_phone": ph_q}]},
            {"_id": 0, "defendant_name": 1, "county": 1, "status": 1, "case_number": 1},
        ).limit(5).to_list(length=5)
    except Exception:
        pass

    try:
        from dashboard.services import mem0_service

        memories = await asyncio.wait_for(
            mem0_service.search_facts(last10, "prior bail bond call defendant status", limit=5),
            timeout=3.5,
        )
    except Exception:
        memories = []

    defendants = list(
        dict.fromkeys(
            str(d.get("defendant_name") or "").strip()
            for d in (*bonds, *packets, *intakes)
            if str(d.get("defendant_name") or "").strip()
        )
    )[:5]

    returning = bool(intakes or packets or bonds or memories)
    if returning:
        def_str = ", ".join(defendants) if defendants else "an earlier inquiry"
        spoken = f"Returning caller found with prior Shamrock history ({def_str})."
    else:
        spoken = "No prior Shamrock records found for this phone number."

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "returning_caller": returning,
                "intake_count": len(intakes),
                "packet_count": len(packets),
                "active_bond_count": len(bonds),
                "known_defendants": defendants,
                "recent_memories": memories[:5],
                "message": spoken,
            }
        )
    )
