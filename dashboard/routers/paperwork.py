from __future__ import annotations
from fastapi.responses import JSONResponse
from fastapi import APIRouter, Request
from dashboard.deps import get_settings, get_db
import os
"""
ShamrockLeads — Phase 6: Paperwork Generation API Blueprint

Generates, delivers, and tracks all bail bond paperwork:
  - Appearance Bond PDFs (one per charge, OSI or Palmetto template)
  - Indemnity Agreement
  - SSA Release (signed by all parties)
  - Power of Attorney (POA)

Endpoints:
  GET  /api/paperwork/config                        — Dashboard Paperwork Config tab (TEMPLATE_MAP + DOC_RULES)
  POST /api/paperwork/generate/<intake_id>          — Generate full packet for an intake
  POST /api/paperwork/generate/bond/<intake_id>     — Generate appearance bond PDFs only
  GET  /api/paperwork/<packet_id>                   — Get packet status + download links
  POST /api/paperwork/<packet_id>/deliver           — Deliver via BlueBubbles iMessage
  POST /api/paperwork/<packet_id>/docuseal          — Push existing packet to DocuSeal
  POST /api/paperwork/shannon/email                 — Shannon voice: create DocuSeal packet + return indemnitor links
  POST /api/paperwork/<packet_id>/void              — Void a packet (policy Rule 3)
  GET  /api/paperwork/list/<intake_id>              — List all packets for an intake
  GET  /api/paperwork/docuseal/templates           — List the two DocuSeal templates

Policy Compliance (docs/policies/signature-policy.md):
  Rule 1: Packet must be bound to Bond_Case_ID before DocuSeal submission.
  Rule 2: Surety-specific template set (OSI vs Palmetto).
  Rule 3: No in-place mutation after send/sign — void + new version.
  Rule 4: Recipient verification before sending signing link.
  Rule 5: Completion tracking via webhook with Drive filing.
"""
import io
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from pydantic import BaseModel
from dashboard.extensions import get_collection
from dashboard.services.bb_client import (
    get_bb_client,
    send_message_universal,
    normalize_bb_send_result,
    bb_send_accepted,
)
from dashboard.routers.automation_control import _actor_label, _require_control_auth

logger = logging.getLogger(__name__)

# Fallback when paperwork_rules.drag_drop_rules is not seeded.
DEFAULT_DOC_RULES_CATEGORIES = {
    "required": [],
    "optional": [],
    "conditional": [],
}


def _session_agent(request: Request) -> dict:
    """Signed-in agent from the PIN cookie. Empty name and license for PIN admin."""
    from dashboard.auth.agent_scope import agent_identity

    ident = agent_identity(request)
    return ident if isinstance(ident, dict) else {}


def _enforce_identity_opt_in(body) -> bool:
    from dashboard.services.identity_verification_service import enforce_identity_opt_in

    if not isinstance(body, dict):
        return False
    return enforce_identity_opt_in(body.get("enforce_identity"))


def _identity_gate_flags(body, *, staff_test) -> dict:
    """Identity-gate kwargs. ``enforce_identity`` can only turn a staff-test skip off.

    ``staff_authenticated`` is true only after ``prepare_staff_test_case``
    accepted this request. A real booking, a missing flag, and a request that
    is not a staff test all leave the gate as it is.
    """
    return {
        "staff_test_case": staff_test is not None,
        "enforce_identity": _enforce_identity_opt_in(body),
        "staff_authenticated": staff_test is not None,
    }


def _push_identity_flags(request, body, packet, bond_data, packet_id: str) -> dict:
    """Same opt-in for a DocuSeal push of an existing staff TEST packet.

    The synthetic skip applies only when this request is staff-authorized,
    staff test mode is on, and the stored packet is ``TEST-`` / ``PKT-TEST-``.
    ``enforce_identity: true`` turns that skip off. Every other push stays gated.
    """
    from dashboard.services.staff_test_case import (
        is_test_booking,
        is_test_packet_id,
        packet_is_staff_test,
        staff_request_authorized,
        staff_test_case_mode_enabled,
    )

    booking = str(
        (bond_data or {}).get("booking_number")
        or (packet or {}).get("booking_number")
        or ""
    )
    authorized = staff_request_authorized(request)
    staff_test_packet = bool(
        authorized
        and staff_test_case_mode_enabled()
        and packet_is_staff_test(packet if isinstance(packet, dict) else None)
        and is_test_booking(booking)
        and is_test_packet_id(packet_id)
    )
    return {
        "staff_test_case": staff_test_packet,
        "enforce_identity": _enforce_identity_opt_in(body),
        "staff_authenticated": bool(authorized and staff_test_packet),
    }


def _copy_session_agent(target: dict, ident: dict) -> None:
    if not isinstance(target, dict) or not isinstance(ident, dict):
        return
    name = str(ident.get("agent_name") or "").strip()
    license_no = str(ident.get("license_number") or "").strip()
    if name:
        target["agent_name"] = name
    if license_no:
        target["license_number"] = license_no


def rewrite_shannon_packet_id(packet_id: str) -> str:
    """Never use a Twilio CallSid as a Super CRM packet id."""
    pid = str(packet_id or "").strip()
    if not pid:
        return f"SH-{uuid.uuid4().hex[:10].upper()}"
    if pid.upper().startswith("CA") and len(pid) >= 34:
        return f"SH-{uuid.uuid4().hex[:10].upper()}"
    return pid
paperwork_bp = APIRouter(prefix="/api", tags=["paperwork"])


def _packet_lookup_filter(packet_id: str) -> dict:
    """Safe Mongo filter for packet_id / ObjectId without invalid _id casts."""
    clauses: list[dict] = [{"packet_id": packet_id}]
    try:
        from bson import ObjectId
        if ObjectId.is_valid(packet_id):
            clauses.append({"_id": ObjectId(packet_id)})
    except Exception:
        pass
    return {"$or": clauses} if len(clauses) > 1 else clauses[0]
# ── Template paths ─────────────────────────────────────────────────────────
_DOCKER_TEMPLATES = Path("/app/templates")
_LOCAL_TEMPLATES = Path(__file__).resolve().parent.parent.parent / "templates"
TEMPLATES_DIR = _DOCKER_TEMPLATES if _DOCKER_TEMPLATES.exists() else _LOCAL_TEMPLATES

# ── Document type constants ────────────────────────────────────────────────
DOC_APPEARANCE_BOND = "appearance_bond"
DOC_INDEMNITY = "indemnity_agreement"
DOC_SSA_RELEASE = "ssa_release"
DOC_POA = "power_of_attorney"
DOC_RECEIPT = "receipt"

PACKET_TYPES = {
    "full": [DOC_APPEARANCE_BOND, DOC_INDEMNITY, DOC_SSA_RELEASE, DOC_POA],
    "bond_only": [DOC_APPEARANCE_BOND],
    "signing": [DOC_INDEMNITY, DOC_SSA_RELEASE],
}


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def _get_bond_pdf_service():
    """Lazy import to avoid circular imports."""
    from dashboard.bond_pdf_service import generate_appearance_bonds
    return generate_appearance_bonds


async def _load_intake(intake_id: str) -> Optional[dict]:
    col = get_collection("intake_queue")
    return await col.find_one({"intake_id": intake_id}, {"_id": 0})


async def _load_packet(packet_id: str) -> Optional[dict]:
    col = get_collection("paperwork_packets")
    return await col.find_one({"packet_id": packet_id}, {"_id": 0})


@paperwork_bp.get("/paperwork/config")
async def paperwork_config():
    """Return DocuSeal template config + local PDF inventory for Paperwork UI."""
    try:
        from dashboard.services.docuseal_service import resolve_template_id_for_surety

        osi_template = resolve_template_id_for_surety("osi") or ""
        palmetto_template = resolve_template_id_for_surety("palmetto") or ""
        template_map = {
            "osi": {"bond_packet": {"label": "OSI DocuSeal Bond Packet", "template_id": osi_template, "rule": "docuseal_template", "configured": bool(osi_template)}},
            "palmetto": {"bond_packet": {"label": "Palmetto DocuSeal Bond Packet", "template_id": palmetto_template, "rule": "docuseal_template", "configured": bool(palmetto_template)}},
        }
        local_pdf: dict = {}
        try:
            from dashboard.paperwork_pdf_service import list_template_inventory, packet_composition
            local_pdf = {
                "inventory": list_template_inventory(),
                "composition": {"osi": packet_composition("osi"), "palmetto": packet_composition("palmetto")},
                "rule": "DocuSeal is the e-sign source of truth; local PDFs are preview/print aids. Appearance bonds remain wet-ink only.",
            }
        except Exception as inv_exc:
            logger.warning("paperwork/config local inventory: %s", inv_exc)
            local_pdf = {"error": str(inv_exc)}
        return {
            "success": True,
            "esign_provider": "docuseal",
            "esign_providers": ["docuseal", "none"],
            "template_map": template_map,
            "docuseal_templates_required": ["DOCUSEAL_TEMPLATE_ID_OSI", "DOCUSEAL_TEMPLATE_ID_PALMETTO"],
            "legacy_providers_retired": ["signnow", "adobe_sign"],
            "docuseal": {"configured": bool(os.getenv("DOCUSEAL_API_KEY")), "url": os.getenv("DOCUSEAL_URL", "https://sign.shamrockbailbonds.biz"), "webhook": "/api/webhooks/docuseal", "template_id_osi": osi_template, "template_id_palmetto": palmetto_template},
            "flatten_engines": ["adobe_pdf_services", "local_pymupdf"],
            "local_pdf": local_pdf,
            "counts": {"docuseal_templates": int(bool(osi_template)) + int(bool(palmetto_template)), "required_docuseal_templates": 2},
        }
    except Exception as exc:
        logger.exception("paperwork/config error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.get("/paperwork/config/rules")
async def get_doc_rules_config():
    """Return document category allocations for the Drag-and-Drop Document Builder."""
    try:
        rules_col = get_collection("paperwork_rules")
        doc = await rules_col.find_one({"_id": "drag_drop_rules"}, {"_id": 0})
        categories = doc.get("categories") if doc else DEFAULT_DOC_RULES_CATEGORIES
        return {
            "success": True,
            "categories": categories or DEFAULT_DOC_RULES_CATEGORIES,
            "updated_at": doc.get("updated_at") if doc else None,
        }
    except Exception as exc:
        logger.exception("get_doc_rules_config error: %s", exc)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.post("/paperwork/config/rules")
async def save_doc_rules_config(request: Request):
    """Save updated drag-and-drop document category allocations to MongoDB."""
    try:
        body = await request.json()
        categories = body.get("categories")
        if not isinstance(categories, dict):
            return JSONResponse({"success": False, "error": "Invalid payload: 'categories' dict required"}, status_code=400)

        rules_col = get_collection("paperwork_rules")
        now_iso = datetime.now(timezone.utc).isoformat()
        await rules_col.update_one(
            {"_id": "drag_drop_rules"},
            {"$set": {"categories": categories, "updated_at": now_iso}},
            upsert=True,
        )
        return {
            "success": True,
            "message": "Document category rules saved successfully",
            "categories": categories,
            "updated_at": now_iso,
        }
    except Exception as exc:
        logger.exception("save_doc_rules_config error: %s", exc)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.get("/paperwork/preview/{bond_case_id}")
async def paperwork_preview(bond_case_id: str):
    """Generate an instant mobile PDF preview stream for a bond case or intake."""
    from fastapi.responses import Response

    def _id_clauses(value: str) -> list[dict]:
        clauses: list[dict] = [
            {"bond_case_id": value},
            {"intake_id": value},
            {"booking_number": value},
            {"_id": value},
        ]
        try:
            from bson import ObjectId
            if ObjectId.is_valid(value):
                clauses.append({"_id": ObjectId(value)})
        except Exception:
            pass
        return clauses

    try:
        cases_col = get_collection("active_bonds")
        case_doc = await cases_col.find_one({"$or": _id_clauses(bond_case_id)})
        source = "active_bonds"
        if not case_doc:
            intake_col = get_collection("intake_queue")
            case_doc = await intake_col.find_one({"$or": _id_clauses(bond_case_id)})
            source = "intake_queue"
            if not case_doc:
                return JSONResponse(
                    {"success": False, "error": "Case record not found"},
                    status_code=404,
                )
            bond_data = _build_bond_data(case_doc)
        else:
            # active_bonds already stores flat fields; normalize aliases for PDF fill
            bond_data = {
                "defendant_name": case_doc.get("defendant_name") or case_doc.get("name") or "",
                "booking_number": case_doc.get("booking_number") or "",
                "county": case_doc.get("county") or case_doc.get("defendant_county") or "",
                "charges": case_doc.get("charges") or case_doc.get("charge") or "",
                "bond_amount": case_doc.get("bond_amount") or case_doc.get("amount") or "",
                "poa_number": case_doc.get("poa_number") or "",
                "case_number": case_doc.get("case_number") or "",
                "indemnitor_name": case_doc.get("indemnitor_name") or "",
                "surety": (
                    case_doc.get("surety")
                    or case_doc.get("surety_id")
                    or case_doc.get("insuranceCompany")
                    or ""  # no OSI default — bond_pdf_service fails closed
                ),
                "court_date": case_doc.get("court_date") or "",
                "address": case_doc.get("defendant_address") or case_doc.get("address") or "",
                "writing_agent_name": case_doc.get("writing_agent_name") or "",
                "agent_name": case_doc.get("agent_name") or "",
                "bondsman_name": case_doc.get("bondsman_name") or "",
                "writing_agent": case_doc.get("writing_agent") or "",
                "writing_agent_license": case_doc.get("writing_agent_license") or "",
                "agent_license": case_doc.get("agent_license") or "",
                "bondsman_license": case_doc.get("bondsman_license") or "",
                "license_number": case_doc.get("license_number") or "",
            }

        from dashboard.services.surety_entitlements import entitlement_denial

        surety_for_pdf = (
            bond_data.get("surety")
            or bond_data.get("surety_id")
            or case_doc.get("surety")
            or case_doc.get("surety_id")
            or case_doc.get("template")
            or ""
        )
        denied = await entitlement_denial(surety_for_pdf)
        if denied:
            return JSONResponse(denied, status_code=403)

        from dashboard.bond_pdf_service import generate_appearance_bond

        pdf_bytes = generate_appearance_bond(bond_data)
        if not pdf_bytes:
            return JSONResponse(
                {"success": False, "error": "PDF generation returned empty output"},
                status_code=500,
            )
        filename = f"preview_{bond_case_id}.pdf".replace(" ", "_")
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "X-Preview-Source": source,
            },
        )
    except Exception as exc:
        logger.exception("paperwork_preview error for %s", bond_case_id)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)



def _build_bond_data(intake: dict) -> dict:
    """
    Build the data dict expected by bond_pdf_service.generate_appearance_bonds().

    Identity (enforced by bond_pdf_service):
      - One appearance bond per charge
      - Each charge → case_number (defendant may have multiple cases)
      - Exactly one POA per charge
    """
    ind = intake.get("indemnitor", {})
    def_ = intake.get("defendant", {})

    # Prefer structured charge_details (per-charge bond + case + optional POA)
    charge_details = (
        intake.get("charge_details")
        or def_.get("charge_details")
        or intake.get("charge_list")
        or def_.get("charge_list")
        or []
    )
    poa_numbers = (
        intake.get("poa_numbers")
        or intake.get("poa_number")
        or def_.get("poa_numbers")
        or ""
    )
    case_numbers = (
        intake.get("case_numbers")
        or intake.get("case_number")
        or def_.get("case_number")
        or def_.get("caseNumber")
        or ""
    )

    return {
        # Defendant
        "defendant_name": intake.get("defendant_name", def_.get("name", "")),
        "dob": def_.get("dob", ""),
        "booking_number": def_.get("bookingNumber", intake.get("defendant_booking_number", "")),
        "county": def_.get("county", intake.get("defendant_county", "")),
        "facility": def_.get("facility", intake.get("defendant_facility", "")),
        "charges": def_.get("charges", ""),
        "bond_amount": def_.get("bondAmount", ""),
        "charge_details": charge_details if isinstance(charge_details, list) else [],
        "case_number": case_numbers if isinstance(case_numbers, str) else "",
        "case_numbers": case_numbers,
        "poa_number": poa_numbers if isinstance(poa_numbers, str) else "",
        "poa_numbers": poa_numbers,
        # Indemnitor
        "indemnitor_name": intake.get("indemnitor_name", ""),
        "indemnitor_address": ind.get("address", ""),
        "indemnitor_city": ind.get("city", ""),
        "indemnitor_state": ind.get("state", "FL"),
        "indemnitor_zip": ind.get("zip", ""),
        "indemnitor_phone": ind.get("phone", ""),
        "indemnitor_dob": ind.get("dob", ""),
        "indemnitor_dl": ind.get("dl", ""),
        "indemnitor_dl_state": ind.get("dlState", "FL"),
        # Meta
        "intake_id": intake.get("intake_id", ""),
        "source": intake.get("source", ""),
        "created_at": datetime.now(timezone.utc).strftime("%m/%d/%Y"),
        "writing_agent_name": intake.get("writing_agent_name") or "",
        "agent_name": intake.get("agent_name") or "",
        "bondsman_name": intake.get("bondsman_name") or "",
        "writing_agent": intake.get("writing_agent") or "",
        "writing_agent_license": intake.get("writing_agent_license") or "",
        "agent_license": intake.get("agent_license") or "",
        "bondsman_license": intake.get("bondsman_license") or "",
        "license_number": intake.get("license_number") or "",
    }


