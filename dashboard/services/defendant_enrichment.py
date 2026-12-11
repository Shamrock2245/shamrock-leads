"""Batch enrichment & indemnitor lookup for the Defendants Desk (/api/leads?enrich=true).

Replaces 48+ N+1 per-card browser fetches with a single parallel server-side
round-trip for the current page's booking numbers, surfacing the actionable
outreach and paperwork context a bondsman needs immediately:
  - Linked indemnitors (name, phone, relationship) from prospective_bonds & active_bonds
  - Pending client intakes from intake_queue (Wix / PIN Portal / Shannon)
  - Discovered family/relative contacts from contacts
  - Active bond & DocuSeal packet status from active_bonds & paperwork_packets
  - Uploaded ID / selfie slot counts (0-3) without firing per-card /uploads fetches
  - Repeat arrest count from defendants
  - Estimated 10% bail premium & write-county eligibility
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from dashboard.deps import get_collection
from dashboard.routers.helpers import attach_write_eligible

logger = logging.getLogger("shamrock.defendant_enrichment")


def _clean_phone(val: Any) -> str:
    return str(val or "").strip()


def _extract_indemnitor_entries(doc: dict, source: str) -> list[dict]:
    entries: list[dict] = []
    raw_list = doc.get("indemnitors")
    if isinstance(raw_list, list) and raw_list:
        candidates = raw_list
    elif isinstance(doc.get("indemnitor"), dict):
        candidates = [doc["indemnitor"]]
    elif doc.get("indemnitor_name") or doc.get("indemnitor_phone"):
        candidates = [{
            "name": doc.get("indemnitor_name", ""),
            "phone": doc.get("indemnitor_phone", ""),
            "relationship": doc.get("indemnitor_relationship", ""),
            "email": doc.get("indemnitor_email", ""),
        }]
    else:
        candidates = []

    for item in candidates:
        if not isinstance(item, dict):
            continue
        name = (
            item.get("name")
            or " ".join(filter(None, [item.get("firstName"), item.get("lastName")]))
            or " ".join(filter(None, [item.get("first_name"), item.get("last_name")]))
            or ""
        ).strip()
        phone = _clean_phone(item.get("phone") or item.get("mobile") or item.get("cell"))
        email = str(item.get("email") or "").strip()
        rel = str(item.get("relationship") or item.get("relation") or "").strip()
        if not (name or phone or email):
            continue
        entries.append({
            "name": name or "Cosigner",
            "phone": phone,
            "email": email,
            "relationship": rel,
            "source": source,
        })
    return entries


def _count_id_slots(doc: dict) -> int:
    """Count populated ID photo slots (govt_id_front, govt_id_back, selfie)."""
    found: set[str] = set()
    id_photos = doc.get("id_photos")
    if isinstance(id_photos, dict):
        for key in ("govt_id_front", "govt_id_back", "selfie"):
            if id_photos.get(key):
                found.add(key)
    uploads = doc.get("uploads")
    if isinstance(uploads, list):
        for u in uploads:
            if isinstance(u, dict) and u.get("doc_type") in ("govt_id_front", "govt_id_back", "selfie"):
                found.add(u["doc_type"])
    return len(found)


def _estimate_premium(bond_amount: Any, charge_count: int = 1) -> float:
    """Florida standard 10% bail premium (minimum $100 per bond when bond > 0)."""
    try:
        amt = float(bond_amount or 0)
    except (TypeError, ValueError):
        return 0.0
    if amt <= 0:
        return 0.0
    min_prem = 100.0 * max(1, charge_count)
    return round(max(amt * 0.10, min_prem), 2)


async def get_booking_numbers_with_indemnitor() -> set[str]:
    """Return booking numbers that have a linked indemnitor or pending cosigner intake."""
    async def _distinct_safe(col_name: str, query: dict) -> list[str]:
        try:
            col = get_collection(col_name)
            vals = await col.distinct("booking_number", query)
            return [str(v).strip() for v in vals if v]
        except Exception as exc:
            logger.debug("indemnitor distinct skipped on %s: %s", col_name, type(exc).__name__)
            return []

    indem_presence = {
        "$or": [
            {"indemnitors.0": {"$exists": True}},
            {"indemnitor.name": {"$exists": True, "$ne": ""}},
            {"indemnitor.phone": {"$exists": True, "$ne": ""}},
            {"indemnitor_name": {"$exists": True, "$ne": ""}},
            {"indemnitor_phone": {"$exists": True, "$ne": ""}},
        ]
    }
    intake_presence = {
        "booking_number": {"$exists": True, "$nin": ["", None]},
        "$or": [
            {"indemnitor_name": {"$exists": True, "$ne": ""}},
            {"indemnitor_phone": {"$exists": True, "$ne": ""}},
            {"caller_name": {"$exists": True, "$ne": ""}},
            {"caller_phone": {"$exists": True, "$ne": ""}},
            {"phone": {"$exists": True, "$ne": ""}},
        ],
    }

    pb_bks, ab_bks, iq_bks = await asyncio.gather(
        _distinct_safe("prospective_bonds", indem_presence),
        _distinct_safe("active_bonds", indem_presence),
        _distinct_safe("intake_queue", intake_presence),
    )
    return set(pb_bks) | set(ab_bks) | set(iq_bks)


async def _find_many_safe(col_name: str, query: dict, projection: dict) -> list[dict]:
    try:
        col = get_collection(col_name)
        docs = []
        async for doc in col.find(query, projection):
            docs.append(doc)
        return docs
    except Exception as exc:
        logger.debug("enrichment query skipped on %s: %s", col_name, type(exc).__name__)
        return []


async def enrich_leads_for_desk(leads: list[dict]) -> dict:
    """Attach actionable ``desk`` context to each lead dict in-place and return page summary."""
    bookings = [str(l.get("booking_number") or "").strip() for l in leads if l.get("booking_number")]
    if not bookings:
        return {
            "page_bond_total": 0.0,
            "page_premium_est": 0.0,
            "hot_count": 0,
            "outreach_ready_count": 0,
            "has_indemnitor_count": 0,
            "paperwork_ready_count": 0,
        }

    bk_filter = {"booking_number": {"$in": bookings}}

    pb_docs, ab_docs, iq_docs, pkt_docs, contact_docs, def_docs = await asyncio.gather(
        _find_many_safe(
            "prospective_bonds",
            bk_filter,
            {
                "_id": 0, "booking_number": 1, "stage": 1, "status": 1,
                "indemnitor": 1, "indemnitors": 1, "indemnitor_name": 1,
                "indemnitor_phone": 1, "id_photos": 1, "uploads": 1,
                "outreach_count": 1, "last_contacted_at": 1,
            },
        ),
        _find_many_safe(
            "active_bonds",
            bk_filter,
            {
                "_id": 0, "booking_number": 1, "status": 1, "poa_number": 1,
                "surety": 1, "surety_id": 1, "premium_amount": 1,
                "indemnitor": 1, "indemnitors": 1, "indemnitor_name": 1,
                "indemnitor_phone": 1, "case_number": 1,
            },
        ),
        _find_many_safe(
            "intake_queue",
            bk_filter,
            {
                "_id": 0, "booking_number": 1, "status": 1, "source": 1,
                "indemnitor_name": 1, "indemnitor_phone": 1, "indemnitor_relationship": 1,
                "caller_name": 1, "caller_phone": 1, "phone": 1, "created_at": 1,
            },
        ),
        _find_many_safe(
            "paperwork_packets",
            bk_filter,
            {
                "_id": 0, "booking_number": 1, "status": 1, "docuseal_status": 1,
                "provider": 1, "surety": 1, "poa_number": 1, "updated_at": 1,
            },
        ),
        _find_many_safe(
            "contacts",
            bk_filter,
            {
                "_id": 0, "booking_number": 1, "candidates": 1, "relatives": 1,
                "phones": 1, "contacts": 1,
            },
        ),
        _find_many_safe(
            "defendants",
            {"$or": [
                {"latest_booking_number": {"$in": bookings}},
                {"booking_numbers": {"$in": bookings}},
            ]},
            {
                "_id": 0, "latest_booking_number": 1, "booking_numbers": 1,
                "total_arrests": 1, "id_photos": 1, "uploads": 1,
                "phone": 1, "email": 1,
            },
        ),
    )

    pb_by_bk = {str(d.get("booking_number")): d for d in pb_docs if d.get("booking_number")}
    ab_by_bk = {str(d.get("booking_number")): d for d in ab_docs if d.get("booking_number")}
    iq_by_bk: dict[str, dict] = {}
    for d in iq_docs:
        bk = str(d.get("booking_number") or "")
        if bk and bk not in iq_by_bk:
            iq_by_bk[bk] = d
    pkt_by_bk: dict[str, dict] = {}
    for d in pkt_docs:
        bk = str(d.get("booking_number") or "")
        if bk:
            pkt_by_bk[bk] = d
    contacts_by_bk = {str(d.get("booking_number")): d for d in contact_docs if d.get("booking_number")}
    def_by_bk: dict[str, dict] = {}
    for d in def_docs:
        latest = str(d.get("latest_booking_number") or "")
        if latest:
            def_by_bk[latest] = d
        for b in (d.get("booking_numbers") or []):
            if b:
                def_by_bk[str(b)] = d

    page_bond_total = 0.0
    page_premium_est = 0.0
    hot_count = 0
    outreach_ready_count = 0
    has_indemnitor_count = 0
    paperwork_ready_count = 0

    for lead in leads:
        attach_write_eligible(lead)
        bk = str(lead.get("booking_number") or "")
        pb = pb_by_bk.get(bk) or {}
        ab = ab_by_bk.get(bk) or {}
        iq = iq_by_bk.get(bk) or {}
        pkt = pkt_by_bk.get(bk) or {}
        ct = contacts_by_bk.get(bk) or {}
        df = def_by_bk.get(bk) or {}

        # Merge deduplicated indemnitors (active bond -> prospective -> intake)
        indemnitors: list[dict] = []
        seen_keys: set[tuple[str, str]] = set()
        for entry in (
            _extract_indemnitor_entries(ab, "active_bond")
            + _extract_indemnitor_entries(pb, "prospective")
        ):
            key = (entry["name"].lower(), entry["phone"])
            if key not in seen_keys:
                seen_keys.add(key)
                indemnitors.append(entry)

        # Intake cosigner
        intake_info = None
        if iq:
            iq_name = (iq.get("indemnitor_name") or iq.get("caller_name") or "").strip()
            iq_phone = _clean_phone(iq.get("indemnitor_phone") or iq.get("caller_phone") or iq.get("phone"))
            intake_info = {
                "status": str(iq.get("status") or "pending"),
                "source": str(iq.get("source") or "intake"),
                "cosigner_name": iq_name,
                "cosigner_phone": iq_phone,
                "relationship": str(iq.get("indemnitor_relationship") or "").strip(),
            }
            if iq_name or iq_phone:
                key = ((iq_name or "Cosigner").lower(), iq_phone)
                if key not in seen_keys:
                    seen_keys.add(key)
                    indemnitors.append({
                        "name": iq_name or "Intake Cosigner",
                        "phone": iq_phone,
                        "email": "",
                        "relationship": intake_info["relationship"],
                        "source": intake_info["source"],
                    })

        # Discovered family / relative contacts
        discovered_list = (
            ct.get("candidates")
            or ct.get("contacts")
            or ct.get("relatives")
            or []
        )
        discovered_count = len(discovered_list) if isinstance(discovered_list, list) else 0
        top_contact = None
        if isinstance(discovered_list, list):
            for c in discovered_list:
                if not isinstance(c, dict):
                    continue
                c_phone = _clean_phone(c.get("phone") or (c.get("phones")[0] if isinstance(c.get("phones"), list) and c.get("phones") else ""))
                c_name = str(c.get("name") or c.get("full_name") or "").strip()
                if c_phone or c_name:
                    top_contact = {
                        "name": c_name or "Relative",
                        "phone": c_phone,
                        "relationship": str(c.get("relationship") or c.get("type") or "").strip(),
                    }
                    break

        # ID photo count across defendant & prospective records
        id_count = max(_count_id_slots(df), _count_id_slots(pb))

        # Bond & premium math
        try:
            bond_val = float(lead.get("bond_amount") or 0)
        except (TypeError, ValueError):
            bond_val = 0.0
        charge_details = lead.get("charge_details") if isinstance(lead.get("charge_details"), list) else []
        est_prem = _estimate_premium(bond_val, charge_count=max(1, len(charge_details)))

        # Paperwork / Active Bond status
        packet_status = str(pkt.get("docuseal_status") or pkt.get("status") or "").strip().lower()
        active_status = str(ab.get("status") or "").strip().lower()
        if ab.get("poa_number") and not lead.get("poa_number"):
            lead["poa_number"] = ab["poa_number"]
        if ab.get("case_number") and not lead.get("case_number"):
            lead["case_number"] = ab["case_number"]

        primary_phone = (
            (indemnitors[0]["phone"] if indemnitors and indemnitors[0].get("phone") else "")
            or (top_contact["phone"] if top_contact and top_contact.get("phone") else "")
            or _clean_phone(df.get("phone"))
        )
        outreach_ready = bool(primary_phone or indemnitors or discovered_count > 0)

        # Surface FTA fields if stored inside extra_data
        extra = lead.get("extra_data") if isinstance(lead.get("extra_data"), dict) else {}
        if lead.get("fta_risk_score") is None and extra.get("fta_risk_score") is not None:
            lead["fta_risk_score"] = extra.get("fta_risk_score")
            lead["fta_risk_level"] = extra.get("fta_risk_level")
            lead["fta_risk_confidence"] = extra.get("fta_risk_confidence")

        repeat_arrests = int(df.get("total_arrests") or 1)
        has_case = bool(
            (str(lead.get("case_number") or "").strip() and str(lead.get("case_number")).strip() != bk)
            or any(
                isinstance(d, dict) and str(d.get("case_number") or d.get("caseNumber") or "").strip()
                for d in charge_details
            )
        )
        has_poa = bool(
            str(lead.get("poa_number") or "").strip()
            or any(
                isinstance(d, dict) and str(d.get("poa_number") or d.get("poa_full") or "").strip()
                for d in charge_details
            )
        )

        lead["desk"] = {
            "estimated_premium": est_prem,
            "write_eligible": bool(lead.get("write_eligible")),
            "indemnitors": indemnitors[:3],
            "indemnitor_count": len(indemnitors),
            "intake": intake_info,
            "discovered_contacts_count": discovered_count,
            "top_contact": top_contact,
            "primary_phone": primary_phone,
            "outreach_ready": outreach_ready,
            "outreach_stage": str(pb.get("stage") or "").strip(),
            "packet_status": packet_status,
            "active_bond_status": active_status,
            "active_poa": str(ab.get("poa_number") or lead.get("poa_number") or "").strip(),
            "active_surety": str(ab.get("surety") or ab.get("surety_id") or pkt.get("surety") or "").strip(),
            "id_photo_count": id_count,
            "repeat_arrests": repeat_arrests,
            "has_case": has_case,
            "has_poa": has_poa,
            "charge_count": len(charge_details),
        }

        if bond_val > 0:
            page_bond_total += bond_val
            page_premium_est += est_prem
        if (lead.get("lead_score") or 0) >= 70 or str(lead.get("lead_status") or "").lower() == "hot":
            hot_count += 1
        if outreach_ready:
            outreach_ready_count += 1
        if indemnitors:
            has_indemnitor_count += 1
        if bond_val > 0 and has_case:
            paperwork_ready_count += 1

    return {
        "page_bond_total": round(page_bond_total, 2),
        "page_premium_est": round(page_premium_est, 2),
        "hot_count": hot_count,
        "outreach_ready_count": outreach_ready_count,
        "has_indemnitor_count": has_indemnitor_count,
        "paperwork_ready_count": paperwork_ready_count,
    }
