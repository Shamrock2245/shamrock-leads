"""
Shared DocuSeal ``submission.completed`` handler — exactly-once side effects.

Used by BOTH completion paths:
  - dashboard/routers/webhooks.py              docuseal_webhook (submission.completed)
  - dashboard/services/lifecycle_automations.py run_docuseal_poller (cron backup)

Design
------
1. **Atomic claim per packet.** ``claim_completion`` does a single Mongo
   ``find_one_and_update`` on ``paperwork_packets`` that only matches when the
   packet's completion lease is free (never claimed, released, or expired) AND
   there is still work to do. Only the caller that wins the claim performs side
   effects. The lease (``DOCUSEAL_COMPLETION_LEASE_SECONDS``, default 900s)
   lets the poller retry a run that crashed mid-way.

2. **Per-step stamps.** Every step writes
   ``docuseal_completion.steps.<step>.state`` (done / skipped / gave_up are
   terminal; failed is retryable). A step with a terminal stamp is never run
   again, so each step runs exactly once; a failed step is retried by the next
   claim (the poller picks up packets whose ``docuseal_completion.done_at`` is
   unset). Retries are capped per step, then the step is stamped ``gave_up``.
   Stamps are written with ``claim_token`` in the filter, so a runner that lost
   its lease can't overwrite the new owner's state.

3. **Steps (in the order the webhook ran them before):**
     drive_upload   signed PDF → Drive "Completed Bonds" (skipped if a Drive link exists)
     packet_signed  paperwork_packets status=signed / docuseal_status=completed
     bond_cases     Packet_Status / Signature_Status = signed
     sse_event      publish_event("docuseal_submission_completed")
     legacy_payment_link   (behind the switch below; never retried)
     share_invoice  SwipeSimple Share Invoice for the confirmed down payment.
                    Skipped (premium_unconfirmed) until staff confirm.
                    Customer dispatch only when SWIPESIMPLE_DISPATCH_LIVE=1;
                    otherwise the invoice is staged and dispatch is a dry-run.
     auto_confirm   (before share_invoice) behind PREMIUM_AUTO_CONFIRM, default
                    off: confirm premium = down = max($100, 10% of the bond),
                    paid in full, confirmed_by "auto", audit auto_10pct. Never
                    overwrites a staff confirmation. Unknown / ambiguous bond
                    or bond amount → needs_review (no invoice, no text).
                    Transient errors retry (cap 3) and hold share_invoice.
                    Not a required step: off means no stamp at all.
     auto_send      text the staged invoice link once (behind
                    SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING, default off, AND
                    SWIPESIMPLE_DISPATCH_LIVE). Uses dispatch_invoice's
                    one-send claim with indemnitor_only; any failure,
                    including a missing or conflicting indemnitor contact,
                    → needs_review, never retried, never the defendant.
                    Not a required step: off means no stamp at all.
                    Owner exception (Brendan O'Neal, 2026-11-04): this one
                    automatic pay-link text after signing is approved. It is
                    not a license for chase, a second text, SMS fallback, or
                    any other automated client outreach.
     court_sync     seed_court_calendar_for_bond
     slack          non-PII Slack post

Legacy payment link switch — DEFAULT OFF (owner decision 2026-09-25)
-------------------------------------------------------------------
``maybe_send_packet_payment_link`` auto-SENDS the static SwipeSimple link to
the customer (BlueBubbles / Gmail). It is OFF by default on ALL THREE automatic
paths — DocuSeal completion (this handler), intake promote, and packet
finalize — via one switch, ``DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK``
(parsed in ``legacy_payment_link_switch``; unset or unrecognized → off).

  unset / "0" / "false" / "off" / unknown  → off everywhere (default; fail closed)
  "1" / "true" / "yes" / "on" / "webhook"  → completion: only packets where a
            submission.completed WEBHOOK was received (previous production
            behavior); intake promote + packet finalize: enabled.
  "all"     → completion: webhook AND poller; intake promote + finalize: enabled.

Even when enabled, the service sends ONLY when a STAFF-CONFIRMED premium is
present (``premium_confirmed_amount`` + ``premium_confirmed_at`` +
``premium_confirmed_by``); otherwise the step is stamped
``skipped: premium_unconfirmed``. Stored ``premium`` values (often the 10%
estimate) never count. Staff set the trio with
``POST /api/paperwork/confirm-premium`` (session user, never the body).

Reversible with the env flag (or the one-line ``LEGACY_PAYMENT_LINK_DEFAULT``
constant in ``legacy_payment_link_switch``). When enabled, sends are send-once
twice over: this handler stamps ``started`` before the call (never retried), and
the service itself claims ``payment_link_send_once`` atomically BEFORE sending,
so concurrent DocuSeal retries, the poller, packet finalize, or a >24h gap can
never double-send.

PII: logs carry packet_id / bond_id / step / reason / exception type only.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

from core.booking_identity import redact_internal_keys

logger = logging.getLogger(__name__)

# OWNER SWITCH — legacy static payment link. DEFAULT OFF. Single source of truth
# lives in ``legacy_payment_link_switch`` (shared with intake promote + packet
# finalize); re-exported here for backwards compatibility.
from dashboard.services import legacy_payment_link_switch as _switch  # noqa: E402
from dashboard.services.legacy_payment_link_switch import (  # noqa: E402,F401
    LEGACY_MODES,
    LEGACY_PAYMENT_LINK_DEFAULT,
    LEGACY_PAYMENT_LINK_ENV,
)

LEASE_SECONDS_DEFAULT = 900
LEASE_ENV = "DOCUSEAL_COMPLETION_LEASE_SECONDS"

SOURCE_WEBHOOK = "webhook"
SOURCE_POLLER = "poller"

STEP_DRIVE = "drive_upload"
STEP_PACKET = "packet_signed"
STEP_BOND_CASES = "bond_cases"
STEP_EVENT = "sse_event"
STEP_LEGACY = "legacy_payment_link"
STEP_SHARE = "share_invoice"
STEP_AUTO_CONFIRM = "auto_confirm"
STEP_AUTO_SEND = "auto_send"
STEP_COURT = "court_sync"
STEP_SLACK = "slack"

# Steps that must be terminal before the packet's completion is "done".
# The legacy payment link is excluded: in "webhook" mode it may legitimately
# wait for a webhook that never comes (poller-only completion).
REQUIRED_STEPS = (
    STEP_DRIVE,
    STEP_PACKET,
    STEP_BOND_CASES,
    STEP_EVENT,
    STEP_SHARE,
    STEP_COURT,
    STEP_SLACK,
)

TERMINAL_STATES = frozenset({"done", "skipped", "gave_up"})

# Retry caps (per step, counted across claims). The poller runs every 30 min.
MAX_ATTEMPTS = {
    STEP_DRIVE: 10,
    STEP_PACKET: 5,
    STEP_BOND_CASES: 5,
    STEP_SHARE: 3,
    STEP_COURT: 5,
    STEP_SLACK: 5,
}

# Packets completed by the pre-shared-handler code (status already "signed"
# with no completion record) only get the Drive retry — never a retroactive
# Slack / invoice / court / bond_cases replay.
PREEXISTING_SKIP_STEPS = (
    STEP_PACKET,
    STEP_BOND_CASES,
    STEP_EVENT,
    STEP_LEGACY,   # never a customer message for a historical packet, whatever the switch says
    STEP_SHARE,
    STEP_COURT,
    STEP_SLACK,
)

# Drive-only backfill of pre-handler completions (poller "legacy_drive" set).
# Idempotency: a packet with ANY of these fields set is treated as already filed
# and is never uploaded again. (``signed_pdf_drive_id`` historically held the
# upload FOLDER id, but was only ever written after a successful upload.)
DRIVE_LINK_FIELDS = ("signed_pdf_drive_url", "drive_link")
DRIVE_FILE_ID_FIELDS = ("signed_pdf_drive_file_id", "signed_pdf_drive_id")
DRIVE_MARKER_FIELDS = DRIVE_LINK_FIELDS + DRIVE_FILE_ID_FIELDS
# Rate limit (poller config keys; env not needed — lifecycle config is in Mongo).
DRIVE_BACKFILL_BATCH_DEFAULT = 10       # uploads attempted per poller tick
DRIVE_BACKFILL_BATCH_MAX = 50
DRIVE_BACKFILL_DELAY_DEFAULT = 2.0      # seconds between backfill uploads
DRIVE_BACKFILL_DELAY_MAX = 30.0

_C = "docuseal_completion"

GetCol = Callable[[str], Any]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _log_prefix(source: str) -> str:
    return "[docuseal_webhook]" if source == SOURCE_WEBHOOK else "[docuseal-poll]"


def _share_source(source: str) -> str:
    # Same `source` strings PR #56 used.
    return "docuseal_submission_completed" if source == SOURCE_WEBHOOK else "docuseal_poller_completed"


def _legacy_payment_link_mode() -> str:
    """'off' (default) | 'webhook' | 'all' — see ``legacy_payment_link_switch``."""
    return _switch.legacy_payment_link_mode()


def _lease_seconds() -> int:
    try:
        val = int(os.getenv(LEASE_ENV) or LEASE_SECONDS_DEFAULT)
    except ValueError:
        val = LEASE_SECONDS_DEFAULT
    return max(60, val)


def _completion(packet: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    rec = (packet or {}).get(_C)
    return rec if isinstance(rec, dict) else {}


def _step(packet: Optional[Mapping[str, Any]], step: str) -> Dict[str, Any]:
    steps = _completion(packet).get("steps")
    if not isinstance(steps, dict):
        return {}
    rec = steps.get(step)
    return rec if isinstance(rec, dict) else {}


def _is_terminal(packet: Optional[Mapping[str, Any]], step: str) -> bool:
    return _step(packet, step).get("state") in TERMINAL_STATES


def packet_filter(packet: Mapping[str, Any]) -> Dict[str, Any]:
    if packet.get("_id") is not None:
        return {"_id": packet["_id"]}
    return {"packet_id": packet.get("packet_id")}


def _lease_free_clause(now: datetime) -> Dict[str, Any]:
    # None matches "missing" and "null" in Mongo.
    return {
        "$or": [
            {f"{_C}.lease_expires_at": None},
            {f"{_C}.lease_expires_at": {"$lt": now}},
        ]
    }


def _work_remaining_clause(source: str, mode: str) -> Dict[str, Any]:
    clauses: list = [{f"{_C}.done_at": None}]
    if mode != "off":
        legacy_pending: Dict[str, Any] = {f"{_C}.steps.{STEP_LEGACY}.state": None}
        if source != SOURCE_WEBHOOK:
            # Poller only re-claims a finished packet for the legacy link when
            # a webhook delivery asked for it (webhook arrived while the poller
            # held the lease). Never for historical packets.
            legacy_pending[f"{_C}.webhook_received_at"] = {"$ne": None}
        clauses.append(legacy_pending)
    return {"$or": clauses}


def poller_retry_query(mode: Optional[str] = None) -> Dict[str, Any]:
    """Packets the shared handler already started but has not finished."""
    mode = mode or _legacy_payment_link_mode()
    q: Dict[str, Any] = {
        "esign_provider": "docuseal",
        f"{_C}.started_at": {"$ne": None},
    }
    q.update(_work_remaining_clause(SOURCE_POLLER, mode))
    return q


def poller_legacy_drive_query() -> Dict[str, Any]:
    """Packets completed before this handler existed that have no Drive link AND
    no Drive file id recorded (dedup on both)."""
    q: Dict[str, Any] = {
        "esign_provider": "docuseal",
        "status": "signed",
        _C: {"$exists": False},
        "docuseal_submission_id": {"$exists": True, "$ne": None},
    }
    for field in DRIVE_MARKER_FIELDS:
        q[field] = {"$in": [None, ""]}
    return q


def drive_record_reason(doc: Mapping[str, Any]) -> Optional[str]:
    """'drive_link_exists' / 'drive_file_id_exists' when the packet is already
    filed in Drive, else None."""
    if any(doc.get(f) for f in DRIVE_LINK_FIELDS):
        return "drive_link_exists"
    if any(doc.get(f) for f in DRIVE_FILE_ID_FIELDS):
        return "drive_file_id_exists"
    return None


def drive_file_id_from_url(url: Any) -> Optional[str]:
    """Extract the Drive file id from a webViewLink (``/d/<id>/`` or ``?id=<id>``)."""
    import re

    text = str(url or "")
    m = re.search(r"/d/([A-Za-z0-9_-]{10,})", text) or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", text)
    return m.group(1) if m else None


def drive_backfill_limits(cfg: Optional[Mapping[str, Any]] = None) -> tuple:
    """(batch, delay_seconds) from poller config, clamped to sane bounds.

    ``drive_backfill_batch`` (default 10, 1..50) — max backfill packets per tick.
    ``drive_backfill_delay_seconds`` (default 2.0, 0..30) — pause between them.
    """
    cfg = cfg or {}
    try:
        batch = int(cfg.get("drive_backfill_batch") or DRIVE_BACKFILL_BATCH_DEFAULT)
    except (TypeError, ValueError):
        batch = DRIVE_BACKFILL_BATCH_DEFAULT
    raw_delay = cfg.get("drive_backfill_delay_seconds")
    try:
        delay = float(DRIVE_BACKFILL_DELAY_DEFAULT if raw_delay is None or raw_delay == "" else raw_delay)
    except (TypeError, ValueError):
        delay = DRIVE_BACKFILL_DELAY_DEFAULT
    batch = max(1, min(batch, DRIVE_BACKFILL_BATCH_MAX))
    delay = max(0.0, min(delay, DRIVE_BACKFILL_DELAY_MAX))
    return batch, delay


def is_backfill_packet(doc: Mapping[str, Any]) -> bool:
    """A pre-handler completion: either never claimed (legacy query) or claimed
    with ``preexisting_completion`` (Drive-only; everything else skipped)."""
    rec = doc.get(_C)
    if not isinstance(rec, Mapping) or not rec:
        return str(doc.get("status") or "").lower() == "signed"
    return bool(rec.get("preexisting_completion"))


async def mark_webhook_received(packets_col, packet: Mapping[str, Any], *, event_type: str, now_iso: str) -> None:
    """Record that a completion webhook arrived (drives the legacy switch in 'webhook' mode)."""
    await packets_col.update_one(
        packet_filter(packet),
        {
            "$set": {
                f"{_C}.webhook_received_at": now_iso,
                "docuseal_last_event": event_type,
                "docuseal_last_event_at": now_iso,
            }
        },
    )


async def claim_completion(
    packets_col,
    packet: Mapping[str, Any],
    *,
    source: str,
    mode: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """
    Atomically claim the packet's completion. Returns the claimed packet doc
    (post-claim state, includes ``docuseal_completion.claim_token``) or None
    when another run holds a live lease or there is nothing left to do.
    """
    from pymongo import ReturnDocument

    mode = mode or _legacy_payment_link_mode()
    now = now or _now()
    token = uuid.uuid4().hex
    filt = dict(packet_filter(packet))
    filt["$and"] = [_lease_free_clause(now), _work_remaining_clause(source, mode)]
    update = {
        "$set": {
            f"{_C}.claim_token": token,
            f"{_C}.claimed_at": now.isoformat(),
            f"{_C}.claimed_by": source,
            f"{_C}.lease_expires_at": now + timedelta(seconds=_lease_seconds()),
        },
        "$inc": {f"{_C}.runs": 1},
    }
    doc = await packets_col.find_one_and_update(
        filt, update, return_document=ReturnDocument.AFTER
    )
    if not doc:
        return None
    if _completion(doc).get("claim_token") != token:  # defensive (fakes / old servers)
        return None
    return doc


class _LostLease(Exception):
    pass


class _Run:
    """One claimed execution of the completion steps."""

    def __init__(
        self,
        doc: Dict[str, Any],
        *,
        get_col: GetCol,
        source: str,
        submission_id: Any,
        event_type: str,
        cfg: Mapping[str, Any],
    ):
        self.doc = doc
        self.get_col = get_col
        self.packets = get_col("paperwork_packets")
        self.source = source
        self.submission_id = submission_id or doc.get("docuseal_submission_id") or ""
        self.event_type = event_type
        self.cfg = cfg or {}
        self.token = _completion(doc).get("claim_token")
        self.filter = packet_filter(doc)
        self.packet_id = doc.get("packet_id") or str(doc.get("_id", ""))
        self.pfx = _log_prefix(source)
        self.mode = _legacy_payment_link_mode()
        self.result: Dict[str, Any] = {
            "packet_id": self.packet_id,
            "source": source,
            "ran": [],
            "signed": False,
            "filed_drive": False,
            "drive_error": None,
            "done": False,
        }

    # ── Mongo helpers (always scoped to our claim token) ──────────────────
    def _owned(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        f = dict(self.filter)
        f[f"{_C}.claim_token"] = self.token
        if extra:
            f.update(extra)
        return f

    async def _update_owned(self, update: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> bool:
        res = await self.packets.update_one(self._owned(extra), update)
        return bool(getattr(res, "matched_count", 1))

    async def _reload(self) -> None:
        fresh = await self.packets.find_one(self.filter)
        if fresh:
            self.doc = fresh

    async def stamp(self, step: str, state: str, *, count_attempt: bool = False, **info: Any) -> None:
        now_iso = _now().isoformat()
        sets: Dict[str, Any] = {
            f"{_C}.steps.{step}.state": state,
            f"{_C}.steps.{step}.at": now_iso,
            f"{_C}.steps.{step}.source": self.source,
        }
        for k, v in info.items():
            sets[f"{_C}.steps.{step}.{k}"] = v
        update: Dict[str, Any] = {"$set": sets}
        if count_attempt:
            update["$inc"] = {f"{_C}.steps.{step}.attempts": 1}
        if not await self._update_owned(update):
            raise _LostLease(step)
        self.result["ran"].append((step, state))
        # keep local view in sync for later steps
        steps = self.doc.setdefault(_C, {}).setdefault("steps", {})
        rec = steps.setdefault(step, {})
        rec.update({"state": state, **info})
        if count_attempt:
            rec["attempts"] = int(rec.get("attempts") or 0) + 1

    async def fail(self, step: str, *, error_type: str, reason: str = "") -> None:
        attempts = int(_step(self.doc, step).get("attempts") or 0) + 1
        cap = MAX_ATTEMPTS.get(step, 5)
        state = "gave_up" if attempts >= cap else "failed"
        await self.stamp(step, state, count_attempt=True, error_type=error_type, reason=reason)
        logger.warning(
            "%s completion step=%s %s packet=%s attempt=%s/%s err_type=%s reason=%s",
            self.pfx, step, state, self.packet_id, attempts, cap, error_type, reason,
        )

    # ── common packet facts ────────────────────────────────────────────────
    @property
    def booking_number(self) -> str:
        return self.doc.get("booking_number") or self.doc.get("defendant_booking_number") or ""

    @property
    def defendant_name(self) -> str:
        return self.doc.get("defendant_name") or "Unknown"

    @property
    def surety_id(self) -> str:
        return (self.doc.get("surety_id") or self.doc.get("insurance_company") or "osi").lower().strip()

    def drive_url(self) -> Optional[str]:
        return self.doc.get("signed_pdf_drive_url") or self.doc.get("drive_link") or None

    # ── main ───────────────────────────────────────────────────────────────
    async def execute(self) -> Dict[str, Any]:
        try:
            await self._init_record()
            from dashboard.services.staff_test_case import packet_is_staff_test

            staff_test_packet = packet_is_staff_test(self.doc)
            if staff_test_packet:
                self.result["staff_test_case"] = True
            for step, fn in (
                (STEP_DRIVE, self.step_drive),
                (STEP_PACKET, self.step_packet),
                (STEP_BOND_CASES, self.step_bond_cases),
                (STEP_EVENT, self.step_event),
                (STEP_LEGACY, self.step_legacy_payment_link),
                (STEP_AUTO_CONFIRM, self.step_auto_confirm),
                (STEP_SHARE, self.step_share_invoice),
                (STEP_AUTO_SEND, self.step_auto_send),
                (STEP_COURT, self.step_court),
                (STEP_SLACK, self.step_slack),
            ):
                if step != STEP_LEGACY and _is_terminal(self.doc, step):
                    continue
                if step in (STEP_AUTO_CONFIRM, STEP_AUTO_SEND) and staff_test_packet:
                    continue  # never an auto premium or customer text for a staff test packet; no stamp
                if staff_test_packet:
                    await self.stamp(step, "skipped", reason="staff_test_case")
                    continue
                try:
                    await fn()
                except _LostLease:
                    raise
                except Exception as exc:  # a bug in one step must not stop the others
                    await self.fail(step, error_type=type(exc).__name__, reason="unhandled")
        except _LostLease as lost:
            logger.warning(
                "%s completion lost lease packet=%s at step=%s — another run owns it",
                self.pfx, self.packet_id, lost,
            )
            self.result["lost_lease"] = True
            return self.result
        finally:
            if not self.result.get("lost_lease"):
                try:
                    await self._release()
                except _LostLease:
                    self.result["lost_lease"] = True
        return self.result

    async def _init_record(self) -> None:
        rec = _completion(self.doc)
        if rec.get("started_at"):
            return
        preexisting = str(self.doc.get("status") or "").lower() == "signed"
        now_iso = _now().isoformat()
        if not await self._update_owned({
            "$set": {
                f"{_C}.started_at": now_iso,
                f"{_C}.first_source": self.source,
                f"{_C}.preexisting_completion": preexisting,
            }
        }):
            raise _LostLease("init")
        self.doc.setdefault(_C, {})["started_at"] = now_iso
        if preexisting:
            for step in PREEXISTING_SKIP_STEPS:
                if not _step(self.doc, step):
                    await self.stamp(step, "skipped", reason="completed_before_shared_handler")

    async def _release(self) -> None:
        await self._reload()
        done = all(_is_terminal(self.doc, s) for s in REQUIRED_STEPS)
        now_iso = _now().isoformat()
        sets: Dict[str, Any] = {
            f"{_C}.claim_token": None,
            f"{_C}.lease_expires_at": None,
            f"{_C}.last_run_at": now_iso,
            f"{_C}.last_run_source": self.source,
        }
        if done:
            sets[f"{_C}.done_at"] = now_iso
        if not await self._update_owned({"$set": sets}):
            raise _LostLease("release")
        self.result["done"] = done

    # ── (a) Drive ──────────────────────────────────────────────────────────
    async def step_drive(self) -> None:
        existing = drive_record_reason(self.doc)
        if existing:
            await self.stamp(STEP_DRIVE, "skipped", reason=existing)
            return
        if self.source == SOURCE_POLLER and not bool(self.cfg.get("file_to_drive", True)):
            return  # poller config disabled Drive filing; leave pending, no attempt
        from dashboard.services import docuseal_service as _ds_mod

        now_iso = _now().isoformat()
        ds = _ds_mod.DocuSealService()
        if not self.submission_id or not getattr(ds, "is_configured", False):
            await self.fail(STEP_DRIVE, error_type="NotConfigured", reason="docuseal_not_configured_or_no_submission")
            return
        drive_error: Optional[Dict[str, Any]] = None
        filed: Dict[str, Any] = {}
        try:
            pdf_bytes = await ds.download_combined_pdf(self.submission_id)
        except Exception as exc:
            logger.error("%s PDF download failed packet=%s err_type=%s", self.pfx, self.packet_id, type(exc).__name__)
            pdf_bytes = None
            drive_error = {"error_code": "pdf_download_failed", "error": str(exc)[:300], "at": now_iso}
        if pdf_bytes:
            try:
                filed = ds.file_signed_pdf_to_drive(
                    pdf_bytes,
                    defendant_name=self.defendant_name,
                    surety_id=self.surety_id,
                    packet_id=self.packet_id,
                    booking_number=self.booking_number,
                ) or {}
                if not filed.get("ok"):
                    drive_error = {
                        "error_code": filed.get("error_code"),
                        "error": (filed.get("error") or "")[:300],
                        "auth_mode": filed.get("auth_mode"),
                        "at": now_iso,
                    }
            except Exception as exc:
                logger.error("%s Drive upload error packet=%s err_type=%s", self.pfx, self.packet_id, type(exc).__name__)
                drive_error = {"error_code": "upload_exception", "error": str(exc)[:300], "at": now_iso}
        elif drive_error is None:
            drive_error = {"error_code": "empty_pdf", "error": "empty_pdf", "at": now_iso}

        if filed.get("ok") and filed.get("drive_url"):
            drive_url = filed.get("drive_url")
            sets: Dict[str, Any] = {
                "signed_pdf_drive_url": drive_url,
                "drive_link": drive_url,
                "drive_archive_error": None,
            }
            file_id = drive_file_id_from_url(drive_url)
            if file_id:
                sets["signed_pdf_drive_file_id"] = file_id
            if filed.get("drive_folder_id"):
                sets["drive_folder_id"] = filed.get("drive_folder_id")
                # Legacy field name (historically the folder id) — kept for compat.
                sets["signed_pdf_drive_id"] = filed.get("drive_folder_id")
            if not await self._update_owned({"$set": sets}):
                raise _LostLease(STEP_DRIVE)
            self.doc.update(sets)
            # If bond_cases was already stamped by an earlier run, backfill the link.
            if _is_terminal(self.doc, STEP_BOND_CASES):
                try:
                    await self.get_col("bond_cases").update_one(
                        self._bond_query(), {"$set": {"signed_pdf_drive_url": drive_url}}
                    )
                except Exception as exc:
                    logger.warning("%s bond_cases drive backfill failed packet=%s err_type=%s",
                                   self.pfx, self.packet_id, type(exc).__name__)
            await self.stamp(STEP_DRIVE, "done")
            self.result["filed_drive"] = True
            return

        attempts = int(_step(self.doc, STEP_DRIVE).get("attempts") or 0) + 1
        drive_error = dict(drive_error or {})
        drive_error["attempts"] = attempts
        if attempts >= MAX_ATTEMPTS[STEP_DRIVE]:
            drive_error["gave_up"] = True
        if not await self._update_owned({"$set": {"drive_archive_error": drive_error}}):
            raise _LostLease(STEP_DRIVE)
        self.result["drive_error"] = {
            "error_code": drive_error.get("error_code"),
            "error": (drive_error.get("error") or "")[:200],
        }
        await self.fail(STEP_DRIVE, error_type="DriveFilingFailed", reason=str(drive_error.get("error_code") or ""))

    # ── packet status ──────────────────────────────────────────────────────
    async def step_packet(self) -> None:
        now_iso = _now().isoformat()
        sets: Dict[str, Any] = {
            "status": "signed",
            "esign_provider": "docuseal",
            "docuseal_status": "completed",
            "signed_at": now_iso,
        }
        if self.source == SOURCE_WEBHOOK:
            if self.submission_id:
                sets["docuseal_submission_id"] = self.submission_id
        else:
            sets["signnow_status"] = "signed"
            sets["docuseal_polled_at"] = now_iso
        if not await self._update_owned({"$set": sets}):
            raise _LostLease(STEP_PACKET)
        self.doc.update(sets)
        await self.stamp(STEP_PACKET, "done")
        self.result["signed"] = True

    # ── (d) bond_cases ─────────────────────────────────────────────────────
    def _bond_query(self) -> Dict[str, Any]:
        bond_case_id = self.doc.get("bond_case_id")
        return {"bond_case_id": bond_case_id} if bond_case_id else {"packet_id": self.packet_id}

    async def step_bond_cases(self) -> None:
        bond_update: Dict[str, Any] = {
            "Packet_Status": "signed",
            "Signature_Status": "signed",
            "signed_at": _now().isoformat(),
            "esign_provider": "docuseal",
        }
        if self.drive_url():
            bond_update["signed_pdf_drive_url"] = self.drive_url()
        try:
            await self.get_col("bond_cases").update_one(self._bond_query(), {"$set": bond_update})
        except Exception as exc:
            await self.fail(STEP_BOND_CASES, error_type=type(exc).__name__)
            return
        await self.stamp(STEP_BOND_CASES, "done")

    # ── SSE (in-process dashboard event bus) ───────────────────────────────
    async def step_event(self) -> None:
        try:
            from dashboard.routers import events as _events

            await _events.publish_event(
                "docuseal_submission_completed",
                {
                    "packet_id": self.packet_id,
                    "submission_id": self.submission_id,
                    "defendant_name": self.defendant_name,
                    "drive_url": self.drive_url(),
                    "booking_number": self.booking_number,
                },
            )
        except Exception as exc:
            # Best-effort UI refresh; not worth a retry.
            await self.stamp(STEP_EVENT, "done", ok=False, error_type=type(exc).__name__)
            return
        await self.stamp(STEP_EVENT, "done", ok=True)

    # ── legacy static payment link (behind the owner switch) ───────────────
    async def step_legacy_payment_link(self) -> None:
        if _step(self.doc, STEP_LEGACY).get("state"):
            return  # at-most-once: any stamp (started/done/skipped/failed) is final
        mode = self.mode
        if mode == "off":
            await self.stamp(STEP_LEGACY, "skipped", reason="switch_off")
            logger.info("%s payment_link auto-dispatch off (%s unset/off — default) packet=%s",
                        self.pfx, LEGACY_PAYMENT_LINK_ENV, self.packet_id)
            return
        webhook_seen = bool(_completion(self.doc).get("webhook_received_at")) or self.source == SOURCE_WEBHOOK
        if mode == "webhook" and not webhook_seen:
            return  # poller-only completion: current behavior is "no legacy send"
        # Stamp BEFORE calling so a crash / redelivery can never send twice.
        now_iso = _now().isoformat()
        if not await self._update_owned(
            {"$set": {
                f"{_C}.steps.{STEP_LEGACY}.state": "started",
                f"{_C}.steps.{STEP_LEGACY}.at": now_iso,
                f"{_C}.steps.{STEP_LEGACY}.source": self.source,
                f"{_C}.steps.{STEP_LEGACY}.mode": mode,
            }},
            extra={f"{_C}.steps.{STEP_LEGACY}.state": None},
        ):
            return  # someone else already started it
        self.doc.setdefault(_C, {}).setdefault("steps", {})[STEP_LEGACY] = {"state": "started"}
        legacy_source = "docuseal_submission_completed" if webhook_seen else "docuseal_poller_completed"
        try:
            from dashboard.services import packet_payment_link_service as _pay

            pay_result = await _pay.maybe_send_packet_payment_link(
                packet_id=self.packet_id,
                booking_number=self.booking_number,
                packet_doc=self.doc,
                source=legacy_source,
            )
            pay_result = pay_result or {}
            logger.info(
                "%s payment_link auto-dispatch packet=%s skipped=%s delivered=%s reason=%s",
                self.pfx,
                self.packet_id,
                pay_result.get("skipped"),
                pay_result.get("delivered"),
                pay_result.get("reason") or ("error" if pay_result.get("error") else None),
            )
            # premium_unconfirmed / switch_off / send-once skips → terminal
            # "skipped" (never retried; staff can use the explicit endpoint).
            await self.stamp(
                STEP_LEGACY, "skipped" if pay_result.get("skipped") else "done",
                skipped=bool(pay_result.get("skipped")),
                delivered=bool(pay_result.get("delivered")),
                reason=str(pay_result.get("reason") or "")[:80],
            )
        except Exception as exc:
            logger.warning("%s payment_link auto-dispatch failed (non-fatal, not retried) packet=%s err_type=%s",
                           self.pfx, self.packet_id, type(exc).__name__)
            await self.stamp(STEP_LEGACY, "failed_no_retry", error_type=type(exc).__name__)

    # ── (b1) auto-confirm the premium at signing (default OFF) ─────────────
    AUTO_CONFIRM_MAX_ATTEMPTS = 3

    async def _auto_confirm_review(self, reason: str, **info: Any) -> None:
        logger.warning("%s auto_confirm needs_review reason=%s packet=%s",
                       self.pfx, reason, self.packet_id)
        await self.stamp(STEP_AUTO_CONFIRM, "needs_review", reason=reason, **info)

    async def step_auto_confirm(self) -> None:
        """Confirm the auto premium once when the packet is signed.

        Off unless ``PREMIUM_AUTO_CONFIRM``; off writes nothing. A staff
        confirmation (packet, bond case, or active bond) is never touched:
        the step is stamped ``skipped`` / ``already_confirmed``. A bond that
        is unknown, ambiguous, or does not match the packet's bond id, and a
        bond amount that is missing, zero, unparseable, or disagrees across
        docs, is stamped ``needs_review``: the premium stays unconfirmed, so
        share_invoice stages nothing and auto_send texts nothing. Any stamp
        but ``failed`` is final; the write itself is guarded and idempotent
        (``auto_confirm_premium``), so a retry after a lost lease is safe.
        """
        from dashboard.services import premium_confirmation_service as _pcs

        if not _pcs.auto_confirm_enabled():
            return
        prior = _step(self.doc, STEP_AUTO_CONFIRM)
        if prior and prior.get("state") != "failed":
            return  # at-most-once: any non-retryable stamp is final
        if _completion(self.doc).get("preexisting_completion"):
            return
        if _pcs.confirmation_complete(self.doc) or _pcs.confirmation_complete(
            await _pcs.confirmed_case_doc(self.doc)
        ):
            await self.stamp(STEP_AUTO_CONFIRM, "skipped", reason="already_confirmed")
            return

        from dashboard.services.bond_booking_lookup import (
            BondAmbiguous,
            canonical_booking,
            resolve_bond_pair,
        )
        from dashboard.services.docuseal_share_invoice import resolve_share_invoice_bond_id

        booking = canonical_booking(self.doc) or str(self.doc.get("defendant_booking_number") or "").strip()
        if not booking:
            await self._auto_confirm_review("missing_booking_number")
            return
        packet_bond_id, bond_skip = resolve_share_invoice_bond_id(self.doc)
        if not packet_bond_id:
            await self._auto_confirm_review(bond_skip)
            return
        try:
            case, active = await resolve_bond_pair(booking)
        except BondAmbiguous:
            await self._auto_confirm_review("bond_ambiguous")
            return
        except Exception as exc:
            await self._auto_confirm_retry(type(exc).__name__)
            return
        if not case and not active:
            await self._auto_confirm_review("bond_not_found")
            return
        ids = set()
        for doc in (case, active):
            if isinstance(doc, dict):
                for key in ("bond_case_id", "Bond_Case_ID", "bond_id"):
                    val = str(doc.get(key) or "").strip()
                    if val:
                        ids.add(val)
                if doc.get("_id") is not None:
                    ids.add(str(doc.get("_id")))
        if packet_bond_id not in ids:
            await self._auto_confirm_review("bond_mismatch")
            return

        try:
            result = await _pcs.auto_confirm_premium(
                booking=booking,
                bond_case=case,
                active=active,
                packet=self.doc,
                source="auto_10pct_signing",
            )
        except _pcs.PremiumConfirmationError as exc:
            if int(getattr(exc, "status", 0) or 0) >= 500:
                await self._auto_confirm_retry(str(getattr(exc, "error", "") or "unavailable"))
                return
            await self._auto_confirm_review(str(getattr(exc, "error", "") or "confirmation_refused"))
            return
        if result.get("ok"):
            await self.stamp(
                STEP_AUTO_CONFIRM, "done",
                premium=result.get(_pcs.PREMIUM_CONFIRMED_AMOUNT_FIELD),
                confirmed_by=_pcs.AUTO_ACTOR,
                idempotent=bool(result.get("idempotent")),
            )
            return
        skipped = str(result.get("skipped") or "")
        if skipped == "already_confirmed":
            await self.stamp(STEP_AUTO_CONFIRM, "skipped", reason="already_confirmed")
            return
        if skipped == "switch_off":
            return
        await self._auto_confirm_review(skipped or "not_confirmed")

    async def _auto_confirm_retry(self, error_type: str) -> None:
        attempts = int(_step(self.doc, STEP_AUTO_CONFIRM).get("attempts") or 0) + 1
        if attempts >= self.AUTO_CONFIRM_MAX_ATTEMPTS:
            await self.stamp(STEP_AUTO_CONFIRM, "needs_review", count_attempt=True,
                             reason="auto_confirm_unavailable", error_type=error_type)
            logger.warning("%s auto_confirm gave up → needs_review packet=%s",
                           self.pfx, self.packet_id)
            return
        await self.stamp(STEP_AUTO_CONFIRM, "failed", count_attempt=True, error_type=error_type)
        logger.warning("%s auto_confirm failed (will retry) packet=%s attempt=%s err_type=%s",
                       self.pfx, self.packet_id, attempts, error_type)

    # ── (b2) auto-send the staged invoice link once (default OFF) ──────────
    async def step_auto_send(self) -> None:
        """Text the bond's staged invoice link once after signing.

        Off unless SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING and
        SWIPESIMPLE_DISPATCH_LIVE are both on; off writes nothing. Runs only
        after share_invoice staged a real link (not a dry run). Stamped
        ``started`` before the send, so it is attempted at most once; the
        send goes through ``dispatch_invoice(..., indemnitor_only=True)``
        and its one-send claim. The recipient is the indemnitor phone only.
        A missing or conflicting indemnitor contact raises before any claim
        or send and is held for review (``mark_dispatch_needs_review``).
        The defendant is never the fallback. A failure is never retried.

        Owner exception (Brendan O'Neal, 2026-11-04): one automatic pay-link
        text after DocuSeal signing is approved when both switches are on.
        It does not authorize any other automated client contact.
        """
        from dashboard.services import swipesimple_invoice_service as _ss

        if not _ss.auto_send_after_signing_enabled():
            return
        if _step(self.doc, STEP_AUTO_SEND):
            return  # at-most-once: any stamp is final
        if _completion(self.doc).get("preexisting_completion"):
            return
        share = _step(self.doc, STEP_SHARE)
        bond_id = str(share.get("bond_id") or "").strip()
        if share.get("state") != "done" or not share.get("ok") or share.get("dry_run") or not bond_id:
            logger.info("%s auto_send waiting reason=share_not_staged packet=%s",
                        self.pfx, self.packet_id)
            return
        if not _ss.dispatch_live_enabled():
            logger.info(
                "%s auto_send dry-run (SWIPESIMPLE_DISPATCH_LIVE off) bond_id=%s packet=%s",
                self.pfx, bond_id, self.packet_id,
            )
            return
        now_iso = _now().isoformat()
        if not await self._update_owned(
            {"$set": {
                f"{_C}.steps.{STEP_AUTO_SEND}.state": "started",
                f"{_C}.steps.{STEP_AUTO_SEND}.at": now_iso,
                f"{_C}.steps.{STEP_AUTO_SEND}.source": self.source,
                f"{_C}.steps.{STEP_AUTO_SEND}.bond_id": bond_id,
            }},
            extra={f"{_C}.steps.{STEP_AUTO_SEND}.state": None},
        ):
            return  # another run already started it
        self.doc.setdefault(_C, {}).setdefault("steps", {})[STEP_AUTO_SEND] = {"state": "started"}
        try:
            result = await _ss.dispatch_invoice(
                bond_id, "imessage", indemnitor_only=True,
            ) or {}
        except Exception as exc:
            code = _ss._error_code(exc)
            await _ss.mark_dispatch_needs_review(bond_id, code)
            logger.warning("%s auto_send failed → needs_review bond_id=%s error_code=%s",
                           self.pfx, bond_id, code)
            await self.stamp(STEP_AUTO_SEND, "needs_review", bond_id=bond_id, error_code=code)
            return
        if result.get("sent"):
            await self.stamp(STEP_AUTO_SEND, "done", bond_id=bond_id, dispatched=True)
            return
        if result.get("already_dispatched") or result.get("in_progress") or result.get("dry_run"):
            reason = ("already_dispatched" if result.get("already_dispatched")
                      else "in_progress" if result.get("in_progress") else "dry_run")
            await self.stamp(STEP_AUTO_SEND, "skipped", bond_id=bond_id, reason=reason)
            return
        await _ss.mark_dispatch_needs_review(bond_id, "send_not_accepted")
        logger.warning("%s auto_send not accepted → needs_review bond_id=%s", self.pfx, bond_id)
        await self.stamp(STEP_AUTO_SEND, "needs_review", bond_id=bond_id, error_code="send_not_accepted")

    # ── (b) stage-only share invoice (PR #56 semantics) ─────────────────────
    async def step_share_invoice(self) -> None:
        from dashboard.services.docuseal_share_invoice import resolve_share_invoice_bond_id

        from dashboard.services.premium_confirmation_service import auto_confirm_enabled

        if auto_confirm_enabled() and _step(self.doc, STEP_AUTO_CONFIRM).get("state") == "failed":
            # Auto-confirm will retry; do not stamp share as premium_unconfirmed.
            logger.info("%s share_invoice waiting reason=auto_confirm_retry packet=%s",
                        self.pfx, self.packet_id)
            return
        share_bond_id, share_skip = resolve_share_invoice_bond_id(self.doc)
        if not share_bond_id:
            # Never guess a bond (no booking # / packet_id fallback) — skip.
            logger.info("%s share_invoice stage skipped reason=%s packet=%s",
                        self.pfx, share_skip, self.packet_id)
            await self.stamp(STEP_SHARE, "skipped", reason=share_skip)
            return
        from dashboard.services.premium_confirmation_service import (
            confirmation_complete,
            confirmed_case_doc,
        )
        from dashboard.services import swipesimple_invoice_service as _ss

        confirmed_doc = self.doc if confirmation_complete(self.doc) else await confirmed_case_doc(self.doc)
        if not confirmation_complete(confirmed_doc):
            logger.info("%s share_invoice skipped reason=premium_unconfirmed packet=%s",
                        self.pfx, self.packet_id)
            await self.stamp(STEP_SHARE, "skipped", reason="premium_unconfirmed")
            return

        # Completion never sends or charges. Staging stays dispatch=False even
        # when SWIPESIMPLE_DISPATCH_LIVE is on. A result that claims a send
        # is refused.
        try:
            share_result = await _ss.maybe_issue_share_invoice_for_bond(
                share_bond_id,
                channel="imessage",
                dispatch=False,
                source=_share_source(self.source),
            )
        except _ss.SwipeSimpleLiveDisabled:
            # Flags off: record the confirmed amount and do not call SwipeSimple.
            from dashboard.services.premium_confirmation_service import (
                cents_to_amount,
                invoice_due_cents,
            )

            due = invoice_due_cents(confirmed_doc)
            logger.info(
                "%s share_invoice dry-run SWIPESIMPLE_LIVE off bond_id=%s amount_cents=%s",
                self.pfx, share_bond_id, due,
            )
            await self.stamp(
                STEP_SHARE, "done", ok=True, dry_run=True, dispatched=False,
                bond_id=share_bond_id,
                amount=cents_to_amount(due) if due else "",
            )
            return
        except (_ss.SwipeSimpleInvoiceError, _ss.SwipeSimpleInvoiceNotWired) as exc:
            # Fail-closed business rule (missing premium, mismatch, unresolved
            # create…). Retrying could create a second vendor draft → terminal.
            code = str(exc).split("—", 1)[0].strip().split(" ", 1)[0]
            if code in {"down_payment_zero", "premium_estimate_unconfirmed", "premium_unconfirmed"}:
                await self.stamp(STEP_SHARE, "skipped", reason=code, bond_id=share_bond_id)
                return
            logger.warning(
                "%s share_invoice stage failed (non-fatal) bond_id=%s err_type=%s",
                self.pfx, share_bond_id, type(exc).__name__,
            )
            await self.stamp(STEP_SHARE, "done", ok=False, bond_id=share_bond_id,
                             error_type=type(exc).__name__)
            return
        except Exception as exc:
            logger.warning(
                "%s share_invoice stage failed (non-fatal) bond_id=%s err_type=%s",
                self.pfx, share_bond_id, type(exc).__name__,
            )
            await self.fail(STEP_SHARE, error_type=type(exc).__name__)
            return
        share_result = share_result or {}
        dispatch_result = share_result.get("dispatch")
        if isinstance(dispatch_result, dict) and dispatch_result.get("sent"):
            logger.warning(
                "%s share_invoice refused a live dispatch bond_id=%s",
                self.pfx, share_bond_id,
            )
            await self.stamp(
                STEP_SHARE, "done", ok=False, dispatched=False,
                bond_id=share_bond_id, reason="live_dispatch_refused",
            )
            return
        idempotent = (share_result.get("create") or {}).get("idempotent")
        logger.info(
            "%s share_invoice staged bond_id=%s ok=%s idempotent=%s",
            self.pfx, share_bond_id, share_result.get("ok"), idempotent,
        )
        await self.stamp(
            STEP_SHARE, "done", ok=bool(share_result.get("ok")),
            bond_id=share_bond_id, idempotent=idempotent, dispatched=False,
        )

    # ── (c) court-date sync ────────────────────────────────────────────────
    async def step_court(self) -> None:
        booking_number = self.booking_number
        if not booking_number:
            await self.stamp(STEP_COURT, "skipped", reason="no_booking_number")
            return
        try:
            from dashboard.services import bond_court_seed_service as _seed

            seed_result = await _seed.seed_court_calendar_for_bond(
                booking_number=booking_number,
                source=_share_source(self.source),
            )
        except Exception as exc:
            await self.fail(STEP_COURT, error_type=type(exc).__name__)
            return
        seed_result = seed_result or {}
        logger.info(
            "%s court seed booking=%s success=%s reason=%s gcal=%s",
            self.pfx, booking_number, seed_result.get("success"), seed_result.get("reason"),
            (seed_result.get("gcal") or {}).get("status"),
        )
        await self.stamp(STEP_COURT, "done", success=bool(seed_result.get("success")),
                         reason=str(seed_result.get("reason") or "")[:80])

    # ── (e) Slack + Staff SMS/BlueBubbles alert ────────────────────────────
    async def step_slack(self) -> None:
        # Always notify staff lead-alert phones (9365, 7008, 0178) once per completed packet.
        try:
            from dashboard.services.staff_lead_alerts import (
                format_event_staff_alert,
                schedule_staff_event_alert,
            )

            schedule_staff_event_alert(
                f"docuseal_signed:{self.packet_id}",
                format_event_staff_alert(
                    "paperwork_signed",
                    source=str(self.packet.get("source") or "docuseal"),
                    defendant_name=self.defendant_name,
                    contact_name=str(self.packet.get("indemnitor_name") or ""),
                    contact_phone=str(self.packet.get("indemnitor_phone") or ""),
                    county=str(self.packet.get("county") or ""),
                    reference_id=self.packet_id,
                    notes="DocuSeal packet signed & completed"
                    + (" (Drive filed)" if self.drive_url() else " (Drive pending)"),
                    crm_hash="#paperwork",
                ),
            )
        except Exception:
            logger.debug("[docuseal_completion] staff alert skipped for %s", self.packet_id)

        slack = os.getenv("SLACK_WEBHOOK_LEADS") or os.getenv("SLACK_WEBHOOK_URL") or ""
        if not slack:
            await self.stamp(STEP_SLACK, "skipped", reason="no_slack_webhook")
            return
        try:
            import httpx

            async with httpx.AsyncClient(timeout=8) as client:
                await client.post(
                    slack,
                    json=redact_internal_keys({
                        "text": (
                            f":white_check_mark: *DocuSeal packet signed* — "
                            f"`{self.packet_id}` | {self.defendant_name}"
                            f"{' | Drive filed' if self.drive_url() else ' | Drive pending'}"
                        )
                    }),
                )
        except Exception as exc:
            await self.fail(STEP_SLACK, error_type=type(exc).__name__)
            return
        await self.stamp(STEP_SLACK, "done")


async def run_claimed_completion(
    claimed_doc: Dict[str, Any],
    *,
    get_col: GetCol,
    source: str,
    submission_id: Any = None,
    event_type: str = "submission.completed",
    cfg: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Run every not-yet-terminal step for a packet this caller has claimed."""
    run = _Run(
        claimed_doc,
        get_col=get_col,
        source=source,
        submission_id=submission_id,
        event_type=event_type,
        cfg=cfg or {},
    )
    result = await run.execute()
    logger.info(
        "%s completion run packet=%s done=%s steps=%s",
        run.pfx,
        run.packet_id,
        result.get("done"),
        ",".join(f"{s}:{st}" for s, st in result.get("ran", [])),
    )
    return result


async def run_claimed_completion_safely(claimed_doc: Dict[str, Any], **kwargs: Any) -> Optional[Dict[str, Any]]:
    """Background-task wrapper: never raises; logs exception type only (no PII)."""
    try:
        return await run_claimed_completion(claimed_doc, **kwargs)
    except Exception as exc:
        logger.error(
            "[docuseal_completion] background run failed packet=%s err_type=%s "
            "(lease will expire; poller retries)",
            claimed_doc.get("packet_id"),
            type(exc).__name__,
        )
        return None


async def handle_docuseal_completion(
    packet: Mapping[str, Any],
    *,
    get_col: GetCol,
    source: str,
    submission_id: Any = None,
    event_type: str = "submission.completed",
    cfg: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Claim + run inline (poller path). Returns {'claimed': bool, ...}."""
    claimed = await claim_completion(get_col("paperwork_packets"), packet, source=source)
    if not claimed:
        return {"claimed": False, "packet_id": packet.get("packet_id")}
    res = await run_claimed_completion(
        claimed, get_col=get_col, source=source, submission_id=submission_id,
        event_type=event_type, cfg=cfg,
    )
    res["claimed"] = True
    return res
