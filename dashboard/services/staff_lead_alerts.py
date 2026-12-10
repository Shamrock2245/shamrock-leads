"""
ShamrockLeads — Unified Staff Lead & Action Alert Service
=========================================================
Sends immediate BlueBubbles (iMessage/SMS) alerts — with optional Twilio SMS
fallback exclusively for internal staff numbers when BlueBubbles is unavailable —
whenever a lead submits an application, form, ID upload, callback request,
signed packet, or payment from ANY referral source.

Default recipients (configured per owner instruction, editable at runtime via
MongoDB ``system_config`` key ``"staff_lead_alert_phones"`` or env
``STAFF_LEAD_ALERT_PHONES``):
  - +12397849365
  - +12393197008
  - +12399550178

Safety & Compliance:
  - Never texts Shannon's public Twilio line (+17272952245).
  - Redacts internal Miami-Dade booking keys (``redact_internal_keys``).
  - Never includes SSN, DOB, DL number, or street address in alert text.
  - Never logs full phone numbers to console/application logs (last-4 only).
  - Kill switch: ``STAFF_LEAD_ALERTS_DISABLED=1``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.booking_identity import redact_internal_keys

logger = logging.getLogger(__name__)

SYSTEM_CONFIG_KEY = "staff_lead_alert_phones"
DEFAULT_STAFF_LEAD_ALERT_PHONES: Tuple[str, ...] = (
    "+12397849365",
    "+12393197008",
    "+12399550178",
)
# Never send alerts to Shannon's public Twilio voice number (self-loop guard).
_BLOCKED_LAST10 = frozenset({"7272952245"})

_SOURCE_LABELS: Dict[str, str] = {
    "wix_webhook": "Website Application",
    "wix_portal": "Website / Paperwork Portal",
    "wix_contact": "Website Contact Form",
    "pin_portal": "Paperwork PIN Portal",
    "telegram": "Telegram Bot",
    "telegram_mini_app": "Telegram Mini-App",
    "telegram_miniapp": "Telegram Mini-App",
    "elevenlabs_voice": "ElevenLabs Voice Agent",
    "shannon": "ElevenLabs Voice Agent",
    "shannon_voice": "ElevenLabs Voice Agent",
    "walk_in": "Walk-In / Lobby Kiosk",
    "kiosk": "Lobby Kiosk",
    "phone_call": "Phone Intake",
    "bookmarklet": "Jail Bookmarklet",
    "manual_entry": "Manual CRM Intake",
    "shamrock-leads-dashboard": "Dashboard Intake",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _alerts_disabled() -> bool:
    return (os.getenv("STAFF_LEAD_ALERTS_DISABLED") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _twilio_fallback_enabled() -> bool:
    raw = (os.getenv("STAFF_ALERT_TWILIO_FALLBACK") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _bb_timeout_seconds() -> float:
    try:
        val = float(os.getenv("STAFF_ALERT_BB_TIMEOUT_SECONDS") or "10.0")
        return max(2.0, min(val, 25.0))
    except ValueError:
        return 10.0


def normalize_staff_phone(raw: Any) -> str:
    """Normalize a US phone number to E.164 (+1XXXXXXXXXX), or '' if invalid/blocked."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return ""
    if digits in _BLOCKED_LAST10:
        return ""
    return f"+1{digits}"


def _dedupe_phones(items: Iterable[Any]) -> List[str]:
    seen = set()
    out: List[str] = []
    for raw in items:
        norm = normalize_staff_phone(raw)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _env_staff_phones() -> List[str]:
    raw = (os.getenv("STAFF_LEAD_ALERT_PHONES") or "").strip()
    if not raw:
        return []
    parts = re.split(r"[\s,;]+", raw)
    return _dedupe_phones(parts)


async def get_staff_lead_alert_phones() -> List[str]:
    """Resolve active staff lead-alert phone recipients.

    Priority:
      1. MongoDB ``system_config`` (key: ``staff_lead_alert_phones``)
      2. Env ``STAFF_LEAD_ALERT_PHONES``
      3. ``DEFAULT_STAFF_LEAD_ALERT_PHONES`` (9365, 7008, 0178)
    """
    try:
        from dashboard.extensions import get_collection

        doc = await get_collection("system_config").find_one({"key": SYSTEM_CONFIG_KEY})
        if isinstance(doc, dict) and isinstance(doc.get("phones"), list):
            configured = _dedupe_phones(doc["phones"])
            if configured:
                return configured
    except Exception as exc:
        logger.debug("[staff_lead_alerts] system_config read skipped: %s", type(exc).__name__)

    env_phones = _env_staff_phones()
    if env_phones:
        return env_phones

    return list(DEFAULT_STAFF_LEAD_ALERT_PHONES)