# ─────────────────────────────────────────────────────────────────────────────
# POST /api/paperwork/generate/<intake_id>
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.post("/paperwork/generate/{intake_id}")
async def generate_packet(request: Request, intake_id: str):
    """
    Generate the full paperwork packet (appearance bonds + indemnity + SSA + POA).
    Stores packet metadata in `paperwork_packets` collection.
    Returns packet_id and document list.
    """
    try:
        data = (await request.json()) or {}
        packet_type = data.get("packet_type", "full")
        template = data.get("template", "osi")  # "osi" or "palmetto"
        from dashboard.services.surety_entitlements import entitlement_denial

        denied = await entitlement_denial(template)
        if denied:
            return JSONResponse(denied, status_code=403)

        intake = await _load_intake(intake_id)
        if not intake:
            return JSONResponse({"error": f"Intake {intake_id} not found"}, status_code=404)

        packet_id = f"PKT-{uuid.uuid4().hex[:10].upper()}"
        now = datetime.now(timezone.utc)

        bond_data = _build_bond_data(intake)
        documents = []

        # ── Appearance bonds (one per charge) — UNSIGNED files for print ────
        # Procedure: store unsigned PDF → print → live wet-ink signature → jail.
        # Never e-sign via any provider. See bond_pdf_service.appearance_bond_procedure_meta.
        if DOC_APPEARANCE_BOND in PACKET_TYPES.get(packet_type, [DOC_APPEARANCE_BOND]):
            try:
                from dashboard.bond_pdf_service import (
                    describe_appearance_bonds,
                    store_appearance_bond_pdfs,
                    appearance_bond_procedure_meta,
                )

                generate_bonds = _get_bond_pdf_service()
                plan = describe_appearance_bonds(bond_data)
                pdf_buffers = generate_bonds(bond_data, template=template)
                stored = store_appearance_bond_pdfs(
                    pdf_buffers,
                    bond_data=bond_data,
                    surety=template,
                    packet_id=packet_id,
                    booking_number=bond_data.get("booking_number"),
                )
                proc = appearance_bond_procedure_meta()
                for i, buf in enumerate(pdf_buffers):
                    meta = plan[i] if i < len(plan) else {}
                    file_meta = stored[i] if i < len(stored) else {}
                    charge_label = (meta.get("charge") or f"Charge {i + 1}")[:60]
                    case_no = meta.get("case_number") or ""
                    poa = meta.get("poa_number") or ""
                    doc_id = f"{packet_id}-BOND-{i + 1:02d}"
                    documents.append({
                        "doc_id": doc_id,
                        "type": DOC_APPEARANCE_BOND,
                        "label": f"Appearance Bond (UNSIGNED · print) — {charge_label}",
                        "template": template,
                        "charge_index": i,
                        "charge": meta.get("charge") or "",
                        "case_number": case_no,
                        "poa_number": poa,
                        "bond_amount": meta.get("bond_amount"),
                        "ready": bool(meta.get("ready")),
                        "status": "unsigned_stored",
                        "signed": False,
                        "size_bytes": len(buf),
                        "file_path": file_meta.get("file_path"),
                        "filename": file_meta.get("filename"),
                        "generated_at": now.isoformat(),
                        **proc,
                    })
            except Exception as e:
                logger.warning("Bond PDF generation error: %s", e)
                documents.append({
                    "type": DOC_APPEARANCE_BOND,
                    "status": "error",
                    "error": str(e),
                    "print_only": True,
                    "e_sign": False,
                })

        # ── Indemnity Agreement ────────────────────────────────────────────
        if DOC_INDEMNITY in PACKET_TYPES.get(packet_type, []):
            documents.append({
                "doc_id": f"{packet_id}-IND",
                "type": DOC_INDEMNITY,
                "label": "Indemnity Agreement",
                "status": "pending_esign",
                "generated_at": now.isoformat(),
            })

        # ── SSA Release ────────────────────────────────────────────────────
        if DOC_SSA_RELEASE in PACKET_TYPES.get(packet_type, []):
            documents.append({
                "doc_id": f"{packet_id}-SSA",
                "type": DOC_SSA_RELEASE,
                "label": "SSA Release",
                "status": "pending_esign",
                "generated_at": now.isoformat(),
            })

        # ── POA ────────────────────────────────────────────────────────────
        if DOC_POA in PACKET_TYPES.get(packet_type, []):
            documents.append({
                "doc_id": f"{packet_id}-POA",
                "type": DOC_POA,
                "label": "Power of Attorney",
                "status": "pending_esign",
                "generated_at": now.isoformat(),
            })

        # ── Store packet metadata ──────────────────────────────────────────
        # Resolve bond_case_id from intake or bond_cases collection (policy Rule 1)
        bond_case_id = intake.get("bond_case_id") or data.get("bond_case_id")
        if not bond_case_id:
            # Try to look up by intake_id in bond_cases
            bond_cases_col = get_collection("bond_cases")
            bc = await bond_cases_col.find_one({"intake_id": intake_id}, {"bond_case_id": 1})
            if bc:
                bond_case_id = bc.get("bond_case_id")

        packet_doc = {
            "packet_id": packet_id,
            "intake_id": intake_id,
            "bond_case_id": bond_case_id,           # policy Rule 1
            "packet_type": packet_type,
            "template": template,
            "surety_id": template,                  # surety/template routing
            "status": "generated",
            "documents": documents,
            "defendant_name": intake.get("defendant_name", ""),
            "defendant_county": intake.get("defendant_county", ""),
            "defendant_booking_number": (
                intake.get("defendant_booking_number")
                or intake.get("defendant", {}).get("bookingNumber", "")
            ),
            "indemnitor_name": intake.get("indemnitor_name", ""),
            "indemnitor_email": (
                intake.get("indemnitor_email")
                or intake.get("indemnitor", {}).get("email", "")
            ),
            "indemnitor_phone": (
                intake.get("indemnitor_phone")
                or intake.get("indemnitor", {}).get("phone", "")
            ),
            "created_at": now,
            "updated_at": now,
            "delivered_via": None,
            "esign_provider": "docuseal",
            "docuseal_submission_id": None,         # populated on DocuSeal push
            "docuseal_status": None,
            "packet_version": 1,                    # policy Rule 3
            "voided": False,
        }

        packets_col = get_collection("paperwork_packets")
        await packets_col.insert_one(packet_doc)

        # ── Update intake record ───────────────────────────────────────────
        intake_col = get_collection("intake_queue")
        await intake_col.update_one(
            {"intake_id": intake_id},
            {"$set": {
                "paperwork_packet_id": packet_id,
                "paperwork_status": "generated",
                "updated_at": now,
            }},
        )

        logger.info("[paperwork] Packet %s generated for intake %s (bond_case_id=%s)",
                    packet_id, intake_id, bond_case_id or "not_yet_linked")
        return {
            "success": True,
            "packet_id": packet_id,
            "intake_id": intake_id,
            "bond_case_id": bond_case_id,
            "packet_type": packet_type,
            "documents": documents,
            "document_count": len(documents),
        }

    except Exception as exc:
        logger.exception("generate_packet error for intake %s", intake_id)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/paperwork/all
# Twenty CRM style: list all document packets across all cases with filters & stats
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.get("/paperwork/all")
async def list_all_packets(
    status: Optional[str] = None,
    surety: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
):
    """Return all paperwork packets across cases for Twenty CRM style document hub."""
    try:
        packets_col = get_collection("paperwork_packets")
        query: dict = {}

        if status and status != "all":
            query["$or"] = [
                {"status": status},
            ]
        if surety and surety != "all":
            query["surety_id"] = surety.lower()

        if search:
            rx = {"$regex": search, "$options": "i"}
            query["$or"] = [
                {"defendant_name": rx},
                {"indemnitor_name": rx},
                {"case_number": rx},
                {"booking_number": rx},
                {"packet_id": rx},
            ]

        cursor = packets_col.find(query, {"_id": 0}).sort("created_at", -1)
        packets = await cursor.to_list(length=limit)

        from datetime import date
        from dashboard.services.paperwork_signers import party_signers_from_packet

        for p in packets:
            for field in ("created_at", "updated_at", "delivered_at", "signed_at"):
                val = p.get(field)
                if isinstance(val, (datetime, date)):
                    p[field] = val.isoformat()
            p["parties"] = party_signers_from_packet(p)

        # Summary KPIs
        total = await packets_col.count_documents({})
        pending = await packets_col.count_documents({"status": {"$in": ["sent", "pending_signature", "partially_signed"]}})
        signed = await packets_col.count_documents({"status": {"$in": ["signed", "completed"]}})
        filed = await packets_col.count_documents({"drive_url": {"$exists": True, "$ne": None}})

        def _to_int(v):
            try:
                return int(v)
            except Exception:
                return 0

        return {
            "success": True,
            "packets": packets,
            "count": len(packets),
            "summary": {
                "total_packets": _to_int(total),
                "pending_signature": _to_int(pending),
                "signed_completed": _to_int(signed),
                "filed_to_drive": _to_int(filed),
            },
        }
    except Exception as exc:
        logger.exception("list_all_packets error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/paperwork/<packet_id>/hydration-audit
# Twenty CRM style: field hydration audit for 14-doc packet before dispatch
# ─────────────────────────────────────────────────────────────────────────────
# Static /paperwork/* routes must be declared before /paperwork/{packet_id}.
@paperwork_bp.get("/paperwork/sureties")
async def list_sureties():
    """Surety registry for the Write Bond picker.

    Active sureties (OSI, Palmetto) are selectable; listed-but-inactive
    carriers (Lexington National, Roche, Universal, Bankers) come back with
    ``selectable: false`` so the UI renders them greyed out. Every paperwork
    path still fails closed on inactive/unknown sureties server-side.
    """
    from dashboard.services.surety_entitlements import annotate_picker
    from dashboard.services.surety_registry import picker_options

    return {"success": True, "sureties": await annotate_picker(picker_options())}


@paperwork_bp.get("/paperwork/payment-links")
async def list_payment_links():
    """Resolved pay-by-card link per intake source (payment_links.py).

    Rule: a case's own SwipeSimple invoice link wins; Telegram → the
    Telegram link; every other source → the website link. Read-only.
    """
    from dashboard.services.payment_links import describe

    return {"success": True, "links": describe()}


@paperwork_bp.get("/paperwork/{packet_id}/hydration-audit")
async def get_packet_hydration_audit(packet_id: str):
    """Audit field hydration completeness for a paperwork packet."""
    try:
        packets_col = get_collection("paperwork_packets")
        packet = await packets_col.find_one(
            {"$or": [{"packet_id": packet_id}, {"booking_number": packet_id}]},
            {"_id": 0},
        )
        if not packet:
            return JSONResponse({"success": False, "error": "Packet not found"}, status_code=404)

        required_fields = [
            ("defendant_name", "Defendant Full Name"),
            ("defendant_dob", "Defendant Date of Birth"),
            ("defendant_address", "Defendant Address"),
            ("indemnitor_name", "Indemnitor Full Name"),
            ("indemnitor_phone", "Indemnitor Phone"),
            ("indemnitor_address", "Indemnitor Address"),
            ("case_number", "Case Number"),
            ("booking_number", "Booking Number"),
            ("bond_amount", "Bond Amount ($)"),
            ("surety_id", "Surety Selection (OSI/Palmetto)"),
            ("poa_number", "Power of Attorney (POA) Number"),
        ]

        fields_audit = []
        hydrated_count = 0

        for key, label in required_fields:
            val = packet.get(key)
            is_present = val is not None and str(val).strip() != "" and str(val).strip() != "None"
            if is_present:
                hydrated_count += 1
            fields_audit.append({
                "key": key,
                "label": label,
                "val": str(val) if is_present else None,
                "hydrated": is_present,
            })

        score = round((hydrated_count / len(required_fields)) * 100, 1)

        return {
            "success": True,
            "packet_id": packet.get("packet_id"),
            "booking_number": packet.get("booking_number"),
            "surety_id": packet.get("surety_id"),
            "status": packet.get("status"),
            "hydration_score": score,
            "hydrated_count": hydrated_count,
            "total_required": len(required_fields),
            "fields": fields_audit,
        }
    except Exception as exc:
        logger.exception("hydration_audit error for %s", packet_id)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/paperwork/<packet_id>
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.get("/paperwork/{packet_id}")
async def get_packet(packet_id: str):
    """Return packet metadata and document list."""
    try:
        packet = await _load_packet(packet_id)
        if not packet:
            return JSONResponse({"error": f"Packet {packet_id} not found"}, status_code=404)

        # Serialize datetimes
        from datetime import date
        for field in ("created_at", "updated_at"):
            val = packet.get(field)
            if isinstance(val, (datetime, date)):
                packet[field] = val.isoformat()

        from dashboard.services.paperwork_signers import party_signers_from_packet
        packet["parties"] = party_signers_from_packet(packet)
        return packet
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# POST /api/paperwork/<packet_id>/deliver
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.post("/paperwork/{packet_id}/deliver")
async def deliver_packet(request: Request, packet_id: str):
    """
    Deliver the paperwork packet via BlueBubbles iMessage.
    Sends a message with a magic link to the packet's signing page.
    Includes a geolocator link as required by project standards.
    """
    try:
        denied = _require_control_auth(request, allow_machine=False)
        if denied:
            return denied
        try:
            data = (await request.json()) or {}
        except Exception:
            data = {}
        custom_message = data.get("message", "")
        include_geo = data.get("include_geo", True)
        role = (data.get("role") or "").strip().lower()
        if not role:
            return JSONResponse({"error": "recipient_role_required"}, status_code=400)

        packet = await _load_packet(packet_id)
        if not packet:
            return JSONResponse({"error": f"Packet {packet_id} not found"}, status_code=404)

        from dashboard.services.paperwork_signers import party_signers_from_packet, normalize_role

        if packet.get("voided") or packet.get("status") in {"voided", "cancelled", "canceled"}:
            return JSONResponse({"error": "packet_not_deliverable"}, status_code=409)
        if str(packet.get("docuseal_status") or "").lower() != "sent":
            return JSONResponse({"error": "active_docuseal_submission_required"}, status_code=409)

        wanted_role = normalize_role(role)
        parties = party_signers_from_packet(packet)
        chosen = next(
            (party for party in parties if normalize_role(party.get("role")) == wanted_role),
            None,
        )
        if not chosen or not chosen.get("phone") or not chosen.get("sign_url"):
            return JSONResponse({"error": "bound_recipient_required"}, status_code=409)
        expected_phone = "".join(c for c in str(chosen.get("phone") or "") if c.isdigit())[-10:]
        requested_phone = "".join(c for c in str(data.get("phone") or "") if c.isdigit())[-10:]
        if requested_phone and requested_phone != expected_phone:
            return JSONResponse({"error": "recipient_binding_mismatch"}, status_code=403)
        if not expected_phone:
            return JSONResponse({"error": "bound_recipient_phone_required"}, status_code=409)

        defendant_name = packet.get("defendant_name", "your defendant")
        intake_id = packet.get("intake_id", "")
        party_role = wanted_role
        phone = expected_phone
        magic_link = str(chosen.get("sign_url") or "")

        # Build the message
        if custom_message:
            message = custom_message
        else:
            who = "your" if party_role == "defendant" else f"{defendant_name}'s"
            message = (
                f"Hi! Here is the Shamrock Bail Bonds paperwork for {who} bond.\n\n"
                f"Please review and sign here:\n{magic_link}\n\n"
                f"Questions? Call us: 239-332-2245\n"
                f"Shamrock Bail Bonds — Fort Myers, FL"
            )

        # NOTE: Geo-tracking links are not auto-appended to paperwork messages.
        # Use /api/tracking/<booking>/send-geo-link for explicit geo-link delivery.

        # Send via BlueBubbles (iMessage-first, universal bridge)
        bb = get_bb_client(phone)
        if not bb:
            return JSONResponse({"error": "BlueBubbles server not configured"}, status_code=503)
        chat_guid = f"any;-;{phone}"
        # Staff-triggered DocuSeal signing link (B3 BlueBubbles exception):
        # allowed unless THIS recipient opted out (STOP/TCPA gate in the BB client).
        result = await bb.send_text(chat_guid, message, purpose="docuseal_signing_link")
        sent_ok = bool(result and result.get("success"))
        if not sent_ok and (result or {}).get("blocked"):
            return JSONResponse(
                {
                    "success": False,
                    "blocked": True,
                    "error": (result or {}).get("reason") or "recipient_opted_out",
                    "reason": (result or {}).get("reason") or "recipient_opted_out",
                    "purpose": "docuseal_signing_link",
                    "message": (result or {}).get("message") or "Recipient opted out of texts.",
                    "packet_id": packet_id,
                    "role": party_role,
                },
                status_code=409,
            )
        if not sent_ok:
            return JSONResponse(
                {
                    "success": False,
                    "error": (result or {}).get("error") or "BlueBubbles send failed",
                    "packet_id": packet_id,
                    "role": party_role,
                },
                status_code=502,
            )

        now = datetime.now(timezone.utc)
        packets_col = get_collection("paperwork_packets")
        await packets_col.update_one(
            {"packet_id": packet_id},
            {"$set": {
                "delivered_via": "imessage",
                "delivered_at": now,
                "delivery": {
                    "channel": "imessage",
                    "recipient_role": party_role,
                    "result": "sent",
                    "actor": _actor_label(request),
                    "at": now,
                },
                "status": "delivered",
                "updated_at": now,
            }},
        )

        # Update intake
        intake_col = get_collection("intake_queue")
        await intake_col.update_one(
            {"intake_id": intake_id},
            {"$set": {"paperwork_status": "delivered", "updated_at": now}},
        )

        from dashboard.routers.helpers import mask_phone
        await get_collection("audit_events").insert_one({
            "event_type": "packet_manual_delivery",
            "packet_id": packet_id,
            "recipient_role": party_role,
            "channel": "imessage",
            "result": "sent",
            "actor": _actor_label(request),
            "timestamp": now,
        })
        logger.info("[paperwork] Packet %s delivered to bound role=%s", packet_id, party_role)
        return {
            "success": True,
            "packet_id": packet_id,
            "role": party_role,
            "channel": "imessage",
            "result": "sent",
        }

    except Exception as exc:
        logger.exception("deliver_packet error for %s", packet_id)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)



# ─────────────────────────────────────────────────────────────────────────────
# POST /api/paperwork/<packet_id>/void
# Void a packet (policy Rule 3 — no in-place mutation after send/sign).
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.post("/paperwork/{packet_id}/void")
async def void_packet(request: Request, packet_id: str):
    """
    Void a paperwork packet.

    Policy Rule 3: Once a packet has been sent or signed, it must be voided
    (not mutated). A new packet version should be created.

    Body:
      reason: (required) Human-readable reason for voiding.
      voided_by: (optional) Staff member name/ID.
    """
    try:
        data = (await request.json()) or {}
        reason = data.get("reason", "").strip()
        voided_by = data.get("voided_by", "staff")

        if not reason:
            return JSONResponse({"error": "reason is required to void a packet"}, status_code=400)

        packet = await _load_packet(packet_id)
        if not packet:
            return JSONResponse({"error": f"Packet {packet_id} not found"}, status_code=404)

        if packet.get("voided"):
            return JSONResponse({"error": "Packet is already voided", "packet_id": packet_id}, status_code=409)

        now = datetime.now(timezone.utc)
        packets_col = get_collection("paperwork_packets")
        await packets_col.update_one(
            {"packet_id": packet_id},
            {"$set": {
                "voided": True,
                "voided_at": now.isoformat(),
                "voided_by": voided_by,
                "void_reason": reason,
                "status": "voided",
                "updated_at": now,
            }},
        )

        # Log to audit_events
        audit_events = get_collection("audit_events")
        await audit_events.insert_one({
            "source": "paperwork_void",
            "event_type": "packet_voided",
            "packet_id": packet_id,
            "bond_case_id": packet.get("bond_case_id"),
            "reason": reason,
            "voided_by": voided_by,
            "timestamp": now.isoformat(),
        })

        logger.info("[paperwork] Packet %s voided by %s: %s", packet_id, voided_by, reason)
        return {
            "success": True,
            "packet_id": packet_id,
            "voided": True,
            "void_reason": reason,
            "voided_at": now.isoformat(),
        }

    except Exception as exc:
        logger.exception("void_packet error for %s", packet_id)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/paperwork/list/<intake_id>
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.get("/paperwork/list/{intake_id}")
async def list_packets(intake_id: str):
    """Return all paperwork packets for an intake record."""
    try:
        packets_col = get_collection("paperwork_packets")
        cursor = packets_col.find(
            {"intake_id": intake_id},
            {"_id": 0},
        ).sort("created_at", -1)
        packets = await cursor.to_list(length=50)

        for p in packets:
            for field in ("created_at", "updated_at", "delivered_at"):
                if hasattr(p.get(field), "isoformat"):
                    p[field] = p[field].isoformat()

        return {
            "success": True,
            "intake_id": intake_id,
            "packets": packets,
            "count": len(packets),
        }
    except Exception as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)











