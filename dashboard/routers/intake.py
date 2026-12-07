from __future__ import annotations
from fastapi.responses import JSONResponse
from fastapi import APIRouter, Request, Query
"""
ShamrockLeads — Indemnitor Intake Queue API Blueprint
Receives indemnitor information from ALL sources that previously fed
Dashboard.html in the GAS project:
  Sources:
    1. wix_portal      — Wix/Velo indemnitor portal (IntakeQueue CMS collection)
    2. telegram        — Telegram bot
    2b. telegram_miniapp — Telegram mini-app intake form
    2c. shannon_voice — Shannon voice agent (727-295-2245)
    3. manual_entry    — Staff manually enters data in the dashboard
    4. walk_in         — Walk-in client (staff enters on their behalf)
    5. phone_call      — Phone intake (staff enters while on call)
    6. bookmarklet     — LCSO bookmarklet auto-scrape
  Endpoints:
    POST /api/intake/submit          — Accept new intake from any source
    GET  /api/intake/queue           — List pending intakes (staff dashboard queue)
    GET  /api/intake/<intake_id>     — Get single intake record
    POST /api/intake/<intake_id>/process  — Mark as processed / hydrate bond form
    POST /api/intake/<intake_id>/archive  — Archive / mark done
    PATCH /api/intake/<intake_id>    — Update intake fields
    GET  /api/intake/stats           — Queue stats (count by source, status)
    POST /api/intake/<intake_id>/match    — Phase 4: Run matching engine on this intake
    POST /api/intake/<intake_id>/promote  — Phase 5: Atomic intake → active_bonds promotion
  Indemnitor Field Schema (mirrors Dashboard.html addIndemnitor() exactly):
    Personal:   firstName, middleName, lastName, relationship, dob, ssn, dl, dlState
    Contact:    phone, email
    Address:    address, city, state, zip
    Employment: employer, employerPhone, employerCity, employerState, supervisor, supervisorPhone
    References: ref1Name, ref1Relation, ref1Phone, ref1Address
                ref2Name, ref2Relation, ref2Phone, ref2Address
    Defendant:  defendantName, defendantDOB, defendantFacility, defendantCounty,
                defendantBookingNumber, defendantCharges, defendantBondAmount
    Meta:       source, platform, timestamp, consentGiven, consentTimestamp,
                telegramUserId, telegramUsername, gpsLatitude, gpsLongitude
"""
import hmac
import os
import re
import uuid
import logging
from typing import Optional
from datetime import datetime, timezone
from dashboard.extensions import get_collection, get_db
from core.booking_identity import redact_internal_keys
logger = logging.getLogger(__name__)
intake_bp = APIRouter(prefix="/api", tags=["intake"])
# ── Valid intake sources ──────────────────────────────────────────────────────
VALID_SOURCES = {
    "wix_portal",
    "telegram",
    "telegram_mini_app",   # legacy alias used by older Telegram Mini App builds
    "telegram_miniapp",    # canonical mini-app tag
    "manual_entry",
    "walk_in",
    "phone_call",
    "bookmarklet",
    "shamrock-leads-dashboard",
    "elevenlabs_voice",
    "shannon",
    "shannon_voice",       # canonical Shannon voice tag
}

@intake_bp.get("/intake/by-booking/{booking_number}")
async def get_intake_by_booking(booking_number: str):
    """Fetch the latest intake record for a given booking number."""
    collection = get_collection("intake_queue")
    # Sort by descending _id to get the most recent submission if there are multiple
    intake = await collection.find_one({"defendant_booking_number": booking_number}, sort=[("_id", -1)])
    
    if not intake:
        return JSONResponse({'error': 'No intake found for this booking'}, status_code=404)
        
    return JSONResponse({
        "status": "success",
        "intake_id": str(intake.get("_id")) if "_id" in intake else intake.get("intake_id"),
        "booking_number": booking_number
    }, status_code=200)

SOURCE_LABELS = {
    "wix_portal": "🌐 Wix Portal",
    "telegram": "📱 Telegram",
    "telegram_mini_app": "📱 Telegram Mini App",
    "telegram_miniapp": "📱 Telegram Mini App",
    "manual_entry": "✏️ Manual Entry",
    "walk_in": "🚶 Walk-In",
    "phone_call": "📞 Phone Call",
    "bookmarklet": "🔖 Bookmarklet",
    "shamrock-leads-dashboard": "☘️ Dashboard",
    "elevenlabs_voice": "🎙 Shannon Voice",
    "shannon": "🎙 Shannon Voice",
    "shannon_voice": "🎙 Shannon Voice",
}
def _normalize_source(raw: str) -> str:
    """Normalize source string to a canonical value."""
    raw = (raw or "manual_entry").lower().strip().replace(" ", "_").replace("-", "_")
    if raw in VALID_SOURCES:
        return raw
    if "telegram" in raw:
        return "telegram"
    if "wix" in raw or "portal" in raw:
        return "wix_portal"
    if "walk" in raw:
        return "walk_in"
    if "phone" in raw or "call" in raw:
        return "phone_call"
    if "shannon" in raw or "elevenlabs" in raw or "voice" in raw:
        return "elevenlabs_voice"
    if "bookmarklet" in raw or "lcso" in raw:
        return "bookmarklet"
    if raw in ("shamrock_leads_dashboard", "dashboard"):
        return "shamrock-leads-dashboard"
    return "manual_entry"



def _intake_surety(data: dict):
    """Supported surety id when the payload names one; otherwise None.

    Intakes never default to OSI. An unrecognised label is kept separately in
    ``surety_unrecognized`` for staff instead of being coerced or dropping the lead.
    """
    from dashboard.services.surety_registry import normalize_surety, is_supported_surety

    raw = normalize_surety(data.get("surety_id") or data.get("SuretyID") or data.get("surety"))
    return raw if is_supported_surety(raw) else None


def _intake_surety_unrecognized(data: dict):
    from dashboard.services.surety_registry import normalize_surety, is_supported_surety

    raw = normalize_surety(data.get("surety_id") or data.get("SuretyID") or data.get("surety"))
    return raw if raw and not is_supported_surety(raw) else None