_MAX_STAFF_ALERT_PHONES = 8


async def set_staff_lead_alert_phones(phones: List[str]) -> Dict[str, Any]:
    """Persist staff lead-alert phone numbers in MongoDB ``system_config``.

    Shannon's public line and any non-US number are dropped. An empty result
    is not written, so a bad save cannot fall through to a surprise default send.
    """
    from dashboard.extensions import get_collection

    raw_items = list(phones or [])
    if not raw_items:
        return {"success": False, "error": "phones_required", "phones": []}
    if len(raw_items) > _MAX_STAFF_ALERT_PHONES:
        return {"success": False, "error": "too_many_phones", "phones": []}
    normalized = _dedupe_phones(raw_items)
    rejected = len(raw_items) - len(normalized)
    if not normalized:
        return {"success": False, "error": "no_valid_staff_phones", "phones": [], "rejected": rejected}
    await get_collection("system_config").update_one(
        {"key": SYSTEM_CONFIG_KEY},
        {
            "$set": {
                "key": SYSTEM_CONFIG_KEY,
                "phones": normalized,
                "updated_at": _now_iso(),
            }
        },
        upsert=True,
    )
    return {"success": True, "phones": normalized, "rejected": rejected}


def _clean_text(val: Any, max_len: int = 120) -> str:
    txt = re.sub(r"\s+", " ", str(val or "")).strip()
    if txt.lower() in ("unknown", "none", "null", "n/a", "na"):
        return ""
    return txt[:max_len]


