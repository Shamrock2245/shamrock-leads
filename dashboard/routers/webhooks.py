from __future__ import annotations

"""
ShamrockLeads — Webhooks API Blueprint
Handles inbound webhooks from retired e-sign callbacks, Twilio, SwipeSimple, and DocuSeal.

Uses extensions.get_collection() to avoid circular imports from app.py.

Security:
  - Retired e-sign callbacks: explicitly rejected without reading payload data.
  - SwipeSimple: HMAC-SHA256 signature verification (SWIPESIMPLE_WEBHOOK_SECRET).
  - Twilio: Twilio request validator (TWILIO_AUTH_TOKEN).

Data Flow (DocuSeal submission.completed): validated by the active DocuSeal webhook handler.
"""

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import JSONResponse
import hmac
import hashlib
import logging
import os
from datetime import datetime, timezone

from dashboard.extensions import get_collection
from core.booking_identity import redact_internal_keys

webhooks_bp = APIRouter(prefix="/api", tags=["webhooks"])
logger = logging.getLogger(__name__)

GMAIL_PUBSUB_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


def _env_is_production() -> bool:
    """True unless a missing webhook secret may be tolerated.

    Fail closed: only ENV/ENVIRONMENT exactly ``development`` (with
    REQUIRE_DASHBOARD_PIN unset) tolerates a missing secret. ENV unset,
    staging, test, ``dev`` and production all reject (503). The name is kept
    for the existing call sites.
    """
    from dashboard.auth.dev_mode import unconfigured_secret_allowed

    return not unconfigured_secret_allowed()


def _payment_secret_unset_allowed() -> bool:
    """An unset SWIPESIMPLE_WEBHOOK_SECRET is tolerated only in explicit dev.

    Same precedence as the no-PIN gate (#176, ``no_pin_passthrough_allowed``):
    ``ENV``, or ``ENVIRONMENT`` when ``ENV`` is unset/blank, and
    ``REQUIRE_DASHBOARD_PIN`` closes it. Stricter on the value: it must be
    exactly ``development`` (case-sensitive, no trimming). Production, prod,
    staging, test, ``dev``, ``Development``, blank/unset ENV and typos all
    fail closed (503, before the body is read).
    """
    if os.getenv("REQUIRE_DASHBOARD_PIN", "").strip().lower() in ("1", "true", "yes"):
        return False
    env = os.getenv("ENV") or os.getenv("ENVIRONMENT") or ""
    return env == "development"


def verify_gmail_pubsub_token(token: str, audience: str) -> dict:
    """Verify a Google-signed Pub/Sub push OIDC token."""
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2 import id_token

    claims = id_token.verify_oauth2_token(token, GoogleAuthRequest(), audience=audience)
    if claims.get("iss") not in GMAIL_PUBSUB_ISSUERS:
        raise ValueError("Unexpected token issuer")
    return claims


def _twilio_form_params(form_data) -> dict[str, str]:
    """Flatten Starlette form into Twilio-style string params (last value wins)."""
    params: dict[str, str] = {}
    for key, value in form_data.multi_items():
        params[str(key)] = "" if value is None else str(value)
    return params