@paperwork_bp.post("/paperwork/packet/context")
async def packet_builder_context(request: Request):
    """Resolve adaptive case context (defendant + indemnitor + bond) for the modal."""
    try:
        body = (await request.json()) or {}
        from dashboard.services.packet_builder_service import (
            resolve_case_context,
            build_adaptive_field_map,
            hydration_score,
            apply_self_indemnitor,
            assemble_manifest,
            resolve_client_esign_provider,
            SMALL_BOND_MAX,
        )
        from dashboard.services.adobe_pdf_service import adobe_status

        ctx = await resolve_case_context(
            intake_id=body.get("intake_id"),
            match_id=body.get("match_id"),
            defendant_id=body.get("defendant_id"),
            booking_number=body.get("booking_number"),
            county=body.get("county"),
            bond_case_id=body.get("bond_case_id"),
            packet_id=body.get("packet_id"),
        )

        self_mode = bool(body.get("self_indemnitor"))
        if self_mode:
            pin = body.get("authorization_pin") or body.get("pin") or ""
            try:
                ctx = apply_self_indemnitor(ctx, pin)
            except PermissionError as pe:
                return JSONResponse({"success": False, "error": str(pe)}, status_code=403)

        fields = build_adaptive_field_map(ctx)
        audit = hydration_score(fields)

        # Load drag-drop rules
        rules_col = get_collection("paperwork_rules")
        rules_doc = await rules_col.find_one({"_id": "drag_drop_rules"}, {"_id": 0})
        categories = (rules_doc or {}).get("categories") or DEFAULT_DOC_RULES_CATEGORIES

        include_pp = bool(body.get("include_payment_plan", True))
        extra_keys = body.get("extra_doc_keys") or []
        manifest = assemble_manifest(
            categories,
            surety_id=ctx.get("surety_id") or "",
            include_payment_plan=include_pp,
            extra_catalog_keys=extra_keys,
            self_indemnitor=bool(ctx.get("self_indemnitor")),
        )

        # Per-client e-sign preference (not per PDF)
        client_provider = await resolve_client_esign_provider(
            preferred=body.get("provider"),
            indemnitor_id=ctx.get("indemnitor_id"),
            defendant_id=ctx.get("defendant_id"),
            bond_case_id=ctx.get("bond_case_id"),
        )
        ctx["esign_provider"] = client_provider
        astat = adobe_status()

        return {
            "success": True,
            "context": ctx,
            "fields": fields,
            "hydration": audit,
            "categories": categories,
            "manifest": manifest,
            "small_bond_max": SMALL_BOND_MAX,
            "esign_provider": client_provider,
            "providers": {
                "docuseal": bool(os.getenv("DOCUSEAL_API_KEY")),
                "adobe_pdf_services": astat["pdf_services"]["configured"],
            },
            "adobe": astat,
        }
    except Exception as exc:
        logger.exception("packet_builder_context error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


async def _finalize_auto_payment_link(packet_id: str, packet_doc: dict) -> dict:
    """Packet-finalize legacy payment-link auto send.

    Behind DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK (DEFAULT OFF; any enabled
    value — webhook-style or "all" — enables this path). Even when on, the
    service sends only with a staff-confirmed premium, else
    ``reason=premium_unconfirmed``. See legacy_payment_link_switch.
    """
    from dashboard.services.legacy_payment_link_switch import (
        legacy_payment_link_enabled,
    )

    if not legacy_payment_link_enabled():
        return {"skipped": True, "reason": "switch_off", "source": "packet_finalize"}
    from dashboard.services.packet_payment_link_service import (
        maybe_send_packet_payment_link,
    )

    return await maybe_send_packet_payment_link(
        packet_id=packet_id,
        packet_doc=packet_doc,
        source="packet_finalize",
    )


def _attestation_actor(request: Request) -> tuple[dict, str] | None:
    """Session user for an in-person ID attestation. Never the request body.

    Staff, admin, and god_admin may attest. A sub-agent may attest because
    Write Bond / paperwork is already open to that role. Recovery may not.
    """
    from dashboard.auth.pin_middleware import get_session_from_request
    from dashboard.auth.recovery_scope import STAFF_ROLES

    sess = get_session_from_request(request)
    if not sess or not sess.get("auth"):
        return None
    role = str(sess.get("role") or "")
    if role == "recovery" or role not in (set(STAFF_ROLES) | {"sub_agent"}):
        return None
    actor = str(sess.get("email") or sess.get("agent_name") or "").strip()
    if not actor:
        return None
    return sess, actor


@paperwork_bp.post("/paperwork/attest-id")
async def attest_indemnitor_id(request: Request):
    """Record a staff in-person ID check. Last 4 only. Session user only."""
    from dashboard.auth.pin_middleware import get_session_from_request
    from dashboard.services.identity_verification_service import (
        ATTESTATION_INVALID,
        ATTESTATION_NUMBER_REJECTED,
        record_staff_id_attestation,
    )

    sess = get_session_from_request(request)
    if not sess or not sess.get("auth"):
        return JSONResponse({"success": False, "error": "auth_required"}, status_code=401)
    allowed = _attestation_actor(request)
    if allowed is None:
        return JSONResponse({"success": False, "error": "staff_required"}, status_code=403)
    _sess, actor = allowed
    try:
        body = (await request.json()) or {}
    except Exception:
        return JSONResponse({"success": False, "error": ATTESTATION_INVALID}, status_code=422)
    if not isinstance(body, dict):
        return JSONResponse({"success": False, "error": ATTESTATION_INVALID}, status_code=422)
    try:
        result = await record_staff_id_attestation(actor, body)
    except Exception as exc:
        logger.warning("staff id attestation failed closed error_type=%s", type(exc).__name__)
        return JSONResponse({"success": False, "error": "attestation_write_failed"}, status_code=422)
    if not result.get("ok"):
        code = str(result.get("error") or ATTESTATION_INVALID)
        status = 422
        if code == ATTESTATION_NUMBER_REJECTED:
            status = 422
        return JSONResponse(
            {
                "success": False,
                "error": code,
                "message": (
                    "A full ID number was rejected. Send the last 4 only."
                    if code == ATTESTATION_NUMBER_REJECTED
                    else "ID attestation is missing a required field."
                ),
            },
            status_code=status,
        )
    return JSONResponse({"success": True, "attested": True, "action": result.get("action")})


@paperwork_bp.post("/paperwork/confirm-premium")
async def confirm_packet_premium(request: Request):
    """Staff confirms premium, down payment, and financed balance at Write Bond.

    The actor is the session user. A body ``premium_confirmed_by`` is ignored.
    """
    from dashboard.services.packet_payment_link_service import (
        PREMIUM_CONFIRMED_AT_FIELD,
        PREMIUM_CONFIRMED_BY_FIELD,
    )
    from dashboard.services.premium_confirmation_service import (
        PremiumConfirmationError,
        confirm_premium,
    )

    allowed = _attestation_actor(request)
    if allowed is None:
        from dashboard.auth.pin_middleware import get_session_from_request

        sess = get_session_from_request(request)
        if not sess or not sess.get("auth"):
            return JSONResponse({"success": False, "error": "auth_required"}, status_code=401)
        return JSONResponse({"success": False, "error": "staff_required"}, status_code=403)
    _sess, actor = allowed
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"success": False, "error": "invalid_body"}, status_code=400)
    if isinstance(body, dict):
        body = {
            key: value
            for key, value in body.items()
            if key not in {PREMIUM_CONFIRMED_BY_FIELD, "created_by", "actor", PREMIUM_CONFIRMED_AT_FIELD}
        }
    try:
        result = await confirm_premium(actor, body if isinstance(body, dict) else {})
    except PremiumConfirmationError as exc:
        return JSONResponse(
            {"success": False, "error": exc.error, "message": exc.message},
            status_code=exc.status,
        )
    except Exception as exc:
        logger.warning("confirm-premium failed closed error_type=%s", type(exc).__name__)
        return JSONResponse({"success": False, "error": "confirmation_failed"}, status_code=500)
    return JSONResponse({"success": True, **result})