def _format_callback_phone(val: Any) -> str:
    digits = re.sub(r"\D", "", str(val or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return _clean_text(val, 24)


def _referral_summary(doc: Dict[str, Any]) -> str:
    landing = doc.get("landing") if isinstance(doc.get("landing"), dict) else {}
    bits: List[str] = []
    utm_src = _clean_text(landing.get("utm_source"), 40)
    utm_med = _clean_text(landing.get("utm_medium"), 30)
    utm_cmp = _clean_text(landing.get("utm_campaign"), 40)
    ref_host = _clean_text(landing.get("referrer_host"), 40)
    if utm_src:
        bits.append(f"{utm_src}/{utm_med}" if utm_med else utm_src)
    elif ref_host:
        bits.append(ref_host)
    if utm_cmp:
        bits.append(utm_cmp)
    return " · ".join(bits)


def format_intake_staff_alert(doc: Dict[str, Any]) -> str:
    """Build a concise, actionable SMS/iMessage alert for any new intake/form submission."""
    raw_source = str(doc.get("source") or doc.get("intake_source") or "").strip().lower()
    source_detail = str(doc.get("source_detail") or "").strip().lower()
    form_type = str(doc.get("form_type") or "").strip().lower()

    if "contact" in source_detail or "contact" in form_type:
        source_label = "Website Contact Form"
    elif "pin_portal" in source_detail or "portal" in source_detail and "wix" not in source_detail:
        source_label = "Paperwork PIN Portal"
    else:
        source_label = _SOURCE_LABELS.get(raw_source) or _clean_text(doc.get("source_label"), 40) or "New Lead"

    role = _clean_text(doc.get("submitted_by_role") or doc.get("role"), 24)
    intake_id = _clean_text(doc.get("intake_id"), 40)
    defendant_dict = doc.get("defendant") if isinstance(doc.get("defendant"), dict) else {}
    indemnitor_dict = doc.get("indemnitor") if isinstance(doc.get("indemnitor"), dict) else {}

    def_name = _clean_text(doc.get("defendant_name") or defendant_dict.get("name"), 80)
    ind_name = _clean_text(doc.get("indemnitor_name"), 80)
    county = _clean_text(
        doc.get("matched_county") or doc.get("defendant_county") or defendant_dict.get("county"),
        40,
    )
    bond_amt = _clean_text(defendant_dict.get("bondAmount") or doc.get("bond_amount"), 24)
    phone = _format_callback_phone(
        doc.get("indemnitor_phone")
        or indemnitor_dict.get("phone")
        or defendant_dict.get("phone")
        or doc.get("caller_phone")
    )
    referral = _referral_summary(doc)

    header = f"☘️ NEW LEAD ({source_label})"
    if role:
        header += f" [{role.title()}]"

    lines = [header]
    if def_name:
        lines.append(f"Defendant: {def_name}")
    if county:
        lines.append(f"County: {county}")
    if bond_amt:
        amt_fmt = bond_amt if bond_amt.startswith("$") else f"${bond_amt}"
        lines.append(f"Bond: {amt_fmt}")
    if ind_name:
        lines.append(f"Contact: {ind_name}")
    if phone:
        lines.append(f"Callback: {phone}")
    if referral:
        lines.append(f"Referral: {referral}")
    if intake_id:
        lines.append(f"Ref: {intake_id}")

    base = (os.getenv("DASHBOARD_PUBLIC_URL") or "https://leads.shamrockbailbonds.biz").rstrip("/")
    lines.append(f"CRM: {base}/#intake")
    return redact_internal_keys("\n".join(lines))


def format_event_staff_alert(
    event_kind: str,
    *,
    source: str = "",
    defendant_name: str = "",
    contact_name: str = "",
    contact_phone: str = "",
    county: str = "",
    amount: str = "",
    reference_id: str = "",
    notes: str = "",
    crm_hash: str = "#intake",
) -> str:
    """Build a concise SMS/iMessage alert for non-intake events requiring agent attention."""
    titles = {
        "callback_requested": "📞 AGENT CALLBACK NEEDED",
        "office_visit": "🏢 OFFICE VISIT REQUESTED",
        "id_uploaded": "🪪 ID PHOTO UPLOADED",
        "paperwork_signed": "✍️ DOCUSEAL PACKET SIGNED",
        "paperwork_sent": "📄 DOCUSEAL PACKET SENT",
        "transfer_requested": "📞 LIVE TRANSFER REQUESTED",
        "payment_received": "💰 PAYMENT RECEIVED",
        "portal_submission": "📋 PAPERWORK PORTAL UPDATE",
        "voice_attention": "🎙️ VOICE CALL NEEDS ATTENTION",
    }
    title = titles.get(event_kind, "☘️ AGENT ACTION NEEDED")
    src_clean = _SOURCE_LABELS.get(source.lower().strip(), _clean_text(source, 40)) if source else ""
    header = f"{title} ({src_clean})" if src_clean else title

    lines = [header]
    if _clean_text(defendant_name, 80):
        lines.append(f"Defendant: {_clean_text(defendant_name, 80)}")
    if _clean_text(county, 40):
        lines.append(f"County: {_clean_text(county, 40)}")
    if _clean_text(amount, 24):
        amt = _clean_text(amount, 24)
        lines.append(f"Amount: {amt if amt.startswith('$') else '$' + amt}")
    if _clean_text(contact_name, 80):
        lines.append(f"Contact: {_clean_text(contact_name, 80)}")
    cb = _format_callback_phone(contact_phone)
    if cb:
        lines.append(f"Callback: {cb}")
    if _clean_text(notes, 140):
        lines.append(f"Note: {_clean_text(notes, 140)}")
    if _clean_text(reference_id, 48):
        lines.append(f"Ref: {_clean_text(reference_id, 48)}")

    base = (os.getenv("DASHBOARD_PUBLIC_URL") or "https://leads.shamrockbailbonds.biz").rstrip("/")
    hash_part = crm_hash if crm_hash.startswith("#") else f"#{crm_hash}"
    lines.append(f"CRM: {base}/{hash_part}")
    return redact_internal_keys("\n".join(lines))


def _bb_result_ok(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("success") is False or result.get("blocked") is True:
        return False
    return bool(
        result.get("success") is True
        or result.get("sent") is True
        or result.get("status") in (200, "200", "success")
        or result.get("data") is not None
    )


async def _send_single_staff_phone(phone: str, message: str) -> Tuple[bool, str, str]:
    """Try BlueBubbles first; fall back to Twilio SMS only for staff alerts if BB fails."""
    bb_err = ""
    try:
        from dashboard.services.bb_client import send_imessage

        res = await asyncio.wait_for(send_imessage(phone, message), timeout=_bb_timeout_seconds())
        if _bb_result_ok(res):
            return True, "bluebubbles", ""
        bb_err = str((res or {}).get("error") or (res or {}).get("message") or "bb_send_failed")
    except asyncio.TimeoutError:
        bb_err = "bb_timeout"
    except Exception as exc:
        bb_err = f"bb_{type(exc).__name__}"

    if _twilio_fallback_enabled():
        try:
            from dashboard.services.twilio_service import TwilioService

            tw = TwilioService()
            if tw._is_configured():
                await asyncio.wait_for(tw.send_sms(phone, message), timeout=12.0)
                return True, "twilio_fallback", ""
        except Exception as exc:
            return False, "failed", f"{bb_err}; twilio_{type(exc).__name__}"

    return False, "failed", bb_err or "delivery_failed"


async def send_staff_lead_alert(
    message: str,
    *,
    skip_phones: Optional[Iterable[str]] = None,
    phones_override: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Deliver a staff alert to all configured numbers (BlueBubbles primary, Twilio fallback)."""
    clean_msg = redact_internal_keys(str(message or "").strip())
    if not clean_msg:
        return {"success": False, "sent": 0, "total": 0, "error": "empty_message", "unconfigured": False}
    if _alerts_disabled():
        return {"success": False, "sent": 0, "total": 0, "error": "staff_lead_alerts_disabled", "unconfigured": True}

    phones = _dedupe_phones(phones_override) if phones_override is not None else await get_staff_lead_alert_phones()
    skip_set = set(_dedupe_phones(skip_phones or []))
    targets = [p for p in phones if p not in skip_set]
    if not targets:
        return {"success": False, "sent": 0, "total": 0, "error": "no_staff_alert_phones", "unconfigured": True}

    async def _deliver_one(phone: str) -> Tuple[str, bool, str, str]:
        ok, channel, err = await _send_single_staff_phone(phone, clean_msg)
        return phone, ok, channel, err

    results = await asyncio.gather(*(_deliver_one(p) for p in targets))

    sent = 0
    channels: Dict[str, str] = {}
    errors: List[Dict[str, str]] = []
    for phone, ok, channel, err in results:
        suffix = phone[-4:]
        if ok:
            sent += 1
            channels[suffix] = channel
            logger.info("[staff_lead_alerts] Sent staff alert to ...%s via %s", suffix, channel)
        else:
            errors.append({"phone_last4": suffix, "error": err[:160]})
            logger.warning("[staff_lead_alerts] Failed staff alert to ...%s: %s", suffix, err[:160])

    return {
        "success": sent > 0,
        "sent": sent,
        "total": len(targets),
        "channels": channels,
        "errors": errors,
        "unconfigured": False,
    }


async def enqueue_and_send_staff_event(dedupe_key: str, message: str) -> Dict[str, str]:
    """Durably enqueue + immediately attempt a deduplicated staff alert via intake_fanout_outbox."""
    from dashboard.services import intake_fanout as fo

    clean_key = re.sub(r"[^A-Za-z0-9:_-]+", "_", str(dedupe_key or "").strip())[:96]
    if not clean_key:
        res = await send_staff_lead_alert(message)
        return {"staff_sms": "sent" if res.get("success") else "failed"}

    outbox_id = f"evt:{clean_key}"
    try:
        col = fo._outbox()
        now = fo._now()
        await col.update_one(
            {"intake_id": outbox_id, "target": "staff_sms"},
            {
                "$setOnInsert": {
                    "intake_id": outbox_id,
                    "target": "staff_sms",
                    "status": "pending",
                    "attempts": 0,
                    "next_attempt_at": now,
                    "last_error": "",
                    "payload": {"text": redact_internal_keys(message)},
                    "created_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
        )
        return await fo.process_intake(outbox_id)
    except Exception as exc:
        logger.warning("[staff_lead_alerts] outbox fallback direct send (%s): %s", clean_key, type(exc).__name__)
        res = await send_staff_lead_alert(message)
        return {"staff_sms": "sent" if res.get("success") else "failed"}


def schedule_staff_event_alert(dedupe_key: str, message: str) -> Optional[asyncio.Task]:
    """Fire-and-forget durable staff alert for standalone events (never blocks caller)."""
    async def _run():
        await enqueue_and_send_staff_event(dedupe_key, message)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_run(), name=f"staff_alert_{dedupe_key[:32]}")

    def _done(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc:
            logger.error("[staff_lead_alerts] background task error: %s", type(exc).__name__)

    task.add_done_callback(_done)
    return task
