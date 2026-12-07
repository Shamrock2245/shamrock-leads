"""Zero-PII client-side error beacon monitor for paperwork portal & Wix/Netlify embeds.

Sanitizes payloads, strips all PII and URL query strings, enforces per-IP
sliding-window rate limits, persists into the existing ``error_log`` collection,
and dispatches throttled Slack alerts without ever storing raw IP or User-Agent
strings.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

from core.booking_identity import redact_internal_keys

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 4096
MAX_EVENTS_PER_IP_PER_MINUTE = 20
RATE_WINDOW_SECONDS = 60.0
SLACK_THROTTLE_SECONDS = 900.0  # 15 minutes per (surface, fingerprint)

_PROD_BEACON_ORIGINS = frozenset({
    "https://paperwork.shamrockbailbonds.biz",
    "https://shamrock-embeds.netlify.app",
    "https://www.shamrockbailbonds.biz",
    "https://shamrockbailbonds.biz",
    "https://leads.shamrockbailbonds.biz",
})

_DEV_BEACON_ORIGINS = frozenset({
    "http://localhost:5050",
    "http://localhost:8088",
    "http://127.0.0.1:5050",
    "http://127.0.0.1:8088",
    "http://testserver",
})

ALLOWED_SURFACES = frozenset({
    "pin_portal",
    "embed_bail_school",
    "embed_first_appearance",
    "embed_communication_preferences",
    "embed_defendant_dashboard",
    "embed_indemnitor_dashboard",
    "embed_portal_login",
    "wix_site",
    "crm_dashboard",
    "unknown",
})

ALLOWED_ERROR_TYPES = frozenset({
    "onerror",
    "unhandledrejection",
    "camera_error",
    "pin_error",
    "network_error",
    "custom",
})

_CRITICAL_ERROR_TYPES = frozenset({"camera_error", "pin_error"})

_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*){0,2}")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(r"(?i)\b(?:ht|st|token|session_token|pin|ssn|dob)=[^\s&\"']+")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

_ip_buckets: Dict[str, Deque[float]] = defaultdict(deque)
_slack_last_sent: Dict[Tuple[str, str], float] = {}
_fp_window_counts: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)


def reset_rate_limiters() -> None:
    """Clear in-memory rate-limit and throttle state (for deterministic tests)."""
    _ip_buckets.clear()
    _slack_last_sent.clear()
    _fp_window_counts.clear()


def is_allowed_beacon_origin(origin: Optional[str]) -> bool:
    """Validate browser Origin header against production + conditional dev allowlists."""
    if not origin:
        return True
    cleaned = origin.strip().rstrip("/")
    if cleaned in _PROD_BEACON_ORIGINS:
        return True
    env = (os.getenv("ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
    if env in ("test", "development", "dev"):
        return cleaned in _DEV_BEACON_ORIGINS
    return False


def _strip_url_query(match: re.Match) -> str:
    raw = match.group(0)
    try:
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            path = parsed.path or "/"
            return f"{parsed.scheme}://{parsed.netloc}{path}"
    except Exception:
        pass
    return raw.split("?", 1)[0].split("#", 1)[0]


def redact_pii_text(value: Any, max_len: int = 240) -> str:
    """Scrub emails, SSNs, phone numbers, JWTs, URL queries, and control chars."""
    if value is None:
        return ""
    text = _CTRL_RE.sub(" ", str(value)).strip()
    if not text:
        return ""
    text = _URL_RE.sub(_strip_url_query, text)
    text = _SECRET_KV_RE.sub("[REDACTED]", text)
    text = _JWT_RE.sub("[JWT]", text)
    text = _EMAIL_RE.sub("[EMAIL]", text)
    text = _SSN_RE.sub("[SSN]", text)
    text = _PHONE_RE.sub("[PHONE]", text)
    text = redact_internal_keys(text)
    return text[:max_len].strip()


def _clean_path(value: Any, max_len: int = 160) -> str:
    raw = redact_pii_text(value, max_len=260)
    if not raw:
        return "/"
    if raw.startswith(("http://", "https://")):
        try:
            raw = urlparse(raw).path or "/"
        except Exception:
            raw = "/"
    raw = raw.split("?", 1)[0].split("#", 1)[0]
    if not raw.startswith("/"):
        raw = "/" + raw
    return raw[:max_len]


def _clean_source_file(value: Any, max_len: int = 120) -> str:
    raw = redact_pii_text(value, max_len=240)
    if not raw:
        return ""
    raw = raw.split("?", 1)[0].split("#", 1)[0]
    if raw.startswith(("http://", "https://")):
        try:
            parsed = urlparse(raw)
            raw = parsed.path or parsed.netloc
        except Exception:
            pass
    parts = [p for p in raw.split("/") if p]
    if len(parts) > 2:
        raw = "/".join(parts[-2:])
    return raw[:max_len]


def _safe_int(value: Any, maximum: int = 1_000_000) -> int:
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(maximum, n))


def classify_ua_family(user_agent: Optional[str]) -> str:
    """Map User-Agent into a coarse non-identifying browser family."""
    ua = (user_agent or "").lower()
    if not ua:
        return "Unknown"
    if "edg/" in ua or "edge/" in ua:
        return "Edge"
    if "firefox/" in ua or "fxios/" in ua:
        return "Firefox"
    if ("iphone" in ua or "ipad" in ua or "ipod" in ua) and "safari" in ua and "crios" not in ua:
        return "iOS Safari"
    if "android" in ua and "chrome" in ua:
        return "Android Chrome"
    if "chrome/" in ua or "crios/" in ua:
        return "Desktop Chrome"
    if "safari/" in ua:
        return "Desktop Safari"
    return "Other"


def check_ip_rate_limit(client_ip: str, now: Optional[float] = None) -> bool:
    """Return True if under limit, False if rate limit exceeded."""
    ts = now if now is not None else time.monotonic()
    salt = os.getenv("SECRET_KEY", "shamrock-beacon-salt")
    ip_hash = hashlib.sha256(f"{salt}|{client_ip or 'unknown'}".encode("utf-8")).hexdigest()[:16]
    bucket = _ip_buckets[ip_hash]
    cutoff = ts - RATE_WINDOW_SECONDS
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= MAX_EVENTS_PER_IP_PER_MINUTE:
        return False
    bucket.append(ts)
    return True


def sanitize_client_error(
    payload: Dict[str, Any],
    *,
    user_agent: str = "",
    origin: str = "",
) -> Dict[str, Any]:
    """Produce a strictly sanitized, zero-PII error document for ``error_log``."""
    raw_surface = str(payload.get("surface") or "unknown").strip().lower()
    surface = raw_surface if raw_surface in ALLOWED_SURFACES else "unknown"

    raw_type = str(payload.get("error_type") or "onerror").strip().lower()
    error_type = raw_type if raw_type in ALLOWED_ERROR_TYPES else "custom"

    message = redact_pii_text(payload.get("message") or payload.get("msg") or "Unknown client error", max_len=240)
    if not message:
        message = "Unknown client error"

    source_file = _clean_source_file(payload.get("source_file") or payload.get("source") or "")
    lineno = _safe_int(payload.get("lineno"))
    colno = _safe_int(payload.get("colno"))
    path = _clean_path(payload.get("path") or "/")
    stage = redact_pii_text(payload.get("stage") or "", max_len=48)
    release = redact_pii_text(payload.get("release") or "", max_len=48)
    ua_family = classify_ua_family(user_agent)

    origin_host = ""
    if origin:
        try:
            origin_host = (urlparse(origin).netloc or "")[:80]
        except Exception:
            origin_host = ""

    fp_input = f"{surface}|{error_type}|{source_file}|{lineno}|{message[:100]}"
    fingerprint = hashlib.sha256(fp_input.encode("utf-8")).hexdigest()[:16]

    now = datetime.now(timezone.utc)
    return {
        "timestamp": now,
        "source": f"client.{surface}",
        "level": "ERROR" if error_type in _CRITICAL_ERROR_TYPES else "WARNING",
        "message": message,
        "traceback": None,
        "county": None,
        "context": {
            "event_type": "client_error",
            "surface": surface,
            "error_type": error_type,
            "source_file": source_file,
            "lineno": lineno,
            "colno": colno,
            "path": path,
            "stage": stage,
            "release": release,
            "ua_family": ua_family,
            "origin_host": origin_host,
            "fingerprint": fingerprint,
        },
        "fingerprint": fingerprint,
    }


def _should_alert_slack(record: Dict[str, Any], now: Optional[float] = None) -> bool:
    ts = now if now is not None else time.monotonic()
    ctx = record.get("context") or {}
    surface = str(ctx.get("surface") or "unknown")
    fp = str(record.get("fingerprint") or "")
    error_type = str(ctx.get("error_type") or "")
    key = (surface, fp)

    win = _fp_window_counts[key]
    cutoff = ts - 300.0  # 5-minute burst window
    while win and win[0] < cutoff:
        win.popleft()
    win.append(ts)

    trigger = error_type in _CRITICAL_ERROR_TYPES or len(win) >= 3
    if not trigger:
        return False

    last_sent = _slack_last_sent.get(key)
    if last_sent is not None and (ts - last_sent) < SLACK_THROTTLE_SECONDS:
        return False
    _slack_last_sent[key] = ts
    return True


async def _send_slack_alert(record: Dict[str, Any]) -> None:
    webhook = (
        os.getenv("SLACK_WEBHOOK_ERRORS")
        or os.getenv("SLACK_WEBHOOK_ALERTS")
        or os.getenv("SLACK_WEBHOOK_URL")
        or ""
    ).strip()
    if not webhook:
        return

    ctx = record.get("context") or {}
    surface = ctx.get("surface", "unknown")
    error_type = ctx.get("error_type", "onerror")
    path = ctx.get("path", "/")
    ua_family = ctx.get("ua_family", "Unknown")
    fp = record.get("fingerprint", "")
    msg = redact_pii_text(record.get("message", ""), max_len=160)

    payload = {
        "text": (
            f"🚨 *Client Error* (`{surface}` · `{error_type}`)\n"
            f"• Path: `{path}` | Browser: `{ua_family}` | FP: `{fp}`\n"
            f"• Message: `{msg}`"
        )
    }
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            await client.post(webhook, json=redact_internal_keys(payload))
    except Exception as exc:
        logger.debug("[client_error_monitor] Slack alert failed (non-fatal): %s", exc)


async def record_client_error(
    db_collection,
    payload: Dict[str, Any],
    *,
    user_agent: str = "",
    origin: str = "",
) -> Dict[str, Any]:
    """Sanitize, persist into ``error_log``, and dispatch throttled Slack alerts."""
    record = sanitize_client_error(payload, user_agent=user_agent, origin=origin)
    fingerprint = record.pop("fingerprint")
    try:
        await db_collection.insert_one(record)
    except Exception as exc:
        logger.warning("[client_error_monitor] DB insert failed: %s", exc)

    record["fingerprint"] = fingerprint
    if _should_alert_slack(record):
        await _send_slack_alert(record)
    return record


class ClientErrorBeaconCORSMiddleware:
    """Scoped ASGI middleware for ``/api/portal/client-error`` only.

    Runs outside ``CORSMiddleware`` so Netlify/Wix embed origins can send
    non-credentialed error beacons without opening ``allow_credentials=True``
    on staff CRM endpoints.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or scope.get("path") != "/api/portal/client-error":
            await self.app(scope, receive, send)
            return

        from starlette.responses import JSONResponse as _JSONResponse, Response as _Response

        origin = ""
        for k, v in scope.get("headers") or ():
            if k.lower() == b"origin":
                origin = v.decode("latin-1").strip().rstrip("/")
                break

        if scope.get("method") == "OPTIONS":
            if origin and not is_allowed_beacon_origin(origin):
                resp = _JSONResponse({"ok": False, "error": "origin_not_allowed"}, status_code=403)
                await resp(scope, receive, send)
                return
            headers = {"Cache-Control": "no-store"}
            if origin:
                headers.update({
                    "Access-Control-Allow-Origin": origin,
                    "Vary": "Origin",
                    "Access-Control-Allow-Methods": "POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type",
                })
            resp = _Response(status_code=204, headers=headers)
            await resp(scope, receive, send)
            return

        async def _send_without_credentials(message) -> None:
            if message.get("type") == "http.response.start":
                filtered = [
                    (k, v)
                    for k, v in (message.get("headers") or [])
                    if k.lower() != b"access-control-allow-credentials"
                ]
                message = {**message, "headers": filtered}
            await send(message)

        await self.app(scope, receive, _send_without_credentials)

