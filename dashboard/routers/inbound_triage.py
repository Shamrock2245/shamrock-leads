"""Unified Live Inbound Triage Queue for Super CRM.

Surfaces every active inbound lead across ALL referral sources (Wix Application
Wizard, Wix Contact Form, Paperwork PIN Portal, ElevenLabs Voice AI, Telegram,
Walk-In / Kiosk, Manual) in one live SLA-timed action queue with:
  - 1-click Claim / Unclaim (prevents two agents from double-texting a family)
  - 1-click Text Paperwork Portal Link via BlueBubbles (blocks 727, never Twilio)
  - Immutable audit logging on ``audit_events``

Zero new MongoDB collections: uses existing ``intake_queue`` and ``audit_events``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from core.booking_identity import redact_internal_keys
from dashboard.deps import get_collection

logger = logging.getLogger(__name__)

inbound_triage_bp = APIRouter(prefix="/api/triage", tags=["inbound_triage"])

_CLOSED_STATUSES = frozenset(
    {"archived", "promoted", "completed", "dismissed", "closed", "cancelled", "canceled", "spam"}
)

_SOURCE_BADGES: dict[str, str] = {
    "wix_webhook": "Website Wizard",
    "wix_portal": "Website Portal",
    "wix_contact": "Contact Form",
    "pin_portal": "PIN Portal",
    "shannon_voice": "Voice AI",
    "shannon": "Voice AI",
    "elevenlabs_voice": "Voice AI",
    "telegram": "Telegram",
    "telegram_miniapp": "Telegram App",
    "telegram_mini_app": "Telegram App",
    "kiosk": "Lobby Kiosk",
    "walk_in": "Walk-In",
    "phone_call": "Phone Call",
    "bookmarklet": "Bookmarklet",
    "manual_entry": "Manual CRM",
    "shamrock-leads-dashboard": "Dashboard",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _phone_digits(raw: Any) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits[-10:] if len(digits) >= 10 else digits


def _desk_session(request: Request) -> dict[str, Any] | None:
    """Staff/admin session. Machine-key-only and sub-agent/recovery are refused."""
    from dashboard.auth.pin_middleware import get_session_from_request

    sess = get_session_from_request(request)
    if not isinstance(sess, dict) or not sess.get("auth"):
        return None
    if str(sess.get("role") or "") in ("sub_agent", "recovery"):
        return None
    return sess


def _actor_label(request: Request, sess: dict[str, Any] | None = None) -> str:
    session = sess if isinstance(sess, dict) else _desk_session(request) or {}
    for key in ("email", "agent_name"):
        val = str(session.get(key) or "").strip()
        if val:
            return val[:64]
    return "Staff"


def _session_required():
    return JSONResponse({"success": False, "error": "staff_session_required"}, status_code=401)


# Claims written before the session-email actor existed. The old label fell
# through to the literal "Staff" because request.state had no staff_email.
_LEGACY_CLAIMANTS = ("Staff", "staff")


def _claim_match(intake_id: str, actor: str) -> dict[str, Any]:
    """Compare-and-set: free, ours, or a legacy placeholder. Not someone else's."""
    return {
        "intake_id": intake_id,
        "$or": [
            {"claimed_by": {"$in": [None, "", actor, *_LEGACY_CLAIMANTS]}},
            {"claimed_by": {"$exists": False}},
        ],
    }


def _unclaim_match(intake_id: str, actor: str, *, admin_release: bool) -> dict[str, Any]:
    """Owner or legacy placeholder. God-Admin may release any live claim."""
    if admin_release:
        return {"intake_id": intake_id, "claimed_by": {"$nin": [None, ""]}}
    return {"intake_id": intake_id, "claimed_by": {"$in": [actor, *_LEGACY_CLAIMANTS]}}


def _source_label(raw: Any) -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return "Inbound"
    return _SOURCE_BADGES.get(key, key.replace("_", " ").title()[:24])


def _extract_contact_phone(doc: dict[str, Any]) -> str:
    ind = doc.get("indemnitor") if isinstance(doc.get("indemnitor"), dict) else {}
    for candidate in (
        doc.get("indemnitor_phone"),
        doc.get("phone"),
        doc.get("caller_phone"),
        ind.get("phone"),
        ind.get("cell"),
    ):
        last10 = _phone_digits(candidate)
        if len(last10) == 10 and last10 != "7272952245":
            return f"+1{last10}"
    return ""


def _build_portal_handoff_url(doc: dict[str, Any]) -> str:
    """Build a non-PII paperwork.shamrockbailbonds.biz launch URL for an intake."""
    base = (os.getenv("PAPERWORK_PUBLIC_URL") or "https://paperwork.shamrockbailbonds.biz").rstrip("/")
    params: dict[str, str] = {"source": "crm_triage"}
    county = str(doc.get("matched_county") or doc.get("defendant_county") or "").strip()
    if county:
        params["county"] = county
    booking = str(doc.get("matched_booking_number") or doc.get("defendant_booking_number") or "").strip()
    # Keep URL strictly free of names/phones/emails; booking ref only if already matched.
    if booking and doc.get("status") == "matched":
        params["role"] = "indemnitor"
    return f"{base}/?{urlencode(params)}"