def _extract_indemnitor(data: dict, apply_defaults: bool = True) -> dict:
    """
    Extract and normalize indemnitor fields from any source payload.
    Handles all field-name variants used by Wix, Telegram, GAS, and manual entry.
    Mirrors the Queue.process() hydration logic in Dashboard.html exactly.
    """
    g = lambda *keys: next((str(data.get(k, "")).strip() for k in keys if data.get(k)), "")

    out = {
        # Personal
        "firstName":    g("IndFirstName", "indFirstName", "indemnitorFirstName", "firstName", "first_name", "FirstName"),
        "middleName":   g("IndMiddleName", "indemnitorMiddleName", "middleName", "middle_name"),
        "lastName":     g("IndLastName", "indLastName", "indemnitorLastName", "lastName", "last_name", "LastName"),
        "relationship": g("IndRelation", "indRelation", "indemnitorRelation", "relationship", "Relationship", "Role"),
        "dob":          g("IndDOB", "indemnitorDOB", "dob", "DOB"),
        "ssn":          g("IndSSN", "indemnitorSSN", "ssn", "SSN"),
        "dl":           g("IndDL", "indemnitorDL", "dlNumber", "dl", "DL"),
        "dlState":      g("IndDLState", "indemnitorDLState", "dlState", "DLState") or ("FL" if apply_defaults else ""),
        # Contact
        "phone":        g("IndPhone", "indPhone", "indemnitorPhone", "phone", "Phone"),
        "email":        g("IndEmail", "indEmail", "indemnitorEmail", "email", "Email"),
        # Address
        "address":      g("IndAddress", "indemnitorStreetAddress", "indemnitorAddress", "address", "Address"),
        "city":         g("IndCity", "indemnitorCity", "city", "City"),
        "state":        g("IndState", "indemnitorState", "state", "State") or ("FL" if apply_defaults else ""),
        "zip":          g("IndZip", "indemnitorZipCode", "indemnitorZip", "zip", "ZIP"),
        # Employment
        "employer":         g("IndEmployer", "indemnitorEmployerName", "employer", "Employer"),
        "employerPhone":    g("IndEmployerPhone", "indemnitorEmployerPhone", "employerPhone"),
        "employerAddress":  g("IndEmployerAddress", "indemnitorEmployerAddress"),
        "employerCity":     g("IndEmployerCity", "indemnitorEmployerCity", "employerCity"),
        "employerState":    g("IndEmployerState", "indemnitorEmployerState", "employerState"),
        "supervisor":       g("IndJobTitle", "indemnitorSupervisorName", "supervisor", "jobTitle"),
        "supervisorPhone":  g("IndSupervisorPhone", "indemnitorSupervisorPhone", "supervisorPhone"),
        # References
        "ref1Name":     g("Ref1Name", "ref1Name", "reference1Name", "IndRef1Name"),
        "ref1Relation": g("Ref1Relation", "ref1Relation", "reference1Relation"),
        "ref1Phone":    g("Ref1Phone", "ref1Phone", "reference1Phone"),
        "ref1Address":  g("Ref1Address", "ref1Address", "reference1Address"),
        "ref2Name":     g("Ref2Name", "ref2Name", "reference2Name", "IndRef2Name"),
        "ref2Relation": g("Ref2Relation", "ref2Relation", "reference2Relation"),
        "ref2Phone":    g("Ref2Phone", "ref2Phone", "reference2Phone"),
        "ref2Address":  g("Ref2Address", "ref2Address", "reference2Address"),
    }
    full = g(
        "indemnitorName",
        "indemnitor_name",
        "IndemnitorName",
        "caller_name",
        "callerName",
        "FullName",
    )
    if full and not out["firstName"] and not out["lastName"]:
        parts = [p for p in full.split() if p]
        if parts:
            out["firstName"] = parts[0]
            if len(parts) > 1:
                out["lastName"] = parts[-1]
            if len(parts) > 2:
                out["middleName"] = " ".join(parts[1:-1])
    return out


def _extract_defendant(data: dict, apply_defaults: bool = True) -> dict:
    """Extract defendant fields from any source payload (including bookmarklet)."""
    g = lambda *keys: next((str(data.get(k, "")).strip() for k in keys if data.get(k)), "")
    
    # Handle charges list vs string
    charges_raw = data.get("charges") or data.get("charge_details") or data.get("DefCharges") or data.get("charges_raw") or ""
    if isinstance(charges_raw, list):
        charge_str = " | ".join(
            (c.get("description") or c.get("charge") or str(c)) if isinstance(c, dict) else str(c)
            for c in charges_raw
        )
    else:
        charge_str = str(charges_raw).strip()

    # SSN and DL stay on prefixed keys. Bare ssn/dl would copy the cosigner
    # onto the defendant when both people are on one Wix payload. Street is
    # also stored as `address` because the packet builder and DocuSeal read
    # `address`. City/state/zip keep their old bare-key fallbacks.
    street = g("defendantStreetAddress", "street", "street_address", "address")
    return {
        "name":          g("defendantFullName", "DefName", "defName", "defendantName", "defendant_name", "DefendantName", "full_name"),
        "firstName":     g("DefFirstName", "defFirstName", "defendant_first_name", "firstName"),
        "lastName":      g("DefLastName", "defLastName", "defendant_last_name", "lastName"),
        "alias":         g("defendantAlias", "DefAlias", "defendant_alias"),
        "dob":           g("defendantDOB", "DefDOB", "defDOB", "defendant_dob", "dob", "DOB"),
        "ssn":           g("DefSSN", "defendantSSN", "defendant_ssn"),
        "dl":            g("DefDL", "defendantDL", "defendant_dl"),
        "dlState":       g("DefDLState", "defendantDLState", "defendant_dl_state"),
        "facility":      g("DefFacility", "defFacility", "jailFacility", "facility", "Facility"),
        # Website applicants don't pick a county; never assume Lee for them.
        "county":        g("DefCounty", "defCounty", "county", "County") or ("Lee" if apply_defaults else ""),
        "bookingNumber": g("defendantArrestNumber", "DefBookingNumber", "bookingNumber", "booking_number", "Booking_Number", "arrest_number"),
        "charges":       charge_str,
        "bondAmount":    g("DefBondAmount", "defBondAmount", "bondAmount", "bond_amount", "Bond_Amount", "totalBond"),
        "race":          g("defendantRace", "race", "Race"),
        "sex":           g("defendantSex", "sex", "Sex", "gender"),
        "height":        g("defendantHeight", "height", "Height"),
        "weight":        g("defendantWeight", "weight", "Weight"),
        "eyes":          g("defendantEyes", "defendant_eyes"),
        "hair":          g("defendantHair", "defendant_hair"),
        "street":        street,
        "address":       street,
        "city":          g("defendantCity", "city"),
        "state":         g("defendantState", "state") or ("FL" if apply_defaults else ""),
        "zip":           g("defendantZip", "zip", "zip_code"),
        "phone":         g("defendantPhone", "DefPhone", "defPhone", "defendant_phone"),
        "email":         g("defendantEmail", "DefEmail", "defEmail", "defendant_email"),
        # Secondary anchors — defendant-prefixed / vehicle-prefixed keys only.
        # Bare phone/email/employer/make/plate collide with indemnitor fields on Wix payloads.
        "employer":      g("defendantEmployer", "DefEmployer", "defEmployer", "defendant_employer"),
        "employerPhone": g("defendantEmployerPhone", "DefEmployerPhone", "defEmployerPhone", "defendant_employer_phone"),
        "employerAddress": g("defendantEmployerAddress", "DefEmployerAddress", "defEmployerAddress", "defendant_employer_address"),
        "vehicleMake":   g("defendantVehicleMake", "vehicleMake", "vehicle_make"),
        "vehicleModel":  g("defendantVehicleModel", "vehicleModel", "vehicle_model"),
        "vehicleYear":   g("defendantVehicleYear", "vehicleYear", "vehicle_year"),
        "vehicleColor":  g("defendantVehicleColor", "vehicleColor", "vehicle_color"),
        "vehiclePlate":  g("defendantVehiclePlate", "vehiclePlate", "vehicle_plate", "licensePlate", "license_plate"),
        "vehicleVIN":    g("defendantVehicleVIN", "vehicleVIN", "vehicle_vin"),
        "emergencyName": g("defendantEmergencyName", "emergencyContactName", "emergency_contact_name", "emergencyName"),
        "emergencyPhone": g("defendantEmergencyPhone", "emergencyContactPhone", "emergency_contact_phone", "emergencyPhone"),
        "emergencyRelation": g("defendantEmergencyRelation", "emergencyContactRelation", "emergency_contact_relation", "emergencyRelation"),
        "charge_details": charges_raw if isinstance(charges_raw, list) else [],
    }


# A later submit still refreshes identity. These fields are written only when
# the intake is first inserted, so a repeat save cannot revert a promoted,
# matched, or linked row back to a fresh pending intake.
_INTAKE_INSERT_ONLY_FIELDS = frozenset({
    "status",
    "created_at",
    "matched_booking_number",
    "matched_county",
    "matched_defendant_id",
    "match_confidence",
    "match_strategy",
    "match_timestamp",
    "surety_id",
    "surety_unrecognized",
    "paperwork_packet_id",
    "paperwork_status",
})


