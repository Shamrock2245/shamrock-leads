"""
OSINT Intelligence API Router v2 — ShamrockLeads
=================================================
Admin-only endpoints for multi-engine OSINT research on defendants and indemnitors.

Engines: Maigret · Tookie-OSINT · Sherlock · Blackbird · SpiderFoot · Ignorant · Toutatis · Instaloader · ExifTool

All endpoints require admin authorization via:
  1. Signed session cookie with admin role, OR
  2. X-Admin-Key matching OSINT_ADMIN_KEY, OR
  3. X-Admin-Token matching DASHBOARD_PIN

Endpoints:
  POST   /api/osint/scan                       → Initiate multi-engine scan
  GET    /api/osint/scan/{id}                   → Get scan status + results
  GET    /api/osint/scan/{id}/raw               → Full report with raw tool output
  GET    /api/osint/scans                       → List scans (filter/sort/paginate)
  DELETE /api/osint/scan/{id}                   → Permanently delete single scan history record
  DELETE /api/osint/scans                       → Permanently clear all scan history
  PATCH  /api/osint/scan/{id}/findings          → Mark findings relevant/irrelevant
  POST   /api/osint/scan/{id}/attach            → Copy summary to subject record
  GET    /api/osint/scan/{id}/export/json       → Export full JSON
  GET    /api/osint/scan/{id}/export/csv        → Export flat CSV
  GET    /api/osint/scan/{id}/export/pdf        → Export PDF summary
  GET    /api/osint/status                      → Tool availability + queue info
  POST   /api/osint/trape/session               → Create Trape tracking session
  POST   /api/osint/trape/session/{id}/update   → Update session with collected data
  GET    /api/osint/trape/sessions              → List Trape sessions
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from dashboard.auth.pin_middleware import get_session_from_request, session_is_admin
from dashboard.services.audit_service import AuditService
from dashboard.services.osint_sightings import UNVERIFIED_LEAD_DISCLAIMER
from dashboard.models.osint import (
    EngineType,
    FindingRelevanceUpdate,
    OSINTCliOptions,
    OSINTScanRequest,
    PhoneReconRequest,
    SubjectType,
    TrapeSessionRequest,
)
from dashboard.services.osint_service import get_osint_service

log = logging.getLogger("shamrock.osint_api")

router = APIRouter(prefix="/api/osint", tags=["osint"])

OSINT_ADMIN_KEY = os.getenv("OSINT_ADMIN_KEY") or os.getenv("DASHBOARD_PIN", "")
DASHBOARD_PIN = os.getenv("DASHBOARD_PIN", "")

_EXIF_MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB cap
_EXIF_ALLOWED_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".heic", ".heif", ".avif", ".dng", ".cr2", ".cr3", ".nef", ".arw",
    ".orf", ".rw2", ".raf", ".pdf", ".mp4", ".mov", ".m4v", ".3gp",
}
_EXIF_ALLOWED_MIME_PREFIXES = ("image/", "video/mp4", "video/quicktime", "application/pdf")


def _sanitize_upload_filename(filename: Optional[str]) -> str:
    raw = Path(str(filename or "evidence_image.jpg").replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", raw).strip()
    return cleaned[:120] or "evidence_image.jpg"


def _validate_exif_upload(filename: str, content_type: Optional[str]) -> None:
    ext = Path(filename).suffix.lower()
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype == "image/svg+xml" or ext == ".svg":
        raise HTTPException(
            status_code=400,
            detail="SVG files are not supported for EXIF analysis. Upload a raster photo (JPG, PNG, HEIC, WebP, TIFF, RAW) or PDF/MP4.",
        )
    ext_ok = ext in _EXIF_ALLOWED_EXTS
    mime_ok = any(ctype.startswith(p) for p in _EXIF_ALLOWED_MIME_PREFIXES)
    if not (ext_ok or mime_ok):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type for ExifTool. Upload an image (JPG, PNG, HEIC, WebP, TIFF, RAW), PDF, or MP4/MOV.",
        )


# ── Admin Guard ───────────────────────────────────────────────────────────────

def _audit_actor(request: Request) -> str:
    """Staff identity for the audit log. Never the admin key."""
    sess = get_session_from_request(request) or {}
    email = str(sess.get("email") or "").strip()
    if email and "@" in email:
        return email[:120]
    return "admin"


def _require_admin(
    request: Request,
    x_admin_key: Optional[str] = None,
    x_admin_token: Optional[str] = None,
) -> None:
    """Enforce admin-only access."""
    if session_is_admin(request):
        return
    if OSINT_ADMIN_KEY and x_admin_key and x_admin_key == OSINT_ADMIN_KEY:
        return
    if DASHBOARD_PIN and x_admin_token and x_admin_token == DASHBOARD_PIN:
        return
    if not OSINT_ADMIN_KEY and not DASHBOARD_PIN:
        from dashboard.auth.dev_mode import no_pin_passthrough_allowed

        if no_pin_passthrough_allowed():
            return  # explicit ENV=development only
        raise HTTPException(status_code=503, detail="OSINT admin authorization not configured.")
    raise HTTPException(
        status_code=403,
        detail="OSINT module requires admin authorization.",
    )


# ── Tool Status ───────────────────────────────────────────────────────────────

@router.get("/status", summary="Check OSINT tool availability and queue info")
async def osint_status(
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Returns availability of all engines (incl. Ignorant + Toutatis) + queue depth."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    tools = svc.probe_tools()
    queue_info = await svc.get_queue_info()
    tools["queue"] = queue_info
    tools["admin_key_configured"] = bool(OSINT_ADMIN_KEY)
    return tools


@router.get("/subject-lookup", summary="Quick-load skip / active bond / defendant / indemnitor into OSINT")
async def osint_subject_lookup(
    request: Request,
    q: str = Query("", min_length=0, max_length=120),
    limit: int = Query(8, ge=1, le=20),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Admin-only subject search to 1-click populate OSINT Skip-Trace and Trape forms."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    results = await svc.lookup_subjects(q, limit=limit)
    return {"results": results, "count": len(results)}


@router.get("/sightings", summary="Subject sightings from photo GPS and sweep locations")
async def osint_sightings(
    request: Request,
    subject_type: str = Query(..., pattern="^(defendant|indemnitor)$"),
    subject_id: str = Query(..., min_length=1, max_length=120),
    source: Optional[str] = Query(None, max_length=40),
    date_from: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    include_area_code: bool = Query(False),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Admin-only map points for one subject. Defendant and indemnitor stay separate."""
    _require_admin(request, x_admin_key, x_admin_token)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from is after date_to.")
    svc = get_osint_service()
    try:
        rows = await svc.list_sightings(
            subject_type=subject_type,
            subject_id=subject_id,
            source=source,
            date_from=date_from,
            date_to=date_to,
            include_area_code=include_area_code,
        )
    except Exception:
        log.error("OSINT sightings read failed")
        raise HTTPException(status_code=503, detail="Sightings could not be read.")
    try:
        await AuditService.log_event(
            entity_type=subject_type,
            entity_id=subject_id,
            action="osint_sightings_view",
            details={
                "sighting_count": len(rows),
                "source_filter": source or "all",
                "include_area_code": include_area_code,
            },
            actor=_audit_actor(request),
            actor_type="admin",
            event_context="osint_intelligence",
        )
    except Exception:
        log.error("OSINT sightings audit failed")
        raise HTTPException(
            status_code=503,
            detail="Sightings were not returned because the audit log could not be written.",
        )
    return {
        "sightings": rows,
        "count": len(rows),
        "subject_type": subject_type,
        "subject_id": subject_id,
        "disclaimer": UNVERIFIED_LEAD_DISCLAIMER,
    }