@paperwork_bp.post("/paperwork/packet/finalize")
async def packet_builder_finalize(request: Request):
    """
    Finalize a case packet:
      - adaptive hydration from match/defendant/indemnitor
      - optional self-indemnitor (env `SELF_INDEMNITOR_PIN`)
      - assemble docs from drag-drop rules + extra catalog keys
      - attach extra uploaded PDFs
      - flatten into a single PDF only for previews/extra uploads when needed
      - send new e-sign packets to DocuSeal only
    """
    try:
        body = (await request.json()) or {}
        from dashboard.services.packet_builder_service import (
            resolve_case_context,
            build_adaptive_field_map,
            hydration_score,
            apply_self_indemnitor,
            assemble_manifest,
            decode_extra_uploads,
            flatten_pdf_bytes,
            send_via_adobe,
            resolve_client_esign_provider,
            save_client_esign_provider,
            template_slug_for_catalog_key,
            SMALL_BOND_MAX,
        )
        from dashboard.services.adobe_pdf_service import get_adobe_pdf_client
        from dashboard.services.staff_test_case import (
            StaffTestCaseError,
            apply_staff_test_contacts,
            audit_test_marker,
            prepare_staff_test_case,
            request_asks_for_test_case,
        )

        staff_test = None
        if request_asks_for_test_case(body):
            try:
                staff_test = await prepare_staff_test_case(request, body)
            except StaffTestCaseError as exc:
                return JSONResponse(
                    {"success": False, "error": exc.code, "message": str(exc)},
                    status_code=exc.status_code,
                )

        user = _session_agent(request)
        if staff_test is not None:
            # Synthetic TEST- case. Do not read or write a real arrest, match,
            # bond, or inventory power.
            ctx = staff_test.context
            _copy_session_agent(ctx, user)
        else:
            ctx = await resolve_case_context(
                intake_id=body.get("intake_id"),
                match_id=body.get("match_id"),
                defendant_id=body.get("defendant_id"),
                booking_number=body.get("booking_number"),
                county=body.get("county"),
                bond_case_id=body.get("bond_case_id"),
                packet_id=body.get("packet_id"),
            )
            _copy_session_agent(ctx, user)
            agent_surety_err = await _confirm_agent_packet_surety_for_finalize(request, body, ctx)
            if agent_surety_err is not None:
                return agent_surety_err

        # Office finalize binds the packet. Shannon's create/email route is the
        # only skip_bond_binding + pending_staff_match path; this handler does
        # not honor a skip flag. If the chain is not already validated, ensure
        # must succeed or finalize stops before DocuSeal and before insert.
        booking_for_chain = str(ctx.get("booking_number") or body.get("booking_number") or "").strip()
        chain_needs_ensure = staff_test is None and bool(
            booking_for_chain
            and (
                str(ctx.get("match_status") or "").lower() != "validated"
                or not ctx.get("bond_case_id")
                or not ctx.get("match_id")
            )
        )
        if chain_needs_ensure:
            from dashboard.services.staff_chain_service import ensure_match_bondcase
            try:
                chain_res = await ensure_match_bondcase(
                    booking_number=booking_for_chain,
                    surety_id=body.get("surety_id") or ctx.get("surety_id"),
                    case_number=body.get("case_number") or ctx.get("case_number"),
                    poa_numbers=body.get("poa_numbers") or ([body.get("poa_number")] if body.get("poa_number") else None),
                    poa_number=body.get("poa_number") or ctx.get("poa_number"),
                    indemnitor_name=body.get("indemnitor_name"),
                    indemnitor_email=body.get("indemnitor_email") or body.get("signer_email"),
                    indemnitor_phone=body.get("indemnitor_phone"),
                    bond_amount=body.get("bond_amount"),
                    premium=body.get("premium"),
                    packet_id=body.get("packet_id"),
                    charge_details=body.get("charge_details"),
                    actor_email=str(ctx.get("agent_name") or user.get("agent_name") or "staff_direct"),
                    source="inline_packet_finalize_ensure",
                )
            except Exception as chain_err:
                logger.warning(
                    "[packet_finalize] inline chain ensure failed closed booking=%s error_type=%s",
                    booking_for_chain,
                    type(chain_err).__name__,
                )
                return JSONResponse(
                    {
                        "success": False,
                        "error": "chain_ensure_failed",
                        "message": (
                            "Match/BondCase ensure failed. The packet was not created "
                            "and was not sent for signature."
                        ),
                        "bound": False,
                        "booking_number": booking_for_chain,
                    },
                    status_code=500,
                )
            if not chain_res.get("success"):
                try:
                    ensure_status = int(chain_res.get("status_code") or 400)
                except (TypeError, ValueError):
                    ensure_status = 400
                if ensure_status < 400:
                    ensure_status = 400
                logger.warning(
                    "[packet_finalize] inline chain ensure refused booking=%s error=%s",
                    booking_for_chain,
                    chain_res.get("error"),
                )
                return JSONResponse(
                    {
                        "success": False,
                        "error": chain_res.get("error") or "chain_ensure_failed",
                        "message": chain_res.get("message")
                        or "Match/BondCase ensure failed. The packet was not created.",
                        "bound": False,
                        "booking_number": booking_for_chain,
                    },
                    status_code=ensure_status,
                )
            if not chain_res.get("bond_case_id") or not chain_res.get("match_id"):
                return JSONResponse(
                    {
                        "success": False,
                        "error": "chain_ensure_incomplete",
                        "message": (
                            "Match/BondCase ensure did not return a bond case and match. "
                            "The packet was not created."
                        ),
                        "bound": False,
                        "booking_number": booking_for_chain,
                    },
                    status_code=409,
                )
            # Reload case context with newly ensured IDs. Keep the IDs from
            # ensure when the follow-up read is stale so finalize cannot
            # continue as if the chain were still unbound.
            ctx = await resolve_case_context(
                intake_id=body.get("intake_id"),
                match_id=chain_res.get("match_id"),
                defendant_id=chain_res.get("defendant_id"),
                booking_number=booking_for_chain,
                county=body.get("county") or ctx.get("county"),
                bond_case_id=chain_res.get("bond_case_id"),
                packet_id=body.get("packet_id"),
            )
            ctx["bond_case_id"] = ctx.get("bond_case_id") or chain_res.get("bond_case_id")
            ctx["match_id"] = ctx.get("match_id") or chain_res.get("match_id")
            ctx["defendant_id"] = ctx.get("defendant_id") or chain_res.get("defendant_id")
            ctx["indemnitor_id"] = ctx.get("indemnitor_id") or chain_res.get("indemnitor_id")
            if str(ctx.get("match_status") or "").lower() != "validated":
                ctx["match_status"] = "validated"
            _copy_session_agent(ctx, user)

        from dashboard.routers.helpers import reject_unless_write_book
        write_body = body
        if staff_test is not None:
            # A test smoke must not write a write-book override audit.
            write_body = {
                key: value
                for key, value in body.items()
                if key not in ("write_book_override", "write_book_override_reason")
            }
        blocked = await reject_unless_write_book(
            county=ctx.get("county") or body.get("county") or "",
            state=ctx.get("state") or body.get("state"),
            body=write_body,
            action="paperwork_finalize",
            entity_id=str(
                ctx.get("bond_case_id")
                or ctx.get("booking_number")
                or body.get("booking_number")
                or ""
            ),
            actor=str(ctx.get("agent_name") or user.get("agent_name") or "dashboard"),
        )
        if blocked:
            return blocked

        if body.get("self_indemnitor"):
            pin = body.get("authorization_pin") or body.get("pin") or ""
            try:
                ctx = apply_self_indemnitor(ctx, pin)
            except PermissionError as pe:
                return JSONResponse({"success": False, "error": str(pe)}, status_code=403)
            # Discretionary small-bond policy note (PIN already gates)
            if ctx.get("bond_amount") and ctx["bond_amount"] > SMALL_BOND_MAX:
                ctx["self_indemnitor_large_bond_override"] = True

        # E-sign provider is per-client (whole packet / all docs), not per PDF
        provider = await resolve_client_esign_provider(
            preferred=(body.get("provider") or "").lower().strip() or None,
            indemnitor_id=ctx.get("indemnitor_id") or body.get("indemnitor_id"),
            defendant_id=ctx.get("defendant_id") or body.get("defendant_id"),
            bond_case_id=ctx.get("bond_case_id") or body.get("bond_case_id"),
        )
        # DocuSeal-only for new packets (maps legacy preferences to docuseal)
        from dashboard.services.packet_builder_service import _normalize_esign_provider
        provider = _normalize_esign_provider(provider)

        # Persist preference when staff explicitly chose a provider in the UI.
        # Test cases do not write that preference onto a client record.
        if staff_test is None and body.get("provider") and body.get("save_esign_preference", True):
            try:
                await save_client_esign_provider(
                    provider=provider,
                    indemnitor_id=ctx.get("indemnitor_id"),
                    defendant_id=ctx.get("defendant_id"),
                    bond_case_id=ctx.get("bond_case_id"),
                )
            except Exception as pref_exc:
                logger.warning("save esign preference skipped: %s", pref_exc)

        # Packet-time changes to identity, contact, case, POA, or money create a
        # misdelivery/misbinding risk. Staff must correct and revalidate the CRM
        # record first; a signed packet is never a data-editing surface.
        overrides = body.get("field_overrides") or {}
        if isinstance(overrides, dict):
            protected_overrides = {
                "defendant_name", "defendant_dob", "defendant_phone", "defendant_email",
                "defendant_address", "indemnitor_name", "indemnitor_phone", "indemnitor_email",
                "indemnitor_address", "indemnitor_dob", "case_number", "booking_number",
                "poa_number", "bond_amount",
            }
            attempted_protected = sorted(
                key for key, value in overrides.items()
                if key in protected_overrides and value is not None and str(value).strip()
            )
            if attempted_protected:
                return JSONResponse(
                    {
                        "success": False,
                        "error": "packet_binding_override_blocked",
                        "message": (
                            "Update the validated CRM case record and complete the required review "
                            "before creating a DocuSeal packet; packet-time identity, recipient, "
                            "case, POA, and financial overrides are not permitted."
                        ),
                        "fields": attempted_protected,
                    },
                    status_code=409,
                )
        # Fail closed on surety BEFORE any document, POA, or template work.
        # A missing or unknown surety must never become OSI.
        from dashboard.services.surety_entitlements import SuretyEntitlementError, assert_entitled
        from dashboard.services.surety_registry import (
            UnsupportedSuretyError,
            require_surety,
        )
        try:
            finalize_surety = require_surety(body.get("surety_id") or ctx.get("surety_id"))
            await assert_entitled(finalize_surety)
        except SuretyEntitlementError as ent_exc:
            return JSONResponse(
                {
                    "success": False,
                    "error": ent_exc.code,
                    "message": "This agency is not enabled for that surety.",
                    "surety_id": body.get("surety_id") or ctx.get("surety_id"),
                },
                status_code=403,
            )
        except UnsupportedSuretyError as surety_exc:
            return JSONResponse(
                {
                    "success": False,
                    "error": surety_exc.code,
                    "message": str(surety_exc),
                    "surety_id": surety_exc.surety,
                },
                status_code=400,
            )

        fields = build_adaptive_field_map(ctx)
        audit = hydration_score(fields)

        rules_col = get_collection("paperwork_rules")
        rules_doc = await rules_col.find_one({"_id": "drag_drop_rules"}, {"_id": 0})
        categories = (rules_doc or {}).get("categories") or DEFAULT_DOC_RULES_CATEGORIES
        if isinstance(body.get("categories"), dict):
            # Per-case overrides from the modal drop zones
            categories = body["categories"]

        extra_keys = body.get("extra_doc_keys") or body.get("packet_doc_keys") or []
        manifest = assemble_manifest(
            categories,
            surety_id=finalize_surety,
            include_payment_plan=(
                False if staff_test is not None else bool(body.get("include_payment_plan", True))
            ),
            extra_catalog_keys=extra_keys,
            self_indemnitor=bool(ctx.get("self_indemnitor")),
        )

        extras = decode_extra_uploads(body.get("extra_uploads") or [])

        now = datetime.now(timezone.utc)
        if staff_test is not None:
            packet_id = staff_test.packet_id
        else:
            packet_id = body.get("packet_id") or f"PKT-{uuid.uuid4().hex[:10].upper()}"
        surety_id = finalize_surety

        # Build normalized bond/intake data for DocuSeal template prefill
        def_ = ctx.get("defendant") or {}
        ind = ctx.get("indemnitor") or {}
        intake_doc = {
            "intake_id": ctx.get("intake_id") or f"SYN-{uuid.uuid4().hex[:8]}",
            "defendant_name": def_.get("name") or "",
            "defendant_booking_number": ctx.get("booking_number") or "",
            "defendant_county": ctx.get("county") or "",
            "defendant_facility": ctx.get("facility") or "",
            "defendant_dob": def_.get("dob") or "",
            "case_number": ctx.get("case_number") or "",
            "bond_amount": ctx.get("bond_amount") or 0,
            "charges": ctx.get("charges") or "",
            "indemnitor_name": ind.get("name") or "",
            "indemnitor_phone": ind.get("phone") or "",
            "indemnitor_email": ind.get("email") or "",
            "poa_number": ctx.get("poa_number") or body.get("poa_number") or "",
            "surety_id": surety_id,
            "self_indemnitor": bool(ctx.get("self_indemnitor")),
            "defendant": {
                "name": def_.get("name"),
                "firstName": def_.get("first_name"),
                "lastName": def_.get("last_name"),
                "dob": def_.get("dob"),
                "phone": def_.get("phone"),
                "email": def_.get("email"),
                "address": def_.get("address"),
                "city": def_.get("city"),
                "state": def_.get("state"),
                "zip": def_.get("zip"),
                "dl": def_.get("dl"),
                "dlState": def_.get("dl_state"),
                "bookingNumber": ctx.get("booking_number"),
                "county": ctx.get("county"),
                "facility": ctx.get("facility"),
                "charges": ctx.get("charges"),
                "bondAmount": ctx.get("bond_amount"),
                "caseNumber": ctx.get("case_number"),
                "height": def_.get("height"),
                "weight": def_.get("weight"),
                "race": def_.get("race"),
                "sex": def_.get("sex"),
                "hair": def_.get("hair"),
                "eyes": def_.get("eyes"),
                "employer": def_.get("employer"),
            },
            "indemnitor": {
                "name": ind.get("name"),
                "firstName": ind.get("first_name"),
                "lastName": ind.get("last_name"),
                "dob": ind.get("dob"),
                "phone": ind.get("phone"),
                "email": ind.get("email"),
                "address": ind.get("address"),
                "city": ind.get("city"),
                "state": ind.get("state"),
                "zip": ind.get("zip"),
                "dl": ind.get("dl"),
                "dlState": ind.get("dl_state"),
                "ssn": ind.get("ssn"),
                "employer": ind.get("employer"),
                "relationship": ind.get("relationship") or ("Self" if ctx.get("self_indemnitor") else ""),
            },
        }

        bond_data: dict = {}
        charge_placement = None
        if provider == "docuseal":
            from dashboard.services.docuseal_service import (
                DocuSealPacketValidationError,
                build_bond_data_from_dashboard,
                validate_docuseal_packet_binding,
            )

            # Charge rows travel with the request. Bond amount and POA stay on
            # the resolved case context inside build_bond_data_from_dashboard.
            # Precedence: body charge_details, then stored arrest/BondCase rows
            # already on ctx, then the plain charges string. See charge_verbatim.py.
            charge_body = {}
            for charge_key in ("charge_details", "charge_list", "charges"):
                if charge_key in body:
                    charge_body[charge_key] = body.get(charge_key)
            bond_data = build_bond_data_from_dashboard(
                ctx=ctx,
                intake_doc=intake_doc,
                field_overrides={},
                body=charge_body,
                surety_id=surety_id,
                session=user,
            )
            if staff_test is not None:
                apply_staff_test_contacts(bond_data, staff_test.signer_email)
            from dashboard.services.identity_verification_service import (
                IndemnitorIdentityError,
                require_verified_indemnitors,
            )

            # Identity gate first. Binding is next and is unchanged.
            identity_flags = _identity_gate_flags(body, staff_test=staff_test)
            try:
                await require_verified_indemnitors(
                    bond_data=bond_data,
                    indemnitors=bond_data.get("indemnitors"),
                    bond_case_id=str(bond_data.get("bond_case_id") or ""),
                    booking_number=str(bond_data.get("booking_number") or ctx.get("booking_number") or ""),
                    packet_id=str(packet_id or ""),
                    **identity_flags,
                )
            except IndemnitorIdentityError as exc:
                return JSONResponse(
                    {
                        "success": False,
                        "error": exc.code,
                        "message": str(exc),
                        "issues": exc.issues,
                    },
                    status_code=422,
                )
            try:
                validate_docuseal_packet_binding(
                    packet_id=packet_id,
                    bond_data=bond_data,
                    indemnitors=bond_data.get("indemnitors"),
                    include_defendant=bool(body.get("include_defendant", True)),
                )
            except DocuSealPacketValidationError as exc:
                return JSONResponse(
                    {
                        "success": False,
                        "error": "docuseal_packet_binding_invalid",
                        "message": str(exc),
                    },
                    status_code=422,
                )

            from dashboard.services.bond_packet_start import poa_assignment_block

            if staff_test is not None:
                poa_doc = staff_test.poa_record
            else:
                poa_doc = await get_collection("poa_inventory").find_one(
                    {
                        "poa_number": bond_data["poa_number"],
                        "surety_id": bond_data["surety_id"],
                        "status": {"$in": ["assigned", "used"]},
                    },
                    {"_id": 0, "max_bond_value": 1},
                )
            poa_block = poa_assignment_block(poa_doc, bond_data)
            if poa_block:
                return JSONResponse(
                    {
                        "success": False,
                        "error": poa_block[0],
                        "message": poa_block[1],
                    },
                    status_code=422,
                )

            from dashboard.services.charge_verbatim import (
                ChargeCapacityError,
                capacity_error_body,
                fit_charges_for_template,
                resolve_verbatim_charge_rows,
            )

            # Identity and POA are already decided. A template that cannot
            # print every charge fails here, before a submission is created.
            try:
                charge_placement = fit_charges_for_template(
                    resolve_verbatim_charge_rows(bond_data),
                    surety_id=surety_id,
                    template="docuseal",
                )
            except ChargeCapacityError as exc:
                return JSONResponse(capacity_error_body(exc), status_code=422)
            bond_data["_charge_layout_notes"] = list(charge_placement.layout_notes)

            from dashboard.services.paperwork_preflight import (
                HARD_FINALIZE_BLOCK_CODES,
                evaluate_paperwork_preflight,
            )

            arrest_doc_for_preflight = None
            if staff_test is None and booking_for_chain:
                try:
                    arrest_doc_for_preflight = await get_collection("arrests").find_one(
                        {"booking_number": booking_for_chain},
                        {"_id": 0, "charges": 1, "charge_details": 1, "charge_list": 1, "extra": 1},
                    )
                except Exception:
                    arrest_doc_for_preflight = None

            preflight_report = evaluate_paperwork_preflight(
                bond_data=bond_data,
                arrest_doc=arrest_doc_for_preflight,
                poa_doc=poa_doc,
                surety_id=surety_id,
                include_defendant=bool(body.get("include_defendant", True)),
                self_indemnitor=bool(ctx.get("self_indemnitor")),
                template="docuseal",
            )
            enforced_codes = set(HARD_FINALIZE_BLOCK_CODES)
            if staff_test is not None and not identity_flags.get("enforce_identity"):
                # Synthetic TEST-/PKT-TEST- staff smoke fixtures reuse placeholder DL
                # stubs unless enforce_identity=True is explicitly requested.
                enforced_codes -= {"identity_dl_collision", "identity_person_collision"}
            hard_blocks = [
                issue for issue in preflight_report.get("blocking_issues", [])
                if issue.get("code") in enforced_codes
            ]
            if hard_blocks:
                return JSONResponse(
                    {
                        "success": False,
                        "error": "paperwork_preflight_failed",
                        "message": hard_blocks[0]["message"],
                        "preflight": preflight_report,
                    },
                    status_code=422,
                )
        else:
            preflight_report = None

        # Fill + flatten via Adobe PDF Services (combine/compress) with local fallback.
        # DocuSeal uses its two live templates — skip heavy stitch/flatten unless staff
        # forces it (force_flatten) or uploaded extras require a preview archive.
        flat_bytes = b""
        flat_b64 = ""
        adobe_pdf_meta: dict = {}
        need_flatten = (
            provider == "none"
            or bool(body.get("force_flatten") or body.get("flatten"))
            or bool(extras)
        )
        if not need_flatten and provider == "docuseal":
            adobe_pdf_meta = {
                "skipped": True,
                "reason": "docuseal_uses_template_prefill_not_local_stitch",
            }
        else:
            try:
                pdf_parts = []
                part_names = []
                try:
                    from dashboard.paperwork_pdf_service import generate_full_packet
                    stitched = generate_full_packet(intake_doc, surety=surety_id)
                    if isinstance(stitched, (bytes, bytearray)) and stitched:
                        pdf_parts.append(bytes(stitched))
                        part_names.append("core-packet.pdf")
                except Exception as stitch_exc:
                    logger.debug("local stitch unavailable: %s", stitch_exc)
                for ex in extras:
                    fname = (ex.get("filename") or "").lower()
                    ctype = (ex.get("content_type") or "").lower()
                    if fname.endswith(".pdf") or "pdf" in ctype:
                        pdf_parts.append(ex["bytes"])
                        part_names.append(ex.get("filename") or "extra.pdf")

                if pdf_parts:
                    adobe_pdf = get_adobe_pdf_client()
                    if adobe_pdf.configured:
                        def _opt_bool(key):
                            if key not in body:
                                return None
                            return bool(body.get(key))

                        built = await adobe_pdf.build_flattened_packet(
                            pdf_parts,
                            field_map=fields,
                            names=part_names,
                            autotag=_opt_bool("autotag"),
                            autotag_report=_opt_bool("autotag_report"),
                            autotag_shift_headings=_opt_bool("autotag_shift_headings"),
                        )
                        adobe_pdf_meta = {
                            k: v for k, v in built.items() if k != "pdf_bytes"
                        }
                        if built.get("success") and built.get("pdf_bytes"):
                            flat_bytes = built["pdf_bytes"]
                        else:
                            flat_bytes = flatten_pdf_bytes(pdf_parts)
                            adobe_pdf_meta["fallback"] = "local_flatten"
                            adobe_pdf_meta["adobe_error"] = built.get("error")
                    else:
                        filled_parts = []
                        for part in pdf_parts:
                            blob, _meta = await adobe_pdf.fill_and_flatten_local_first(part, fields)
                            filled_parts.append(blob or part)
                        flat_bytes = flatten_pdf_bytes(filled_parts)
                        adobe_pdf_meta = {"adobe_pdf_configured": False, "engine": "local"}
            except Exception as flat_exc:
                logger.warning("flatten failed: %s", flat_exc)
                adobe_pdf_meta = {"error": str(flat_exc)}

        if flat_bytes:
            import base64 as _b64
            flat_b64 = _b64.b64encode(flat_bytes).decode("ascii")

        send_results: dict = {}
        docuseal_result: dict = {}
        status = "finalized"
        signing_link = ""

        # ── DocuSeal (default / self-hosted OSS) ──
        if provider == "docuseal":
            try:
                from dashboard.services.bond_packet_start import (
                    BondPacketStartError,
                    start_indemnitor_bond_packet,
                )
                from dashboard.services.charge_verbatim import ChargeCapacityError

                # Tenant stays shamrock until request tenancy chooses it.
                # The body is not a tenant source.
                started = await start_indemnitor_bond_packet(
                    packet_id=packet_id,
                    surety_id=surety_id,
                    bond_data=bond_data,
                    indemnitors=bond_data.get("indemnitors"),
                    send_email=(
                        False if staff_test is not None else bool(body.get("send_email", False))
                    ),
                    include_defendant=bool(body.get("include_defendant", True)),
                    poa_record=poa_doc,
                    session=user,
                    **identity_flags,
                )
            except ChargeCapacityError as exc:
                from dashboard.services.charge_verbatim import capacity_error_body

                return JSONResponse(capacity_error_body(exc), status_code=422)
            except BondPacketStartError as exc:
                if exc.code == "docuseal_not_configured":
                    send_results["docuseal"] = {
                        "success": False,
                        "error": "docuseal_not_configured",
                        "hint": "Set DOCUSEAL_URL + DOCUSEAL_API_KEY after admin login",
                    }
                elif exc.code == "template_unavailable":
                    send_results["docuseal"] = {
                        "success": False,
                        "error": "template_id_required",
                        "hint": (
                            "Set DOCUSEAL_TEMPLATE_ID_OSI and DOCUSEAL_TEMPLATE_ID_PALMETTO "
                            "for the two live DocuSeal templates"
                        ),
                    }
                else:
                    logger.warning(
                        "DocuSeal packet start refused for packet %s code=%s",
                        packet_id,
                        exc.code,
                    )
                    return JSONResponse(
                        {
                            "success": False,
                            "error": exc.code,
                            "message": str(exc),
                            "packet_id": packet_id,
                        },
                        status_code=422,
                    )
            except Exception as ds_exc:
                logger.exception("DocuSeal finalize failed for packet %s", packet_id)
                send_results["docuseal"] = {"success": False, "error": str(ds_exc)[:400]}
                return JSONResponse(
                    {
                        "success": False,
                        "error": f"DocuSeal failed: {ds_exc}",
                        "packet_id": packet_id,
                        "send_results": send_results,
                    },
                    status_code=502,
                )
            else:
                docuseal_result = started["submission"]
                template_id = started["template_id"]
                from dashboard.services.paperwork_signers import (
                    party_signers_from_submitters,
                    pick_party,
                )

                parties = party_signers_from_submitters(
                    docuseal_result.get("submitters") or [],
                    packet_id=packet_id,
                    indemnitor_name=ind.get("name") or "",
                    defendant_name=def_.get("name") or "",
                    indemnitor_phone=ind.get("phone") or "",
                    defendant_phone=def_.get("phone") or "",
                )
                links = [p.get("share_url") or p.get("sign_url") for p in parties if p.get("sign_url")]
                signing_link = (pick_party(parties, role="indemnitor") or {}).get("share_url") or (
                    links[0] if links else ""
                )
                status = "pending_signature"
                send_results["docuseal"] = {
                    "success": True,
                    "submission_id": docuseal_result.get("submission_id"),
                    "template_id": template_id,
                    "submitters": docuseal_result.get("submitters"),
                    "signing_link": signing_link,
                    "sign_links": links,
                    "parties": parties,
                }

        # SignNow and Adobe Sign are retired for new paperwork packets.

        # Persist packet
        packet_doc = {
            "packet_id": packet_id,
            "intake_id": intake_doc.get("intake_id"),
            "bond_case_id": ctx.get("bond_case_id"),
            "match_id": ctx.get("match_id"),
            "defendant_id": ctx.get("defendant_id"),
            "indemnitor_id": ctx.get("indemnitor_id"),
            "packet_type": "adaptive_builder",
            "template": surety_id,
            "surety_id": surety_id,
            "status": status,
            "manifest": manifest,
            "documents": [
                {
                    "doc_id": f"{packet_id}-{i:02d}",
                    "catalog_key": d.get("catalog_key"),
                    "template_slug": d.get("template_slug"),
                    "label": d.get("label"),
                    "print_only": d.get("print_only"),
                    "status": "included",
                }
                for i, d in enumerate(manifest, 1)
            ],
            "extra_uploads": [
                {"filename": e["filename"], "size": e["size"], "content_type": e["content_type"]}
                for e in extras
            ],
            "flattened": bool(flat_bytes),
            "adobe_pdf_meta": adobe_pdf_meta,
            "flattened_size": len(flat_bytes) if flat_bytes else 0,
            "defendant_name": def_.get("name") or "",
            "defendant_dob": def_.get("dob") or "",
            "defendant_address": def_.get("address") or "",
            "indemnitor_name": ind.get("name") or "",
            "indemnitor_phone": ind.get("phone") or "",
            "indemnitor_email": ind.get("email") or "",
            "indemnitor_address": ind.get("address") or "",
            "case_number": ctx.get("case_number") or "",
            "booking_number": ctx.get("booking_number") or "",
            "bond_amount": ctx.get("bond_amount") or 0,
            "premium_amount": ctx.get("premium_amount") or 0,
            "poa_number": ctx.get("poa_number") or body.get("poa_number") or "",
            "self_indemnitor": bool(ctx.get("self_indemnitor")),
            "charge_layout_notes": list(getattr(charge_placement, "layout_notes", []) or []),
            "hydration_score": audit.get("hydration_score"),
            "field_map_keys": list(fields.keys())[:80],
            "send_results": send_results,
            "esign_provider": provider,
            "docuseal_submission_id": (docuseal_result or {}).get("submission_id"),
            "docuseal_template_id": (send_results.get("docuseal") or {}).get("template_id"),
            "docuseal_submitters": (docuseal_result or {}).get("submitters") or [],
            "parties": (send_results.get("docuseal") or {}).get("parties") or [],
            "defendant_phone": def_.get("phone") or "",
            "docuseal_status": "sent" if (docuseal_result or {}).get("submission_id") else None,
            "docuseal_sent_at": now.isoformat() if (docuseal_result or {}).get("submission_id") else None,
            "signing_link": signing_link,
            "provider": provider,
            "created_at": now,
            "updated_at": now,
            "packet_version": 1,
            "voided": False,
        }
        collateral_warnings = []
        if isinstance(docuseal_result, dict):
            for warning in docuseal_result.get("warnings") or []:
                if not isinstance(warning, dict) or not warning.get("code"):
                    continue
                collateral_warnings.append({
                    "code": str(warning.get("code") or ""),
                    "message": str(warning.get("message") or ""),
                })
        packet_doc["warnings"] = collateral_warnings
        if collateral_warnings:
            packet_doc["layout_notes"] = list(collateral_warnings)
        if staff_test is not None:
            apply_staff_test_contacts(packet_doc, staff_test.signer_email)
            packet_doc["is_test"] = True
            packet_doc["test_case"] = True
            packet_doc["real_power_consumed"] = False

        packets_col = get_collection("paperwork_packets")
        existing = await packets_col.find_one({"packet_id": packet_id})
        if existing:
            return JSONResponse(
                {
                    "success": False,
                    "error": "packet_id_already_exists",
                    "message": (
                        "Existing packets are immutable. Void the prior packet with an audit reason "
                        "and create a new packet ID for any corrected or replacement DocuSeal packet."
                    ),
                },
                status_code=409,
            )
        await packets_col.insert_one(packet_doc)

        # Narrow, explicit exception: first-time DocuSeal link delivery may be
        # automated only after the immutable packet exists.  The service is
        # disabled by default and refuses anything other than DocuSeal-bound,
        # pending signers with an approved recipient-specific template.
        # Staff test cases never call it.
        auto_delivery: dict = {}
        if staff_test is not None:
            auto_delivery = {
                "automation": "docuseal_initial_delivery",
                "state": "skipped",
                "reason": "staff_test_case",
                "recipients": [],
            }
            await packets_col.update_one(
                {"packet_id": packet_id},
                {"$set": {"auto_delivery": auto_delivery, "updated_at": datetime.now(timezone.utc)}},
            )
        else:
            try:
                from dashboard.services.automation_config import get_automation_config
                from dashboard.services.docuseal_initial_delivery import (
                    AUTOMATION_KEY as DOCUSEAL_INITIAL_DELIVERY_KEY,
                    deliver_initial_docuseal_links,
                )

                auto_delivery_config = await get_automation_config(get_db())
                auto_delivery = await deliver_initial_docuseal_links(
                    packet=packet_doc,
                    config=auto_delivery_config.get(DOCUSEAL_INITIAL_DELIVERY_KEY) or {},
                )
                await packets_col.update_one(
                    {"packet_id": packet_id},
                    {"$set": {"auto_delivery": auto_delivery, "updated_at": datetime.now(timezone.utc)}},
                )
            except Exception:
                logger.exception("DocuSeal initial delivery evaluation failed for packet %s", packet_id)
                auto_delivery = {
                    "automation": "docuseal_initial_delivery",
                    "state": "blocked",
                    "reason": "delivery_evaluation_failed",
                    "recipients": [],
                }
                await packets_col.update_one(
                    {"packet_id": packet_id},
                    {"$set": {"auto_delivery": auto_delivery, "updated_at": datetime.now(timezone.utc)}},
                )

        # Auto-send SwipeSimple payment link with premium in message copy.
        # Behind the SAME owner switch as DocuSeal completion
        # (DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK, DEFAULT OFF — any enabled
        # value enables this path). Even when on, the service sends ONLY with a
        # staff-confirmed premium (premium_confirmed_*) → else premium_unconfirmed.
        # Soft-fail: never blocks packet creation.
        payment_link_dispatch: dict = {}
        if staff_test is not None:
            payment_link_dispatch = {
                "skipped": True,
                "reason": "staff_test_case",
                "source": "packet_finalize",
            }
            await packets_col.update_one(
                {"packet_id": packet_id},
                {
                    "$set": {
                        "payment_link_auto_dispatch": {
                            "skipped": True,
                            "reason": "staff_test_case",
                            "delivered": False,
                            "amount": 0,
                            "source": "packet_finalize",
                        },
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
        else:
            try:
                payment_link_dispatch = await _finalize_auto_payment_link(packet_id, packet_doc)
                if payment_link_dispatch:
                    await packets_col.update_one(
                        {"packet_id": packet_id},
                        {
                            "$set": {
                                "payment_link_auto_dispatch": {
                                    "skipped": payment_link_dispatch.get("skipped"),
                                    "reason": payment_link_dispatch.get("reason"),
                                    "delivered": payment_link_dispatch.get("delivered"),
                                    "amount": payment_link_dispatch.get("amount"),
                                    "source": "packet_finalize",
                                },
                                "updated_at": datetime.now(timezone.utc),
                            }
                        },
                    )
            except Exception:
                logger.exception(
                    "Auto payment-link dispatch failed for packet %s (non-fatal)", packet_id
                )
                payment_link_dispatch = {"success": False, "error": "dispatch_exception"}

        # Soft audit event
        try:
            audit_doc = {
                "Event_ID": str(uuid.uuid4()),
                "event_type": "packet_finalized",
                "packet_id": packet_id,
                "provider": provider,
                "self_indemnitor": bool(ctx.get("self_indemnitor")),
                "hydration_score": audit.get("hydration_score"),
                "auto_delivery_state": auto_delivery.get("state"),
                "auto_delivery_sent_count": auto_delivery.get("sent_count", 0),
                "actor": "packet_builder",
                "timestamp": now,
            }
            if staff_test is not None:
                audit_doc.update(
                    audit_test_marker(
                        packet_id,
                        booking_number=str(ctx.get("booking_number") or ""),
                    )
                )
                audit_doc["actor"] = staff_test.actor or "packet_builder"
            await get_collection("audit_events").insert_one(audit_doc)
        except Exception:
            pass

        response = {
            "success": True,
            "packet_id": packet_id,
            "status": status,
            "provider": provider,
            "hydration": audit,
            "manifest": manifest,
            "self_indemnitor": bool(ctx.get("self_indemnitor")),
            "signing_link": signing_link,
            "parties": (send_results.get("docuseal") or {}).get("parties") or [],
            "auto_delivery": auto_delivery,
            "send_results": send_results,
            "flattened": bool(flat_bytes),
            "adobe_pdf_meta": adobe_pdf_meta,
            "esign_provider": provider,
            "flattened_preview_b64": flat_b64[:200] + "…" if flat_b64 and len(flat_b64) > 200 else flat_b64,
            "warnings": collateral_warnings,
            "preflight": preflight_report,
            "context_summary": {
                "defendant_name": def_.get("name"),
                "indemnitor_name": ind.get("name"),
                "bond_amount": ctx.get("bond_amount"),
                "surety_id": surety_id,
                "match_status": ctx.get("match_status"),
                "sources": ctx.get("sources"),
            },
        }
        if staff_test is not None:
            response["is_test"] = True
            response["test_case"] = True
            response["signer_email"] = staff_test.signer_email
            response["real_power_consumed"] = False
        return response
    except Exception as exc:
        logger.exception("packet_builder_finalize error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.get("/paperwork/adobe/status")
async def paperwork_adobe_status():
    """Report Adobe PDF Services + Acrobat Sign configuration status (no secrets)."""
    try:
        from dashboard.services.adobe_pdf_service import adobe_status, get_adobe_pdf_client
        status = adobe_status()
        # Live token probe when configured
        pdf = get_adobe_pdf_client()
        if pdf.configured:
            try:
                await pdf.get_access_token()
                status["pdf_services"]["token_ok"] = True
            except Exception as exc:
                status["pdf_services"]["token_ok"] = False
                status["pdf_services"]["token_error"] = str(exc)[:200]
        return {"success": True, **status}
    except Exception as exc:
        logger.exception("adobe status error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.post("/paperwork/client/esign-provider")
async def set_client_esign_provider(request: Request):
    """
    Set e-sign provider for a client (indemnitor / defendant / bond).
    Applies to the whole packet — not per PDF.
    Body: { provider: docuseal|none, indemnitor_id?, defendant_id?, bond_case_id? }
    """
    try:
        body = (await request.json()) or {}
        from dashboard.services.packet_builder_service import save_client_esign_provider
        result = await save_client_esign_provider(
            provider=body.get("provider") or "",
            indemnitor_id=body.get("indemnitor_id"),
            defendant_id=body.get("defendant_id"),
            bond_case_id=body.get("bond_case_id"),
        )
        if not result.get("updated"):
            return JSONResponse(
                {"success": False, "error": "No matching client records updated (need indemnitor_id, defendant_id, or bond_case_id)"},
                status_code=404,
            )
        return {"success": True, **result}
    except ValueError as ve:
        return JSONResponse({"success": False, "error": str(ve)}, status_code=400)
    except Exception as exc:
        logger.exception("set_client_esign_provider error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.post("/paperwork/pdf-to-markdown")
async def paperwork_pdf_to_markdown(request: Request):
    """
    Convert a PDF to LLM-friendly Markdown via Adobe PDF Services.

    Docs: https://developer.adobe.com/document-services/docs/overview/pdf-services-api/howtos/pdf-to-markdown-api

    Body (one of):
      - pdf_b64: base64 (or data URL) of PDF bytes
      - packet_id: load flattened packet if stored (best-effort)
      - text/plain not supported — PDF only

    Optional:
      - bake_forms: bool (default true) — bake AcroForm fields first (API rejects fillable forms)
      - store: bool — save markdown onto paperwork_packets when packet_id given
    """
    try:
        body = (await request.json()) or {}
        from dashboard.services.adobe_pdf_service import get_adobe_pdf_client
        import base64 as _b64

        pdf_bytes = b""
        packet_id = (body.get("packet_id") or "").strip()

        raw_b64 = body.get("pdf_b64") or body.get("data_b64") or body.get("data") or ""
        if raw_b64:
            if isinstance(raw_b64, str) and "," in raw_b64 and raw_b64.strip().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                pdf_bytes = _b64.b64decode(raw_b64)
            except Exception:
                return JSONResponse({"success": False, "error": "invalid pdf_b64"}, status_code=400)

        if not pdf_bytes and packet_id:
            # Best-effort: regenerate from blank stitch if we don't store blobs
            pkt = await get_collection("paperwork_packets").find_one(
                {"packet_id": packet_id}, {"_id": 0}
            )
            if not pkt:
                return JSONResponse({"success": False, "error": "packet not found"}, status_code=404)
            # If prior markdown stored, return it
            if pkt.get("markdown") and body.get("force") is not True:
                return {
                    "success": True,
                    "packet_id": packet_id,
                    "markdown": pkt.get("markdown"),
                    "cached": True,
                    "engine": pkt.get("markdown_engine") or "cached",
                }
            return JSONResponse(
                {
                    "success": False,
                    "error": (
                        "No PDF bytes available for this packet. "
                        "Pass pdf_b64, or finalize a packet that produces a flattened PDF first."
                    ),
                },
                status_code=400,
            )

        if not pdf_bytes:
            return JSONResponse(
                {"success": False, "error": "pdf_b64 (or regenerable packet_id) required"},
                status_code=400,
            )

        client = get_adobe_pdf_client()
        result = await client.pdf_to_markdown(
            pdf_bytes,
            bake_forms=bool(body.get("bake_forms", True)),
        )
        if not result.get("success"):
            return JSONResponse(result, status_code=502)

        if packet_id and body.get("store", True):
            try:
                await get_collection("paperwork_packets").update_one(
                    {"packet_id": packet_id},
                    {
                        "$set": {
                            "markdown": result.get("markdown"),
                            "markdown_engine": result.get("engine"),
                            "markdown_size": result.get("size"),
                            "markdown_at": datetime.now(timezone.utc),
                        }
                    },
                )
            except Exception as exc:
                logger.warning("store markdown failed: %s", exc)

        return {
            "success": True,
            "packet_id": packet_id or None,
            "markdown": result.get("markdown"),
            "size": result.get("size"),
            "engine": result.get("engine"),
            "preflight": result.get("preflight"),
            "docs": result.get("docs"),
        }
    except Exception as exc:
        logger.exception("pdf-to-markdown error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.post("/paperwork/pdf-extract")
async def paperwork_pdf_extract(request: Request):
    """
    PDF Extract API — structured JSON (text + tables).
    https://developer.adobe.com/document-services/docs/overview/pdf-extract-api/
    Body: { "pdf_b64": "..." }
    """
    try:
        body = (await request.json()) or {}
        from dashboard.services.adobe_pdf_service import get_adobe_pdf_client
        import base64 as _b64
        raw_b64 = body.get("pdf_b64") or body.get("data_b64") or body.get("data") or ""
        if not raw_b64:
            return JSONResponse({"success": False, "error": "pdf_b64 required"}, status_code=400)
        if isinstance(raw_b64, str) and "," in raw_b64 and raw_b64.strip().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            pdf_bytes = _b64.b64decode(raw_b64)
        except Exception:
            return JSONResponse({"success": False, "error": "invalid pdf_b64"}, status_code=400)
        result = await get_adobe_pdf_client().extract_pdf(
            pdf_bytes,
            extract_text=bool(body.get("extract_text", True)),
            extract_tables=bool(body.get("extract_tables", True)),
            table_xlsx=bool(body.get("table_xlsx", True)),
            styling_info=bool(body.get("styling_info", False)),
            add_char_info=bool(body.get("add_char_info", False)),
            extract_figure_renditions=bool(body.get("extract_figure_renditions", False)),
        )
        status = 200 if result.get("success") else 502
        return JSONResponse(result, status_code=status)
    except Exception as exc:
        logger.exception("pdf-extract error")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ─────────────────────────────────────────────────────────────────────────────
# DocuSeal (self-hosted e-sign) — S1 service surface
# ─────────────────────────────────────────────────────────────────────────────

@paperwork_bp.get("/paperwork/docuseal/health")
async def docuseal_health(surety_id: str = "osi"):
    """Connectivity + OSI/Palmetto template readiness for dashboard prefill."""
    from dashboard.services.docuseal_service import get_docuseal_service, readiness_report

    svc = get_docuseal_service()
    result = await svc.health()
    ready = readiness_report(surety_id=(surety_id or "osi").lower())
    result["readiness"] = ready
    # Prefill preview only needs API key + template id (bond names checked at send)
    result["ready_to_prefill"] = bool(ready.get("configured") and ready.get("template_ready"))
    result["infra_ready"] = bool(svc.is_configured and ready.get("template_ready"))
    code = 200 if result.get("ok") or not result.get("configured") else 502
    if not result.get("configured"):
        code = 503
    return JSONResponse(result, status_code=code)


@paperwork_bp.post("/paperwork/hydrate-from-booking")
async def hydrate_from_booking(request: Request):
    """Lee-first: pull county booking facts into the surety packet map.

    Does not send DocuSeal and does not require a POA. POA stays staff-editable
    until clerk_bond_posted is set.
    """
    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}
    booking = str(body.get("booking_number") or body.get("booking") or "").strip()
    if not booking:
        return JSONResponse({"success": False, "error": "booking_number is required"}, status_code=400)

    from dashboard.services.packet_builder_service import (
        resolve_case_context,
        build_adaptive_field_map,
        hydration_score,
        is_lee_county,
        lee_clerk_search_url,
    )
    from dashboard.services.docuseal_service import (
        DocuSealService,
        attach_schedule_payment_sources,
        build_bond_data_from_dashboard,
        resolve_template_id_for_surety,
    )

    county = str(body.get("county") or "").strip()
    state = str(body.get("state") or "").strip()
    ctx = await resolve_case_context(
        booking_number=booking,
        county=county,
        state=state,
        defendant_id=body.get("defendant_id"),
        intake_id=body.get("intake_id"),
        bond_case_id=body.get("bond_case_id"),
        packet_id=body.get("packet_id"),
    )
    sources = ctx.get("sources") or []
    if "arrest_ambiguous" in sources:
        return JSONResponse(
            {
                "success": False,
                "error": "Multiple arrest records match this booking — will not hydrate",
                "code": "ambiguous_identity",
            },
            status_code=409,
        )
    def_name = ((ctx.get("defendant") or {}).get("name") or "").strip()
    if not def_name:
        return JSONResponse(
            {
                "success": False,
                "error": "No defendant identity found for this booking — will not invent fields",
                "code": "missing_identity",
            },
            status_code=404,
        )
    # Hydrate is surety-agnostic: a missing surety is fine (staff pick it
    # next), but an unknown surety fails closed instead of becoming OSI.
    from dashboard.services.surety_registry import normalize_surety, is_supported_surety
    surety_id = normalize_surety(body.get("surety_id") or ctx.get("surety_id"))
    if surety_id and not is_supported_surety(surety_id):
        return JSONResponse(
            {
                "success": False,
                "error": f"Surety '{surety_id}' is not supported for paperwork",
                "code": "unsupported_surety",
            },
            status_code=400,
        )
    if surety_id:
        from dashboard.services.surety_entitlements import entitlement_denial

        denied = await entitlement_denial(surety_id)
        if denied:
            return JSONResponse(denied, status_code=403)
    ctx["surety_id"] = surety_id

    user = _session_agent(request)
    _copy_session_agent(ctx, user)
    bond_data = build_bond_data_from_dashboard(
        ctx=ctx,
        body={"charge_details": ctx.get("charge_details") or []},
        surety_id=surety_id,
        session=user,
    )
    template_id = resolve_template_id_for_surety(surety_id)
    await attach_schedule_payment_sources(bond_data, template_id)
    values = DocuSealService.prefill_values_from_bond(bond_data, template_id=template_id)
    fields = build_adaptive_field_map(ctx)
    audit = hydration_score(fields)
    poa_locked = bool(ctx.get("poa_locked") or ctx.get("clerk_bond_posted"))
    missing_staff = []
    if not str(ctx.get("poa_number") or "").strip():
        missing_staff.append({
            "key": "poa_number",
            "label": "POA number",
            "required_for_hydrate": False,
            "required_for_send": True,
            "editable": not poa_locked,
        })
    lee = is_lee_county(ctx.get("county") or county, ctx.get("state"))
    return {
        "success": True,
        "booking_number": booking,
        "county": ctx.get("county") or county,
        "surety_id": surety_id,
        "template_id": template_id,
        "context": ctx,
        "prefill": values,
        "prefill_key_count": len(values),
        "fields": fields,
        "hydration": audit,
        "charge_details": ctx.get("charge_details") or [],
        "missing_staff": missing_staff,
        "poa_locked": poa_locked,
        "clerk_bond_posted": bool(ctx.get("clerk_bond_posted")),
        "lee_county": lee,
        "lee_clerk_url": ctx.get("lee_clerk_url") or (
            lee_clerk_search_url(ctx.get("case_number") or "", booking) if lee else ""
        ),
        "can_send": bool(values.get("defendant_name") and ctx.get("poa_number")),
        "prior_bond": ctx.get("prior_bond") or {},
        "surety_suggested_from": ctx.get("surety_suggested_from") or "",
        "returning_client": bool((ctx.get("prior_bond") or {}).get("found")),
    }


@paperwork_bp.post("/paperwork/clerk-posted")
async def mark_clerk_bond_posted(request: Request):
    """Staff confirms the posted bond is visible at the county clerk (Lee first).

    Once posted, POA on the bound case is locked except via the dedicated POA-change path.
    """
    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}
    booking = str(body.get("booking_number") or "").strip()
    if not booking:
        return JSONResponse({"success": False, "error": "booking_number is required"}, status_code=400)
    posted = bool(body.get("posted", True))
    now = datetime.now(timezone.utc).isoformat()
    patch = {
        "clerk_bond_posted": posted,
        "clerk_bond_posted_at": now if posted else None,
        "clerk_bond_posted_county": str(body.get("county") or "Lee"),
        "clerk_bond_posted_source": str(body.get("source") or "staff"),
        "poa_locked": posted,
        "updated_at": now,
    }
    lookup = {"$or": [{"booking_number": booking}, {"Booking_Number": booking}]}
    updated = {}
    for name in ("bond_cases", "active_bonds", "arrests", "defendants", "paperwork_packets"):
        try:
            result = await get_collection(name).update_many(lookup, {"$set": patch})
            updated[name] = int(getattr(result, "matched_count", 0) or 0)
        except Exception:
            updated[name] = 0
    return {
        "success": True,
        "booking_number": booking,
        "clerk_bond_posted": posted,
        "poa_locked": posted,
        "updated": updated,
    }


@paperwork_bp.post("/paperwork/preflight")
async def paperwork_preflight_check(request: Request):
    """Run the 5-point Paperwork Perfection Pre-Flight Gate without creating a submission."""
    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}

    from dashboard.services.packet_builder_service import (
        resolve_case_context,
        apply_self_indemnitor,
    )
    from dashboard.services.docuseal_service import build_bond_data_from_dashboard
    from dashboard.services.paperwork_preflight import evaluate_paperwork_preflight
    from dashboard.services.surety_registry import normalize_surety, is_supported_surety
    from dashboard.services.surety_entitlements import entitlement_denial

    surety_id = normalize_surety(body.get("surety_id"))
    if surety_id and not is_supported_surety(surety_id):
        return JSONResponse(
            {
                "success": False,
                "error": f"Surety '{surety_id}' is not supported for paperwork",
                "code": "unsupported_surety",
            },
            status_code=400,
        )
    if surety_id:
        denied = await entitlement_denial(surety_id)
        if denied:
            return JSONResponse(denied, status_code=403)

    ctx = await resolve_case_context(
        intake_id=body.get("intake_id"),
        match_id=body.get("match_id"),
        defendant_id=body.get("defendant_id"),
        booking_number=body.get("booking_number"),
        county=body.get("county"),
        bond_case_id=body.get("bond_case_id"),
        packet_id=body.get("packet_id"),
    )
    if "arrest_ambiguous" in (ctx.get("sources") or []):
        return JSONResponse(
            {
                "success": False,
                "error": "Multiple arrest records match this booking — will not prefill",
                "code": "ambiguous_identity",
            },
            status_code=409,
        )
    if body.get("self_indemnitor"):
        pin = body.get("authorization_pin") or body.get("pin") or ""
        try:
            ctx = apply_self_indemnitor(ctx, pin)
        except PermissionError as pe:
            return JSONResponse({"success": False, "error": str(pe)}, status_code=403)

    user = _session_agent(request)
    _copy_session_agent(ctx, user)
    bond_data = build_bond_data_from_dashboard(
        ctx=ctx,
        field_overrides=body.get("field_overrides") if isinstance(body.get("field_overrides"), dict) else {},
        body=body,
        surety_id=surety_id or ctx.get("surety_id"),
        session=user,
    )
    if not bond_data.get("facility") and ctx.get("facility"):
        bond_data["facility"] = ctx.get("facility")

    booking = str(bond_data.get("booking_number") or ctx.get("booking_number") or "").strip()
    arrest_doc = None
    if booking:
        try:
            arrest_doc = await get_collection("arrests").find_one({"booking_number": booking}, {"_id": 0})
        except Exception:
            arrest_doc = None

    poa_doc = None
    poa_number = str(bond_data.get("poa_number") or "").strip()
    resolved_surety = str(bond_data.get("surety_id") or surety_id or "").strip().lower()
    if poa_number and resolved_surety:
        try:
            poa_doc = await get_collection("poa_inventory").find_one(
                {
                    "poa_number": poa_number,
                    "surety_id": resolved_surety,
                    "status": {"$in": ["assigned", "used"]},
                },
                {"_id": 0, "max_bond_value": 1},
            )
        except Exception:
            poa_doc = None

    report = evaluate_paperwork_preflight(
        bond_data=bond_data,
        arrest_doc=arrest_doc,
        poa_doc=poa_doc,
        surety_id=resolved_surety,
        include_defendant=bool(body.get("include_defendant", True)),
        self_indemnitor=bool(ctx.get("self_indemnitor") or body.get("self_indemnitor")),
        template="docuseal",
    )
    return {"success": True, "preflight": report}


@paperwork_bp.post("/paperwork/docuseal/prefill-preview")
async def docuseal_prefill_preview(request: Request):
    """
    Dry-run: resolve case context → DocuSeal field map (no submission created).

    Staff uses this from Adaptive Packet "Preview DocuSeal Prefill" to confirm
    OSI template alignment before Flatten & Send.
    """
    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}

    from dashboard.services.packet_builder_service import (
        resolve_case_context,
        apply_self_indemnitor,
        SMALL_BOND_MAX,
    )
    from dashboard.services.docuseal_service import (
        DocuSealService,
        attach_schedule_payment_sources,
        build_bond_data_from_dashboard,
        resolve_template_id_for_surety,
        readiness_report,
        ROLE_INDEMNITOR,
        ROLE_CO_INDEMNITOR,
        ROLE_DEFENDANT,
    )

    from dashboard.services.surety_registry import normalize_surety, is_supported_surety
    from dashboard.services.surety_entitlements import entitlement_denial

    surety_id = normalize_surety(body.get("surety_id"))
    if surety_id and not is_supported_surety(surety_id):
        return JSONResponse(
            {
                "success": False,
                "error": f"Surety '{surety_id}' is not supported for paperwork",
                "code": "unsupported_surety",
            },
            status_code=400,
        )
    if surety_id:
        denied = await entitlement_denial(surety_id)
        if denied:
            return JSONResponse(denied, status_code=403)

    ctx = await resolve_case_context(
        intake_id=body.get("intake_id"),
        match_id=body.get("match_id"),
        defendant_id=body.get("defendant_id"),
        booking_number=body.get("booking_number"),
        county=body.get("county"),
        bond_case_id=body.get("bond_case_id"),
        packet_id=body.get("packet_id"),
    )
    if "arrest_ambiguous" in (ctx.get("sources") or []):
        return JSONResponse(
            {
                "success": False,
                "error": "Multiple arrest records match this booking — will not prefill",
                "code": "ambiguous_identity",
            },
            status_code=409,
        )
    if body.get("self_indemnitor"):
        pin = body.get("authorization_pin") or body.get("pin") or ""
        try:
            ctx = apply_self_indemnitor(ctx, pin)
        except PermissionError as pe:
            return JSONResponse({"success": False, "error": str(pe)}, status_code=403)

    # Apply same field overrides as finalize
    overrides = body.get("field_overrides") or {}
    if isinstance(overrides, dict):
        def_ = ctx.setdefault("defendant", {})
        ind = ctx.setdefault("indemnitor", {})
        for k, v in overrides.items():
            if v is None or str(v).strip() == "":
                continue
            if k.startswith("defendant_") and k != "defendant_name":
                def_[k.replace("defendant_", "")] = v
            elif k == "defendant_name":
                def_["name"] = v
            elif k.startswith("indemnitor_") and k != "indemnitor_name":
                ind[k.replace("indemnitor_", "")] = v
            elif k == "indemnitor_name":
                ind["name"] = v
            elif k in ("case_number", "booking_number", "poa_number", "bond_amount", "court_date"):
                if k == "bond_amount":
                    try:
                        ctx[k] = float(str(v).replace("$", "").replace(",", ""))
                    except ValueError:
                        ctx[k] = v
                else:
                    ctx[k] = v

    user = _session_agent(request)
    _copy_session_agent(ctx, user)
    bond_data = build_bond_data_from_dashboard(
        ctx=ctx,
        field_overrides=overrides if isinstance(overrides, dict) else {},
        body=body,
        surety_id=surety_id,
        session=user,
    )
    template_id = resolve_template_id_for_surety(surety_id)
    await attach_schedule_payment_sources(bond_data, template_id)
    values = DocuSealService.prefill_values_from_bond(bond_data, template_id=template_id)

    # Predicted submitter roles (must match live DocuSeal template names)
    inds = bond_data.get("indemnitors") or []
    roles = []
    if inds:
        roles.append(ROLE_INDEMNITOR)  # "indemnitor"
        if len(inds) > 1:
            roles.append(ROLE_CO_INDEMNITOR)  # "Coindemnitor"
    if body.get("include_defendant", True):
        roles.append(ROLE_DEFENDANT)  # "Defendant"

    ready = readiness_report(bond_data, surety_id=surety_id)
    return {
        "success": True,
        "dry_run": True,
        "surety_id": surety_id,
        "template_id": template_id,
        "template_ready": bool(template_id),
        "prefill": values,
        "prefill_key_count": len(values),
        "submitter_roles": roles,
        "readiness": ready,
        "infra_ready": ready.get("configured") and bool(template_id),
        "can_send": bool(
            ready.get("configured")
            and template_id
            and (values.get("indemnitor_name") or values.get("defendant_name"))
        ),
        "context_sources": ctx.get("sources") or [],
        "bond_amount": bond_data.get("bond_amount"),
        "premium_preview": values.get("numeric_premium_dollar") or values.get("premium_amount"),
        "charges_summary": values.get("charges_summary"),
        "hint": (
            "Prefill looks good — indemnitor can sign now (defendant can be matched later)."
            if (ready.get("configured") and template_id and (values.get("indemnitor_name") or values.get("defendant_name")))
            else "; ".join(ready.get("hints") or ["Review missing fields / env"])
        ),
        "small_bond_max": SMALL_BOND_MAX,
    }


@paperwork_bp.get("/paperwork/docuseal/templates")
async def docuseal_list_templates(q: str = "", limit: int = 50):
    """List templates from DocuSeal (for Write Bond template picker)."""
    from dashboard.services.docuseal_service import get_docuseal_service

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )
    try:
        data = await svc.list_templates(q=q or None, limit=limit)
        return {"success": True, "templates": data}
    except Exception as exc:
        logger.exception("docuseal templates list failed")
        return JSONResponse({"success": False, "error": str(exc)[:300]}, status_code=502)


@paperwork_bp.get("/paperwork/docuseal/templates/{template_id}")
async def docuseal_get_template(template_id: str):
    """
    Retrieve one template (fields/roles) for agent field-audit vs prefill keys.
    CLI parity: `docuseal templates retrieve <id>`
    """
    from dashboard.services.docuseal_service import get_docuseal_service

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )
    try:
        data = await svc.get_template(template_id)
        return {"success": True, "template": data}
    except Exception as exc:
        logger.exception("docuseal template retrieve failed id=%s", template_id)
        return JSONResponse({"success": False, "error": str(exc)[:300]}, status_code=502)


@paperwork_bp.get("/paperwork/docuseal/submissions")
async def docuseal_list_submissions(
    status: str = "",
    template_id: str = "",
    q: str = "",
    limit: int = 50,
):
    """
    List DocuSeal submissions (ops / agent chase).
    CLI parity: `docuseal submissions list --status pending`
    """
    from dashboard.services.docuseal_service import get_docuseal_service

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )
    try:
        data = await svc.list_submissions(
            status=status or None,
            template_id=template_id or None,
            q=q or None,
            limit=limit,
        )
        return {"success": True, "submissions": data}
    except Exception as exc:
        logger.exception("docuseal submissions list failed")
        return JSONResponse({"success": False, "error": str(exc)[:300]}, status_code=502)