def _intake_value_blank(value) -> bool:
    """True when a later submit must not overwrite a value already stored.

    ``False`` and numeric ``0`` are real answers. Missing text, ``None``, and
    empty lists or objects are not.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def _place_intake_value(updates: dict, insert_only: dict, key: str, value) -> None:
    if _intake_value_blank(value):
        insert_only[key] = value
    else:
        updates[key] = value


def _intake_upsert_update(doc: dict) -> dict:
    """Split a new intake into ``$set`` and ``$setOnInsert``.

    Lifecycle fields stay insert-only. Indemnitor and defendant sections are
    dotted paths (``indemnitor.email``) so a blank later submit cannot replace
    the whole sub-document. A blank path is insert-only; a non-empty path still
    updates. The same path is never in both operators, and a parent object is
    never written next to its children.
    """
    updates = {}
    insert_only = {}
    for key, value in doc.items():
        if key in _INTAKE_INSERT_ONLY_FIELDS:
            insert_only[key] = value
            continue
        if key in ("indemnitor", "defendant") and isinstance(value, dict) and value:
            for child, child_value in value.items():
                _place_intake_value(updates, insert_only, f"{key}.{child}", child_value)
            continue
        _place_intake_value(updates, insert_only, key, value)
    return {"$set": updates, "$setOnInsert": insert_only}


async def _normalize_intake(
    data: dict,
    source: str = "wix_webhook",
    extra: Optional[dict] = None,
) -> tuple[str, dict]:
    """
    Normalize and persist an intake record from any source dictionary.
    Returns (intake_id, intake_doc).

    ``extra`` fields are merged into the stored doc (e.g. form_type,
    submitted_by_role, application subdoc from the Wix wizard adapter).
    Website (Wix) intakes get NO county / state / surety defaults.
    """
    source_canonical = _normalize_source(source)
    apply_defaults = not (source_canonical.startswith("wix") or "wix" in str(source).lower())
    indemnitor = _extract_indemnitor(data, apply_defaults=apply_defaults)
    defendant = _extract_defendant(data, apply_defaults=apply_defaults)

    ind_full_name = (
        " ".join(
            filter(
                None,
                [indemnitor.get("firstName"), indemnitor.get("middleName"), indemnitor.get("lastName")],
            )
        )
        or str(data.get("indemnitorName") or data.get("indemnitor_name") or data.get("caller_name") or "").strip()
        or "Unknown"
    )
    def_full_name = defendant["name"] or " ".join(filter(None, [defendant["firstName"], defendant["lastName"]])) or "Unknown"

    prefix_map = {
        "telegram": "TG",
        "telegram_mini_app": "TG",
        "telegram_miniapp": "TG",
        "wix_portal": "WX",
        "wix_webhook": "WX",
        "walk_in": "WI",
        "phone_call": "PC",
        "elevenlabs_voice": "SH",
        "shannon": "SH",
        "shannon_voice": "SH",
        "bookmarklet": "BK",
        "manual_entry": "ME",
        "shamrock-leads-dashboard": "SL",
    }
    prefix = prefix_map.get(source_canonical, "IN")
    intake_id = (
        data.get("intakeId")
        or data.get("caseId")
        or data.get("intake_id")
        or f"{prefix}-{uuid.uuid4().hex[:10].upper()}"
    )

    now = datetime.now(timezone.utc)

    doc = {
        "intake_id": intake_id,
        "source": source_canonical,
        "source_label": SOURCE_LABELS.get(source_canonical, source_canonical),
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "indemnitor": indemnitor,
        "indemnitor_name": ind_full_name,
        "indemnitor_email": indemnitor.get("email", ""),
        "indemnitor_phone": indemnitor.get("phone", ""),
        "defendant": defendant,
        "defendant_name": def_full_name,
        "defendant_booking_number": defendant.get("bookingNumber", ""),
        "defendant_county": defendant.get("county", ""),
        "defendant_facility": defendant.get("facility", ""),
        "consent_given": bool(data.get("consent") or data.get("consentGiven")),
        "consent_timestamp": data.get("consentTimestamp", now.isoformat()),
        "telegram_user_id": data.get("telegramUserId", ""),
        "telegram_username": data.get("telegramUsername", ""),
        "gps_latitude": data.get("gpsLatitude"),
        "gps_longitude": data.get("gpsLongitude"),
        "manual_location": data.get("manualLocation"),
        "ai_risk": "",
        "ai_score": None,
        "ai_rationale": "",
        "gas_sync_status": "pending",
        "gas_sync_timestamp": None,
        "matched_booking_number": None,
        "matched_county": None,
        "matched_defendant_id": None,
        "match_confidence": None,
        "match_strategy": None,
        "match_timestamp": None,
        # No OSI default: staff choose the surety at Write Bond (fail closed).
        "surety_id": _intake_surety(data),
        "surety_unrecognized": _intake_surety_unrecognized(data),
        "paperwork_packet_id": None,
        "paperwork_status": None,
        "_raw": _strip_secrets(data),
    }
    from dashboard.services.wix_wizard_adapter import extract_landing
    extracted_landing = extract_landing(data)
    if extracted_landing:
        doc["landing"] = extracted_landing
    if extra:
        doc.update(extra)

    intake_queue = get_collection("intake_queue")
    await intake_queue.update_one(
        {"intake_id": intake_id},
        _intake_upsert_update(doc),
        upsert=True,
    )
    return intake_id, doc


_RAW_SECRET_KEYS = ("apiKey", "secret", "api_key")


def _strip_secrets(data: dict) -> dict:
    """Drop credentials before the raw payload is stored on the intake."""
    return {k: v for k, v in data.items() if k not in _RAW_SECRET_KEYS}


def _anchor_present(value) -> bool:
    text = str(value or "").strip()
    return bool(text) and text.lower() != "unknown"


def _has_intake_anchor(indemnitor: dict, defendant: dict) -> bool:
    """True when the payload names a person, phone, or booking. Empty leads are refused."""
    if any(_anchor_present(indemnitor.get(k)) for k in ("firstName", "lastName", "phone", "email")):
        return True
    return any(
        _anchor_present(defendant.get(k))
        for k in ("name", "firstName", "lastName", "bookingNumber", "phone")
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/intake/submit
#  Accept a new indemnitor intake from any source
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.post("/intake/submit")
async def intake_submit(request: Request):
    """
    Accept indemnitor intake from any source (Wix, Telegram, manual, walk-in, phone).
    Stores in MongoDB `intake_queue` collection.
    Mirrors handleNewIntake() / storeIntakeInQueue() from GAS WixPortalIntegration.js.
    After storing, auto-triggers Phase 4 matching engine, then the same Sheets +
    Slack fan-out the website webhook uses. County, state, and surety are never
    invented here.
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid or empty JSON body"}, status_code=400)
    if not isinstance(data, dict) or not data:
        return JSONResponse({"success": False, "error": "Empty or invalid JSON body"}, status_code=400)

    source_raw = (
        data.get("source")
        or data.get("platform")
        or data.get("action", "")
        or "manual_entry"
    )
    source = _normalize_source(source_raw)

    # ── Auth Gate for external Wix Portal submissions ─────────────────────────
    if source == "wix_portal":
        wix_secret = (os.getenv("WIX_WEBHOOK_SECRET") or os.getenv("GAS_API_KEY") or "").strip()
        provided = (
            request.headers.get("X-Wix-Webhook-Secret", "")
            or request.headers.get("X-Api-Key", "")
            or data.get("apiKey", "")
            or data.get("secret", "")
            or ""
        )
        if not wix_secret:
            logger.error("[intake_submit] WIX_WEBHOOK_SECRET/GAS_API_KEY not configured")
            return JSONResponse({"success": False, "error": "Webhook auth not configured"}, status_code=503)
        if not hmac.compare_digest(str(provided).encode(), wix_secret.encode()):
            logger.warning("[intake_submit] Unauthorized wix_portal submission — invalid or missing secret")
            return JSONResponse({"success": False, "error": "Unauthorized: Invalid or missing webhook secret"}, status_code=401)

    # No county / state / DL-state defaults. Staff set those at Write Bond.
    indemnitor = _extract_indemnitor(data, apply_defaults=False)
    defendant = _extract_defendant(data, apply_defaults=False)
    if not _has_intake_anchor(indemnitor, defendant):
        return JSONResponse(
            {"success": False, "error": "A name, phone, or booking number is required"},
            status_code=400,
        )

    # Build a full name for display
    ind_full_name = (
        " ".join(
            filter(
                None,
                [indemnitor.get("firstName"), indemnitor.get("middleName"), indemnitor.get("lastName")],
            )
        )
        or str(data.get("indemnitorName") or data.get("indemnitor_name") or data.get("caller_name") or "").strip()
        or "Unknown"
    )
    def_full_name = defendant["name"] or " ".join(filter(None, [defendant["firstName"], defendant["lastName"]])) or "Unknown"

    # Generate unique intake ID (TG- prefix for Telegram, WX- for Wix, IN- for others)
    prefix_map = {
        "telegram": "TG",
        "telegram_mini_app": "TG",
        "telegram_miniapp": "TG",
        "wix_portal": "WX",
        "walk_in": "WI",
        "phone_call": "PC",
        "elevenlabs_voice": "SH",
        "shannon": "SH",
        "shannon_voice": "SH",
        "bookmarklet": "BK",
        "manual_entry": "ME",
        "shamrock-leads-dashboard": "SL",
    }
    prefix = prefix_map.get(source, "IN")
    # Allow caller to supply their own ID (e.g. Wix caseId, Telegram TG-xxx)
    intake_id = (
        data.get("intakeId")
        or data.get("caseId")
        or data.get("intake_id")
        or f"{prefix}-{uuid.uuid4().hex[:10].upper()}"
    )

    now = datetime.now(timezone.utc)

    doc = {
        "intake_id": intake_id,
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source),
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        # Indemnitor
        "indemnitor": indemnitor,
        "indemnitor_name": ind_full_name,
        "indemnitor_email": indemnitor.get("email", ""),
        "indemnitor_phone": indemnitor.get("phone", ""),
        # Defendant
        "defendant": defendant,
        "defendant_name": def_full_name,
        "defendant_booking_number": defendant.get("bookingNumber", ""),
        "defendant_county": defendant.get("county", ""),
        "defendant_facility": defendant.get("facility", ""),
        # Consent & Meta
        "consent_given": bool(data.get("consent") or data.get("consentGiven")),
        "consent_timestamp": data.get("consentTimestamp", now.isoformat()),
        "telegram_user_id": data.get("telegramUserId", ""),
        "telegram_username": data.get("telegramUsername", ""),
        "gps_latitude": data.get("gpsLatitude"),
        "gps_longitude": data.get("gpsLongitude"),
        "manual_location": data.get("manualLocation"),
        # AI fields (populated later by risk engine)
        "ai_risk": "",
        "ai_score": None,
        "ai_rationale": "",
        # GAS sync status
        "gas_sync_status": "pending",
        "gas_sync_timestamp": None,
        # Matching fields (populated by Phase 4 matching engine)
        "matched_booking_number": None,
        "matched_county": None,
        "matched_defendant_id": None,
        "match_confidence": None,
        "match_strategy": None,
        "match_timestamp": None,
        # Surety company routing — 'osi' or 'palmetto' only when the source
        # names one explicitly. Missing/unknown stays None; staff pick at Write Bond.
        "surety_id": _intake_surety(data),
        "surety_unrecognized": _intake_surety_unrecognized(data),
        # Paperwork fields (populated by Phase 6)
        "paperwork_packet_id": None,
        "paperwork_status": None,
        # Raw payload preserved for full hydration (credentials stripped)
        "_raw": _strip_secrets(data),
    }
    from dashboard.services.wix_wizard_adapter import extract_landing
    extracted_landing = extract_landing(data)
    if extracted_landing:
        doc["landing"] = extracted_landing

    intake_queue = get_collection("intake_queue")
    try:
        # Upsert by intake_id. Lifecycle fields are insert-only so a repeat
        # save cannot revert a promoted, matched, or linked intake.
        await intake_queue.update_one(
            {"intake_id": intake_id},
            _intake_upsert_update(doc),
            upsert=True,
        )
        logger.info("[intake] New intake stored: %s | source=%s", intake_id, source)

        # Shannon's create_intake webhook has a short ElevenLabs deadline.
        # Matching can run later from the desk; do not block the voice turn.
        match_result = None
        # Voice tools have a short turn budget. Match-review still runs from the
        # desk; these sources do not block the call on the matcher.
        skip_match = bool(data.get("skip_match")) or source in ("elevenlabs_voice", "shannon", "shannon_voice")
        if not skip_match:
            try:
                from dashboard.services.matching_engine import MatchingEngine
                engine = MatchingEngine(get_db())
                match_result = await engine.match_intake(doc)
                logger.info(
                    "[intake] Auto-match for %s: confidence=%s strategy=%s auto_linked=%s",
                    intake_id,
                    match_result.get("confidence"),
                    match_result.get("strategy"),
                    match_result.get("auto_linked"),
                )
            except Exception as match_err:
                logger.warning("[intake] Auto-match failed for %s: %s", intake_id, match_err)

        try:
            from dashboard.routers.events import publish_event
            await publish_event("new_intake", {
                "intake_id": intake_id,
                "defendant_name": def_full_name if def_full_name != "Unknown" else "",
                "county": doc.get("defendant_county", ""),
                "booking_number": doc.get("defendant_booking_number", ""),
                "source": source,
            })
        except Exception:
            pass

        # Same post-save copy as the website webhook: Sheets ledger + Slack.
        # Fire-and-forget; a fan-out failure never fails the intake.
        try:
            from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save
            fanout_doc = await intake_for_fanout(intake_queue, intake_id, doc, match_result)
            schedule_after_save(fanout_doc)
        except Exception as exc:
            logger.error("[intake] fan-out scheduling failed (non-fatal): %s", exc)

        from dashboard.services.payment_links import payment_link_for

        return {
            "success": True,
            "intake_id": intake_id,
            "source": source,
            "defendant_name": def_full_name,
            "indemnitor_name": ind_full_name,
            "message": f"Intake received from {SOURCE_LABELS.get(source, source)}",
            "match": match_result,
            "payment_link": payment_link_for(source),
        }
    except Exception as e:
        logger.error(f"[intake] Failed to store intake {intake_id}: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  GET /api/intake/queue
#  Return pending intakes for the staff dashboard queue
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.get("/intake/queue")
async def intake_queue_list(
    status: str = Query(default="pending"),
    limit: int = Query(default=50),
    source: str = Query(default=""),
    counties: str = Query(default=""),
):
    """
    Return pending intakes for the staff dashboard queue.
    Mirrors getWixIntakeQueue() from GAS WixPortalIntegration.js.
    Returns the same schema expected by Queue.render() in Dashboard.html.
    """
    intake_queue = get_collection("intake_queue")
    status_filter = status
    limit = min(limit, 200)
    source_filter = source

    query: dict = {}
    if status_filter == "dismissed":
        query["desk_dismissed"] = True
    else:
        query["desk_dismissed"] = {"$ne": True}
        if status_filter and status_filter != "all":
            query["status"] = status_filter
    if source_filter:
        query["source"] = _normalize_source(source_filter)
    if counties:
        county_list = [c.strip() for c in counties.split(",") if c.strip()]
        if county_list:
            # Match bare "Lee" or labeled "Lee (FL)"
            regex_list = []
            for c in county_list:
                bare = re.sub(r"\s*\([A-Za-z]{2}\)$", "", c).strip()
                regex_list.append(
                    re.compile(rf"^{re.escape(bare)}(\s*\([A-Za-z]{{2}}\))?$", re.IGNORECASE)
                )
            query["defendant_county"] = {"$in": regex_list}

    try:
        cursor = intake_queue.find(query, {"_id": 0}).sort("created_at", -1).limit(limit)
        items = await cursor.to_list(length=limit) if hasattr(cursor, "to_list") else [doc async for doc in cursor]

        # Transform to Dashboard.html Queue.render() schema
        result = []
        for item in items:
            ind = item.get("indemnitor", {})
            def_ = item.get("defendant", {})
            raw = item.get("_raw", {})
            result.append({
                "IntakeID": item["intake_id"],
                "DefendantName": item.get("defendant_name", "Unknown"),
                "FullName": item.get("indemnitor_name", "Unknown"),
                "FirstName": ind.get("firstName", ""),
                "LastName": ind.get("lastName", ""),
                "Email": item.get("indemnitor_email", ""),
                "Phone": item.get("indemnitor_phone", ""),
                "Role": ind.get("relationship", "Indemnitor"),
                "Status": item.get("status", "pending"),
                "Timestamp": item["created_at"].isoformat() if hasattr(item.get("created_at"), "isoformat") else str(item.get("created_at", "")),
                "Source": item.get("source", ""),
                "SourceLabel": item.get("source_label", ""),
                "County": item.get("defendant_county", ""),
                "BookingNumber": item.get("defendant_booking_number", ""),
                # Matching fields
                "MatchedBookingNumber": item.get("matched_booking_number"),
                "MatchConfidence": item.get("match_confidence"),
                "MatchStrategy": item.get("match_strategy"),
                # Paperwork fields
                "PaperworkPacketId": item.get("paperwork_packet_id"),
                "PaperworkStatus": item.get("paperwork_status"),
                # AI fields
                "AI_Risk": item.get("ai_risk", ""),
                "AI_Score": item.get("ai_score"),
                "AI_Rationale": item.get("ai_rationale", ""),
                # Attribution / landing context (zero PII)
                "Landing": item.get("landing") or {},
                # Full indemnitor data for hydration
                "_original": {
                    **raw,
                    # Ensure all normalized indemnitor fields are present
                    "indemnitorFirstName": ind.get("firstName", ""),
                    "indemnitorMiddleName": ind.get("middleName", ""),
                    "indemnitorLastName": ind.get("lastName", ""),
                    "indemnitorDOB": ind.get("dob", ""),
                    "indemnitorSSN": ind.get("ssn", ""),
                    "indemnitorDL": ind.get("dl", ""),
                    "indemnitorDLState": ind.get("dlState", "FL"),
                    "indemnitorStreetAddress": ind.get("address", ""),
                    "indemnitorCity": ind.get("city", ""),
                    "indemnitorState": ind.get("state", "FL"),
                    "indemnitorZipCode": ind.get("zip", ""),
                    "indemnitorPhone": ind.get("phone", ""),
                    "indemnitorEmail": ind.get("email", ""),
                    "indemnitorEmployerName": ind.get("employer", ""),
                    "indemnitorEmployerPhone": ind.get("employerPhone", ""),
                    "indemnitorEmployerCity": ind.get("employerCity", ""),
                    "indemnitorEmployerState": ind.get("employerState", ""),
                    "indemnitorSupervisorName": ind.get("supervisor", ""),
                    "indemnitorSupervisorPhone": ind.get("supervisorPhone", ""),
                    "reference1Name": ind.get("ref1Name", ""),
                    "reference1Relation": ind.get("ref1Relation", ""),
                    "reference1Phone": ind.get("ref1Phone", ""),
                    "reference1Address": ind.get("ref1Address", ""),
                    "reference2Name": ind.get("ref2Name", ""),
                    "reference2Relation": ind.get("ref2Relation", ""),
                    "reference2Phone": ind.get("ref2Phone", ""),
                    "reference2Address": ind.get("ref2Address", ""),
                },
            })

        return {
            "success": True,
            "intakes": result,
            "count": len(result),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        logger.error(f"[intake] queue list error: {e}")
        return JSONResponse({"success": False, "error": str(e), "intakes": []}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  GET /api/intake/<intake_id>
#  Get a single intake record by ID
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.get("/intake/{intake_id}")
async def intake_get(intake_id: str):
    """Fetch a single intake record by ID."""
    intake_queue = get_collection("intake_queue")
    try:
        item = await intake_queue.find_one({"intake_id": intake_id}, {"_id": 0})
        if not item:
            return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)
        # Serialize datetime
        if hasattr(item.get("created_at"), "isoformat"):
            item["created_at"] = item["created_at"].isoformat()
        if hasattr(item.get("updated_at"), "isoformat"):
            item["updated_at"] = item["updated_at"].isoformat()
        return {"success": True, "intake": item}
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/intake/<intake_id>/match
#  Phase 4: Run the matching engine on a specific intake record
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.post("/intake/{intake_id}/match")
async def intake_match(intake_id: str):
    """
    Run the Phase 4 matching engine on a specific intake record.
    Returns best match + candidates for staff review.
    """
    intake_queue = get_collection("intake_queue")
    try:
        intake_doc = await intake_queue.find_one({"intake_id": intake_id}, {"_id": 0})
        if not intake_doc:
            return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)

        from dashboard.services.matching_engine import MatchingEngine
        engine = MatchingEngine(get_db())
        result = await engine.match_intake(intake_doc)
        return {"success": True, **result}
    except Exception as e:
        logger.error(f"[intake] match error for {intake_id}: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/intake/<intake_id>/process
#  Mark intake as in_progress and return full hydration payload
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.post("/intake/{intake_id}/process")
async def intake_process(intake_id: str):
    """
    Mark intake as in_progress and return the full hydration payload.
    Called when staff clicks 'Process' in the queue.
    Mirrors Queue.process() from Dashboard.html.
    """
    intake_queue = get_collection("intake_queue")
    try:
        now = datetime.now(timezone.utc)
        result = await intake_queue.find_one_and_update(
            {"intake_id": intake_id},
            {"$set": {"status": "in_progress", "updated_at": now, "processed_at": now}},
            return_document=True,
        )
        if not result:
            return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)

        ind = result.get("indemnitor", {})
        def_ = result.get("defendant", {})

        # Return the hydration payload that the frontend uses to populate the bond form
        return {
            "success": True,
            "intake_id": intake_id,
            "status": "in_progress",
            "hydration": {
                "indemnitor": {
                    "firstName": ind.get("firstName", ""),
                    "middleName": ind.get("middleName", ""),
                    "lastName": ind.get("lastName", ""),
                    "relationship": ind.get("relationship", ""),
                    "dob": ind.get("dob", ""),
                    "ssn": ind.get("ssn", ""),
                    "dl": ind.get("dl", ""),
                    "dlState": ind.get("dlState", "FL"),
                    "phone": ind.get("phone", ""),
                    "email": ind.get("email", ""),
                    "address": ind.get("address", ""),
                    "city": ind.get("city", ""),
                    "state": ind.get("state", "FL"),
                    "zip": ind.get("zip", ""),
                    "employer": ind.get("employer", ""),
                    "employerPhone": ind.get("employerPhone", ""),
                    "employerCity": ind.get("employerCity", ""),
                    "employerState": ind.get("employerState", ""),
                    "supervisor": ind.get("supervisor", ""),
                    "supervisorPhone": ind.get("supervisorPhone", ""),
                    "ref1Name": ind.get("ref1Name", ""),
                    "ref1Relation": ind.get("ref1Relation", ""),
                    "ref1Phone": ind.get("ref1Phone", ""),
                    "ref1Address": ind.get("ref1Address", ""),
                    "ref2Name": ind.get("ref2Name", ""),
                    "ref2Relation": ind.get("ref2Relation", ""),
                    "ref2Phone": ind.get("ref2Phone", ""),
                    "ref2Address": ind.get("ref2Address", ""),
                },
                "defendant": {
                    "name": def_.get("name", ""),
                    "firstName": def_.get("firstName", ""),
                    "lastName": def_.get("lastName", ""),
                    "dob": def_.get("dob", ""),
                    "facility": def_.get("facility", ""),
                    "county": def_.get("county", ""),
                    "bookingNumber": def_.get("bookingNumber", ""),
                    "charges": def_.get("charges", ""),
                    "bondAmount": def_.get("bondAmount", ""),
                },
                "source": result.get("source", ""),
                "source_label": result.get("source_label", ""),
                "consent_given": result.get("consent_given", False),
                "gps_latitude": result.get("gps_latitude"),
                "gps_longitude": result.get("gps_longitude"),
                # Matching context
                "matched_booking_number": result.get("matched_booking_number"),
                "match_confidence": result.get("match_confidence"),
                "match_strategy": result.get("match_strategy"),
                # Attribution / landing context (zero PII)
                "landing": result.get("landing") or {},
            },
        }
    except Exception as e:
        logger.error(f"[intake] process error for {intake_id}: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/intake/<intake_id>/archive
#  Mark intake as done / archived (remove from queue)
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.post("/intake/{intake_id}/archive")
async def intake_archive(intake_id: str):
    """
    Mark intake as archived (done).
    Mirrors Queue.archive() from Dashboard.html.
    """
    intake_queue = get_collection("intake_queue")
    try:
        now = datetime.now(timezone.utc)
        result = await intake_queue.update_one(
            {"intake_id": intake_id},
            {"$set": {"status": "archived", "updated_at": now, "archived_at": now}},
        )
        if result.matched_count == 0:
            return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)
        return {"success": True, "intake_id": intake_id, "status": "archived"}
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  PATCH /api/intake/<intake_id>
#  Update intake fields (e.g., AI risk score, GAS sync status)
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.patch("/intake/{intake_id}")
async def intake_update(request: Request, intake_id: str):
    """Update intake fields. Used by AI risk engine and GAS sync callbacks."""
    intake_queue = get_collection("intake_queue")
    data = await request.json() or {}
    allowed_fields = {
        "status", "ai_risk", "ai_score", "ai_rationale",
        "gas_sync_status", "gas_sync_timestamp",
        "defendant_booking_number", "defendant_county",
        "notes", "matched_booking_number",
        "paperwork_packet_id", "paperwork_status",
        "full_name", "email", "phone", "defendant_name", "county", "booking_number"
    }
    updates = {k: v for k, v in data.items() if k in allowed_fields}
    if not updates:
        return JSONResponse({"success": False, "error": "No valid fields to update"}, status_code=400)
    updates["updated_at"] = datetime.now(timezone.utc)
    try:
        result = await intake_queue.update_one(
            {"intake_id": intake_id},
            {"$set": updates},
        )
        if result.matched_count == 0:
            return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)
        return {"success": True, "intake_id": intake_id, "updated": list(updates.keys())}
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
#  GET /api/intake/stats
#  Queue statistics by source and status
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.get("/intake/stats")
async def intake_stats():
    """Return queue statistics — count by source and status."""
    intake_queue = get_collection("intake_queue")
    try:
        pipeline = [
            {"$group": {
                "_id": {"source": "$source", "status": "$status"},
                "count": {"$sum": 1},
            }},
            {"$sort": {"_id.source": 1, "_id.status": 1}},
        ]
        cursor = intake_queue.aggregate(pipeline)
        rows = await cursor.to_list(length=200)

        total_pending = await intake_queue.count_documents({"status": "pending"})
        total_all = await intake_queue.estimated_document_count()
        total_matched = await intake_queue.count_documents(
            {"matched_booking_number": {"$exists": True, "$ne": None}}
        )

        by_source: dict = {}
        by_status: dict = {}
        for row in rows:
            src = row["_id"]["source"]
            sts = row["_id"]["status"]
            cnt = row["count"]
            by_source.setdefault(src, 0)
            by_source[src] += cnt
            by_status.setdefault(sts, 0)
            by_status[sts] += cnt

        return {
            "success": True,
            "total": total_all,
            "pending": total_pending,
            "matched": total_matched,
            "by_source": by_source,
            "by_status": by_status,
        }
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