@router.get("/phone/skip-batch", summary="Load prioritized skip / active bond phone numbers for batch recon")
async def osint_phone_skip_batch(
    request: Request,
    limit: int = Query(20, ge=1, le=25),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Admin-only loader returning active/alert/forfeited bond phone numbers for 1-click batch recon."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    items = await svc.get_skip_phone_batch(limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/phone/recon", summary="Run unified passive Phone Intelligence Suite (single or batch)")
async def osint_phone_recon(
    body: PhoneReconRequest,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """
    Execute unified passive phone recon (PhoneInfoga + PhoneIntel + SearchPhone +
    phonsint silent checks + Ignorant + optional SpiderFoot) on 1 to 25 numbers.
    Never sends SMS or triggers 2FA.
    """
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    probe = svc.probe_tools()
    if not probe.get("ready_for_scans"):
        raise HTTPException(
            status_code=503,
            detail="OSINT worker not ready for phone recon (ready_for_scans=false).",
        )
    try:
        return await svc.run_phone_batch(body.model_dump(), actor=_audit_actor(request))
    except Exception as exc:
        log.error("Phone recon failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="Phone recon failed. The OSINT worker did not return a usable result.",
        ) from exc


@router.post("/ghunt/login", summary="Save GHunt Companion session onto the OSINT worker")
async def ghunt_login(
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Staff pastes GHunt Companion Method 2 blob. Worker exchanges it for creds.m."""
    _require_admin(request, x_admin_key, x_admin_token)
    try:
        body = await request.json()
    except Exception:
        body = {}
    blob = str((body or {}).get("companion_b64") or (body or {}).get("blob") or "").strip()
    svc = get_osint_service()
    result = await svc.save_ghunt_login(blob, actor="admin")
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error") or "GHunt login failed")
    return result


# ── Scan Endpoints ────────────────────────────────────────────────────────────

@router.post("/scan", summary="Initiate multi-engine OSINT scan")
async def initiate_scan(
    body: OSINTScanRequest,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """
    Initiates an asynchronous multi-engine OSINT scan.
    Returns immediately with a scan_id. Poll GET /api/osint/scan/{id} for results.
    """
    _require_admin(request, x_admin_key, x_admin_token)

    # Validate at least one search identifier (plate-only and photo-only scans are valid)
    has_identifier = any([
        body.full_name, body.usernames, body.email, body.phone,
        body.license_plate, body.image_url, body.image_b64,
    ])
    if not has_identifier:
        raise HTTPException(
            status_code=422,
            detail="At least one identifier required: full_name, usernames, email, phone, license_plate, image_url, or uploaded image.",
        )

    if body.image_b64 and len(body.image_b64) > int(_EXIF_MAX_UPLOAD_BYTES * 1.4) + 1024:
        raise HTTPException(
            status_code=413,
            detail="Uploaded image exceeds the 20 MB limit.",
        )

    svc = get_osint_service()
    probe = svc.probe_tools()
    if not probe.get("ready_for_scans"):
        raise HTTPException(
            status_code=503,
            detail="No OSINT engines available on worker (ready_for_scans=false).",
        )

    try:
        scan_id = await svc.run_scan(body, actor=_audit_actor(request))
    except Exception as exc:
        log.error("Failed to initiate OSINT scan: %s", exc)
        raise HTTPException(status_code=500, detail=f"Scan initiation failed: {exc}") from exc

    return {
        "scan_id": scan_id,
        "status": "running",
        "engines": [e.value for e in body.engines],
        "message": f"Scan initiated. Poll GET /api/osint/scan/{scan_id} for results.",
    }


@router.post("/scan/upload", summary="Upload an evidence image and initiate OSINT / ExifTool scan")
async def initiate_scan_with_image_upload(
    request: Request,
    file: UploadFile = File(...),
    subject_type: str = Form("defendant"),
    subject_id: Optional[str] = Form(None),
    full_name: Optional[str] = Form(None),
    usernames: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    license_plate: Optional[str] = Form(None),
    engines: Optional[str] = Form("exiftool"),
    deep_scan: bool = Form(False),
    second_opinion: bool = Form(False),
    top_sites: Optional[int] = Form(None),
    derive_usernames: bool = Form(True),
    cli_options_json: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """
    Accept a multipart evidence image upload and dispatch an asynchronous OSINT scan
    with ExifTool (plus any additional requested engines). Raw bytes are forwarded
    transiently to osint-worker and are never stored in MongoDB.
    """
    _require_admin(request, x_admin_key, x_admin_token)

    safe_name = _sanitize_upload_filename(file.filename)
    _validate_exif_upload(safe_name, file.content_type)

    raw_bytes = await file.read(_EXIF_MAX_UPLOAD_BYTES + 1)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")
    if len(raw_bytes) > _EXIF_MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Uploaded image exceeds the 20 MB limit.",
        )

    try:
        subj_type_enum = SubjectType(subject_type.strip().lower())
    except ValueError:
        subj_type_enum = SubjectType.defendant

    parsed_engines: List[EngineType] = []
    for raw_eng in (engines or "exiftool").split(","):
        tok = raw_eng.strip().lower()
        if not tok:
            continue
        try:
            eng_enum = EngineType(tok)
            if eng_enum not in parsed_engines:
                parsed_engines.append(eng_enum)
        except ValueError:
            continue
    if EngineType.exiftool not in parsed_engines:
        parsed_engines.append(EngineType.exiftool)

    parsed_usernames = [u.strip() for u in (usernames or "").split(",") if u.strip()]
    parsed_cli_opts = None
    if cli_options_json and cli_options_json.strip():
        try:
            raw_opts = json.loads(cli_options_json)
            if isinstance(raw_opts, dict):
                parsed_cli_opts = OSINTCliOptions(**raw_opts)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Invalid cli_options_json: {exc}") from exc

    scan_req = OSINTScanRequest(
        subject_type=subj_type_enum,
        subject_id=(subject_id or "").strip() or None,
        full_name=(full_name or "").strip() or None,
        usernames=parsed_usernames,
        email=(email or "").strip() or None,
        phone=(phone or "").strip() or None,
        license_plate=(license_plate or "").strip() or None,
        image_b64=base64.b64encode(raw_bytes).decode("ascii"),
        image_filename=safe_name,
        engines=parsed_engines,
        deep_scan=deep_scan,
        second_opinion=second_opinion,
        top_sites=top_sites,
        derive_usernames=derive_usernames,
        cli_options=parsed_cli_opts,
        notes=(notes or "").strip() or f"Uploaded image EXIF analysis ({safe_name})",
    )

    svc = get_osint_service()
    probe = svc.probe_tools()
    if not probe.get("ready_for_scans"):
        raise HTTPException(
            status_code=503,
            detail="No OSINT engines available on worker (ready_for_scans=false).",
        )

    try:
        scan_id = await svc.run_scan(scan_req, actor="admin")
    except Exception as exc:
        log.error("Failed to initiate OSINT image upload scan: %s", exc)
        raise HTTPException(status_code=500, detail=f"Scan initiation failed: {exc}") from exc

    return {
        "scan_id": scan_id,
        "status": "running",
        "engines": [e.value for e in parsed_engines],
        "filename": safe_name,
        "size_bytes": len(raw_bytes),
        "message": f"Image uploaded and scan initiated. Poll GET /api/osint/scan/{scan_id} for results.",
    }


@router.get("/scan/{scan_id}", summary="Get OSINT scan status and results")
async def get_scan(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Retrieve scan status and results (raw outputs excluded)."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    scan = await svc.get_scan(scan_id, include_raw=False)
    if not scan:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return scan


@router.get("/scan/{scan_id}/raw", summary="Get full scan with raw tool output")
async def get_scan_raw(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Full scan including raw engine outputs. Forensic use only."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    scan = await svc.get_scan(scan_id, include_raw=True)
    if not scan:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return scan


@router.get("/scans", summary="List OSINT scans")
async def list_scans(
    request: Request,
    subject_id: Optional[str] = Query(None),
    subject_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    engine: Optional[str] = Query(None, description="Filter by engine used"),
    search: Optional[str] = Query(None, description="Search by name"),
    sort: str = Query("newest", description="newest, oldest, accounts"),
    limit: int = Query(25, ge=1, le=100),
    skip: int = Query(0, ge=0),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """List scans with filtering, sorting, and pagination."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    scans, total = await svc.list_scans(
        subject_id=subject_id,
        subject_type=subject_type,
        status=status,
        engine=engine,
        search=search,
        sort=sort,
        limit=limit,
        skip=skip,
    )
    return {"scans": scans, "total": total, "limit": limit, "skip": skip}


@router.delete("/scan/{scan_id}", summary="Delete OSINT scan history record permanently")
async def delete_scan(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Permanently delete a scan history record from the database."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    success = await svc.delete_scan(scan_id, actor="admin")
    if not success:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found or already deleted.")
    return {"success": True, "deleted_id": scan_id}


@router.delete("/scans", summary="Permanently delete all OSINT scan history")
async def clear_all_scans(
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Permanently clear all scan history records from the database."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    count = await svc.delete_all_scans(actor="admin")
    return {"success": True, "deleted_count": count}


# ── Finding Management ────────────────────────────────────────────────────────


@router.patch("/scan/{scan_id}/findings", summary="Mark findings relevant/irrelevant")
async def update_findings(
    scan_id: str,
    body: FindingRelevanceUpdate,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Update relevance status of specific accounts or entities."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    updated = await svc.update_findings_relevance(scan_id, body)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return {"success": True, "scan_id": scan_id}


@router.post("/scan/{scan_id}/attach", summary="Attach OSINT summary to subject record")
async def attach_to_subject(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Write OSINT summary + hydrate discovered fields into the subject's record."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    result = await svc.attach_to_subject(scan_id, actor="admin")
    if not result:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return result


@router.get("/scan/{scan_id}/import-fields", summary="Get extracted fields importable into subject form fields")
async def get_importable_fields(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Retrieve structured OSINT findings ready for importing into Defendant/Indemnitor forms."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    scan = await svc.get_scan(scan_id, include_raw=False)
    if not scan:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    fields = svc.extract_importable_fields(scan)
    return fields


# ── Export Endpoints ──────────────────────────────────────────────────────────

@router.get("/scan/{scan_id}/export/json", summary="Export scan as JSON")
async def export_json(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Full structured JSON dump for case management."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    data = await svc.export_json(scan_id)
    if not data:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return data


@router.get("/scan/{scan_id}/export/csv", summary="Export scan as CSV")
async def export_csv(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Flat CSV of accounts and contacts for case file."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    csv_content = await svc.export_csv(scan_id)
    if csv_content is None:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return StreamingResponse(
        iter([csv_content]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=osint_scan_{scan_id}.csv"},
    )


@router.get("/scan/{scan_id}/export/pdf", summary="Export scan as PDF")
async def export_pdf(
    scan_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Human-readable PDF summary for the case file."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    pdf_bytes = await svc.export_pdf(scan_id)
    if pdf_bytes is None:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=osint_report_{scan_id}.pdf"},
    )


# ── Trape Endpoints (unchanged) ──────────────────────────────────────────────

@router.post("/trape/session", summary="Create a Trape tracking session")
async def create_trape_session(
    body: TrapeSessionRequest,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Generate a Trape tracking session for skip-trace operations."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    try:
        session = await svc.create_trape_session(
            subject_type=body.subject_type.value,
            subject_id=body.subject_id,
            lure_url=body.lure_url,
            notes=body.notes,
            actor="admin",
        )
    except Exception as exc:
        log.error("Failed to create Trape session: %s", exc)
        raise HTTPException(status_code=500, detail=f"Session creation failed: {exc}") from exc
    return session


@router.post("/trape/session/{session_id}/update", summary="Update Trape session")
async def update_trape_session(
    session_id: str,
    request: Request,
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """Update a Trape session with data collected from the target's browser."""
    _require_admin(request, x_admin_key, x_admin_token)
    try:
        data = await request.json()
    except Exception:
        data = {}
    svc = get_osint_service()
    updated = await svc.update_trape_session(session_id=session_id, data=data, actor="admin")
    if not updated:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
    return {"success": True, "session_id": session_id}


@router.get("/trape/sessions", summary="List Trape tracking sessions")
async def list_trape_sessions(
    request: Request,
    subject_id: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    x_admin_key: Optional[str] = Header(None, alias="X-Admin-Key"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    """List all Trape tracking sessions."""
    _require_admin(request, x_admin_key, x_admin_token)
    svc = get_osint_service()
    sessions = await svc.list_trape_sessions(subject_id=subject_id, limit=limit)
    return {"sessions": sessions, "count": len(sessions)}