@paperwork_bp.get("/paperwork/{packet_id}/docuseal/status")
async def paperwork_docuseal_status(packet_id: str):
    """
    Refresh packet signing status from DocuSeal and sync submitter sign links.
    Does not mark completed (webhook/poller owns completion + Drive archive).
    """
    from dashboard.services.docuseal_service import get_docuseal_service, resolve_template_id_for_surety

    packet = await _load_packet(packet_id)
    if not packet:
        return JSONResponse({"success": False, "error": "packet_not_found"}, status_code=404)

    sub_id = packet.get("docuseal_submission_id")
    if not sub_id:
        return JSONResponse(
            {
                "success": False,
                "error": "no_docuseal_submission",
                "hint": "Push packet first: POST /api/paperwork/{packet_id}/docuseal",
            },
            status_code=400,
        )

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )

    try:
        sub = await svc.get_submission(sub_id)
        status = (sub.get("status") or "").lower() if isinstance(sub, dict) else ""
        raw_submitters = []
        if isinstance(sub, dict):
            raw_submitters = sub.get("submitters") or []
        if not raw_submitters:
            listed = await svc.list_submitters(submission_id=sub_id, limit=50)
            items = listed.get("data") if isinstance(listed, dict) else listed
            raw_submitters = items if isinstance(items, list) else []

        submitters = [
            svc.normalize_submitter_record(s) for s in raw_submitters if isinstance(s, dict)
        ]
        now_iso = datetime.now(timezone.utc).isoformat()
        status_set = {
            "docuseal_remote_status": status or None,
            "docuseal_submitters": submitters or packet.get("docuseal_submitters"),
            "docuseal_polled_at": now_iso,
        }
        # Never persist a terminal "completed" here: docuseal_status=completed is
        # owned by the shared completion handler (webhook/poller), and writing
        # it from a staff refresh used to make the poller skip the packet
        # forever (no signed status, no Drive filing). The live value is still
        # returned below and stored as docuseal_remote_status.
        if status not in ("completed", "complete", "signed"):
            status_set["docuseal_status"] = status or packet.get("docuseal_status") or "pending"
        await get_collection("paperwork_packets").update_one(
            {"packet_id": packet_id},
            {"$set": status_set},
        )
        return {
            "success": True,
            "packet_id": packet_id,
            "submission_id": sub_id,
            "docuseal_status": status,
            "submitters": submitters,
            "sign_links": [
                {
                    "role": s.get("role"),
                    "email": s.get("email"),
                    "status": s.get("status"),
                    "sign_url": s.get("sign_url"),
                }
                for s in submitters
            ],
        }
    except Exception as exc:
        logger.exception("docuseal status failed packet=%s", packet_id)
        return JSONResponse({"success": False, "error": str(exc)[:400]}, status_code=502)


