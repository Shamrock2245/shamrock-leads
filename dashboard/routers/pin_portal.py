"""
ShamrockLeads — Mobile PIN Portal Router (paperwork.shamrockbailbonds.biz)
========================================================================
Serves mobile PWA UI and fast 6-digit OTP PIN authentication for indemnitor e-signing.
OTP is delivered exclusively via BlueBubbles (iMessage / green SMS through Messages).
Never routes client text through Twilio.
"""
import html as html_lib
import json
import os
import re
import random
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from dashboard.deps import get_collection

logger = logging.getLogger(__name__)

pin_portal_router = APIRouter(prefix="/api/portal", tags=["pin_portal"])
portal_page_router = APIRouter(tags=["pin_portal_pages"])

# 6-digit PIN OTP store in MongoDB `portal_pins`
# pin -> {phone, intake_id, booking_number, expires_at}

_TEST_PHONE = "2395550199"
# Optional staff smoke bypass — env only (empty = disabled). Never hardcode in source.
_MASTER_PIN = (os.getenv("PORTAL_STAFF_MASTER_PIN") or os.getenv("PAPERWORK_STAFF_EXCEPTION_PIN") or "").strip()


class SendPinRequest(BaseModel):
    phone: str
    booking_number: Optional[str] = None
    intake_id: Optional[str] = None
    role: Optional[str] = None
    intake_proof: Optional[str] = None
    attribution: Optional[Dict[str, Any]] = None


class VerifyPinRequest(BaseModel):
    phone: str
    pin: str


_PORTAL_ATTR_KEYS = (
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
    "gclid", "fbclid", "msclkid", "wbraid", "gbraid",
    "landing_path", "landing_county", "referrer_host", "source",
)
_ATTR_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_ATTR_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_ATTR_PHONE_RE = re.compile(r"^\+?[\d\s().-]{10,}$")


def _sanitize_portal_attribution(raw: Any) -> Dict[str, str]:
    """Normalize allowlisted non-PII UTM / click-ID / landing context for PIN sessions."""
    if not isinstance(raw, dict):
        return {}
    src = dict(raw)
    if not src.get("landing_path") and src.get("landing_page"):
        src["landing_path"] = src.get("landing_page")
    out: Dict[str, str] = {}
    for k in _PORTAL_ATTR_KEYS:
        val = src.get(k)
        if val is None or isinstance(val, (dict, list)):
            continue
        cleaned = "".join(ch for ch in str(val) if ord(ch) >= 32 and ord(ch) != 127).strip()
        if not cleaned:
            continue
        if _ATTR_EMAIL_RE.search(cleaned) or _ATTR_SSN_RE.search(cleaned):
            continue
        if _ATTR_PHONE_RE.match(cleaned):
            digits = "".join(ch for ch in cleaned if ch.isdigit())
            if 10 <= len(digits) <= 15:
                continue
        out[k] = cleaned[:300 if k == "landing_path" else 128]
    return out


def _digits_phone(raw: str) -> str:
    return "".join(ch for ch in (raw or "") if ch.isdigit())[-10:]


def _self_serve_flag() -> bool:
    from dashboard.services.paperwork_self_serve import self_serve_prefill_enabled
    return self_serve_prefill_enabled()


def _extract_signing_link_from_packet(doc: Optional[dict], role: Optional[str] = None) -> str:
    """Pull the best DocuSeal/sign URL from a paperwork_packets document."""
    if not doc or not isinstance(doc, dict):
        return ""
    from dashboard.services.paperwork_signers import party_signers_from_packet, pick_party

    parties = party_signers_from_packet(doc)
    chosen = pick_party(parties, role=role)
    if chosen and chosen.get("sign_url"):
        return chosen["sign_url"]
    for key in ("signing_link", "magic_link", "sign_url", "embed_src"):
        val = doc.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val
    links = doc.get("sign_links") or []
    if isinstance(links, list):
        for u in links:
            if isinstance(u, str) and u.startswith("http"):
                return u
    return ""


_VOID_PACKET_STATUSES = frozenset({"voided", "cancelled", "canceled"})
_DEAD_SIGNER_STATUSES = frozenset({
    "voided", "cancelled", "canceled", "declined", "unverified",
})
# Launch modes the paperwork host understands. Anything else, including a
# typo, stays on the normal PIN / scan / signing-link flow.
_ID_UPLOAD_MODE = "id-upload"
_IN_PERSON_LAUNCH_MODES = frozenset({"kiosk", "ipad", "inperson", "1", "true"})
_ID_UPLOAD_DEAD_STATUSES = frozenset({
    "voided", "cancelled", "canceled", "declined", "revoked", "unverified", "expired",
})


def _packet_voided(doc: Optional[Dict[str, Any]]) -> bool:
    """A voided or cancelled packet must not yield a DocuSeal URL."""
    if not isinstance(doc, dict):
        return False
    if doc.get("voided") is True:
        return True
    return str(doc.get("status") or "").strip().lower() in _VOID_PACKET_STATUSES


def _signer_url_blocked(party: Optional[Dict[str, Any]]) -> bool:
    """Voided, declined, or unverified submitters do not get a signing URL."""
    if not isinstance(party, dict):
        return False
    return str(party.get("status") or "").strip().lower() in _DEAD_SIGNER_STATUSES


async def _resolve_packet_for_client(
    phone_str: str,
    booking: str = "",
    intake: str = "",
) -> Dict[str, Any]:
    """
    Find the newest non-voided paperwork packet for this client and return
    signing link + status metadata for the portal UI.
    """
    packets = get_collection("paperwork_packets")
    phone = _digits_phone(phone_str)
    or_clauses = []
    if booking:
        or_clauses.append({"booking_number": booking})
        or_clauses.append({"Booking_Number": booking})
        or_clauses.append({"defendant_booking_number": booking})
    if intake:
        or_clauses.append({"intake_id": intake})
        or_clauses.append({"Intake_ID": intake})
    if phone:
        # Match last 10 digits whether stored as 10-digit or E.164
        phone_pat = re.escape(phone) + r"$"
        or_clauses.extend([
            {"indemnitor_phone": {"$regex": phone_pat}},
            {"delivered_to": {"$regex": phone_pat}},
            {"signer_phone": {"$regex": phone_pat}},
            {"defendant_phone": {"$regex": phone_pat}},
            {"coindemnitor_phone": {"$regex": phone_pat}},
            {"co_indemnitor_phone": {"$regex": phone_pat}},
            {"indemnitor.phone": {"$regex": phone_pat}},
            {"defendant.phone": {"$regex": phone_pat}},
            {"parties.indemnitor.phone": {"$regex": phone_pat}},
            {"parties.defendant.phone": {"$regex": phone_pat}},
            {"parties.phone": {"$regex": phone_pat}},
            {"indemnitors.phone": {"$regex": phone_pat}},
            {"docuseal_submitters.phone": {"$regex": phone_pat}},
        ])
    if not or_clauses:
        return {
            "signing_link": "",
            "has_packet": False,
            "packet_id": "",
            "defendant_name": "",
            "status": "no_query",
            "message": "Enter a valid phone number to locate your packet.",
        }

    base_or = {"$or": or_clauses}
    # Prefer non-voided packets (find_one is robust under Motor + test mocks)
    doc = None
    try:
        doc = await packets.find_one(
            {
                "$and": [
                    base_or,
                    {"voided": {"$ne": True}},
                    {"status": {"$nin": ["voided", "cancelled", "canceled"]}},
                ]
            },
            sort=[("created_at", -1)],
        )
    except Exception:
        doc = None
    # A failed filter or a voided-only match yields no URL. Do not fall back
    # to the newest row: that row is the voided packet.
    if not doc or _packet_voided(doc):
        return {
            "signing_link": "",
            "has_packet": False,
            "packet_id": "",
            "defendant_name": "",
            "status": "not_found",
            "message": (
                "Scan your ID and confirm your details to open your paperwork."
                if _self_serve_flag()
                else (
                    "No e-sign packet is on file for this phone yet. "
                    "If your bond agent already sent paperwork, call (239) 332-2245."
                )
            ),
        }

    from dashboard.services.paperwork_signers import party_signers_from_packet, pick_party

    parties = party_signers_from_packet(doc)
    chosen = pick_party(parties, phone=phone)
    link = ""
    if not _signer_url_blocked(chosen):
        link = (chosen or {}).get("sign_url") or _extract_signing_link_from_packet(doc)
    defendant = str(doc.get("defendant_name") or doc.get("Defendant_Name") or "")
    packet_id = str(doc.get("packet_id") or doc.get("_id") or "")
    status = str(doc.get("status") or "pending")

    if link:
        return {
            "signing_link": link,
            "has_packet": True,
            "packet_id": packet_id,
            "defendant_name": defendant,
            "status": status or "pending_signature",
            "parties": parties,
            "role": (chosen or {}).get("role") or "",
            "message": "Packet ready — open your e-sign documents.",
        }

    return {
        "signing_link": "",
        "has_packet": True,
        "packet_id": packet_id,
        "defendant_name": defendant,
        "status": status,
        "parties": parties,
        "role": "",
        "message": (
            "We found your case file, but the e-sign link is not ready yet. "
            "Scan your ID to continue, or call (239) 332-2245."
            if _self_serve_flag()
            else (
                "We found your case file, but the e-sign link is not ready yet. "
                "Please call (239) 332-2245 and we will resend your signing link."
            )
        ),
    }


async def _resolve_signing_link(phone_str: str, booking: str = "", intake: str = "") -> str:
    """Back-compat: return only the signing URL string."""
    meta = await _resolve_packet_for_client(phone_str, booking=booking, intake=intake)
    return meta.get("signing_link") or ""


@pin_portal_router.post("/send-pin")
async def send_portal_pin(req: SendPinRequest):
    """
    Generate & dispatch a 6-digit OTP PIN via BlueBubbles only (iMessage/SMS).
    Queued sends (BB temporarily down) still count as success — never Twilio.
    """
    clean_phone = _digits_phone(req.phone)
    if not clean_phone or len(clean_phone) < 10:
        return JSONResponse(
            {"success": False, "error": "Invalid 10-digit phone number"},
            status_code=400,
        )

    otp_pin = f"{random.randint(100000, 999999)}"
    # Deterministic lab PIN for staff smoke (not a production client path)
    if clean_phone == _TEST_PHONE or req.phone.replace(" ", "") == _TEST_PHONE:
        otp_pin = _MASTER_PIN

    pins_col = get_collection("portal_pins")
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(minutes=15)).isoformat()

    from dashboard.services.paperwork_self_serve import consume_walk_in_proof

    pin_doc = {
        "phone": clean_phone,
        "pin": otp_pin,
        "booking_number": req.booking_number or "",
        "intake_id": req.intake_id or "",
        "role": _normalize_client_role(req.role),
        "created_at": now.isoformat(),
        "expires_at": expires_at,
        "verified": False,
        # Empty unless the server signed this launch. A raw channel is not stored.
        "intake_channel": consume_walk_in_proof(req.intake_proof or ""),
    }
    clean_landing = _sanitize_portal_attribution(req.attribution)
    if clean_landing:
        pin_doc["landing"] = clean_landing

    await pins_col.update_one(
        {"phone": clean_phone},
        {"$set": pin_doc},
        upsert=True,
    )

    logger.info("[PIN Portal] Generated PIN for phone ...%s", clean_phone[-4:])

    try:
        from dashboard.services.bb_client import (
            send_message_universal,
            normalize_bb_send_result,
            bb_send_accepted,
        )
        msg = (
            f"Your Shamrock Bail Bonds secure intake verification PIN is: {otp_pin}. "
            f"Valid for 15 minutes."
        )
        raw = await send_message_universal(clean_phone, msg)
        send_res = normalize_bb_send_result(raw)
        logger.info(
            "[PIN Portal] BB send channel=%s sent=%s queued=%s phone=...%s",
            send_res.get("channel"),
            send_res.get("sent"),
            send_res.get("queued"),
            clean_phone[-4:],
        )

        if not bb_send_accepted(send_res):
            return JSONResponse(
                {
                    "success": False,
                    "error": f"Messaging unavailable: {send_res.get('error', 'send failed')}",
                    "channel": send_res.get("channel", "failed"),
                },
                status_code=503,
            )

        # The OTP is echoed back only in explicit development (never when ENV
        # is unset, staging, test or production).
        from dashboard.auth.dev_mode import explicit_development

        debug_ok = explicit_development()
        return {
            "success": True,
            "phone": clean_phone,
            "channel": send_res.get("channel", "imessage"),
            "sent": bool(send_res.get("sent")),
            "queued": bool(send_res.get("queued")),
            "expires_in_minutes": 15,
            "debug_pin": otp_pin if debug_ok else None,
        }
    except Exception as exc:
        logger.error("[PIN Portal] Send PIN exception: %s", exc)
        return JSONResponse(
            {"success": False, "error": "Send error — BlueBubbles unreachable"},
            status_code=500,
        )


class InstantIndemnitorPacketRequest(BaseModel):
    indemnitor_name: str
    indemnitor_phone: str
    indemnitor_email: Optional[str] = None
    indemnitor_address: Optional[str] = None
    indemnitor_dl: Optional[str] = None
    surety_id: Optional[str] = None
    county: Optional[str] = None
    state: Optional[str] = None



@pin_portal_router.post("/instant-indemnitor-packet")
async def create_instant_indemnitor_packet(request: Request, req: InstantIndemnitorPacketRequest):
    """
    Retired fail-closed endpoint retained for old portal clients.

    A legal packet cannot be created from an ID scan alone.  New paperwork must
    originate from the staff Write Bond flow after the complete identity chain is
    validated (match, BondCase, surety, case number, and POA).  Keeping a stable
    409 response prevents cached clients from silently recreating the former
    unassigned-defendant workflow.
    """
    return JSONResponse(
        {
            "success": False,
            "error": "validated_bond_case_required",
            "message": (
                "Paperwork is not ready yet. A Shamrock bondsman must validate "
                "the match and bond case before creating your signing packet."
            ),
            "next_step": "request_pin_after_staff_creates_packet",
        },
        status_code=409,
    )



@pin_portal_router.post("/verify-pin")
async def verify_portal_pin(req: VerifyPinRequest):
    """
    Verify 6-digit OTP PIN and return session token + packet deep-link signing URL.
    """
    clean_phone = _digits_phone(req.phone)
    input_pin = (req.pin or "").strip()

    # Optional staff smoke bypass (env PORTAL_STAFF_MASTER_PIN only)
    if _MASTER_PIN and input_pin == _MASTER_PIN:
        import secrets as _secrets
        session_token = f"PORTAL-ADMIN-{_secrets.token_urlsafe(24)}"
        pins_col = get_collection("portal_pins")
        now = datetime.now(timezone.utc)
        await pins_col.update_one(
            {"phone": clean_phone},
            {"$set": {
                "phone": clean_phone,
                "pin": "ADMIN",
                "verified": True,
                "session_token": session_token,
                "verified_at": now.isoformat(),
                "expires_at": (now + timedelta(hours=4)).isoformat(),
            }},
            upsert=True,
        )
        meta = await _resolve_packet_for_client(clean_phone)
        return {
            "success": True,
            "verified": True,
            "phone": clean_phone,
            "session_token": session_token,
            "role": "indemnitor",
            "signing_link": meta.get("signing_link") or "",
            "has_packet": bool(meta.get("has_packet")),
            "packet_id": meta.get("packet_id") or "",
            "defendant_name": meta.get("defendant_name") or "",
            "packet_status": meta.get("status") or "",
            "message": meta.get("message") or "",
        }

    pins_col = get_collection("portal_pins")
    pin_doc = await pins_col.find_one({"phone": clean_phone, "pin": input_pin})

    if not pin_doc:
        return JSONResponse(
            {"success": False, "error": "Invalid PIN or phone number"},
            status_code=401,
        )

    expires_at_str = pin_doc.get("expires_at")
    if expires_at_str:
        try:
            expires_at = datetime.fromisoformat(expires_at_str)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expires_at:
                return JSONResponse(
                    {"success": False, "error": "PIN has expired"},
                    status_code=401,
                )
        except ValueError:
            pass

    import secrets as _secrets

    session_token = f"PORTAL-{_secrets.token_urlsafe(24)}"
    pin_id = pin_doc.get("_id")
    meta = await _resolve_packet_for_client(
        clean_phone,
        booking=pin_doc.get("booking_number", "") or "",
        intake=pin_doc.get("intake_id", "") or "",
    )
    session_role = (
        meta.get("role")
        or pin_doc.get("role")
        or ""
    ).strip()
    session_set = {
        "verified": True,
        "session_token": session_token,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "role": session_role,
        "packet_id": meta.get("packet_id") or "",
    }
    if pin_id is not None:
        await pins_col.update_one({"_id": pin_id}, {"$set": session_set})
    else:
        await pins_col.update_one(
            {"phone": clean_phone, "pin": input_pin},
            {"$set": session_set},
        )

    return {
        "success": True,
        "verified": True,
        "phone": clean_phone,
        "booking_number": pin_doc.get("booking_number"),
        "intake_id": pin_doc.get("intake_id"),
        "session_token": session_token,
        "signing_link": meta.get("signing_link") or "",
        "has_packet": bool(meta.get("has_packet")),
        "packet_id": meta.get("packet_id") or "",
        "defendant_name": meta.get("defendant_name") or "",
        "packet_status": meta.get("status") or "",
        "parties": meta.get("parties") or [],
        "role": meta.get("role") or "",
        "message": meta.get("message") or "",
    }


class HandoffConsumeRequest(BaseModel):
    """Query hints from the portal. The signed token is authoritative."""

    ht: str = ""
    role: Optional[str] = None
    case: Optional[str] = None
    case_id: Optional[str] = None
    mode: Optional[str] = None


@pin_portal_router.post("/handoff/consume")
async def consume_paperwork_handoff(req: HandoffConsumeRequest):
    """Exchange ``?ht=`` for a portal session, or send the client back to the PIN.

    Failure is always the same body: no session, no signing URL, no case data.
    """
    from dashboard.services.paperwork_handoff import consume_handoff

    return await consume_handoff(
        token=req.ht,
        hint_role=req.role or "",
        hint_case=(req.case or req.case_id or ""),
        hint_mode=req.mode or "",
    )


# Client-writable DocuSeal keys only. Bond/POA/premium/charge fields stay staff-owned.
_CLIENT_FIELD_ALLOWLIST = frozenset({
    "indemnitor_name", "IndemnitorName", "IndName", "FullName",
    "indemnitor_first_name", "indemnitor_middle_name",
    "indemnitor_address", "indemnitor_city", "indemnitor_state", "indemnitor_zip",
    "indemnitor_city_state_zip", "indemnitor_phone", "indemnitor_phone2",
    "indemnitor_email", "indemnitor_dl", "indemnitor_dob",
    "indemnitor_ssn", "indemnitor_employer", "indemnitor_employer_phone",
    "indemnitor_employer_address", "indemnitor_relationship", "indemnitor_work_phone",
    "indemnitor_vehicle_make", "indemnitor_vehicle_model", "indemnitor_vehicle_year",
    "indemnitor_vehicle_color", "indemnitor_mortgage_co", "indemnitor_mortgage_amount",
    "indemnitor_spouse_name", "indemnitor_spouse_dl", "indemnitor_spouse_ssn",
    "indemnitor_spouse_employer", "indemnitor_spouse_employer_address",
    "indemnitor_spouse_phone", "indemnitor_spouse_work_phone",
    "reference_1_name", "reference_1_relation", "reference_1_phone", "reference_1_address",
    "reference_2_name", "reference_2_relation", "reference_2_phone", "reference_2_address",
    "defendant_name", "DefName", "DefFirstName", "DefLastName",
    "defendant_address", "defendant_city", "defendant_state",
    "defendant_zip", "defendant_phone", "defendant_email", "defendant_dl",
    "defendant_dl_state", "defendant_dob", "defendant_ssn",
    "defendant_employer", "defendant_employer_phone", "defendant_employer_address",
    "defendant_employer_how_long", "defendant_height", "defendant_weight",
    "defendant_hair", "defendant_eyes", "defendant_race", "defendant_alias",
    "defendant_address_how_long", "defendant_former_address",
    "defendant_former_address_how_long", "defendant_boss",
    "defendant_previous_employment", "defendant_previous_employment_how_long",
    "defendant_tattoos", "defendant_spouse_name", "defendant_spouse_phone",
    "defendant_spouse_address", "defendant_spouse_employer",
    "def_parent_name", "def_parent_phone", "def_parent_address",
    "def_best_friend_name", "def_best_friend_phone", "def_best_friend_address",
    "def_attorney_name", "def_attorney_phone", "def_attorney_address",
    "def_vehicle_year", "def_vehicle_make", "def_vehicle_model", "def_vehicle_color",
    "def_vehicle_plate", "def_facebook", "def_instagram",
    "children_names_ages_1", "children_names_ages_2",
    "children_school_1", "children_school_2",
    # Co-indemnitor (kiosk scan). Kept separate so a co-signer's ID never
    # overwrites the primary indemnitor (bug fixed 2026-09-27).
    "coindemnitor_name", "coindemnitor_first_name", "coindemnitor_last_name",
    "coindemnitor_address", "coindemnitor_city", "coindemnitor_state", "coindemnitor_zip",
    "coindemnitor_city_state_zip", "coindemnitor_dob", "coindemnitor_dl",
    "coindemnitor_dl_state", "coindemnitor_sex", "coindemnitor_dl_expiration",
    "coindemnitor_phone", "coindemnitor_email", "coindemnitor_relationship",
    "coindemnitor_employer", "coindemnitor_employer_phone", "Ind2Name",
    "indemnitor_dl_state", "indemnitor_sex", "indemnitor_dl_expiration",
    "indemnitor_first_name", "indemnitor_last_name",
    "defendant_sex", "defendant_dl_expiration", "defendant_license_number",
    "defendant_license_state",
    "IndDOB", "IndDL", "IndAddress", "IndCity", "IndState", "IndZip", "IndCityStateZip",
    "DefDOB", "DefDL", "DefDLState", "DefSex", "DefAddress", "DefCity", "DefState", "DefZip",
})