@inbound_triage_bp.get("/queue")
async def get_triage_queue(
    request: Request,
    limit: int = Query(default=25, ge=1, le=60),
    include_claimed: bool = Query(default=True),
):
    """Return active inbound leads across all referral sources sorted newest first."""
    if _desk_session(request) is None:
        return _session_required()
    col = get_collection("intake_queue")
    query: dict[str, Any] = {"status": {"$nin": list(_CLOSED_STATUSES)}}
    if not include_claimed:
        query["claimed_by"] = {"$in": [None, ""]}

    rows = await col.find(
        query,
        {
            "_id": 0,
            "intake_id": 1,
            "source": 1,
            "source_detail": 1,
            "status": 1,
            "defendant_name": 1,
            "indemnitor_name": 1,
            "indemnitor": 1,
            "indemnitor_phone": 1,
            "phone": 1,
            "caller_phone": 1,
            "defendant_county": 1,
            "matched_county": 1,
            "defendant": 1,
            "bond_amount": 1,
            "notes": 1,
            "landing": 1,
            "claimed_by": 1,
            "claimed_at": 1,
            "portal_link_sent_at": 1,
            "created_at": 1,
            "updated_at": 1,
        },
    ).sort("created_at", -1).limit(limit).to_list(length=limit)

    now = _now()
    items: list[dict[str, Any]] = []
    unclaimed_count = 0

    for doc in rows:
        created_dt = _parse_dt(doc.get("created_at")) or _parse_dt(doc.get("updated_at")) or now
        elapsed = max(0, int((now - created_dt).total_seconds()))
        claimed_by = str(doc.get("claimed_by") or "").strip()
        if not claimed_by:
            unclaimed_count += 1

        if claimed_by:
            sla_level = "claimed"
        elif elapsed >= 900:
            sla_level = "urgent"
        elif elapsed >= 300:
            sla_level = "warn"
        else:
            sla_level = "fresh"

        phone = _extract_contact_phone(doc)
        d = doc.get("defendant") if isinstance(doc.get("defendant"), dict) else {}
        landing = doc.get("landing") if isinstance(doc.get("landing"), dict) else {}
        ind = doc.get("indemnitor") if isinstance(doc.get("indemnitor"), dict) else {}
        ind_name = str(doc.get("indemnitor_name") or "").strip()
        if not ind_name or ind_name.lower() == "unknown":
            ind_name = " ".join(p for p in (ind.get("firstName"), ind.get("lastName")) if p).strip()

        items.append(
            {
                "intake_id": str(doc.get("intake_id") or ""),
                "source": str(doc.get("source") or ""),
                "source_label": _source_label(doc.get("source")),
                "status": str(doc.get("status") or "pending"),
                "defendant_name": str(doc.get("defendant_name") or d.get("fullName") or "").strip(),
                "indemnitor_name": ind_name,
                "county": str(doc.get("matched_county") or doc.get("defendant_county") or d.get("county") or "").strip(),
                "bond_amount": str(doc.get("bond_amount") or d.get("bondAmount") or "").strip(),
                "has_phone": bool(phone),
                "phone_last4": phone[-4:] if phone else "",
                "utm_source": str(landing.get("utm_source") or "").strip(),
                "landing_county": str(landing.get("landing_county") or "").strip(),
                "notes": str(doc.get("notes") or "").strip()[:140],
                "claimed_by": claimed_by,
                "claimed_at": str(doc.get("claimed_at") or ""),
                "portal_link_sent_at": str(doc.get("portal_link_sent_at") or ""),
                "elapsed_seconds": elapsed,
                "sla_level": sla_level,
                "created_at": created_dt.isoformat(),
            }
        )

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "unclaimed_count": unclaimed_count,
                "total_count": len(items),
                "items": items,
            }
        )
    )