class BindDefendantRequest(BaseModel):
    defendant_name: str
    booking_number: Optional[str] = None
    county: Optional[str] = None
    case_number: Optional[str] = None
    defendant_id: Optional[str] = None
    charges: Optional[str] = None


async def _confirm_agent_packet_surety_for_finalize(request: Request, body: dict, ctx: dict):
    """Chat-agent packets only: persist + audit the picked surety before finalize uses it.

    Returns an error response, or None to continue. Other packets are untouched.
    """
    packet_id = str(body.get("packet_id") or ctx.get("packet_id") or "").strip()
    if not packet_id:
        return None
    packet = await _load_packet(packet_id)
    if not packet or not packet.get("staged_by_agent"):
        return None
    from dashboard.services.packet_surety_confirm import (
        SuretyConfirmError,
        confirm_packet_surety,
        validate_surety_choice,
    )

    try:
        if body.get("surety_id"):
            confirmed = await confirm_packet_surety(
                packet_id, body.get("surety_id"),
                actor=_actor_label(request), source="packet_finalize",
            )
            ctx["surety_id"] = confirmed["surety_id"]
            body["surety_id"] = confirmed["surety_id"]
        else:
            ctx["surety_id"] = validate_surety_choice(
                packet.get("surety_id") or packet.get("template")
            )
    except SuretyConfirmError as exc:
        return JSONResponse(exc.body(), status_code=exc.status_code)
    return None


@paperwork_bp.post("/paperwork/packets/{packet_id}/confirm-surety")
async def paperwork_confirm_surety(packet_id: str, request: Request):
    """Staff confirm (or change, while unsent) a packet's surety from the Super CRM picker.

    Body: ``{"surety_id": "osi" | "palmetto"}``. 422 ``surety_required`` /
    ``surety_unsupported``; 409 ``surety_locked`` (also when a send or void
    lands mid-request) / ``surety_poa_mismatch`` / ``surety_conflict``; 404
    ``packet_not_found``; 503 ``surety_confirm_failed`` (nothing saved).
    Persists ``surety_id`` and ``template`` with ``surety_confirmed_by`` /
    ``_at`` and a ``surety_audit`` entry in the same update, plus an
    ``audit_events`` row (same transaction where Mongo supports it).
    Confirming the current surety writes nothing.
    """
    from dashboard.services.packet_surety_confirm import SuretyConfirmError, confirm_packet_surety

    try:
        body = (await request.json()) or {}
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    try:
        result = await confirm_packet_surety(
            packet_id, body.get("surety_id"),
            actor=_actor_label(request), source="crm_packet_picker",
        )
    except SuretyConfirmError as exc:
        return JSONResponse(exc.body(), status_code=exc.status_code)
    return {"success": True, "packet_id": packet_id, **result}


@paperwork_bp.post("/paperwork/packets/{packet_id}/bind-defendant")
async def bind_defendant_to_packet(request: Request, packet_id: str, req: BindDefendantRequest):
    """
    Bind or match a defendant to an existing paperwork packet.
    Allows indemnitors to sign paperwork first and attach the defendant later.

    Guards:
      - Refuse if packet already signed/completed/filed
      - Atomic update only while unassigned_defendant is true (or defendant is still TBN)
      - Audit records real staff session actor when available
    """
    packet_col = get_collection("paperwork_packets")
    # Prefer packet_id string key (ObjectId string in _id is not valid BSON without cast)
    packet = await packet_col.find_one({"packet_id": packet_id})
    if not packet:
        # Fallback via shared loader (handles ObjectId-shaped ids safely)
        packet = await _load_packet(packet_id)
    if not packet:
        return JSONResponse({"success": False, "error": "packet_not_found"}, status_code=404)

    status = (packet.get("status") or packet.get("docuseal_status") or "").lower()
    if status in ("signed", "completed", "complete", "filed", "archived"):
        return JSONResponse(
            {
                "success": False,
                "error": "packet_already_finalized",
                "message": f"Cannot rebind defendant on packet with status '{status}'.",
            },
            status_code=409,
        )

    def_name = (req.defendant_name or "").strip()
    if not def_name:
        return JSONResponse({"success": False, "error": "defendant_name_required"}, status_code=400)
    if def_name.lower() in ("to be named", "tbn", "unknown", "n/a"):
        return JSONResponse(
            {"success": False, "error": "invalid_defendant_name", "message": "Provide the real defendant name."},
            status_code=400,
        )

    actor = "staff_or_matching_engine"
    try:
        from dashboard.auth.pin_middleware import get_session_from_request

        sess = get_session_from_request(request)
        if sess:
            actor = sess.get("email") or sess.get("role") or actor
    except Exception:
        pass

    now_iso = datetime.now(timezone.utc).isoformat()
    update_fields = {
        "defendant_name": def_name,
        "unassigned_defendant": False,
        "defendant_bound_at": now_iso,
        "defendant_bound_by": actor,
        "updated_at": now_iso,
    }
    if req.booking_number:
        update_fields["booking_number"] = req.booking_number.strip()
    from core.booking_identity import protect_internal_booking_key
    protect_internal_booking_key(update_fields, packet or {})
    if req.county:
        update_fields["county"] = req.county.strip()
    if req.case_number:
        update_fields["case_number"] = req.case_number.strip()
    if req.defendant_id:
        update_fields["defendant_id"] = req.defendant_id.strip()
    if req.charges:
        update_fields["charges"] = req.charges.strip()

    filt = {
        "packet_id": packet.get("packet_id") or packet_id,
        "$or": [
            {"unassigned_defendant": True},
            {"defendant_name": {"$in": ["To Be Named", "TBN", "", None]}},
        ],
    }
    result = await packet_col.update_one(filt, {"$set": update_fields})
    if result.matched_count == 0:
        # Packet may have been bound by another request, or already has a real defendant
        current = await packet_col.find_one({"packet_id": packet.get("packet_id") or packet_id})
        if current and not current.get("unassigned_defendant") and (
            (current.get("defendant_name") or "").strip().lower()
            not in ("to be named", "tbn", "")
        ):
            return JSONResponse(
                {
                    "success": False,
                    "error": "defendant_already_bound",
                    "message": "Packet already has a bound defendant. Unbind or create a new packet.",
                    "defendant_name": current.get("defendant_name"),
                },
                status_code=409,
            )
        # Fallback: force-set if still open but filter missed (legacy docs)
        await packet_col.update_one(
            {"packet_id": packet.get("packet_id") or packet_id},
            {"$set": update_fields},
        )

    # Log immutable audit event (never raise if audit write fails)
    try:
        events = get_collection("audit_events")
        await events.insert_one({
            "event_id": f"evt_bind_def_{uuid.uuid4().hex[:8]}",
            "event_type": "packet_defendant_matched",
            "packet_id": packet.get("packet_id") or packet_id,
            "defendant_name": def_name,
            "booking_number": update_fields.get("booking_number"),
            "county": update_fields.get("county"),
            "timestamp": now_iso,
            "actor": actor,
        })
    except Exception as audit_exc:
        logger.warning("bind-defendant audit write failed: %s", audit_exc)

    return {
        "success": True,
        "packet_id": packet.get("packet_id") or packet_id,
        "defendant_name": def_name,
        "message": f"Successfully bound defendant '{def_name}' to packet {packet.get('packet_id') or packet_id}.",
    }



async def _docuseal_sms_block_reason(submitter: dict) -> str:
    """Return a block reason if DocuSeal must NOT text this submitter, else ''."""
    from dashboard.services.sms_consent_ledger import check_send_allowed, phone_last10

    phone = (submitter or {}).get("phone") or ""
    if not phone_last10(phone):
        return "sms_recipient_phone_unknown"
    blocked = await check_send_allowed(phone, "docuseal_signing_link_sms")
    if blocked:
        return str(blocked.get("reason") or "recipient_opted_out")
    return ""


@paperwork_bp.post("/paperwork/{packet_id}/docuseal/resend")
async def paperwork_docuseal_resend(packet_id: str, request: Request):
    """
    Re-send DocuSeal signature request(s) for a packet's submitters.

    Body JSON (all optional):
      submitter_id: int — only this party (else all incomplete)
      role: str — filter by role name
      email: str — update email before send (single target only)
      send_email: bool (default true)
      send_sms: bool (default false) — suppressed per submitter when that
        number opted out (STOP) or no submitter phone is on file; see
        ``sms_blocked`` in the response.
    """
    from dashboard.services.docuseal_service import get_docuseal_service, resolve_template_id_for_surety

    packet = await _load_packet(packet_id)
    if not packet:
        return JSONResponse({"success": False, "error": "packet_not_found"}, status_code=404)

    try:
        body = await request.json() or {}
    except Exception:
        body = {}

    submitters = list(packet.get("docuseal_submitters") or [])
    if not submitters and packet.get("docuseal_submission_id"):
        svc_probe = get_docuseal_service()
        if svc_probe.is_configured:
            try:
                listed = await svc_probe.list_submitters(
                    submission_id=packet["docuseal_submission_id"], limit=50
                )
                items = listed.get("data") if isinstance(listed, dict) else listed
                if isinstance(items, list):
                    submitters = [
                        svc_probe.normalize_submitter_record(s)
                        for s in items
                        if isinstance(s, dict)
                    ]
            except Exception:
                pass

    if not submitters:
        return JSONResponse(
            {
                "success": False,
                "error": "no_submitters",
                "hint": "No docuseal_submitters on packet",
            },
            status_code=400,
        )

    only_id = body.get("submitter_id")
    only_role = (body.get("role") or "").strip()
    new_email = body.get("email")
    send_email = bool(body.get("send_email", True))
    send_sms = bool(body.get("send_sms", False))

    targets = []
    for s in submitters:
        if not isinstance(s, dict) or not s.get("id"):
            continue
        st = (s.get("status") or "").lower()
        if st in ("completed", "complete", "signed"):
            continue
        if only_id is not None and str(s.get("id")) != str(only_id):
            continue
        if only_role and (s.get("role") or "") != only_role:
            continue
        targets.append(s)

    if not targets:
        return JSONResponse(
            {"success": False, "error": "no_pending_submitters"},
            status_code=400,
        )

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )

    updated = []
    errors = []
    sms_blocked = []
    for s in targets:
        sid = s.get("id")
        try:
            sms_for_this = send_sms
            if send_sms:
                # STOP/TCPA gate applies to DocuSeal's own SMS too (owner decision:
                # an opted-out number gets NO texts, DocuSeal links included).
                # Per-signer: only this submitter's SMS is suppressed. Fail closed
                # when the submitter phone is unknown (DocuSeal would text the
                # number it has on file, which we cannot check).
                sms_block_reason = await _docuseal_sms_block_reason(s)
                if sms_block_reason:
                    sms_for_this = False
                    sms_blocked.append({"submitter_id": sid, "role": s.get("role"),
                                        "reason": sms_block_reason})
            email_change = bool(new_email and (only_id is not None or len(targets) == 1))
            if not (send_email or sms_for_this or email_change):
                continue  # nothing left to send for this signer
            kwargs: dict = {"send_email": send_email, "send_sms": sms_for_this}
            if email_change:
                kwargs["email"] = str(new_email).strip()
            raw = await svc.update_submitter(sid, **kwargs)
            from dashboard.services.paperwork_signers import retain_signer_link

            norm = retain_signer_link(
                s,
                svc.normalize_submitter_record(raw if isinstance(raw, dict) else s),
            )
            updated.append(norm)
        except Exception as exc:
            errors.append({"submitter_id": sid, "error": str(exc)[:200]})

    if updated:
        by_id = {str(u.get("id")): u for u in updated if u.get("id") is not None}
        merged = []
        for s in submitters:
            if not isinstance(s, dict):
                continue
            key = str(s.get("id")) if s.get("id") is not None else ""
            merged.append(by_id.get(key) or s)
        seen = {
            str(m.get("id")) for m in merged if isinstance(m, dict) and m.get("id") is not None
        }
        for u in updated:
            if u.get("id") is not None and str(u.get("id")) not in seen:
                merged.append(u)
        await get_collection("paperwork_packets").update_one(
            {"packet_id": packet_id},
            {
                "$set": {
                    "docuseal_submitters": merged,
                    "docuseal_resent_at": datetime.now(timezone.utc).isoformat(),
                }
            },
        )

    return {
        "success": len(errors) == 0,
        "packet_id": packet_id,
        "resent": len(updated),
        "updated": updated,
        "errors": errors,
        "sms_blocked": sms_blocked,
    }


_PALMETTO_ONLY_STATES = frozenset({"SC", "NC", "TN", "TX", "CT", "LA", "MS"})
_PHONE_EXTRACT_RE = re.compile(r"(\+?1?[\s\-\.]?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4})")
_YEAR_EXTRACT_RE = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")


def _parse_reference_string(raw: Any) -> dict[str, str]:
    """Parse free-text reference like 'Jane Smith, Sister, 239-555-0199, 123 Main St'."""
    if isinstance(raw, dict):
        return {
            "name": str(raw.get("name") or "").strip(),
            "relation": str(raw.get("relation") or raw.get("relationship") or "").strip(),
            "phone": str(raw.get("phone") or "").strip(),
            "address": str(raw.get("address") or "").strip(),
        }
    text = str(raw or "").strip()
    if not text:
        return {}
    phone = ""
    m = _PHONE_EXTRACT_RE.search(text)
    if m:
        phone = m.group(1).strip()
        text_no_phone = (text[: m.start()] + " " + text[m.end() :]).strip(" ,;-|")
    else:
        text_no_phone = text
    parts = [p.strip() for p in re.split(r"[,;|]|\s+-\s+", text_no_phone) if p.strip()]
    name = parts[0] if parts else ""
    relation = parts[1] if len(parts) >= 2 else ""
    address = ", ".join(parts[2:]) if len(parts) >= 3 else ""
    return {k: v for k, v in (("name", name), ("relation", relation), ("phone", phone), ("address", address)) if v}