class RemainingFieldsRequest(BaseModel):
    session_token: str
    fields: Dict[str, Any] = {}
    role: Optional[str] = None
    address_confirmed: Optional[bool] = None
    staff_review_acknowledged: Optional[bool] = None
    scan_id: Optional[str] = None
    email: Optional[str] = None


def _normalize_client_role(raw: Optional[str]) -> str:
    """Normalize only the client roles accepted by the intake launchpad."""
    value = str(raw or "").strip().lower().replace("-", "").replace("_", "")
    if value in {"defendant", "def", "inmate"}:
        return "defendant"
    if value in {"coindemnitor", "co"}:
        return "coindemnitor"
    if value in {"indemnitor", "ind", "cosigner"}:
        return "indemnitor"
    return ""


def _sanitize_client_fields(raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    clean: Dict[str, str] = {}
    if not isinstance(raw, dict):
        return clean
    for key, value in raw.items():
        if key not in _CLIENT_FIELD_ALLOWLIST:
            continue
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if len(text) > 240:
            text = text[:240]
        clean[key] = text
    return clean


def _fields_for_signer(role: str, raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Keep this signer's keys. Another role's identity never comes along."""
    from dashboard.services.paperwork_self_serve import restrict_to_role

    role = _normalize_client_role(role)
    if not role:
        return {}
    source = raw if isinstance(raw, dict) else {}
    scoped = restrict_to_role(source, role)
    clean = _sanitize_client_fields(source)
    if role == "defendant":
        for key, value in clean.items():
            if key.startswith("def_"):
                scoped[key] = value
        return scoped
    if role == "indemnitor":
        for key, value in clean.items():
            if key == "Ind2Name" or key.startswith(("defendant_", "coindemnitor_", "def_", "Def")):
                continue
            scoped[key] = value
    return scoped


def _submitter_values_for_role(role: str, fields: Dict[str, str]) -> Dict[str, str]:
    """Co-indemnitor DocuSeal copies use indemnitor_* names on that submitter only."""
    values = dict(fields)
    if role == "coindemnitor":
        for key, value in fields.items():
            if key.startswith("coindemnitor_"):
                values["indemnitor_" + key[len("coindemnitor_"):]] = value
    return values


def _packet_field_update(packet: Optional[Dict[str, Any]], role: str, fields: Dict[str, str]) -> Dict[str, Any]:
    """Merge this role onto the packet without replacing another signer's keys."""
    existing = (packet or {}).get("client_fields") if isinstance((packet or {}).get("client_fields"), dict) else {}
    now = datetime.now(timezone.utc).isoformat()
    update: Dict[str, Any] = {
        "client_fields": {**existing, **fields},
        "client_fields_updated_at": now,
    }
    if role == "coindemnitor":
        current = (packet or {}).get("coindemnitor_fields") if isinstance((packet or {}).get("coindemnitor_fields"), dict) else {}
        update["coindemnitor_fields"] = {**current, **fields}
        update["coindemnitor_fields_updated_at"] = now
    return update


def client_fields_from_id_ocr(
    extracted: Optional[Dict[str, Any]],
    role: str,
    confirmed_name: str = "",
) -> Dict[str, str]:
    """Map a DL scan onto role-scoped client keys. Never mixes indemnitor ID onto defendant."""
    from dashboard.services.id_ocr_service import (
        last_name_token,
        normalize_person_name,
        resolve_legal_name,
    )

    extracted = extracted if isinstance(extracted, dict) else {}
    full_name = normalize_person_name(
        extracted.get("full_name")
        or " ".join(p for p in (extracted.get("first_name"), extracted.get("last_name")) if p)
        or ""
    )
    first_name = normalize_person_name(extracted.get("first_name") or "")
    last_name = normalize_person_name(extracted.get("last_name") or "")
    resolved = resolve_legal_name(full_name, confirmed_name)
    if resolved.get("name"):
        full_name = str(resolved["name"])
        if resolved.get("source") == "confirmed_confusable":
            last_name = last_name_token(full_name) or last_name
    address = str(extracted.get("address") or "").strip()
    city = str(extracted.get("city") or "").strip()
    state = str(extracted.get("state") or extracted.get("dl_state") or "").strip()
    zip_code = str(extracted.get("zip") or "").strip()
    dob = str(extracted.get("dob") or "").strip()
    dl_number = str(extracted.get("dl_number") or extracted.get("dl") or "").strip()
    dl_state = str(
        extracted.get("dl_state") or extracted.get("issuing_state") or extracted.get("state") or ""
    ).strip()
    expiration = str(extracted.get("expiration_date") or extracted.get("dl_expiration") or "").strip()
    sex = str(extracted.get("sex") or "").strip()[:1]
    if role == "defendant":
        raw = {
            "defendant_name": full_name,
            "DefName": full_name,
            "DefFirstName": first_name,
            "DefLastName": last_name,
            "defendant_address": address,
            "defendant_city": city,
            "defendant_state": state,
            "defendant_zip": zip_code,
            "defendant_dob": dob,
            "defendant_dl": dl_number,
            "defendant_dl_state": dl_state,
            "defendant_dl_expiration": expiration,
            "defendant_sex": sex,
        }
    elif role == "coindemnitor":
        raw = {
            "coindemnitor_name": full_name,
            "Ind2Name": full_name,
            "coindemnitor_first_name": first_name,
            "coindemnitor_last_name": last_name,
            "coindemnitor_address": address,
            "coindemnitor_city": city,
            "coindemnitor_state": state,
            "coindemnitor_zip": zip_code,
            "coindemnitor_dob": dob,
            "coindemnitor_dl": dl_number,
            "coindemnitor_dl_state": dl_state,
            "coindemnitor_dl_expiration": expiration,
            "coindemnitor_sex": sex,
        }
        if city or state or zip_code:
            raw["coindemnitor_city_state_zip"] = ", ".join(p for p in (city, f"{state} {zip_code}".strip()) if p)
    else:
        raw = {
            "indemnitor_name": full_name,
            "IndemnitorName": full_name,
            "IndName": full_name,
            "FullName": full_name,
            "indemnitor_address": address,
            "indemnitor_city": city,
            "indemnitor_state": state,
            "indemnitor_zip": zip_code,
            "indemnitor_dob": dob,
            "indemnitor_dl": dl_number,
            "indemnitor_dl_state": dl_state,
            "indemnitor_dl_expiration": expiration,
            "indemnitor_sex": sex,
        }
        if city or state or zip_code:
            raw["indemnitor_city_state_zip"] = ", ".join(p for p in (city, f"{state} {zip_code}".strip()) if p)
    return _sanitize_client_fields(raw)


async def _push_client_fields_to_issued_packet(
    *,
    session: Dict[str, Any],
    fields: Dict[str, str],
) -> bool:
    """PATCH the matching DocuSeal submitter. No-op if no packet exists.

    A phone match never selects a different role. Fields are stored either way.
    """
    meta = await _resolve_packet_for_client(
        session.get("phone") or "",
        booking=session.get("booking_number") or "",
        intake=session.get("intake_id") or session.get("client_intake_id") or "",
    )
    role = _normalize_client_role(session.get("role")) or _normalize_client_role(meta.get("role"))
    fields = _fields_for_signer(role, fields)
    packet_id = meta.get("packet_id") or ""
    if not packet_id or not role or not fields:
        return False
    from dashboard.services.paperwork_signers import normalize_role
    packets = get_collection("paperwork_packets")
    packet = await packets.find_one({"packet_id": packet_id})
    submitters = list((packet or {}).get("docuseal_submitters") or [])
    want_role = normalize_role(role)
    target = None
    for item in submitters:
        if normalize_role((item or {}).get("role")) == want_role:
            target = item
            break
    update = _packet_field_update(packet, role, fields)
    update["id_ocr_pushed_at"] = datetime.now(timezone.utc).isoformat()
    await packets.update_one({"packet_id": packet_id}, {"$set": update})
    submitter_id = (target or {}).get("id")
    if not submitter_id:
        return False
    from dashboard.services.docuseal_service import DocuSealService
    from dashboard.services.docuseal_signing_ux import submission_fields_from_values
    values = _submitter_values_for_role(role, fields)
    await DocuSealService().update_submitter(
        submitter_id,
        values=values,
        fields=submission_fields_from_values(values, force_editable=True),
    )
    return True


def _city_state_zip(fields: Dict[str, str]) -> str:
    if fields.get("indemnitor_city_state_zip"):
        return fields["indemnitor_city_state_zip"]
    parts = [
        fields.get("indemnitor_city") or "",
        fields.get("indemnitor_state") or "",
        fields.get("indemnitor_zip") or "",
    ]
    city = parts[0]
    rest = " ".join(p for p in parts[1:] if p).strip()
    if city and rest:
        return f"{city}, {rest}"
    return city or rest


def _split_name(full_name: str) -> tuple[str, str]:
    parts = [part for part in str(full_name or "").split() if part]
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


def _pick(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


async def _upsert_deferred_client_intake(
    *,
    session: Dict[str, Any],
    role: str,
    fields: Dict[str, str],
    staff_review_acknowledged: bool,
) -> str:
    """Store one client-owned intake record without creating a case or packet.

    Each indemnitor gets an independent queue record.  Staff may attach any
    number of those records to a later bond; no defendant, amount, POA, or
    DocuSeal packet is implied by this intake.
    """
    now = datetime.now(timezone.utc)
    role = _normalize_client_role(role) or "indemnitor"
    intake_id = str(session.get("client_intake_id") or f"WX-{uuid.uuid4().hex[:10].upper()}")
    phone = _digits_phone(str(session.get("phone") or ""))
    extracted = session.get("id_extracted") if isinstance(session.get("id_extracted"), dict) else {}

    defendant = {
        "name": "",
        "firstName": "",
        "lastName": "",
        "dob": "",
        "facility": "",
        "county": "",
        "bookingNumber": "",
        "charges": "",
        "bondAmount": "",
        "street": "",
        "city": "",
        "state": "",
        "zip": "",
        "charge_details": [],
    }
    indemnitor = {
        "firstName": "",
        "middleName": "",
        "lastName": "",
        "relationship": "",
        "dob": "",
        "ssn": "",
        "dl": "",
        "dlState": "",
        "phone": "",
        "email": "",
        "address": "",
        "city": "",
        "state": "",
        "zip": "",
        "employer": "",
        "employerPhone": "",
        "employerCity": "",
        "employerState": "",
        "supervisor": "",
        "supervisorPhone": "",
        "ref1Name": "",
        "ref1Relation": "",
        "ref1Phone": "",
        "ref1Address": "",
        "ref2Name": "",
        "ref2Relation": "",
        "ref2Phone": "",
        "ref2Address": "",
    }

    session_booking = str(session.get("booking_number") or fields.get("booking_number") or "").strip()
    session_county = str(
        session.get("county")
        or fields.get("defendant_county")
        or fields.get("county")
        or ""
    ).strip()
    session_def_name = str(
        session.get("defendant_name")
        or fields.get("defendant_name")
        or fields.get("DefName")
        or ""
    ).strip()

    if role == "defendant":
        full_name = _pick(fields.get("defendant_name"), fields.get("DefName"), extracted.get("full_name"))
        first_name, last_name = _split_name(full_name)
        defendant.update({
            "name": full_name,
            "firstName": _pick(fields.get("DefFirstName"), first_name),
            "lastName": _pick(fields.get("DefLastName"), last_name),
            "dob": _pick(fields.get("defendant_dob"), extracted.get("dob")),
            "street": _pick(fields.get("defendant_address"), extracted.get("address")),
            "city": _pick(fields.get("defendant_city"), extracted.get("city")),
            "state": _pick(fields.get("defendant_state"), extracted.get("state")),
            "zip": _pick(fields.get("defendant_zip"), extracted.get("zip")),
            "dl": _pick(fields.get("defendant_dl"), extracted.get("dl_number")),
            "dlState": _pick(fields.get("defendant_dl_state"), extracted.get("dl_state")),
            "phone": _pick(fields.get("defendant_phone"), phone),
            "email": _pick(fields.get("defendant_email")),
            "employer": _pick(fields.get("defendant_employer")),
            "employerPhone": _pick(fields.get("defendant_employer_phone")),
            "bookingNumber": session_booking,
            "county": session_county,
        })
    elif role == "coindemnitor":
        full_name = _pick(fields.get("coindemnitor_name"), fields.get("Ind2Name"), extracted.get("full_name"))
        first_name, last_name = _split_name(full_name)
        indemnitor.update({
            "firstName": first_name,
            "lastName": last_name,
            "relationship": _pick(fields.get("coindemnitor_relationship")),
            "dob": _pick(fields.get("coindemnitor_dob"), extracted.get("dob")),
            "dl": _pick(fields.get("coindemnitor_dl"), extracted.get("dl_number")),
            "dlState": _pick(fields.get("coindemnitor_dl_state"), extracted.get("dl_state")),
            "phone": _pick(fields.get("coindemnitor_phone"), phone),
            "email": _pick(fields.get("coindemnitor_email")),
            "address": _pick(fields.get("coindemnitor_address"), extracted.get("address")),
            "city": _pick(fields.get("coindemnitor_city"), extracted.get("city")),
            "state": _pick(fields.get("coindemnitor_state"), extracted.get("state")),
            "zip": _pick(fields.get("coindemnitor_zip"), extracted.get("zip")),
            "employer": _pick(fields.get("coindemnitor_employer")),
            "employerPhone": _pick(fields.get("coindemnitor_employer_phone")),
            "role": "coindemnitor",
        })
    else:
        full_name = _pick(
            fields.get("indemnitor_name"),
            fields.get("IndemnitorName"),
            fields.get("IndName"),
            fields.get("FullName"),
            extracted.get("full_name"),
        )
        first_name, last_name = _split_name(full_name)
        indemnitor.update({
            "firstName": first_name,
            "lastName": last_name,
            "relationship": _pick(fields.get("indemnitor_relationship")),
            "dob": _pick(fields.get("indemnitor_dob"), extracted.get("dob")),
            "dl": _pick(fields.get("indemnitor_dl"), extracted.get("dl_number")),
            "dlState": _pick(fields.get("indemnitor_dl_state"), extracted.get("dl_state")),
            "phone": _pick(fields.get("indemnitor_phone"), phone),
            "email": _pick(fields.get("indemnitor_email")),
            "address": _pick(fields.get("indemnitor_address"), extracted.get("address")),
            "city": _pick(fields.get("indemnitor_city"), extracted.get("city")),
            "state": _pick(fields.get("indemnitor_state"), extracted.get("state")),
            "zip": _pick(fields.get("indemnitor_zip"), extracted.get("zip")),
            "employer": _pick(fields.get("indemnitor_employer")),
            "employerPhone": _pick(fields.get("indemnitor_employer_phone"), fields.get("indemnitor_work_phone")),
            "ref1Name": _pick(fields.get("reference_1_name")),
            "ref1Phone": _pick(fields.get("reference_1_phone")),
            "role": "primary",
        })
    if role != "defendant":
        if session_def_name:
            def_first, def_last = _split_name(session_def_name)
            defendant.update({
                "name": session_def_name,
                "firstName": def_first,
                "lastName": def_last,
                "bookingNumber": session_booking,
                "county": session_county,
            })
        elif session_booking or session_county:
            defendant["bookingNumber"] = session_booking
            defendant["county"] = session_county

    doc = {
        "intake_id": intake_id,
        "source": "wix_portal",
        "source_label": "Wix Portal",
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "indemnitor": indemnitor,
        "indemnitor_name": " ".join(part for part in [indemnitor.get("firstName"), indemnitor.get("lastName")] if part),
        "indemnitor_email": indemnitor.get("email") or "",
        "indemnitor_phone": indemnitor.get("phone") or "",
        "defendant": defendant,
        "defendant_name": defendant.get("name") or "",
        "defendant_booking_number": defendant.get("bookingNumber") or "",
        "defendant_county": defendant.get("county") or "",
        "defendant_facility": "",
        "consent_given": bool(staff_review_acknowledged),
        "consent_timestamp": now.isoformat(),
        "role": role,
        "id_scanned_at": session.get("id_scanned_at") or now.isoformat(),
        "selfie_captured": bool(session.get("selfie_captured_at")),
        "gas_sync_status": "pending",
        "gas_sync_timestamp": None,
        "matched_booking_number": None,
        "matched_county": None,
        "matched_defendant_id": None,
        "match_confidence": 0,
        "match_strategy": "pending_auto",
        "match_timestamp": None,
        # Surety is a staff decision at Write Bond — never default a client intake to OSI.
        "surety_id": None,
        "paperwork_packet_id": None,
        "paperwork_status": "intake_complete",
        "landing": session.get("landing") if isinstance(session.get("landing"), dict) and session.get("landing") else None,
        "_raw": {
            "source": "wix_portal",
            "role": role,
            "client_fields": fields,
            "id_extracted": extracted,
        },
    }
    collection = get_collection("intake_queue")
    await collection.update_one({"intake_id": intake_id}, {"$set": doc}, upsert=True)
    await get_collection("portal_pins").update_one(
        {"session_token": session.get("session_token")},
        {"$set": {"client_intake_id": intake_id, "role": role}},
    )
    logger.info("[PIN Portal] Deferred %s intake saved: %s", role, intake_id)
    match_result = None
    try:
        from dashboard.extensions import get_db
        from dashboard.services.matching_engine import MatchingEngine
        match_result = await MatchingEngine(get_db()).match_intake(doc)
    except Exception:
        logger.debug("[PIN Portal] auto-match skipped for %s", intake_id, exc_info=True)
    try:
        from dashboard.routers.events import publish_event
        await publish_event("new_intake", {
            "intake_id": intake_id,
            "defendant_name": doc.get("defendant_name", ""),
            "county": doc.get("defendant_county", ""),
            "booking_number": doc.get("defendant_booking_number", ""),
            "source": "pin_portal",
        })
    except Exception:
        pass
    try:
        from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save
        fanout_base = {**doc, "source_detail": "pin_portal_deferred"}
        fanout_doc = await intake_for_fanout(collection, intake_id, fanout_base, match_result)
        schedule_after_save(fanout_doc)
    except Exception:
        logger.debug("[PIN Portal] intake fan-out skipped for %s", intake_id, exc_info=True)
    return intake_id


async def _load_verified_session(session_token: str) -> Optional[Dict[str, Any]]:
    token = (session_token or "").strip()
    if not token:
        return None
    pins_col = get_collection("portal_pins")
    doc = await pins_col.find_one({"session_token": token, "verified": True})
    if not doc:
        return None
    expires_at_str = doc.get("expires_at")
    if expires_at_str:
        try:
            expires_at = datetime.fromisoformat(str(expires_at_str))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expires_at:
                return None
        except ValueError:
            pass
    return doc


def _session_payload(session: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    extracted = session.get("id_extracted") if isinstance(session.get("id_extracted"), dict) else {}
    return {
        "success": True,
        "verified": True,
        "phone": session.get("phone") or "",
        "session_token": session.get("session_token") or "",
        "role": meta.get("role") or session.get("role") or "indemnitor",
        "has_packet": bool(meta.get("has_packet")),
        "packet_id": meta.get("packet_id") or "",
        "defendant_name": meta.get("defendant_name") or "",
        "packet_status": meta.get("status") or "",
        "signing_link": meta.get("signing_link") or "",
        "message": meta.get("message") or "",
        "id_scanned": bool(extracted),
        "address_confirmed": bool(session.get("address_confirmed")),
        "fields_saved": bool(session.get("fields_saved")),
        "selfie_captured": bool(session.get("selfie_captured_at")),
        "extracted": {
            "full_name": extracted.get("full_name") or "",
            "address": extracted.get("address") or "",
            "city": extracted.get("city") or "",
            "state": extracted.get("state") or "",
            "zip": extracted.get("zip") or "",
            "dob": extracted.get("dob") or "",
            "dl_number": extracted.get("dl_number") or "",
        } if extracted else {},
    }


@pin_portal_router.api_route("/session", methods=["GET", "POST"])
async def portal_session(request: Request):
    token = (request.query_params.get("token") or request.query_params.get("session_token") or "").strip()
    if not token and request.method == "POST":
        try:
            body = await request.json()
            token = str((body or {}).get("session_token") or (body or {}).get("token") or "").strip()
        except Exception:
            token = ""
    session = await _load_verified_session(token)
    if not session:
        return JSONResponse({"success": False, "error": "Session expired. Request a new PIN."}, status_code=401)
    meta = await _resolve_packet_for_client(
        session.get("phone") or "",
        booking=session.get("booking_number") or "",
        intake=session.get("intake_id") or session.get("client_intake_id") or "",
    )
    return _session_payload(session, meta)


# ── Kiosk (in-office tablet) ID scan: scan → CONFIRM → apply ────────────────
# 2026-09-27 owner decisions: a defendant in the office may scan their own ID;
# the lobby tablet is staff-overseen. Scan never writes anything; the person
# confirms name/address, then phone, then email; /kiosk-id-confirm applies it
# to THAT role only (co-indemnitor never overwrites the primary indemnitor).

_KIOSK_SCAN_TTL_SECONDS = 15 * 60
_KIOSK_ROLES = ("defendant", "indemnitor", "coindemnitor")


def _kiosk_serializer():
    from itsdangerous import URLSafeTimedSerializer
    from dashboard.auth.pin_middleware import _get_serializer

    base = _get_serializer()
    return URLSafeTimedSerializer(base.secret_key, salt="kiosk-id-scan-v1")


def _kiosk_role_prefix(role: str) -> str:
    return {"defendant": "defendant_", "coindemnitor": "coindemnitor_"}.get(role, "indemnitor_")


def _kiosk_confirm_fields(role: str, scanned: Dict[str, str], edits: Dict[str, Any]) -> Dict[str, str]:
    """Merge the person's confirmed edits onto the scan, restricted to THEIR role's keys."""
    prefix = _kiosk_role_prefix(role)
    clean_edits = {
        k: v for k, v in _sanitize_client_fields(edits or {}).items()
        if k.startswith(prefix) or (role == "coindemnitor" and k == "Ind2Name")
        or (role == "indemnitor" and k in ("IndemnitorName", "IndName", "FullName"))
        or (role == "defendant" and k in ("DefName", "DefFirstName", "DefLastName"))
    }
    merged = {**scanned, **clean_edits}
    name_key = {"defendant": "defendant_name", "coindemnitor": "coindemnitor_name"}.get(role, "indemnitor_name")
    if clean_edits.get(name_key):
        nm = clean_edits[name_key]
        for alias in {"defendant": ("DefName",), "coindemnitor": ("Ind2Name",),
                      "indemnitor": ("IndemnitorName", "IndName", "FullName")}[role]:
            merged[alias] = nm
    csz = ", ".join(p for p in (merged.get(prefix + "city", ""),
                                f"{merged.get(prefix + 'state', '')} {merged.get(prefix + 'zip', '')}".strip()) if p)
    if csz and role != "defendant":
        merged[prefix + "city_state_zip"] = csz
    return merged


async def _read_kiosk_upload(request: Request) -> tuple[str, str, bytes, str]:
    import base64

    content_type = request.headers.get("content-type", "")
    packet_id, role_raw, image_bytes, filename = "", "", b"", "id_photo.jpg"
    if "multipart/form-data" in content_type:
        form = await request.form()
        packet_id = str(form.get("packet_id") or "").strip()
        role_raw = str(form.get("role") or "")
        file_obj = form.get("file") or form.get("image") or form.get("id_photo")
        if file_obj and hasattr(file_obj, "read"):
            filename = getattr(file_obj, "filename", "") or filename
            image_bytes = await file_obj.read()
    else:
        try:
            body = (await request.json()) or {}
        except Exception:
            body = {}
        packet_id = str(body.get("packet_id") or "").strip()
        role_raw = str(body.get("role") or "")
        raw_b64 = body.get("image_b64") or body.get("image") or ""
        if raw_b64:
            if "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                image_bytes = base64.b64decode(raw_b64)
            except Exception:
                image_bytes = b""
    return packet_id, role_raw, image_bytes, filename


async def _load_active_packet(packet_id: str) -> Optional[dict]:
    packet = await get_collection("paperwork_packets").find_one({"packet_id": packet_id})
    if not packet or packet.get("voided") or packet.get("status") in ("voided", "cancelled", "canceled"):
        return None
    return packet


@pin_portal_router.post("/kiosk-id-ocr")
async def kiosk_id_ocr(request: Request):
    """Kiosk step 1: read the ID and return role-scoped fields + a signed
    ``scan_token``. Writes NOTHING — the person confirms first
    (POST /api/portal/kiosk-id-confirm)."""
    packet_id, role_raw, image_bytes, filename = await _read_kiosk_upload(request)
    role = _normalize_client_role(role_raw or "indemnitor") or "indemnitor"
    if not packet_id:
        return JSONResponse({"success": False, "error": "Missing packet_id"}, status_code=400)
    if not image_bytes:
        return JSONResponse({"success": False, "error": "No ID image data provided"}, status_code=400)
    if not await _load_active_packet(packet_id):
        return JSONResponse({"success": False, "error": "Packet not found or no longer active."}, status_code=404)

    from dashboard.services.id_scanner_service import IDScannerService

    result = await IDScannerService.scan_id_image(image_bytes, filename=filename)
    extracted = result.get("extracted") if isinstance(result.get("extracted"), dict) else {}
    if not result.get("success") or not extracted:
        return JSONResponse({
            "success": False,
            "error": result.get("error") or "Could not read ID photo. Try a clearer photo.",
        }, status_code=422)

    fields = client_fields_from_id_ocr(extracted, role)
    from dashboard.auth.pin_middleware import SessionSecretMissing

    try:
        token = _kiosk_serializer().dumps({"p": packet_id, "r": role, "f": fields})
    except SessionSecretMissing:
        return JSONResponse({"success": False, "error": "Session signing not configured"}, status_code=503)
    return JSONResponse({
        "success": True,
        "confirm_required": True,
        "role": role,
        "fields": fields,
        "extracted": extracted,
        "scan_token": token,
        "portrait_jpeg_b64": result.get("portrait_jpeg_b64") or "",
    })


class KioskConfirmRequest(BaseModel):
    scan_token: str
    fields: Dict[str, Any] = {}


@pin_portal_router.post("/kiosk-id-confirm")
async def kiosk_id_confirm(req: KioskConfirmRequest):
    """Kiosk step 2: apply the person's CONFIRMED fields to their own role.

    * defendant    → defendant submitter + packet client_fields (booking name wins;
                     a different scanned name is kept for staff review)
    * indemnitor   → indemnitor submitter + primary indemnitor CRM record
    * coindemnitor → co-indemnitor submitter ONLY + packet coindemnitor fields.
                     Never the primary indemnitor's submitter, CRM record or fields.
    """
    from itsdangerous import BadSignature, SignatureExpired
    from dashboard.auth.pin_middleware import SessionSecretMissing

    try:
        data = _kiosk_serializer().loads(req.scan_token, max_age=_KIOSK_SCAN_TTL_SECONDS)
    except SessionSecretMissing:
        return JSONResponse({"success": False, "error": "Session signing not configured"}, status_code=503)
    except SignatureExpired:
        return JSONResponse({"success": False, "error": "Scan expired. Please scan again."}, status_code=410)
    except BadSignature:
        return JSONResponse({"success": False, "error": "Invalid scan. Please scan again."}, status_code=400)
    packet_id = str(data.get("p") or "")
    role = str(data.get("r") or "")
    if role not in _KIOSK_ROLES:
        return JSONResponse({"success": False, "error": "Invalid role."}, status_code=400)
    packet = await _load_active_packet(packet_id)
    if not packet:
        return JSONResponse({"success": False, "error": "Packet not found or no longer active."}, status_code=404)

    fields = _kiosk_confirm_fields(role, data.get("f") or {}, req.fields or {})
    now_iso = datetime.now(timezone.utc).isoformat()
    set_doc: Dict[str, Any] = {
        "kiosk_ready": True,
        "in_person": True,
        "id_ocr_pushed_at": now_iso,
        "client_fields_updated_at": now_iso,
    }
    existing_fields = packet.get("client_fields") if isinstance(packet.get("client_fields"), dict) else {}

    if role == "defendant":
        booking_name = str(packet.get("defendant_name") or packet.get("Defendant_Name") or "").strip()
        scanned_name = fields.get("defendant_name", "")
        if booking_name:
            for k in ("defendant_name", "DefName", "DefFirstName", "DefLastName"):
                fields.pop(k, None)
            if scanned_name and scanned_name.lower() != booking_name.lower():
                set_doc["defendant_name_scanned"] = scanned_name
        set_doc["client_fields"] = {**existing_fields, **fields}
        set_doc["defendant_kiosk_confirmed_at"] = now_iso
    elif role == "coindemnitor":
        set_doc["client_fields"] = {**existing_fields, **fields}
        set_doc["coindemnitor_fields"] = fields
        set_doc["coindemnitor_kiosk_confirmed_at"] = now_iso
    else:
        set_doc["client_fields"] = {**existing_fields, **fields}
        set_doc["pending_staff_indemnitor"] = False

    # DocuSeal: the submitter for THIS role only — no fallback to another role.
    from dashboard.services.paperwork_signers import normalize_role
    from dashboard.services.docuseal_service import DocuSealService
    from dashboard.services.docuseal_signing_ux import submission_fields_from_values, IDENTITY_READONLY_FIELD_NAMES

    target = next(
        (item for item in (packet.get("docuseal_submitters") or [])
         if normalize_role((item or {}).get("role")) == normalize_role(role)),
        None,
    )
    pushed = False
    push_note = ""
    if target and target.get("id"):
        values = dict(fields)
        if role == "coindemnitor":
            # The co-indemnitor's own signer section uses the indemnitor_* names
            # on its copy; values are per-submitter, so this never touches the
            # primary indemnitor's submitter.
            for k, v in fields.items():
                if k.startswith("coindemnitor_"):
                    values["indemnitor_" + k[len("coindemnitor_"):]] = v
        name_key = {"defendant": "defendant_name", "coindemnitor": "coindemnitor_name"}.get(role, "indemnitor_name")
        try:
            await DocuSealService().update_submitter(
                target["id"],
                name=fields.get(name_key) or None,
                values=values,
                fields=submission_fields_from_values(values, extra_readonly=IDENTITY_READONLY_FIELD_NAMES),
                send_email=False,
                metadata={"kiosk_id_scan": True, "packet_id": packet_id, "party_role": role},
            )
            pushed = True
        except Exception:
            logger.warning("[Kiosk] DocuSeal %s update failed for %s", role, packet_id, exc_info=True)
            push_note = "DocuSeal update failed; staff can re-send."
    else:
        push_note = f"No {role} signer on this packet yet — staff must add one."

    if role == "indemnitor" and packet.get("indemnitor_id"):
        ind_id = packet.get("indemnitor_id")
        try:
            await get_collection("indemnitors").update_one(
                {"$or": [{"indemnitor_id": ind_id}, {"Indemnitor_ID": ind_id}]},
                {"$set": {
                    "name": fields.get("indemnitor_name") or "Indemnitor",
                    "dob": fields.get("indemnitor_dob") or "",
                    "dl": fields.get("indemnitor_dl") or "",
                    "address": fields.get("indemnitor_address") or "",
                    "city": fields.get("indemnitor_city") or "",
                    "state": fields.get("indemnitor_state") or "",
                    "zip": fields.get("indemnitor_zip") or "",
                    **({"phone": fields["indemnitor_phone"]} if fields.get("indemnitor_phone") else {}),
                    **({"email": fields["indemnitor_email"]} if fields.get("indemnitor_email") else {}),
                    "pending_real_party": False,
                    "source": "kiosk_id_scan",
                    "updated_at": now_iso,
                }},
            )
        except Exception:
            logger.warning("[Kiosk] indemnitor CRM update failed", exc_info=True)

    await get_collection("paperwork_packets").update_one({"packet_id": packet_id}, {"$set": set_doc})
    try:
        from dashboard.services.staff_lead_alerts import format_event_staff_alert, schedule_staff_event_alert

        schedule_staff_event_alert(
            f"kiosk_id:{packet_id}:{role}",
            format_event_staff_alert(
                "id_uploaded",
                source="kiosk",
                defendant_name=str(packet.get("defendant_name") or fields.get("defendant_name") or ""),
                contact_name=str(fields.get("indemnitor_name") or fields.get("coindemnitor_name") or ""),
                contact_phone=str(fields.get("indemnitor_phone") or fields.get("coindemnitor_phone") or ""),
                county=str(packet.get("county") or ""),
                reference_id=packet_id,
                notes=f"Lobby kiosk {role} ID confirmed",
                crm_hash="#paperwork",
            ),
        )
    except Exception:
        pass
    return JSONResponse({
        "success": True,
        "role": role,
        "pushed_to_docuseal": pushed,
        "note": push_note,
    })


@pin_portal_router.post("/id-ocr")
async def portal_id_ocr(request: Request):
    """PIN-session ID scan. Does not create a packet."""
    import base64

    content_type = request.headers.get("content-type", "")
    session_token = ""
    image_bytes = b""
    filename = "id_photo.jpg"

    if "multipart/form-data" in content_type:
        form = await request.form()
        session_token = str(form.get("session_token") or form.get("token") or "").strip()
        file_obj = form.get("file") or form.get("image") or form.get("id_photo")
        if file_obj and hasattr(file_obj, "read"):
            filename = getattr(file_obj, "filename", "") or filename
            image_bytes = await file_obj.read()
    else:
        try:
            body = (await request.json()) or {}
        except Exception:
            body = {}
        session_token = str(body.get("session_token") or body.get("token") or "").strip()
        raw_b64 = body.get("image_b64") or body.get("image") or ""
        filename = body.get("filename") or filename
        if raw_b64:
            if "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                image_bytes = base64.b64decode(raw_b64)
            except Exception:
                image_bytes = b""

    if _self_serve_flag():
        session, denial = await _id_upload_session(session_token)
        if denial or session is None:
            return _id_upload_denied(denial or "token_invalid")
    else:
        session = await _load_verified_session(session_token)
        if not session:
            return JSONResponse({"success": False, "error": "Session expired. Request a new PIN."}, status_code=401)
    if not image_bytes:
        return JSONResponse({"success": False, "error": "No ID image data provided"}, status_code=400)

    from dashboard.services.id_scanner_service import IDScannerService

    result = await IDScannerService.scan_id_image(image_bytes, filename=filename)
    extracted = result.get("extracted") if isinstance(result.get("extracted"), dict) else {}
    pushed = False
    scan_id = ""
    if _self_serve_flag() and session.get("auth_method") != "handoff" and result.get("success") and extracted:
        from dashboard.services.paperwork_self_serve import ocr_snapshot

        record = _id_upload_record(session, extracted, True)
        # A session with no role has not chosen defendant vs cosigner yet.
        # Leave the scan unbound so confirm can claim it once.
        if not _normalize_client_role(session.get("role")):
            record["role"] = ""
        denial = await _insert_id_upload(session, record)
        if denial:
            return _id_upload_denied(denial)
        scan_id = record["scan_id"]
        await get_collection("portal_pins").update_one(
            {"session_token": session_token},
            {"$push": {"id_ocr_snapshots": {
                "scan_id": scan_id,
                "role": record["role"],
                "recorded_at": record["recorded_at"],
                "extracted": ocr_snapshot(extracted),
            }}},
        )
        session["role"] = record["role"]
        return JSONResponse({
            "success": True,
            "extracted": extracted,
            "error": None,
            "portrait_jpeg_b64": result.get("portrait_jpeg_b64") or "",
            "pushed_to_docuseal": False,
            "role": record["role"],
            "scan_id": scan_id,
        })
    if result.get("success") and extracted:
        role = _normalize_client_role(session.get("role")) or "indemnitor"
        existing = session.get("client_fields") if isinstance(session.get("client_fields"), dict) else {}
        if role == "defendant":
            confirmed_name = str(existing.get("defendant_name") or session.get("defendant_name") or "")
        else:
            confirmed_name = str(
                existing.get("indemnitor_name")
                or existing.get("FullName")
                or session.get("indemnitor_name")
                or session.get("caller_name")
                or ""
            )
        ocr_fields = client_fields_from_id_ocr(extracted, role, confirmed_name=confirmed_name)
        merged_fields = {**existing, **ocr_fields}
        pins_col = get_collection("portal_pins")
        if session.get("auth_method") == "handoff":
            from dashboard.services.paperwork_handoff import append_signer_scan

            await append_signer_scan(
                role=role,
                person_id=str(session.get("person_id") or ""),
                scan=extracted,
            )
            await pins_col.update_one(
                {"session_token": session_token},
                {"$set": {
                    "id_extracted": extracted,
                    "id_scanned_at": datetime.now(timezone.utc).isoformat(),
                    "role": role,
                    "client_fields": merged_fields,
                }},
            )
            return JSONResponse({
                "success": True,
                "extracted": extracted,
                "error": None,
                "portrait_jpeg_b64": result.get("portrait_jpeg_b64") or "",
                "pushed_to_docuseal": False,
                "role": role,
            })
        await pins_col.update_one(
            {"session_token": session_token},
            {"$set": {
                "id_extracted": extracted,
                "id_scanned_at": datetime.now(timezone.utc).isoformat(),
                "role": role,
                "client_fields": merged_fields,
            }},
        )
        session["role"] = role
        logger.info("[PIN Portal] ID OCR stored for phone ...%s", str(session.get("phone") or "")[-4:])
        try:
            pushed = await _push_client_fields_to_issued_packet(session=session, fields=ocr_fields)
        except Exception:
            logger.warning("[PIN Portal] ID OCR DocuSeal update failed", exc_info=True)
            pushed = False
    return JSONResponse({
        "success": bool(result.get("success") and extracted),
        "extracted": extracted,
        "error": result.get("error") if not extracted else None,
        "portrait_jpeg_b64": result.get("portrait_jpeg_b64") or "",
        "pushed_to_docuseal": pushed,
        "role": _normalize_client_role(session.get("role")) or "indemnitor",
    })


def _launch_mode(request: Request) -> str:
    return (request.query_params.get("mode") or request.query_params.get("kiosk") or "").strip().lower()


def _in_person_launch(request: Request) -> bool:
    """iPad / kiosk / in-person. id-upload is never an in-person signing launch."""
    mode = _launch_mode(request)
    if mode == _ID_UPLOAD_MODE:
        return False
    return mode in _IN_PERSON_LAUNCH_MODES or request.query_params.get("inperson") == "1"


def _id_upload_query_token(request: Request) -> str:
    return (
        request.query_params.get("st")
        or request.query_params.get("token")
        or request.query_params.get("session_token")
        or ""
    ).strip()


def _id_upload_denied(reason: str) -> JSONResponse:
    status = 403 if reason == "token_voided" else 401
    return JSONResponse({"success": False, "error": reason}, status_code=status)


def _id_upload_packet_closed(packet: Optional[dict]) -> bool:
    """The co-signer lifecycle's closed-packet rule, including superseded."""
    from dashboard.services.cosigner_link_service import _packet_closed

    return _packet_closed(packet)


def _id_upload_expiration_denial(raw: Any) -> str:
    """A usable expiration is required. Missing or unparsable fails closed."""
    if isinstance(raw, datetime):
        expires_at = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return "token_expired"
        try:
            expires_at = datetime.fromisoformat(text)
        except ValueError:
            return "token_expired"
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        return "token_expired"
    return ""


def _scan_row_count(raw: Any) -> int:
    return len(raw) if isinstance(raw, list) else 0


def _id_upload_record(session: Dict[str, Any], extracted: Dict[str, Any], passed: bool) -> Dict[str, Any]:
    """One new scan row. Name and issuing state only — no ID number, photo, or address."""
    role = _normalize_client_role(session.get("role")) or "indemnitor"
    name = str(extracted.get("full_name") or "").strip()
    state = str(extracted.get("dl_state") or extracted.get("issuing_state") or "").strip()
    return {
        "scan_id": uuid.uuid4().hex,
        "role": role,
        "source": _ID_UPLOAD_MODE,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "success": bool(passed and name),
        "packet_id": str(session.get("packet_id") or "").strip(),
        "extracted": {"full_name": name, "dl_state": state},
    }


async def _id_upload_session(token: str) -> tuple[Optional[Dict[str, Any]], str]:
    """Resolve a portal session before any image is scanned.

    A missing, unverified, expired, voided, or unparsable session is refused.
    A missing expiration is expired. The packet is found by ``packet_id``
    only, and a superseded packet is closed. A POA number is not part of
    the check, so replacing the power on that packet does not revoke the link.
    """
    token = (token or "").strip()
    if not token:
        return None, "token_invalid"
    doc = await get_collection("portal_pins").find_one({"session_token": token})
    if not isinstance(doc, dict):
        return None, "token_invalid"
    if doc.get("voided") is True or doc.get("revoked") is True:
        return None, "token_voided"
    status = str(doc.get("status") or "").strip().lower()
    if status in _ID_UPLOAD_DEAD_STATUSES:
        if status == "expired":
            return None, "token_expired"
        if status == "unverified":
            return None, "token_unverified"
        return None, "token_voided"
    if doc.get("verified") is not True:
        return None, "token_unverified"
    expired = _id_upload_expiration_denial(doc.get("expires_at"))
    if expired:
        return None, expired
    packet_id = str(doc.get("packet_id") or "").strip()
    if packet_id:
        packet = await get_collection("paperwork_packets").find_one({"packet_id": packet_id})
        if not isinstance(packet, dict) or _id_upload_packet_closed(packet):
            return None, "token_voided"
    return doc, ""


def _id_upload_write_filter(token: str) -> Dict[str, Any]:
    """Match only a session that is still verified, open, and unexpired."""
    return {
        "session_token": token,
        "verified": True,
        "voided": {"$ne": True},
        "revoked": {"$ne": True},
        "status": {"$nin": sorted(_ID_UPLOAD_DEAD_STATUSES)},
        "expires_at": {"$gt": datetime.now(timezone.utc).isoformat()},
    }


def _id_upload_packet_push_filter(packet_id: str) -> Dict[str, Any]:
    """Append by packet id. A closed or superseded packet does not match."""
    closed = ["void", "voided", "cancelled", "canceled", "superseded"]
    return {
        "packet_id": packet_id,
        "voided": {"$ne": True},
        "superseded": {"$ne": True},
        "status": {"$nin": closed},
        "docuseal_status": {"$nin": closed},
        "packet_status": {"$nin": closed},
    }


async def _reserve_id_upload_attempt(session: Dict[str, Any]) -> str:
    """Count this upload before OCR, using the co-signer cap and cooldown.

    The increment is one conditional update. A later OCR failure still counts.
    A full cap or an active cooldown does not increment and does not scan.
    Returns ``scan_attempt_cap``, ``scan_cooldown``, or ``""`` when reserved.
    """
    from dashboard.services.cosigner_link_service import SCAN_ATTEMPT_CAP, SCAN_COOLDOWN

    token = str(session.get("session_token") or "").strip()
    now = datetime.now(timezone.utc)
    cutoff = now - SCAN_COOLDOWN
    result = await get_collection("portal_pins").update_one(
        {
            "session_token": token,
            "$and": [
                {"$or": [
                    {"scan_attempts": {"$exists": False}},
                    {"scan_attempts": {"$lt": SCAN_ATTEMPT_CAP}},
                ]},
                {"$or": [
                    {"scan_attempted_at": {"$exists": False}},
                    {"scan_attempted_at": None},
                    {"scan_attempted_at": ""},
                    {"scan_attempted_at": {"$lte": cutoff}},
                ]},
            ],
        },
        {"$inc": {"scan_attempts": 1}, "$set": {"scan_attempted_at": now}},
    )
    matched = getattr(result, "matched_count", None)
    if matched is None:
        matched = getattr(result, "modified_count", 0)
    if matched:
        return ""
    current = await get_collection("portal_pins").find_one({"session_token": token})
    try:
        attempts = int((current or {}).get("scan_attempts") or 0)
    except (TypeError, ValueError):
        attempts = SCAN_ATTEMPT_CAP
    if attempts >= SCAN_ATTEMPT_CAP:
        await get_collection("audit_events").insert_one({
            "event_id": str(uuid.uuid4()),
            "event_type": "id_upload_attempt_cap",
            "entity_type": "portal_pin",
            "entity_id": str(session.get("_id") or ""),
            "actor": "id-upload",
            "agent_name": "paperwork_id_upload",
            "created_at": now.isoformat(),
            "reason": "scan_attempt_cap",
            "session_id": str(session.get("_id") or ""),
            "packet_id": str(session.get("packet_id") or ""),
            "old_state": {"scan_attempts": attempts},
            "new_state": {"scan_attempts": attempts},
        })
        return "scan_attempt_cap"
    return "scan_cooldown"


def _rasterize_pdf_page(raw: bytes) -> bytes:
    """First page of a PDF as PNG. Empty bytes means it could not be read."""
    import fitz

    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        if doc.page_count < 1:
            return b""
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        return pix.tobytes("png") or b""
    finally:
        doc.close()


def _prepare_id_upload_image(raw: bytes) -> tuple[bytes, str]:
    """Hand the scanner an image. A PDF is rasterized; a failed read is not a scan."""
    if not raw.startswith(b"%PDF"):
        return raw, ""
    try:
        image = _rasterize_pdf_page(raw)
    except Exception:
        logger.warning("[id-upload] pdf rasterize failed", exc_info=True)
        return b"", "scan_unreadable"
    if not image or image.startswith(b"%PDF"):
        return b"", "scan_unreadable"
    return image, ""


async def _insert_id_upload(session: Dict[str, Any], record: Dict[str, Any]) -> str:
    """Append the scan. Existing scans and audit rows are not replaced or removed.

    The session must still be verified when the row is written. Counts on the
    audit come from the document returned by that update, so two overlapping
    uploads cannot both record the same transition.
    """
    token = str(session.get("session_token") or "").strip()
    stored = {**record, "extracted": dict(record.get("extracted") or {})}
    updated = await get_collection("portal_pins").find_one_and_update(
        _id_upload_write_filter(token),
        {"$push": {"id_scan_records": stored}},
    )
    if not isinstance(updated, dict):
        _current, denial = await _id_upload_session(token)
        return denial or "token_voided"
    session_after = _scan_row_count(updated.get("id_scan_records"))
    session_before = max(session_after - 1, 0)
    packet_id = str(session.get("packet_id") or "").strip()
    packet_before = 0
    packet_after = 0
    if packet_id:
        pushed = await get_collection("paperwork_packets").find_one_and_update(
            _id_upload_packet_push_filter(packet_id),
            {"$push": {"id_scan_records": {**stored, "extracted": dict(stored["extracted"])}}},
        )
        if isinstance(pushed, dict):
            packet_after = _scan_row_count(pushed.get("id_scan_records"))
            packet_before = max(packet_after - 1, 0)
        else:
            current = await get_collection("paperwork_packets").find_one({"packet_id": packet_id})
            packet_after = _scan_row_count((current or {}).get("id_scan_records"))
            packet_before = packet_after
    await get_collection("audit_events").insert_one({
        "event_id": str(uuid.uuid4()),
        "event_type": "id_upload_saved",
        "entity_type": "id_scan_record",
        "entity_id": stored["scan_id"],
        "actor": "id-upload",
        "agent_name": "paperwork_id_upload",
        "created_at": stored["recorded_at"],
        "reason": "id_upload_inserted",
        "session_id": str(updated.get("_id") or session.get("_id") or ""),
        "packet_id": packet_id,
        "role": stored["role"],
        "old_state": {
            "session_id_scan_records": session_before,
            "packet_id_scan_records": packet_before,
        },
        "new_state": {
            "session_id_scan_records": session_after,
            "packet_id_scan_records": packet_after,
            "scan_id": stored["scan_id"],
        },
    })
    logger.info("[id-upload] inserted scan_id=%s packet_id=%s", stored["scan_id"], packet_id or "")
    return ""


async def _id_upload_file(form) -> tuple[bytes, str]:
    upload = form.get("id_image") or form.get("file") or form.get("image") or form.get("id_photo")
    if upload is None or not hasattr(upload, "read"):
        return b"", ""
    raw = await upload.read()
    filename = os.path.basename(str(getattr(upload, "filename", "") or "").replace("\\", "/"))
    if not filename or filename in {".", ".."}:
        filename = "id_photo.jpg"
    return raw or b"", filename


@pin_portal_router.post("/id-upload")
async def portal_id_upload(request: Request):
    """Save an ID photo for a verified portal session. Nothing is signed or paid.

    The session token is checked before OCR. The scanner runs on the server.
    Each accepted photo is appended. Prior scans and audit rows stay in place.
    The response never includes a signing URL or a pay link.
    """
    token = _id_upload_query_token(request)
    if token:
        session, denial = await _id_upload_session(token)
        if denial:
            return _id_upload_denied(denial)
    else:
        session = None
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" not in content_type:
        if session is None:
            return _id_upload_denied("token_invalid")
        return JSONResponse({"success": False, "error": "scan_image_required"}, status_code=400)
    form = await request.form()
    if session is None:
        token = str(form.get("st") or form.get("token") or form.get("session_token") or "").strip()
        session, denial = await _id_upload_session(token)
        if denial or session is None:
            return _id_upload_denied(denial or "token_invalid")
    image_bytes, filename = await _id_upload_file(form)
    if not image_bytes:
        return JSONResponse({"success": False, "error": "scan_image_required"}, status_code=400)
    limited = await _reserve_id_upload_attempt(session)
    if limited:
        return JSONResponse({"success": False, "saved": False, "error": limited}, status_code=429)
    image_bytes, prepare_error = _prepare_id_upload_image(image_bytes)
    if prepare_error:
        return JSONResponse(
            {"success": False, "saved": False, "error": prepare_error},
            status_code=422,
        )
    if image_bytes.startswith(b"\x89PNG"):
        filename = "id-page.png"

    from dashboard.services.id_scanner_service import IDScannerService

    try:
        result = await IDScannerService.scan_id_image(image_bytes, filename=filename)
    except Exception:
        logger.warning("[id-upload] scanner failed", exc_info=True)
        return JSONResponse({"success": False, "saved": False, "error": "scan_failed"}, status_code=422)
    extracted = result.get("extracted") if isinstance(result, dict) and isinstance(result.get("extracted"), dict) else {}
    passed = bool(isinstance(result, dict) and result.get("success") and extracted.get("full_name"))
    if not passed:
        return JSONResponse(
            {"success": False, "saved": False, "error": "scan_unreadable"},
            status_code=422,
        )
    record = _id_upload_record(session, extracted, passed)
    denial = await _insert_id_upload(session, record)
    if denial:
        return _id_upload_denied(denial)
    try:
        from dashboard.services.staff_lead_alerts import format_event_staff_alert, schedule_staff_event_alert

        schedule_staff_event_alert(
            f"portal_id:{record['scan_id']}",
            format_event_staff_alert(
                "id_uploaded",
                source="pin_portal",
                defendant_name=str(session.get("defendant_name") or ""),
                contact_name=str(extracted.get("full_name") or ""),
                contact_phone=str(session.get("phone") or ""),
                county=str(session.get("county") or ""),
                reference_id=str(session.get("intake_id") or session.get("client_intake_id") or record["scan_id"]),
                notes="Client uploaded government ID on paperwork portal",
                crm_hash="#intake",
            ),
        )
    except Exception:
        pass
    return JSONResponse({
        "success": True,
        "saved": True,
        "inserted": True,
        "scan_id": record["scan_id"],
    })


_SELFIE_MAX_BYTES = 8 * 1024 * 1024


def _looks_like_selfie(raw: bytes) -> bool:
    """True for a small JPEG, PNG, WEBP, or HEIC. The bytes are not stored."""
    if not raw or len(raw) > _SELFIE_MAX_BYTES:
        return False
    if raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return raw[8:12] in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif"}
    return False


async def _selfie_token_and_image(request: Request) -> tuple[str, bytes]:
    """Session token and image from the body only.

    Query strings and headers are ignored. A token in the URL would leak into
    access logs, and a header is not how this portal authenticates a selfie.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        try:
            form = await request.form()
        except Exception:
            return "", b""
        token = str(form.get("session_token") or form.get("token") or "").strip()
        upload = form.get("selfie") or form.get("file") or form.get("image")
        raw = b""
        if upload is not None and hasattr(upload, "read"):
            raw = await upload.read() or b""
        return token, raw
    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return "", b""
    return str(body.get("session_token") or body.get("token") or "").strip(), b""


@pin_portal_router.post("/selfie")
async def portal_selfie(request: Request):
    """Mark selfie captured on a verified PIN session. Does not store the photo."""
    token, image = await _selfie_token_and_image(request)
    session = await _load_verified_session(token)
    if not session:
        return JSONResponse({"success": False, "error": "Session expired. Request a new PIN."}, status_code=401)
    if not _looks_like_selfie(image):
        return JSONResponse({"success": False, "error": "selfie_required"}, status_code=400)
    await get_collection("portal_pins").update_one(
        {"session_token": session.get("session_token")},
        {"$set": {"selfie_captured_at": datetime.now(timezone.utc).isoformat()}},
    )
    return {"success": True}


def _public_self_serve_payload(result: Dict[str, Any]) -> Dict[str, Any]:
    """Signing link only. Never a pay link."""
    link = str(result.get("signing_link") or "")
    if result.get("fallback") or not link.startswith("http"):
        link = ""
    lowered = link.lower()
    if "swipesimple" in lowered or "/pay" in lowered:
        link = ""
    return {
        "success": bool(result.get("ok", result.get("saved"))),
        "saved": bool(result.get("saved")),
        "fallback": bool(result.get("fallback")),
        "signing_link": link,
        "packet_id": result.get("packet_id") or "",
        "bond_case_id": result.get("bond_case_id") or "",
        "person_id": result.get("person_id") or "",
        "role": result.get("role") or "",
        "has_packet": bool(link),
        "created_case": bool(result.get("created_case")),
        "reused_case": bool(result.get("reused_case")),
        "message": result.get("message") or "",
        "error": result.get("error") or "",
        "pushed_to_docuseal": bool(link),
    }


def _scan_row(doc: Any, scan_id: str) -> Optional[Dict[str, Any]]:
    records = doc.get("id_scan_records") if isinstance(doc, dict) else None
    if not isinstance(records, list):
        return None
    for row in records:
        if isinstance(row, dict) and str(row.get("scan_id") or "") == scan_id:
            return row
    return None


def _role_state(doc: Any, scan_id: str) -> Dict[str, str]:
    row = _scan_row(doc, scan_id) or {}
    session_role = _normalize_client_role(doc.get("role")) if isinstance(doc, dict) else ""
    return {
        "role": _normalize_client_role(row.get("role")),
        "session_role": session_role,
    }


def _adopt_claimed_scan(session: Dict[str, Any], doc: Dict[str, Any], role: str) -> None:
    records = doc.get("id_scan_records")
    if isinstance(records, list):
        session["id_scan_records"] = records
    snapshots = doc.get("id_ocr_snapshots")
    if isinstance(snapshots, list):
        session["id_ocr_snapshots"] = snapshots
    if (
        not _normalize_client_role(session.get("role"))
        and _normalize_client_role(doc.get("role")) == role
    ):
        session["role"] = role


async def _audit_scan_role(
    doc: Dict[str, Any],
    scan_id: str,
    *,
    old_role: str,
    new_role: str,
    old_state: Dict[str, Any],
    new_state: Dict[str, Any],
    reason: str,
    event_type: str,
    attempted_role: str = "",
    created_at: str = "",
) -> None:
    """One immutable audit row. No phone, token, or ID fields."""
    event = {
        "event_type": event_type,
        "entity_type": "id_scan_record",
        "entity_id": scan_id,
        "actor": "portal_client",
        "agent_name": "pin_portal",
        "created_at": created_at or datetime.now(timezone.utc).isoformat(),
        "reason": reason,
        "session_id": str(doc.get("_id") or ""),
        "packet_id": str(doc.get("packet_id") or ""),
        "scan_id": scan_id,
        "old_role": old_role,
        "new_role": new_role,
        "old_state": dict(old_state),
        "new_state": dict(new_state),
    }
    if attempted_role:
        event["attempted_role"] = attempted_role
    audits = get_collection("audit_events")
    if event_type == "id_scan_role_claimed":
        from dashboard.services.exclusive_insert import insert_new

        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"shamrock-scan-role-claim-v1:{scan_id}"))
        event["_id"] = event_id
        event["event_id"] = event_id
        await insert_new(audits, event)
        return
    event["event_id"] = str(uuid.uuid4())
    await audits.insert_one(event)


async def _ensure_claimed_role_audit(doc: Dict[str, Any], scan_id: str, role: str) -> None:
    """Insert the claim audit when this blank scan was claimed and the row is missing.

    The compare-and-swap stamps ``role_claimed_at`` on that scan. A later confirm
    of the same role uses the stamp to write the audit if the first insert failed,
    then continues. A scan that already had a role has no stamp, so confirming it
    does not invent a claim. The audit id is derived from the scan id, so a second insert is a no-op.
    """
    row = _scan_row(doc, scan_id) or {}
    claimed_at = str(row.get("role_claimed_at") or "").strip()
    if not claimed_at:
        return
    prior = row.get("role_claimed_prior_session_role")
    prior_session = _normalize_client_role(prior) if isinstance(prior, str) else ""
    await _audit_scan_role(
        doc,
        scan_id,
        old_role="",
        new_role=role,
        old_state={"role": "", "session_role": prior_session},
        new_state=_role_state(doc, scan_id),
        reason="unbound_scan_role_claimed",
        event_type="id_scan_role_claimed",
        created_at=claimed_at,
    )


async def _reject_conflicting_role(doc: Dict[str, Any], scan_id: str, attempted: str) -> str:
    state = _role_state(doc, scan_id)
    bound = state["role"] or state["session_role"]
    await _audit_scan_role(
        doc,
        scan_id,
        old_role=bound,
        new_role=bound,
        old_state=state,
        new_state=dict(state),
        reason="conflicting_role_claim_rejected",
        event_type="id_scan_role_claim_rejected",
        attempted_role=attempted,
    )
    return "role_mismatch"


async def _claim_unbound_scan_role(session: Dict[str, Any], scan_id: str, role: str) -> str:
    """Bind a blank scan to ``role`` once. A different role is refused.

    The role write is one compare-and-swap against the blank value just read.
    Only one concurrent confirm can take that blank role. The other fails
    closed and does not continue under a second role. A successful change and
    a conflicting refusal each write an ``audit_events`` row. If that claim
    insert fails, the next confirm of the same role writes the missing row
    and then continues.

    Returns ``""`` when this scan may be confirmed as ``role``.
    """
    scan_id = (scan_id or "").strip()
    role = _normalize_client_role(role)
    if not scan_id or not role:
        return "scan_required"
    token = str(session.get("session_token") or "").strip()
    pins = get_collection("portal_pins")
    fresh = await pins.find_one({"session_token": token})
    if not isinstance(fresh, dict):
        return "scan_required"
    fresh_role = _normalize_client_role(fresh.get("role"))
    if fresh_role and fresh_role != role:
        return await _reject_conflicting_role(fresh, scan_id, role)
    target = _scan_row(fresh, scan_id)
    if target is None:
        return "scan_required"
    current = _normalize_client_role(target.get("role"))
    if current and current != role:
        return await _reject_conflicting_role(fresh, scan_id, role)
    if current == role:
        await _ensure_claimed_role_audit(fresh, scan_id, role)
        _adopt_claimed_scan(session, fresh, role)
        return ""

    old_scan_raw = target.get("role") if "role" in target else None
    old_session_raw = fresh.get("role") if "role" in fresh else None
    claim_filter: Dict[str, Any] = {
        "session_token": token,
        "role": old_session_raw,
        "id_scan_records": {"$elemMatch": {"scan_id": scan_id, "role": old_scan_raw}},
    }
    claimed_at = datetime.now(timezone.utc).isoformat()
    set_doc: Dict[str, Any] = {
        "id_scan_records.$[scan].role_claimed_at": claimed_at,
        "id_scan_records.$[scan].role_claimed_prior_session_role": fresh_role,
        "id_scan_records.$[scan].role": role,
    }
    array_filters: list = [
        {"scan.scan_id": scan_id, "scan.role": old_scan_raw},
    ]
    if not fresh_role:
        set_doc["role"] = role
    snapshots = fresh.get("id_ocr_snapshots")
    if isinstance(snapshots, list):
        set_doc["id_ocr_snapshots.$[snap].role"] = role
        array_filters.append({"snap.scan_id": scan_id, "snap.role": {"$in": [None, ""]}})
    from pymongo import ReturnDocument

    before = await pins.find_one_and_update(
        claim_filter,
        {"$set": set_doc},
        array_filters=array_filters,
        return_document=ReturnDocument.BEFORE,
    )
    if isinstance(before, dict):
        after = await pins.find_one({"session_token": token})
        after_state = _role_state(after, scan_id)
        if after_state["role"] != role:
            if isinstance(after, dict) and (after_state["role"] or after_state["session_role"]):
                return await _reject_conflicting_role(after, scan_id, role)
            return "scan_required"
        if isinstance(after, dict):
            await _ensure_claimed_role_audit(after, scan_id, role)
            _adopt_claimed_scan(session, after, role)
        return ""

    raced = await pins.find_one({"session_token": token})
    if not isinstance(raced, dict):
        return "scan_required"
    raced_state = _role_state(raced, scan_id)
    if raced_state["role"] == role and raced_state["session_role"] in {"", role}:
        await _ensure_claimed_role_audit(raced, scan_id, role)
        _adopt_claimed_scan(session, raced, role)
        return ""
    if raced_state["role"] or raced_state["session_role"]:
        return await _reject_conflicting_role(raced, scan_id, role)
    return "scan_required"


async def _self_serve_remaining_fields(session: Dict[str, Any], req: RemainingFieldsRequest):
    from dashboard.services.paperwork_self_serve import accept_confirmed_id

    # A role already on the session wins. The request role is used only while
    # the scan is still unbound, and it cannot switch a scan that was claimed.
    role = _normalize_client_role(session.get("role")) or _normalize_client_role(req.role)
    if not role:
        return JSONResponse(
            {"success": False, "error": "role_required", "signing_link": ""},
            status_code=400,
        )
    claim_error = await _claim_unbound_scan_role(session, str(req.scan_id or ""), role)
    if claim_error:
        return JSONResponse(
            {"success": False, "error": claim_error, "signing_link": ""},
            status_code=400,
        )
    email = str(req.email or (req.fields or {}).get(f"{'defendant' if role == 'defendant' else 'coindemnitor' if role == 'coindemnitor' else 'indemnitor'}_email") or "").strip()
    phone = _digits_phone(session.get("phone") or "")
    result = await accept_confirmed_id(
        session=session,
        scan_id=str(req.scan_id or ""),
        role=role,
        edits=_fields_for_signer(role, req.fields or {}),
        email=email,
        phone=phone,
    )
    if result.get("error") == "scan_required":
        return JSONResponse({"success": False, "error": "scan_required", "signing_link": ""}, status_code=400)
    payload = _public_self_serve_payload(result)
    if not payload["success"]:
        return JSONResponse(payload, status_code=400)
    try:
        from dashboard.services.staff_lead_alerts import format_event_staff_alert, schedule_staff_event_alert

        schedule_staff_event_alert(
            f"portal_self_serve:{req.scan_id}:{role}",
            format_event_staff_alert(
                "portal_submission",
                source="pin_portal",
                defendant_name=str(session.get("defendant_name") or (req.fields or {}).get("defendant_name") or ""),
                contact_name=str((req.fields or {}).get("indemnitor_name") or (session.get("id_extracted") or {}).get("full_name") or ""),
                contact_phone=phone,
                county=str(session.get("county") or ""),
                reference_id=str(payload.get("packet_id") or req.scan_id),
                notes=f"Paperwork portal {role} details confirmed",
                crm_hash="#intake",
            ),
        )
    except Exception:
        pass
    return payload


@pin_portal_router.post("/remaining-fields")
async def portal_remaining_fields(req: RemainingFieldsRequest):
    """Save a verified role-specific intake and update DocuSeal only if staff issued it.

    A client may complete this step before staff knows the defendant, bond amount,
    or final case.  In that normal pre-need state, one independent intake record
    is saved for the client and no packet is created.  Existing staff-issued
    DocuSeal packets retain the established field-update behavior.
    """
    if _self_serve_flag() and (req.scan_id or "").strip():
        session, denial = await _id_upload_session(req.session_token)
        if denial or session is None:
            return _id_upload_denied(denial or "token_invalid")
        if session.get("auth_method") != "handoff":
            return await _self_serve_remaining_fields(session, req)

    session = await _load_verified_session(req.session_token)
    if not session:
        return JSONResponse({"success": False, "error": "Session expired. Request a new PIN."}, status_code=401)

    role = _normalize_client_role(session.get("role")) or _normalize_client_role(req.role)
    if not role:
        return JSONResponse(
            {"success": False, "error": "Choose whether you are the defendant or an indemnitor before saving."},
            status_code=400,
        )
    if not req.staff_review_acknowledged:
        return JSONResponse(
            {"success": False, "error": "Staff-review acknowledgment is required before saving your intake."},
            status_code=400,
        )

    fields = _fields_for_signer(role, req.fields)
    csz = _city_state_zip(fields)
    if csz and role == "indemnitor":
        fields["indemnitor_city_state_zip"] = csz
    elif role == "coindemnitor" and not fields.get("coindemnitor_city_state_zip"):
        co_city = fields.get("coindemnitor_city") or ""
        co_rest = " ".join(p for p in [fields.get("coindemnitor_state") or "", fields.get("coindemnitor_zip") or ""] if p).strip()
        co_csz = f"{co_city}, {co_rest}" if (co_city and co_rest) else (co_city or co_rest)
        if co_csz:
            fields["coindemnitor_city_state_zip"] = co_csz

    pins_col = get_collection("portal_pins")
    if session.get("auth_method") == "handoff":
        from dashboard.services.paperwork_handoff import save_handoff_fields

        saved = await save_handoff_fields(session=session, fields=fields)
        await pins_col.update_one(
            {"session_token": req.session_token},
            {"$set": {
                "client_fields": saved.get("fields") or {},
                "role": saved.get("role") or role,
                "address_confirmed": True,
                "staff_review_acknowledged": True,
                "staff_review_acknowledged_at": datetime.now(timezone.utc).isoformat(),
                "fields_saved": True,
                "fields_saved_at": datetime.now(timezone.utc).isoformat(),
            }},
        )
        try:
            from dashboard.services.staff_lead_alerts import format_event_staff_alert, schedule_staff_event_alert

            saved_fields = saved.get("fields") if isinstance(saved.get("fields"), dict) else {}
            schedule_staff_event_alert(
                f"portal_handoff:{session.get('handoff_jti') or req.session_token}:{saved.get('role') or role}",
                format_event_staff_alert(
                    "portal_submission",
                    source="pin_portal",
                    defendant_name=str(saved_fields.get("defendant_name") or session.get("defendant_name") or ""),
                    contact_name=str(saved_fields.get("indemnitor_name") or saved_fields.get("coindemnitor_name") or ""),
                    contact_phone=str(saved_fields.get("indemnitor_phone") or saved_fields.get("coindemnitor_phone") or session.get("phone") or ""),
                    reference_id=str(saved.get("packet_id") or session.get("bond_case_id") or ""),
                    notes=f"Handoff {saved.get('role') or role} fields submitted",
                    crm_hash="#paperwork",
                ),
            )
        except Exception:
            pass
        return {
            "success": True,
            "saved": True,
            "pushed_to_docuseal": bool(saved.get("pushed_to_docuseal")),
            "field_count": len(saved.get("fields") or {}),
            "role": saved.get("role") or role,
            "has_packet": bool(saved.get("packet_id")),
            "packet_id": saved.get("packet_id") or "",
            "signing_link": saved.get("signing_link") or "",
            "message": saved.get("message") or "",
        }
    await pins_col.update_one(
        {"session_token": req.session_token},
        {"$set": {
            "client_fields": fields,
            "role": role,
            "address_confirmed": bool(req.address_confirmed) if req.address_confirmed is not None else True,
            "staff_review_acknowledged": True,
            "staff_review_acknowledged_at": datetime.now(timezone.utc).isoformat(),
            "fields_saved": True,
            "fields_saved_at": datetime.now(timezone.utc).isoformat(),
        }},
    )
    session["role"] = role

    meta = await _resolve_packet_for_client(
        session.get("phone") or "",
        booking=session.get("booking_number") or "",
        intake=session.get("intake_id") or session.get("client_intake_id") or "",
    )
    pushed = False
    push_error = ""
    packet_id = meta.get("packet_id") or ""
    deferred_intake_id = ""
    if not packet_id:
        deferred_intake_id = await _upsert_deferred_client_intake(
            session=session,
            role=role,
            fields=fields,
            staff_review_acknowledged=True,
        )
    if packet_id and fields:
        from dashboard.services.paperwork_signers import normalize_role

        packets = get_collection("paperwork_packets")
        packet = await packets.find_one({"packet_id": packet_id})
        try:
            await packets.update_one(
                {"packet_id": packet_id},
                {"$set": _packet_field_update(packet, role, fields)},
            )
        except Exception as exc:
            push_error = "Could not update the signing packet. You can still sign — fill any blank fields on the document."
            logger.warning("[PIN Portal] remaining-fields packet save failed: %s", type(exc).__name__)
        else:
            try:
                submitters = list((packet or {}).get("docuseal_submitters") or [])
                want_role = normalize_role(role)
                target = next(
                    (
                        item for item in submitters
                        if normalize_role((item or {}).get("role")) == want_role
                    ),
                    None,
                )
                submitter_id = (target or {}).get("id")
                if submitter_id:
                    from dashboard.services.docuseal_service import DocuSealService
                    from dashboard.services.docuseal_signing_ux import submission_fields_from_values
                    values = _submitter_values_for_role(role, fields)
                    await DocuSealService().update_submitter(
                        submitter_id,
                        values=values,
                        fields=submission_fields_from_values(values, force_editable=True),
                    )
                    pushed = True
            except Exception as exc:
                push_error = "Could not update the signing packet. You can still sign — fill any blank fields on the document."
                logger.warning("[PIN Portal] remaining-fields DocuSeal update failed: %s", type(exc).__name__)

    return {
        "success": True,
        "saved": True,
        "pushed_to_docuseal": pushed,
        "field_count": len(fields),
        "role": role,
        "intake_id": deferred_intake_id,
        "deferred_for_staff_match": bool(deferred_intake_id),
        "has_packet": bool(meta.get("has_packet")),
        "packet_id": packet_id,
        "signing_link": meta.get("signing_link") or "",
        "message": push_error or (
            "Your information is securely with Shamrock. Staff will match the right people and case, then prepare final paperwork if needed."
            if deferred_intake_id else (meta.get("message") or "")
        ),
    }


# ── Kiosk idle reset (3 minutes) ─────────────────────────────────────────────
# Shared by the kiosk sign page and the in-person portal. The DocuSeal iframe
# is cross-origin, so taps inside it are invisible to this page; after 180 s
# without activity we show "Still there?" for 30 s, then wipe the page (memory,
# sessionStorage) and go to /kiosk. Plain string (not an f-string).
KIOSK_IDLE_SECONDS = 180
KIOSK_WARN_SECONDS = 30
KIOSK_IDLE_SNIPPET = """
    <div id="slIdle" role="alertdialog" aria-modal="true" hidden
         style="position:fixed;inset:0;z-index:20000;background:rgba(2,6,23,.86);display:flex;align-items:center;justify-content:center;padding:24px">
      <div style="background:#151c2c;border:1px solid rgba(34,197,94,.35);border-radius:16px;padding:28px 22px;max-width:420px;width:100%;text-align:center;color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif">
        <h2 style="margin:0 0 8px">Still there?</h2>
        <p style="color:#94a3b8;margin:0 0 16px">For your privacy this screen resets in <strong id="slIdleCount">30</strong> seconds.</p>
        <button type="button" id="slIdleStay" style="width:100%;min-height:52px;border:0;border-radius:12px;background:#22c55e;color:#052e16;font-weight:800;font-size:1rem">I'm still here</button>
      </div>
    </div>
    <script>
    (function () {
        var IDLE_MS = __IDLE__ * 1000, WARN_S = __WARN__;
        var idleTimer = null, warnTimer = null, left = WARN_S;
        function wipe() {
            try { sessionStorage.clear(); } catch (e) {}
            try { ['sl_portal_phone','sl_indemnitor_scanned_profile','sl_portal_in_person'].forEach(function (k) { localStorage.removeItem(k); }); } catch (e) {}
            window.location.replace('/kiosk');
        }
        function hideWarn() {
            var o = document.getElementById('slIdle'); if (o) o.hidden = true;
            if (warnTimer) { clearInterval(warnTimer); warnTimer = null; }
        }
        function warn() {
            var o = document.getElementById('slIdle'); if (!o) return wipe();
            left = WARN_S; o.hidden = false;
            var c = document.getElementById('slIdleCount'); if (c) c.textContent = left;
            warnTimer = setInterval(function () {
                left -= 1; if (c) c.textContent = left;
                if (left <= 0) { clearInterval(warnTimer); wipe(); }
            }, 1000);
        }
        function bump() {
            if (warnTimer) return;  // only the button dismisses the warning
            if (idleTimer) clearTimeout(idleTimer);
            idleTimer = setTimeout(warn, IDLE_MS);
        }
        ['pointerdown','keydown','touchstart','scroll','input'].forEach(function (ev) {
            window.addEventListener(ev, bump, { passive: true, capture: true });
        });
        // Focus moving into the DocuSeal iframe = the client is working in it.
        window.addEventListener('blur', function () { setTimeout(bump, 0); });
        window.addEventListener('message', bump);
        document.addEventListener('DOMContentLoaded', function () {
            var stay = document.getElementById('slIdleStay');
            if (stay) stay.addEventListener('click', function () { hideWarn(); bump(); });
        });
        window.SLKiosk = { reset: wipe, bump: bump };
        bump();
    })();
    </script>
""".replace("__IDLE__", str(KIOSK_IDLE_SECONDS)).replace("__WARN__", str(KIOSK_WARN_SECONDS))


KIOSK_READY_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow"><meta name="theme-color" content="#0b0f19">
<title>Shamrock Bail Bonds — Kiosk</title>
<style>body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;background:#0b0f19;color:#f8fafc;
font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;text-align:center;padding:24px}
.card{background:#151c2c;border:1px solid rgba(34,197,94,.3);border-radius:18px;padding:36px 26px;max-width:520px}
h1{color:#22c55e;margin:0 0 10px;font-size:1.6rem}p{color:#94a3b8;line-height:1.5}</style></head>
<body><div class="card"><div style="font-size:48px">☘️</div>
<h1>Ready for the next client</h1>
<p>Please see the front desk. A Shamrock agent will open your paperwork on this tablet.</p>
<p style="font-size:.85rem">Staff: open the packet from the CRM with “Open on kiosk”, or scan its QR code.</p>
</div>
<script>try{sessionStorage.clear();['sl_portal_phone','sl_indemnitor_scanned_profile','sl_portal_in_person'].forEach(function(k){localStorage.removeItem(k)})}catch(e){}</script>
</body></html>"""


def _branded_sign_page(
    *,
    sign_url: str,
    role: str = "",
    party_name: str = "",
    defendant_name: str = "",
    packet_id: str = "",
    kiosk: bool = False,
) -> str:
    """Self-hosted <docuseal-form> wrapper (official embed, not a 302 to raw UI)."""
    from dashboard.services.docuseal_signing_ux import (
        embed_form_config,
        role_copy,
        sign_origin,
    )
    from dashboard.services.paperwork_signers import normalize_role, ROLE_LABELS

    from urllib.parse import urlencode

    copy = role_copy(role)
    origin = sign_origin()
    done_params = []
    if kiosk:
        done_params.append(("kiosk", "1"))
    if str(packet_id or "").strip():
        done_params.append(("packet_id", str(packet_id).strip()))
        done_params.append(("role", normalize_role(role) or "indemnitor"))
    completed_redirect = ("/done?" + urlencode(done_params)) if done_params else ""
    cfg = embed_form_config(
        src=sign_url,
        name=party_name,
        role=role,
        completed_redirect_url=completed_redirect or None,
    )
    label = ROLE_LABELS.get(normalize_role(role), "Signer")
    safe_who = html_lib.escape(copy["you_are"])
    safe_headline = html_lib.escape(copy["headline"])
    safe_hint = html_lib.escape(copy["hint"])
    safe_def = html_lib.escape(defendant_name or "")
    safe_name = html_lib.escape(party_name or "")
    case_line = f"Bond packet for {safe_def}" if safe_def else "Bond packet"
    cfg_json = json.dumps(cfg)
    kiosk_role = normalize_role(role) or "indemnitor"
    kiosk_meta = json.dumps({"packet_id": packet_id or "", "role": kiosk_role})
    # 2026-09-27: defendant may scan their own ID at the (staff-overseen) kiosk.
    show_kiosk_scan = bool(kiosk and packet_id and kiosk_role in ("defendant", "indemnitor", "coindemnitor"))
    kiosk_panel = ""
    if kiosk:
        kiosk_panel += KIOSK_IDLE_SNIPPET
    if show_kiosk_scan:
        kiosk_panel += f"""
    <div id="kioskScan" class="kiosk">
        <h2>Scan your ID</h2>
        <p>Photograph the <strong>front</strong> of your driver license, state ID or passport. You'll check your name and address, then your phone, then your email before anything is saved.</p>
        <label class="kiosk-btn">Open camera / choose photo
            <input id="kioskIdFile" type="file" accept="image/*" capture="environment" hidden>
        </label>
        <div id="kioskScanStatus"></div>
        <form id="kioskConfirm" class="kiosk-confirm" hidden autocomplete="off">
            <div class="kc-step" data-step="1">
                <h3>1 · Is this your name and address?</h3>
                <label>Full name<input name="name" required></label>
                <label>Street address<input name="address"></label>
                <div class="kc-row"><label>City<input name="city"></label><label>State<input name="state" maxlength="3"></label><label>ZIP<input name="zip" inputmode="numeric" maxlength="10"></label></div>
                <button type="button" class="kiosk-btn" data-next="2">Yes, that's right</button>
            </div>
            <div class="kc-step" data-step="2" hidden>
                <h3>2 · Best mobile number</h3>
                <label>Mobile phone<input name="phone" type="tel" inputmode="numeric" autocomplete="off" placeholder="(239) 555-0100"></label>
                <button type="button" class="kiosk-btn" data-next="3">Next</button>
            </div>
            <div class="kc-step" data-step="3" hidden>
                <h3>3 · Best email</h3>
                <label>Email<input name="email" type="email" inputmode="email" autocomplete="off" placeholder="you@example.com"></label>
                <button type="submit" class="kiosk-btn">Save &amp; open my paperwork</button>
            </div>
        </form>
        <button type="button" class="kiosk-skip" id="kioskSkip">Skip scan — fill by hand</button>
    </div>
    <style>
        .kiosk {{ max-width:640px; margin:0 auto 16px; padding:16px; background:var(--card); border-radius:16px; }}
        .kiosk h2 {{ margin:0 0 8px; font-size:1.2rem; }}
        .kiosk h3 {{ margin:12px 0 8px; font-size:1.05rem; }}
        .kiosk p {{ color:var(--muted); line-height:1.45; }}
        .kiosk label {{ display:block; color:var(--muted); font-size:.85rem; margin:8px 0; }}
        .kiosk input {{ display:block; width:100%; margin-top:4px; min-height:48px; padding:10px 12px; border-radius:10px; border:1px solid rgba(148,163,184,.3); background:#0b0f19; color:var(--text); font-size:1.05rem; }}
        .kc-row {{ display:flex; gap:8px; }} .kc-row label {{ flex:1; }}
        .kiosk-btn {{ display:flex; width:100%; border:0; margin-top:10px; align-items:center; justify-content:center; min-height:52px; background:var(--accent); color:#052e16; font-weight:800; font-size:1rem; border-radius:12px; cursor:pointer; }}
        .kiosk-skip {{ margin-top:12px; min-height:44px; width:100%; background:transparent; color:var(--accent); border:1px solid rgba(34,197,94,.35); border-radius:12px; font-weight:700; }}
        #docuseal-mount.waiting {{ display:none; }}
    </style>
    <script>
        // Kiosk: nothing about the client is kept in localStorage/sessionStorage —
        // scan results live in this page's memory only and die with the reset.
        const KIOSK = {kiosk_meta};
        let kioskScanToken = '';
        const PREFIX = KIOSK.role === 'defendant' ? 'defendant_' : (KIOSK.role === 'coindemnitor' ? 'coindemnitor_' : 'indemnitor_');
        function esc(s) {{ return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}
        function showKioskStatus(html) {{
            const el = document.getElementById('kioskScanStatus');
            if (el) el.innerHTML = html;
        }}
        function revealSigning() {{
            const scan = document.getElementById('kioskScan');
            if (scan) scan.style.display = 'none';
            const mount = document.getElementById('docuseal-mount');
            if (mount) mount.classList.remove('waiting');
            if (typeof mountForm === 'function') mountForm();
        }}
        function showStep(n) {{
            document.querySelectorAll('#kioskConfirm .kc-step').forEach(el => {{ el.hidden = el.getAttribute('data-step') !== String(n); }});
            const first = document.querySelector('#kioskConfirm .kc-step[data-step="' + n + '"] input');
            if (first) setTimeout(() => first.focus(), 50);
        }}
        async function kioskScanFile(file) {{
            if (!file) return;
            showKioskStatus('<p>Reading your ID…</p>');
            const fd = new FormData();
            fd.append('file', file);
            fd.append('packet_id', KIOSK.packet_id);
            fd.append('role', KIOSK.role);
            try {{
                const r = await fetch('/api/portal/kiosk-id-ocr', {{ method: 'POST', body: fd }});
                const d = await r.json();
                if (!d.success) {{
                    showKioskStatus('<p>' + esc(d.error || 'Could not read ID. Try again or skip.') + '</p>');
                    return;
                }}
                kioskScanToken = d.scan_token || '';
                const f = d.fields || {{}};
                const form = document.getElementById('kioskConfirm');
                form.name.value = f[PREFIX + 'name'] || '';
                form.address.value = f[PREFIX + 'address'] || '';
                form.city.value = f[PREFIX + 'city'] || '';
                form.state.value = f[PREFIX + 'state'] || '';
                form.zip.value = f[PREFIX + 'zip'] || '';
                form.phone.value = '';
                form.email.value = '';
                form.hidden = false;
                showKioskStatus('<p>Check each step. Fix anything that is wrong.</p>');
                showStep(1);
            }} catch (err) {{
                showKioskStatus('<p>Scan failed. Try again or skip.</p>');
            }}
        }}
        async function kioskConfirm(ev) {{
            if (ev) ev.preventDefault();
            const form = document.getElementById('kioskConfirm');
            const phone = String(form.phone.value || '').replace(/[^0-9]/g, '').slice(-10);
            const email = String(form.email.value || '').trim();
            if (form.phone.value && phone.length !== 10) {{ showStep(2); showKioskStatus('<p>Enter a 10-digit mobile number.</p>'); return; }}
            if (email && !/^[^@ ]+@[^@ ]+[.][^@ ]+$/.test(email)) {{ showKioskStatus('<p>Check the email address.</p>'); return; }}
            const fields = {{}};
            fields[PREFIX + 'name'] = form.name.value.trim();
            fields[PREFIX + 'address'] = form.address.value.trim();
            fields[PREFIX + 'city'] = form.city.value.trim();
            fields[PREFIX + 'state'] = form.state.value.trim();
            fields[PREFIX + 'zip'] = form.zip.value.trim();
            if (phone) fields[PREFIX + 'phone'] = phone;
            if (email) fields[PREFIX + 'email'] = email;
            showKioskStatus('<p>Saving…</p>');
            try {{
                const r = await fetch('/api/portal/kiosk-id-confirm', {{
                    method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{ scan_token: kioskScanToken, fields }})
                }});
                const d = await r.json();
                if (!d.success) {{ showKioskStatus('<p>' + esc(d.error || 'Could not save. Ask staff for help.') + '</p>'); return; }}
                kioskScanToken = '';
                form.reset();
                showKioskStatus('<p>Saved. Opening your paperwork…</p>');
                setTimeout(revealSigning, 500);
            }} catch (err) {{
                showKioskStatus('<p>Network error. Ask staff for help.</p>');
            }}
        }}
        document.addEventListener('DOMContentLoaded', function () {{
            const mount = document.getElementById('docuseal-mount');
            if (mount) mount.classList.add('waiting');
            const input = document.getElementById('kioskIdFile');
            if (input) input.addEventListener('change', function () {{ kioskScanFile(input.files && input.files[0]); input.value = ''; }});
            const skip = document.getElementById('kioskSkip');
            if (skip) skip.addEventListener('click', revealSigning);
            const form = document.getElementById('kioskConfirm');
            if (form) {{
                form.addEventListener('submit', kioskConfirm);
                form.querySelectorAll('[data-next]').forEach(btn => btn.addEventListener('click', () => showStep(btn.getAttribute('data-next'))));
            }}
        }});
    </script>
"""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <meta name="robots" content="noindex, nofollow">
    <meta name="theme-color" content="#0b0f19">
    <title>Shamrock Bail Bonds — Sign paperwork</title>
    <script src="{origin}/js/form.js" defer></script>
    <style>
        :root {{ --bg:#0b0f19; --card:#151c2c; --accent:#22c55e; --text:#f8fafc; --muted:#94a3b8; }}
        * {{ box-sizing:border-box; -webkit-tap-highlight-color:transparent; }}
        html, body {{ margin:0; min-height:100%; background:var(--bg); color:var(--text);
            font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; }}
        .bar {{ padding:calc(12px + env(safe-area-inset-top)) 16px 12px;
            display:flex; justify-content:space-between; align-items:center; gap:10px;
            border-bottom:1px solid rgba(255,255,255,.08); }}
        .brand {{ color:var(--accent); font-weight:800; text-decoration:none; }}
        .help {{ color:var(--accent); font-weight:600; text-decoration:none; min-height:44px; display:inline-flex; align-items:center; }}
        .intro {{ max-width:720px; margin:0 auto; padding:16px 16px 8px; }}
        .intro h1 {{ margin:0 0 6px; font-size:1.35rem; }}
        .intro p {{ margin:0 0 6px; color:var(--muted); line-height:1.45; }}
        .pill {{ display:inline-block; background:rgba(34,197,94,.16); color:var(--accent);
            border-radius:999px; padding:4px 10px; font-size:12px; font-weight:700; margin-bottom:8px; }}
        #docuseal-mount, docuseal-form {{ display:block; min-height:70dvh; width:100%; background:#fff; }}
        .foot {{ text-align:center; padding:16px; color:var(--muted); font-size:13px; }}
        .foot a {{ color:var(--accent); }}
    </style>
</head>
<body>
    <div class="bar">
        <a class="brand" href="/">Shamrock Bail Bonds</a>
        <a class="help" href="tel:+12393322245">(239) 332-2245</a>
    </div>
    <div class="intro">
        <span class="pill">{html_lib.escape(label)}</span>
        <h1>{safe_headline}</h1>
        <p>{safe_who}</p>
        <p>{case_line}{(' · ' + safe_name) if safe_name else ''}</p>
        <p>{safe_hint}</p>
    </div>
    {kiosk_panel}
    <div id="docuseal-mount"></div>
    <p class="foot">Questions? <a href="tel:+12393322245">(239) 332-2245</a></p>
    <script>
        const CFG = {cfg_json};
        function mountForm() {{
            const mount = document.getElementById('docuseal-mount');
            if (!mount) return;
            mount.innerHTML = '';
            const iframe = document.createElement('iframe');
            let src = CFG['data-src'] || '';
            if (src && !src.startsWith('http')) {{
                src = 'https://sign.shamrockbailbonds.biz' + (src.startsWith('/') ? src : '/' + src);
            }}
            iframe.src = src;
            iframe.id = 'embeddedDocuSeal';
            iframe.style.width = '100%';
            iframe.style.minHeight = '85vh';
            iframe.style.border = 'none';
            iframe.style.borderRadius = '12px';
            iframe.style.background = '#ffffff';
            iframe.setAttribute('allow', 'camera; microphone; geolocation');
            mount.appendChild(iframe);
            window.addEventListener('message', function (e) {{
                if (e.data && (e.data.event === 'completed' || e.data.type === 'docuseal:completed')) {{
                    window.location.href = {json.dumps(completed_redirect)} || CFG['data-completed-redirect-url'] || '/done';
                }}
            }});
        }}
        if (!{str(show_kiosk_scan).lower()}) {{
            if (document.readyState === 'loading') {{
                document.addEventListener('DOMContentLoaded', function () {{ setTimeout(mountForm, 0); }});
            }} else {{
                setTimeout(mountForm, 0);
            }}
        }}
    </script>
</body>
</html>"""


async def _redirect_to_party_sign(
    packet_id: str,
    role: Optional[str] = None,
    *,
    raw_redirect: bool = False,
    kiosk: bool = False,
):
    """Branded embed by default; ?raw=1 302s to the live /s/{{slug}}."""
    from fastapi.responses import RedirectResponse
    from dashboard.services.paperwork_signers import (
        party_signers_from_packet,
        pick_party,
    )

    packets = get_collection("paperwork_packets")
    doc = None
    try:
        doc = await packets.find_one(
            {
                "packet_id": packet_id,
                "voided": {"$ne": True},
                "status": {"$nin": ["voided", "cancelled", "canceled"]},
            }
        )
    except Exception:
        doc = None
    if not doc or _packet_voided(doc):
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:sans-serif;background:#0b0f19;color:#f8fafc;"
            "padding:32px;text-align:center'><h1>Link not found</h1>"
            "<p>This signing link is expired or invalid. Call (239) 332-2245.</p></body></html>",
            status_code=404,
        )
    parties = party_signers_from_packet(doc)
    chosen = pick_party(parties, role=role)
    url = ""
    if not _signer_url_blocked(chosen):
        url = (chosen or {}).get("sign_url") or _extract_signing_link_from_packet(doc, role=role)
    if not url:
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:sans-serif;background:#0b0f19;color:#f8fafc;"
            "padding:32px;text-align:center'><h1>Signature not ready</h1>"
            "<p>Ask your bond agent to resend the paperwork. (239) 332-2245.</p></body></html>",
            status_code=404,
        )
    if raw_redirect:
        return RedirectResponse(url=url, status_code=302)
    defendant = str(doc.get("defendant_name") or doc.get("Defendant_Name") or "")
    return HTMLResponse(
        content=_branded_sign_page(
            sign_url=url,
            role=(chosen or {}).get("role") or role or "",
            party_name=(chosen or {}).get("name") or "",
            defendant_name=defendant,
            packet_id=packet_id,
            kiosk=kiosk,
        )
    )


# id-upload is a separate document so the normal portal (PIN, signing link,
# DocuSeal embed) is not sent to the browser at all.
ID_UPLOAD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <meta name="robots" content="noindex, nofollow">
    <meta name="theme-color" content="#0b0f19">
    <title>Shamrock Bail Bonds — Upload ID</title>
    <style>
        :root { --bg:#0b0f19; --card:#151c2c; --accent:#22c55e; --text:#f8fafc; --muted:#94a3b8; }
        * { box-sizing: border-box; }
        body { margin:0; min-height:100dvh; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
            background:var(--bg); color:var(--text); padding:24px 16px; }
        .card { max-width:440px; margin:24px auto; background:var(--card); border-radius:16px; padding:24px 20px;
            border:1px solid rgba(255,255,255,.08); text-align:center; }
        h1 { font-size:22px; margin:0 0 8px; }
        p { color:var(--muted); line-height:1.5; margin:0 0 14px; }
        label.drop { display:block; border:2px dashed #3b82f6; border-radius:12px; padding:26px 16px; cursor:pointer;
            background:rgba(59,130,246,.06); }
        input[type=file] { display:block; width:100%; margin-top:12px; color:var(--muted); }
        button { width:100%; margin-top:14px; min-height:52px; border:0; border-radius:12px; background:var(--accent);
            color:#052e16; font-weight:800; font-size:16px; cursor:pointer; }
        button:disabled { opacity:.55; cursor:wait; }
        .status { margin-top:14px; font-size:14px; line-height:1.45; }
        .status.error { color:#f87171; }
        .status.ok { color:var(--accent); }
        a { color:var(--accent); }
    </style>
</head>
<body>
    <main class="card" id="id-upload-step" data-launch-mode="id-upload">
        <h1>Upload your ID</h1>
        <p>Photograph the front of your driver license, state ID, or passport. A PDF of that page is accepted. A file is saved only when a name can be read.</p>
        <form id="idUploadForm">
            <label class="drop">Choose a photo or PDF
                <input id="idImage" name="id_image" type="file" accept="image/*,application/pdf" required>
            </label>
            <button type="submit" id="idUploadBtn">Upload ID</button>
        </form>
        <p id="idUploadStatus" class="status" role="status"></p>
        <p><a href="tel:+12393322245">Call (239) 332-2245</a></p>
    </main>
    <script>
        (function () {
            var params = new URLSearchParams(window.location.search);
            var token = params.get('st') || params.get('token') || params.get('session_token') || '';
            var form = document.getElementById('idUploadForm');
            var statusEl = document.getElementById('idUploadStatus');
            var button = document.getElementById('idUploadBtn');
            var input = document.getElementById('idImage');
            function show(kind, text) {
                statusEl.className = 'status ' + (kind || '');
                statusEl.textContent = text;
            }
            if (!token) {
                input.disabled = true;
                button.disabled = true;
                show('error', 'This link is missing a session. Call the office for a new link.');
                return;
            }
            form.addEventListener('submit', async function (ev) {
                ev.preventDefault();
                var file = input.files && input.files[0];
                if (!file) { show('error', 'Choose a photo first.'); return; }
                button.disabled = true;
                show('', 'Uploading…');
                try {
                    var body = new FormData();
                    body.append('id_image', file);
                    var response = await fetch('/api/portal/id-upload?st=' + encodeURIComponent(token), {
                        method: 'POST',
                        body: body
                    });
                    var data = {};
                    try { data = await response.json(); } catch (e) { data = {}; }
                    if (!response.ok || !data.saved) {
                        var msg = 'That upload was not accepted. Call the office if this keeps happening.';
                        if (data.error === 'scan_unreadable' || data.error === 'scan_failed') {
                            msg = 'We could not read a name from that file. Upload a photo of the ID.';
                        }
                        show('error', msg);
                        button.disabled = false;
                        return;
                    }
                    input.value = '';
                    show('ok', 'Saved. You can upload another photo if you have one.');
                    button.disabled = false;
                } catch (err) {
                    show('error', 'Network error. Try again.');
                    button.disabled = false;
                }
            });
        })();
    </script>
</body>
</html>"""


@portal_page_router.get("/sign/{packet_id}")
@portal_page_router.get("/sign/{packet_id}/{role}")
async def public_sign_redirect(request: Request, packet_id: str, role: Optional[str] = None):
    """Branded Shamrock embed of the party's /s/{slug}. ?raw=1 keeps a 302.

    mode=id-upload never looks up a signing URL.
    """
    if _launch_mode(request) == _ID_UPLOAD_MODE:
        return HTMLResponse(content=ID_UPLOAD_HTML, headers={"Cache-Control": "no-store"})
    raw = (request.query_params.get("raw") or "").strip() in ("1", "true", "yes")
    kiosk = _in_person_launch(request)
    return await _redirect_to_party_sign(packet_id, role, raw_redirect=raw, kiosk=kiosk)


def _is_paperwork_host(request: Request) -> bool:
    host = (request.headers.get("host") or request.url.hostname or "").lower().split(":")[0]
    return (
        "paperwork.shamrockbailbonds.biz" in host
        or host.startswith("paperwork.")
        or host == "paperwork.localhost"
    )


@portal_page_router.api_route("/kiosk", response_class=HTMLResponse, methods=["GET", "HEAD"])
async def kiosk_ready_page():
    """Neutral kiosk home: no client data. Idle resets and /done?kiosk=1 land here."""
    return HTMLResponse(content=KIOSK_READY_HTML, headers={"Cache-Control": "no-store"})


@pin_portal_router.options("/client-error")
async def client_error_preflight(request: Request):
    """CORS preflight for zero-PII portal and Netlify embed error beacons."""
    from dashboard.services.client_error_monitor import is_allowed_beacon_origin

    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin and not is_allowed_beacon_origin(origin):
        return JSONResponse({"ok": False, "error": "origin_not_allowed"}, status_code=403)
    headers = {"Cache-Control": "no-store"}
    if origin:
        headers.update({
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        })
    return Response(status_code=204, headers=headers)


@pin_portal_router.post("/client-error")
async def ingest_client_error(request: Request):
    """Receive strictly sanitized, zero-PII client-side errors from portal & embeds."""
    from dashboard.services.client_error_monitor import (
        MAX_BODY_BYTES,
        check_ip_rate_limit,
        is_allowed_beacon_origin,
        record_client_error,
    )

    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin and not is_allowed_beacon_origin(origin):
        return JSONResponse({"ok": False, "error": "origin_not_allowed"}, status_code=403)

    cors_headers: Dict[str, str] = {"Cache-Control": "no-store"}
    if origin:
        cors_headers.update({
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        })

    raw_body = await request.body()
    if len(raw_body) > MAX_BODY_BYTES:
        return JSONResponse(
            {"ok": False, "error": "payload_too_large"},
            status_code=413,
            headers=cors_headers,
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "invalid_json"},
            status_code=400,
            headers=cors_headers,
        )

    if not isinstance(payload, dict):
        return JSONResponse(
            {"ok": False, "error": "invalid_payload"},
            status_code=400,
            headers=cors_headers,
        )

    client_ip = (
        (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        or (request.client.host if request.client else "")
        or "unknown"
    )
    if not check_ip_rate_limit(client_ip):
        return JSONResponse(
            {"ok": False, "error": "rate_limited"},
            status_code=429,
            headers=cors_headers,
        )

    record = await record_client_error(
        get_collection("error_log"),
        payload,
        user_agent=request.headers.get("user-agent") or "",
        origin=origin,
    )
    return JSONResponse(
        {"ok": True, "fingerprint": record["fingerprint"]},
        status_code=202,
        headers=cors_headers,
    )


@portal_page_router.api_route("/", response_class=HTMLResponse, methods=["GET", "HEAD"])
@portal_page_router.api_route("/done", response_class=HTMLResponse, methods=["GET", "HEAD"])
@portal_page_router.api_route("/paperwork", response_class=HTMLResponse, methods=["GET", "HEAD"])
@pin_portal_router.api_route("/portal-ui", response_class=HTMLResponse, methods=["GET", "HEAD"])
@pin_portal_router.api_route("/done", response_class=HTMLResponse, methods=["GET", "HEAD"])
async def get_portal_ui(request: Request):
    """
    Render lightweight mobile PWA UI for paperwork.shamrockbailbonds.biz
    and /done completion page.

    Host separation:
      - paperwork.*  → indemnitor portal at /
      - leads.* / IP → staff CRM (handled by main.index; this handler must not steal it)
    """
    path = request.url.path or "/"
    # Never hijack staff CRM root on leads host
    if path == "/" and not _is_paperwork_host(request):
        from fastapi.responses import FileResponse
        import os as _os
        dashboard_dir = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        return FileResponse(_os.path.join(dashboard_dir, "index.html"))

    if _launch_mode(request) == _ID_UPLOAD_MODE:
        return HTMLResponse(content=ID_UPLOAD_HTML, headers={"Cache-Control": "no-store"})

    if path.endswith("/done"):
        from dashboard.services.paperwork_done import load_done_state, render_done_page

        # Identity of the packet only. Amount, premium, and pay URL query
        # values are ignored; the invoice is loaded from the bond.
        packet_id = (request.query_params.get("packet_id") or "").strip()
        role = (request.query_params.get("role") or "").strip()
        kiosk_done = (request.query_params.get("kiosk") or "").strip().lower() in ("1", "true", "yes")
        try:
            done_state = await load_done_state(packet_id, role)
        except Exception:
            logger.warning("[portal] done state failed closed")
            done_state = {"loaded": False}
        html_done = render_done_page(done_state, kiosk=kiosk_done)
        return HTMLResponse(content=html_done, headers={"Cache-Control": "no-store"})
    html = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <!-- Allow pinch-zoom for form review; Apple Pencil signatures need full touch surface -->
    <meta name="viewport" content="width=device-width, initial-scale=1, minimum-scale=1, maximum-scale=5, viewport-fit=cover">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
    <meta name="apple-mobile-web-app-title" content="Shamrock Sign">
    <meta name="mobile-web-app-capable" content="yes">
    <meta name="theme-color" content="#0b0f19">
    <meta name="format-detection" content="telephone=yes">
    <title>Shamrock Bail Bonds — Official E-Sign Paperwork Portal</title>
    <script src="https://sign.shamrockbailbonds.biz/js/form.js" defer></script>
    <style>
        :root {
            --bg: #0b0f19;
            --card: #151c2c;
            --accent: #22c55e;
            --accent-hover: #16a34a;
            --text: #f8fafc;
            --muted: #94a3b8;
            --border: rgba(255, 255, 255, 0.08);
            --emerald-glow: rgba(34, 197, 94, 0.2);
            --safe-t: env(safe-area-inset-top, 0px);
            --safe-b: env(safe-area-inset-bottom, 0px);
            --safe-l: env(safe-area-inset-left, 0px);
            --safe-r: env(safe-area-inset-right, 0px);
        }
        * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
        html, body { height: 100%; }
        body {
            margin: 0;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            background: var(--bg);
            color: var(--text);
            min-height: 100dvh;
            display: flex;
            flex-direction: column;
            touch-action: manipulation;
            overscroll-behavior-y: contain;
        }
        body.signing-mode { overflow: hidden; }
        body.signing-mode .navbar,
        body.signing-mode footer { display: none; }
        body.signing-mode .container {
            max-width: 100%;
            padding: 0;
            margin: 0;
            flex: 1;
            min-height: 100dvh;
        }
        body.signing-mode #esign-frame {
            margin: 0;
            border-radius: 0;
            border: none;
            min-height: 100dvh;
            display: flex !important;
            flex-direction: column;
        }
        body.signing-mode #docuseal-mount,
        body.signing-mode docuseal-form {
            flex: 1;
            min-height: calc(100dvh - 52px);
            height: calc(100dvh - 52px);
        }
        .navbar {
            background: rgba(21, 28, 44, 0.95);
            backdrop-filter: blur(12px);
            -webkit-backdrop-filter: blur(12px);
            border-bottom: 1px solid var(--border);
            padding: calc(12px + var(--safe-t)) max(16px, var(--safe-r)) 12px max(16px, var(--safe-l));
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 10px;
            position: sticky;
            top: 0;
            z-index: 100;
        }
        .brand {
            display: flex;
            align-items: center;
            gap: 10px;
            font-weight: 700;
            font-size: 17px;
            color: var(--accent);
            text-decoration: none;
        }
        .brand-logo { font-size: 22px; }
        .nav-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
        .call-btn, .mode-btn {
            background: rgba(34, 197, 94, 0.15);
            color: var(--accent);
            border: 1px solid rgba(34, 197, 94, 0.3);
            padding: 10px 14px;
            border-radius: 20px;
            font-size: 13px;
            font-weight: 600;
            text-decoration: none;
            display: inline-flex;
            align-items: center;
            gap: 6px;
            min-height: 44px;
            cursor: pointer;
            font-family: inherit;
        }
        .mode-btn { background: rgba(59,130,246,0.15); color: #93c5fd; border-color: rgba(59,130,246,0.35); }
        .call-btn:hover, .mode-btn:hover { filter: brightness(1.1); }
        .container {
            flex: 1;
            max-width: 960px;
            width: 100%;
            margin: 0 auto;
            padding: 16px max(16px, var(--safe-r)) max(20px, var(--safe-b)) max(16px, var(--safe-l));
        }
        .card {
            background: var(--card);
            border-radius: 16px;
            padding: 24px 20px;
            max-width: 440px;
            margin: 20px auto;
            border: 1px solid var(--border);
            box-shadow: 0 12px 40px rgba(0,0,0,0.5);
            text-align: center;
        }
        h1 { font-size: 20px; margin: 0 0 8px 0; color: var(--text); }
        p { font-size: 14px; color: var(--muted); line-height: 1.5; margin: 0 0 14px 0; }
        .hint { font-size: 12px; color: var(--muted); margin-top: 10px; line-height: 1.4; }
        .tabs {
            display: flex; gap: 8px; margin: 0 auto 14px; max-width: 440px;
        }
        .tab {
            flex: 1; min-height: 44px; border-radius: 10px; border: 1px solid var(--border);
            background: rgba(255,255,255,0.04); color: var(--muted); font-weight: 600; font-size: 13px;
            cursor: pointer; font-family: inherit;
        }
        .tab.active { background: rgba(34,197,94,0.18); color: var(--accent); border-color: rgba(34,197,94,0.4); }
        input, textarea {
            width: 100%;
            padding: 14px;
            margin: 10px 0;
            border-radius: 12px;
            border: 1px solid rgba(255,255,255,0.15);
            background: rgba(0,0,0,0.4);
            color: var(--text);
            font-size: 16px; /* iOS: prevents auto-zoom */
            text-align: center;
            outline: none;
            font-family: inherit;
            touch-action: manipulation;
        }
        textarea { min-height: 72px; text-align: left; resize: vertical; }
        input:focus, textarea:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--emerald-glow); }
        .btn-primary {
            width: 100%;
            padding: 16px;
            background: var(--accent);
            color: #000;
            font-weight: 700;
            border: none;
            border-radius: 12px;
            font-size: 16px;
            cursor: pointer;
            margin-top: 10px;
            min-height: 52px;
            touch-action: manipulation;
            font-family: inherit;
        }
        .btn-primary:active { transform: scale(0.99); }
        .btn-secondary {
            width: 100%; padding: 14px; margin-top: 8px; min-height: 48px;
            background: transparent; color: var(--accent); border: 1px solid rgba(34,197,94,0.4);
            border-radius: 12px; font-weight: 600; font-size: 15px; cursor: pointer; font-family: inherit;
        }
        .status { margin-top: 14px; font-size: 13px; color: var(--muted); line-height: 1.45; }
        .status.error { color: #f87171; }
        .status.success { color: var(--accent); }
        .ipad-banner {
            display: none;
            max-width: 960px; margin: 0 auto 12px; padding: 12px 14px;
            background: rgba(59,130,246,0.12); border: 1px solid rgba(59,130,246,0.35);
            border-radius: 12px; color: #bfdbfe; font-size: 13px; line-height: 1.45; text-align: left;
        }
        .ipad-banner strong { color: #93c5fd; }
        body.in-person .ipad-banner { display: block; }
        
        /* Embedded E-Sign — optimized for Apple Pencil / finger */
        #esign-frame {
            display: none;
            background: #fff;
            border-radius: 16px;
            border: 1px solid var(--border);
            overflow: hidden;
            box-shadow: 0 16px 48px rgba(0,0,0,0.6);
            margin-top: 10px;
            /* Critical for stylus signature capture */
            touch-action: auto;
            -webkit-overflow-scrolling: touch;
        }
        .esign-bar {
            background: #0f172a;
            border-bottom: 1px solid rgba(255,255,255,0.08);
            padding: 10px 14px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            flex-wrap: wrap;
            min-height: 52px;
        }
        .esign-title { font-weight: 700; font-size: 14px; color: var(--accent); display: flex; align-items: center; gap: 8px; }
        .esign-badge { background: rgba(34,197,94,0.15); color: var(--accent); font-size: 12px; padding: 6px 10px; border-radius: 12px; font-weight: 600; }
        .esign-bar-actions { display: flex; gap: 8px; align-items: center; }
        .esign-bar-actions button {
            min-height: 40px; padding: 8px 12px; border-radius: 10px; border: 1px solid rgba(255,255,255,0.15);
            background: rgba(255,255,255,0.06); color: #e2e8f0; font-size: 12px; font-weight: 600; cursor: pointer; font-family: inherit;
        }
        #docuseal-mount {
            width: 100%;
            min-height: min(78vh, 900px);
            background: #fff;
            /* Pen/finger: do not block pointer events */
            touch-action: auto;
            overflow: auto;
            -webkit-overflow-scrolling: touch;
        }
        docuseal-form {
            width: 100%;
            min-height: min(78vh, 900px);
            border: none;
            display: block;
            touch-action: auto;
        }
        /* DocuSeal canvas/signature areas — allow free pen strokes */
        docuseal-form, docuseal-form * {
            -webkit-user-select: none;
            user-select: none;
        }
        .id-scan-dropzone {
            border: 2px dashed #3b82f6;
            border-radius: 12px;
            background: rgba(59, 130, 246, 0.06);
            padding: 26px 18px;
            text-align: center;
            cursor: pointer;
            transition: all 0.2s ease;
            margin-top: 14px;
        }
        .id-scan-dropzone:hover, .id-scan-dropzone.dragover {
            border-color: #60a5fa;
            background: rgba(59, 130, 246, 0.15);
        }
        .id-extracted-card {
            background: linear-gradient(145deg, rgba(16, 185, 129, 0.12), rgba(15, 23, 42, 0.6));
            border: 1px solid rgba(16, 185, 129, 0.45);
            border-radius: 14px;
            padding: 16px;
            margin-top: 12px;
            text-align: left;
            font-size: 13px;
            box-shadow: 0 12px 32px rgba(0, 0, 0, 0.2);
        }
        .id-extracted-actions {
            margin-top: 14px;
            display: flex;
            flex-direction: column;
            gap: 8px;
        }
        .btn-instant-esign {
            background: linear-gradient(135deg, #059669, #10b981) !important;
            color: #fff !important;
            box-shadow: 0 8px 24px rgba(16, 185, 129, 0.28);
            letter-spacing: -0.01em;
        }
        .btn-secondary-ghost {
            background: transparent !important;
            color: #e2e8f0 !important;
            border: 1px solid rgba(148, 163, 184, 0.28) !important;
            font-weight: 600 !important;
        }
        .id-extracted-hint {
            margin: 10px 0 0;
            font-size: 11px;
            color: #64748b;
            line-height: 1.4;
            text-align: center;
        }
        .id-extracted-title {
            color: #34d399;
            font-weight: 700;
            margin-bottom: 8px;
            display: flex;
            align-items: center;
            gap: 6px;
        }
        .id-extracted-row {
            display: flex;
            justify-content: space-between;
            padding: 4px 0;
            color: #e2e8f0;
            border-bottom: 1px dashed rgba(255,255,255,0.1);
        }
        .id-extracted-row:last-child { border-bottom: none; }
        .id-extracted-label { color: #94a3b8; font-weight: 500; }
        footer {
            border-top: 1px solid var(--border);
            padding: 14px max(16px, var(--safe-r)) max(16px, var(--safe-b)) max(16px, var(--safe-l));
            text-align: center;
            font-size: 12px;
            color: var(--muted);
            margin-top: auto;
        }
        /* Phone */
        @media (max-width: 640px) {
            .brand span:last-child { font-size: 15px; }
            .call-btn span:last-child { display: none; }
            .card { margin: 12px auto; padding: 22px 16px; }
            #docuseal-mount, docuseal-form { min-height: 70vh; }
        }
        /* iPad / tablet — in-person signing desk */
        @media (min-width: 768px) {
            .card { max-width: 520px; padding: 32px 28px; }
            h1 { font-size: 24px; }
            p { font-size: 15px; }
            .btn-primary { min-height: 56px; font-size: 17px; }
            .container { max-width: 1100px; padding: 20px 24px; }
            #docuseal-mount, docuseal-form { min-height: min(82vh, 1100px); }
            .esign-title { font-size: 16px; }
        }
        @media (min-width: 1024px) and (pointer: coarse) {
            /* iPad Pro-class with touch */
            .container { max-width: 100%; }
            #docuseal-mount, docuseal-form { min-height: calc(100dvh - 120px); }
        }
        @media (orientation: landscape) and (min-width: 768px) {
            body.signing-mode #docuseal-mount,
            body.signing-mode docuseal-form {
                min-height: calc(100dvh - 48px);
                height: calc(100dvh - 48px);
            }
        }
    </style>
</head>
<body>
    <header class="navbar">
        <a href="/" class="brand">
            <span class="brand-logo">☘️</span>
            <span>Shamrock Paperwork</span>
        </a>
        <div class="nav-actions">
            <button type="button" class="mode-btn" id="btnInPerson" onclick="toggleInPersonMode()" title="Full-screen iPad + Apple Pencil signing">
                ✍️ iPad / In-person
            </button>
            <a href="tel:2393322245" class="call-btn">
                <span>📞</span>
                <span>(239) 332-2245</span>
            </a>
        </div>
    </header>

    <main class="container">
        <div class="ipad-banner" id="ipadBanner">
            <strong>In-person mode (iPad + Apple Pencil):</strong>
            Use the signing link from Write Bond / DocuSeal, or paste it below.
            Hold the iPad in landscape for the largest signature pad. Stylus strokes are captured on the white form area.
        </div>

        <div class="tabs" id="authTabs">
            <button type="button" class="tab active" id="tabScanId" onclick="showAuthTab('scan')">🪪 Step 1: Scan ID / Passport</button>
            <button type="button" class="tab" id="tabPin" onclick="showAuthTab('pin')">📱 Step 2: Phone PIN</button>
            <button type="button" class="tab" id="tabLink" onclick="showAuthTab('link')">🔗 Signing link</button>
        </div>

        <!-- Auth Card: 6-Digit OTP PIN -->
        <div id="auth-card" class="card">
            <!-- Step 1: ID / Passport AI Scan -->
            <div id="panel-scan-id">
                <h1>🪪 Step 1: Scan ID or Passport</h1>
                <p>Snap a photo or upload your Driver's License, State ID, or Passport to verify identity and auto-fill paperwork.</p>
                <div class="id-scan-dropzone" onclick="document.getElementById('portalIdFileInput').click()" ondragover="event.preventDefault()" ondrop="handlePortalIdDrop(event)">
                    <span style="font-size:36px;display:block;margin-bottom:8px">📸</span>
                    <strong>Tap to take photo or drop ID file here</strong>
                    <span style="display:block;font-size:12px;color:var(--muted);margin-top:4px">Supports Driver's License (FL &amp; all US states), State ID, or Passport</span>
                    <input type="file" id="portalIdFileInput" accept="image/*,application/pdf" style="display:none" onchange="handlePortalIdUpload(this)">
                </div>
                <div id="portalIdResult" style="margin-top:12px"></div>
                <button type="button" class="btn-secondary" style="margin-top:12px;width:100%" onclick="showAuthTab('pin')">Skip to Phone PIN →</button>
            </div>

            <div id="panel-pin" style="display:none">
                <h1>☘️ Official E-Sign Portal</h1>
                <p>Enter your phone number to receive a 6-digit PIN (iMessage / text). Works on phone or iPad.</p>
                <div id="step-phone">
                    <input type="tel" id="phoneInput" placeholder="(239) 555-0199" autocomplete="tel" inputmode="tel" enterkeyhint="send">
                    <button type="button" class="btn-primary" onclick="sendPin()">Send Access PIN</button>
                </div>
                <div id="step-pin" style="display:none">
                    <input type="text" id="pinInput" placeholder="6-Digit PIN" maxlength="6" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code" enterkeyhint="go">
                    <button type="button" class="btn-primary" onclick="verifyPin()">Verify &amp; Open Paperwork</button>
                    <button type="button" class="btn-secondary" onclick="resetPinFlow()">Use a different phone</button>
                </div>
            </div>
            <div id="panel-link" style="display:none">
                <h1>✍️ In-person / iPad sign</h1>
                <p>Paste the DocuSeal signing URL from the dashboard (or open a link that already includes <code>?link=</code>).</p>
                <textarea id="linkInput" placeholder="https://sign.shamrockbailbonds.biz/s/..." autocomplete="off"></textarea>
                <button type="button" class="btn-primary" onclick="openLinkFromPaste()">Open packet for signing</button>
                <p class="hint">Staff: after Send DocuSeal, copy the indemnitor sign URL and open it here on the office iPad.</p>
            </div>
            <div id="status" class="status"></div>
        </div>

        <!-- Embedded DocuSeal E-Sign Frame -->
        <div id="esign-frame">
            <div class="esign-bar">
                <div class="esign-title">
                    <span>☘️</span>
                    <span id="esignTitleText">Bond Agreement Packet</span>
                </div>
                <div class="esign-bar-actions">
                    <span class="esign-badge" id="esignBadge">E-Sign</span>
                    <button type="button" onclick="toggleFullscreenSign()" title="Fill the screen for Apple Pencil">⛶ Full screen</button>
                    <button type="button" onclick="exitSigning()" title="Back to PIN / link">← Back</button>
                </div>
            </div>
            <div id="docuseal-mount"></div>
        </div>
    </main>

    <footer>
        ☘️ Shamrock Bail Bonds — 1528 Broadway, Ft. Myers, FL 33901 — Phone · iPad · Apple Pencil ready
    </footer>

    <script>
        let inPerson = false;
        // Client data lives in page memory only — never localStorage (a shared
        // office tablet must not keep the last client's phone or ID).
        const SELF_SERVE_PREFILL = false;
        const WALK_IN_INTAKE_PROOF = "";
        const portalMem = { phone: '', sessionToken: '', pendingIdFile: null, signingLink: '', signingOpts: null, role: '', scanId: '', mode: '', caseId: '' };
        const portalHints = { role: '', caseId: '', mode: '', attribution: {} };
        const PORTAL_ATTR_KEYS = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term', 'gclid', 'fbclid', 'msclkid', 'wbraid', 'gbraid', 'landing_page', 'landing_county', 'source'];
        function capturePortalAttribution(params) {
            let stored = {};
            try {
                const raw = sessionStorage.getItem('sl_portal_attribution');
                if (raw) stored = JSON.parse(raw) || {};
            } catch (e) { stored = {}; }
            const merged = Object.assign({}, stored);
            for (let i = 0; i < PORTAL_ATTR_KEYS.length; i++) {
                const k = PORTAL_ATTR_KEYS[i];
                const v = params.get(k);
                if (!v) continue;
                const clean = String(v).replace(/[\\u0000-\\u001f\\u007f]/g, '').trim().slice(0, 128);
                if (!clean || /[^\\s@]+@[^\\s@]+\\.[^\\s@]+/.test(clean) || /\\b\\d{3}-\\d{2}-\\d{4}\\b/.test(clean)) continue;
                if ((k === 'landing_page' || k === 'landing_county') && merged[k]) continue;
                merged[k] = clean;
            }
            portalHints.attribution = merged;
            try {
                if (Object.keys(merged).length > 0) {
                    sessionStorage.setItem('sl_portal_attribution', JSON.stringify(merged));
                }
            } catch (e) {}
        }
        (function initClientErrorBeacon() {
            let sentCount = 0;
            const MAX_REPORTS = 5;
            function cleanMsg(raw) {
                return String(raw || 'Client error')
                    .replace(/https?:\\/\\/[^\\s]+/g, function (u) { return u.split('?')[0].split('#')[0]; })
                    .replace(/[^\\s@]+@[^\\s@]+\\.[^\\s@]+/g, '[EMAIL]')
                    .replace(/\\b\\d{3}-\\d{2}-\\d{4}\\b/g, '[SSN]')
                    .replace(/\\b\\d{10,15}\\b/g, '[PHONE]')
                    .replace(/[\\u0000-\\u001f\\u007f]/g, ' ')
                    .trim()
                    .slice(0, 220);
            }
            window.__slReportClientError = function (errorType, message, stage, src, line, col) {
                try {
                    if (sentCount >= MAX_REPORTS) return;
                    sentCount += 1;
                    const body = JSON.stringify({
                        surface: 'pin_portal',
                        error_type: String(errorType || 'onerror'),
                        message: cleanMsg(message),
                        source_file: cleanMsg(src || ''),
                        lineno: Number(line) || 0,
                        colno: Number(col) || 0,
                        path: (window.location && window.location.pathname) || '/',
                        stage: cleanMsg(stage || ''),
                    });
                    if (navigator.sendBeacon) {
                        const ok = navigator.sendBeacon('/api/portal/client-error', new Blob([body], { type: 'text/plain;charset=UTF-8' }));
                        if (ok) return;
                    }
                    fetch('/api/portal/client-error', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: body,
                        keepalive: true,
                    }).catch(function () {});
                } catch (e) {}
            };
            window.addEventListener('error', function (ev) {
                window.__slReportClientError('onerror', (ev && ev.message) || 'Script error', 'window', ev && ev.filename, ev && ev.lineno, ev && ev.colno);
            });
            window.addEventListener('unhandledrejection', function (ev) {
                const reason = ev && ev.reason;
                const msg = (reason && reason.message) ? reason.message : String(reason || 'Unhandled promise rejection');
                window.__slReportClientError('unhandledrejection', msg, 'promise');
            });
        })();
        try { ['sl_portal_phone', 'sl_indemnitor_scanned_profile', 'sl_portal_in_person'].forEach(k => localStorage.removeItem(k)); } catch (e) {}

        function isTabletOrTouch() {
            return window.matchMedia('(pointer: coarse)').matches || Math.min(screen.width, screen.height) >= 768;
        }

        function toggleInPersonMode(force) {
            inPerson = typeof force === 'boolean' ? force : !inPerson;
            document.body.classList.toggle('in-person', inPerson);
            const btn = document.getElementById('btnInPerson');
            if (btn) btn.textContent = inPerson ? '✓ In-person on' : '✍️ iPad / In-person';
            if (inPerson) showAuthTab('link');
            try { sessionStorage.setItem('sl_portal_in_person', inPerson ? '1' : '0'); } catch (e) {}
        }

        function showAuthTab(which) {
            const scan = document.getElementById('panel-scan-id');
            const pin = document.getElementById('panel-pin');
            const link = document.getElementById('panel-link');
            const tabScan = document.getElementById('tabScanId');
            const tabPin = document.getElementById('tabPin');
            const tabLink = document.getElementById('tabLink');

            if (scan) scan.style.display = which === 'scan' ? 'block' : 'none';
            if (pin) pin.style.display = which === 'pin' ? 'block' : 'none';
            if (link) link.style.display = which === 'link' ? 'block' : 'none';

            if (tabScan) tabScan.classList.toggle('active', which === 'scan');
            if (tabPin) tabPin.classList.toggle('active', which === 'pin');
            if (tabLink) tabLink.classList.toggle('active', which === 'link');
        }

        function handlePortalIdDrop(e) {
            e.preventDefault();
            e.stopPropagation();
            const files = e.dataTransfer?.files;
            if (files && files.length > 0) processPortalIdScan(files[0]);
        }

        function handlePortalIdUpload(input) {
            if (input.files && input.files.length > 0) processPortalIdScan(input.files[0]);
        }

        function escHtml(s) {
            return String(s == null ? '' : s)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function ensurePhoneSheet() {
            let sheet = document.getElementById('slPhoneSheet');
            if (sheet) return sheet;
            sheet = document.createElement('div');
            sheet.id = 'slPhoneSheet';
            sheet.setAttribute('role', 'dialog');
            sheet.setAttribute('aria-modal', 'true');
            sheet.setAttribute('aria-labelledby', 'slPhoneSheetTitle');
            sheet.innerHTML = `
              <div class="sl-phone-sheet-backdrop" data-close="1"></div>
              <div class="sl-phone-sheet-card">
                <div class="sl-phone-sheet-accent"></div>
                <h3 id="slPhoneSheetTitle">Confirm mobile number</h3>
                <p class="sl-phone-sheet-sub">We use this only to secure your signing session. 10-digit US number.</p>
                <label class="sl-phone-label" for="slPhoneSheetInput">Mobile phone</label>
                <input id="slPhoneSheetInput" type="tel" inputmode="numeric" autocomplete="tel"
                       placeholder="(239) 555-0100" maxlength="16" />
                <p id="slPhoneSheetErr" class="sl-phone-err" hidden></p>
                <div class="sl-phone-sheet-actions">
                  <button type="button" class="sl-phone-btn ghost" data-close="1">Cancel</button>
                  <button type="button" class="sl-phone-btn primary" id="slPhoneSheetContinue">Continue to sign</button>
                </div>
              </div>`;
            document.body.appendChild(sheet);
            if (!document.getElementById('slPhoneSheetStyles')) {
                const st = document.createElement('style');
                st.id = 'slPhoneSheetStyles';
                st.textContent = `
                  #slPhoneSheet{display:none;position:fixed;inset:0;z-index:10050;align-items:flex-end;justify-content:center}
                  #slPhoneSheet.open{display:flex}
                  .sl-phone-sheet-backdrop{position:absolute;inset:0;background:rgba(2,6,23,.72);backdrop-filter:blur(8px)}
                  .sl-phone-sheet-card{position:relative;width:min(440px,100%);margin:0;background:linear-gradient(180deg,#1e293b 0%,#0f172a 100%);
                    border:1px solid rgba(148,163,184,.18);border-radius:20px 20px 0 0;padding:24px 22px 28px;
                    box-shadow:0 -24px 60px rgba(0,0,0,.45);animation:slSheetUp .28s cubic-bezier(.16,1,.3,1)}
                  @media(min-width:640px){#slPhoneSheet{align-items:center}
                    .sl-phone-sheet-card{border-radius:18px;margin:16px;animation:slSheetIn .28s cubic-bezier(.16,1,.3,1)}}
                  @keyframes slSheetUp{from{transform:translateY(24px);opacity:0}to{transform:none;opacity:1}}
                  @keyframes slSheetIn{from{transform:translateY(12px) scale(.98);opacity:0}to{transform:none;opacity:1}}
                  .sl-phone-sheet-accent{height:3px;width:48px;border-radius:999px;background:linear-gradient(90deg,#10b981,#34d399);
                    margin:0 auto 16px}
                  #slPhoneSheet h3{margin:0 0 6px;font-size:1.15rem;font-weight:700;color:#f8fafc;text-align:center;letter-spacing:-.02em}
                  .sl-phone-sheet-sub{margin:0 0 18px;font-size:.85rem;color:#94a3b8;text-align:center;line-height:1.45}
                  .sl-phone-label{display:block;font-size:.72rem;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:#64748b;margin-bottom:6px}
                  #slPhoneSheetInput{width:100%;box-sizing:border-box;padding:14px 16px;border-radius:12px;border:1px solid rgba(148,163,184,.25);
                    background:#0f172a;color:#f1f5f9;font-size:1.1rem;letter-spacing:.04em;outline:none;transition:border .15s,box-shadow .15s}
                  #slPhoneSheetInput:focus{border-color:#10b981;box-shadow:0 0 0 3px rgba(16,185,129,.2)}
                  .sl-phone-err{margin:8px 0 0;font-size:.8rem;color:#f87171}
                  .sl-phone-sheet-actions{display:flex;gap:10px;margin-top:18px}
                  .sl-phone-btn{flex:1;min-height:48px;border-radius:12px;font-weight:700;font-size:.92rem;cursor:pointer;border:none;transition:transform .12s,background .15s}
                  .sl-phone-btn:active{transform:scale(.98)}
                  .sl-phone-btn.ghost{background:transparent;border:1px solid rgba(148,163,184,.25);color:#e2e8f0}
                  .sl-phone-btn.primary{background:linear-gradient(135deg,#059669,#10b981);color:#fff;box-shadow:0 8px 24px rgba(16,185,129,.28)}
                  .sl-phone-btn.primary:disabled{opacity:.55;cursor:wait;box-shadow:none}
                `;
                document.head.appendChild(st);
            }
            sheet.addEventListener('click', (e) => {
                if (e.target && e.target.getAttribute('data-close') === '1') closePhoneSheet(null);
            });
            return sheet;
        }

        function closePhoneSheet(value) {
            const sheet = document.getElementById('slPhoneSheet');
            if (sheet) sheet.classList.remove('open');
            if (window._slPhoneResolve) {
                const r = window._slPhoneResolve;
                window._slPhoneResolve = null;
                r(value);
            }
        }

        function askPhoneNumber() {
            return new Promise((resolve) => {
                const sheet = ensurePhoneSheet();
                window._slPhoneResolve = resolve;
                const input = document.getElementById('slPhoneSheetInput');
                const err = document.getElementById('slPhoneSheetErr');
                const go = document.getElementById('slPhoneSheetContinue');
                if (err) { err.hidden = true; err.textContent = ''; }
                if (input) input.value = portalMem.phone || '';
                const submit = () => {
                    const digits = String(input.value || '').replace(/[^0-9]/g, '').slice(-10);
                    if (digits.length !== 10) {
                        if (err) { err.hidden = false; err.textContent = 'Enter a valid 10-digit mobile number.'; }
                        input.focus();
                        return;
                    }
                    portalMem.phone = digits;  // memory only (privacy, 2026-09-27)
                    closePhoneSheet(digits);
                };
                go.onclick = submit;
                input.onkeydown = (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); submit(); } };
                sheet.classList.add('open');
                setTimeout(() => input && input.focus(), 50);
            });
        }

        // Public Step-1 ID scan (2026-09-27): the photo stays in memory until the
        // phone is verified by PIN, then goes to the PIN-scoped /api/portal/id-ocr
        // (the old staff-only /api/id scan route returned 401 here).
        async function processPortalIdScan(file) {
            const resEl = document.getElementById('portalIdResult');
            if (!resEl || !file) return;
            if (!portalMem.sessionToken) {
                portalMem.pendingIdFile = file;
                resEl.innerHTML = `<div class="status success" style="display:block">📷 ID photo ready. Verify your phone with a one-time PIN — we read your ID right after.</div>
                    <div class="id-extracted-actions"><button type="button" class="btn-primary" id="btnProceedPin">Continue with secure PIN →</button></div>`;
                const btnPin = document.getElementById('btnProceedPin');
                if (btnPin) btnPin.addEventListener('click', () => showAuthTab('pin'));
                return;
            }
            await scanIdWithSession(file);
        }

        async function scanIdWithSession(file) {
            showAuthTab('scan');
            const resEl = document.getElementById('portalIdResult');
            resEl.innerHTML = '<div class="status" style="display:block">📷 Reading your ID securely…</div>';
            try {
                const formData = new FormData();
                formData.append('file', file);
                formData.append('session_token', portalMem.sessionToken);
                const r = await fetch('/api/portal/id-ocr', { method: 'POST', body: formData });
                const d = await r.json();
                portalMem.pendingIdFile = null;
                if (!d.success || !d.extracted) {
                    if (window.__slReportClientError) window.__slReportClientError('camera_error', d.error || 'ID OCR rejected', 'id_ocr');
                    resEl.innerHTML = `<div class="status error" style="display:block">❌ ${escHtml(d.error || 'Could not read ID photo. Try a clearer photo.')}</div>`;
                    return;
                }
                portalMem.role = d.role || 'indemnitor';
                portalMem.scanId = d.scan_id || '';
                renderPortalConfirm(d.extracted, d.portrait_jpeg_b64 || '');
            } catch (err) {
                if (window.__slReportClientError) window.__slReportClientError('camera_error', err && err.message ? err.message : 'ID scan network error', 'id_ocr');
                resEl.innerHTML = `<div class="status error" style="display:block">❌ ID scan error: ${escHtml(err.message)}</div>`;
            }
        }

        // Confirm order: name/address → phone → email.
        function renderPortalConfirm(ext, portrait) {
            const resEl = document.getElementById('portalIdResult');
            const initRole = portalMem.role || 'indemnitor';
            const extra = `
                        <input name="dob" placeholder="Date of birth" value="${escHtml(ext.dob || '')}">
                        <input name="dl" placeholder="ID number" value="${escHtml(ext.dl_number || '')}">
                        <input name="dl_state" placeholder="ID issuing state" maxlength="2" value="${escHtml(ext.dl_state || ext.issuing_state || '')}">
                        <input name="expiration" placeholder="ID expiration" value="${escHtml(ext.expiration_date || '')}">
                        <input name="sex" placeholder="Sex" maxlength="1" value="${escHtml(ext.sex || '')}">
                        <input name="relationship" placeholder="Relationship to defendant (cosigners)" value="">
                        <input name="employer" placeholder="Employer" value="">
                        <input name="employer_phone" type="tel" inputmode="numeric" placeholder="Employer phone" value="">`;
            resEl.innerHTML = `
                <form id="portalConfirm" class="id-extracted-card" autocomplete="off">
                    <div class="id-extracted-title">Check your details</div>
                    ${portrait ? `<img alt="ID portrait" src="data:image/jpeg;base64,${portrait}" style="width:72px;height:90px;object-fit:cover;border-radius:6px;margin-bottom:8px">` : ''}
                    <div data-step="1">
                        <p class="id-extracted-hint"><strong>1.</strong> Choose your role &amp; confirm your ID details</p>
                        <select name="role" style="width:100%;padding:12px;margin:8px 0;border-radius:10px;border:1px solid rgba(255,255,255,0.15);background:rgba(0,0,0,0.4);color:var(--text);font-size:15px">
                            <option value="indemnitor" ${initRole === 'indemnitor' ? 'selected' : ''}>Cosigner / Indemnitor</option>
                            <option value="coindemnitor" ${initRole === 'coindemnitor' ? 'selected' : ''}>Co-Indemnitor</option>
                            <option value="defendant" ${initRole === 'defendant' ? 'selected' : ''}>Defendant</option>
                        </select>
                        <input name="name" placeholder="Full name" value="${escHtml(ext.full_name || '')}">
                        <input name="address" placeholder="Street address" value="${escHtml(ext.address || '')}">
                        <input name="city" placeholder="City" value="${escHtml(ext.city || '')}">
                        <input name="state" placeholder="State" maxlength="3" value="${escHtml(ext.state || '')}">
                        <input name="zip" placeholder="ZIP" inputmode="numeric" value="${escHtml(ext.zip || '')}">
                        ${extra}
                        <button type="button" class="btn-primary" data-next="2">Yes, that's right</button>
                    </div>
                    <div data-step="2" hidden>
                        <p class="id-extracted-hint"><strong>2.</strong> Best mobile number</p>
                        <input name="phone" type="tel" inputmode="numeric" placeholder="(239) 555-0100" value="${escHtml(portalMem.phone || '')}">
                        <button type="button" class="btn-primary" data-next="3">Next</button>
                    </div>
                    <div data-step="3" hidden>
                        <p class="id-extracted-hint"><strong>3.</strong> Best email &amp; live selfie verification</p>
                        <input name="email" type="email" inputmode="email" placeholder="you@example.com">
                        <label class="id-scan-dropzone" style="display:block;padding:14px;margin:10px 0">
                            <span style="font-size:22px;display:block">🤳 Take a quick selfie</span>
                            <span id="portalSelfieStatus" style="display:block;font-size:12px;color:var(--muted);margin-top:4px">Tap to open front camera</span>
                            <input type="file" name="selfie" id="portalSelfieInput" accept="image/*" capture="user" style="display:none">
                        </label>
                        <label class="id-extracted-hint"><input type="checkbox" name="ack" style="width:auto;min-height:auto"> ${SELF_SERVE_PREFILL ? 'This is correct.' : 'This is correct. I understand staff will review it.'}</label>
                        <button type="submit" class="btn-primary">Save &amp; continue</button>
                    </div>
                    <p id="portalConfirmErr" class="status error" style="display:none"></p>
                </form>`;
            const form = document.getElementById('portalConfirm');
            const selfieInput = document.getElementById('portalSelfieInput');
            if (selfieInput) {
                selfieInput.addEventListener('change', async () => {
                    const st = document.getElementById('portalSelfieStatus');
                    const file = selfieInput.files && selfieInput.files[0];
                    if (!file) return;
                    if (st) st.textContent = 'Uploading selfie…';
                    try {
                        const body = new FormData();
                        body.append('session_token', portalMem.sessionToken || '');
                        body.append('selfie', file, file.name || 'selfie.jpg');
                        const r = await fetch('/api/portal/selfie', { method: 'POST', body });
                        const d = await r.json();
                        if (!r.ok || !d.success) {
                            if (st) st.textContent = 'Selfie was not accepted. Try again.';
                            selfieInput.value = '';
                            return;
                        }
                        if (st) st.textContent = '✅ Selfie ready';
                    } catch (e) {
                        if (st) st.textContent = 'Selfie was not accepted. Try again.';
                        selfieInput.value = '';
                    }
                });
            }
            const show = (n) => form.querySelectorAll('[data-step]').forEach(el => { el.hidden = el.getAttribute('data-step') !== String(n); });
            form.querySelectorAll('[data-next]').forEach(b => b.addEventListener('click', () => show(b.getAttribute('data-next'))));
            form.addEventListener('submit', async (ev) => {
                ev.preventDefault();
                const err = document.getElementById('portalConfirmErr');
                const phone = String(form.phone.value || '').replace(/[^0-9]/g, '').slice(-10);
                if (!form.ack.checked) { err.style.display = 'block'; err.textContent = 'Please confirm your details.'; return; }
                if (form.phone.value && phone.length !== 10) { show(2); err.style.display = 'block'; err.textContent = 'Enter a 10-digit mobile number.'; return; }
                const chosenRole = (form.role && form.role.value) || portalMem.role || 'indemnitor';
                portalMem.role = chosenRole;
                const P = chosenRole === 'defendant' ? 'defendant_' : (chosenRole === 'coindemnitor' ? 'coindemnitor_' : 'indemnitor_');
                const fields = {};
                fields[P + 'name'] = form.name.value.trim();
                if (P === 'indemnitor_') fields.FullName = fields[P + 'name'];
                if (P === 'coindemnitor_') fields.Ind2Name = fields[P + 'name'];
                if (P === 'defendant_') fields.DefName = fields[P + 'name'];
                fields[P + 'address'] = form.address.value.trim();
                fields[P + 'city'] = form.city.value.trim();
                fields[P + 'state'] = form.state.value.trim();
                fields[P + 'zip'] = form.zip.value.trim();
                if (form.dob && form.dob.value.trim()) fields[P + 'dob'] = form.dob.value.trim();
                if (form.dl && form.dl.value.trim()) fields[P + 'dl'] = form.dl.value.trim();
                if (form.dl_state && form.dl_state.value.trim()) fields[P + 'dl_state'] = form.dl_state.value.trim();
                if (form.expiration && form.expiration.value.trim()) fields[P + 'dl_expiration'] = form.expiration.value.trim();
                if (form.sex && form.sex.value.trim()) fields[P + 'sex'] = form.sex.value.trim();
                if (P !== 'defendant_' && form.relationship && form.relationship.value.trim()) {
                    fields[P + 'relationship'] = form.relationship.value.trim();
                }
                if (form.employer && form.employer.value.trim()) {
                    fields[P + 'employer'] = form.employer.value.trim();
                }
                if (form.employer_phone && form.employer_phone.value.trim()) {
                    fields[P + 'employer_phone'] = form.employer_phone.value.trim();
                }
                if (phone) fields[P + 'phone'] = phone;
                if (form.email.value.trim()) fields[P + 'email'] = form.email.value.trim();
                const payload = { session_token: portalMem.sessionToken, fields, role: chosenRole,
                                   address_confirmed: true, staff_review_acknowledged: true };
                if (SELF_SERVE_PREFILL && portalMem.scanId) payload.scan_id = portalMem.scanId;
                if (form.email.value.trim()) payload.email = form.email.value.trim();
                try {
                    const r = await fetch('/api/portal/remaining-fields', {
                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(payload)
                    });
                    const d = await r.json();
                    if (!d.success) { err.style.display = 'block'; err.textContent = d.error || 'Could not save.'; return; }
                    if (SELF_SERVE_PREFILL) {
                        if (d.signing_link) {
                            openDocuSealForm(d.signing_link, portalMem.signingOpts || { fullscreen: inPerson || isTabletOrTouch() });
                        } else {
                            resEl.innerHTML = '<div class="status success" style="display:block">' + escHtml(d.message || 'We saved your information. A signing link is not available yet. Call (239) 332-2245.') + '</div>';
                        }
                    } else if (portalMem.signingLink) {
                        openDocuSealForm(portalMem.signingLink, portalMem.signingOpts || {});
                    } else {
                        resEl.innerHTML = '<div class="status success" style="display:block">✅ Saved. A Shamrock agent will text you when your paperwork is ready. (239) 332-2245</div>';
                    }
                } catch (e) {
                    err.style.display = 'block'; err.textContent = 'Network error. Try again.';
                }
            });
        }

        function preselectHintsAfterPin() {
            // role and case in the query do not set portalMem.role and do not open a case.
            const mode = portalHints.mode;
            if (mode === 'ipad' || mode === 'inperson' || mode === 'kiosk') toggleInPersonMode(true);
            if (mode === 'add-cosigner' || mode === 'id-upload') showAuthTab('scan');
        }

        function showCoIndemnitorStep() {
            showAuthTab('scan');
            const heading = document.querySelector('#panel-scan-id h1');
            if (heading) heading.textContent = 'Add a co-indemnitor';
            const copy = document.querySelector('#panel-scan-id p');
            if (copy) copy.textContent = 'Scan the co-indemnitor ID. It is saved on that signer only.';
        }

        function applyHandoffLanding(d) {
            const mode = d.mode || '';
            const route = d.route || '';
            portalMem.role = d.role || '';
            portalMem.mode = mode;
            portalMem.caseId = d.case_id || '';
            if (mode === 'ipad' || mode === 'inperson' || mode === 'kiosk') toggleInPersonMode(true);
            if (route === 'add-cosigner') {
                showCoIndemnitorStep();
                return;
            }
            if (route === 'id-upload' || mode === 'id-upload') {
                if (typeof window.SLPaperworkIdUpload === 'function') {
                    window.SLPaperworkIdUpload({
                        sessionToken: portalMem.sessionToken,
                        role: portalMem.role,
                        caseId: portalMem.caseId,
                        mode: 'id-upload',
                    });
                    return;
                }
                showAuthTab('scan');
                return;
            }
            if (d.signing_link) {
                openDocuSealForm(d.signing_link, {
                    fullscreen: inPerson || isTabletOrTouch(),
                    role: d.role || '',
                });
                return;
            }
            showAuthTab('scan');
        }

        async function consumeHandoff(ht) {
            const statusEl = document.getElementById('status');
            if (statusEl) {
                statusEl.className = 'status';
                statusEl.textContent = 'Checking your secure link…';
            }
            try {
                const r = await fetch('/api/portal/handoff/consume', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        ht: ht,
                        role: portalHints.role,
                        case: portalHints.caseId,
                        mode: portalHints.mode,
                    }),
                });
                const d = await r.json();
                if (!d || !d.ok || !d.session_token) {
                    if (statusEl) { statusEl.className = 'status'; statusEl.textContent = ''; }
                    showAuthTab('pin');
                    return;
                }
                portalMem.sessionToken = d.session_token;
                applyHandoffLanding(d);
                if (statusEl) { statusEl.className = 'status'; statusEl.textContent = ''; }
            } catch (e) {
                if (statusEl) { statusEl.className = 'status'; statusEl.textContent = ''; }
                showAuthTab('pin');
            }
        }

        function checkUrlDirectLink() {
            const params = new URLSearchParams(window.location.search);
            capturePortalAttribution(params);
            portalHints.role = params.get('role') || '';
            portalHints.caseId = params.get('case') || params.get('case_id') || '';
            portalHints.mode = (params.get('mode') || params.get('kiosk') || '').toLowerCase();
            const link = params.get('link') || params.get('s') || params.get('url') || params.get('src');
            const mode = (params.get('mode') || params.get('kiosk') || '').toLowerCase();
            const ht = params.get('ht') || '';
            if (ht) {
                consumeHandoff(ht);
                return;
            }
            if (mode === 'id-upload') {
                showAuthTab('scan');
                ['tabPin', 'tabLink', 'panel-pin', 'panel-link', 'esign-frame', 'btnInPerson'].forEach(function (id) {
                    var el = document.getElementById(id);
                    if (el) el.style.display = 'none';
                });
                var skip = document.querySelector('#panel-scan-id .btn-secondary');
                if (skip) skip.style.display = 'none';
                return;
            }
            if (mode === 'ipad' || mode === 'inperson' || mode === 'kiosk' || params.get('inperson') === '1') {
                toggleInPersonMode(true);
            } else {
                try {
                    if (sessionStorage.getItem('sl_portal_in_person') === '1' || isTabletOrTouch()) {
                        // Soft-enable banner on tablets without forcing link tab
                        document.body.classList.add('in-person');
                        const btn = document.getElementById('btnInPerson');
                        if (btn) btn.textContent = '✓ In-person on';
                        inPerson = true;
                    }
                } catch (e) {}
            }
            if (link && (link.startsWith('http://') || link.startsWith('https://'))) {
                openDocuSealForm(link, { fullscreen: inPerson || isTabletOrTouch() });
            }
        }

        function openLinkFromPaste() {
            let raw = (document.getElementById('linkInput').value || '').trim();
            raw = raw.replace(/^["']|["']$/g, '');
            const statusEl = document.getElementById('status');
            if (!raw) {
                statusEl.className = 'status error';
                statusEl.textContent = 'Paste a DocuSeal signing URL first.';
                return;
            }
            // Accept full URL, domain-relative, or slug path
            let url = raw;
            if (!url.startsWith('http://') && !url.startsWith('https://')) {
                if (url.startsWith('sign.') || url.startsWith('docuseal.') || url.startsWith('paperwork.')) {
                    url = 'https://' + url;
                } else if (url.startsWith('/s/') || url.startsWith('s/')) {
                    url = 'https://sign.shamrockbailbonds.biz' + (url.startsWith('/') ? url : '/' + url);
                } else {
                    statusEl.className = 'status error';
                    statusEl.textContent = 'URL must start with https://... or be a valid signing link.';
                    return;
                }
            }
            openDocuSealForm(url, { fullscreen: true });
        }

        function openDocuSealForm(signUrl, opts) {
            opts = opts || {};
            const auth = document.getElementById('auth-card');
            const tabs = document.getElementById('authTabs');
            if (auth) auth.style.display = 'none';
            if (tabs) tabs.style.display = 'none';
            const frame = document.getElementById('esign-frame');
            const mount = document.getElementById('docuseal-mount');
            frame.style.display = 'block';
            mount.innerHTML = '';

            if (opts.fullscreen || inPerson || isTabletOrTouch()) {
                document.body.classList.add('signing-mode');
            }

            let directUrl = signUrl || '';
            if (directUrl && !directUrl.startsWith('http')) {
                directUrl = 'https://sign.shamrockbailbonds.biz' + (directUrl.startsWith('/') ? directUrl : '/' + directUrl);
            }

            const iframe = document.createElement('iframe');
            iframe.src = directUrl;
            iframe.id = 'embeddedDocuSeal';
            iframe.style.width = '100%';
            iframe.style.minHeight = '85vh';
            iframe.style.border = 'none';
            iframe.style.borderRadius = '12px';
            iframe.style.background = '#ffffff';
            iframe.setAttribute('allow', 'camera; microphone; geolocation');
            mount.appendChild(iframe);

            const title = document.getElementById('esignTitleText');
            if (title) title.textContent = opts.title || 'Bond Agreement Packet — Sign with finger or Apple Pencil';

            window.addEventListener('message', function (e) {
                if (e.data && (e.data.event === 'completed' || e.data.type === 'docuseal:completed')) {
                    window.location.href = '/done';
                }
            });

            // Scroll signing surface into view (iPad Safari)
            try { frame.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {}
        }

        function toggleFullscreenSign() {
            document.body.classList.toggle('signing-mode');
        }

        function exitSigning() {
            document.body.classList.remove('signing-mode');
            const frame = document.getElementById('esign-frame');
            const mount = document.getElementById('docuseal-mount');
            const auth = document.getElementById('auth-card');
            const tabs = document.getElementById('authTabs');
            if (frame) frame.style.display = 'none';
            if (mount) mount.innerHTML = '';
            if (auth) auth.style.display = 'block';
            if (tabs) tabs.style.display = 'flex';
        }

        function resetPinFlow() {
            document.getElementById('step-phone').style.display = 'block';
            document.getElementById('step-pin').style.display = 'none';
            document.getElementById('pinInput').value = '';
            document.getElementById('status').textContent = '';
        }

        async function sendPin() {
            const phone = document.getElementById('phoneInput').value;
            const statusEl = document.getElementById('status');
            statusEl.className = 'status';
            statusEl.textContent = 'Sending PIN via BlueBubbles...';
            try {
                const pinBody = {phone: phone, intake_proof: WALK_IN_INTAKE_PROOF || ""};
                if (portalHints.attribution && Object.keys(portalHints.attribution).length > 0) {
                    pinBody.attribution = portalHints.attribution;
                }
                const r = await fetch('/api/portal/send-pin', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(pinBody)
                });
                const d = await r.json();
                if (d.success) {
                    document.getElementById('step-phone').style.display = 'none';
                    document.getElementById('step-pin').style.display = 'block';
                    let how = 'iMessage / text';
                    if (d.channel === 'imessage') how = 'iMessage';
                    else if (d.channel === 'sms') how = 'text message';
                    else if (d.queued || d.channel === 'queued') how = 'message queue (delivering shortly)';
                    statusEl.className = 'status success';
                    statusEl.textContent = '✅ PIN sent via ' + how + '. Check your phone.';
                    try { document.getElementById('pinInput').focus(); } catch (e) {}
                } else {
                    if (window.__slReportClientError && r.status >= 500) window.__slReportClientError('pin_error', 'Send PIN HTTP ' + r.status, 'send_pin');
                    statusEl.className = 'status error';
                    statusEl.textContent = '❌ Error: ' + (d.error || 'Failed to send PIN');
                }
            } catch (err) {
                if (window.__slReportClientError) window.__slReportClientError('pin_error', 'Network error sending PIN', 'send_pin');
                statusEl.className = 'status error';
                statusEl.textContent = '❌ Network error sending PIN';
            }
        }

        async function verifyPin() {
            const phone = document.getElementById('phoneInput').value;
            const pin = document.getElementById('pinInput').value;
            const statusEl = document.getElementById('status');
            statusEl.className = 'status';
            statusEl.textContent = 'Verifying PIN...';
            try {
                const r = await fetch('/api/portal/verify-pin', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({phone, pin})
                });
                const d = await r.json();
                if (d.success) {
                    portalMem.sessionToken = d.session_token || '';
                    portalMem.phone = String(phone || '').replace(/[^0-9]/g, '').slice(-10);
                    if (portalMem.pendingIdFile && portalMem.sessionToken) {
                        portalMem.signingLink = d.signing_link || '';
                        portalMem.signingOpts = {
                            title: d.defendant_name ? ('Packet — ' + d.defendant_name) : 'Bond Agreement Packet',
                            fullscreen: inPerson || isTabletOrTouch(), role: d.role || '', name: d.name || '', email: d.email || '',
                        };
                        statusEl.className = 'status success';
                        statusEl.textContent = '✅ Phone verified — reading your ID…';
                        await scanIdWithSession(portalMem.pendingIdFile);
                        return;
                    }
                    if (d.signing_link) {
                        statusEl.className = 'status success';
                        const who = d.defendant_name ? (' for ' + d.defendant_name) : '';
                        statusEl.textContent = '✅ Verified' + who + ' — opening e-sign packet...';
                        openDocuSealForm(d.signing_link, {
                            title: d.defendant_name ? ('Packet — ' + d.defendant_name) : 'Bond Agreement Packet',
                            fullscreen: inPerson || isTabletOrTouch(),
                            role: d.role || '',
                            name: d.name || '',
                            email: d.email || '',
                        });
                    } else {
                        preselectHintsAfterPin();
                        if (SELF_SERVE_PREFILL) {
                            showAuthTab('scan');
                            statusEl.className = 'status success';
                            statusEl.textContent = d.message || '✅ Verified. Scan your ID to continue.';
                        } else {
                            statusEl.className = 'status error';
                            statusEl.textContent = d.message
                                || (d.has_packet
                                    ? '✅ Verified — e-sign link not ready yet. Call (239) 332-2245.'
                                    : '✅ Verified — no packet on file for this phone. Call (239) 332-2245.');
                        }
                    }
                } else {
                    statusEl.className = 'status error';
                    statusEl.textContent = '❌ ' + (d.error || 'Invalid PIN');
                }
            } catch (err) {
                if (window.__slReportClientError) window.__slReportClientError('pin_error', 'Network error verifying PIN', 'verify_pin');
                statusEl.className = 'status error';
                statusEl.textContent = '❌ Network error verifying PIN';
            }
        }

        // Enter key handlers
        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Enter') return;
            const t = e.target && e.target.id;
            if (t === 'phoneInput') { e.preventDefault(); sendPin(); }
            if (t === 'pinInput') { e.preventDefault(); verifyPin(); }
        });

        window.addEventListener('DOMContentLoaded', checkUrlDirectLink);
        // Prevent accidental pull-to-refresh during pen signing on iOS
        document.addEventListener('touchmove', function (e) {
            if (document.body.classList.contains('signing-mode') && e.touches.length > 1) {
                /* allow pinch */ return;
            }
        }, { passive: true });
    </script>
</body>
</html>"""
    if _in_person_launch(request):
        # Shared office tablet: 3-minute idle reset back to /kiosk.
        html = html.replace("</body>", KIOSK_IDLE_SNIPPET + "\n</body>", 1)
    if _self_serve_flag():
        html = html.replace("const SELF_SERVE_PREFILL = false;", "const SELF_SERVE_PREFILL = true;", 1)
    from dashboard.services.paperwork_self_serve import issue_walk_in_proof

    launch = _launch_mode(request)
    if launch in {"inperson", "ipad", "kiosk"}:
        proof = issue_walk_in_proof(launch)
        if proof:
            html = html.replace(
                'const WALK_IN_INTAKE_PROOF = "";',
                "const WALK_IN_INTAKE_PROOF = " + json.dumps(proof) + ";",
                1,
            )
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})
