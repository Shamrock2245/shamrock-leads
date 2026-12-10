"""
OSINT Intelligence Service v2 — ShamrockLeads
==============================================
Multi-engine orchestration: Maigret · Sherlock · Blackbird · SpiderFoot
Admin-only. Audit + Mongo storage + HTTP client to osint-worker.

Security Rules:
  - All scan invocations are audited via AuditService.
  - PII must NOT appear in application logs.
  - Results stored in `osint_scans` collection.
  - OSINT risk delta is advisory only (never auto-applied to bond risk).
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bson import ObjectId

from dashboard.extensions import get_db
from dashboard.services.osint_sightings import filter_sightings, prepare_sightings
from dashboard.models.osint import (
    FindingRelevanceUpdate,
    OSINTScanRequest,
)
from dashboard.services.audit_service import AuditService
from core.booking_identity import redacting_csv_writer

log = logging.getLogger("shamrock.osint")

def _stamp_scan_sightings(worker_result: Dict[str, Any], *, subject_type: str, subject_id: str) -> List[Dict[str, Any]]:
    return prepare_sightings(
        worker_result.get("sightings") or [],
        worker_result.get("geo_points") or [],
        subject_type=subject_type,
        subject_id=subject_id,
    )

# Skip-batch walks these statuses in order. A single unsorted find().limit()
# returns whichever bonds Mongo happens to see first, so forfeited phones were
# dropped once the active book was larger than the cap.
_SKIP_STATUS_PRIORITY = (
    "forfeited",
    "alert",
    "monitoring",
    "active",
    "reinstated",
    "surrendered",
)
_SKIP_CLOSED_STATUSES = ("exonerated", "closed")


def _digits_only(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _status_variants(value: str) -> List[str]:
    raw = str(value or "").strip()
    low = raw.lower()
    return list(dict.fromkeys([low, low.capitalize(), low.upper(), raw]))


_SKIP_PHONE_PAGE = 25


def _text_has_term(value: Any, term: str) -> bool:
    needle = (term or "").strip().lower()
    return bool(needle) and needle in str(value or "").lower()


def _phone_has_term(phone: str, term: str) -> bool:
    digits = _digits_only(term)
    if len(digits) < 7:
        return False
    return digits in _digits_only(phone)

OSINT_WORKER_URL = os.getenv("OSINT_WORKER_URL", "http://osint-worker:5065").rstrip("/")
OSINT_WORKER_KEY = os.getenv("OSINT_WORKER_KEY", "").strip()
OSINT_WORKER_TIMEOUT = float(os.getenv("OSINT_WORKER_TIMEOUT", "600"))
_DEFAULT_TRAPE_SERVER = (
    os.getenv("TRAPE_SERVER_URL", "").strip()
    or os.getenv("DASHBOARD_PUBLIC_URL", "").strip()
    or "https://leads.shamrockbailbonds.biz"
).rstrip("/")

# Dead legacy Wix lure paths that returned 404 → live 200 OK Shamrock destinations.
_LEGACY_LURE_PATH_MAP: Dict[str, str] = {
    "/court-notice": "https://www.shamrockbailbonds.biz/portal-defendant",
    "/client-portal": "https://paperwork.shamrockbailbonds.biz/",
    "/verify-checkin": "https://www.shamrockbailbonds.biz/portal-landing",
}
_DEFAULT_TRAPE_LURE_URL = "https://www.shamrockbailbonds.biz/portal-defendant"


_ALLOWED_LURE_HOSTS = frozenset({
    "www.shamrockbailbonds.biz",
    "shamrockbailbonds.biz",
    "paperwork.shamrockbailbonds.biz",
    "leads.shamrockbailbonds.biz",
    "sign.shamrockbailbonds.biz",
})


def normalize_trape_lure_url(raw_url: Optional[str]) -> str:
    """Resolve a Trape lure URL to an allowlisted Shamrock HTTPS page.

    Dead legacy Wix paths are remapped to live 200 pages. Any other host,
    scheme, or credentialed URL falls back to the default Shamrock page so
    ``/track/{session_id}`` cannot be used as an open redirect.
    """
    url = str(raw_url or "").strip()
    if not url or not url.lower().startswith("https://") or "\\" in url:
        return _DEFAULT_TRAPE_LURE_URL
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").rstrip("/").lower()
    if parsed.username or parsed.password or host not in _ALLOWED_LURE_HOSTS:
        return _DEFAULT_TRAPE_LURE_URL
    if host in ("shamrockbailbonds.biz", "www.shamrockbailbonds.biz") and path in _LEGACY_LURE_PATH_MAP:
        return _LEGACY_LURE_PATH_MAP[path]
    return url

_ENGINE_KEYS = (
    "maigret",
    "whatsmyname",
    "tookie",
    "sherlock",
    "blackbird",
    "spiderfoot",
    "ignorant",
    "holehe",
    "hibf",
    "toutatis",
    "instaloader",
    "exiftool",
    "phone_intel",
    "ghunt",
    "h8mail",
)


def _redact(value: Optional[str]) -> str:
    if not value:
        return "[empty]"
    h = hashlib.sha256(value.encode()).hexdigest()[:8]
    return f"[redacted:{h}]"


def _worker_headers() -> Dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if OSINT_WORKER_KEY:
        h["X-Worker-Key"] = OSINT_WORKER_KEY
    return h


class OSINTService:
    """Orchestrates multi-engine OSINT scans via worker + manages report storage."""

    def __init__(self):
        self._db = None

    def _get_db(self):
        if self._db is None:
            self._db = get_db()
        return self._db

    @property
    def _scans_col(self):
        return self._get_db()["osint_scans"]

    @property
    def _trape_col(self):
        return self._get_db()["osint_trape_sessions"]

    # ── Tool Probe ────────────────────────────────────────────────────────────

    @staticmethod
    def _trape_status() -> Dict[str, Any]:
        """Native dashboard /track/{session} lure is the production Trape path."""
        trape_dir = os.getenv("TRAPE_DIR", "/opt/trape")
        trape_path = os.path.join(trape_dir, "trape.py")
        server = (
            os.getenv("TRAPE_SERVER_URL", "").strip()
            or os.getenv("DASHBOARD_PUBLIC_URL", "").strip()
            or _DEFAULT_TRAPE_SERVER
        ).rstrip("/")
        return {
            "available": True,
            "mode": "native_dashboard_lure",
            "server_url": server,
            "binary_installed": os.path.isfile(trape_path),
        }

    @staticmethod
    def _disconnected_probe(
        *,
        trape: Dict[str, Any],
        error: str,
        worker_reachable: bool,
        worker_auth_ok: bool,
        http_status: Optional[int] = None,
    ) -> Dict[str, Any]:
        data: Dict[str, Any] = {k: {"available": False} for k in _ENGINE_KEYS}
        data.update({
            "trape": trape,
            "ready_for_scans": False,
            "worker_reachable": worker_reachable,
            "worker_auth_ok": worker_auth_ok,
            "worker_key_configured": bool(OSINT_WORKER_KEY),
            "worker_url": OSINT_WORKER_URL,
            "error": error,
        })
        if http_status is not None:
            data["worker_http_status"] = http_status
        return data

    @staticmethod
    def probe_tools() -> Dict[str, Any]:
        """Synchronous tool availability probe via worker.

        Distinguishes worker-down vs auth-fail vs engines-missing so the UI
        never reports 'not installed' when the worker is merely unauthenticated.
        """
        trape = OSINTService._trape_status()
        health_ok = False
        try:
            with httpx.Client(timeout=8.0) as client:
                health = client.get(f"{OSINT_WORKER_URL}/health")
                health_ok = health.status_code == 200
                if not health_ok:
                    return OSINTService._disconnected_probe(
                        trape=trape,
                        error=f"worker /health HTTP {health.status_code}",
                        worker_reachable=False,
                        worker_auth_ok=False,
                        http_status=health.status_code,
                    )
                r = client.get(f"{OSINT_WORKER_URL}/status", headers=_worker_headers())
                if r.status_code == 200:
                    data = r.json()
                    data["trape"] = trape
                    data["worker_url"] = OSINT_WORKER_URL
                    data["worker_reachable"] = True
                    data["worker_auth_ok"] = True
                    data["worker_key_configured"] = bool(OSINT_WORKER_KEY)
                    data["worker_http_status"] = 200
                    data["ready_for_scans"] = bool(data.get("ready_for_scans"))
                    return data
                if r.status_code == 503:
                    err = "OSINT_WORKER_KEY not configured on worker"
                elif r.status_code == 401:
                    err = "OSINT_WORKER_KEY mismatch (dashboard vs worker)"
                else:
                    err = f"worker /status HTTP {r.status_code}"
                return OSINTService._disconnected_probe(
                    trape=trape,
                    error=err,
                    worker_reachable=True,
                    worker_auth_ok=False,
                    http_status=r.status_code,
                )
        except Exception as exc:
            log.warning("OSINT worker probe failed: %s", exc)
            return OSINTService._disconnected_probe(
                trape=trape,
                error=str(exc)[:300],
                worker_reachable=health_ok,
                worker_auth_ok=False,
            )

    async def save_ghunt_login(self, companion_b64: str, actor: str = "admin") -> Dict[str, Any]:
        """Forward Companion Method 2 blob to the worker. Never log the blob."""
        blob = (companion_b64 or "").strip()
        if not blob:
            return {"success": False, "error": "Paste the GHunt Companion Method 2 blob first"}
        try:
            async with httpx.AsyncClient(timeout=90.0) as client:
                r = await client.post(
                    f"{OSINT_WORKER_URL}/v1/ghunt/login",
                    headers=_worker_headers(),
                    json={"companion_b64": blob},
                )
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code >= 400:
                detail = data.get("detail") if isinstance(data, dict) else None
                return {
                    "success": False,
                    "error": str(detail or f"worker HTTP {r.status_code}")[:300],
                }
            await AuditService.log_event(
                entity_type="osint",
                entity_id="ghunt",
                action="ghunt_login",
                details={"ok": True, "account_email": data.get("account_email")},
                actor=actor,
                actor_type="admin",
                event_context="osint_intelligence",
            )
            return {"success": True, **{k: v for k, v in data.items() if k != "companion_b64"}}
        except Exception as exc:
            log.warning("GHunt login proxy failed: %s", type(exc).__name__)
            return {"success": False, "error": "Could not reach OSINT worker to save GHunt session"}

    async def get_queue_info(self) -> Dict[str, Any]:
        """Get current queue depth (running/queued scans)."""
        col = self._scans_col
        running = await col.count_documents({"status": {"$in": ["running", "queued"]}})
        total = await col.count_documents({})
        return {"running": running, "total_scans": total}

    async def lookup_subjects(self, q: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Search active_bonds, defendants, and indemnitors for 1-click OSINT autofill."""
        import re as _re

        term = (q or "").strip()
        if len(term) < 2:
            return []
        regex = {"$regex": _re.escape(term), "$options": "i"}
        db = self._get_db()
        out: List[Dict[str, Any]] = []
        bond_rows: List[Dict[str, Any]] = []
        seen: set[Tuple[str, str]] = set()

        def _extract_handles(doc: Dict[str, Any]) -> List[str]:
            raw = doc.get("social_handles") or doc.get("usernames") or []
            if isinstance(raw, str):
                raw = [s.strip() for s in raw.split(",") if s.strip()]
            return [str(x).strip() for x in raw if str(x).strip()][:5]

        # 1. Active bonds (highest priority for skip-trace recovery: alert/forfeited/monitoring first)
        try:
            bonds_col = db["active_bonds"]
            cursor = bonds_col.find(
                {
                    "$or": [
                        {"defendant_name": regex},
                        {"full_name": regex},
                        {"booking_number": regex},
                        {"poa_number": regex},
                        {"case_number": regex},
                        {"defendant_phone": regex},
                        {"phone": regex},
                        {"indemnitor_phone": regex},
                        {"indemnitor_name": regex},
                    ]
                },
                {
                    "defendant_name": 1, "full_name": 1, "defendant_id": 1,
                    "booking_number": 1, "poa_number": 1, "case_number": 1,
                    "county": 1, "status": 1, "bond_amount": 1,
                    "defendant_phone": 1, "phone": 1, "indemnitor_phone": 1,
                    "indemnitor_name": 1, "indemnitor_id": 1, "indemnitor_email": 1,
                    "defendant_email": 1, "email": 1,
                    "license_plate": 1, "vehicle_plate": 1, "social_handles": 1, "usernames": 1,
                },
            ).limit(max(int(limit) * 8, 40))
            async for doc in cursor:
                name = str(doc.get("defendant_name") or doc.get("full_name") or "").strip()
                sid = str(doc.get("defendant_id") or doc.get("_id") or "")
                def_phone = str(doc.get("defendant_phone") or doc.get("phone") or "").strip()
                ind_phone = str(doc.get("indemnitor_phone") or "").strip()
                ind_name = str(doc.get("indemnitor_name") or "").strip()
                ind_id = str(doc.get("indemnitor_id") or "").strip()
                shared = {
                    "source": "active_bond",
                    "status": str(doc.get("status") or "active"),
                    "county": str(doc.get("county") or ""),
                    "bond_amount": doc.get("bond_amount") or 0,
                    "case_number": str(doc.get("case_number") or doc.get("poa_number") or doc.get("booking_number") or ""),
                }
                hit_defendant = (
                    _text_has_term(name, term)
                    or _text_has_term(doc.get("full_name"), term)
                    or _phone_has_term(def_phone, term)
                    or any(
                        _text_has_term(doc.get(field), term)
                        for field in ("booking_number", "poa_number", "case_number")
                    )
                )
                hit_indemnitor = _text_has_term(ind_name, term) or _phone_has_term(ind_phone, term)
                # A case-number hit belongs to the bond. Each party still keeps
                # their own phone. An indemnitor-only hit must not reuse the
                # defendant's id, email, handles, or plate.
                if hit_defendant or not hit_indemnitor:
                    key = ("defendant", name.lower() or sid)
                    if name and key not in seen:
                        seen.add(key)
                        bond_rows.append({
                            **shared,
                            "subject_type": "defendant",
                            "subject_id": sid,
                            "full_name": name,
                            "phone": def_phone or None,
                            "email": str(doc.get("defendant_email") or doc.get("email") or "").strip() or None,
                            "usernames": _extract_handles(doc),
                            "license_plate": str(doc.get("license_plate") or doc.get("vehicle_plate") or "").strip() or None,
                            "role": "defendant",
                        })
                if hit_indemnitor:
                    ind_key = ("indemnitor", (ind_name or ind_id or ind_phone).lower())
                    if ind_key not in seen and (ind_name or ind_phone):
                        seen.add(ind_key)
                        bond_rows.append({
                            **shared,
                            "subject_type": "indemnitor",
                            "subject_id": ind_id,
                            "full_name": ind_name or "Indemnitor",
                            "phone": ind_phone or None,
                            "email": str(doc.get("indemnitor_email") or "").strip() or None,
                            "usernames": [],
                            "license_plate": None,
                            "role": "indemnitor",
                        })
        except Exception:
            pass

        bond_priority = {"forfeited": 0, "alert": 1, "monitoring": 2, "active": 3}
        bond_rows.sort(key=lambda r: bond_priority.get(str(r.get("status") or "").lower(), 9))
        out.extend(bond_rows[:limit])

        # 2. Defendants
        if len(out) < limit:
            try:
                def_col = db["defendants"]
                cursor = def_col.find(
                    {
                        "$or": [
                            {"full_name": regex},
                            {"booking_number": regex},
                            {"phone": regex},
                            {"email": regex},
                        ]
                    },
                    {
                        "full_name": 1, "defendant_id": 1, "booking_number": 1,
                        "county": 1, "counties": 1, "phone": 1, "email": 1,
                        "social_handles": 1, "usernames": 1, "license_plate": 1,
                    },
                ).limit(limit - len(out))
                async for doc in cursor:
                    name = str(doc.get("full_name") or "").strip()
                    sid = str(doc.get("defendant_id") or doc.get("_id") or "")
                    key = ("defendant", name.lower() or sid)
                    if not name or key in seen:
                        continue
                    seen.add(key)
                    counties = doc.get("counties") or []
                    county = str(doc.get("county") or (counties[0] if counties else ""))
                    out.append({
                        "source": "defendant",
                        "subject_type": "defendant",
                        "subject_id": sid,
                        "full_name": name,
                        "phone": str(doc.get("phone") or "").strip() or None,
                        "email": str(doc.get("email") or "").strip() or None,
                        "usernames": _extract_handles(doc),
                        "license_plate": str(doc.get("license_plate") or "").strip() or None,
                        "status": "defendant",
                        "county": county,
                        "bond_amount": 0,
                        "case_number": str(doc.get("booking_number") or ""),
                    })
            except Exception:
                pass

        # 3. Indemnitors
        if len(out) < limit:
            try:
                ind_col = db["indemnitors"]
                cursor = ind_col.find(
                    {
                        "$or": [
                            {"full_name": regex},
                            {"name": regex},
                            {"phone": regex},
                            {"email": regex},
                        ]
                    },
                    {
                        "full_name": 1, "name": 1, "indemnitor_id": 1,
                        "phone": 1, "email": 1, "county": 1,
                        "social_handles": 1, "usernames": 1,
                    },
                ).limit(limit - len(out))
                async for doc in cursor:
                    name = str(doc.get("full_name") or doc.get("name") or "").strip()
                    sid = str(doc.get("indemnitor_id") or doc.get("_id") or "")
                    key = ("indemnitor", name.lower() or sid)
                    if not name or key in seen:
                        continue
                    seen.add(key)
                    out.append({
                        "source": "indemnitor",
                        "subject_type": "indemnitor",
                        "subject_id": sid,
                        "full_name": name,
                        "phone": str(doc.get("phone") or "").strip() or None,
                        "email": str(doc.get("email") or "").strip() or None,
                        "usernames": _extract_handles(doc),
                        "license_plate": None,
                        "status": "indemnitor",
                        "county": str(doc.get("county") or ""),
                        "bond_amount": 0,
                        "case_number": "",
                    })
            except Exception:
                pass

        # Prioritize forfeited/alert/monitoring active bonds at top of results
        priority = {"forfeited": 0, "alert": 1, "monitoring": 2, "active": 3, "defendant": 4, "indemnitor": 5}
        out.sort(key=lambda r: priority.get(str(r.get("status") or "").lower(), 9))
        return out[:limit]

    async def get_skip_phone_batch(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Pull bond phone numbers for 1-click batch recon, forfeited/alert first.

        Defendant and indemnitor numbers are separate rows. Closed and exonerated
        bonds are left out. Each status is queried on its own so a large active
        book cannot crowd a forfeited number out of the cap.
        """
        db = self._get_db()
        bonds_col = db["active_bonds"]
        out: List[Dict[str, Any]] = []
        seen: set[str] = set()
        projection = {
            "defendant_name": 1, "full_name": 1, "defendant_id": 1,
            "defendant_phone": 1, "phone": 1, "indemnitor_phone": 1,
            "indemnitor_name": 1, "indemnitor_id": 1, "county": 1, "status": 1,
        }
        phone_or = {
            "$or": [
                {"defendant_phone": {"$exists": True, "$nin": [None, ""]}},
                {"phone": {"$exists": True, "$nin": [None, ""]}},
                {"indemnitor_phone": {"$exists": True, "$nin": [None, ""]}},
            ]
        }

        def _push(doc: Dict[str, Any], phone: str, *, role: str, label: str) -> None:
            if len(out) >= limit:
                return
            cleaned = str(phone or "").strip()
            digits = _digits_only(cleaned)
            if len(digits) < 10 or digits in seen:
                return
            seen.add(digits)
            display = label or ("Indemnitor" if role == "indemnitor" else "Defendant")
            if role == "indemnitor":
                display = f"{display} (indemnitor)"
            if role == "indemnitor":
                subject_id = str(doc.get("indemnitor_id") or "").strip()
                subject_type = "indemnitor"
            else:
                subject_id = str(doc.get("defendant_id") or doc.get("_id") or "")
                subject_type = "defendant"
            out.append({
                "phone": cleaned,
                "label": display,
                "role": role,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "county": str(doc.get("county") or ""),
                "status": str(doc.get("status") or "active"),
            })

        async def _consume(query: Dict[str, Any]) -> None:
            """Page a status until the batch is full or that status is exhausted.

            The cap counts unique usable numbers, not bond documents. Duplicate
            or too-short numbers must not hide an older distinct number in the
            same status.
            """
            skip_n = 0
            while len(out) < limit:
                cursor = (
                    bonds_col.find(query, projection)
                    .sort("updated_at", -1)
                    .skip(skip_n)
                    .limit(_SKIP_PHONE_PAGE)
                )
                page: List[Dict[str, Any]] = []
                async for doc in cursor:
                    page.append(doc)
                if not page:
                    return
                for doc in page:
                    if len(out) >= limit:
                        return
                    name = str(doc.get("defendant_name") or doc.get("full_name") or "Defendant").strip()
                    _push(
                        doc,
                        str(doc.get("defendant_phone") or doc.get("phone") or ""),
                        role="defendant",
                        label=name,
                    )
                    ind_name = str(doc.get("indemnitor_name") or "").strip()
                    _push(
                        doc,
                        str(doc.get("indemnitor_phone") or ""),
                        role="indemnitor",
                        label=ind_name or "Indemnitor",
                    )
                skip_n += len(page)
                if len(page) < _SKIP_PHONE_PAGE:
                    return

        for status in _SKIP_STATUS_PRIORITY:
            await _consume({"status": {"$in": _status_variants(status)}, **phone_or})
            if len(out) >= limit:
                break

        if len(out) < limit:
            known: List[str] = []
            for status in _SKIP_STATUS_PRIORITY + _SKIP_CLOSED_STATUSES:
                known.extend(_status_variants(status))
            await _consume({"status": {"$nin": known}, **phone_or})

        return out[:limit]

    async def run_phone_batch(self, payload: Dict[str, Any], actor: str = "admin") -> Dict[str, Any]:
        """Forward passive single/batch phone recon to osint-worker and audit without PII."""
        timeout_s = min(OSINT_WORKER_TIMEOUT, 240.0)
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            r = await client.post(
                f"{OSINT_WORKER_URL}/v2/phone/batch",
                headers=_worker_headers(),
                json=payload,
            )
            if r.status_code >= 400:
                # Worker bodies can echo the number that failed validation.
                log.warning("Phone recon worker HTTP %s", r.status_code)
                raise RuntimeError(f"Phone recon worker failed HTTP {r.status_code}")
            data = r.json()

        summary = data.get("summary") or {}
        await AuditService.log_event(
            entity_type="osint_phone_recon",
            entity_id="batch" if len(payload.get("items") or []) > 1 else "single",
            action="osint_phone_recon_completed",
            details={
                "count": int(summary.get("total") or 0),
                "high_burner_risk": int(summary.get("high_burner_risk") or 0),
                "silent_social_hits": int(summary.get("silent_social_hits") or 0),
                "run_ignorant": bool(payload.get("run_ignorant")),
                "run_spiderfoot": bool(payload.get("run_spiderfoot")),
            },
            actor=actor,
            actor_type="admin",
            event_context="osint_intelligence",
        )
        return data

    # ── Scan Orchestration ────────────────────────────────────────────────────

    async def run_scan(self, req: OSINTScanRequest, actor: str = "admin") -> str:
        """Insert scan doc, dispatch background worker, return scan_id."""
        col = self._scans_col
        now = datetime.now(timezone.utc)
        subject_id = req.subject_id or f"adhoc_{int(now.timestamp())}"
        
        usernames = list(req.usernames or [])
        if req.email and "@" in req.email:
            handle = req.email.split("@")[0].strip()
            if handle and handle not in usernames:
                usernames.append(handle)

        engines_list = [e.value for e in req.engines]

        # second_opinion: force username engines + optional phone/IG enrichment
        if req.second_opinion:
            for eng in ("maigret", "tookie", "sherlock", "blackbird"):
                if eng not in engines_list:
                    engines_list.append(eng)
            if req.phone and str(req.phone).strip() and "ignorant" not in engines_list:
                engines_list.append("ignorant")
            if req.email and "@" in str(req.email) and "holehe" not in engines_list:
                engines_list.append("holehe")
            if req.email and "@" in str(req.email) and "h8mail" not in engines_list:
                engines_list.append("h8mail")
            if req.license_plate and str(req.license_plate).strip() and "hibf" not in engines_list:
                engines_list.append("hibf")
            if usernames and "toutatis" not in engines_list:
                engines_list.append("toutatis")
            if req.usernames and "whatsmyname" not in engines_list:
                engines_list.append("whatsmyname")

        # Phone present → ensure Ignorant + Phone Intel Suite are in the plan
        if req.phone and str(req.phone).strip():
            if "ignorant" not in engines_list:
                engines_list.append("ignorant")
            if "phone_intel" not in engines_list:
                engines_list.append("phone_intel")

        # Email present → Holehe + h8mail. GHunt is opt-in until worker login exists
        # (UI auto-selects GHunt when creds_configured).
        if req.email and "@" in str(req.email):
            if "holehe" not in engines_list:
                engines_list.append("holehe")
            if "h8mail" not in engines_list:
                engines_list.append("h8mail")

        if req.usernames and "whatsmyname" not in engines_list:
            engines_list.append("whatsmyname")

        if req.license_plate and str(req.license_plate).strip() and "hibf" not in engines_list:
            engines_list.append("hibf")

        if (
            (req.image_url and str(req.image_url).strip())
            or (req.image_b64 and str(req.image_b64).strip())
        ) and "exiftool" not in engines_list:
            engines_list.append("exiftool")

        safe_image_filename = None
        if req.image_filename:
            safe_image_filename = os.path.basename(str(req.image_filename).replace("\\", "/")).strip()[:120] or None
        approx_image_bytes = None
        if req.image_b64:
            raw_b64 = str(req.image_b64).strip()
            if raw_b64.startswith("data:") and "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1].strip()
            approx_image_bytes = int(len(raw_b64) * 3 / 4)

        # Build progress dict
        progress = {}
        for engine in engines_list:
            progress[engine] = {
                "status": "pending",
                "started_at": None,
                "completed_at": None,
                "accounts_found": 0,
                "entities_found": 0,
                "error": None,
                "warning": None,
            }

        doc = {
            "subject_type": req.subject_type.value,
            "subject_id": subject_id,
            "full_name": req.full_name,
            "scan_requested_by": actor,
            "engines_requested": engines_list,
            "scan_params": {
                "usernames": usernames,
                "email": req.email,
                "phone": req.phone,
                "license_plate": req.license_plate,
                "image_url": req.image_url,
                "image_uploaded": bool(req.image_b64),
                "image_filename": safe_image_filename,
                "image_size_bytes": approx_image_bytes,
                "full_name": req.full_name,
                "dob": req.dob,
                "deep_scan": req.deep_scan,
                "second_opinion": req.second_opinion,
                "top_sites": req.top_sites,
                "derive_usernames": req.derive_usernames,
                "cli_options": (
                    req.cli_options.model_dump(exclude_none=True)
                    if getattr(req, "cli_options", None) is not None
                    else None
                ),
            },
            "status": "running",
            "progress": progress,
            "accounts": [],
            "entities": [],
            "total_accounts": 0,
            "total_entities": 0,
            "platforms_found": [],
            "risk_signals": [],
            "osint_risk_score": 0,
            "risk_is_advisory": True,
            "ai_summary": None,
            "raw_outputs": {},
            "tool_results": {},
            "warnings": [],
            "error": None,
            "notes": req.notes,
            "created_at": now,
            "started_at": now,
            "completed_at": None,
        }

        result = await col.insert_one(doc)
        scan_id = str(result.inserted_id)

        await AuditService.log_event(
            entity_type=req.subject_type.value,
            entity_id=req.subject_id,
            action="osint_scan_initiated",
            details={
                "scan_id": scan_id,
                "engines": engines_list,
                "deep_scan": req.deep_scan,
                "has_uploaded_image": bool(req.image_b64),
            },
            actor=actor,
            actor_type="admin",
            event_context="osint_intelligence",
        )

        # Dispatch background execution
        asyncio.create_task(self._execute_scan(scan_id, req, actor, engines_list))
        return scan_id

    async def _execute_scan(
        self, scan_id: str, req: OSINTScanRequest, actor: str, engines_list: List[str]
    ) -> None:
        """Background task: call worker and update Mongo with results."""
        col = self._scans_col
        error_msg: Optional[str] = None
        worker_result: Dict[str, Any] = {}

        try:
            usernames = list(req.usernames or [])
            if req.email and "@" in req.email:
                handle = req.email.split("@")[0].strip()
                if handle and handle not in usernames:
                    usernames.append(handle)

            payload = {
                "usernames": usernames,
                "full_name": req.full_name,
                "email": req.email,
                "phone": req.phone,
                "license_plate": req.license_plate,
                "image_url": getattr(req, "image_url", None),
                "image_b64": getattr(req, "image_b64", None),
                "image_filename": getattr(req, "image_filename", None),
                "deep_scan": req.deep_scan,
                "engines": engines_list,
                "second_opinion": req.second_opinion,
                "top_sites": getattr(req, "top_sites", None),
                "derive_usernames": getattr(req, "derive_usernames", True),
                "cli_options": (
                    req.cli_options.model_dump(exclude_none=True)
                    if getattr(req, "cli_options", None) is not None
                    else None
                ),
            }
            async with httpx.AsyncClient(timeout=OSINT_WORKER_TIMEOUT) as client:
                r = await client.post(
                    f"{OSINT_WORKER_URL}/v2/scan",
                    headers=_worker_headers(),
                    json=payload,
                )
                if r.status_code >= 400:
                    detail = r.text[:400]
                    try:
                        detail = r.json().get("detail", detail)
                    except Exception:
                        pass
                    raise RuntimeError(f"Worker scan failed HTTP {r.status_code}: {detail}")
                worker_result = r.json()
        except Exception as exc:
            log.error("OSINT worker scan %s failed: %s", scan_id, exc)
            error_msg = str(exc)
            worker_result = {
                "status": "failed",
                "accounts": [],
                "entities": [],
                "total_accounts": 0,
                "total_entities": 0,
                "platforms_found": [],
                "risk_signals": [{
                    "signal_type": "osint_scan_failed",
                    "severity": "high",
                    "detail": error_msg,
                    "source": "osint_service",
                }],
                "osint_risk_score": 0,
                "progress": {},
                "raw_outputs": {},
                "tool_results": {},
                "warnings": [],
                "error": error_msg,
            }

        status = worker_result.get("status") or ("failed" if error_msg else "completed")
        now = datetime.now(timezone.utc)

        update = {
            "$set": {
                "status": status,
                "completed_at": now,
                "progress": worker_result.get("progress") or {},
                "accounts": worker_result.get("accounts") or [],
                "entities": worker_result.get("entities") or [],
                "site_results": worker_result.get("site_results") or [],
                "geo_points": worker_result.get("geo_points") or [],
                "sightings": _stamp_scan_sightings(
                    worker_result,
                    subject_type=req.subject_type.value,
                    subject_id=subject_id,
                ),
                "total_accounts": int(worker_result.get("total_accounts") or 0),
                "total_entities": int(worker_result.get("total_entities") or 0),
                "platforms_found": worker_result.get("platforms_found") or [],
                "risk_signals": worker_result.get("risk_signals") or [],
                "osint_risk_score": int(worker_result.get("osint_risk_score") or 0),
                "risk_is_advisory": True,
                "ai_summary": worker_result.get("ai_summary"),
                "raw_outputs": worker_result.get("raw_outputs") or {},
                "tool_results": worker_result.get("tool_results") or {},
                "warnings": worker_result.get("warnings") or [],
                "error": worker_result.get("error") or error_msg,
            }
        }
        await col.update_one({"_id": ObjectId(scan_id)}, update)

        await AuditService.log_event(
            entity_type=req.subject_type.value,
            entity_id=req.subject_id,
            action="osint_scan_complete",
            details={
                "scan_id": scan_id,
                "accounts_found": int(worker_result.get("total_accounts") or 0),
                "entities_found": int(worker_result.get("total_entities") or 0),
                "status": status,
            },
            actor=actor,
            actor_type="admin",
            event_context="osint_intelligence",
        )

        log.info(
            "OSINT scan %s %s — %s accounts, %s entities",
            scan_id, status,
            worker_result.get("total_accounts"),
            worker_result.get("total_entities"),
        )

    # ── Scan Retrieval ────────────────────────────────────────────────────────

    async def get_scan(self, scan_id: str, include_raw: bool = False) -> Optional[Dict]:
        try:
            projection = None if include_raw else {"raw_outputs": 0}
            doc = await self._scans_col.find_one(
                {"_id": ObjectId(scan_id)}, projection
            )
        except Exception:
            return None
        if not doc:
            return None
        doc["_id"] = str(doc["_id"])
        return doc

    async def list_scans(
        self,
        subject_id: Optional[str] = None,
        subject_type: Optional[str] = None,
        status: Optional[str] = None,
        engine: Optional[str] = None,
        search: Optional[str] = None,
        sort: str = "newest",
        limit: int = 25,
        skip: int = 0,
    ) -> Tuple[List[Dict], int]:
        query: Dict[str, Any] = {}
        if subject_id:
            query["subject_id"] = subject_id
        if subject_type:
            query["subject_type"] = subject_type
        if status:
            query["status"] = status
        if engine:
            query["engines_requested"] = engine
        if search:
            query["full_name"] = {"$regex": search, "$options": "i"}

        sort_key = [("created_at", -1)]
        if sort == "oldest":
            sort_key = [("created_at", 1)]
        elif sort == "accounts":
            sort_key = [("total_accounts", -1)]

        total = await self._scans_col.count_documents(query)
        cursor = self._scans_col.find(
            query, {"raw_outputs": 0}
        ).sort(sort_key).skip(skip).limit(limit)

        docs = []
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])
            docs.append(doc)
        return docs, total

    async def list_sightings(
        self,
        *,
        subject_type: str,
        subject_id: str,
        source: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        include_area_code: bool = False,
    ) -> List[Dict[str, Any]]:
        """Read stored sightings for one subject. Does not write and does not log coordinates."""
        query: Dict[str, Any] = {
            "subject_type": subject_type,
            "subject_id": subject_id,
        }
        cursor = self._scans_col.find(
            query,
            {"sightings": 1, "geo_points": 1, "subject_type": 1, "subject_id": 1, "created_at": 1},
        ).sort([("created_at", -1)]).limit(40)
        rows: List[Dict[str, Any]] = []
        async for doc in cursor:
            stamped = doc.get("sightings")
            if not stamped:
                stamped = prepare_sightings(
                    [],
                    doc.get("geo_points") or [],
                    subject_type=str(doc.get("subject_type") or subject_type),
                    subject_id=str(doc.get("subject_id") or subject_id),
                )
            if isinstance(stamped, list):
                rows.extend(stamped)
        return filter_sightings(
            rows,
            subject_type=subject_type,
            subject_id=subject_id,
            source=source,
            date_from=date_from,
            date_to=date_to,
            include_area_code=include_area_code,
        )

    async def delete_scan(self, scan_id: str, actor: str = "admin") -> bool:
        """Permanently delete a scan history record from Mongo database."""
        col = self._scans_col
        try:
            try:
                query = {"_id": ObjectId(scan_id)}
            except Exception:
                query = {"_id": scan_id}
            
            res = await col.delete_one(query)
            if res.deleted_count > 0:
                await AuditService.log_event(
                    entity_type="osint_scan",
                    entity_id=scan_id,
                    action="osint_scan_deleted",
                    details={"scan_id": scan_id},
                    actor=actor,
                    actor_type="admin",
                    event_context="osint_intelligence",
                )
                return True
            return False
        except Exception as exc:
            log.error("Failed to delete OSINT scan %s: %s", scan_id, exc)
            return False

    async def delete_all_scans(self, actor: str = "admin") -> int:
        """Permanently clear all scan history records from Mongo database."""
        col = self._scans_col
        try:
            res = await col.delete_many({})
            count = res.deleted_count
            if count > 0:
                await AuditService.log_event(
                    entity_type="osint_scan",
                    entity_id="all",
                    action="osint_scans_cleared",
                    details={"count": count},
                    actor=actor,
                    actor_type="admin",
                    event_context="osint_intelligence",
                )
            return count
        except Exception as exc:
            log.error("Failed to clear all OSINT scans: %s", exc)
            return 0

    # ── Finding Management ────────────────────────────────────────────────────


    async def update_findings_relevance(
        self, scan_id: str, body: FindingRelevanceUpdate
    ) -> bool:
        try:
            doc = await self._scans_col.find_one({"_id": ObjectId(scan_id)})
        except Exception:
            return False
        if not doc:
            return False

        accounts = doc.get("accounts") or []
        entities = doc.get("entities") or []

        for idx in (body.account_indices or []):
            if 0 <= idx < len(accounts):
                accounts[idx]["relevance"] = body.relevance.value

        for idx in (body.entity_indices or []):
            if 0 <= idx < len(entities):
                entities[idx]["relevance"] = body.relevance.value

        await self._scans_col.update_one(
            {"_id": ObjectId(scan_id)},
            {"$set": {"accounts": accounts, "entities": entities}},
        )
        return True

    def extract_importable_fields(self, scan_doc: Dict) -> Dict[str, Any]:
        """Extract structured fields importable into defendant/indemnitor form fields."""
        social_profiles: Dict[str, str] = {}
        usernames_set: set[str] = set()
        emails_set: set[str] = set()
        phones_set: set[str] = set()
        aliases_set: set[str] = set()

        for acct in scan_doc.get("accounts") or []:
            if not isinstance(acct, dict):
                continue
            plat = (acct.get("platform") or "").lower().strip()
            url = acct.get("url") or ""
            u = acct.get("username") or ""
            if plat and url:
                social_profiles[plat] = url
            if u and len(u) >= 2:
                usernames_set.add(u)

        for ent in scan_doc.get("entities") or []:
            if not isinstance(ent, dict):
                continue
            etype = (ent.get("type") or "").lower().strip()
            val = (ent.get("value") or "").strip()
            if not val:
                continue
            if etype == "email" and "@" in val:
                emails_set.add(val)
            elif etype in ("phone", "telephone", "mobile"):
                phones_set.add(val)
            elif etype in ("alias", "name", "full_name"):
                aliases_set.add(val)

        params = scan_doc.get("scan_params") or {}
        if params.get("email") and "@" in params["email"]:
            emails_set.add(params["email"])
        if params.get("phone"):
            phones_set.add(params["phone"])
        for u in params.get("usernames") or []:
            if u and len(u) >= 2:
                usernames_set.add(u)

        usernames = sorted(list(usernames_set))
        emails = sorted(list(emails_set))
        phones = sorted(list(phones_set))
        aliases = sorted(list(aliases_set))

        return {
            "scan_id": str(scan_doc.get("_id", "")),
            "subject_type": scan_doc.get("subject_type", "defendant"),
            "subject_id": scan_doc.get("subject_id"),
            "full_name": scan_doc.get("full_name") or params.get("full_name"),
            "email": emails[0] if emails else None,
            "phone": phones[0] if phones else None,
            "emails": emails,
            "phones": phones,
            "social_profiles": social_profiles,
            "usernames": usernames,
            "aliases": aliases,
            "platforms_found": scan_doc.get("platforms_found", []),
            "osint_risk_score": scan_doc.get("osint_risk_score", 0),
            "total_accounts": scan_doc.get("total_accounts", 0),
            "total_entities": scan_doc.get("total_entities", 0),
        }

    async def attach_to_subject(self, scan_id: str, actor: str = "admin") -> Optional[Dict]:
        """Write OSINT summary + hydrate discovered fields into the subject's record."""
        try:
            doc = await self._scans_col.find_one({"_id": ObjectId(scan_id)})
        except Exception:
            return None
        if not doc:
            return None

        subject_type = doc.get("subject_type", "defendant")
        subject_id = doc.get("subject_id")
        collection_name = f"{subject_type}s"
        if collection_name not in ("defendants", "indemnitors", "prospective_bonds", "arrests", "intake_queue"):
            collection_name = "defendants"

        extracted = self.extract_importable_fields(doc)

        summary = {
            "osint_scan_id": scan_id,
            "osint_date": doc.get("completed_at") or doc.get("created_at"),
            "osint_engines": doc.get("engines_requested", []),
            "osint_accounts_found": doc.get("total_accounts", 0),
            "osint_entities_found": doc.get("total_entities", 0),
            "osint_risk_score": doc.get("osint_risk_score", 0),
            "osint_risk_advisory": True,
            "osint_platforms": doc.get("platforms_found", []),
            "osint_summary": doc.get("ai_summary") or f"{doc.get('total_accounts', 0)} accounts found across {len(doc.get('platforms_found', []))} platforms",
            "social_profiles": extracted.get("social_profiles", {}),
            "usernames": extracted.get("usernames", []),
        }

        db = self._get_db()
        col = db[collection_name]

        target_doc = None
        try:
            if ObjectId.is_valid(subject_id):
                target_doc = await col.find_one({"_id": ObjectId(subject_id)})
        except Exception:
            pass

        if not target_doc and subject_id:
            target_doc = await col.find_one({
                "$or": [
                    {"_id": subject_id},
                    {"booking_number": subject_id},
                    {"defendant_id": subject_id},
                    {"indemnitor_id": subject_id},
                ]
            })

        hydrated_fields = []
        update_set: Dict[str, Any] = {"osint_intel": summary, "osint_last_scanned_at": datetime.now(timezone.utc)}

        if extracted.get("social_profiles"):
            existing_sp = (target_doc.get("social_profiles") if target_doc else {}) or {}
            merged_sp = {**existing_sp, **extracted["social_profiles"]}
            update_set["social_profiles"] = merged_sp
            hydrated_fields.append("social_profiles")

        if extracted.get("usernames"):
            existing_un = (target_doc.get("social_handles") or target_doc.get("usernames") if target_doc else []) or []
            merged_un = list(dict.fromkeys((existing_un or []) + extracted["usernames"]))
            update_set["social_handles"] = merged_un
            update_set["usernames"] = merged_un
            hydrated_fields.append("social_handles")

        if extracted.get("email"):
            if not target_doc or not target_doc.get("email"):
                update_set["email"] = extracted["email"]
                hydrated_fields.append("email")
            update_set["osint_discovered_emails"] = extracted["emails"]

        if extracted.get("phone"):
            if not target_doc or not target_doc.get("phone"):
                update_set["phone"] = extracted["phone"]
                hydrated_fields.append("phone")
            update_set["osint_discovered_phones"] = extracted["phones"]

        if extracted.get("aliases"):
            existing_al = (target_doc.get("aliases") if target_doc else []) or []
            merged_al = list(dict.fromkeys((existing_al or []) + extracted["aliases"]))
            update_set["aliases"] = merged_al
            hydrated_fields.append("aliases")

        target_filter = {"_id": target_doc["_id"]} if target_doc else (
            {"_id": ObjectId(subject_id)} if (subject_id and ObjectId.is_valid(subject_id)) else {"_id": subject_id}
        )

        try:
            result = await col.update_one(target_filter, {"$set": update_set}, upsert=False)
            modified_count = result.modified_count
        except Exception as exc:
            log.error("Failed to attach OSINT to %s/%s: %s", collection_name, subject_id, exc)
            return {"success": False, "error": str(exc)}

        await AuditService.log_event(
            entity_type=subject_type,
            entity_id=subject_id,
            action="osint_attached_and_hydrated",
            details={
                "scan_id": scan_id,
                "accounts": doc.get("total_accounts", 0),
                "hydrated_fields": hydrated_fields,
            },
            actor=actor,
            actor_type="admin",
            event_context="osint_intelligence",
        )

        return {
            "success": True,
            "modified_count": modified_count,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "summary": summary,
            "extracted_fields": extracted,
            "hydrated_fields": hydrated_fields,
        }

    # ── Export Methods ────────────────────────────────────────────────────────

    async def export_json(self, scan_id: str) -> Optional[Dict]:
        """Full structured JSON export."""
        doc = await self.get_scan(scan_id, include_raw=True)
        if not doc:
            return None
        # Clean for export
        doc.pop("_id", None)
        doc["export_type"] = "osint_full_report"
        doc["exported_at"] = datetime.now(timezone.utc).isoformat()
        return doc

    async def export_csv(self, scan_id: str) -> Optional[str]:
        """Sectioned, spreadsheet-friendly CSV built from the shared report.

        Sections mirror the PDF: summary, inputs, recovery leads, next steps,
        accounts, other findings, risk signals, engine log. Every row starts
        with a Section column so the file sorts and filters cleanly in Excel
        or Google Sheets.
        """
        doc = await self.get_scan(scan_id, include_raw=False)
        if not doc:
            return None

        from dashboard.services.osint_report import build_osint_report
        report = build_osint_report(doc)
        h = report["header"]
        k = report["kpis"]

        def safe(v: Any) -> str:
            # Spreadsheet formula injection guard (=, +, -, @). Also keeps
            # +1 phone numbers from being turned into numbers by Excel.
            s = "" if v is None else str(v)
            return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s

        output = io.StringIO()
        writer = redacting_csv_writer(output)

        def row(*cells: Any) -> None:
            writer.writerow([safe(c) for c in cells])

        row("Section", "Field / Type", "Value", "Detail", "Source", "Status / Confidence", "Link")
        row("Summary", "Subject", h["subject_name"], h["subject_type"], "", h["status"], "")
        row("Summary", "Case / Subject ID", h["subject_id"], "", "", "", "")
        row("Summary", "Scan ID", h["scan_id"], h["created_at"], h["requested_by"], "", "")
        row("Summary", "Totals",
            f"{k['locations']} locations · {k['contacts']} contact points · {k['accounts']} accounts",
            f"{k['platforms']} platforms · {k['entities']} entities", "",
            f"risk +{k['risk_score']} (advisory)", "")
        if report["ai_summary"]:
            row("Summary", "AI summary", report["ai_summary"], "", "", "", "")
        for label, value in report["inputs"]:
            row("Search input", label, value, "", "", "", "")
        row("Search input", "Engines", ", ".join(h["engines"]), "", "", "", "")

        for loc in report["leads"]["locations"]:
            row("Lead: location", "location", loc["value"], loc["detail"], loc["source"], "", loc["map_url"])
        for c in report["leads"]["contacts"]:
            row("Lead: contact", c["type"], c["value"], c["context"], c["source"], c["new"], "")
        for hd in report["leads"]["handles"]:
            row("Lead: handle", "username", "@" + hd["handle"], hd["platforms"], hd["sources"],
                f"{hd['new']} · {hd['platform_count']} sites", "")
        for v in report["leads"]["vehicle"]:
            row("Lead: vehicle (HIBF)", "plate audit", v["value"], v["context"], v["source"], "", "")
        for b in report["leads"]["breaches"]:
            row("Lead: breach", "breach", b["value"], b["context"], b["source"], "", "")

        for i, step in enumerate(report["next_steps"], 1):
            row("Next step", str(i), step, "", "", "", "")

        for cat, accs in report["accounts_by_category"]:
            for a in accs:
                row(f"Account: {cat}", a["platform"], a["username"], a["relevance"], a["source"],
                    a["confidence"], a["url"])

        for e in report["other_entities"]:
            row("Other finding", e["type"], e["value"], e["context"], e["source"], e["confidence"], "")

        for s in report["signals"]:
            row("Risk signal (advisory)", s["type"], s["detail"], "", "", s["severity"], "")

        for eng in report["engine_log"]:
            row("Engine log", eng["engine"], f"{eng['found']} found", eng["note"], eng["engine_id"],
                eng["status"], "")
        for w in report["warnings"]:
            row("Warning", "", w, "", "", "", "")

        # UTF-8 BOM so Excel opens accented names and emoji correctly.
        return "\ufeff" + output.getvalue()

    async def export_pdf(self, scan_id: str) -> Optional[bytes]:
        """Generate a PDF summary report."""
        doc = await self.get_scan(scan_id, include_raw=False)
        if not doc:
            return None

        try:
            from dashboard.services.osint_pdf_export import generate_osint_pdf
            return generate_osint_pdf(doc)
        except ImportError:
            # Fallback: simple text-based PDF
            return self._fallback_pdf(doc)

    def _fallback_pdf(self, doc: Dict) -> bytes:
        """Simple fallback PDF using fpdf2."""
        try:
            from fpdf import FPDF
        except ImportError:
            return b""

        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 16)
        pdf.cell(0, 10, "OSINT Intelligence Report", ln=True, align="C")
        pdf.ln(5)

        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 6, f"Subject: {doc.get('full_name', 'Unknown')} ({doc.get('subject_type', '')})", ln=True)
        pdf.cell(0, 6, f"Engines: {', '.join(doc.get('engines_requested', []))}", ln=True)
        pdf.cell(0, 6, f"Status: {doc.get('status', '')}", ln=True)
        pdf.cell(0, 6, f"Accounts Found: {doc.get('total_accounts', 0)}", ln=True)
        pdf.cell(0, 6, f"Entities Found: {doc.get('total_entities', 0)}", ln=True)
        pdf.cell(0, 6, f"Risk Score: {doc.get('osint_risk_score', 0)} (advisory)", ln=True)
        pdf.cell(0, 6, f"Date: {doc.get('created_at', '')}", ln=True)
        pdf.ln(8)

        # Accounts table
        if doc.get("accounts"):
            pdf.set_font("Helvetica", "B", 12)
            pdf.cell(0, 8, "Discovered Accounts", ln=True)
            pdf.set_font("Helvetica", "", 9)
            for acct in doc["accounts"][:50]:  # Cap at 50 for PDF
                line = f"  {acct.get('platform', '?')} | {acct.get('username', '')} | {acct.get('url', '')[:60]} | {acct.get('source', '')}"
                pdf.cell(0, 5, line, ln=True)
            if len(doc["accounts"]) > 50:
                pdf.cell(0, 5, f"  ... and {len(doc['accounts']) - 50} more", ln=True)

        # Entities
        if doc.get("entities"):
            pdf.ln(5)
            pdf.set_font("Helvetica", "B", 12)
            pdf.cell(0, 8, "Discovered Entities", ln=True)
            pdf.set_font("Helvetica", "", 9)
            for ent in doc["entities"][:30]:
                line = f"  [{ent.get('type', '?')}] {ent.get('value', '')} (via {ent.get('source', '')})"
                pdf.cell(0, 5, line, ln=True)

        # Risk signals
        if doc.get("risk_signals"):
            pdf.ln(5)
            pdf.set_font("Helvetica", "B", 12)
            pdf.cell(0, 8, "Risk Signals", ln=True)
            pdf.set_font("Helvetica", "", 9)
            for sig in doc["risk_signals"]:
                line = f"  [{sig.get('severity', '').upper()}] {sig.get('signal_type', '')}: {sig.get('detail', '')[:80]}"
                pdf.cell(0, 5, line, ln=True)

        pdf.ln(10)
        pdf.set_font("Helvetica", "I", 8)
        pdf.cell(0, 5, "Generated by ShamrockLeads OSINT Intelligence Module. Advisory use only.", ln=True)

        return pdf.output()

    # ── Trape Session Management (unchanged) ──────────────────────────────────

    async def create_trape_session(
        self,
        subject_type: str,
        subject_id: str,
        lure_url: str,
        notes: Optional[str] = None,
        actor: str = "admin",
    ) -> Dict:
        session_id = secrets.token_urlsafe(16)
        now = datetime.now(timezone.utc)
        lure_url = normalize_trape_lure_url(lure_url)
        trape_server = OSINTService._trape_status()["server_url"]
        tracking_url = f"{trape_server}/track/{session_id}"
        doc = {
            "subject_type": subject_type,
            "subject_id": subject_id,
            "session_id": session_id,
            "lure_url": lure_url,
            "tracking_url": tracking_url,
            "created_at": now,
            "status": "active",
            "ip_address": None,
            "geolocation": None,
            "device_info": None,
            "session_tokens": [],
            "notes": notes,
            "trape_command": (
                f"python3 {os.path.join(os.getenv('TRAPE_DIR', '/opt/trape'), 'trape.py')} "
                f"--url {lure_url} --port 8099 --accesskey {session_id}"
            ),
        }
        result = await self._trape_col.insert_one(doc)
        doc["_id"] = str(result.inserted_id)
        await AuditService.log_event(
            entity_type=subject_type,
            entity_id=subject_id,
            action="trape_session_created",
            details={"session_id": session_id, "lure_url": lure_url},
            actor=actor,
            actor_type="admin",
            event_context="osint_intelligence",
        )
        return doc

    async def update_trape_session(
        self, session_id: str, data: Dict, actor: str = "admin"
    ) -> bool:
        result = await self._trape_col.update_one(
            {"session_id": session_id},
            {"$set": {**data, "status": "triggered", "updated_at": datetime.now(timezone.utc)}},
        )
        if result.modified_count:
            await AuditService.log_event(
                entity_type="trape_session",
                entity_id=session_id,
                action="trape_data_received",
                details={"fields_updated": list(data.keys())},
                actor=actor,
                actor_type="admin",
                event_context="osint_intelligence",
            )
        return result.modified_count > 0

    async def list_trape_sessions(
        self, subject_id: Optional[str] = None, limit: int = 20
    ) -> List[Dict]:
        query: Dict = {}
        if subject_id:
            query["subject_id"] = subject_id
        docs = []
        cursor = self._trape_col.find(query).sort("created_at", -1).limit(limit)
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])
            docs.append(doc)
        return docs


_service: Optional[OSINTService] = None


def get_osint_service() -> OSINTService:
    global _service
    if _service is None:
        _service = OSINTService()
    return _service