def _parse_vehicle_string(raw: Any) -> dict[str, str]:
    """Parse free-text vehicle like '2021 Honda Civic Blue' into year/make/model/color."""
    text = str(raw or "").strip()
    if not text:
        return {}
    out: dict[str, str] = {}
    m = _YEAR_EXTRACT_RE.search(text)
    if m:
        out["year"] = m.group(1)
        text = (text[: m.start()] + " " + text[m.end() :]).strip()
    tokens = [t.strip(",") for t in text.split() if t.strip(",")]
    if tokens:
        out["make"] = tokens[0]
    if len(tokens) >= 2:
        out["model"] = tokens[1]
    if len(tokens) >= 3:
        out["color"] = " ".join(tokens[2:])
    return out


def _resolve_voice_surety(raw_surety: Any, state: str) -> str:
    """Resolve OSI vs Palmetto safely: non-FL Palmetto states always use Palmetto."""
    st = str(state or "FL").strip().upper() or "FL"
    s = str(raw_surety or "").strip().lower()
    if s in ("palmetto", "psc", "palmetto surety"):
        return "palmetto"
    if s in ("osi", "oshaughnahill"):
        # OSI is licensed in FL only; force Palmetto if case is in a non-FL Palmetto state.
        return "palmetto" if st in _PALMETTO_ONLY_STATES else "osi"
    if st in _PALMETTO_ONLY_STATES:
        return "palmetto"
    return "osi"


def _arrest_name_fits(full_name: str, defendant_name: str) -> bool:
    """True when every significant caller token appears in the published name."""
    tokens = [t.lower() for t in re.sub(r"[^a-zA-Z]", " ", defendant_name or "").split() if len(t) >= 3]
    if len(tokens) < 2:
        return False
    hay = re.sub(r"[^a-z]", "", str(full_name or "").lower())
    return bool(hay) and all(tok in hay for tok in tokens)