async def _promote_auto_payment_link(
    *,
    bond_doc: dict,
    intake_doc: dict,
    matched_booking: str,
    defendant_name: str,
) -> dict:
    """Intake-promote legacy payment-link auto send.

    Behind DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK (DEFAULT OFF; any enabled
    value — webhook-style or "all" — enables this path). Even when on, the
    service sends only with a staff-confirmed premium (premium_confirmed_*);
    the 10% ``premium`` estimate on bond_doc never counts → premium_unconfirmed.
    No amount is passed: auto sends ignore caller-supplied amounts.
    """
    from dashboard.services.legacy_payment_link_switch import (
        legacy_payment_link_enabled,
    )

    if not legacy_payment_link_enabled():
        return {"skipped": True, "reason": "switch_off", "source": "intake_promote"}
    from dashboard.services.packet_payment_link_service import (
        maybe_send_packet_payment_link,
    )

    return await maybe_send_packet_payment_link(
        packet_id=str(bond_doc.get("paperwork_packet_id") or "").strip(),
        booking_number=matched_booking,
        amount=None,
        phone=bond_doc.get("indemnitor_phone") or "",
        email=bond_doc.get("indemnitor_email") or "",
        defendant_name=defendant_name,
        bond_doc=bond_doc,
        intake_doc=intake_doc,
        source="intake_promote",
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/intake/<intake_id>/promote
#  Atomic intake-to-case transition: validates match, creates active_bonds,
#  assigns POA from inventory, archives intake, and creates audit trail.
#  Enforces The Chain: Match → BondCase → Packet → Signature → Payment
# ═══════════════════════════════════════════════════════════════════════════════
@intake_bp.post("/intake/{intake_id}/promote")
async def intake_promote(request: Request, intake_id: str):
    """
    Atomically promote a matched intake to an active bond case.

    Prerequisites (enforced):
      1. Intake exists and has status 'pending' or 'in_progress'
      2. Intake has a validated match (matched_booking_number exists)
      3. Surety is specified ('osi' or 'palmetto')
      4. POA is available from the correct surety's inventory

    Creates:
      1. active_bonds document (liability tracking anchor)
      2. Updates poa_inventory (marks POA as assigned)
      3. Archives the intake record (status → 'promoted')
      4. Creates audit_events entry (immutable trail)
      5. Publishes SSE event to dashboard

    Body (optional overrides):
        {
            "surety": "osi",             // Required: "osi" or "palmetto"
            "case_number": "25-CF-1234", // Optional: court case number
            "court_date": "2025-06-15",  // Optional
            "court_time": "8:30 AM",     // Optional
            "court_location": "...",     // Optional
            "agent_name": "Brendan",     // Optional, defaults to system
            "notes": "Walk-in client"    // Optional
        }
    """
    from dashboard.routers.events import publish_event

    data = (await request.json()) or {}
    now = datetime.now(timezone.utc)

    # ── 1. Load and validate intake ──────────────────────────────────────────
    intake_queue = get_collection("intake_queue")
    intake_doc = await intake_queue.find_one({"intake_id": intake_id})
    if not intake_doc:
        return JSONResponse({"success": False, "error": f"Intake {intake_id} not found"}, status_code=404)

    current_status = intake_doc.get("status", "")
    if current_status not in ("pending", "in_progress"):
        return JSONResponse(status_code=409, content={
            "success": False,
            "error": f"Intake {intake_id} cannot be promoted — current status is '{current_status}'. "
                     f"Only 'pending' or 'in_progress' intakes can be promoted."
        })

    # ── 2. Validate match exists ─────────────────────────────────────────────
    matched_booking = intake_doc.get("matched_booking_number")
    matched_county = intake_doc.get("matched_county") or intake_doc.get("defendant_county", "")
    match_confidence = intake_doc.get("match_confidence")

    if not matched_booking:
        return JSONResponse(status_code=422, content={
            "success": False,
            "error": "Cannot promote: intake has no validated match. "
                     "Run /api/intake/<id>/match first to link a defendant."
        })

    # ── 3. Validate surety ───────────────────────────────────────────────────
    surety = (data.get("surety") or "").lower().strip()
    from dashboard.services.surety_registry import is_supported_surety  # active sureties only
    if not is_supported_surety(surety):
        return JSONResponse(status_code=400, content={
            "success": False,
            "error": "surety is required and must be 'osi' or 'palmetto'."
        })

    # ── 4. Check for duplicate bond (idempotent) ─────────────────────────────
    active_bonds = get_collection("active_bonds")
    existing_bond = await active_bonds.find_one({"booking_number": matched_booking})
    if existing_bond:
        return JSONResponse(status_code=409, content={
            "success": False,
            "error": f"Bond already exists for booking {matched_booking}. "
                     f"Use /api/bonds/record to update existing bonds.",
            "existing_bond_status": existing_bond.get("status"),
        })

    # ── 5. Extract defendant and indemnitor data ─────────────────────────────
    ind = intake_doc.get("indemnitor", {})
    def_ = intake_doc.get("defendant", {})

    defendant_name = intake_doc.get("defendant_name", def_.get("name", "Unknown"))
    indemnitor_name = intake_doc.get("indemnitor_name", "Unknown")

    # Bond amount comes from the county source or an explicit staff override.
    # A blank or $0 amount is not a bond. Do not invent one and do not take a power.
    if "bond_amount" in data:
        raw_bond = data.get("bond_amount")
    elif "bondAmount" in data:
        raw_bond = data.get("bondAmount")
    else:
        raw_bond = def_.get("bondAmount")
        if raw_bond in (None, ""):
            raw_bond = def_.get("bond_amount")
    bond_amount = None
    if raw_bond not in (None, ""):
        try:
            bond_amount = float(str(raw_bond).replace(",", "").replace("$", "").strip())
        except (ValueError, TypeError):
            bond_amount = None
    if bond_amount is None or bond_amount <= 0:
        return JSONResponse(status_code=422, content={
            "success": False,
            "error": "Cannot promote: bond amount is blank or $0. "
                     "Enter the county bond amount before a power can be assigned.",
        })

    # ── 6. Auto-assign POA from inventory ────────────────────────────────────
    poa_inventory = get_collection("poa_inventory")

    # Find the right POA tier: smallest max_bond that covers this bond amount
    poa_query = {
        "surety_id": surety,
        "status": "available",
        "max_bond_value": {"$gte": bond_amount},
    }
    poa_doc = await poa_inventory.find_one(
        poa_query,
        sort=[("max_bond_value", 1), ("poa_number", 1)],  # Smallest sufficient, lowest number
    )

    if not poa_doc:
        return JSONResponse(status_code=422, content={
            "success": False,
            "error": f"No available POA in {surety.upper()} inventory for bond amount ${bond_amount:,.2f}. "
                     f"Assign a POA manually via /api/bonds/record."
        })

    poa_number = poa_doc["poa_number"]
    poa_full = poa_doc.get("poa_full", poa_number)

    # ── 7. Create active_bonds document (THE bond case) ──────────────────────
    case_number = data.get("case_number", "").strip()
    court_date = data.get("court_date", "").strip()
    court_time = data.get("court_time", "").strip()
    court_location = data.get("court_location", "").strip()
    agent_name = (data.get("agent_name") or "").strip() or "Dashboard"
    notes = data.get("notes", "").strip()

    bond_doc = {
        "booking_number": matched_booking,
        "defendant_name": defendant_name,
        "county": matched_county,
        "facility": def_.get("facility", intake_doc.get("defendant_facility", "")),
        "bond_amount": bond_amount,
        "premium": bond_amount * 0.10,  # Standard 10% premium (ESTIMATE)
        # Marks the 10% figure as an estimate: swipesimple_invoice_service
        # refuses to invoice it (premium_estimate_unconfirmed) until staff
        # enter the real premium (Write Bond → premium_cents) or confirm it.
        "premium_is_estimate": True,
        "premium_source": "estimate_10pct_intake_promote",
        "insurance_company": surety.upper(),
        "poa_number": poa_number,
        "poa_full": poa_full,
        "case_number": case_number,
        "charges": def_.get("charges", ""),
        "court_date": court_date,
        "court_time": court_time,
        "court_location": court_location,
        # Date-only for surety reports (matches POA execute; lexicographic Mongo windows)
        "bond_date": now.strftime("%Y-%m-%d"),
        "status": "active",
        "source": "intake_promotion",
        "intake_id": intake_id,
        "agent_name": agent_name,
        # Indemnitor
        "indemnitor_name": indemnitor_name,
        "indemnitor_phone": intake_doc.get("indemnitor_phone", ind.get("phone", "")),
        "indemnitor_email": intake_doc.get("indemnitor_email", ind.get("email", "")),
        "indemnitor_relationship": ind.get("relationship", ""),
        # Defendant contact & secondary anchors
        "defendant_phone": def_.get("phone") or "",
        "defendant_email": def_.get("email") or "",
        "employer_name": def_.get("employer") or "",
        "employer_phone": def_.get("employerPhone") or "",
        "employer_address": def_.get("employerAddress") or "",
        "vehicle_make": def_.get("vehicleMake") or "",
        "vehicle_model": def_.get("vehicleModel") or "",
        "vehicle_year": def_.get("vehicleYear") or "",
        "vehicle_color": def_.get("vehicleColor") or "",
        "vehicle_plate": def_.get("vehiclePlate") or "",
        "vehicle_vin": def_.get("vehicleVIN") or "",
        "emergency_contact_name": def_.get("emergencyName") or "",
        "emergency_contact_phone": def_.get("emergencyPhone") or "",
        "emergency_contact_relation": def_.get("emergencyRelation") or "",
        # Matching metadata
        "match_confidence": match_confidence,
        "match_strategy": intake_doc.get("match_strategy"),
        # Payment tracking
        "payment_status": "pending",
        "payment_received": False,
        "total_paid": 0.0,
        # Paperwork tracking
        "paperwork_packet_id": intake_doc.get("paperwork_packet_id"),
        "paperwork_status": intake_doc.get("paperwork_status"),
        # Check-in
        "check_in_required": False,
        "notes": notes,
        "landing": intake_doc.get("landing") or {},
        "created_at": now,
        "updated_at": now,
    }

    await active_bonds.insert_one(bond_doc)
    logger.info(
        "[intake] PROMOTED %s → active bond: %s (%s, %s, $%.2f, POA %s)",
        intake_id, matched_booking, defendant_name, surety.upper(), bond_amount, poa_number,
    )

    # ── 7a. Auto payment link + court calendar seed (soft-fail) ───────────────
    # Behind the SAME owner switch as DocuSeal completion
    # (DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK, DEFAULT OFF — any enabled value
    # enables this path). Even when on, the service sends ONLY with a
    # staff-confirmed premium (premium_confirmed_*); the 10% "premium" written
    # into bond_doc above is an estimate and never counts → premium_unconfirmed.
    try:
        pay_result = await _promote_auto_payment_link(
            bond_doc=bond_doc,
            intake_doc=intake_doc,
            matched_booking=matched_booking,
            defendant_name=defendant_name,
        )
        logger.info(
            "[intake] payment_link auto-dispatch skipped=%s delivered=%s reason=%s",
            pay_result.get("skipped"),
            pay_result.get("delivered"),
            pay_result.get("reason") or ("error" if pay_result.get("error") else None),
        )
    except Exception as pay_exc:
        logger.warning("[intake] payment_link auto-dispatch failed (non-fatal) err_type=%s", type(pay_exc).__name__)

    # ── 7a2. Opt-in Share Invoice (SwipeSimple draft + copy_link) — gated OFF ─
    # Requires SWIPESIMPLE_SHARE_INVOICE_ON_PROMOTE=1. Live HTTP still needs
    # SWIPESIMPLE_LIVE=1. STAGE ONLY: this automated hook always passes
    # dispatch=False, so it never texts/emails the payment link — even if
    # SWIPESIMPLE_DISPATCH_LIVE=1. Customer dispatch happens only via an
    # explicit dispatch=True caller + SWIPESIMPLE_DISPATCH_LIVE.
    # Soft-fail: never blocks promote. See SWIPESIMPLE_PRODUCTION_CHECKLIST.md.
    try:
        from dashboard.services.swipesimple_invoice_service import (
            maybe_issue_share_invoice_for_bond,
            share_invoice_on_promote_enabled,
        )

        if share_invoice_on_promote_enabled():
            share_bond_id = str(
                bond_doc.get("bond_case_id")
                or bond_doc.get("bond_id")
                or matched_booking
                or ""
            ).strip()
            if share_bond_id:
                share_result = await maybe_issue_share_invoice_for_bond(
                    share_bond_id,
                    channel="imessage",
                    dispatch=False,  # stage only — automated hooks never dispatch
                    source="intake_promote",
                )
                logger.info(
                    "[intake] share_invoice booking=%s ok=%s idempotent=%s dispatch_sent=%s",
                    matched_booking,
                    share_result.get("ok"),
                    (share_result.get("create") or {}).get("idempotent"),
                    (share_result.get("dispatch") or {}).get("sent"),
                )
            else:
                logger.info("[intake] share_invoice skipped — no bond id")
        else:
            logger.info(
                "[intake] share_invoice skipped — SWIPESIMPLE_SHARE_INVOICE_ON_PROMOTE not set"
            )
    except Exception as share_exc:
        logger.warning("[intake] share_invoice failed (non-fatal): %s", share_exc)

    try:
        from dashboard.services.bond_court_seed_service import (
            seed_court_calendar_for_bond,
        )

        seed_result = await seed_court_calendar_for_bond(
            bond=bond_doc,
            booking_number=matched_booking,
            source="intake_promote",
        )
        logger.info(
            "[intake] court seed booking=%s success=%s reason=%s gcal=%s",
            matched_booking,
            seed_result.get("success"),
            seed_result.get("reason"),
            (seed_result.get("gcal") or {}).get("status"),
        )
    except Exception as seed_exc:
        logger.warning("[intake] court seed failed (non-fatal): %s", seed_exc)

    # ── 7b. Register Vehicle Watch if vehicle plate is provided ──────────────
    if bond_doc.get("vehicle_plate"):
        try:
            from dashboard.services.geo_intelligence import GeoIntelligenceService
            geo_svc = GeoIntelligenceService()
            vehicle_info = {
                "make": bond_doc.get("vehicle_make", ""),
                "model": bond_doc.get("vehicle_model", ""),
                "year": bond_doc.get("vehicle_year", ""),
                "color": bond_doc.get("vehicle_color", ""),
                "plate": bond_doc.get("vehicle_plate", ""),
                "vin": bond_doc.get("vehicle_vin", ""),
            }
            await geo_svc.add_vehicle_watch(
                booking_number=matched_booking,
                vehicle_info=vehicle_info,
                reason="Intake secondary anchor registration",
            )
            logger.info("[intake] Auto-registered vehicle watch for %s (%s)", matched_booking, bond_doc.get("vehicle_plate"))
        except Exception as v_err:
            logger.warning("[intake] Failed to auto-register vehicle watch: %s", v_err)

    # ── 7c. Trigger Auto-OSINT Footprint Scan (Holehe, Ignorant, etc.) ────────
    try:
        from dashboard.services.auto_osint_trigger import trigger_auto_osint_profiling
        await trigger_auto_osint_profiling(bond_doc, actor="intake_promotion")
    except Exception as osint_err:
        logger.warning("[intake] Failed to dispatch auto-OSINT scan: %s", osint_err)

    # ── 8. Mark POA as assigned ──────────────────────────────────────────────
    await poa_inventory.update_one(
        {"poa_number": poa_number, "surety_id": surety},
        {"$set": {
            "status": "assigned",
            "bond_case_id": matched_booking,
            "defendant_name": defendant_name,
            "used_at": now.isoformat(),
        }},
    )

    # ── 9. Archive the intake (status → 'promoted') ──────────────────────────
    await intake_queue.update_one(
        {"intake_id": intake_id},
        {"$set": {
            "status": "promoted",
            "promoted_at": now,
            "promoted_to_booking": matched_booking,
            "promoted_surety": surety.upper(),
            "promoted_poa": poa_number,
            "updated_at": now,
        }},
    )

    # ── 10. Update arrest record with bond status ────────────────────────────
    try:
        arrests = get_collection("arrests")
        await arrests.update_one(
            {"booking_number": matched_booking},
            {"$set": {
                "bond_written": True,
                "bond_written_at": now.isoformat(),
                "bond_poa_number": poa_number,
                "bond_surety": surety.upper(),
                "bond_premium": bond_amount * 0.10,
            }},
        )
    except Exception as exc:
        logger.warning("[intake] arrest update during promote failed: %s", exc)

    # ── 11. Audit event (immutable) ──────────────────────────────────────────
    try:
        audit_col = get_collection("audit_events")
        await audit_col.insert_one({
            "event_type": "intake_promoted_to_bond",
            "entity_id": matched_booking,
            "entity_type": "bond_case",
            "intake_id": intake_id,
            "defendant_name": defendant_name,
            "indemnitor_name": indemnitor_name,
            "county": matched_county,
            "bond_amount": bond_amount,
            "premium": bond_amount * 0.10,
            "surety": surety.upper(),
            "poa_number": poa_number,
            "match_confidence": match_confidence,
            "agent_name": agent_name,
            "source": "intake_promotion",
            "timestamp": now,
        })
    except Exception as exc:
        logger.warning("[intake] audit log error during promote: %s", exc)

    # ── 12. SSE event to dashboard ───────────────────────────────────────────
    try:
        await publish_event("intake_promoted", {
            "intake_id": intake_id,
            "booking_number": matched_booking,
            "defendant_name": defendant_name,
            "indemnitor_name": indemnitor_name,
            "surety": surety.upper(),
            "poa_number": poa_number,
            "bond_amount": bond_amount,
        })
    except Exception:
        pass

    # ── 13. Slack alert ──────────────────────────────────────────────────────
    # Bond case created from intake -> #new-cases
    slack_url = os.getenv("SLACK_WEBHOOK_LEADS") or os.getenv("SLACK_WEBHOOK_URL", "")
    if slack_url:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=5) as client:
                await client.post(slack_url, json=redact_internal_keys({
                    "text": (
                        f"☘️ *Bond Case Created from Intake*\n"
                        f"Defendant: *{defendant_name}*\n"
                        f"Booking: `{matched_booking}`\n"
                        f"County: {matched_county}\n"
                        f"Bond: *${bond_amount:,.2f}*\n"
                        f"Surety: {surety.upper()} | POA: {poa_number}\n"
                        f"Indemnitor: {indemnitor_name}\n"
                        f"Source: Intake Promotion ({intake_id})"
                    )
                }))
        except Exception as exc:
            logger.warning("[intake] Slack alert failed during promote: %s", exc)

    logger.info(
        "☘️ INTAKE PROMOTED — %s → Booking: %s | %s | $%.2f | %s | POA: %s",
        intake_id, matched_booking, defendant_name, bond_amount, surety.upper(), poa_number,
    )

    return {
        "success": True,
        "message": f"Intake {intake_id} promoted to active bond",
        "intake_id": intake_id,
        "booking_number": matched_booking,
        "defendant_name": defendant_name,
        "indemnitor_name": indemnitor_name,
        "bond_amount": bond_amount,
        "premium": bond_amount * 0.10,
        "surety": surety.upper(),
        "poa_number": poa_number,
        "poa_full": poa_full,
        "status": "active",
    }