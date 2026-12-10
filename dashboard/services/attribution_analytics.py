"""Attribution ROI, Offline Ad Conversion Exports, and Client Error Summaries.

Uses existing collections only (``intake_queue``, ``active_bonds``, ``payments``,
``error_log``) so tenant collection counts remain untouched. Never returns or
exports unhashed PII (names, phones, emails, SSNs, DOBs, DL numbers, or booking
numbers).
"""
from __future__ import annotations

import hashlib
import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from core.booking_identity import redacting_csv_writer

_ET_TZ = ZoneInfo("America/New_York")
_PAID_STATUSES = frozenset({"completed", "paid", "success", "succeeded", "approved", "settled"})
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CLICK_ID_KEYS = ("gclid", "wbraid", "gbraid", "fbclid", "msclkid")
_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def _clamp_days(days: int, minimum: int = 1, maximum: int = 365) -> int:
    try:
        val = int(days)
    except (TypeError, ValueError):
        val = 30
    return max(minimum, min(maximum, val))


def _parse_dt(value: Any) -> Optional[datetime]:
    """Coerce datetime or ISO date/timestamp string into UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            try:
                dt = datetime.strptime(raw[:10], "%Y-%m-%d")
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


def _num(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = re.sub(r"[^0-9.-]", "", str(value))
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


def _clean_dim(value: Any, default: str = "", max_len: int = 96) -> str:
    text = str(value or "").strip()
    if not text:
        return default
    if _EMAIL_RE.search(text) or _SSN_RE.search(text):
        return default
    return text[:max_len]


def _csv_safe(value: Any) -> str:
    """Escape formula-injection prefixes and control chars for CSV cells."""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if text and text[0] in _FORMULA_PREFIXES:
        text = "'" + text
    return text


def _has_click_id(landing: Dict[str, Any]) -> bool:
    return any(bool(_clean_dim(landing.get(k), max_len=128)) for k in _CLICK_ID_KEYS)


def _bond_landing(bond: Dict[str, Any], intakes_by_id: Dict[str, Dict[str, Any]], intakes_by_booking: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    raw_bond_landing = bond.get("landing")
    if isinstance(raw_bond_landing, dict) and raw_bond_landing:
        return raw_bond_landing
    intake_id = str(bond.get("intake_id") or "").strip()
    if intake_id and intake_id in intakes_by_id:
        candidate = intakes_by_id[intake_id].get("landing")
        if isinstance(candidate, dict) and candidate:
            return candidate
    booking = str(bond.get("booking_number") or bond.get("bond_case_id") or "").strip()
    if booking and booking in intakes_by_booking:
        candidate = intakes_by_booking[booking].get("landing")
        if isinstance(candidate, dict) and candidate:
            return candidate
    return {}


def _payment_lookup(payments: List[Dict[str, Any]]) -> Tuple[Dict[str, float], Dict[str, float]]:
    by_bond: Dict[str, float] = {}
    by_booking: Dict[str, float] = {}
    for pay in payments:
        status = str(pay.get("status") or "").strip().lower()
        if status not in _PAID_STATUSES:
            continue
        amt = _num(pay.get("amount"))
        if amt <= 0:
            continue
        bid = str(pay.get("bond_id") or pay.get("bond_case_id") or "").strip()
        bk = str(pay.get("booking_number") or "").strip()
        if bid:
            by_bond[bid] = by_bond.get(bid, 0.0) + amt
        if bk:
            by_booking[bk] = by_booking.get(bk, 0.0) + amt
    return by_bond, by_booking


def _bond_collected_amount(bond: Dict[str, Any], by_bond: Dict[str, float], by_booking: Dict[str, float]) -> float:
    total_paid = _num(bond.get("total_paid"))
    bid = str(bond.get("bond_case_id") or bond.get("bond_id") or "").strip()
    bk = str(bond.get("booking_number") or "").strip()
    paid_from_ledger = max(
        by_bond.get(bid, 0.0) if bid else 0.0,
        by_booking.get(bk, 0.0) if bk else 0.0,
    )
    return max(total_paid, paid_from_ledger)


def _bond_premium(bond: Dict[str, Any]) -> float:
    prem = _num(bond.get("premium"))
    if prem > 0:
        return prem
    amt = _num(bond.get("bond_amount"))
    return round(amt * 0.10, 2) if amt > 0 else 0.0


async def _collect_cursor(cursor) -> List[Dict[str, Any]]:
    """Collect rows across both Motor cursors and FakeDB test cursors."""
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(None)
    return [doc async for doc in cursor]


async def _load_attribution_inputs(db) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    intake_col = db["intake_queue"]
    bonds_col = db["active_bonds"]
    payments_col = db["payments"]

    intakes = await _collect_cursor(intake_col.find(
        {},
        {
            "_id": 0,
            "intake_id": 1,
            "source": 1,
            "status": 1,
            "created_at": 1,
            "defendant_county": 1,
            "matched_booking_number": 1,
            "promoted_to_booking": 1,
            "landing": 1,
        },
    ))

    bonds = await _collect_cursor(bonds_col.find(
        {},
        {
            "_id": 0,
            "intake_id": 1,
            "booking_number": 1,
            "bond_case_id": 1,
            "bond_id": 1,
            "county": 1,
            "bond_amount": 1,
            "premium": 1,
            "total_paid": 1,
            "payment_received": 1,
            "status": 1,
            "created_at": 1,
            "bond_date": 1,
            "landing": 1,
        },
    ))

    payments = await _collect_cursor(payments_col.find(
        {},
        {
            "_id": 0,
            "bond_id": 1,
            "bond_case_id": 1,
            "booking_number": 1,
            "intake_id": 1,
            "amount": 1,
            "status": 1,
            "timestamp": 1,
        },
    ))

    return intakes, bonds, payments


async def get_attribution_roi(db, days: int = 30) -> Dict[str, Any]:
    """Aggregate intake + bond + payment attribution ROI with zero PII."""
    clamped_days = _clamp_days(days)
    cutoff = datetime.now(timezone.utc) - timedelta(days=clamped_days)

    intakes_all, bonds_all, payments_all = await _load_attribution_inputs(db)
    pay_by_bond, pay_by_booking = _payment_lookup(payments_all)

    intakes_by_id: Dict[str, Dict[str, Any]] = {}
    intakes_by_booking: Dict[str, Dict[str, Any]] = {}
    intakes_in_window: List[Dict[str, Any]] = []

    for doc in intakes_all:
        iid = str(doc.get("intake_id") or "").strip()
        if iid:
            intakes_by_id[iid] = doc
        for bk_key in ("promoted_to_booking", "matched_booking_number"):
            bk = str(doc.get(bk_key) or "").strip()
            if bk:
                intakes_by_booking[bk] = doc
        dt = _parse_dt(doc.get("created_at"))
        if dt is None or dt >= cutoff:
            intakes_in_window.append(doc)

    # Index bonds matched to intakes or in window
    bonds_by_intake: Dict[str, Dict[str, Any]] = {}
    bonds_by_booking: Dict[str, Dict[str, Any]] = {}
    bonds_in_window: List[Dict[str, Any]] = []
    for bond in bonds_all:
        iid = str(bond.get("intake_id") or "").strip()
        bk = str(bond.get("booking_number") or "").strip()
        if iid and iid not in bonds_by_intake:
            bonds_by_intake[iid] = bond
        if bk and bk not in bonds_by_booking:
            bonds_by_booking[bk] = bond
        bdt = _parse_dt(bond.get("created_at")) or _parse_dt(bond.get("bond_date"))
        if bdt is None or bdt >= cutoff:
            bonds_in_window.append(bond)

    source_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    campaign_map: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    county_map: Dict[str, Dict[str, Any]] = {}
    referrer_map: Dict[str, Dict[str, Any]] = {}
    channel_map: Dict[str, Dict[str, Any]] = {}

    _CHANNEL_LABELS: Dict[str, str] = {
        "wix_webhook": "Website Wizard",
        "wix_portal": "Website Portal",
        "wix_contact": "Website Contact Form",
        "pin_portal": "Paperwork PIN Portal",
        "shannon_voice": "Voice AI (Brendan/Sofía)",
        "shannon": "Voice AI (Brendan/Sofía)",
        "elevenlabs_voice": "Voice AI (Brendan/Sofía)",
        "telegram": "Telegram Bot",
        "telegram_miniapp": "Telegram Mini-App",
        "telegram_mini_app": "Telegram Mini-App",
        "kiosk": "Lobby Kiosk",
        "walk_in": "Walk-In",
        "phone_call": "Phone Intake",
        "manual_entry": "Manual CRM",
    }

    attributed_intakes = 0
    click_id_intakes = 0
    matched_intakes = 0
    written_bonds = 0
    total_bond_value = 0.0
    total_premium = 0.0
    total_collected = 0.0
    counted_bond_keys: set[str] = set()

    for intake in intakes_in_window:
        landing = intake.get("landing") if isinstance(intake.get("landing"), dict) else {}
        if landing:
            attributed_intakes += 1
        has_click = _has_click_id(landing)
        if has_click:
            click_id_intakes += 1

        matched_bk = str(
            intake.get("promoted_to_booking")
            or intake.get("matched_booking_number")
            or ""
        ).strip()
        if matched_bk:
            matched_intakes += 1

        iid = str(intake.get("intake_id") or "").strip()
        linked_bond = bonds_by_intake.get(iid) or (bonds_by_booking.get(matched_bk) if matched_bk else None)
        bond_amt = _num(linked_bond.get("bond_amount")) if linked_bond else 0.0
        prem = _bond_premium(linked_bond) if linked_bond else 0.0
        collected = _bond_collected_amount(linked_bond, pay_by_bond, pay_by_booking) if linked_bond else 0.0

        if linked_bond:
            bkey = str(linked_bond.get("bond_case_id") or linked_bond.get("booking_number") or iid)
            counted_bond_keys.add(bkey)
            written_bonds += 1
            total_bond_value += bond_amt
            total_premium += prem
            total_collected += collected

        utm_source = _clean_dim(landing.get("utm_source"), default="(direct)")
        utm_medium = _clean_dim(landing.get("utm_medium"), default="(none)")
        utm_campaign = _clean_dim(landing.get("utm_campaign"), default="(none)")
        county = _clean_dim(
            landing.get("landing_county")
            or landing.get("county_hint")
            or intake.get("defendant_county"),
            default="(unspecified)",
        )
        referrer = _clean_dim(landing.get("referrer_host"), default="")

        src_key = (utm_source, utm_medium)
        if src_key not in source_map:
            source_map[src_key] = {
                "utm_source": utm_source,
                "utm_medium": utm_medium,
                "intakes": 0,
                "matched": 0,
                "written_bonds": 0,
                "click_ids": 0,
                "total_bond_value": 0.0,
                "total_premium": 0.0,
                "total_collected": 0.0,
            }
        sr = source_map[src_key]
        sr["intakes"] += 1
        sr["matched"] += 1 if matched_bk else 0
        sr["click_ids"] += 1 if has_click else 0
        if linked_bond:
            sr["written_bonds"] += 1
            sr["total_bond_value"] += bond_amt
            sr["total_premium"] += prem
            sr["total_collected"] += collected

        if utm_campaign != "(none)" or landing:
            camp_key = (utm_campaign, utm_source, utm_medium)
            if camp_key not in campaign_map:
                campaign_map[camp_key] = {
                    "utm_campaign": utm_campaign,
                    "utm_source": utm_source,
                    "utm_medium": utm_medium,
                    "intakes": 0,
                    "written_bonds": 0,
                    "total_premium": 0.0,
                    "total_collected": 0.0,
                }
            cr = campaign_map[camp_key]
            cr["intakes"] += 1
            if linked_bond:
                cr["written_bonds"] += 1
                cr["total_premium"] += prem
                cr["total_collected"] += collected

        if county not in county_map:
            county_map[county] = {
                "landing_county": county,
                "intakes": 0,
                "matched": 0,
                "written_bonds": 0,
                "total_bond_value": 0.0,
                "total_premium": 0.0,
                "total_collected": 0.0,
            }
        co_row = county_map[county]
        co_row["intakes"] += 1
        co_row["matched"] += 1 if matched_bk else 0
        if linked_bond:
            co_row["written_bonds"] += 1
            co_row["total_bond_value"] += bond_amt
            co_row["total_premium"] += prem
            co_row["total_collected"] += collected

        if referrer:
            if referrer not in referrer_map:
                referrer_map[referrer] = {
                    "referrer_host": referrer,
                    "intakes": 0,
                    "written_bonds": 0,
                    "total_premium": 0.0,
                }
            rr = referrer_map[referrer]
            rr["intakes"] += 1
            if linked_bond:
                rr["written_bonds"] += 1
                rr["total_premium"] += prem

        raw_ch = str(intake.get("source") or "direct").strip().lower()
        ch_label = _CHANNEL_LABELS.get(raw_ch, raw_ch.replace("_", " ").title() if raw_ch else "Direct")
        if ch_label not in channel_map:
            channel_map[ch_label] = {
                "channel": ch_label,
                "source_key": raw_ch or "direct",
                "intakes": 0,
                "matched": 0,
                "written_bonds": 0,
                "total_bond_value": 0.0,
                "total_premium": 0.0,
                "total_collected": 0.0,
            }
        ch_row = channel_map[ch_label]
        ch_row["intakes"] += 1
        ch_row["matched"] += 1 if matched_bk else 0
        if linked_bond:
            ch_row["written_bonds"] += 1
            ch_row["total_bond_value"] += bond_amt
            ch_row["total_premium"] += prem
            ch_row["total_collected"] += collected

    # Include click-conversion readiness counts from bonds in window
    google_clicks = 0
    meta_clicks = 0
    for bond in bonds_in_window:
        landing = _bond_landing(bond, intakes_by_id, intakes_by_booking)
        if _clean_dim(landing.get("gclid"), max_len=128):
            google_clicks += 1
        if _clean_dim(landing.get("fbclid"), max_len=128):
            meta_clicks += 1

    def _finalize(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for r in rows:
            intakes_n = r.get("intakes", 0)
            bonds_n = r.get("written_bonds", 0)
            r["conversion_rate"] = round((bonds_n / intakes_n) * 100, 1) if intakes_n > 0 else 0.0
            for money_key in ("total_bond_value", "total_premium", "total_collected"):
                if money_key in r:
                    r[money_key] = round(r[money_key], 2)
        rows.sort(
            key=lambda x: (x.get("total_premium", 0.0), x.get("written_bonds", 0), x.get("intakes", 0)),
            reverse=True,
        )
        return rows

    total_intakes = len(intakes_in_window)
    return {
        "success": True,
        "days": clamped_days,
        "summary": {
            "total_intakes": total_intakes,
            "attributed_intakes": attributed_intakes,
            "click_id_intakes": click_id_intakes,
            "matched_intakes": matched_intakes,
            "written_bonds": written_bonds,
            "conversion_rate": round((written_bonds / total_intakes) * 100, 1) if total_intakes > 0 else 0.0,
            "total_bond_value": round(total_bond_value, 2),
            "total_premium": round(total_premium, 2),
            "total_collected": round(total_collected, 2),
            "google_click_conversions": google_clicks,
            "meta_click_conversions": meta_clicks,
        },
        "by_source": _finalize(list(source_map.values())),
        "by_campaign": _finalize(list(campaign_map.values())),
        "by_county": _finalize(list(county_map.values())),
        "by_referrer": _finalize(list(referrer_map.values())),
        "by_referral_source": _finalize(list(channel_map.values())),
    }


async def get_offline_conversions(db, days: int = 30) -> Dict[str, Any]:
    """Return zero-PII ad conversion events joined from bonds -> intake attribution."""
    clamped_days = _clamp_days(days)
    cutoff = datetime.now(timezone.utc) - timedelta(days=clamped_days)

    intakes_all, bonds_all, payments_all = await _load_attribution_inputs(db)
    pay_by_bond, pay_by_booking = _payment_lookup(payments_all)

    intakes_by_id: Dict[str, Dict[str, Any]] = {}
    intakes_by_booking: Dict[str, Dict[str, Any]] = {}
    for doc in intakes_all:
        iid = str(doc.get("intake_id") or "").strip()
        if iid:
            intakes_by_id[iid] = doc
        for bk_key in ("promoted_to_booking", "matched_booking_number"):
            bk = str(doc.get(bk_key) or "").strip()
            if bk:
                intakes_by_booking[bk] = doc

    conversions: List[Dict[str, Any]] = []
    google_ready = 0
    meta_ready = 0
    total_value = 0.0

    for bond in bonds_all:
        bdt = _parse_dt(bond.get("created_at")) or _parse_dt(bond.get("bond_date"))
        if bdt is not None and bdt < cutoff:
            continue
        landing = _bond_landing(bond, intakes_by_id, intakes_by_booking)
        if not landing:
            continue

        gclid = _clean_dim(landing.get("gclid"), max_len=128)
        gbraid = _clean_dim(landing.get("gbraid"), max_len=128)
        wbraid = _clean_dim(landing.get("wbraid"), max_len=128)
        fbclid = _clean_dim(landing.get("fbclid"), max_len=128)
        msclkid = _clean_dim(landing.get("msclkid"), max_len=128)
        if not any((gclid, gbraid, wbraid, fbclid, msclkid)):
            continue

        collected = _bond_collected_amount(bond, pay_by_bond, pay_by_booking)
        value = round(collected if collected > 0 else _bond_premium(bond), 2)
        dt_utc = bdt or datetime.now(timezone.utc)
        dt_et = dt_utc.astimezone(_ET_TZ)

        bond_ref = str(bond.get("bond_case_id") or bond.get("bond_id") or bond.get("booking_number") or "").strip()
        intake_ref = str(bond.get("intake_id") or "").strip()
        conversion_id = hashlib.sha256(f"{bond_ref}|{intake_ref}".encode("utf-8")).hexdigest()[:24]

        if gclid:
            google_ready += 1
        if fbclid:
            meta_ready += 1
        total_value += value

        conversions.append({
            "conversion_id": conversion_id,
            "conversion_time_et": dt_et.strftime("%Y-%m-%d %H:%M:%S"),
            "event_time_unix": int(dt_utc.timestamp()),
            "value": value,
            "currency": "USD",
            "gclid": gclid,
            "gbraid": gbraid,
            "wbraid": wbraid,
            "fbclid": fbclid,
            "msclkid": msclkid,
            "utm_source": _clean_dim(landing.get("utm_source")),
            "utm_medium": _clean_dim(landing.get("utm_medium")),
            "utm_campaign": _clean_dim(landing.get("utm_campaign")),
            "landing_county": _clean_dim(landing.get("landing_county") or landing.get("county_hint") or bond.get("county")),
        })

    conversions.sort(key=lambda c: c["event_time_unix"], reverse=True)
    return {
        "success": True,
        "days": clamped_days,
        "summary": {
            "total_conversions": len(conversions),
            "google_ads_ready": google_ready,
            "meta_ads_ready": meta_ready,
            "total_value": round(total_value, 2),
        },
        "conversions": conversions,
    }


def format_google_ads_csv(conversions: List[Dict[str, Any]]) -> str:
    """Format Google Ads Offline Click Conversions CSV (zero PII)."""
    buf = io.StringIO()
    buf.write("Parameters:TimeZone=America/New_York\n")
    writer = redacting_csv_writer(buf, lineterminator="\n")
    writer.writerow([
        "Google Click ID",
        "Conversion Name",
        "Conversion Time",
        "Conversion Value",
        "Conversion Currency",
        "Order ID",
    ])
    for row in conversions:
        gclid = _csv_safe(row.get("gclid"))
        if not gclid:
            continue
        writer.writerow([
            gclid,
            "Bail Bond Written",
            _csv_safe(row.get("conversion_time_et")),
            f"{_num(row.get('value')):.2f}",
            _csv_safe(row.get("currency") or "USD"),
            _csv_safe(row.get("conversion_id")),
        ])
    return buf.getvalue()


def format_meta_csv(conversions: List[Dict[str, Any]]) -> str:
    """Format Meta Offline Conversions CSV using hashed event_id + fbc (zero PII)."""
    buf = io.StringIO()
    writer = redacting_csv_writer(buf, lineterminator="\n")
    writer.writerow([
        "event_name",
        "event_time",
        "value",
        "currency",
        "fbc",
        "action_source",
        "event_id",
    ])
    for row in conversions:
        fbclid = _csv_safe(row.get("fbclid"))
        if not fbclid:
            continue
        event_time = int(row.get("event_time_unix") or 0)
        fbc = f"fb.1.{event_time * 1000}.{fbclid}"
        writer.writerow([
            "Purchase",
            event_time,
            f"{_num(row.get('value')):.2f}",
            _csv_safe(row.get("currency") or "USD"),
            _csv_safe(fbc),
            "system_generated",
            _csv_safe(row.get("conversion_id")),
        ])
    return buf.getvalue()


async def get_client_error_summary(db, days: int = 7) -> Dict[str, Any]:
    """Summarize recent zero-PII client-side error beacons from ``error_log``."""
    clamped_days = _clamp_days(days, minimum=1, maximum=90)
    cutoff = datetime.now(timezone.utc) - timedelta(days=clamped_days)

    err_col = db["error_log"]
    docs = await _collect_cursor(err_col.find(
        {"source": {"$regex": r"^client\."}},
        {
            "_id": 0,
            "timestamp": 1,
            "source": 1,
            "message": 1,
            "context": 1,
        },
    ))

    by_surface: Dict[str, int] = {}
    grouped: Dict[str, Dict[str, Any]] = {}
    total_errors = 0

    for doc in docs:
        ts = _parse_dt(doc.get("timestamp"))
        if ts is not None and ts < cutoff:
            continue
        total_errors += 1
        ctx = doc.get("context") if isinstance(doc.get("context"), dict) else {}
        surface = _clean_dim(ctx.get("surface") or str(doc.get("source") or "").replace("client.", ""), default="unknown")
        by_surface[surface] = by_surface.get(surface, 0) + 1

        fp = _clean_dim(ctx.get("fingerprint"), default="") or hashlib.sha256(
            f"{surface}|{doc.get('message', '')}".encode("utf-8")
        ).hexdigest()[:16]

        ts_iso = ts.isoformat() if ts else ""
        if fp not in grouped:
            grouped[fp] = {
                "fingerprint": fp,
                "surface": surface,
                "error_type": _clean_dim(ctx.get("error_type"), default="onerror"),
                "message": _clean_dim(doc.get("message"), default="Client error", max_len=160),
                "source_file": _clean_dim(ctx.get("source_file"), default=""),
                "lineno": int(ctx.get("lineno") or 0),
                "count": 0,
                "last_seen": ts_iso,
            }
        entry = grouped[fp]
        entry["count"] += 1
        if ts_iso and (not entry["last_seen"] or ts_iso > entry["last_seen"]):
            entry["last_seen"] = ts_iso

    top_errors = sorted(
        grouped.values(),
        key=lambda x: (x["count"], x["last_seen"]),
        reverse=True,
    )[:10]

    return {
        "success": True,
        "days": clamped_days,
        "total_errors": total_errors,
        "by_surface": dict(sorted(by_surface.items(), key=lambda kv: kv[1], reverse=True)),
        "top_errors": top_errors,
    }