def _positive_bond_amount(value: Any) -> Any:
    """Keep a caller- or source-published amount. Never invent 0."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text or text.lower() in ("tbn", "tbd", "none", "null"):
        return ""
    try:
        num = float(text.replace("$", "").replace(",", ""))
    except ValueError:
        return ""
    if num <= 0:
        return ""
    return value


async def _lookup_unambiguous_arrest(
    defendant_name: str,
    county: str,
    booking_number: str,
    state: str = "",
) -> dict[str, Any]:
    """Best-effort live MongoDB arrests enrichment — fail closed if ambiguous."""
    try:
        arrests = get_collection("arrests")
    except Exception:
        return {}
    proj = {
        "_id": 0,
        "full_name": 1,
        "booking_number": 1,
        "county": 1,
        "state": 1,
        "bond_amount": 1,
        "charges": 1,
        "charge_details": 1,
        "case_number": 1,
        "court_date": 1,
        "dob": 1,
        "address": 1,
        "height": 1,
        "weight": 1,
        "eyes": 1,
        "hair": 1,
        "race": 1,
    }
    state_code = str(state or "").strip().upper()

    async def _rows(query: dict[str, Any]) -> list[dict[str, Any]]:
        if state_code:
            query = {**query, "state": state_code}
        found = await arrests.find(query, proj).limit(2).to_list(length=2)
        return [row for row in found if isinstance(row, dict)]

    try:
        booking = str(booking_number or "").strip()
        if booking and booking.upper() not in ("TBN", "TBD"):
            matched = await _rows(
                {"booking_number": {"$regex": f"^{re.escape(booking)}$", "$options": "i"}}
            )
            if len(matched) != 1:
                if matched:
                    return {}
            elif not str(defendant_name or "").strip() or _arrest_name_fits(
                str(matched[0].get("full_name") or ""), defendant_name
            ):
                return matched[0]
            else:
                return {}
        tokens = [t for t in re.sub(r"[^a-zA-Z0-9\s]", " ", defendant_name or "").split() if len(t) >= 2]
        if len(tokens) < 2:
            return {}
        clauses: list[dict[str, Any]] = [
            {"full_name": {"$regex": re.escape(tok), "$options": "i"}} for tok in tokens[:4]
        ]
        if county:
            clean_c = re.sub(r"\s+county\b", "", county, flags=re.I).strip()
            if clean_c:
                clauses.append({"county": {"$regex": f"^{re.escape(clean_c)}$", "$options": "i"}})
        rows = await _rows({"$and": clauses})
        if len(rows) == 1 and _arrest_name_fits(str(rows[0].get("full_name") or ""), defendant_name):
            return rows[0]
    except Exception:
        return {}
    return {}


async def create_shannon_docuseal_packet(
    body: dict[str, Any],
    *,
    skip_bond_binding: bool = True,
) -> tuple[dict[str, Any], int]:
    """Core DocuSeal packet generator for voice intakes (shared by /email and /email-paperwork)."""
    from dashboard.services.docuseal_service import (
        DocuSealPacketValidationError,
        get_docuseal_service,
        resolve_template_id_for_surety,
    )

    caller_role = str(body.get("caller_role") or "indemnitor").strip().lower()
    if caller_role in ("cosigner", "primary", "indemnitor"):
        caller_role = "indemnitor"
    if caller_role in ("co-indemnitor", "co_indemnitor", "additional"):
        caller_role = "coindemnitor"

    defendant = body.get("defendant") if isinstance(body.get("defendant"), dict) else {}
    indemnitor = body.get("indemnitor") if isinstance(body.get("indemnitor"), dict) else {}
    coindemnitor = body.get("coindemnitor") if isinstance(body.get("coindemnitor"), dict) else {}
    if not coindemnitor and (body.get("coindemnitor_name") or body.get("coindemnitor_email")):
        coindemnitor = {
            "name": str(body.get("coindemnitor_name") or "").strip(),
            "email": str(body.get("coindemnitor_email") or "").strip(),
            "phone": str(body.get("coindemnitor_phone") or "").strip(),
        }
    indemnitors = body.get("indemnitors") if isinstance(body.get("indemnitors"), list) else []

    def _party(src, name_key="name"):
        if not isinstance(src, dict):
            return {}
        name = (
            str(src.get("name") or src.get("full_name") or "").strip()
            or " ".join(filter(None, [
                str(src.get("first_name") or src.get("firstName") or "").strip(),
                str(src.get("last_name") or src.get("lastName") or "").strip(),
            ]))
        )
        extras = {
            k: v for k, v in src.items()
            if k not in ("name", "email", "phone", "first_name", "firstName", "last_name", "lastName", "full_name")
        }
        return {
            "name": name,
            "email": str(src.get("email") or "").strip(),
            "phone": str(src.get("phone") or "").strip(),
            "first_name": str(src.get("first_name") or src.get("firstName") or "").strip(),
            "last_name": str(src.get("last_name") or src.get("lastName") or "").strip(),
            **extras,
        }

    if not indemnitors:
        primary_party = _party(indemnitor) if indemnitor else {}
        if not primary_party.get("name"):
            primary_party["name"] = str(body.get("indemnitor_name") or "").strip()
        if not primary_party.get("email"):
            primary_party["email"] = str(body.get("indemnitor_email") or "").strip()
        if not primary_party.get("phone"):
            primary_party["phone"] = str(body.get("indemnitor_phone") or "").strip()
        indemnitors.append(primary_party)
        if coindemnitor and (coindemnitor.get("name") or coindemnitor.get("email")):
            indemnitors.append(_party(coindemnitor))
    elif coindemnitor and (coindemnitor.get("name") or coindemnitor.get("email")) and len(indemnitors) == 1:
        indemnitors.append(_party(coindemnitor))

    def_party = _party(defendant)
    if not def_party.get("name"):
        def_party["name"] = str(body.get("defendant_name") or "").strip()
    if not def_party.get("email"):
        def_party["email"] = str(body.get("defendant_email") or "").strip()

    bond_state = (
        str(body.get("state") or body.get("defendant_state") or def_party.get("state") or "FL")
        .strip()
        .upper()
        or "FL"
    )
    surety_id = _resolve_voice_surety(body.get("surety_id") or body.get("surety"), bond_state)
    packet_id = rewrite_shannon_packet_id(
        str(body.get("packet_id") or body.get("case_reference") or "").strip()
    )

    template_id = resolve_template_id_for_surety(surety_id)
    if not template_id:
        return (
            {"success": False, "error": "no_template", "surety_id": surety_id},
            422,
        )

    # Best-effort live MongoDB arrest enrichment (unambiguous match only).
    live_arrest = await _lookup_unambiguous_arrest(
        def_party.get("name") or str(body.get("defendant_name") or ""),
        str(body.get("county") or def_party.get("county") or ""),
        str(body.get("booking_number") or def_party.get("bookingNumber") or def_party.get("booking_number") or ""),
        state=bond_state,
    )
    if live_arrest and not body.get("state") and live_arrest.get("state"):
        bond_state = str(live_arrest["state"]).strip().upper() or bond_state
        surety_id = _resolve_voice_surety(body.get("surety_id") or body.get("surety"), bond_state)
        template_id = resolve_template_id_for_surety(surety_id) or template_id

    primary_ind = dict(indemnitors[0]) if indemnitors else {}
    raw_emp = str(
        body.get("indemnitor_employer")
        or body.get("employer_name")
        or primary_ind.get("employer")
        or ""
    ).strip()
    job_title = str(body.get("job_title") or primary_ind.get("job_title") or "").strip()
    employer_display = f"{raw_emp} ({job_title})" if (raw_emp and job_title and job_title.lower() not in raw_emp.lower()) else (raw_emp or job_title)

    # Parse structured or free-text vehicle & references (supports 2 for OSI, 3 for Palmetto)
    veh = _parse_vehicle_string(body.get("indemnitor_vehicle") or primary_ind.get("vehicle"))
    ref_fields: dict[str, str] = {}
    for idx in (1, 2, 3):
        parsed_ref = _parse_reference_string(body.get(f"reference_{idx}") or primary_ind.get(f"reference_{idx}"))
        for part, aliases in (
            ("name", (f"reference_{idx}_name", f"ref{idx}Name")),
            ("phone", (f"reference_{idx}_phone", f"ref{idx}Phone")),
            ("address", (f"reference_{idx}_address", f"ref{idx}Address")),
            ("relation", (f"reference_{idx}_relation", f"reference_{idx}_relationship", f"ref{idx}Relation")),
        ):
            val = next(
                (
                    str(v).strip()
                    for v in [*(body.get(a) for a in aliases), *(primary_ind.get(a) for a in aliases), parsed_ref.get(part)]
                    if v is not None and str(v).strip()
                ),
                "",
            )
            if val:
                ref_fields[f"reference_{idx}_{part}"] = val

    def _pick(*vals: Any) -> str:
        for v in vals:
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""

    underwriting_fields: dict[str, Any] = {
        "state": bond_state,
        "relationship": _pick(body.get("relationship"), body.get("indemnitor_relationship"), primary_ind.get("relationship")),
        "indemnitor_address": _pick(body.get("indemnitor_address"), primary_ind.get("address")),
        "indemnitor_city": _pick(body.get("indemnitor_city"), primary_ind.get("city")),
        "indemnitor_state": _pick(body.get("indemnitor_state"), primary_ind.get("state"), bond_state),
        "indemnitor_zip": _pick(body.get("indemnitor_zip"), primary_ind.get("zip")),
        "indemnitor_dob": _pick(body.get("indemnitor_dob"), primary_ind.get("dob")),
        "indemnitor_dl": _pick(body.get("indemnitor_dl"), body.get("indemnitor_dl_number"), primary_ind.get("dl"), primary_ind.get("dl_number")),
        "indemnitor_ssn": _pick(body.get("indemnitor_ssn"), primary_ind.get("ssn")),
        "indemnitor_phone2": _pick(body.get("indemnitor_alternate_phone"), body.get("indemnitor_phone2"), primary_ind.get("alternate_phone"), primary_ind.get("phone2")),
        "indemnitor_employer": employer_display,
        "indemnitor_employer_phone": _pick(body.get("indemnitor_employer_phone"), body.get("employer_phone"), primary_ind.get("employer_phone")),
        "indemnitor_employer_address": _pick(body.get("indemnitor_employer_address"), body.get("employer_address"), primary_ind.get("employer_address")),
        "marital_status": _pick(body.get("marital_status"), primary_ind.get("marital_status")),
        "home_ownership": _pick(body.get("home_ownership"), primary_ind.get("home_ownership")),
        "indemnitor_mortgage_co": _pick(body.get("indemnitor_mortgage_co"), body.get("mortgage_co"), primary_ind.get("mortgage_co")),
        "indemnitor_mortgage_amount": _pick(body.get("indemnitor_mortgage_amount"), body.get("mortgage_amount"), primary_ind.get("mortgage_amount")),
        "indemnitor_vehicle_year": _pick(body.get("indemnitor_vehicle_year"), primary_ind.get("vehicle_year"), veh.get("year")),
        "indemnitor_vehicle_make": _pick(body.get("indemnitor_vehicle_make"), primary_ind.get("vehicle_make"), veh.get("make")),
        "indemnitor_vehicle_model": _pick(body.get("indemnitor_vehicle_model"), primary_ind.get("vehicle_model"), veh.get("model")),
        "indemnitor_vehicle_color": _pick(body.get("indemnitor_vehicle_color"), primary_ind.get("vehicle_color"), veh.get("color")),
        "indemnitor_spouse_name": _pick(body.get("indemnitor_spouse_name"), body.get("spouse_name"), primary_ind.get("spouse_name")),
        "indemnitor_spouse_phone": _pick(body.get("indemnitor_spouse_phone"), body.get("spouse_phone"), primary_ind.get("spouse_phone")),
        "indemnitor_spouse_dob": _pick(body.get("indemnitor_spouse_dob"), body.get("spouse_dob"), primary_ind.get("spouse_dob")),
        "indemnitor_spouse_email": _pick(body.get("indemnitor_spouse_email"), body.get("spouse_email"), primary_ind.get("spouse_email")),
        "indemnitor_spouse_employer": _pick(body.get("indemnitor_spouse_employer"), body.get("spouse_employer"), primary_ind.get("spouse_employer")),
        "indemnitor_spouse_employer_address": _pick(body.get("indemnitor_spouse_employer_address"), body.get("spouse_employer_address"), primary_ind.get("spouse_employer_address")),
        "indemnitor_parents_names": _pick(body.get("indemnitor_parents_names"), primary_ind.get("parents_names")),
        "indemnitor_spouse_parents_address": _pick(body.get("indemnitor_spouse_parents_address"), primary_ind.get("spouse_parents_address")),
        "defendant_dob": _pick(body.get("defendant_dob"), def_party.get("dob"), live_arrest.get("dob")),
        "defendant_phone": _pick(body.get("defendant_phone"), def_party.get("phone")),
        "defendant_address": _pick(body.get("defendant_address"), def_party.get("address"), live_arrest.get("address")),
        "defendant_city": _pick(body.get("defendant_city"), def_party.get("city")),
        "defendant_state": _pick(body.get("defendant_state"), def_party.get("state"), bond_state),
        "defendant_zip": _pick(body.get("defendant_zip"), def_party.get("zip")),
        "defendant_dl": _pick(body.get("defendant_dl"), def_party.get("dl"), def_party.get("dl_number")),
        "defendant_employer": _pick(body.get("defendant_employer"), def_party.get("employer")),
        "defendant_height": _pick(body.get("defendant_height"), def_party.get("height"), live_arrest.get("height")),
        "defendant_weight": _pick(body.get("defendant_weight"), def_party.get("weight"), live_arrest.get("weight")),
        "defendant_eyes": _pick(body.get("defendant_eyes"), def_party.get("eyes"), live_arrest.get("eyes")),
        "defendant_hair": _pick(body.get("defendant_hair"), def_party.get("hair"), live_arrest.get("hair")),
        "defendant_race": _pick(body.get("defendant_race"), def_party.get("race"), live_arrest.get("race")),
        "defendant_tattoos": _pick(body.get("defendant_tattoos"), def_party.get("tattoos")),
        "court_date": _pick(body.get("court_date"), def_party.get("court_date"), live_arrest.get("court_date")),
        "court_type": _pick(body.get("court_type"), def_party.get("court_type")),
        **ref_fields,
    }
    underwriting_fields = {k: v for k, v in underwriting_fields.items() if v != ""}

    bond_data = {
        **underwriting_fields,
        "surety_id": surety_id,
        "defendant_name": def_party.get("name") or body.get("defendant_name") or live_arrest.get("full_name"),
        "indemnitor_name": indemnitors[0].get("name") if indemnitors else body.get("indemnitor_name"),
        "indemnitor_email": indemnitors[0].get("email") if indemnitors else body.get("indemnitor_email"),
        "indemnitor_phone": indemnitors[0].get("phone") if indemnitors else body.get("indemnitor_phone"),
        "defendant_email": def_party.get("email") or f"admin+shannon-def-{packet_id.lower()}@shamrockbailbonds.biz",
        "county": body.get("county") or def_party.get("county") or live_arrest.get("county") or "",
        "case_number": body.get("case_number") or live_arrest.get("case_number") or "TBN",
        # Voice packets are unbound. A model-supplied POA is never written onto the form.
        "poa_number": "TBN" if skip_bond_binding else str(body.get("poa_number") or "").strip(),
        "booking_number": body.get("booking_number") or def_party.get("bookingNumber") or live_arrest.get("booking_number") or "TBN",
        "bond_amount": _positive_bond_amount(
            body.get("bond_amount") or def_party.get("bondAmount") or live_arrest.get("bond_amount")
        ),
        "charges": body.get("charges") or def_party.get("charges") or live_arrest.get("charges") or "",
        "charge_details": body.get("charge_details") or live_arrest.get("charge_details") or [],
        "include_bondsman": True,
        "defendant": {**def_party, "email": def_party.get("email") or f"admin+shannon-def-{packet_id.lower()}@shamrockbailbonds.biz"},
        "indemnitor": primary_ind,
        "indemnitors": indemnitors,
        "coindemnitor": coindemnitor if coindemnitor else {},
        "caller_role": caller_role,
        "shannon_voice": True,
    }
    if not bond_data["defendant"]["email"]:
        bond_data["defendant"]["email"] = f"admin+shannon-def-{packet_id.lower()}@shamrockbailbonds.biz"

    try:
        pkt = await get_collection("paperwork_packets").find_one({"packet_id": packet_id}, {"_id": 0})
    except Exception:
        pkt = None
    if isinstance(pkt, dict):
        ocr_fields = pkt.get("id_ocr_fields") if isinstance(pkt.get("id_ocr_fields"), dict) else {}
        ocr_role = str(pkt.get("id_ocr_role") or pkt.get("shannon_id_role") or caller_role).lower()
        if ocr_role == "defendant":
            for key in ("defendant_name", "defendant_address", "defendant_city", "defendant_state", "defendant_zip", "defendant_dob", "defendant_dl"):
                if ocr_fields.get(key):
                    bond_data[key] = ocr_fields[key]
            if ocr_fields.get("defendant_name"):
                from dashboard.services.docuseal_service import replace_defendant_name_from_id_scan

                corrected = str(ocr_fields["defendant_name"])
                bond_data["defendant_name"] = corrected
                bond_data.pop("defendant_first_name", None)
                bond_data.pop("defendant_last_name", None)
                replace_defendant_name_from_id_scan(bond_data["defendant"], corrected)
                replace_defendant_name_from_id_scan(def_party, corrected)
        else:
            ind = indemnitors[0] if indemnitors else {}
            if ocr_fields.get("indemnitor_name"):
                ind["name"] = ocr_fields["indemnitor_name"]
                bond_data["indemnitor_name"] = ocr_fields["indemnitor_name"]
            for key in ("indemnitor_address", "indemnitor_city", "indemnitor_state", "indemnitor_zip", "indemnitor_dob", "indemnitor_dl"):
                if ocr_fields.get(key):
                    bond_data[key] = ocr_fields[key]
                    short = key.replace("indemnitor_", "")
                    ind[short] = ocr_fields[key]
            if indemnitors:
                indemnitors[0] = ind
            bond_data["indemnitor"] = ind
            bond_data["indemnitors"] = indemnitors

    ds = get_docuseal_service()
    from dashboard.services.charge_verbatim import ChargeCapacityError
    try:
        from dashboard.services.identity_verification_service import IndemnitorIdentityError

        submission = await ds.create_submission_for_packet(
            template_id=template_id,
            packet_id=packet_id,
            bond_data=bond_data,
            indemnitors=indemnitors,
            defendant=bond_data["defendant"],
            send_email=False,
            include_defendant=True,
            skip_bond_binding=skip_bond_binding,
        )
    except IndemnitorIdentityError as exc:
        return (
            {"success": False, "error": exc.code, "message": str(exc), "issues": exc.issues},
            422,
        )
    except DocuSealPacketValidationError as exc:
        return ({"success": False, "error": str(exc)}, 422)
    except ChargeCapacityError as exc:
        from dashboard.services.charge_verbatim import capacity_error_body

        return (capacity_error_body(exc), 422)
    except Exception as exc:
        logger.exception("shannon docuseal create failed")
        return ({"success": False, "error": str(exc)}, 502)

    submitters = submission.get("submitters") or []
    indemnitor_link = ""
    coindemnitor_link = ""
    defendant_link = ""
    for s in submitters:
        role = str((s or {}).get("role") or "").lower()
        url = (s or {}).get("sign_url") or ""
        if role == "indemnitor" and url:
            indemnitor_link = url
        elif role == "coindemnitor" and url:
            coindemnitor_link = url
        elif role == "defendant" and url:
            defendant_link = url

    # Single source of truth for pay-by-card links (per intake source).
    from dashboard.services.payment_links import payment_link_for, source_of

    payment_link = payment_link_for(source_of(pkt), pkt)
    portal_url = (os.getenv("PAPERWORK_PUBLIC_URL") or "https://paperwork.shamrockbailbonds.biz").rstrip("/")

    now_iso = datetime.now(timezone.utc).isoformat()
    packet_doc = {
        **underwriting_fields,
        "packet_id": packet_id,
        "source": "shannon_voice",
        "pending_staff_match": True,
        "surety_id": surety_id,
        "template_id": template_id,
        "esign_provider": "docuseal",
        "docuseal_submission_id": submission.get("submission_id"),
        "docuseal_status": "sent",
        "docuseal_submitters": submitters,
        "indemnitor_sign_url": indemnitor_link,
        "coindemnitor_sign_url": coindemnitor_link,
        "defendant_sign_url": defendant_link,
        "defendant_name": bond_data["defendant_name"],
        "indemnitor_name": bond_data["indemnitor_name"],
        "indemnitor_email": bond_data["indemnitor_email"],
        "indemnitor_phone": bond_data["indemnitor_phone"],
        "booking_number": bond_data["booking_number"],
        "case_number": bond_data["case_number"],
        "bond_amount": bond_data["bond_amount"],
        "charges": bond_data["charges"],
        "county": bond_data["county"],
        "state": bond_state,
        "caller_role": caller_role,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    try:
        pkts = get_collection("paperwork_packets")
        await pkts.update_one({"packet_id": packet_id}, {"$set": packet_doc}, upsert=True)
    except Exception as exc:
        logger.warning("shannon packet mongo upsert failed: %s", exc)

    return (
        {
            "success": True,
            "packet_id": packet_id,
            "submission_id": submission.get("submission_id"),
            "indemnitor_sign_url": indemnitor_link,
            "coindemnitor_sign_url": coindemnitor_link,
            "defendant_sign_url": defendant_link,
            "payment_link": payment_link,
            "portal_url": portal_url,
            "surety_id": surety_id,
            "pending_staff_match": True,
        },
        200,
    )


@paperwork_bp.post("/paperwork/shannon/email")
async def shannon_email_indemnitor_paperwork(request: Request):
    """
    Shannon voice exception: create a DocuSeal packet from a voice intake
    and return indemnitor signing + payment links.

    Supports BOTH OSI and Palmetto sureties, hydrates all collected
    underwriting fields plus unambiguous live MongoDB arrest facts, and
    persists everything onto paperwork_packets.
    Never emails the defendant. send_email is always false at DocuSeal.
    """
    denied = _require_control_auth(request, allow_machine=True)
    if denied:
        return denied

    try:
        body = await request.json() or {}
    except Exception:
        return JSONResponse({"success": False, "error": "invalid_json"}, status_code=400)

    payload, status_code = await create_shannon_docuseal_packet(body, skip_bond_binding=True)
    if status_code != 200:
        return JSONResponse(payload, status_code=status_code)
    payload.setdefault("pending_staff_match", True)
    return payload


@paperwork_bp.post("/paperwork/{packet_id}/docuseal")
async def paperwork_push_docuseal(packet_id: str, request: Request):
    """
    Create a DocuSeal submission for an existing paperwork packet.

    Body JSON:
      send_email: bool (default false — portal/PIN owns delivery)
      include_defendant: bool (default true)
      indemnitors: optional [{name, email, phone}]
      defendant: optional {name, email, phone}
      bond_data: optional override fields for prefill
    """
    from dashboard.services.docuseal_service import (
        build_bond_data_from_dashboard,
        get_docuseal_service,
        resolve_template_id_for_surety,
    )

    packet = await _load_packet(packet_id)
    if not packet:
        return JSONResponse({"success": False, "error": "packet_not_found"}, status_code=404)

    try:
        body = await request.json() or {}
    except Exception:
        body = {}

    if packet.get("staged_by_agent"):
        # Chat-agent packets never default to OSI. A surety picked by staff is
        # validated, persisted and audited before it is used; with none picked
        # and none stored this is 422 surety_required.
        from dashboard.services.packet_surety_confirm import (
            SuretyConfirmError,
            confirm_packet_surety,
            validate_surety_choice,
        )

        try:
            if body.get("surety_id"):
                confirmed = await confirm_packet_surety(
                    packet_id, body.get("surety_id"),
                    actor=_actor_label(request), source="docuseal_push",
                )
                packet["surety_id"] = packet["template"] = confirmed["surety_id"]
            else:
                validate_surety_choice(packet.get("surety_id") or packet.get("template"))
        except SuretyConfirmError as exc:
            return JSONResponse(exc.body(), status_code=exc.status_code)
    surety_for_template = (packet.get("surety_id") or packet.get("template") or body.get("surety_id") or "osi").lower()
    from dashboard.services.surety_entitlements import entitlement_denial

    denied = await entitlement_denial(surety_for_template)
    if denied:
        return JSONResponse(denied, status_code=403)
    template_id = resolve_template_id_for_surety(surety_for_template)
    if not template_id:
        return JSONResponse(
            {
                "success": False,
                "error": "template_id_required",
                "hint": "Set DOCUSEAL_TEMPLATE_ID_OSI and DOCUSEAL_TEMPLATE_ID_PALMETTO for the two live DocuSeal templates",
            },
            status_code=400,
        )

    # Hydration source: explicit bond_data > packet > intake, then the same
    # dashboard merger used by finalize / prefill-preview.
    bond_data = dict(body.get("bond_data") or {})
    user = _session_agent(request)
    for k in (
        "defendant_name",
        "indemnitor_name",
        "indemnitor_email",
        "indemnitor_phone",
        "county",
        "case_number",
        "poa_number",
        "booking_number",
        "court_date",
        "surety_id",
        "bond_case_id",
        "match_id",
        "match_status",
        "defendant_id",
        "indemnitor_id",
        "bond_amount",
        "premium_amount",
        "charge_details",
        "charges",
    ):
        if k not in bond_data and packet.get(k):
            bond_data[k] = packet.get(k)

    intake = None
    if packet.get("intake_id"):
        intake = await _load_intake(packet["intake_id"])
        if intake:
            bond_data.setdefault("defendant_name", intake.get("defendant_name"))
            bond_data.setdefault("indemnitor_name", intake.get("indemnitor_name"))
            bond_data.setdefault("indemnitor_email", intake.get("indemnitor_email"))
            bond_data.setdefault("indemnitor_phone", intake.get("indemnitor_phone"))
            bond_data.setdefault("county", intake.get("county") or intake.get("defendant_county"))
            bond_data.setdefault("booking_number", intake.get("booking_number") or intake.get("defendant_booking_number"))
            if isinstance(intake.get("defendant"), dict) and not bond_data.get("defendant"):
                bond_data["defendant"] = intake["defendant"]
            if isinstance(intake.get("indemnitor"), dict) and not bond_data.get("indemnitor"):
                bond_data["indemnitor"] = intake["indemnitor"]

    bond_data = build_bond_data_from_dashboard(
        ctx={
            "defendant": bond_data.get("defendant") if isinstance(bond_data.get("defendant"), dict) else {},
            "indemnitor": bond_data.get("indemnitor") if isinstance(bond_data.get("indemnitor"), dict) else {},
            "indemnitors": bond_data.get("indemnitors"),
            "defendant_name": bond_data.get("defendant_name"),
            "indemnitor_name": bond_data.get("indemnitor_name"),
            "county": bond_data.get("county"),
            "case_number": bond_data.get("case_number"),
            "poa_number": bond_data.get("poa_number"),
            "poa_numbers": bond_data.get("poa_numbers"),
            "booking_number": bond_data.get("booking_number"),
            "court_date": bond_data.get("court_date"),
            "bond_amount": bond_data.get("bond_amount"),
            "premium_amount": bond_data.get("premium_amount"),
            "charge_details": bond_data.get("charge_details"),
            "charges": bond_data.get("charges"),
            "bond_case_id": bond_data.get("bond_case_id"),
            "match_id": bond_data.get("match_id"),
            "match_status": bond_data.get("match_status"),
            "defendant_id": bond_data.get("defendant_id"),
            "indemnitor_id": bond_data.get("indemnitor_id"),
            "surety_id": surety_for_template,
            "agent_name": bond_data.get("agent_name") or bond_data.get("bondsman_name"),
            "agent_license": bond_data.get("license_number") or bond_data.get("bondsman_license"),
        },
        intake_doc=intake or {},
        body=bond_data,
        surety_id=surety_for_template,
        session=user,
    )

    svc = get_docuseal_service()
    if not svc.is_configured:
        return JSONResponse(
            {"success": False, "error": "docuseal_not_configured"},
            status_code=503,
        )

    from dashboard.services.charge_verbatim import ChargeCapacityError
    try:
        from dashboard.services.identity_verification_service import IndemnitorIdentityError

        result = await svc.create_submission_for_packet(
            template_id=template_id,
            packet_id=packet_id,
            bond_data=bond_data,
            indemnitors=body.get("indemnitors"),
            defendant=body.get("defendant"),
            send_email=bool(body.get("send_email", False)),
            include_defendant=bool(body.get("include_defendant", True)),
            completed_redirect_url=body.get("completed_redirect_url"),
            **_push_identity_flags(request, body, packet, bond_data, packet_id),
        )
    except IndemnitorIdentityError as exc:
        return JSONResponse(
            {"success": False, "error": exc.code, "message": str(exc), "issues": exc.issues},
            status_code=422,
        )
    except ChargeCapacityError as exc:
        from dashboard.services.charge_verbatim import capacity_error_body

        return JSONResponse(capacity_error_body(exc), status_code=422)
    except Exception as exc:
        logger.exception("docuseal create submission failed packet=%s", packet_id)
        return JSONResponse(
            {"success": False, "error": str(exc)[:400]},
            status_code=502,
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    await get_collection("paperwork_packets").update_one(
        {"packet_id": packet_id},
        {
            "$set": {
                "esign_provider": "docuseal",
                "docuseal_template_id": template_id,
                "docuseal_submission_id": result.get("submission_id"),
                "docuseal_submitters": result.get("submitters"),
                "docuseal_status": "sent",
                "docuseal_sent_at": now_iso,
                "status": packet.get("status") if packet.get("status") == "signed" else "sent",
                "warnings": [
                    {
                        "code": str(warning.get("code") or ""),
                        "message": str(warning.get("message") or ""),
                    }
                    for warning in (result.get("warnings") or [])
                    if isinstance(warning, dict) and warning.get("code")
                ],
            }
        },
    )

    docuseal_warnings = [
        {
            "code": str(warning.get("code") or ""),
            "message": str(warning.get("message") or ""),
        }
        for warning in (result.get("warnings") or [])
        if isinstance(warning, dict) and warning.get("code")
    ]
    return {
        "success": True,
        "packet_id": packet_id,
        "esign_provider": "docuseal",
        "submission_id": result.get("submission_id"),
        "submitters": result.get("submitters"),
        "warnings": docuseal_warnings,
        "sign_links": [
            {"role": s.get("role"), "email": s.get("email"), "sign_url": s.get("sign_url")}
            for s in (result.get("submitters") or [])
        ],
    }


@paperwork_bp.post("/paperwork/docuseal/poll-swipesimple")
async def paperwork_poll_swipesimple(request: Request):
    """
    Manual trigger: poll Gmail for SwipeSimple bond receipts
    (same inbox utility as Bail School GAS poller; school amounts skipped).
    """
    from dashboard.services.swipesimple_receipt_poller import run_swipesimple_receipt_poll

    try:
        body = await request.json() or {}
    except Exception:
        body = {}
    result = await run_swipesimple_receipt_poll(body)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# SwipeSimple link, cash payment, and post-release remedy
# Restored after the DocuSeal-only cutover removed these staff payment routes
# while the Paperwork Hub / Active Bonds / Indemnitor UIs still call them.
# ─────────────────────────────────────────────────────────────────────────────
@paperwork_bp.post("/paperwork/payment/swipesimple-link")
async def generate_swipesimple_link(request: Request):
    """
    Generate SwipeSimple checkout URL and deliver via BlueBubbles (iMessage/SMS)
    and/or Gmail email once the bond's premium amount has been confirmed.

    Payload options:
        packet_id: Optional paperwork packet ID
        booking_number: Optional county booking/case number
        amount: Confirmed premium amount (numeric)
        phone: Recipient cell phone for iMessage/SMS
        email: Recipient email address for payment request email
        deliver: Bool (default True) — master toggle to dispatch link
        deliver_text: Bool (default True) — send BlueBubbles text
        deliver_email: Bool (default True) — send Gmail email
        defendant_name: Optional defendant full name

    Premium is written into SMS/email copy; checkout URL is the static
    SWIPESIMPLE_PAYMENT_LINK (SwipeSimple plan does not amount-bind the URL).
    """
    try:
        body = await request.json() if request else {}
        from dashboard.services.packet_payment_link_service import (
            send_swipesimple_payment_link,
        )

        deliver_master = body.get("deliver", True)
        result = await send_swipesimple_payment_link(
            packet_id=(body.get("packet_id") or "").strip(),
            booking_number=(body.get("booking_number") or "").strip(),
            amount=body.get("amount"),
            phone=(body.get("phone") or "").strip(),
            email=(body.get("email") or body.get("email_address") or "").strip(),
            defendant_name=(body.get("defendant_name") or "").strip(),
            deliver=bool(deliver_master),
            deliver_text=body.get("deliver_text", deliver_master),
            deliver_email=body.get("deliver_email", deliver_master),
            source="staff_swipesimple_link",
        )
        if not result.get("success") and result.get("error"):
            return JSONResponse(
                {"success": False, "error": result.get("error"), **{k: v for k, v in result.items() if k != "error"}},
                status_code=500,
            )
        return result
    except Exception as exc:
        logger.exception("swipesimple-link error: %s", exc)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)



@paperwork_bp.post("/paperwork/payment/cash-log")
async def log_cash_payment(request: Request):
    """Log official cash premium payment and generate receipt record."""
    try:
        body = await request.json()
        packet_id = body.get("packet_id", "")
        amount = float(body.get("amount", 0.0))
        received_from = body.get("received_from", "Indemnitor")
        notes = body.get("notes", "")

        tx_col = get_collection("payments")
        receipt_id = f"CASH-{uuid.uuid4().hex[:8].upper()}"
        now_iso = datetime.now(timezone.utc).isoformat()

        record = {
            "receipt_id": receipt_id,
            "packet_id": packet_id,
            "amount": amount,
            "payment_method": "cash",
            "received_from": received_from,
            "notes": notes,
            "status": "completed",
            "created_at": now_iso,
        }
        await tx_col.insert_one(record)

        return {
            "success": True,
            "message": f"Cash payment of ${amount:,.2f} recorded successfully",
            "receipt_id": receipt_id,
            "record": {k: v for k, v in record.items() if k != "_id"},
        }
    except Exception as exc:
        logger.exception("cash-log error: %s", exc)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@paperwork_bp.post("/paperwork/post-release/remedy-doc")
async def generate_post_release_remedy_doc(request: Request):
    """Generate post-release legal documents & forfeiture remedies."""
    try:
        body = await request.json()
        doc_type = body.get("doc_type", "")
        packet_id = body.get("packet_id", "")
        case_number = body.get("case_number", "TBD")
        defendant_name = body.get("defendant_name", "Unknown Defendant")
        county = body.get("county", "Lee")
        notes = body.get("notes", "")

        remedy_col = get_collection("forfeiture_remedies")
        doc_id = f"REMEDY-{uuid.uuid4().hex[:8].upper()}"
        now_iso = datetime.now(timezone.utc).isoformat()

        titles = {
            "motion_vacate_forfeiture": "Motion to Vacate Forfeiture & Discharge Bond",
            "affidavit_surrender": "Affidavit of Defendant Surrender & Notice of Custody",
            "indemnitor_recovery_demand": "Formal Indemnitor Recovery Demand & Notice of Forfeiture",
            "fugitive_recovery_warrant": "Fugitive Recovery Agent Warrant & Authorization",
        }
        title = titles.get(doc_type, "Post-Release Legal Pleading")

        doc_record = {
            "doc_id": doc_id,
            "doc_type": doc_type,
            "title": title,
            "packet_id": packet_id,
            "case_number": case_number,
            "defendant_name": defendant_name,
            "county": county,
            "notes": notes,
            "status": "draft_generated",
            "created_at": now_iso,
        }
        await remedy_col.insert_one(doc_record)

        return {
            "success": True,
            "message": f"Generated {title}",
            "doc_id": doc_id,
            "record": {k: v for k, v in doc_record.items() if k != "_id"},
        }
    except Exception as exc:
        logger.exception("remedy-doc error: %s", exc)
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


# ═══════════════════════════════════════════════════════════════════════════════
# WRITE-BOND → GAS FORWARDING PREFLIGHT & EXECUTION (B3 SMOKE PATH)
# ═══════════════════════════════════════════════════════════════════════════════

@paperwork_bp.api_route("/paperwork/write-bond-forward/preflight", methods=["GET", "POST"])
async def write_bond_forward_preflight(request: Request):
    """
    Staff-gated preflight probe for write-bond paperwork event forwarding.
    Evaluates Match, Case Number, Surety, POA Tier, and GAS Configuration.
    Returns safe, non-PII eligibility state.
    """
    denied = _require_control_auth(request, allow_machine=True)
    if denied:
        return denied

    body = {}
    if request.method == "POST":
        try:
            body = (await request.json()) or {}
        except Exception:
            body = {}

    bond_case_id = body.get("bond_case_id") or request.query_params.get("bond_case_id")
    booking_number = body.get("booking_number") or request.query_params.get("booking_number")
    correlation_id = body.get("correlation_id") or request.query_params.get("correlation_id")

    from dashboard.services.write_bond_forward_service import preflight_write_bond_forward

    res = await preflight_write_bond_forward(
        bond_case_id=bond_case_id,
        booking_number=booking_number,
        correlation_id=correlation_id,
    )
    status_code = 200 if res.get("success") else 422
    return JSONResponse(res, status_code=status_code)


@paperwork_bp.post("/paperwork/write-bond-forward/execute")
async def write_bond_forward_execute(request: Request):
    """
    Staff-approved execution of write-bond paperwork event forwarding to central GAS.
    Requires staff session or control auth, confirmed=True, and valid correlation_id.
    """
    denied = _require_control_auth(request, allow_machine=True)
    if denied:
        return denied

    try:
        body = (await request.json()) or {}
    except Exception:
        return JSONResponse({"success": False, "error": "invalid_json_body"}, status_code=400)

    bond_case_id = body.get("bond_case_id")
    if not bond_case_id:
        return JSONResponse(
            {"success": False, "error": "bond_case_id_required", "message": "bond_case_id is required"},
            status_code=400,
        )

    confirmed = bool(body.get("confirmed"))
    dry_run = bool(body.get("dry_run"))
    correlation_id = body.get("correlation_id") or ""
    staff_actor = body.get("staff_actor") or _actor_label(request) or "staff"

    from dashboard.services.write_bond_forward_service import execute_staff_approved_write_bond_forward

    res = await execute_staff_approved_write_bond_forward(
        bond_case_id=bond_case_id,
        staff_actor=staff_actor,
        correlation_id=correlation_id,
        confirmed=confirmed,
        dry_run=dry_run,
    )
    status_code = 200 if res.get("success") else (422 if res.get("state") == "blocked" else 502)
    return JSONResponse(res, status_code=status_code)