def _twilio_candidate_urls(request: Request) -> list[str]:
    """URLs Twilio may have signed (exact console URL first, then proxy reconstructions)."""
    candidates: list[str] = []
    configured = (os.getenv("TWILIO_WEBHOOK_PUBLIC_URL") or "").strip()
    if configured:
        candidates.append(configured.rstrip("/"))
        candidates.append(configured if configured.endswith("/") else configured + "/")

    proto = (
        (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip()
        or request.url.scheme
        or "https"
    )
    host = (
        (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
        or (request.headers.get("Host") or "").strip()
        or request.url.netloc
    )
    path = request.url.path or "/api/webhooks/twilio"
    query = request.url.query

    if host:
        base = f"{proto}://{host}{path}"
        candidates.append(base)
        if query:
            candidates.append(f"{base}?{query}")
        # Trailing-slash variants (Twilio docs: try with/without)
        if path.endswith("/"):
            trimmed = f"{proto}://{host}{path.rstrip('/')}"
            candidates.append(trimmed)
            if query:
                candidates.append(f"{trimmed}?{query}")
        else:
            with_slash = f"{proto}://{host}{path}/"
            candidates.append(with_slash)
            if query:
                candidates.append(f"{with_slash}?{query}")

    # Final fallback: request.url as seen by the app
    try:
        raw = str(request.url)
        candidates.append(raw.rstrip("/"))
        candidates.append(raw if raw.endswith("/") else raw + "/")
    except Exception:
        pass

    # Deduplicate preserving order
    seen: set[str] = set()
    ordered: list[str] = []
    for url in candidates:
        if url and url not in seen:
            seen.add(url)
            ordered.append(url)
    return ordered


def verify_twilio_signature(
    auth_token: str,
    signature: str,
    urls: list[str],
    params: dict[str, str],
) -> bool:
    """
    Validate X-Twilio-Signature (HMAC-SHA1 over URL + sorted form params, Base64).

    No twilio SDK dependency — same algorithm as twilio.request_validator.RequestValidator.
    """
    import base64

    if not auth_token or not signature:
        return False
    provided = signature.strip()
    sorted_items = sorted((str(k), str(v)) for k, v in params.items())
    param_suffix = "".join(k + v for k, v in sorted_items)

    for url in urls:
        data = (url + param_suffix).encode("utf-8")
        digest = hmac.new(auth_token.encode("utf-8"), data, hashlib.sha1).digest()
        expected = base64.b64encode(digest).decode("utf-8")
        if hmac.compare_digest(expected, provided):
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Security helpers


@webhooks_bp.post("/webhooks/twilio")
async def twilio_webhook(request: Request):
    """Handle inbound SMS from Twilio (signature required in production)."""
    from dashboard.routers.events import publish_event
    from starlette.responses import Response as StarletteResponse

    auth_token = (os.getenv("TWILIO_AUTH_TOKEN") or "").strip()
    is_prod = _env_is_production()

    if not auth_token:
        if is_prod:
            logger.error("[twilio_webhook] TWILIO_AUTH_TOKEN not configured — rejecting")
            return JSONResponse(
                {"error": "Webhook authentication not configured"},
                status_code=503,
            )
        logger.warning(
            "[twilio_webhook] TWILIO_AUTH_TOKEN unset — allowing in ENV=development only"
        )

    # Twilio sends application/x-www-form-urlencoded
    form_data = await request.form()
    params = _twilio_form_params(form_data)

    if auth_token:
        signature = (
            request.headers.get("X-Twilio-Signature")
            or request.headers.get("x-twilio-signature")
            or ""
        )
        urls = _twilio_candidate_urls(request)
        if not verify_twilio_signature(auth_token, signature, urls, params):
            logger.warning("[twilio_webhook] Invalid or missing X-Twilio-Signature — rejecting")
            return JSONResponse({"error": "Forbidden"}, status_code=403)

    audit_events = get_collection("audit_events")
    audit_doc = {
        "source": "twilio_webhook",
        "event_type": "inbound_sms",
        "payload": params,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await audit_events.insert_one(audit_doc)

    await publish_event("sms_received", {
        "from": params.get("From"),
        "body": params.get("Body"),
    })

    return StarletteResponse(
        content="<Response></Response>",
        status_code=200,
        media_type="text/xml",
    )


# ─────────────────────────────────────────────────────────────────────────────
# POST /webhooks/payment
# ─────────────────────────────────────────────────────────────────────────────

@webhooks_bp.post("/webhooks/payment")
async def payment_webhook(request: Request, booking_number: str = Query(default="")):
    """
    Handle SwipeSimple payment confirmation webhook.

    SwipeSimple sends a POST with JSON payload on payment events.
    Expected fields (SwipeSimple standard webhook schema):
        event_type:       "payment.completed" | "payment.failed" | "payment.refunded"
        transaction_id:   unique SwipeSimple transaction ID
        amount:           payment amount in dollars (float)
        status:           "approved" | "declined" | "refunded"
        card_last4:       last 4 digits of card
        card_brand:       "Visa" | "Mastercard" etc.
        customer_name:    cardholder name
        custom_fields:    { booking_number, county, indemnitor_name, indemnitor_phone }
        created_at:       ISO timestamp

    On success the charge, refund, or failure is recorded in one MongoDB
    transaction. A bond ``last_payment_*`` stamp happens only for a charge
    whose booking was explicitly provided, matches exactly one bond, and has
    no refund or failure sibling. A blank booking is not stamped. A refund
    or failure records its own row and does not change ``last_payment_*``.
    """
    import httpx
    from dashboard.routers.events import publish_event

    # -- 1. HMAC signature validation / Auth check ---------------------------
    # Production = ENV or ENVIRONMENT (VPS uses ENV=production per .env.example).
    webhook_secret = (os.getenv("SWIPESIMPLE_WEBHOOK_SECRET") or "").strip()
    if webhook_secret:
        raw_body = await request.body()
        sig_header = request.headers.get("X-SwipeSimple-Signature", "")
        if not sig_header:
            logger.warning("[payment_webhook] Missing SwipeSimple signature — rejecting")
            return JSONResponse({"error": "Missing signature header"}, status_code=401)
        expected_sig = hmac.new(
            webhook_secret.encode(),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, sig_header):
            logger.warning("[payment_webhook] Invalid SwipeSimple signature — rejecting")
            return JSONResponse({"error": "Invalid signature"}, status_code=401)
    elif not _payment_secret_unset_allowed():
        logger.warning(
            "[payment_webhook] Rejected — SWIPESIMPLE_WEBHOOK_SECRET not configured "
            "(receipt poller remains source of truth if SwipeSimple never sends webhooks)"
        )
        return JSONResponse({"error": "Webhook secret not configured"}, status_code=503)
    else:
        logger.warning(
            "[payment_webhook] SWIPESIMPLE_WEBHOOK_SECRET unset — allowing in ENV=development only"
        )

    # -- 2. Payload validation (fail closed on empty or invalid payload) -------
    # Numbers stay Decimal so a plan payment is exact cents. The HMAC, when
    # required, already read this same body above.
    import json as _json
    from decimal import Decimal

    if "raw_body" not in locals():
        raw_body = await request.body()
    try:
        data = _json.loads(raw_body, parse_float=Decimal) if raw_body else None
    except Exception:
        return JSONResponse({"error": "Invalid or empty JSON body"}, status_code=400)

    if not data or not isinstance(data, dict):
        return JSONResponse({"error": "Empty payload"}, status_code=400)

    event_type = data.get("event_type")
    transaction_id = data.get("transaction_id")
    if not event_type or not transaction_id:
        return JSONResponse(
            {"error": "Missing required fields: event_type and transaction_id"},
            status_code=400,
        )

    # Installment events post through the plan transaction. A booking mismatch
    # is 409 with no payment row. A down payment is not an installment: it
    # falls through to the fail-closed provider recorder below.
    from dashboard.services.plan_payment_poster import post_gateway_event

    routed = await post_gateway_event(data, actor="swipesimple_webhook")
    if isinstance(routed, JSONResponse):
        return routed
    plan_handled = bool(isinstance(routed, dict) and routed.get("handled"))

    # -- 3. Parse an explicit booking. A blank booking is not inferred. -------
    # Staff assign bookings. An installment updates the plan only. This
    # handler does not stamp last_payment_* for that installment.
    custom_fields = data.get("custom_fields") or {}
    if not isinstance(custom_fields, dict):
        custom_fields = {}
    booking_number = str(custom_fields.get("booking_number") or booking_number or "").strip()

    amount = data.get("amount", 0)
    if isinstance(amount, Decimal):
        amount = float(amount)
    status = str(data.get("status") or "")
    card_last4 = data.get("card_last4", "")
    card_brand = data.get("card_brand", "")
    customer_name = data.get("customer_name", "")
    indemnitor_phone = custom_fields.get("indemnitor_phone", "")

    from dashboard.extensions import get_db
    from dashboard.services.payment_log_claims import (
        REVERSAL_KINDS,
        SETTLED_CHARGE_STATUSES,
        PaymentLogError,
        TransactionsUnavailable,
        record_provider_payment,
    )

    # A handled installment already wrote its plan row, balance, and audit.
    # Anything else is recorded fail-closed. Neither path inserts a second row.
    if plan_handled:
        recorded = {
            "committed": not bool(routed.get("idempotent")),
            "duplicate": bool(routed.get("idempotent")),
            "transaction_id": transaction_id,
            "event_kind": "charge" if status == "approved" else "",
            "amount": amount,
        }
    else:
        try:
            recorded = await record_provider_payment(
                get_db(),
                source="swipesimple_webhook",
                transaction_id=transaction_id,
                amount=amount,
                status=status,
                booking_number=booking_number,
                extra={
                    "event_type": event_type,
                    "card_last4": card_last4,
                    "card_brand": card_brand,
                    "customer_name": customer_name,
                    "indemnitor_phone": indemnitor_phone,
                    "custom_fields": custom_fields,
                    "raw_payload": data,
                },
            )
        except TransactionsUnavailable as exc:
            return JSONResponse({"error": exc.error, "message": exc.message}, status_code=503)
        except PaymentLogError as exc:
            return JSONResponse(
                {"error": exc.error, "message": exc.message},
                status_code=exc.status_code,
            )

    # The staff note runs only after this webhook commits the charge.
    # The customer receipt is once per transaction, even when the poller
    # recorded the charge first. A refund or failure does not send either.
    # An installment already applied by the plan poster uses the same receipt
    # text, and a replay of that installment does not send it again.
    fresh_charge = (
        not plan_handled
        and recorded.get("committed")
        and recorded.get("event_kind") == "charge"
        and status == "approved"
    )
    # A charge replay whose transaction already has a refund or failure is
    # needs_review. It is not a clean duplicate, so it does not send a receipt
    # or publish payment_received again.
    review_hold = (
        not plan_handled
        and recorded.get("needs_review")
        and not recorded.get("committed")
    )
    status_key = str(status or "").strip().lower()
    recorded_charge = (
        recorded.get("event_kind") == "charge"
        and status_key in SETTLED_CHARGE_STATUSES
        and (recorded.get("committed") or recorded.get("duplicate"))
        and not (plan_handled and recorded.get("duplicate"))
        and not review_hold
    )
    # A down payment is the booking number, not an {booking}-I{n} installment.
    # Note the co-signer link once. A charge the recorder stored with
    # needs_review (a refund arrived first, or the booking is not one bond)
    # is not this down payment. This does not mark the full premium paid
    # and does not send a message by itself.
    if recorded_charge and not plan_handled and not recorded.get("needs_review"):
        reference = str(
            custom_fields.get("reference_id") or data.get("reference_id") or ""
        ).strip()
        booking = str(booking_number or "").strip()
        if reference and reference == booking and "-I" not in reference:
            try:
                from dashboard.services.cosigner_link_service import note_cosigner_paid

                await note_cosigner_paid(
                    reference,
                    str(recorded.get("transaction_id") or transaction_id or ""),
                    amount=recorded.get("amount") if recorded.get("amount") is not None else amount,
                    status=status_key,
                )
            except Exception as exc:
                logger.info(
                    "[payment_webhook] cosigner paid note skipped code=%s",
                    type(exc).__name__,
                )
    # A refund or failure of that same down payment reopens the co-signer
    # pay step. It does not stamp the premium and it does not send a receipt.
    recorded_reversal = (
        not plan_handled
        and recorded.get("event_kind") in REVERSAL_KINDS
        and (recorded.get("committed") or recorded.get("duplicate"))
    )
    if recorded_reversal:
        # A refund or failure often carries only the transaction id. The pay
        # step reopens by paid_transaction_id. The reference is not required.
        txn = str(recorded.get("transaction_id") or transaction_id or "").strip()
        if txn:
            try:
                from dashboard.services.cosigner_link_service import note_cosigner_reversed

                await note_cosigner_reversed(
                    str(booking_number or "").strip(),
                    txn,
                )
            except Exception as exc:
                logger.info(
                    "[payment_webhook] cosigner reversal note skipped code=%s",
                    type(exc).__name__,
                )
    receipt_live = False
    if recorded_charge and indemnitor_phone:
        from dashboard.services.swipesimple_invoice_service import dispatch_live_enabled

        receipt_live = dispatch_live_enabled()
        if not receipt_live:
            # Customer texts follow the same switch as invoice dispatch.
            # Dry-run: log only codes, never the phone number or message.
            logger.info(
                "[payment_webhook] receipt text dry_run (SWIPESIMPLE_DISPATCH_LIVE off) plan=%s",
                bool(plan_handled),
            )
    if recorded_charge and indemnitor_phone and receipt_live:
        if plan_handled:
            from dashboard.services.bb_client import send_message_universal

            try:
                receipt_msg = (
                    f"✅ Payment received! Thank you, {customer_name}.\n"
                    f"Amount: ${float(amount or 0):.2f} ({card_brand} ending {card_last4})\n"
                    f"Transaction: {transaction_id}\n"
                    f"Shamrock Bail Bonds — (239) 332-2245"
                )
                await send_message_universal(indemnitor_phone, receipt_msg)
            except Exception:
                logger.warning("[payment_webhook] BB receipt failed")
        else:
            from dashboard.services.payment_log_claims import send_customer_receipt_once

            receipt_msg = (
                f"✅ Payment received! Thank you, {customer_name}.\n"
                f"Amount: ${float(recorded.get('amount') or 0):.2f} ({card_brand} ending {card_last4})\n"
                f"Transaction: {recorded.get('transaction_id')}\n"
                f"Shamrock Bail Bonds — (239) 332-2245"
            )
            await send_customer_receipt_once(
                get_db(),
                str(recorded.get("transaction_id") or ""),
                indemnitor_phone,
                receipt_msg,
            )

    # Payment received → #intake only after a committed charge, or after a
    # plan installment that was not an idempotent replay. Refunds and failures
    # alert from the recorder. Internal booking keys are not printed.
    if fresh_charge or (plan_handled and status == "approved" and not recorded.get("duplicate")):
        shown = recorded.get("amount") if not plan_handled else amount
        slack_webhook_url = os.getenv("SLACK_WEBHOOK_URL") or os.getenv("SLACK_WEBHOOK_LEADS", "")
        if slack_webhook_url:
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    await client.post(slack_webhook_url, json=redact_internal_keys({
                        "text": (
                            f":moneybag: *Payment Received* — ${float(shown or 0):.2f} "
                            f"from {customer_name} ({card_brand} ****{card_last4}) | "
                            f"Booking: {booking_number or 'N/A'}"
                        )
                    }))
            except Exception:
                logger.warning("[payment_webhook] Slack alert failed")
        try:
            from dashboard.services.staff_lead_alerts import (
                format_event_staff_alert,
                schedule_staff_event_alert,
            )

            txn_key = str(recorded.get("transaction_id") or transaction_id or f"{booking_number}_{shown}")
            schedule_staff_event_alert(
                f"payment:{txn_key}",
                format_event_staff_alert(
                    "payment_received",
                    source="swipesimple",
                    defendant_name=str(defendant_name or ""),
                    contact_name=str(customer_name or ""),
                    contact_phone=str(indemnitor_phone or ""),
                    amount=f"${float(shown or 0):,.2f}",
                    reference_id=str(booking_number or txn_key),
                    notes=f"{card_brand} ****{card_last4}".strip(),
                    crm_hash="#payments",
                ),
            )
        except Exception:
            logger.debug("[payment_webhook] staff alert skipped")

    if not review_hold:
        try:
            event_payload = {
                "transaction_id": recorded.get("transaction_id") or transaction_id,
                "booking_number": booking_number,
                "amount": recorded.get("amount") if not plan_handled else amount,
                "status": status,
                "event_kind": recorded.get("event_kind"),
            }
            if plan_handled:
                event_payload["customer_name"] = customer_name
                event_payload["plan_id"] = routed.get("plan_id")
            await publish_event("payment_received", event_payload)
        except Exception:
            logger.warning("[payment_webhook] payment event publish failed")

    if plan_handled:
        return JSONResponse(status_code=200, content={
            "success": True,
            "plan_id": routed.get("plan_id"),
            "idempotent": bool(routed.get("idempotent")),
            "balance_remaining": routed.get("balance_remaining"),
        })

    return JSONResponse(status_code=200, content={
        "success": True,
        "duplicate": bool(recorded.get("duplicate")),
        "needs_review": bool(recorded.get("needs_review")),
        "transaction_id": recorded.get("transaction_id"),
        "event_kind": recorded.get("event_kind"),
    })

# ─────────────────────────────────────────────────────────────────────────────
# POST /webhooks/wix-intake
# ─────────────────────────────────────────────────────────────────────────────

@webhooks_bp.post("/webhooks/wix-intake")
async def wix_intake_webhook(request: Request, api_key: str = Query(default="")):
    """
    Website (Wix) applications → CRM. MongoDB ``intake_queue`` is the source
    of truth.

    Caller: shamrock-bail-portal-site ``backend/leadsIntake.jsw`` (server-side,
    header ``X-Wix-Webhook-Secret`` from Wix Secrets Manager).

    Flow
      1. Auth (fail closed): WIX_WEBHOOK_SECRET (GAS_API_KEY fallback).
      2. Nested wizard payload (defendant / indemnitor forms) → flat keys via
         ``services/wix_wizard_adapter.py``; legacy flat payloads pass through.
      3. Save to ``intake_queue`` with role + form_type. No surety / county /
         state defaults for website intakes (staff choose at Write Bond).
      4. Idempotent on the client nonce (same nonce → same intake, no re-fan-out).
      5. Auto-match (same engine as /api/intake/submit).
      6. AFTER the save: non-blocking fan-out to Google Sheets ledger + Slack
         (``services/intake_fanout.py``); failures are logged + retried and
         never fail this request.

    Response: ``{success: true, intake_id, duplicate, payment_link}`` (201/200)
    — the wizard shows success ONLY when ``success`` is true.
    """
    import hmac

    from dashboard.routers.intake import _normalize_intake
    from dashboard.services import wix_wizard_adapter as wiz

    # Auth check — fail closed if no secret configured
    wix_secret = os.getenv("WIX_WEBHOOK_SECRET", "") or os.getenv("GAS_API_KEY", "")
    provided = (
        request.headers.get("X-Wix-Webhook-Secret", "")
        or request.headers.get("X-Api-Key", "")
        or api_key
    )
    if not wix_secret:
        logger.error("[wix_intake_webhook] WIX_WEBHOOK_SECRET/GAS_API_KEY not configured")
        return JSONResponse({"success": False, "error": "Webhook auth not configured"}, status_code=503)
    if not hmac.compare_digest(str(provided).encode(), str(wix_secret).encode()):
        logger.warning("[wix_intake_webhook] Unauthorized — invalid secret")
        return JSONResponse({"success": False, "error": "Unauthorized"}, status_code=401)

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "Invalid or empty JSON body"}, status_code=400)

    if not data or not isinstance(data, dict):
        return JSONResponse({"success": False, "error": "Empty or invalid JSON body"}, status_code=400)

    now_iso = datetime.now(timezone.utc).isoformat()

    # 2. Adapt nested wizard payloads
    extra: dict = {}
    if wiz.is_wizard_payload(data):
        flat, meta = wiz.flatten(data)
        extra = {
            "form_type": meta["form_type"],
            "submitted_by_role": meta["role"],
            "application": meta["application"],
            "client_nonce": meta["nonce"] or None,
            "landing": meta["landing"] or None,
            "intake_source": "website",
        }
        source_detail = f"wix_{meta['role']}_wizard"
    else:
        flat = data
        flat_landing = wiz.extract_landing(data)
        is_contact = (
            str(data.get("source") or "").strip().lower() == "wix_contact"
            or str(data.get("form_type") or "").strip().lower() == "contact_inquiry"
        )
        extra = {
            "intake_source": "website",
            "landing": flat_landing or None,
        }
        if is_contact:
            extra["form_type"] = "contact_inquiry"
            source_detail = "wix_contact_form"
        else:
            source_detail = "wix_legacy_flat"
    extra["source_detail"] = source_detail

    # Audit copy is redacted (no SSN, no uploads).
    try:
        await get_collection("audit_events").insert_one({
            "source": "wix_intake_webhook",
            "event_type": "intake_submission",
            "source_detail": source_detail,
            "payload": wiz.redact(data),
            "timestamp": now_iso,
        })
    except Exception as exc:
        logger.warning("[wix_intake_webhook] audit insert failed (non-fatal): %s", exc)

    # 4. Idempotency on the client nonce
    intake_queue = get_collection("intake_queue")
    nonce_id = flat.get("intakeId") if isinstance(flat, dict) else None
    if nonce_id and extra.get("client_nonce"):
        try:
            existing = await intake_queue.find_one({"intake_id": nonce_id}, {"_id": 0, "intake_id": 1})
        except Exception:
            existing = None
        if existing:
            from dashboard.services.payment_links import payment_link_for

            return JSONResponse(status_code=200, content={
                "success": True, "intake_id": nonce_id, "duplicate": True,
                "payment_link": payment_link_for("website"),
            })

    # 3. Save (source of truth)
    try:
        intake_id, intake_doc = await _normalize_intake(flat, source="wix_webhook", extra=extra)
    except Exception as exc:
        logger.exception("[wix_intake_webhook] Intake save failed")
        return JSONResponse({"success": False, "error": "Intake could not be saved"}, status_code=500)
    logger.info("[wix_intake_webhook] Intake %s saved (%s)", intake_id, source_detail)

    # 5. Auto-match (non-fatal)
    match_result = None
    try:
        from dashboard.extensions import get_db
        from dashboard.services.matching_engine import MatchingEngine

        match_result = await MatchingEngine(get_db()).match_intake(intake_doc)
    except Exception as match_err:
        logger.warning("[wix_intake_webhook] Auto-match failed for %s: %s", intake_id, match_err)

    # Real-time dashboard event — sl-core.js listens for 'new_intake'
    try:
        from dashboard.routers.events import publish_event
        landing_info = extra.get("landing") if isinstance(extra.get("landing"), dict) else {}
        evt_payload = {
            "intake_id": intake_id,
            "defendant_name": (intake_doc or {}).get("defendant_name", ""),
            "county": (intake_doc or {}).get("defendant_county", ""),
            "booking_number": (intake_doc or {}).get("defendant_booking_number", ""),
            "source": "wix_webhook",
            "form_type": extra.get("form_type", ""),
        }
        if landing_info.get("utm_source"):
            evt_payload["utm_source"] = landing_info["utm_source"]
        if landing_info.get("utm_campaign"):
            evt_payload["utm_campaign"] = landing_info["utm_campaign"]
        await publish_event("new_intake", evt_payload)
    except Exception:
        pass

    # 6. Fan-out AFTER the save — fire-and-forget, never fails the intake.
    try:
        from dashboard.services.intake_fanout import intake_for_fanout, schedule_after_save

        fanout_doc = await intake_for_fanout(intake_queue, intake_id, intake_doc, match_result)
        schedule_after_save(fanout_doc)
    except Exception as exc:
        logger.error("[wix_intake_webhook] fan-out scheduling failed (non-fatal): %s", exc)

    from dashboard.services.payment_links import payment_link_for

    return JSONResponse(status_code=201, content={
        "success": True,
        "intake_id": intake_id,
        "duplicate": False,
        "form_type": extra.get("form_type"),
        "matched": bool(isinstance(match_result, dict) and match_result.get("auto_linked")),
        "payment_link": payment_link_for("website"),
    })


# ─────────────────────────────────────────────────────────────────────────────
# POST /webhooks/scraper-event
# ─────────────────────────────────────────────────────────────────────────────

@webhooks_bp.post("/webhooks/scraper-event")
async def scraper_event_webhook(request: Request, api_key: str = Query(default="")):
    """
    Handle live events (e.g. new arrests) from scraper containers.
    
    Validates GAS_API_KEY and publishes to SSE stream for dashboard popups.
    """
    from dashboard.routers.events import publish_event
    
    # Auth check — fail closed if no key configured
    expected_key = os.getenv("GAS_API_KEY", "")
    provided = request.headers.get("X-Api-Key", "") or api_key
    if not expected_key:
        logger.error("[scraper_event_webhook] GAS_API_KEY not configured")
        return JSONResponse({"error": "Webhook auth not configured"}, status_code=503)
    if provided != expected_key:
        logger.warning("[scraper_event_webhook] Unauthorized — invalid secret")
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
        
    data = await request.json() or {}
    event_type = data.get("event_type", "new_arrest")
    payload = data.get("payload", {})
    
    # Publish to SSE connected clients
    await publish_event(event_type, payload)
    logger.info(f"[scraper_event_webhook] Published {event_type} event to SSE")
    
    return JSONResponse(status_code=200, content={"success": True})


# ─────────────────────────────────────────────────────────────────────────────
# POST /webhooks/gmail
# ─────────────────────────────────────────────────────────────────────────────

@webhooks_bp.post("/webhooks/gmail")
async def gmail_pubsub_webhook(request: Request):
    """
    Handle Google Cloud Pub/Sub push notifications for inbound court emails.

    Base64 decodes message.data, extracts historyId/messageId, and triggers
    instant real-time parsing, Google Calendar sync, Slack alerts, and client SMS.
    """
    import base64
    import json

    audience = os.getenv("GMAIL_PUBSUB_AUDIENCE", "").strip()
    expected_service_account = os.getenv("GMAIL_PUBSUB_SERVICE_ACCOUNT_EMAIL", "").strip().lower()
    expected_subscription = os.getenv("GMAIL_PUBSUB_SUBSCRIPTION", "").strip()
    monitored_mailbox = os.getenv("GMAIL_MONITORED_MAILBOX", "").strip().lower()
    if not all((audience, expected_service_account, expected_subscription, monitored_mailbox)):
        logger.error("[gmail_webhook] Required Pub/Sub authentication configuration is missing")
        return JSONResponse({"error": "Webhook authentication not configured"}, status_code=503)

    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        logger.warning("[gmail_webhook] Rejected push with missing bearer token")
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    try:
        claims = verify_gmail_pubsub_token(token.strip(), audience)
    except Exception:
        logger.warning("[gmail_webhook] Rejected push with invalid identity token")
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    token_email = str(claims.get("email", "")).strip().lower()
    if token_email != expected_service_account or claims.get("email_verified") is not True:
        logger.warning("[gmail_webhook] Rejected push from unexpected service account")
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    try:
        data = await request.json() or {}
        if data.get("subscription") != expected_subscription:
            logger.warning("[gmail_webhook] Rejected push for unexpected subscription")
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        pubsub_message = data.get("message", {})
        if not pubsub_message:
            return JSONResponse({"error": "Invalid Pub/Sub payload"}, status_code=400)

        # Base64 decode Pub/Sub data payload
        raw_data = pubsub_message.get("data", "")
        decoded_bytes = base64.b64decode(raw_data) if raw_data else b"{}"
        payload = json.loads(decoded_bytes.decode("utf-8"))

        email_address = payload.get("emailAddress")
        if not isinstance(email_address, str) or email_address.strip().lower() != monitored_mailbox:
            logger.warning("[gmail_webhook] Rejected push for unexpected monitored mailbox")
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        history_id = payload.get("historyId")
        message_id = payload.get("messageId") or pubsub_message.get("messageId")

        logger.info("[gmail_webhook] Accepted authenticated Pub/Sub notification")

        # Log event to audit_events
        audit_events = get_collection("audit_events")
        await audit_events.insert_one({
            "source": "gmail_pubsub_webhook",
            "event_type": "court_email_notification",
            "history_id": history_id,
            "message_id": message_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        # Trigger real-time processing
        db = get_collection("court_email_log").database
        from dashboard.services.court_email_scheduler import CourtEmailScheduler
        scheduler = CourtEmailScheduler(db=db)

        if message_id:
            res = scheduler.process_single_message(message_id)
        else:
            res = scheduler.process_all()

        # Publish SSE event for live dashboard sessions
        from dashboard.routers.events import publish_event
        await publish_event("court_email_processed", {
            "result": res,
        })

        return JSONResponse(status_code=200, content={"success": True, "result": res})

    except Exception as exc:
        logger.exception("[gmail_webhook] Failed processing Google Pub/Sub push notification")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)



# ─────────────────────────────────────────────────────────────────────────────
# Adobe PDF Services — job completion CALLBACK webhook
# Docs: https://developer.adobe.com/document-services/docs/overview/pdf-services-api/howtos/webhook-notification
#
# Client must respond HTTP 200 with body: {"ack": "done"}
# After 50 errors in 10 minutes Adobe blocks webhooks for 20 minutes.
# ─────────────────────────────────────────────────────────────────────────────

def _verify_adobe_pdf_webhook(request: Request) -> bool:
    """
    Validate shared secret Adobe echoes back in CALLBACK headers.

    We register notifiers with:
      headers: { "x-shamrock-adobe-webhook-secret": ADOBE_PDF_WEBHOOK_SECRET }

    Fail-closed if secret is configured but missing/mismatched.
    If secret is unset: allow only when DEBUG=true (dev), else reject.
    """
    secret = (os.getenv("ADOBE_PDF_WEBHOOK_SECRET") or "").strip()
    provided = (
        request.headers.get("x-shamrock-adobe-webhook-secret")
        or request.headers.get("X-Shamrock-Adobe-Webhook-Secret")
        or ""
    ).strip()
    if not secret:
        from dashboard.auth.dev_mode import unconfigured_secret_allowed

        if os.getenv("DEBUG", "false").lower() == "true" and unconfigured_secret_allowed():
            logger.warning("[adobe_pdf_webhook] ADOBE_PDF_WEBHOOK_SECRET unset — allowing in DEBUG + ENV=development")
            return True
        logger.error("[adobe_pdf_webhook] ADOBE_PDF_WEBHOOK_SECRET unset — rejecting")
        return False
    if not provided:
        logger.warning("[adobe_pdf_webhook] missing secret header — rejecting")
        return False
    return hmac.compare_digest(secret, provided)


@webhooks_bp.post("/webhooks/adobe-pdf-services")
async def adobe_pdf_services_webhook(request: Request):
    """
    Receive Adobe PDF Services job completion CALLBACK.

    Success payload:
      { "jobID": "...", "statusResponse": { "status": "done", "asset": { downloadUri, assetID, metadata } } }

    Failure payload:
      { "jobID": "...", "statusResponse": { "status": "failed", "error": { code, message, status } } }

    Must return HTTP 200 + {"ack": "done"} or Adobe treats it as error.
    """
    try:
        if not _verify_adobe_pdf_webhook(request):
            # Still return 200 ack? Adobe docs say non-200 counts as error and can ban webhooks.
            # We intentionally return 401 so misconfigured clients are visible, but use sparingly.
            # Prefer 200 with ack only when we processed; unauthorized should be rare after setup.
            return JSONResponse(status_code=401, content={"ack": "rejected", "error": "unauthorized"})

        raw = await request.body()
        try:
            payload = await request.json()
        except Exception:
            payload = {}
            try:
                import json as _json
                payload = _json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                payload = {"_raw": (raw[:500].decode("utf-8", errors="replace") if raw else "")}

        job_id = payload.get("jobID") or payload.get("jobId") or ""
        status_response = payload.get("statusResponse") or {}
        status = (status_response.get("status") or "").lower()
        now = datetime.now(timezone.utc)

        # Persist for ops / async consumers
        doc = {
            "job_id": job_id,
            "status": status or "unknown",
            "status_response": status_response,
            "received_at": now,
            "source": "adobe_pdf_services_callback",
        }
        try:
            await get_collection("adobe_pdf_jobs").update_one(
                {"job_id": job_id or f"unknown-{now.timestamp()}"},
                {"$set": doc, "$setOnInsert": {"created_at": now}},
                upsert=True,
            )
        except Exception as db_exc:
            logger.warning("[adobe_pdf_webhook] persist failed: %s", db_exc)

        # Soft audit (no PII in asset URLs ideally — still avoid logging full downloadUri at INFO)
        try:
            await get_collection("audit_events").insert_one({
                "Event_ID": f"adobe-pdf-{job_id or 'na'}-{int(now.timestamp())}",
                "event_type": "adobe_pdf_job_callback",
                "job_id": job_id,
                "status": status,
                "timestamp": now,
                "actor": "adobe_pdf_services",
            })
        except Exception:
            pass

        if status == "done":
            logger.info("[adobe_pdf_webhook] job %s done", job_id)
        elif status == "failed":
            err = status_response.get("error") or {}
            logger.warning(
                "[adobe_pdf_webhook] job %s failed code=%s msg=%s",
                job_id, err.get("code"), (err.get("message") or "")[:200],
            )
        else:
            logger.info("[adobe_pdf_webhook] job %s status=%s", job_id, status)

        # Required ack per Adobe docs
        return JSONResponse(status_code=200, content={"ack": "done"})

    except Exception as exc:
        logger.exception("[adobe_pdf_webhook] handler error")
        # Return 200 ack when possible to avoid Adobe temporary ban after 50 errors / 10 min
        return JSONResponse(status_code=200, content={"ack": "done", "handler_error": str(exc)[:120]})


# ─────────────────────────────────────────────────────────────────────────────
# DocuSeal webhooks (self-hosted e-sign)
# ─────────────────────────────────────────────────────────────────────────────

def verify_docuseal_signature(payload: bytes, signature: str) -> bool:
    """
    Verify DocuSeal webhook HMAC (self-hosted / OSS).

    DocuSeal (lib/webhook_urls/signatures.rb) sends header X-Docuseal-Signature as:
        "{unix_ts}.{hex}" where hex = HMAC-SHA256(secret, "{unix_ts}.{raw_body}")
    Secret is the auto-generated hmac_secret from DocuSeal SECURITY → HMAC
    (typically prefixed whsec_…). Custom SECURITY "Secret" headers are unrelated.

    Fail closed unless DEBUG is on and ENV is exactly development:
      - missing DOCUSEAL_WEBHOOK_SECRET → reject (DEBUG alone is not enough)
      - missing/invalid signature → reject
      - timestamp outside ±5 minutes → reject (DocuSeal TOLERANCE)
    """
    import time

    secret = os.getenv("DOCUSEAL_WEBHOOK_SECRET", "").strip()
    debug = os.getenv("DEBUG", "false").lower() in ("1", "true", "yes")
    from dashboard.auth.dev_mode import unconfigured_secret_allowed

    # Fail closed unless explicit ENV=development (and no REQUIRE_* flag).
    is_prod = not unconfigured_secret_allowed("REQUIRE_DOCUSEAL_WEBHOOK_SECRET")

    if not secret:
        if debug and not is_prod:
            logger.warning("[docuseal_webhook] DOCUSEAL_WEBHOOK_SECRET unset — allowing in DEBUG only")
            return True
        logger.error(
            "[docuseal_webhook] DOCUSEAL_WEBHOOK_SECRET not set — rejecting "
            "(set secret in DocuSeal admin + env)"
        )
        return False

    if not signature:
        logger.warning("[docuseal_webhook] missing signature header — rejecting")
        return False

    sig = signature.strip()
    # DocuSeal canonical: "{unix_ts}.{hmac_hex}" over "{ts}.{body}"
    if "." in sig:
        ts_str, _, provided = sig.partition(".")
        try:
            ts = int(ts_str)
        except ValueError:
            ts = None
        if ts is not None and provided:
            now = int(time.time())
            # Match DocuSeal WebhookUrls::Signatures::TOLERANCE (5 minutes)
            if abs(now - ts) > 300:
                logger.warning(
                    "[docuseal_webhook] signature timestamp outside tolerance "
                    "(skew=%ss) — rejecting",
                    now - ts,
                )
                return False
            signed = f"{ts}.".encode("utf-8") + payload
            expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, provided.lower()):
                return True
            logger.warning("[docuseal_webhook] invalid DocuSeal timestamp.hmac signature — rejecting")
            return False

    # Legacy / non-DocuSeal hex or sha256=hex over raw body only
    legacy = sig.lower()
    if legacy.startswith("sha256="):
        legacy = legacy[7:]
    expected_legacy = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    ok = hmac.compare_digest(expected_legacy, legacy)
    if not ok:
        logger.warning("[docuseal_webhook] invalid signature — rejecting")
    return ok


@webhooks_bp.post("/webhooks/docuseal")
async def docuseal_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Handle DocuSeal form/submission webhooks.

    Events of interest:
      - form.completed       — one submitter finished
      - submission.completed — all submitters finished → shared exactly-once
                               completion handler (claim → 200 → background work)
      - form.declined / submission.expired / submission.created — audit + status

    Configure in DocuSeal admin → Webhooks →
      URL: https://leads.shamrockbailbonds.biz/api/webhooks/docuseal
    """
    from dashboard.routers.events import publish_event

    raw = await request.body()
    signature = (
        request.headers.get("X-DocuSeal-Signature")
        or request.headers.get("X-Webhook-Signature")
        or request.headers.get("X-Signature")
        or ""
    )
    if not verify_docuseal_signature(raw, signature):
        return JSONResponse({"error": "Invalid signature"}, status_code=401)

    try:
        data = await request.json() or {}
    except Exception:
        import json as _json

        try:
            data = _json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            data = {}

    now_iso = datetime.now(timezone.utc).isoformat()
    event_type = (
        data.get("event_type")
        or data.get("event")
        or data.get("type")
        or "unknown"
    )
    event_l = str(event_type).lower().strip()
    # Nested data payload (DocuSeal often wraps under "data")
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    if not isinstance(payload, dict):
        payload = {}

    submission_id = (
        payload.get("submission_id")
        or payload.get("id")
        or (payload.get("submission") or {}).get("id")
        or data.get("submission_id")
        or ""
    )
    # form.completed is per-submitter — submission id may be nested
    if not submission_id and isinstance(payload.get("submission"), dict):
        submission_id = payload["submission"].get("id") or ""

    external_id = payload.get("external_id") or ""
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    packet_id_hint = metadata.get("packet_id") or ""
    if not packet_id_hint and external_id and ":" in str(external_id):
        packet_id_hint = str(external_id).split(":")[0]

    packets_col = get_collection("paperwork_packets")

    async def _find_packet():
        pkt = None
        if submission_id:
            sid = submission_id
            or_clause = [
                {"docuseal_submission_id": sid},
                {"docuseal_submission_id": str(sid)},
            ]
            if str(sid).isdigit():
                or_clause.append({"docuseal_submission_id": int(sid)})
            pkt = await packets_col.find_one({"$or": or_clause})
        if not pkt and packet_id_hint:
            pkt = await packets_col.find_one({"packet_id": packet_id_hint})
        return pkt

    # Audit first (immutable). A PKT-TEST- packet, or one stored with is_test,
    # is tagged so reports can leave it out. Other events stay the same shape.
    packet_for_audit = None
    try:
        packet_for_audit = await _find_packet()
    except Exception:
        packet_for_audit = None
    try:
        from dashboard.services.staff_test_case import (
            audit_test_marker,
            docuseal_event_is_test,
        )

        audit_events = get_collection("audit_events")
        audit_doc = {
            "source": "docuseal_webhook",
            "event_type": event_type,
            "payload": data,
            "timestamp": now_iso,
        }
        if docuseal_event_is_test(packet_for_audit, str(packet_id_hint or "")):
            tagged_id = str(packet_id_hint or "")
            booking = ""
            if isinstance(packet_for_audit, dict):
                tagged_id = str(packet_for_audit.get("packet_id") or tagged_id)
                booking = str(
                    packet_for_audit.get("booking_number")
                    or packet_for_audit.get("defendant_booking_number")
                    or ""
                )
            audit_doc.update(audit_test_marker(tagged_id, booking_number=booking))
        await audit_events.insert_one(audit_doc)
    except Exception as audit_exc:
        logger.warning("[docuseal_webhook] audit insert failed: %s", audit_exc)

    logger.info("[docuseal_webhook] event=%s", event_type)

    # Lifecycle events that do not complete the packet
    lifecycle_status_map = {
        "form.declined": "declined",
        "form_declined": "declined",
        "submission.declined": "declined",
        "submission.expired": "expired",
        "submission_expired": "expired",
        "submission.created": "sent",
        "submission_created": "sent",
        "form.started": "in_progress",
        "form.viewed": "viewed",
    }
    is_lifecycle = event_l in lifecycle_status_map or (
        "complet" not in event_l
        and any(x in event_l for x in ("declin", "expir", "created", "started", "viewed"))
    )
    if is_lifecycle:
        st = lifecycle_status_map.get(event_l)
        if not st:
            if "declin" in event_l:
                st = "declined"
            elif "expir" in event_l:
                st = "expired"
            elif "created" in event_l:
                st = "sent"
            else:
                st = "in_progress"
        packet = await _find_packet()
        if packet:
            await packets_col.update_one(
                {"packet_id": packet.get("packet_id")},
                {
                    "$set": {
                        "docuseal_last_event": event_type,
                        "docuseal_last_event_at": now_iso,
                        "docuseal_status": st,
                        "esign_provider": "docuseal",
                        **({"status": st} if st in ("declined", "expired") else {}),
                    }
                },
            )
            try:
                await publish_event(
                    f"docuseal_{st}",
                    {
                        "packet_id": packet.get("packet_id"),
                        "submission_id": submission_id,
                        "event": event_type,
                    },
                )
            except Exception:
                pass
        return JSONResponse(
            status_code=200,
            content={"success": True, "action": "lifecycle_logged", "event": event_type, "status": st},
        )

    # Completion-style events
    complete_events = {
        "form.completed",
        "submission.completed",
        "form_completed",
        "submission_completed",
        "completed",
    }
    if event_l not in complete_events and "complet" not in event_l:
        return JSONResponse(
            status_code=200,
            content={"success": True, "action": "logged_only", "event": event_type},
        )

    packet = await _find_packet()

    if not packet:
        logger.warning(
            "[docuseal_webhook] no packet for submission_id=%s packet_hint=%s",
            submission_id,
            packet_id_hint,
        )
        return JSONResponse(
            status_code=200,
            content={"success": True, "warning": "packet_not_found", "submission_id": submission_id},
        )

    packet_id = packet.get("packet_id", "")
    defendant_name = packet.get("defendant_name", "Unknown")

    # Full completion: submission.* OR bare "completed" with a submission_id
    is_full = (
        "submission" in event_l
        or event_l in ("completed", "submission_completed")
        or (event_l == "completed" and bool(submission_id))
    )
    # form.completed alone is per-party
    if event_l.startswith("form.") and "submission" not in event_l:
        is_full = False

    if not is_full:
        # Track individual submitter completion (do not Drive-file yet)
        role = payload.get("role") or metadata.get("party_role") or ""
        # Sanitize role for dotted Mongo keys
        role_key = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in str(role or "unknown"))[:64]
        await packets_col.update_one(
            {"packet_id": packet_id},
            {
                "$set": {
                    "docuseal_last_event": event_type,
                    "docuseal_last_event_at": now_iso,
                    f"docuseal_parties.{role_key}.completed_at": now_iso,
                    "esign_provider": "docuseal",
                    "docuseal_status": "partially_signed",
                },
                "$addToSet": {"docuseal_completed_roles": role or "unknown"},
            },
        )
        try:
            await publish_event(
                "docuseal_form_completed",
                {
                    "packet_id": packet_id,
                    "submission_id": submission_id,
                    "role": role,
                    "defendant_name": defendant_name,
                },
            )
        except Exception:
            pass
        return JSONResponse(
            status_code=200,
            content={"success": True, "action": "party_recorded", "packet_id": packet_id},
        )

    # ── Full submission complete → shared exactly-once handler ─────────────
    # dashboard/services/docuseal_completion.py owns every side effect (Drive,
    # packet/bond_cases status, SSE, legacy payment link switch, stage-only
    # share invoice, court sync, Slack) for BOTH this webhook and the cron
    # poller. We only (1) record that a completion webhook arrived, (2) try to
    # atomically claim the packet, and (3) return 200 right away; the slow work
    # runs in a background task so DocuSeal's 15s read timeout never triggers a
    # redelivery. A crashed background run is retried by the poller once its
    # lease expires.
    from dashboard.services.docuseal_completion import (
        SOURCE_WEBHOOK,
        claim_completion,
        mark_webhook_received,
        run_claimed_completion_safely,
    )

    await mark_webhook_received(packets_col, packet, event_type=event_type, now_iso=now_iso)
    claimed = await claim_completion(packets_col, packet, source=SOURCE_WEBHOOK)
    if not claimed:
        logger.info(
            "[docuseal_webhook] completion already claimed/done — ignoring delivery packet=%s",
            packet_id,
        )
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "action": "completion_duplicate_ignored",
                "packet_id": packet_id,
                "submission_id": submission_id,
            },
        )

    background_tasks.add_task(
        run_claimed_completion_safely,
        claimed,
        get_col=get_collection,
        source=SOURCE_WEBHOOK,
        submission_id=submission_id,
        event_type=event_type,
    )
    logger.info("[docuseal_webhook] completion claimed packet=%s — processing in background", packet_id)
    return JSONResponse(
        status_code=200,
        content={
            "success": True,
            "action": "completion_accepted",
            "packet_id": packet_id,
            "submission_id": submission_id,
        },
    )
