"""Public Shannon/voice path health + top-bar ecosystem strip & outbox replay (no secrets/PII)."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.booking_identity import redact_internal_keys

logger = logging.getLogger(__name__)

shannon_health_bp = APIRouter(prefix="/api", tags=["shannon_health"])

_STRIP_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_STRIP_TTL_SECS = 15.0

VOICE_URL = "https://shamrock-telegram.netlify.app/api/twilio-voice"
VOICE_FALLBACK_URL = "https://shamrock-telegram.netlify.app/api/twilio-voice-fallback"
MEMORY_STATUS_PATH = "/api/agent-brain/memory/status"
DESK_E164 = "+12399550301"
OFFICE_E164 = "+12393322245"
SHANNON_E164 = "+17272952245"


async def collect_shannon_path_checks() -> dict:
    """BlueBubbles, Mem0, unsigned Netlify voice 403, fallback Dial 332, GAS health."""
    checks = {}
    ok = True

    try:
        from dashboard.extensions import BB_SERVERS, init_bluebubbles
        if not BB_SERVERS:
            init_bluebubbles()
        from dashboard.routers.legacy import imessage_status
        bb = await imessage_status()
        checks["bluebubbles"] = {
            "ok": bool(bb.get("connected")),
            "path_in_use": (bb.get("servers") or [{}])[0].get("path_in_use"),
        }
        ok = ok and checks["bluebubbles"]["ok"]
    except Exception as exc:
        checks["bluebubbles"] = {"ok": False, "error": type(exc).__name__}
        ok = False

    try:
        from dashboard.services.mem0_service import status_snapshot
        snap = status_snapshot()
        checks["mem0"] = {
            "ok": bool(snap.get("configured")),
            "enabled": bool(snap.get("enabled")),
            "status_path": MEMORY_STATUS_PATH,
        }
        ok = ok and checks["mem0"]["ok"]
    except Exception as exc:
        checks["mem0"] = {"ok": False, "error": type(exc).__name__}
        ok = False

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(VOICE_URL)
        checks["netlify_voice"] = {"ok": r.status_code == 403, "status": r.status_code}
        ok = ok and checks["netlify_voice"]["ok"]
    except Exception as exc:
        checks["netlify_voice"] = {"ok": False, "error": type(exc).__name__}
        ok = False

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(VOICE_FALLBACK_URL)
        body = r.text or ""
        fallback_ok = (
            r.status_code == 200
            and DESK_E164 in body
            and OFFICE_E164 in body
            and SHANNON_E164 in body
        )
        checks["netlify_voice_fallback"] = {
            "ok": fallback_ok,
            "status": r.status_code,
        }
        ok = ok and fallback_ok
    except Exception as exc:
        checks["netlify_voice_fallback"] = {"ok": False, "error": type(exc).__name__}
        ok = False

    gas = (os.getenv("GAS_WEB_APP_URL") or "").rstrip("/")
    if gas:
        try:
            async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
                r = await client.get(gas, params={"action": "health"})
            checks["gas_health"] = {"ok": r.status_code < 500, "status": r.status_code}
            ok = ok and checks["gas_health"]["ok"]
        except Exception as exc:
            checks["gas_health"] = {"ok": False, "error": type(exc).__name__}
            ok = False
    else:
        checks["gas_health"] = {"ok": False, "error": "GAS_WEB_APP_URL unset"}
        ok = False

    return {"success": ok, "checks": checks}


@shannon_health_bp.get("/ops/shannon-health")
async def shannon_health():
    return await collect_shannon_path_checks()


def invalidate_ecosystem_strip_cache() -> None:
    """Clear the 15s ecosystem strip cache (e.g., immediately after outbox replay)."""
    _STRIP_CACHE["ts"] = 0.0
    _STRIP_CACHE["data"] = None


async def _check_bluebubbles_fast() -> dict[str, Any]:
    try:
        from dashboard.extensions import BB_SERVERS, init_bluebubbles
        from dashboard.routers.legacy import imessage_status

        if not BB_SERVERS:
            init_bluebubbles()
        bb = await asyncio.wait_for(imessage_status(), timeout=4.5)
        connected = bool(isinstance(bb, dict) and bb.get("connected"))
        servers = (bb.get("servers") or [{}]) if isinstance(bb, dict) else [{}]
        path = str((servers[0] or {}).get("path_in_use") or ("connected" if connected else "offline"))
        return {
            "status": "ok" if connected else "down",
            "label": "BlueBubbles",
            "detail": path if connected else "offline (Twilio staff fallback active)",
        }
    except asyncio.TimeoutError:
        return {"status": "warn", "label": "BlueBubbles", "detail": "probe timed out"}
    except Exception as exc:
        return {"status": "down", "label": "BlueBubbles", "detail": type(exc).__name__}


async def _check_docuseal_fast() -> dict[str, Any]:
    api_key = (os.getenv("DOCUSEAL_API_KEY") or "").strip()
    base = (os.getenv("DOCUSEAL_BASE_URL") or "https://sign.shamrockbailbonds.biz").rstrip("/")
    if not api_key:
        return {"status": "warn", "label": "DocuSeal", "detail": "DOCUSEAL_API_KEY unset"}
    try:
        async with httpx.AsyncClient(timeout=4.0, follow_redirects=True) as client:
            r = await client.get(base)
        if r.status_code < 500:
            return {"status": "ok", "label": "DocuSeal", "detail": "sign.shamrockbailbonds.biz"}
        return {"status": "down", "label": "DocuSeal", "detail": f"HTTP {r.status_code}"}
    except Exception as exc:
        return {"status": "down", "label": "DocuSeal", "detail": type(exc).__name__}


def _check_voice_fast() -> dict[str, Any]:
    has_secret = bool((os.getenv("ELEVENLABS_TOOL_SECRET") or os.getenv("SHANNON_TOOL_SECRET") or "").strip())
    mem0_ok = False
    try:
        from dashboard.services.mem0_service import status_snapshot

        snap = status_snapshot()
        mem0_ok = bool(snap.get("enabled") and snap.get("configured"))
    except Exception:
        mem0_ok = False
    if has_secret and mem0_ok:
        return {"status": "ok", "label": "Voice AI", "detail": "FastAPI (17 tools) + Mem0"}
    if has_secret:
        return {"status": "warn", "label": "Voice AI", "detail": "FastAPI ready · Mem0 disabled"}
    return {"status": "down", "label": "Voice AI", "detail": "ELEVENLABS_TOOL_SECRET unset"}


async def _check_outbox_summary() -> dict[str, Any]:
    """Summarize intake_fanout_outbox health with zero PII."""
    try:
        from dashboard.deps import get_collection

        col = get_collection("intake_fanout_outbox")
        since_24h = datetime.now(timezone.utc) - timedelta(hours=24)

        pending = await col.count_documents({"status": {"$in": ["pending", "in_flight"]}})
        failed = await col.count_documents({"status": {"$in": ["failed", "skipped_unconfigured"]}})
        dead = await col.count_documents({"status": "dead"})
        sent_24h = await col.count_documents({"status": "sent", "sent_at": {"$gte": since_24h}})

        rows = await col.find(
            {"status": {"$in": ["pending", "in_flight", "failed", "skipped_unconfigured", "dead"]}},
            {
                "_id": 0,
                "intake_id": 1,
                "target": 1,
                "status": 1,
                "attempts": 1,
                "last_error": 1,
                "updated_at": 1,
                "created_at": 1,
            },
        ).sort("updated_at", -1).limit(20).to_list(length=20)

        items = []
        for r in rows:
            upd = r.get("updated_at") or r.get("created_at")
            upd_str = upd.isoformat() if isinstance(upd, datetime) else str(upd or "")
            items.append(
                {
                    "intake_id": str(r.get("intake_id") or ""),
                    "target": str(r.get("target") or ""),
                    "status": str(r.get("status") or ""),
                    "attempts": int(r.get("attempts") or 0),
                    "last_error": str(r.get("last_error") or "")[:180],
                    "updated_at": upd_str,
                }
            )

        if dead > 0:
            status = "error"
            detail = f"{dead} dead · {failed} retrying · {pending} pending"
        elif failed > 0:
            status = "warn"
            detail = f"{failed} retrying · {pending} pending"
        elif pending > 5:
            status = "warn"
            detail = f"{pending} pending"
        else:
            status = "ok"
            detail = f"clear ({sent_24h} sent / 24h)"

        return {
            "status": status,
            "label": "Outbox",
            "detail": detail,
            "pending": int(pending),
            "failed": int(failed),
            "dead": int(dead),
            "sent_24h": int(sent_24h),
            "attention_count": int(failed + dead),
            "items": items,
        }
    except Exception as exc:
        logger.warning("[ecosystem_strip] outbox check failed: %s", type(exc).__name__)
        return {
            "status": "warn",
            "label": "Outbox",
            "detail": f"check error ({type(exc).__name__})",
            "pending": 0,
            "failed": 0,
            "dead": 0,
            "sent_24h": 0,
            "attention_count": 0,
            "items": [],
        }


@shannon_health_bp.get("/ops/ecosystem-strip")
async def ecosystem_health_strip(request: Request):
    """Compact 4-bridge health summary for the Super CRM top bar (15s cached)."""
    force_refresh = str(request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    now_mono = time.monotonic()
    if not force_refresh and _STRIP_CACHE["data"] and (now_mono - _STRIP_CACHE["ts"]) < _STRIP_TTL_SECS:
        return JSONResponse(_STRIP_CACHE["data"])

    bb, docuseal, outbox = await asyncio.gather(
        _check_bluebubbles_fast(),
        _check_docuseal_fast(),
        _check_outbox_summary(),
    )
    voice = _check_voice_fast()

    statuses = (bb["status"], docuseal["status"], voice["status"], outbox["status"])
    if "down" in statuses or "error" in statuses:
        overall = "error"
    elif "warn" in statuses:
        overall = "warn"
    else:
        overall = "ok"

    payload = redact_internal_keys(
        {
            "success": True,
            "overall": overall,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "bridges": {
                "bluebubbles": bb,
                "docuseal": docuseal,
                "voice": voice,
                "outbox": outbox,
            },
        }
    )
    _STRIP_CACHE["ts"] = now_mono
    _STRIP_CACHE["data"] = payload
    return JSONResponse(payload)


@shannon_health_bp.post("/ops/outbox/replay")
async def replay_outbox_deliveries(request: Request):
    """1-click replay of failed/retrying/dead intake_fanout_outbox deliveries."""
    try:
        body = await request.json() or {}
    except Exception:
        body = {}

    intake_id_filter = str(body.get("intake_id") or "").strip()
    include_dead = bool(body.get("include_dead", False)) or bool(intake_id_filter)
    try:
        limit = max(1, min(int(body.get("limit") or 25), 25))
    except (TypeError, ValueError):
        limit = 25

    from dashboard.deps import get_collection
    from dashboard.services import intake_fanout as fo

    col = get_collection("intake_fanout_outbox")
    now = datetime.now(timezone.utc)
    allowed_statuses = ["pending", "failed", "skipped_unconfigured", "in_flight"]
    if include_dead:
        allowed_statuses.append("dead")

    query: dict[str, Any] = {"status": {"$in": allowed_statuses}}
    if intake_id_filter:
        query["intake_id"] = intake_id_filter

    rows = await col.find(query, {"_id": 0, "intake_id": 1, "target": 1, "status": 1}).limit(limit * 3).to_list(
        length=limit * 3
    )

    distinct_ids: list[str] = []
    seen: set[str] = set()
    for r in rows:
        iid = str(r.get("intake_id") or "").strip()
        if iid and iid not in seen:
            seen.add(iid)
            distinct_ids.append(iid)
            if len(distinct_ids) >= limit:
                break

    if not distinct_ids:
        invalidate_ecosystem_strip_cache()
        return JSONResponse(
            {
                "success": True,
                "replayed_intakes": 0,
                "sent_count": 0,
                "failed_count": 0,
                "outcomes": {},
                "message": "No unsent outbox deliveries to replay.",
            }
        )

    # Reset next_attempt_at (and dead rows if explicitly replaying) so process_intake executes immediately.
    for iid in distinct_ids:
        await col.update_many(
            {"intake_id": iid, "status": {"$in": allowed_statuses}},
            {"$set": {"status": "failed", "next_attempt_at": now, "updated_at": now}},
        )
        if include_dead:
            await col.update_many(
                {"intake_id": iid, "status": "failed", "attempts": {"$gte": fo.MAX_ATTEMPTS}},
                {"$set": {"attempts": max(0, fo.MAX_ATTEMPTS - 1)}},
            )

    outcomes: dict[str, dict[str, str]] = {}
    sent_count = 0
    failed_count = 0
    for iid in distinct_ids:
        res = await fo.process_intake(iid)
        outcomes[iid] = res
        for st in res.values():
            if st == "sent":
                sent_count += 1
            elif st in ("failed", "dead", "skipped_unconfigured"):
                failed_count += 1

    invalidate_ecosystem_strip_cache()
    return JSONResponse(
        redact_internal_keys(
            {
                "success": True,
                "replayed_intakes": len(distinct_ids),
                "sent_count": sent_count,
                "failed_count": failed_count,
                "outcomes": outcomes,
                "message": f"Replayed {len(distinct_ids)} intake(s): {sent_count} sent, {failed_count} still failing.",
            }
        )
    )