@inbound_triage_bp.post("/{intake_id}/claim")
async def claim_triage_item(intake_id: str, request: Request):
    """Claim (or unclaim) an inbound lead so two bondsmen never double-contact a family."""
    try:
        body = await request.json() or {}
    except Exception:
        body = {}

    sess = _desk_session(request)
    if sess is None:
        return _session_required()
    action = str(body.get("action") or "claim").strip().lower()
    if action not in ("claim", "unclaim"):
        return JSONResponse({"success": False, "error": "invalid_action"}, status_code=400)
    # Actor comes from the session. A body actor cannot spoof the audit trail.
    actor = _actor_label(request, sess)
    now_iso = _now().isoformat()

    from dashboard.auth.pin_middleware import session_is_god_admin

    admin_release = action == "unclaim" and session_is_god_admin(request)
    col = get_collection("intake_queue")
    if action == "unclaim":
        upd = {"claimed_by": "", "claimed_at": "", "triage_status": "unclaimed", "updated_at": now_iso}
        match = _unclaim_match(intake_id, actor, admin_release=admin_release)
    else:
        upd = {"claimed_by": actor, "claimed_at": now_iso, "triage_status": "claimed", "updated_at": now_iso}
        match = _claim_match(intake_id, actor)

    prior = await col.find_one_and_update(match, {"$set": upd})
    if not isinstance(prior, dict):
        existing = await col.find_one({"intake_id": intake_id}, {"_id": 0, "claimed_by": 1})
        if not isinstance(existing, dict):
            return JSONResponse({"success": False, "error": "intake_not_found"}, status_code=404)
        held_by = str(existing.get("claimed_by") or "")
        if action == "unclaim":
            return JSONResponse(
                {"success": False, "error": "not_claimed" if not held_by else "claim_held", "claimed_by": held_by},
                status_code=409,
            )
        return JSONResponse(
            {"success": False, "error": "already_claimed", "claimed_by": held_by},
            status_code=409,
        )
    previous = str(prior.get("claimed_by") or "")

    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "inbound_triage",
                    "event_type": f"triage_{action}",
                    "intake_id": intake_id,
                    "actor": actor,
                    "previous_claimed_by": previous,
                    "admin_release": admin_release and previous not in ("", actor, *_LEGACY_CLAIMANTS),
                    "legacy_claim": previous in _LEGACY_CLAIMANTS,
                    "timestamp": now_iso,
                }
            )
        )
    except Exception:
        pass

    return JSONResponse(
        {
            "success": True,
            "intake_id": intake_id,
            "action": action,
            "claimed_by": upd["claimed_by"],
            "claimed_at": upd["claimed_at"],
        }
    )


@inbound_triage_bp.post("/{intake_id}/send-portal-link")
async def send_triage_portal_link(intake_id: str, request: Request):
    """1-click BlueBubbles text of the fixed Paperwork Portal link. God-Admin only."""
    from dashboard.auth.pin_middleware import session_is_god_admin

    sess = _desk_session(request)
    if sess is None:
        return _session_required()
    if not session_is_god_admin(request):
        return JSONResponse({"success": False, "error": "admin_required"}, status_code=403)
    # Custom message bodies are ignored. The click approves one fixed template.

    col = get_collection("intake_queue")
    doc = await col.find_one({"intake_id": intake_id}, {"_id": 0})
    if not isinstance(doc, dict):
        return JSONResponse({"success": False, "error": "intake_not_found"}, status_code=404)

    sent_at = _parse_dt(doc.get("portal_link_sent_at"))
    if sent_at and (_now() - sent_at).total_seconds() < 15 * 60:
        return JSONResponse(
            {
                "success": True,
                "sent": False,
                "already_sent": True,
                "intake_id": intake_id,
                "message": "Paperwork Portal link was already texted in the last 15 minutes.",
            }
        )

    phone = _extract_contact_phone(doc)
    if not phone:
        return JSONResponse(
            {"success": False, "error": "no_contact_phone", "message": "No valid mobile number on this intake."},
            status_code=400,
        )

    portal_url = _build_portal_handoff_url(doc)
    def_name = str(doc.get("defendant_name") or "").strip()
    sms_text = (
        f"☘️ Shamrock Bail Bonds: Start or finish your bond paperwork"
        + (f" for {def_name}" if def_name else "")
        + f" right from your phone here: {portal_url}\n"
        "Questions? Call our 24/7 office at (239) 332-2245."
    )

    from dashboard.services.bb_client import send_shannon_voice_text

    sent = False
    err = ""
    try:
        bb_res = await asyncio.wait_for(send_shannon_voice_text(phone, sms_text), timeout=8.0)
        sent = bool(isinstance(bb_res, dict) and bb_res.get("success"))
        if not sent:
            err = str((bb_res or {}).get("error") or "bluebubbles_send_failed")
    except asyncio.TimeoutError:
        err = "bluebubbles_timeout"
    except Exception as exc:
        err = type(exc).__name__

    if not sent:
        return JSONResponse(
            {"success": False, "sent": False, "error": err, "portal_url": portal_url},
            status_code=502,
        )

    actor = _actor_label(request, sess)
    now_iso = _now().isoformat()
    await col.update_one(
        {"intake_id": intake_id},
        {
            "$set": {
                "claimed_by": str(doc.get("claimed_by") or actor),
                "claimed_at": str(doc.get("claimed_at") or now_iso),
                "triage_status": "portal_sent",
                "portal_link_sent_at": now_iso,
                "updated_at": now_iso,
            }
        },
    )
    try:
        await get_collection("audit_events").insert_one(
            redact_internal_keys(
                {
                    "source": "inbound_triage",
                    "event_type": "triage_portal_link_sent",
                    "intake_id": intake_id,
                    "actor": actor,
                    "phone_last4": phone[-4:],
                    "timestamp": now_iso,
                }
            )
        )
    except Exception:
        pass

    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "sent": True,
                "intake_id": intake_id,
                "phone_last4": phone[-4:],
                "portal_url": portal_url,
                "claimed_by": str(doc.get("claimed_by") or actor),
                "message": f"Paperwork Portal link texted to ...{phone[-4:]} via BlueBubbles.",
            }
        )
    )
