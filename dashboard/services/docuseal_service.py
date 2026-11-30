"""
ShamrockLeads — DocuSeal E-Sign Service
=======================================
Self-hosted open-source e-sign client (replaces SignNow for *new* packets).

Upstream: https://github.com/docusealco/docuseal
Ops:      docker compose --profile paperwork up -d
Public:   DOCUSEAL_URL (default https://sign.shamrockbailbonds.biz)
Docs:     docs/PAPERWORK_PORTAL_DOCUSEAL.md

Cost posture (S1):
  - Self-host OSS — $0 software, unlimited UI signers
  - Use submitter **sign links** (`/s/{slug}`) — not paid Pro embed path
  - Archive completed PDFs via our Google Drive Completed Bonds helper

Auth header: X-Auth-Token: {DOCUSEAL_API_KEY}
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Mapping, Optional, Union

from core.booking_identity import public_booking_number
from urllib.parse import urljoin

import httpx

from dashboard.services.defendant_delivery_authorization import (
    authorized_defendant_delivery_snapshot,
)

logger = logging.getLogger(__name__)

# Default public host for self-hosted DocuSeal
DEFAULT_DOCUSEAL_URL = "https://sign.shamrockbailbonds.biz"

# Completed Bonds Drive folder (also COMPLETED_BONDS_FOLDER_ID / GOOGLE_DRIVE_OUTPUT_FOLDER_ID)
DEFAULT_COMPLETED_BONDS_FOLDER = "1WnjwtxoaoXVW8_B6s-0ftdCPf_5WfKgs"

# Role names MUST match DocuSeal template submitter names exactly.
# Live templates (OSI=1, Palmetto=5; OSI clone=4 still present) use lowercase submitter roles:
#   bondsman | indemnitor | defendant | coindemnitor
# Note: DocuSeal template *editor* UI may filter field ownership to "bondsman" only —
# that is the field-assignment filter, NOT the submission recipient role list.
# Multi-submitter create uses POST /api/submissions with submitters[].role matching these strings.
ROLE_INDEMNITOR = "indemnitor"
ROLE_DEFENDANT = "defendant"
ROLE_CO_INDEMNITOR = "coindemnitor"
ROLE_BONDSMAN = "bondsman"
ROLE_INDEMNITOR_N = "coindemnitor"  # template only has one co-role; reuse coindemnitor


def _safe_money(val: Any) -> float:
    """Parse currency-ish values without raising; None/blank → 0.0."""
    if val is None or isinstance(val, (dict, list, tuple, set)):
        return 0.0
    if isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        try:
            f = float(val)
            if f != f:  # NaN
                return 0.0
            return f
        except (ValueError, TypeError, OverflowError):
            return 0.0
    if not isinstance(val, str):
        return 0.0
    s = val.strip()
    if not s or s.lower() in ("none", "null", "n/a", "tbd"):
        return 0.0
    # Keep digits, dot, minus
    cleaned = "".join(ch for ch in s if ch.isdigit() or ch in ".-")
    if cleaned in ("", ".", "-", "-."):
        return 0.0
    try:
        return float(cleaned)
    except (ValueError, TypeError):
        return 0.0


def _number_to_words(n: int) -> str:
    """Integer to English words (USD dollars portion). Safe for n >= 0."""
    try:
        n = int(n)
    except (ValueError, TypeError):
        return "Zero"
    if n < 0:
        return "Zero"
    if n == 0:
        return "Zero"
    units = [
        "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
        "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen",
        "Eighteen", "Nineteen",
    ]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
    if n < 20:
        return units[n]
    if n < 100:
        return tens[n // 10] + (" " + units[n % 10] if n % 10 != 0 else "")
    if n < 1000:
        return units[n // 100] + " Hundred" + (" " + _number_to_words(n % 100) if n % 100 != 0 else "")
    if n < 1_000_000:
        return _number_to_words(n // 1000) + " Thousand" + (
            " " + _number_to_words(n % 1000) if n % 1000 != 0 else ""
        )
    if n < 1_000_000_000:
        return _number_to_words(n // 1_000_000) + " Million" + (
            " " + _number_to_words(n % 1_000_000) if n % 1_000_000 != 0 else ""
        )
    return str(n)


def _amount_to_words(val: Any) -> str:
    """Currency amount → 'Five Thousand and 00/100' style (never raises)."""
    clean = _safe_money(val)
    if clean <= 0:
        return ""
    dollars = int(clean)
    cents = int(round((clean - dollars) * 100))
    if cents >= 100:
        dollars += 1
        cents = 0
    return f"{_number_to_words(dollars)} and {cents:02d}/100"


def _role_for_indemnitor_index(idx: int) -> str:
    """Map indemnitor list index → DocuSeal template role name."""
    if idx <= 0:
        return ROLE_INDEMNITOR
    if idx == 1:
        return ROLE_CO_INDEMNITOR
    return ROLE_INDEMNITOR_N.format(n=idx + 1)


def _nonempty_party(p: Any) -> bool:
    """True if party dict has usable name, email, or phone."""
    if not isinstance(p, dict):
        return False
    for k in ("name", "full_name", "email", "phone", "first_name", "firstName", "last_name", "lastName"):
        v = p.get(k)
        if v is not None and str(v).strip():
            return True
    return False


def _text(*vals: Any) -> str:
    """First non-empty scalar as a stripped string."""
    for val in vals:
        if val is None or isinstance(val, (dict, list, tuple, set, bool)):
            continue
        text = str(val).strip()
        if text and text.lower() not in ("none", "null", "n/a", "tbd"):
            return text
    return ""


def _field_names_for_packet(surety_id: str, template_id: Any) -> set:
    """Names on the template this submission will use.

    The live name list wins. The charge-capacity record is the fallback.
    An unknown id uses the surety's default record, which is template 5
    for Palmetto.
    """
    from dashboard.services.charge_verbatim import capacity_record
    from dashboard.services.docuseal_signing_ux import field_names_for_template_id
    from dashboard.services.surety_registry import template_id_for

    tid = template_id
    if tid in (None, ""):
        tid = template_id_for(surety_id)
    live = field_names_for_template_id(tid)
    if live:
        return set(live)
    return set(capacity_record(surety_id, tid).get("field_names") or [])


def _schedule_date(*vals: Any) -> str:
    """Calendar date for Schedule A in the office timezone (America/New_York).

    A date-only value is kept. An instant is converted before the calendar
    day is taken, so a payment after midnight UTC still shows the local day.
    """
    text = _text(*vals)
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        if "T" in text:
            from dashboard.services.ar_math import as_utc, local_datetime

            parsed = as_utc(text)
            if parsed is not None:
                return local_datetime(parsed).date().isoformat()
        return text[:10]
    return text


def _office_now() -> datetime:
    """Printed form clock in America/New_York, the same zone as Schedule A.

    A UTC instant after local midnight still belongs to the previous office day.
    """
    from dashboard.services.ar_math import local_datetime

    return local_datetime(datetime.now(timezone.utc))


def _schedule_money(*vals: Any) -> str:
    """First positive amount, in the same dollar form as the bond total."""
    for val in vals:
        amount = _safe_money(val)
        if amount > 0:
            return f"${amount:,.2f}"
    return ""


# A payments-collection row is confirmed only with one of these statuses.
# A blank, pending, or declined status is not a receipt.
_CONFIRMED_PAYMENT_STATUSES = frozenset({
    "approved",
    "captured",
    "collected",
    "complete",
    "completed",
    "ok",
    "paid",
    "received",
    "settled",
    "success",
    "successful",
})


def _row_kind(row: Mapping[str, Any]) -> str:
    return str(row.get("entry_kind") or row.get("type") or row.get("kind") or "").strip().lower()


def _row_ref(row: Mapping[str, Any]) -> str:
    return str(
        row.get("stripe_swipe_ref")
        or row.get("reference")
        or row.get("reference_id")
        or ""
    ).strip()


def _is_write_time_down_placeholder(row: Mapping[str, Any]) -> bool:
    """The Write Bond plan row, not a collected down-payment receipt."""
    ref = _row_ref(row).lower()
    if ref.startswith("write-bond-down:"):
        return True
    kind = _row_kind(row)
    source = str(row.get("source") or "").strip().lower()
    if kind == "down_payment" and source == "write_bond":
        return True
    status = str(row.get("status") or row.get("payment_status") or "").strip().lower()
    return kind == "down_payment" and status not in _CONFIRMED_PAYMENT_STATUSES


def _payment_row_confirmed(row: Mapping[str, Any]) -> bool:
    """True when a payments or transactions row is a collected receipt.

    A completed ``down_payment`` row is the cash, check, or card receipt
    recorded with the payment plan. The write-time plan placeholder is not.
    """
    if _is_write_time_down_placeholder(row):
        return False
    status = str(row.get("status") or row.get("payment_status") or "").strip().lower()
    return status in _CONFIRMED_PAYMENT_STATUSES


def _county_scope_key(value: str) -> str:
    """One key for Lee, Lee County, and Lee Co.

    Case-fold, collapse whitespace, and drop a trailing County or Co.
    A different county name stays different.
    """
    from dashboard.services.place_identity import parse_place

    name, _state = parse_place(value)
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    name = re.sub(r"\s+co\.?$", "", name, flags=re.IGNORECASE).strip()
    return name.casefold()


def _case_scope(row: Mapping[str, Any]) -> Dict[str, str]:
    """Identity fields that tie a receipt to one bonded case."""
    pairs = (
        ("bond_case_id", "bond_case_id"),
        ("Bond_Case_ID", "bond_case_id"),
        ("case_number", "case_number"),
        ("Case_Number", "case_number"),
        ("county", "county"),
        ("state", "state"),
        ("packet_id", "packet_id"),
        ("Packet_ID", "packet_id"),
    )
    found: Dict[str, str] = {}
    for source, dest in pairs:
        text = _text(row.get(source))
        if not text or dest in found:
            continue
        if dest == "county":
            key = _county_scope_key(text)
            if key:
                found[dest] = key
        else:
            found[dest] = text.casefold()
    return found


def _packet_can_scope(packet: Mapping[str, Any]) -> bool:
    scope = _case_scope(packet)
    return bool(scope.get("bond_case_id") or scope.get("case_number") or scope.get("county"))


def _scope_relation(row: Mapping[str, Any], packet: Mapping[str, Any]) -> str:
    """``match``, ``conflict``, or ``unbound`` against this packet."""
    row_scope = _case_scope(row)
    if not row_scope:
        return "unbound"
    packet_scope = _case_scope(packet)
    overlapped = False
    for key, value in row_scope.items():
        if key == "state":
            continue
        expected = packet_scope.get(key)
        if not expected:
            continue
        overlapped = True
        if expected != value:
            return "conflict"
    row_state = row_scope.get("state")
    packet_state = packet_scope.get("state")
    if row_scope.get("county") and row_state and packet_state and row_state != packet_state:
        return "conflict"
    if overlapped:
        return "match"
    return "conflict"


def _rows_for_this_case(rows: Any, packet: Mapping[str, Any]) -> List[dict]:
    """Keep receipts for this case. A second case under the same booking drops the rest.

    Rows with no case fields count only when every bound row matches this
    packet. A row bound to another county, state, case, or bond case is
    excluded, and unbound rows in that mix are excluded with it.
    """
    if not isinstance(rows, list) or not _packet_can_scope(packet):
        return []
    classified = []
    for row in rows:
        if isinstance(row, dict):
            classified.append((row, _scope_relation(row, packet)))
    if any(relation == "conflict" for _row, relation in classified):
        return [row for row, relation in classified if relation == "match"]
    return [row for row, relation in classified if relation in ("match", "unbound")]


# Kinds a collected payments row uses that later_payments does not treat as a receipt.
# The display copy is a payment. The stored row is not rewritten.
_DISPLAY_RECEIPT_KINDS = frozenset({"down_payment", "installment"})


def _receipt_copy(row: Mapping[str, Any]) -> dict:
    """Collected down-payment and installment receipts count as payments for display."""
    copy = dict(row)
    if _row_kind(copy) in _DISPLAY_RECEIPT_KINDS:
        copy["type"] = "payment"
        copy["entry_kind"] = "payment"
    return copy


def _packet_id_of(row: Mapping[str, Any]) -> str:
    return _text(row.get("packet_id"), row.get("Packet_ID"))


def _receipt_for_schedule(row: Mapping[str, Any], packet: Mapping[str, Any]) -> dict:
    """Display copy. A packet-bound cash receipt with no booking number uses the packet's."""
    copy = _receipt_copy(row)
    row_packet = _packet_id_of(copy).casefold()
    packet_packet = _packet_id_of(packet).casefold()
    if not row_packet or row_packet != packet_packet:
        return copy
    if not _text(copy.get("booking_number"), copy.get("Booking_Number")):
        booking = _text(packet.get("booking_number"), packet.get("Booking_Number"))
        if booking:
            copy["booking_number"] = booking
    if not _text(copy.get("method")):
        method = _text(copy.get("payment_method"), copy.get("Payment_Method"))
        if method:
            copy["method"] = method
    return copy


def confirmed_paid_for_schedule(bond_data: Mapping[str, Any]) -> Dict[str, Any]:
    """Collected premium for Schedule A.

    Reads ledger rows and payment rows already on the packet. The write-time
    ``down_payment_amount`` is a plan figure and is not a receipt. A Write Bond
    ledger placeholder (``write-bond-down:`` or an unconfirmed ``down_payment``
    row) is excluded.     A completed ``down_payment`` or ``installment`` receipt is counted.
    A completed cash receipt stored on this ``packet_id`` with no booking number
    is counted. Rows bound to another case or packet are excluded.
    """
    from dashboard.services.ar_math import later_payments

    data = bond_data if isinstance(bond_data, Mapping) else {}
    booking = _text(data.get("booking_number"))
    ledger = data.get("ledger_entries")
    if not isinstance(ledger, list):
        ledger = data.get("financial_ledger") if isinstance(data.get("financial_ledger"), list) else []
    ledger = _rows_for_this_case(ledger, data)
    transactions = [
        _receipt_for_schedule(row, data)
        for row in _rows_for_this_case(data.get("transactions"), data)
        if _payment_row_confirmed(row)
    ]
    for row in _rows_for_this_case(data.get("payments"), data):
        if _payment_row_confirmed(row):
            transactions.append(_receipt_for_schedule(row, data))
    summary = later_payments({"booking_number": booking}, ledger, transactions)
    items = [
        item for item in summary["items"]
        if item.get("kind") == "payment" and int(item.get("amount_cents") or 0) > 0
    ]
    return {"net_cents": int(summary["cents"]), "items": items}


def _schedule_cents(cents: int) -> str:
    from dashboard.services.ar_math import cents_to_dollars

    text = cents_to_dollars(int(cents))
    if text.startswith("-"):
        return f"-${text[1:]}"
    return f"${text}"


def schedule_a_money_lines(bond_data: Mapping[str, Any], premium_amount: Any) -> List[str]:
    """Amount paid and balance due for Schedule A.

    Amount paid is the confirmed ledger total. With no confirmed payment the
    line is ``$0.00`` and the balance is the full premium, not the financed
    remainder that assumes the down payment was collected.
    """
    from dashboard.services.ar_math import to_cents

    paid = confirmed_paid_for_schedule(bond_data)
    lines: List[str] = []
    items = list(paid["items"])
    item_cents = sum(int(item.get("amount_cents") or 0) for item in items)
    # A refund changes the net without sharing one method and date.
    # Print the net receipt in that case. Otherwise each collected row
    # keeps its own method and date.
    if paid["net_cents"] <= 0 or not items:
        lines.append("Amount paid: $0.00")
    elif item_cents != int(paid["net_cents"]):
        lines.append(f"Amount paid: {_schedule_cents(int(paid['net_cents']))}")
    else:
        for item in items:
            bits = [_schedule_cents(int(item.get("amount_cents") or 0))]
            method = _text(item.get("method"))
            when = _schedule_date(item.get("timestamp"))
            if method:
                bits.append(method)
            if when:
                bits.append(when)
            lines.append("Amount paid: " + " ".join(bits))
    premium_cents = to_cents(premium_amount)
    balance_cents = premium_cents - int(paid["net_cents"])
    due = _schedule_date(
        bond_data.get("balance_due_date"),
        bond_data.get("next_payment_due"),
        bond_data.get("first_payment_due_date"),
    )
    balance_line = f"Balance due: {_schedule_cents(balance_cents)}"
    if due:
        balance_line += f" due {due}"
    lines.append(balance_line)
    return lines


async def attach_schedule_payment_sources(bond_data: Dict[str, Any], template_id: Any) -> None:
    """Copy confirmed ledger and payment rows onto the packet for display.

    Does not write a payment, a ledger row, or a charge. A read that fails or
    times out raises ``DocuSealPacketValidationError`` so the packet is not
    generated with Amount paid $0.00. An empty successful read is unpaid.
    """
    if not isinstance(bond_data, dict):
        return
    if "ledger_entries" in bond_data or "financial_ledger" in bond_data:
        return
    surety_id = str(bond_data.get("surety_id") or bond_data.get("surety") or "")
    if "schedule_a" not in _field_names_for_packet(surety_id, template_id):
        return
    booking = _text(bond_data.get("booking_number"))
    packet_id = _text(bond_data.get("packet_id"), bond_data.get("Packet_ID"))
    ledger: List[Any] = []
    payments: List[Any] = []
    transactions: List[Any] = []
    clauses: List[dict] = []
    if booking:
        from dashboard.services.ar_math import booking_key

        keys = [booking]
        upper = booking_key(booking)
        if upper and upper not in keys:
            keys.append(upper)
        clauses.append({"booking_number": {"$in": keys}})
    if packet_id:
        clauses.append({"packet_id": packet_id})
        clauses.append({"Packet_ID": packet_id})
    if clauses:
        try:
            from dashboard.extensions import get_collection

            query = clauses[0] if len(clauses) == 1 else {"$or": clauses}
            ledger = await get_collection("financial_ledger").find(query).to_list(None)
            payments = await get_collection("payments").find(query).to_list(None)
            transactions = await get_collection("transactions").find(query).to_list(None)
        except Exception as exc:
            logger.warning(
                "[docuseal] confirmed payment read failed: %s",
                type(exc).__name__,
            )
            raise DocuSealPacketValidationError(
                "DocuSeal packet blocked: confirmed payments could not be read. "
                "Schedule A is not printed as $0.00 paid."
            ) from None
    bond_data["ledger_entries"] = list(ledger or [])
    if not isinstance(bond_data.get("transactions"), list):
        bond_data["transactions"] = list(transactions or [])
    if not isinstance(bond_data.get("payments"), list):
        bond_data["payments"] = list(payments or [])


def _writing_agent_name(data: Optional[Dict[str, Any]]) -> str:
    """Agent already on the bond. Empty when absent. Never the template sample."""
    from dashboard.bond_pdf_service import writing_agent_name

    return writing_agent_name(data if isinstance(data, dict) else None)


def _writing_agent_license(data: Optional[Dict[str, Any]]) -> str:
    from dashboard.bond_pdf_service import writing_agent_license

    return writing_agent_license(data if isinstance(data, dict) else None)


def _person_text(person: Any, *keys: str) -> str:
    if not isinstance(person, dict):
        return ""
    return _text(*(person.get(key) for key in keys))


def _split_full_name(name: str) -> tuple[str, str, str]:
    """Return (first, middle, last) from 'DOE, JOHN A' or 'John A Doe'.

    A trailing Jr/Sr/II/III/IV/V is not the last name.
    """
    raw = (name or "").strip()
    if not raw:
        return "", "", ""
    if "," in raw:
        last, rest = [part.strip() for part in raw.split(",", 1)]
        last_parts = _strip_name_suffix(last.split())
        parts = _strip_name_suffix(rest.split())
        first = parts[0] if parts else ""
        middle = " ".join(parts[1:]) if len(parts) > 1 else ""
        return first, middle, " ".join(last_parts)
    parts = _strip_name_suffix(raw.split())
    if not parts:
        return "", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


# Printed defendant line is "Last, First". Suffixes are not a last name.
_DEFENDANT_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})
_APOSTROPHE_CHARS = dict.fromkeys("`'´’‘ʻʼ", "'")


def _letters_are_all_caps(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and all(ch.isupper() for ch in letters)


def _simple_name_cap(token: str) -> str:
    if not token:
        return ""
    return token[0].upper() + token[1:].lower()


def _title_case_name_token(token: str) -> str:
    """Title-case one all-caps token. Mixed-case input never reaches here.

    A leading TEST- marker stays uppercase so the synthetic namespace is
    still TEST-. Mc and apostrophes are capped on the following letter
    (McDonald, O'Neal). A surname that only begins with Mac, such as
    Macias, is capitalized normally. Each hyphen segment is capped on its own.
    """
    if not token:
        return ""
    if "-" in token:
        parts = token.split("-")
        cased: List[str] = []
        for index, part in enumerate(parts):
            if index == 0 and part.upper() == "TEST":
                cased.append("TEST")
            else:
                cased.append(_title_case_name_token(part))
        return "-".join(cased)
    normalized = "".join(_APOSTROPHE_CHARS.get(ch, ch) for ch in token)
    if "'" in normalized:
        left, right = normalized.split("'", 1)
        return _title_case_name_token(left) + "'" + _title_case_name_token(right)
    low = normalized.lower()
    # McDonald, not Macias. A Mac- surname stays one normally capped word.
    if (
        low.startswith("mc")
        and not low.startswith("mac")
        and len(normalized) > 3
        and normalized[2].isalpha()
    ):
        return "Mc" + _simple_name_cap(normalized[2:])
    return _simple_name_cap(normalized)


def _title_case_name_text(text: str) -> str:
    return " ".join(_title_case_name_token(part) for part in text.split() if part)


def _case_name_text(text: str) -> str:
    """Title-case an all-caps name. Leave any mixed-case spelling as written."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned or not _letters_are_all_caps(cleaned):
        return cleaned
    return _title_case_name_text(cleaned)


def _strip_name_suffix(parts: List[str]) -> List[str]:
    kept = list(parts)
    while kept and kept[-1].rstrip(".").lower() in _DEFENDANT_NAME_SUFFIXES:
        kept.pop()
    return kept


def _first_and_last_from_raw(raw: str) -> tuple[str, str, bool]:
    """Return (first, last, preserve).

    Comma form is Last, First: the left side is the surname and only the
    first given name is kept. A two-token space-delimited name is also
    Last, First. A first token that is sometimes a surname particle, such
    as Al or Van, does not by itself stop that reorder. A longer
    space-delimited name is preserved, so a compound surname is not cut
    down to its final word.
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return "", "", False
    if "," in text:
        last_side, rest = [part.strip() for part in text.split(",", 1)]
        last_parts = _strip_name_suffix(last_side.split())
        given = _strip_name_suffix(rest.split())
        first = given[0] if given else ""
        return first, " ".join(last_parts), False
    parts = _strip_name_suffix(text.split())
    if not parts:
        return "", "", False
    if len(parts) == 1:
        return "", parts[0], False
    interiors = parts[1:-1]
    if interiors and any(len(tok.rstrip(".")) > 1 for tok in interiors):
        return "", " ".join(parts), True
    return parts[0], parts[-1], False


def replace_defendant_name_from_id_scan(target: Dict[str, Any], corrected_name: str) -> None:
    """An ID scan replaced the full name. Drop the stale structured parts.

    Voice intake can store first and last before the scan. Those parts must
    not outrank the corrected name on the printed packet.
    """
    name = " ".join(str(corrected_name or "").split())
    if not name or not isinstance(target, dict):
        return
    target["name"] = name
    for key in (
        "first_name", "last_name", "middle_name",
        "firstName", "lastName", "middleName",
        "First_Name", "Last_Name", "Middle_Name",
    ):
        target.pop(key, None)
    target["name_parts_synthesized"] = True


def _format_defendant_display_name(
    raw: str,
    first: str = "",
    last: str = "",
    *,
    synthesized: bool = False,
) -> str:
    """Owner rule for the printed defendant line: 'Last, First', no middle name.

    Structured first and last win when both are present, unless this context
    marked them as a split of the raw name. An all-caps roster string is
    title-cased. A mixed-case string keeps the letters it arrived with.
    A space-delimited name that is not first name, initials, and one last
    token is kept in its original order.
    """
    structured_first = " ".join(str(first or "").split())
    structured_last = " ".join(str(last or "").split())
    text = " ".join(str(raw or "").split())
    if (
        structured_first
        and structured_last
        and not synthesized
        and not _is_placeholder_party_name(structured_first)
        and not _is_placeholder_party_name(structured_last)
    ):
        shown_first = _case_name_text(structured_first).split()
        shown_last = _case_name_text(structured_last)
        if shown_last and shown_first:
            return f"{shown_last}, {shown_first[0]}"
    if (
        structured_last
        and not structured_first
        and not _is_placeholder_party_name(structured_last)
    ):
        shown_last = _case_name_text(structured_last)
        parsed_first, parsed_last, preserve = _first_and_last_from_raw(text)
        same_last = (
            not preserve
            and parsed_first
            and _name_token(parsed_last) == _name_token(structured_last)
        )
        if same_last:
            if _letters_are_all_caps(text):
                parsed_first = _title_case_name_text(parsed_first)
            return f"{shown_last}, {parsed_first}"
        return shown_last
    if not text or _is_placeholder_party_name(text):
        return text
    all_caps = _letters_are_all_caps(text)
    parsed_first, parsed_last, preserve = _first_and_last_from_raw(text)
    if preserve:
        return _case_name_text(parsed_last) if all_caps else parsed_last
    if all_caps:
        parsed_first = _title_case_name_text(parsed_first)
        parsed_last = _title_case_name_text(parsed_last)
    if parsed_last and parsed_first:
        return f"{parsed_last}, {parsed_first}"
    return parsed_last or parsed_first or text


def _name_token(value: str) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _strip_trailing_court(value: Any) -> str:
    """The form already prints the word Court. Do not print it twice."""
    text = " ".join(str(value or "").split())
    return re.sub(r"\s+court$", "", text, flags=re.IGNORECASE).strip()


def _poa_tokens(value: Any) -> List[str]:
    if value is None or isinstance(value, (bool, dict)):
        return []
    if isinstance(value, (list, tuple, set)):
        tokens: List[str] = []
        for item in value:
            tokens.extend(_poa_tokens(item))
        return tokens
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "n/a", "tbd"}:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _dedupe_keep_order(items: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _charge_poa_tokens(bond_data: Dict[str, Any], _defendant: Any) -> List[str]:
    """POAs on the one charge source the packet prints.

    ``resolve_verbatim_charge_rows`` picks the first non-empty list:
    ``charge_details``, then ``charge_list``, then ``charges``, then the
    nested defendant's ``charge_details`` and ``charges``. A later stale
    list is not read. The nested defendant is read from ``bond_data``.
    """
    from dashboard.services.charge_verbatim import resolve_verbatim_charge_rows

    tokens: List[str] = []
    for row in resolve_verbatim_charge_rows(bond_data):
        tokens.extend(_poa_tokens(getattr(row, "poa_number", "")))
    return tokens


def _ordered_poa_numbers(bond_data: Dict[str, Any], defendant: Any) -> List[str]:
    """poa_numbers, then printed charge-row POAs, then poa_number. First spelling wins.

    A charge-row power is included only when it is already one of the case
    powers, or when the case has no poa_numbers and no poa_number. A request
    charge row cannot add a different power to the legal line.
    """
    primary = bond_data.get("poa_number")
    if primary is None or (isinstance(primary, str) and not primary.strip()):
        primary = bond_data.get("POA_Number")
    listed_tokens = _listed_case_poas(bond_data)
    primary_tokens = _poa_tokens(primary)
    if listed_tokens and primary_tokens:
        listed_set = set(listed_tokens)
        if any(token not in listed_set for token in primary_tokens):
            raise DocuSealPacketValidationError(
                "DocuSeal packet blocked: poa_number is not in the case poa_numbers list."
            )
    bound = set(listed_tokens + primary_tokens)
    charge_tokens = _charge_poa_tokens(bond_data, defendant)
    if bound:
        charge_tokens = [token for token in charge_tokens if token in bound]
    return _dedupe_keep_order(listed_tokens + charge_tokens + primary_tokens)


def _listed_case_poas(bond_data: Dict[str, Any]) -> List[str]:
    listed = bond_data.get("poa_numbers")
    if listed is None:
        listed = bond_data.get("POA_Numbers")
    return _poa_tokens(listed)


def _row_poa(
    candidate: Any,
    poa_list: List[str],
    idx: int,
    fallback: str,
    case_poas: List[str],
) -> str:
    """Charge-line power. A request POA outside a real case list is not printed.

    A list that is only the singular power does not replace per-charge powers.
    """
    text = str(candidate or "").strip()
    case_set = set(case_poas)
    restricts = bool(case_set) and not case_set <= {str(fallback or "").strip()}
    if text and (not restricts or text in case_set):
        return text
    if idx < len(poa_list) and poa_list[idx] and (not restricts or poa_list[idx] in case_set):
        return poa_list[idx]
    if fallback and (not restricts or fallback in case_set):
        return fallback
    return ""


class DocuSealPacketValidationError(ValueError):
    """Raised when a packet would violate Shamrock's required e-sign chain."""


# Template 7 has one co-indemnitor signature block. A third indemnitor would
# be mapped onto that same role (ROLE_INDEMNITOR_N is "coindemnitor").
_MAX_INDEMNITORS_WITH_ONE_CO_ROLE = 2


def assert_single_coindemnitor_capacity(
    indemnitors: Any,
    *,
    template_id: Any = None,
    surety_id: str = "",
    template_field_names: Any = None,
) -> None:
    """Fail closed when this template has one co-indemnitor and the case has more than two."""
    if _indemnitor_party_count(indemnitors) <= _MAX_INDEMNITORS_WITH_ONE_CO_ROLE:
        return
    names = template_field_names
    if names is None:
        names = _field_names_for_packet(surety_id, template_id)
    if "coindemnitor_name" not in set(names or []):
        return
    raise DocuSealPacketValidationError(
        "DocuSeal packet blocked: this template has one co-indemnitor. "
        "More than two indemnitors cannot receive distinct signature blocks."
    )


def _indemnitor_party_count(indemnitors: Any) -> int:
    if not isinstance(indemnitors, list):
        return 0
    return sum(1 for item in indemnitors if _nonempty_party(item))


def _required_text(data: Dict[str, Any], key: str) -> str:
    return str((data or {}).get(key) or "").strip()



_PLACEHOLDER_PARTY_NAMES = frozenset({
    "to be named", "tbn", "tba", "unknown", "n/a", "na", "none", "test", "defendant", "indemnitor",
})


def _is_placeholder_party_name(name: str) -> bool:
    """True when a party name is empty or a non-identity placeholder."""
    cleaned = " ".join(str(name or "").strip().lower().split())
    if not cleaned:
        return True
    if cleaned in _PLACEHOLDER_PARTY_NAMES:
        return True
    # Soft prefill default used when defendant_name is missing
    if cleaned.startswith("to be named"):
        return True
    return False


def validate_docuseal_packet_binding(
    *,
    packet_id: str,
    bond_data: Dict[str, Any],
    indemnitors: Optional[List[Dict[str, Any]]] = None,
    defendant: Optional[Dict[str, Any]] = None,
    include_defendant: bool = True,
) -> None:
    """Fail closed before DocuSeal can create a packet or contact any signer.

    A new submission is permitted only for the authoritative workflow:
    validated Match → bound BondCase → surety-specific POA → DocuSeal packet.
    Contact values must come from the validated party records; callers may not
    synthesize recipient addresses or use a body-only signer override.
    """
    data = bond_data or {}
    missing = [
        key for key in (
            "bond_case_id", "match_id", "defendant_id", "indemnitor_id",
            "case_number", "poa_number", "booking_number",
        ) if not _required_text(data, key)
    ]
    if not str(packet_id or "").strip():
        missing.append("packet_id")
    if missing:
        raise DocuSealPacketValidationError(
            "DocuSeal packet blocked: missing required binding " + ", ".join(sorted(set(missing)))
        )

    if _required_text(data, "match_status").lower() != "validated":
        raise DocuSealPacketValidationError(
            "DocuSeal packet blocked: Match must be validated before paperwork."
        )

    surety = _required_text(data, "surety_id").lower()
    from dashboard.services.surety_registry import is_supported_surety  # active sureties only
    if not is_supported_surety(surety):
        raise DocuSealPacketValidationError(
            "DocuSeal packet blocked: an explicit OSI or Palmetto surety is required."
        )

    parties: List[tuple[str, Dict[str, Any]]] = []
    resolved_inds = indemnitors if indemnitors is not None else data.get("indemnitors")
    if isinstance(resolved_inds, list):
        for index, party in enumerate(resolved_inds):
            if _nonempty_party(party):
                parties.append(("indemnitor" if index == 0 else "co-indemnitor", party))
    if not parties:
        parties.append(("indemnitor", data.get("indemnitor") if isinstance(data.get("indemnitor"), dict) else {}))

    if include_defendant:
        parties.append(("defendant", defendant if isinstance(defendant, dict) else (
            data.get("defendant") if isinstance(data.get("defendant"), dict) else {}
        )))

    for role, party in parties:
        name = _required_text(party, "name") or _required_text(party, "full_name") or " ".join(
            filter(None, (_required_text(party, "first_name") or _required_text(party, "firstName"),
                          _required_text(party, "last_name") or _required_text(party, "lastName")))
        )
        email = _required_text(party, "email")
        if not name or _is_placeholder_party_name(name) or not email or "@" not in email or email.startswith("unsigned+"):
            raise DocuSealPacketValidationError(
                f"DocuSeal packet blocked: validated {role} name and email are required before a signing link can exist."
            )


def validate_shannon_voice_packet(
    *,
    packet_id: str,
    bond_data: Dict[str, Any],
    indemnitors: Optional[List[Dict[str, Any]]] = None,
    defendant: Optional[Dict[str, Any]] = None,
) -> None:
    """Shannon voice exception: email the indemnitor a signing packet.

    Staff still matches surety/POA in Super CRM. Requires a real indemnitor
    name + email and a defendant name. Never contacts the indemnitor unless
    those fields are present. Does not require Match/BondCase/POA.
    """
    if not str(packet_id or "").strip():
        raise DocuSealPacketValidationError("Shannon paperwork blocked: packet_id is required.")
    data = bond_data or {}
    surety = _required_text(data, "surety_id").lower() or "osi"
    from dashboard.services.surety_registry import is_supported_surety  # active sureties only
    if not is_supported_surety(surety):
        raise DocuSealPacketValidationError(
            "Shannon paperwork blocked: surety_id must be osi or palmetto."
        )
    resolved_inds = indemnitors if indemnitors is not None else data.get("indemnitors")
    primary: Dict[str, Any] = {}
    if isinstance(resolved_inds, list):
        for party in resolved_inds:
            if _nonempty_party(party):
                primary = party
                break
    if not primary:
        primary = data.get("indemnitor") if isinstance(data.get("indemnitor"), dict) else {}
    name = _required_text(primary, "name") or _required_text(primary, "full_name") or " ".join(
        filter(None, (_required_text(primary, "first_name") or _required_text(primary, "firstName"),
                      _required_text(primary, "last_name") or _required_text(primary, "lastName")))
    )
    email = _required_text(primary, "email") or _required_text(data, "indemnitor_email")
    if not name or not email or "@" not in email or email.startswith("unsigned+"):
        raise DocuSealPacketValidationError(
            "Shannon paperwork blocked: indemnitor name and email are required before a signing email can be sent."
        )
    email_l = email.lower()
    if any(token in email_l for token in ("jail", "sheriff", "corrections", "inmate", "detention")):
        raise DocuSealPacketValidationError(
            "Shannon paperwork blocked: never email the jail. Use the MAIN indemnitor email."
        )
    def_party = defendant if isinstance(defendant, dict) else (
        data.get("defendant") if isinstance(data.get("defendant"), dict) else {}
    )
    def_name = (
        _required_text(def_party, "name")
        or _required_text(data, "defendant_name")
        or " ".join(filter(None, (
            _required_text(def_party, "first_name") or _required_text(def_party, "firstName"),
            _required_text(def_party, "last_name") or _required_text(def_party, "lastName"),
        )))
    )
    if not def_name:
        raise DocuSealPacketValidationError(
            "Shannon paperwork blocked: defendant name is required."
        )


class DocuSealService:
    """
    Thin async client for DocuSeal REST API + packet helpers.

    Typical Write Bond → e-sign flow:
      1. Staff selects surety + hydrates bond data
      2. create_submission_for_packet(...) with indemnitor(s) + defendant
      3. Parties open sign_url (or paperwork portal → link) after PIN
      4. Webhook submission.completed / form.completed
      5. download_combined_pdf + file to Completed Bonds Drive
    """

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ):
        raw = (base_url or os.getenv("DOCUSEAL_URL") or DEFAULT_DOCUSEAL_URL).strip()
        # Internal Docker DNS when dashboard talks to container on same network
        internal = os.getenv("DOCUSEAL_INTERNAL_URL", "").strip()
        self.public_url = raw.rstrip("/")
        self.base_url = (internal or raw).rstrip("/")
        self.api_key = (api_key if api_key is not None else os.getenv("DOCUSEAL_API_KEY", "")).strip()
        self.timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout, follow_redirects=True)
        return self._client

    async def aclose(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    # ── Config ──────────────────────────────────────────────────────────────

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)

    def _headers(self) -> Dict[str, str]:
        return {
            "X-Auth-Token": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def sign_url_for_slug(self, slug: str) -> str:
        """Build party-facing signing link (free OSS path — not Pro embed)."""
        slug = (slug or "").strip()
        if not slug:
            return ""
        # Prefer public URL so parties hit nginx, not docker hostname
        return f"{self.public_url}/s/{slug}"

    # ── Low-level HTTP ──────────────────────────────────────────────────────

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[dict] = None,
    ) -> Any:
        if not self.is_configured:
            raise RuntimeError(
                "DocuSeal not configured — set DOCUSEAL_URL and DOCUSEAL_API_KEY "
                "(create API key in DocuSeal admin after first login)"
            )
        p = path if path.startswith("/") else "/" + path
        if not p.startswith("/api/"):
            p = f"/api{p}"
        url = f"{self.base_url}{p}"
        client = await self._get_client()
        try:
            resp = await client.request(
                method,
                url,
                headers=self._headers(),
                json=json,
                params=params,
            )
        except httpx.RequestError as exc:
            if self.base_url != self.public_url and self.public_url:
                try:
                    fallback_url = f"{self.public_url}{p}"
                    resp = await client.request(
                        method,
                        fallback_url,
                        headers=self._headers(),
                        json=json,
                        params=params,
                    )
                except httpx.RequestError as fb_exc:
                    logger.error("[docuseal] %s %s network error (fallback failed): %s", method, path, fb_exc)
                    raise RuntimeError(f"DocuSeal unreachable: {fb_exc}") from fb_exc
            else:
                logger.error("[docuseal] %s %s network error: %s", method, path, exc)
                raise RuntimeError(f"DocuSeal unreachable: {exc}") from exc

        if resp.status_code >= 400:
            body = (resp.text or "")[:500]
            logger.error(
                "[docuseal] %s %s → %s %s",
                method,
                path,
                resp.status_code,
                body,
            )
            raise httpx.HTTPStatusError(
                f"DocuSeal {method} {path} failed: {resp.status_code} {body}",
                request=resp.request,
                response=resp,
            )
        # Success path (must not be nested under the error branch)
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            logger.error("[docuseal] %s %s invalid JSON: %s", method, path, exc)
            raise RuntimeError(f"DocuSeal returned non-JSON for {method} {path}") from exc

    async def health(self) -> Dict[str, Any]:
        """Best-effort connectivity check (templates list)."""
        out: Dict[str, Any] = {
            "configured": self.is_configured,
            "base_url": self.base_url,
            "public_url": self.public_url,
            "ok": False,
            "error": None,
            "template_count": None,
        }
        if not self.is_configured:
            out["error"] = "missing_api_key_or_url"
            return out
        try:
            data = await self.list_templates(limit=5)
            items = data.get("data") if isinstance(data, dict) else data
            out["ok"] = True
            out["template_count"] = len(items or []) if isinstance(items, list) else None
        except Exception as exc:
            out["error"] = str(exc)[:300]
        return out

    # ── Templates ───────────────────────────────────────────────────────────

    async def list_templates(
        self,
        *,
        q: Optional[str] = None,
        limit: int = 50,
        folder: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"limit": min(limit, 100)}
        if q:
            params["q"] = q
        if folder:
            params["folder"] = folder
        return await self._request("GET", "/templates", params=params)

    async def get_template(self, template_id: Union[int, str]) -> Dict[str, Any]:
        return await self._request("GET", f"/templates/{template_id}")

    async def archive_template(self, template_id: Union[int, str]) -> Dict[str, Any]:
        """Archive a template (soft-delete in DocuSeal)."""
        return await self._request("DELETE", f"/templates/{template_id}")

    async def clone_template(
        self,
        template_id: Union[int, str],
        *,
        name: Optional[str] = None,
        folder_name: Optional[str] = None,
        external_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Clone an existing template (ops / surety variants)."""
        body: Dict[str, Any] = {}
        if name:
            body["name"] = name
        if folder_name:
            body["folder_name"] = folder_name
        if external_id:
            body["external_id"] = external_id
        return await self._request("POST", f"/templates/{template_id}/clone", json=body or None)

    async def create_template_from_pdf(
        self,
        *,
        name: str,
        file_b64_or_url: str,
        external_id: Optional[str] = None,
        folder_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Upload a PDF as a DocuSeal template (admin/bootstrap).
        Field placement is finished in DocuSeal UI after upload if not tagged.
        """
        body: Dict[str, Any] = {
            "name": name,
            "documents": [{"name": name, "file": file_b64_or_url}],
        }
        if external_id:
            body["external_id"] = external_id
        if folder_name:
            body["folder_name"] = folder_name
        return await self._request("POST", "/templates/pdf", json=body)

    # ── Submissions ─────────────────────────────────────────────────────────

    async def list_submissions(
        self,
        *,
        template_id: Optional[Union[int, str]] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 50,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List submissions (CLI: `docuseal submissions list`)."""
        params: Dict[str, Any] = {"limit": min(int(limit or 50), 100)}
        if template_id is not None and str(template_id).strip() != "":
            params["template_id"] = template_id
        if status:
            params["status"] = status
        if q:
            params["q"] = q
        if after:
            params["after"] = after
        return await self._request("GET", "/submissions", params=params)

    async def archive_submission(self, submission_id: Union[int, str]) -> Dict[str, Any]:
        """Archive a submission (CLI: `docuseal submissions archive`)."""
        return await self._request("DELETE", f"/submissions/{submission_id}")

    async def create_submission(
        self,
        *,
        template_id: Union[int, str],
        submitters: List[Dict[str, Any]],
        send_email: bool = False,
        order: str = "random",
        message: Optional[dict] = None,
        completed_redirect_url: Optional[str] = None,
        variables: Optional[dict] = None,
        expire_at: Optional[str] = None,
        send_sms: Optional[bool] = None,
    ) -> Any:
        """
        Create a multi-party submission from an existing template.

        send_email defaults False — Shamrock portal/iMessage owns delivery;
        parties open sign links after PIN unlock.
        order defaults to ``random`` so indemnitor, co-indemnitor, and
        defendant can each open their /s/{slug} link immediately (OpenAPI).
        send_sms is omitted unless the caller sets it. create_submission_for_packet
        sets it false on the body and on each submitter. Staff test cases do too.
        """
        # Internal natural keys (core/booking_identity.py) never reach a document.
        from core.booking_identity import scrub_internal_keys

        submitters = [
            {**s, **({"values": scrub_internal_keys(s["values"])} if "values" in s else {}),
             **({"fields": scrub_internal_keys(s["fields"])} if "fields" in s else {})}
            if isinstance(s, dict) else s
            for s in submitters
        ]
        body: Dict[str, Any] = {
            "template_id": int(template_id) if str(template_id).isdigit() else template_id,
            "send_email": send_email,
            "order": order,
            "submitters": submitters,
        }
        if send_sms is not None:
            body["send_sms"] = bool(send_sms)
        if message:
            body["message"] = message
        if completed_redirect_url:
            body["completed_redirect_url"] = completed_redirect_url
        if variables:
            body["variables"] = variables
        if expire_at:
            body["expire_at"] = expire_at
        return await self._request("POST", "/submissions", json=body)

    async def get_submission(self, submission_id: Union[int, str]) -> Dict[str, Any]:
        return await self._request("GET", f"/submissions/{submission_id}")

    async def get_submission_documents(
        self,
        submission_id: Union[int, str],
        *,
        merge: bool = True,
    ) -> Dict[str, Any]:
        return await self._request(
            "GET",
            f"/submissions/{submission_id}/documents",
            params={"merge": str(merge).lower()},
        )

    # ── Submitters (CLI parity for chase / resend / contact fix) ─────────────

    async def list_submitters(
        self,
        *,
        submission_id: Optional[Union[int, str]] = None,
        q: Optional[str] = None,
        slug: Optional[str] = None,
        external_id: Optional[str] = None,
        limit: int = 50,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List submitters (CLI: `docuseal submitters list`)."""
        params: Dict[str, Any] = {"limit": min(int(limit or 50), 100)}
        if submission_id is not None and str(submission_id).strip() != "":
            params["submission_id"] = submission_id
        if q:
            params["q"] = q
        if slug:
            params["slug"] = slug
        if external_id:
            params["external_id"] = external_id
        if after:
            params["after"] = after
        return await self._request("GET", "/submitters", params=params)

    async def get_submitter(self, submitter_id: Union[int, str]) -> Dict[str, Any]:
        return await self._request("GET", f"/submitters/{submitter_id}")

    async def update_submitter(
        self,
        submitter_id: Union[int, str],
        *,
        email: Optional[str] = None,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        send_email: Optional[bool] = None,
        send_sms: Optional[bool] = None,
        completed: Optional[bool] = None,
        values: Optional[Dict[str, Any]] = None,
        fields: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        external_id: Optional[str] = None,
        completed_redirect_url: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Update a submitter — contact fix, re-send, prefill, or mark completed.

        Mirrors CLI: `docuseal submitters update <id> --send-email …`
        """
        body: Dict[str, Any] = {}
        if email is not None:
            body["email"] = (email or "").strip()
        if name is not None:
            body["name"] = name
        if phone is not None:
            body["phone"] = phone
        if send_email is not None:
            body["send_email"] = bool(send_email)
        if send_sms is not None:
            body["send_sms"] = bool(send_sms)
        if completed is not None:
            body["completed"] = bool(completed)
        if values is not None:
            body["values"] = values
        if fields is not None:
            body["fields"] = fields
        if metadata is not None:
            body["metadata"] = metadata
        if external_id is not None:
            body["external_id"] = external_id
        if completed_redirect_url is not None:
            body["completed_redirect_url"] = completed_redirect_url
        if extra:
            body.update(extra)
        return await self._request("PUT", f"/submitters/{submitter_id}", json=body)

    def normalize_submitter_record(self, raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Normalize a submitter API object to Shamrock packet shape (sign links)."""
        if not isinstance(raw, dict):
            return {}
        slug = (raw.get("slug") or "").strip()
        sign_url = raw.get("embed_src") or (self.sign_url_for_slug(slug) if slug else "")
        return {
            "id": raw.get("id"),
            "uuid": raw.get("uuid"),
            "submission_id": raw.get("submission_id"),
            "role": raw.get("role"),
            "email": raw.get("email"),
            "name": raw.get("name"),
            "phone": raw.get("phone"),
            "external_id": raw.get("external_id"),
            "status": raw.get("status"),
            "slug": slug,
            "sign_url": sign_url,
            "metadata": raw.get("metadata") or {},
            "completed_at": raw.get("completed_at"),
        }

    async def download_url_bytes(self, url: str) -> bytes:
        """Download a signed PDF from a DocuSeal file URL."""
        if not url:
            raise ValueError("empty download url")
        headers = {}
        if self.api_key:
            headers["X-Auth-Token"] = self.api_key
        client = await self._get_client()
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.content

    async def download_combined_pdf(self, submission_id: Union[int, str]) -> bytes:
        """
        Fetch merged signed PDF bytes for a completed submission.
        Prefers combined_document_url / documents[0].url from API.
        """
        # Try documents endpoint with merge
        try:
            docs = await self.get_submission_documents(submission_id, merge=True)
            if isinstance(docs, dict):
                for d in docs.get("documents") or []:
                    u = d.get("url")
                    if u:
                        return await self.download_url_bytes(u)
        except Exception as exc:
            logger.warning("[docuseal] documents merge path failed: %s", exc)

        sub = await self.get_submission(submission_id)
        for key in ("combined_document_url", "audit_log_url"):
            u = sub.get(key)
            if u and key == "combined_document_url":
                return await self.download_url_bytes(u)
        for d in sub.get("documents") or []:
            u = d.get("url")
            if u:
                return await self.download_url_bytes(u)
        raise RuntimeError(f"No downloadable PDF for submission {submission_id}")

    # ── Packet helpers ──────────────────────────────────────────────────────

    @staticmethod
    def build_submitter(
        *,
        role: str,
        email: str,
        name: str = "",
        phone: str = "",
        external_id: str = "",
        values: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        send_email: bool = False,
        send_sms: bool = False,
        order: Optional[int] = None,
        fields: Optional[List[Dict[str, Any]]] = None,
        completed_redirect_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_email = (email or "").strip()
        if not clean_email or "@" not in clean_email or clean_email.startswith("unsigned+"):
            raise DocuSealPacketValidationError(
                "DocuSeal submitter blocked: a validated recipient email is required."
            )
        s: Dict[str, Any] = {
            "role": role,
            "email": clean_email,
            "send_email": send_email,
            "send_sms": bool(send_sms),
        }
        if name:
            s["name"] = name
        if phone:
            raw_phone = str(phone).strip()
            digits = "".join(ch for ch in raw_phone if ch.isdigit())
            if digits:
                if not raw_phone.startswith("+"):
                    if len(digits) == 10:
                        s["phone"] = f"+1{digits}"
                    elif len(digits) == 11 and digits.startswith("1"):
                        s["phone"] = f"+{digits}"
                    else:
                        s["phone"] = f"+{digits}"
                else:
                    s["phone"] = raw_phone
        if external_id:
            s["external_id"] = external_id
        if values:
            s["values"] = values
        if metadata:
            s["metadata"] = metadata
        if order is not None:
            s["order"] = order
        if fields:
            s["fields"] = fields
        if completed_redirect_url:
            s["completed_redirect_url"] = completed_redirect_url
        return s

    @staticmethod
    def prefill_values_from_bond(
        bond_data: Dict[str, Any],
        template_id: Any = None,
    ) -> Dict[str, Any]:
        """
        Map dashboard bond / intake fields → DocuSeal template field names.

        Template fields should use these names (or aliases set in DocuSeal UI).
        Field names are aligned with Shamrock's approved DocuSeal templates.
        """
        bond_data = bond_data or {}
        def_ = bond_data.get("defendant") if isinstance(bond_data.get("defendant"), dict) else {}
        ind = bond_data.get("indemnitor") if isinstance(bond_data.get("indemnitor"), dict) else {}

        raw_defendant_name = (
            bond_data.get("defendant_name")
            or def_.get("name")
            or " ".join(
                filter(
                    None,
                    [
                        def_.get("firstName") or def_.get("first_name"),
                        def_.get("middleName") or def_.get("middle_name"),
                        def_.get("lastName") or def_.get("last_name"),
                    ],
                )
            )
            or "To Be Named"
        ).strip()
        structured_first = _text(
            _person_text(def_, "first_name", "firstName", "First_Name"),
            bond_data.get("defendant_first_name"),
        )
        structured_last = _text(
            _person_text(def_, "last_name", "lastName", "Last_Name"),
            bond_data.get("defendant_last_name"),
        )
        defendant_name = _format_defendant_display_name(
            raw_defendant_name,
            first=structured_first if not def_.get("first_name_synthesized") else "",
            last=structured_last if not def_.get("last_name_synthesized") else "",
            synthesized=bool(def_.get("name_parts_synthesized")),
        ) or raw_defendant_name
        indemnitor_name = (
            bond_data.get("indemnitor_name")
            or ind.get("name")
            or " ".join(
                filter(
                    None,
                    [
                        ind.get("firstName") or ind.get("first_name"),
                        ind.get("lastName") or ind.get("last_name"),
                    ],
                )
            )
            or ""
        ).strip()
        coindemnitor_names: List[str] = []
        raw_inds = bond_data.get("indemnitors")
        if isinstance(raw_inds, list):
            for extra in raw_inds[1:]:
                extra_name = _text(
                    extra.get("name") if isinstance(extra, dict) else "",
                    extra.get("full_name") if isinstance(extra, dict) else "",
                    " ".join(
                        filter(
                            None,
                            [
                                extra.get("first_name") if isinstance(extra, dict) else "",
                                extra.get("last_name") if isinstance(extra, dict) else "",
                            ],
                        )
                    ),
                )
                if extra_name and extra_name not in coindemnitor_names:
                    coindemnitor_names.append(extra_name)
        co_party = bond_data.get("coindemnitor") if isinstance(bond_data.get("coindemnitor"), dict) else {}
        co_from_list = raw_inds[1] if isinstance(raw_inds, list) and len(raw_inds) > 1 and isinstance(raw_inds[1], dict) else {}
        coindemnitor_name = _text(bond_data.get("coindemnitor_name"), *coindemnitor_names)
        coindemnitor_phone = _text(
            bond_data.get("coindemnitor_phone"),
            _person_text(co_party, "phone"),
            _person_text(co_from_list, "phone"),
        )
        coindemnitor_email = _text(
            bond_data.get("coindemnitor_email"),
            _person_text(co_party, "email"),
            _person_text(co_from_list, "email"),
        )
        if coindemnitor_names and indemnitor_name:
            indemnitor_header = indemnitor_name + " / " + " / ".join(coindemnitor_names)
        else:
            indemnitor_header = indemnitor_name or coindemnitor_name

        county = (
            bond_data.get("county")
            or bond_data.get("defendant_county")
            or def_.get("county")
            or ""
        )
        if county and not county.lower().endswith("county"):
            county_full = f"{county} County"
        else:
            county_full = county or "Lee County"

        court_type = _strip_trailing_court(
            bond_data.get("court_type")
            or bond_data.get("CourtType")
            or "County/Circuit"
        )

        case_number = (
            bond_data.get("case_number")
            or bond_data.get("Case_Number")
            or def_.get("caseNumber")
            or def_.get("case_number")
            or ""
        )
        case_number = str(case_number or "").strip()

        # Write Bond stores the first power in poa_number and the full list in
        # poa_numbers. Prefer the list, then each charge row, then the singular
        # number, so the second power is not dropped.
        poa_list = _ordered_poa_numbers(bond_data, def_)
        case_poas = _listed_case_poas(bond_data)
        primary_poa = bond_data.get("poa_number")
        if primary_poa is None or (isinstance(primary_poa, str) and not primary_poa.strip()):
            primary_poa = bond_data.get("POA_Number")
        primary_tokens = _poa_tokens(primary_poa)
        poa = primary_tokens[0] if primary_tokens else (poa_list[0] if poa_list else "")
        poa_all = ", ".join(poa_list)

        booking = public_booking_number(
            bond_data.get("booking_number")
            or bond_data.get("defendant_booking_number")
            or def_.get("booking_number")
            or ""
        )
        court_date = bond_data.get("court_date") or def_.get("court_date") or "TBN"
        if not str(court_date).strip():
            court_date = "TBN"
        court_time = str(
            bond_data.get("court_time") or def_.get("court_time") or ""
        ).strip()

        # Charge text is verbatim. Precedence and the 4-row grid are documented
        # in dashboard/services/charge_verbatim.py. Request body wins over stored
        # arrest/BondCase rows because build_bond_data_from_dashboard already
        # merged them onto this dict. Leading/trailing whitespace was stripped
        # there; nothing else is rewritten.
        from dashboard.services.charge_verbatim import (
            filter_unknown_charge_fields,
            fit_charges_for_template,
            resolve_verbatim_charge_rows,
        )

        charges_raw = (
            bond_data.get("charge_details")
            or bond_data.get("charge_list")
            or bond_data.get("charges")
            or def_.get("charge_details")
            or def_.get("charges")
            or []
        )
        charge_surety = str(bond_data.get("surety_id") or bond_data.get("surety") or "osi")
        verbatim_rows = resolve_verbatim_charge_rows(bond_data)
        charges_list = [row.charge for row in verbatim_rows]
        # Raises ChargeCapacityError when the live template cannot print
        # every charge. create_submission posts template_id + submitters only,
        # so an extra PDF or an unknown field name never reaches the signer.
        charge_placement = fit_charges_for_template(
            verbatim_rows,
            surety_id=charge_surety,
            template="docuseal",
            template_id=template_id,
        )

        # Primary case # from first structured charge if top-level missing
        if not case_number and isinstance(charges_raw, list):
            for c in charges_raw:
                if isinstance(c, dict):
                    cn = str(c.get("case_number") or c.get("Case_Number") or "").strip()
                    if cn:
                        case_number = cn
                        break
        if not case_number:
            case_number = "TBN"

        if charges_list:
            charges_summary = charge_placement.summary
        else:
            charges_summary = bond_data.get("charges_summary") or "As charged"

        ind_address = (
            bond_data.get("indemnitor_address")
            or ind.get("address")
            or ""
        )
        def_address = (
            bond_data.get("defendant_address")
            or bond_data.get("address")
            or def_.get("address")
            or def_.get("street")
            or ""
        )

        now = _office_now()
        today_iso = now.strftime("%Y-%m-%d")
        today_slash = now.strftime("%m/%d/%Y")
        today_long = now.strftime("%B %d, %Y").replace(" 0", " ")  # e.g. August 7, 2026
        today_day = str(now.day)                                  # e.g. 7
        today_month = now.strftime("%B")                          # e.g. August
        today_year_2digit = now.strftime("%y")                    # e.g. 26
        agent_name, agent_license = resolve_writing_agent(bond_data)

        raw_bond_amt = (
            bond_data.get("bond_amount")
            or bond_data.get("total_bond_amount")
            or bond_data.get("bond_amount_raw")
            or def_.get("bond_amount")
            or 0
        )
        bond_float = _safe_money(raw_bond_amt)
        # If no top-level bond amount, sum charge rows
        if bond_float <= 0 and isinstance(charges_raw, list):
            for c in charges_raw:
                if isinstance(c, dict):
                    bond_float += _safe_money(
                        c.get("bond_amount") or c.get("amount") or c.get("bond")
                    )

        bond_formatted = f"{bond_float:,.2f}" if bond_float > 0 else ""
        bond_formatted_dollar = f"${bond_float:,.2f}" if bond_float > 0 else ""
        bond_words = _amount_to_words(bond_float) if bond_float > 0 else ""

        # Florida statutory premium: 10% per charge, $100 minimum per charge
        explicit_prem = bond_data.get("premium_amount") or bond_data.get("premium") or bond_data.get("total_premium")
        if explicit_prem is not None and str(explicit_prem).strip() != "":
            prem_float = _safe_money(explicit_prem)
        elif isinstance(charges_raw, list) and any(
            isinstance(c, dict) and _safe_money(c.get("bond_amount") or c.get("amount") or c.get("bond")) > 0
            for c in charges_raw
        ):
            prem_float = 0.0
            for c in charges_raw:
                if isinstance(c, dict):
                    amt = _safe_money(c.get("bond_amount") or c.get("amount") or c.get("bond"))
                    if amt > 0:
                        prem_float += max(100.0, amt * 0.10)
            if prem_float <= 0 and bond_float > 0:
                prem_float = max(100.0, bond_float * 0.10)
        else:
            prem_float = max(100.0, bond_float * 0.10) if bond_float > 0 else 0.0

        prem_formatted = f"{prem_float:,.2f}" if prem_float > 0 else ""
        prem_formatted_dollar = f"${prem_float:,.2f}" if prem_float > 0 else ""
        prem_words = _amount_to_words(prem_float) if prem_float > 0 else ""

        # Offense text is only written for rows the target template prints.
        # Template 5 has no offense grid, so on_form is empty and the join
        # lives on charges_summary. Template 6 prints offense_1..offense_4.
        # Template 7's information sheet has poa_number_1..poa_number_7.
        # Companion fields such as poa_number_N still come from each charge
        # row, and the payload filter drops any name the target template
        # does not have.
        row_fields = {}
        for i in range(1, 8):
            idx = i - 1
            placed = charge_placement.on_form[idx] if idx < len(charge_placement.on_form) else None
            companion = placed if placed is not None else (
                verbatim_rows[idx] if idx < len(verbatim_rows) else None
            )
            if companion is None:
                continue
            charge_obj = charges_raw[idx] if (isinstance(charges_raw, list) and idx < len(charges_raw)) else None
            if isinstance(getattr(companion, "raw", None), dict):
                charge_obj = companion.raw
                c_desc = companion.charge
                c_case = companion.case_number or case_number
                c_poa = _row_poa(companion.poa_number, poa_list, idx, poa, case_poas)
                c_amt_float = _safe_money(
                    charge_obj.get("bond_amount") or charge_obj.get("amount") or charge_obj.get("bond") or 0
                )
                c_amt_str = f"{c_amt_float:,.2f}" if c_amt_float > 0 else ""
            elif isinstance(charge_obj, dict):
                c_desc = charge_obj.get("charge") or charge_obj.get("description") or charge_obj.get("name") or ""
                c_case = charge_obj.get("case_number") or case_number
                c_poa = _row_poa(charge_obj.get("poa_number"), poa_list, idx, poa, case_poas)
                c_amt_float = _safe_money(
                    charge_obj.get("bond_amount") or charge_obj.get("amount") or charge_obj.get("bond") or 0
                )
                c_amt_str = f"{c_amt_float:,.2f}" if c_amt_float > 0 else ""
            elif companion is not None:
                c_desc = companion.charge
                c_case = companion.case_number or case_number
                c_poa = _row_poa(companion.poa_number, poa_list, idx, poa, case_poas)
                c_amt_str = bond_formatted if idx == 0 else ""
            elif isinstance(charge_obj, str) and charge_obj.strip():
                c_desc = charge_obj.strip()
                c_case = case_number
                c_poa = poa_list[idx] if idx < len(poa_list) else poa
                c_amt_str = bond_formatted if idx == 0 else ""
            elif idx < len(charges_list):
                # Pipe/newline-split booking charge strings (not only list charge_details)
                c_desc = charges_list[idx]
                c_case = case_number
                c_poa = poa_list[idx] if idx < len(poa_list) else poa
                c_amt_str = bond_formatted if idx == 0 else ""
            elif idx == 0 and charges_summary and not verbatim_rows:
                c_desc = charges_summary
                c_case = case_number
                c_poa = poa
                c_amt_str = bond_formatted
            else:
                c_desc, c_case, c_poa, c_amt_str = "", "", "", ""

            if placed is not None:
                row_fields[f"offense_{i}"] = c_desc
                row_fields[f"charge_{i}"] = c_desc
            # statute_ and degree_ are not fields on template 1 or template 5.
            row_fields[f"case_number_{i}"] = c_case
            row_fields[f"case_{i}"] = c_case
            row_fields[f"poa_number_{i}"] = c_poa
            row_fields[f"poa_{i}"] = c_poa
            row_fields[f"bond_amount_{i}"] = c_amt_str
            row_fields[f"numeric_bond_amount_{i}"] = c_amt_str

        # Determine collateral receipt number from first POA suffix
        surety_id = str(bond_data.get("surety_id", "osi")).lower()
        first_poa_digits = "".join(filter(str.isdigit, poa_list[0] if poa_list else poa))
        collateral_receipt_number = ""
        if first_poa_digits:
            if surety_id == "palmetto":
                collateral_receipt_number = first_poa_digits[-6:]
            else:
                collateral_receipt_number = first_poa_digits[-8:]

        from dashboard.collateral_payment_method import payment_source

        # One stored method, or None. None leaves every payment box blank.
        collateral_pay = payment_source(bond_data)

        bond_state = (
            str(
                bond_data.get("state")
                or bond_data.get("defendant_state")
                or def_.get("state")
                or "FL"
            )
            .strip()
            .upper()
            or "FL"
        )
        # Keys intentionally duplicated for OSI/Palmetto template naming variance
        values: Dict[str, Any] = {
            **row_fields,
            "defendant_name": defendant_name,
            "DefendantName": defendant_name,
            "FullName": indemnitor_name or defendant_name,
            "indemnitor_name": indemnitor_header,
            "IndemnitorName": indemnitor_header,
            "IndName": indemnitor_header,
            "coindemnitor_name": coindemnitor_name,
            "county": county,
            "County": county,
            "county_full": county_full,
            "state": bond_state,
            "State": bond_state,
            "state_notary": str(bond_data.get("state_notary") or bond_state).strip(),
            "county_notary": str(bond_data.get("county_notary") or county).strip(),
            "court_type": court_type,
            "CourtType": court_type,
            "charges_summary": charges_summary,
            "charges": charges_summary,
            # Palmetto appearance chargesField2 is named charge_line_2.
            # offense_2 is the second charge string. Copy it so that box fills.
            # Live template 5 has no widget by this name; the rebuild spec does.
            "charge_line_2": row_fields.get("offense_2") or (
                verbatim_rows[1].charge if len(verbatim_rows) > 1 else ""
            ),
            "case_number": case_number,
            "CaseNum": case_number,
            "poa_number": poa,
            "PowerNum": poa,
            "all_poa_numbers": poa_all or poa,
            "poa_numbers": poa_all or poa,
            "bond_numbers": poa_all or poa,
            "BondNumbers": poa_all or poa,
            "collateral_receipt_number": collateral_receipt_number,
            # Palmetto collateral-receipt payment boxes. Empty stays off.
            # Literal keys so the hydration snapshot sees every name.
            "collateral_cash_checkbox": (
                True if collateral_pay == "collateral_cash" else ""
            ),
            "collateral_check_checkbox": (
                True if collateral_pay == "collateral_check" else ""
            ),
            "collateral_money_order_checkbox": (
                True if collateral_pay == "collateral_money_order" else ""
            ),
            "collateral_credit_card_checkbox": (
                True if collateral_pay == "collateral_credit_card" else ""
            ),
            "collateral_other": (
                True if collateral_pay == "collateral_other" else ""
            ),
            "booking_number": booking,
            "court_date": court_date,
            "CourtDate": court_date,
            # Appearance-bond CourtDateAndTimeField is named court_datetime.
            # court_date is the Write Bond key. Copy it so that box can fill.
            # A separate time is joined only when the date is not TBN.
            "court_datetime": (
                f"{court_date} {court_time}".strip()
                if court_time and str(court_date).strip().upper() != "TBN"
                else str(court_date).strip()
            ),
            "date": today_long,
            "Date": today_long,
            "today_date": today_slash,
            "today_date_long": today_long,
            "date_written_out": today_long,
            "bond_date_written": today_long,
            "formatted_date": today_long,
            "today_day": today_day,
            "bond_date_day": today_day,
            "today_month": today_month,
            "bond_date_month": today_month,
            "today_year_2digit": today_year_2digit,
            "bond_date_year_2digit": today_year_2digit,
            "numeric_full_bond_amount": bond_formatted,
            "numeric_full_bond_amount_dollar": bond_formatted_dollar,
            "bond_amount": bond_formatted_dollar,
            "bond_amount_numeric": bond_formatted,
            "bond_amount_words": bond_words,
            "bond_amount_written": bond_words,
            "full_bond_amount_words": bond_words,
            "numeric_premium": prem_formatted,
            "numeric_premium_dollar": prem_formatted_dollar,
            "premium_amount": prem_formatted_dollar,
            "premium_numeric": prem_formatted,
            "premium_words": prem_words,
            "premium_written": prem_words,
            "written_premium": prem_words,
            "indemnitor_address": ind_address,
            "defendant_address": def_address,
            "DefAddress": def_address,
            "defendant_phone": bond_data.get("defendant_phone") or def_.get("phone") or "",
            "defendant_email": bond_data.get("defendant_email") or def_.get("email") or "",
            "defendant_dob": bond_data.get("defendant_dob") or def_.get("dob") or def_.get("date_of_birth") or "",
            "defendant_dl": bond_data.get("defendant_dl") or def_.get("dl") or def_.get("dl_number") or "",
            "defendant_dl_state": bond_data.get("defendant_dl_state") or def_.get("dl_state") or def_.get("dlState") or "FL",
            "defendant_ssn": bond_data.get("defendant_ssn") or def_.get("ssn") or "",
            "defendant_city": bond_data.get("defendant_city") or def_.get("city") or "",
            "defendant_state": bond_data.get("defendant_state") or def_.get("state") or "FL",
            "defendant_zip": bond_data.get("defendant_zip") or def_.get("zip") or def_.get("zipcode") or "",
            "defendant_children_names_ages": bond_data.get("children_names_ages") or def_.get("children_names_ages") or def_.get("children_names_ages_1") or "",
            "children_names_ages_1": bond_data.get("children_names_ages_1") or bond_data.get("children_names_ages") or def_.get("children_names_ages_1") or def_.get("children_names_ages") or "",
            "children_names_ages_2": bond_data.get("children_names_ages_2") or def_.get("children_names_ages_2") or "",
            "children_school_1": bond_data.get("children_school_1") or bond_data.get("children_school") or def_.get("children_school_1") or def_.get("children_school") or "",
            "children_school_2": bond_data.get("children_school_2") or def_.get("children_school_2") or "",
            "ssa_release_reason": bond_data.get("ssa_release_reason") or "Bail bond underwriting and supervision",
            "ssa_other_records_text": bond_data.get("ssa_other_records_text") or "any and all for location purposes",
            "down_payment_amount": bond_data.get("down_payment_amount") or bond_data.get("down_payment") or "",
            "balance_financed_amount": bond_data.get("balance_financed_amount") or bond_data.get("balance_financed") or "",
            "number_of_payments": bond_data.get("number_of_payments") or bond_data.get("num_payments") or "",
            "payment_amount": bond_data.get("payment_amount") or "",
            "first_payment_due_date": bond_data.get("first_payment_due_date") or bond_data.get("first_due_date") or "",
            "final_payment_due_date": bond_data.get("final_payment_due_date") or bond_data.get("final_due_date") or "",
            "payment_due_date_1": bond_data.get("payment_due_date_1") or "",
            "payment_amount_1": bond_data.get("payment_amount_1") or "",
            "payment_due_date_2": bond_data.get("payment_due_date_2") or "",
            "payment_amount_2": bond_data.get("payment_amount_2") or "",
            "payment_due_date_3": bond_data.get("payment_due_date_3") or "",
            "payment_amount_3": bond_data.get("payment_amount_3") or "",
            "payment_due_date_4": bond_data.get("payment_due_date_4") or "",
            "payment_amount_4": bond_data.get("payment_amount_4") or "",
            "indemnitor_phone": bond_data.get("indemnitor_phone") or ind.get("phone") or "",
            "indemnitor_email": bond_data.get("indemnitor_email") or ind.get("email") or "",
            "indemnitor_dob": bond_data.get("indemnitor_dob") or ind.get("dob") or "",
            "indemnitor_dl": bond_data.get("indemnitor_dl") or ind.get("dl") or ind.get("dl_number") or "",
            "indemnitor_ssn": bond_data.get("indemnitor_ssn") or ind.get("ssn") or "",
            "indemnitor_city": bond_data.get("indemnitor_city") or ind.get("city") or "",
            "indemnitor_state": bond_data.get("indemnitor_state") or ind.get("state") or "FL",
            "indemnitor_zip": bond_data.get("indemnitor_zip") or ind.get("zip") or "",
            "relationship": bond_data.get("relationship") or ind.get("relationship") or "",
            "indemnitor_relationship": bond_data.get("relationship") or ind.get("relationship") or "",
            "indemnitor_city_state_zip": bond_data.get("indemnitor_city_state_zip") or ind.get("city_state_zip") or "",
            "indemnitor_employer": bond_data.get("indemnitor_employer") or ind.get("employer") or "",
            "indemnitor_employer_phone": bond_data.get("indemnitor_employer_phone") or ind.get("employer_phone") or "",
            "indemnitor_employer_address": bond_data.get("indemnitor_employer_address") or ind.get("employer_address") or ind.get("employerAddress") or "",
            "indemnitor_work_phone": (
                bond_data.get("indemnitor_work_phone")
                or ind.get("work_phone")
                or ind.get("employer_phone")
                or ""
            ),
            "indemnitor_phone2": (
                bond_data.get("indemnitor_phone2")
                or ind.get("phone2")
                or ind.get("other_phone")
                or ""
            ),
            "AgencyName": "Shamrock Bail Bonds",
            "agency_name": "Shamrock Bail Bonds",
            "AgentName": agent_name,
            "agent_name": agent_name,
            "AgentLicense": agent_license,
            "agent_license": agent_license,
            "bondsman_name": agent_name,
            "bondsman_license": agent_license,
        }

        def_first, def_middle, def_last = _split_full_name(raw_defendant_name)
        _display_first, _display_last, name_is_ambiguous = _first_and_last_from_raw(raw_defendant_name)
        ind_first, ind_middle, ind_last = _split_full_name(indemnitor_name)
        if def_.get("name_parts_synthesized") and name_is_ambiguous:
            def_first, def_middle, def_last = "", "", ""
        elif not def_.get("name_parts_synthesized"):
            stored_first = _person_text(def_, "first_name", "firstName", "First_Name")
            stored_middle = _person_text(def_, "middle_name", "middleName", "Middle_Name")
            stored_last = _person_text(def_, "last_name", "lastName", "Last_Name")
            if stored_first and not def_.get("first_name_synthesized"):
                def_first = stored_first
            elif name_is_ambiguous or def_.get("first_name_synthesized"):
                def_first = "" if name_is_ambiguous else def_first
            if stored_middle and not def_.get("middle_name_synthesized"):
                def_middle = stored_middle
            elif name_is_ambiguous:
                def_middle = ""
            if stored_last and not def_.get("last_name_synthesized"):
                def_last = stored_last
                if _name_token(_display_last) != _name_token(stored_last):
                    if not (stored_first and not def_.get("first_name_synthesized")):
                        def_first = ""
                    if not (stored_middle and not def_.get("middle_name_synthesized")):
                        def_middle = ""
            elif name_is_ambiguous or def_.get("last_name_synthesized"):
                def_last = "" if name_is_ambiguous else def_last
        ind_first = _person_text(ind, "first_name", "firstName", "First_Name") or ind_first
        ind_middle = _person_text(ind, "middle_name", "middleName", "Middle_Name") or ind_middle
        ind_last = _person_text(ind, "last_name", "lastName", "Last_Name") or ind_last

        if not values.get("indemnitor_city_state_zip"):
            city = values.get("indemnitor_city") or ""
            state = values.get("indemnitor_state") or ""
            zipc = values.get("indemnitor_zip") or ""
            rest = " ".join(p for p in (state, zipc) if p).strip()
            if city and rest:
                values["indemnitor_city_state_zip"] = f"{city}, {rest}"
            elif city or rest:
                values["indemnitor_city_state_zip"] = city or rest

        # Live OSI + Palmetto template keys. If CRM/OCR/portal has it, prefill it.
        values.update({
            "DefFirstName": def_first,
            "DefMiddleName": def_middle,
            "DefLastName": def_last,
            "indemnitor_first_name": ind_first,
            "indemnitor_middle_name": ind_middle,
            "indemnitor_last_name": ind_last,
            # Master-dictionary / PDF-widget aliases (OSI+Palmetto naming variance)
            "DefName": defendant_name,
            "DefCity": values.get("defendant_city") or "",
            "DefState": values.get("defendant_state") or "FL",
            "DefZip": values.get("defendant_zip") or "",
            "IndFirstName": ind_first,
            "IndMiddleName": ind_middle,
            "IndLastName": ind_last,
            "IndAddress": values.get("indemnitor_address") or "",
            "IndCity": values.get("indemnitor_city") or "",
            "IndState": values.get("indemnitor_state") or "FL",
            "IndZip": values.get("indemnitor_zip") or "",
            "IndCityStateZip": values.get("indemnitor_city_state_zip") or "",
            "IndDL": values.get("indemnitor_dl") or "",
            "IndDOB": values.get("indemnitor_dob") or "",
            "IndPhone": values.get("indemnitor_phone") or "",
            "Ind2Name": values.get("coindemnitor_name") or "",
            "defendant_employer": _text(
                bond_data.get("defendant_employer"), _person_text(def_, "employer", "Employer")
            ),
            "defendant_employer_phone": _text(
                bond_data.get("defendant_employer_phone"),
                _person_text(def_, "employer_phone", "employerPhone"),
            ),
            "defendant_employer_address": _text(
                bond_data.get("defendant_employer_address"),
                _person_text(def_, "employer_address", "employerAddress"),
            ),
            "defendant_employer_how_long": _text(
                bond_data.get("defendant_employer_how_long"),
                _person_text(def_, "employer_how_long", "employerHowLong"),
            ),
            "defendant_height": _text(
                bond_data.get("defendant_height"), _person_text(def_, "height", "Height")
            ),
            "defendant_weight": _text(
                bond_data.get("defendant_weight"), _person_text(def_, "weight", "Weight")
            ),
            "defendant_hair": _text(
                bond_data.get("defendant_hair"),
                _person_text(def_, "hair", "hair_color", "Hair"),
            ),
            "defendant_eyes": _text(
                bond_data.get("defendant_eyes"),
                _person_text(def_, "eyes", "eye_color", "Eyes"),
            ),
            "defendant_race": _text(
                bond_data.get("defendant_race"), _person_text(def_, "race", "Race")
            ),
            "defendant_tattoos": _text(
                bond_data.get("defendant_tattoos"), _person_text(def_, "tattoos", "Tattoos")
            ),
            "defendant_alias": _text(
                bond_data.get("defendant_alias"), _person_text(def_, "alias", "Alias")
            ),
            "defendant_address_how_long": _text(
                bond_data.get("defendant_address_how_long"),
                _person_text(def_, "address_how_long", "how_long"),
            ),
            "defendant_former_address": _text(
                bond_data.get("defendant_former_address"),
                _person_text(def_, "former_address"),
            ),
            "defendant_former_address_how_long": _text(
                bond_data.get("defendant_former_address_how_long"),
                _person_text(def_, "former_address_how_long"),
            ),
            "defendant_boss": _text(bond_data.get("defendant_boss"), _person_text(def_, "boss", "supervisor")),
            "defendant_previous_employment": _text(
                bond_data.get("defendant_previous_employment"),
                _person_text(def_, "previous_employment"),
            ),
            "defendant_previous_employment_how_long": _text(
                bond_data.get("defendant_previous_employment_how_long"),
                _person_text(def_, "previous_employment_how_long"),
            ),
            "DefHeight": _text(bond_data.get("defendant_height"), _person_text(def_, "height", "Height")),
            "DefWeight": _text(bond_data.get("defendant_weight"), _person_text(def_, "weight", "Weight")),
            "DefRace": _text(bond_data.get("defendant_race"), _person_text(def_, "race", "Race")),
            "DefHair": _text(bond_data.get("defendant_hair"), _person_text(def_, "hair", "hair_color", "Hair")),
            "DefEyes": _text(bond_data.get("defendant_eyes"), _person_text(def_, "eyes", "eye_color", "Eyes")),
            "DefSex": _text(bond_data.get("defendant_sex"), _person_text(def_, "sex", "gender", "Sex")),
            "DefEmployer": _text(bond_data.get("defendant_employer"), _person_text(def_, "employer")),
            "DefPhone": _text(bond_data.get("defendant_phone"), _person_text(def_, "phone")),
            "DefDOB": _text(bond_data.get("defendant_dob"), _person_text(def_, "dob", "date_of_birth")),
            "DefDL": _text(bond_data.get("defendant_dl"), _person_text(def_, "dl", "dl_number")),
            "DefDLState": _text(bond_data.get("defendant_dl_state"), _person_text(def_, "dl_state"), "FL"),
            "indemnitor_vehicle_year": _text(
                bond_data.get("indemnitor_vehicle_year"), _person_text(ind, "vehicle_year")
            ),
            "indemnitor_vehicle_make": _text(
                bond_data.get("indemnitor_vehicle_make"), _person_text(ind, "vehicle_make")
            ),
            "indemnitor_vehicle_model": _text(
                bond_data.get("indemnitor_vehicle_model"), _person_text(ind, "vehicle_model")
            ),
            "indemnitor_vehicle_color": _text(
                bond_data.get("indemnitor_vehicle_color"), _person_text(ind, "vehicle_color")
            ),
            "indemnitor_mortgage_co": _text(
                bond_data.get("indemnitor_mortgage_co"), _person_text(ind, "mortgage_co")
            ),
            "indemnitor_mortgage_amount": _text(
                bond_data.get("indemnitor_mortgage_amount"), _person_text(ind, "mortgage_amount")
            ),
            "indemnitor_spouse_name": _text(
                bond_data.get("indemnitor_spouse_name"), _person_text(ind, "spouse_name")
            ),
            "indemnitor_spouse_dob": _text(
                bond_data.get("indemnitor_spouse_dob"), _person_text(ind, "spouse_dob")
            ),
            "indemnitor_spouse_email": _text(
                bond_data.get("indemnitor_spouse_email"), _person_text(ind, "spouse_email")
            ),
            "indemnitor_spouse_dl": _text(
                bond_data.get("indemnitor_spouse_dl"), _person_text(ind, "spouse_dl")
            ),
            "indemnitor_spouse_ssn": _text(
                bond_data.get("indemnitor_spouse_ssn"), _person_text(ind, "spouse_ssn")
            ),
            "indemnitor_spouse_employer": _text(
                bond_data.get("indemnitor_spouse_employer"), _person_text(ind, "spouse_employer")
            ),
            "indemnitor_spouse_employer_address": _text(
                bond_data.get("indemnitor_spouse_employer_address"),
                _person_text(ind, "spouse_employer_address"),
            ),
            "indemnitor_spouse_phone": _text(
                bond_data.get("indemnitor_spouse_phone"), _person_text(ind, "spouse_phone")
            ),
            "indemnitor_spouse_work_phone": _text(
                bond_data.get("indemnitor_spouse_work_phone"), _person_text(ind, "spouse_work_phone")
            ),
            "indemnitor_parents_names": _text(
                bond_data.get("indemnitor_parents_names"),
                _person_text(ind, "parents_names", "indemnitor_parents_names"),
            ),
            "indemnitor_spouse_parents_address": _text(
                bond_data.get("indemnitor_spouse_parents_address"),
                _person_text(ind, "spouse_parents_address", "indemnitor_spouse_parents_address"),
            ),
            "reference_1_name": _text(
                bond_data.get("reference_1_name"), _person_text(ind, "ref1Name", "reference_1_name")
            ),
            "reference_1_phone": _text(
                bond_data.get("reference_1_phone"), _person_text(ind, "ref1Phone", "reference_1_phone")
            ),
            "reference_1_address": _text(
                bond_data.get("reference_1_address"), _person_text(ind, "ref1Address", "reference_1_address")
            ),
            "reference_1_relation": _text(
                bond_data.get("reference_1_relation"),
                _person_text(ind, "ref1Relation", "reference_1_relation"),
            ),
            "reference_2_name": _text(
                bond_data.get("reference_2_name"), _person_text(ind, "ref2Name", "reference_2_name")
            ),
            "reference_2_phone": _text(
                bond_data.get("reference_2_phone"), _person_text(ind, "ref2Phone", "reference_2_phone")
            ),
            "reference_2_address": _text(
                bond_data.get("reference_2_address"), _person_text(ind, "ref2Address", "reference_2_address")
            ),
            "reference_2_relation": _text(
                bond_data.get("reference_2_relation"),
                _person_text(ind, "ref2Relation", "reference_2_relation"),
            ),
            "reference_3_name": _text(
                bond_data.get("reference_3_name"), _person_text(ind, "ref3Name", "reference_3_name")
            ),
            "reference_3_phone": _text(
                bond_data.get("reference_3_phone"), _person_text(ind, "ref3Phone", "reference_3_phone")
            ),
            "reference_3_address": _text(
                bond_data.get("reference_3_address"), _person_text(ind, "ref3Address", "reference_3_address")
            ),
            "reference_3_relation": _text(
                bond_data.get("reference_3_relation"),
                _person_text(ind, "ref3Relation", "reference_3_relation"),
            ),
            "def_parent_name": _text(bond_data.get("def_parent_name"), _person_text(def_, "parent_name")),
            "def_parent_phone": _text(bond_data.get("def_parent_phone"), _person_text(def_, "parent_phone")),
            "def_parent_address": _text(
                bond_data.get("def_parent_address"), _person_text(def_, "parent_address")
            ),
            "def_spouse_parent_name": _text(
                bond_data.get("def_spouse_parent_name"),
                _person_text(def_, "spouse_parent_name"),
                bond_data.get("defendant_spouse_name"),
                _person_text(def_, "spouse_name"),
            ),
            "def_spouse_parent_phone": _text(
                bond_data.get("def_spouse_parent_phone"),
                _person_text(def_, "spouse_parent_phone"),
                bond_data.get("defendant_spouse_phone"),
                _person_text(def_, "spouse_phone"),
            ),
            "def_spouse_parent_address": _text(
                bond_data.get("def_spouse_parent_address"),
                _person_text(def_, "spouse_parent_address"),
                bond_data.get("defendant_spouse_address"),
                _person_text(def_, "spouse_address"),
            ),
            "defendant_spouse_name": _text(
                bond_data.get("defendant_spouse_name"), _person_text(def_, "spouse_name")
            ),
            "defendant_spouse_phone": _text(
                bond_data.get("defendant_spouse_phone"), _person_text(def_, "spouse_phone")
            ),
            "defendant_spouse_address": _text(
                bond_data.get("defendant_spouse_address"), _person_text(def_, "spouse_address")
            ),
            "defendant_spouse_employer": _text(
                bond_data.get("defendant_spouse_employer"), _person_text(def_, "spouse_employer")
            ),
            "defendant_spouse_employment_address": _text(
                bond_data.get("defendant_spouse_employment_address"),
                bond_data.get("defendant_spouse_address"),
                _person_text(def_, "spouse_employment_address", "spouse_address"),
            ),
            "spouse_employment_phone_number": _text(
                bond_data.get("spouse_employment_phone_number"),
                bond_data.get("defendant_spouse_phone"),
                _person_text(def_, "spouse_employment_phone", "spouse_phone"),
            ),
            "def_current_bail_yes_no": _text(
                bond_data.get("def_current_bail_yes_no"),
                bond_data.get("defendant_out_on_bail_now"),
                _person_text(def_, "current_bail_yes_no", "out_on_bail_now"),
            ),
            "def_current_bail_surety": _text(
                bond_data.get("def_current_bail_surety"),
                bond_data.get("defendant_other_surety"),
                _person_text(def_, "current_bail_surety", "other_surety"),
            ),
            "defendant_out_on_bail_now": _text(
                bond_data.get("defendant_out_on_bail_now"),
                bond_data.get("def_current_bail_yes_no"),
                _person_text(def_, "out_on_bail_now", "current_bail_yes_no"),
            ),
            "defendant_other_surety": _text(
                bond_data.get("defendant_other_surety"),
                bond_data.get("def_current_bail_surety"),
                _person_text(def_, "other_surety", "current_bail_surety"),
            ),
            "def_best_friend_name": _text(
                bond_data.get("def_best_friend_name"), _person_text(def_, "best_friend_name")
            ),
            "def_best_friend_phone": _text(
                bond_data.get("def_best_friend_phone"), _person_text(def_, "best_friend_phone")
            ),
            "def_best_friend_address": _text(
                bond_data.get("def_best_friend_address"), _person_text(def_, "best_friend_address")
            ),
            "def_attorney_name": _text(
                bond_data.get("def_attorney_name"), _person_text(def_, "attorney_name")
            ),
            "def_attorney_phone": _text(
                bond_data.get("def_attorney_phone"), _person_text(def_, "attorney_phone")
            ),
            "def_attorney_address": _text(
                bond_data.get("def_attorney_address"), _person_text(def_, "attorney_address")
            ),
            "def_vehicle_year": _text(bond_data.get("def_vehicle_year"), _person_text(def_, "vehicle_year")),
            "def_vehicle_make": _text(bond_data.get("def_vehicle_make"), _person_text(def_, "vehicle_make")),
            "def_vehicle_model": _text(bond_data.get("def_vehicle_model"), _person_text(def_, "vehicle_model")),
            "def_vehicle_color": _text(bond_data.get("def_vehicle_color"), _person_text(def_, "vehicle_color")),
            "def_vehicle_plate": _text(bond_data.get("def_vehicle_plate"), _person_text(def_, "vehicle_plate")),
            "def_vehicle_lender": _text(
                bond_data.get("def_vehicle_lender"), _person_text(def_, "vehicle_lender")
            ),
            "def_vehicle_amount_owed": _text(
                bond_data.get("def_vehicle_amount_owed"), _person_text(def_, "vehicle_amount_owed")
            ),
            "def_vehicle_purchase_location": _text(
                bond_data.get("def_vehicle_purchase_location"),
                _person_text(def_, "vehicle_purchase_location"),
            ),
            "def_facebook": _text(bond_data.get("def_facebook"), _person_text(def_, "facebook")),
            "def_instagram": _text(bond_data.get("def_instagram"), _person_text(def_, "instagram")),
            "def_prior_arrests": _text(
                bond_data.get("def_prior_arrests"), _person_text(def_, "prior_arrests")
            ),
            "def_prior_convicted": _text(
                bond_data.get("def_prior_convicted"), _person_text(def_, "prior_convicted")
            ),
            "def_prior_offense": _text(
                bond_data.get("def_prior_offense"), _person_text(def_, "prior_offense")
            ),
            "def_remarks": _text(bond_data.get("def_remarks"), _person_text(def_, "remarks")),
            "def_sibling_1_name": _text(
                bond_data.get("def_sibling_1_name"), _person_text(def_, "sibling_1_name")
            ),
            "def_sibling_1_phone": _text(
                bond_data.get("def_sibling_1_phone"), _person_text(def_, "sibling_1_phone")
            ),
            "def_sibling_1_address": _text(
                bond_data.get("def_sibling_1_address"), _person_text(def_, "sibling_1_address")
            ),
            "def_sibling_2_name": _text(
                bond_data.get("def_sibling_2_name"), _person_text(def_, "sibling_2_name")
            ),
            "def_sibling_2_phone": _text(
                bond_data.get("def_sibling_2_phone"), _person_text(def_, "sibling_2_phone")
            ),
            "def_sibling_2_address": _text(
                bond_data.get("def_sibling_2_address"), _person_text(def_, "sibling_2_address")
            ),
            "def_sibling_3_name": _text(
                bond_data.get("def_sibling_3_name"), _person_text(def_, "sibling_3_name")
            ),
            "def_sibling_3_phone": _text(
                bond_data.get("def_sibling_3_phone"), _person_text(def_, "sibling_3_phone")
            ),
            "def_sibling_3_address": _text(
                bond_data.get("def_sibling_3_address"), _person_text(def_, "sibling_3_address")
            ),
            "agency_phone": os.getenv("BOND_AGENT_PHONE", "(239) 332-2245"),
            "agency_address": os.getenv("BOND_AGENCY_ADDRESS", "1528 Broadway, Fort Myers, FL 33901"),
            "premium_down_payment_numeric": _text(
                bond_data.get("premium_down_payment_numeric"),
                bond_data.get("down_payment_amount"),
                bond_data.get("down_payment"),
            ),
            "premium_down_payment_written": _text(
                bond_data.get("premium_down_payment_written"),
                _amount_to_words(bond_data.get("down_payment_amount") or bond_data.get("down_payment")),
            ),
            "numeric_downpayment": _text(
                bond_data.get("numeric_downpayment"),
                bond_data.get("down_payment_amount"),
                bond_data.get("down_payment"),
            ),
            "numeric_balance_due": _text(
                bond_data.get("numeric_balance_due"),
                bond_data.get("balance_financed_amount"),
                bond_data.get("balance_financed"),
            ),
            "defendant_date_1": today_slash,
            "defendant_date_5": today_slash,
            "indemnitor_date_1": today_slash,
            "indemnitor_date_5": today_slash,
            "agent_date_1": today_slash,
            "coindemnitor_date_1": today_slash,
        })
        # Template 5 names the same facts with a longer key. Copy only a
        # present source. The FL default on defendant_dl_state is not a
        # captured license state, so license state is copied from the party.
        party_dl_state = _text(_person_text(def_, "dl_state", "dlState"))
        if party_dl_state:
            values["defendant_license_state"] = party_dl_state
        for dest, src in {
            "defendant_eye_color": "defendant_eyes",
            "defendant_hair_color": "defendant_hair",
            "defendant_boss_name": "defendant_boss",
            "defendant_license_number": "defendant_dl",
            "defendant_nickname": "defendant_alias",
            "defendant_attorney_name": "def_attorney_name",
            "defendant_attorney_address": "def_attorney_address",
            "defendant_attorney_phone": "def_attorney_phone",
            "defendant_prior_arrests": "def_prior_arrests",
            "defendant_prior_offense": "def_prior_offense",
            "defendant_remarks": "def_remarks",
            "defendant_sibling_name_1": "def_sibling_1_name",
            "defendant_sibling_name_2": "def_sibling_2_name",
            "defendant_sibling_name_3": "def_sibling_3_name",
            "defendant_sibling_address_1": "def_sibling_1_address",
            "defendant_sibling_address_2": "def_sibling_2_address",
            "defendant_sibling_address_3": "def_sibling_3_address",
            "defendant_sibling_1_phone": "def_sibling_1_phone",
            "defendant_sibling_2_phone": "def_sibling_2_phone",
            "defendant_sibling_3_phone": "def_sibling_3_phone",
            "defendant_children_name_age_1": "children_names_ages_1",
            "defendant_children_name_age_2": "children_names_ages_2",
            "defendant_child2_school": "children_school_2",
            # Palmetto template 5 names for the same free-text facts.
            "def_how_long_at_address_1": "defendant_address_how_long",
            "def_how_long_at_address_2": "defendant_former_address_how_long",
            "defendant_how_long_at_job": "defendant_employer_how_long",
            "defendant_how_long_at_job_2": "defendant_previous_employment_how_long",
            "defendant_bff_name": "def_best_friend_name",
            "defendant_bff_address": "def_best_friend_address",
            "defendant_bff_phone": "def_best_friend_phone",
            "defendant_car_year": "def_vehicle_year",
            "defendant_car_make": "def_vehicle_make",
            "defendant_car_model": "def_vehicle_model",
            "defendant_car_color": "def_vehicle_color",
            "defendant_car_license_tag": "def_vehicle_plate",
            "defendant_car_loan_vendor": "def_vehicle_lender",
            "defendant_car_purchase_location": "def_vehicle_purchase_location",
            "defendant_auto_loan": "def_vehicle_amount_owed",
            "defendant_marks_tattoos": "defendant_tattoos",
            "defendant_parents_name": "def_parent_name",
            "defendant_parents_address": "def_parent_address",
            "defendant_parents_phone": "def_parent_phone",
            "defendant_spouse_employment": "defendant_spouse_employer",
            "defendant_spouse_parents_name": "def_spouse_parent_name",
            "defendant_spouse_parents_address": "def_spouse_parent_address",
            "defendant_spouse_parents_phone": "def_spouse_parent_phone",
            "defendant_work_phone_number": "defendant_employer_phone",
            "indemnitor_alternate_phone": "indemnitor_phone2",
            # Both widgets are free-text. The CRM stores one string, not a flag or a list.
            "defendant_prior_convictions": "def_prior_convicted",
        }.items():
            if values.get(src) and not values.get(dest):
                values[dest] = values[src]
        # A social password is typed by the signer. Never copy one from the case.
        values.pop("defendant_social_media_password", None)
        # Template 7 has its own co-indemnitor block and Schedule A.
        # Template 5 does not, so those names are left unset and the
        # indemnitor header stays the combined name.
        template_names = _field_names_for_packet(surety_id, template_id)
        assert_single_coindemnitor_capacity(
            bond_data.get("indemnitors"),
            template_id=template_id,
            surety_id=surety_id,
            template_field_names=template_names,
        )
        if "coindemnitor_name" in template_names and coindemnitor_name and indemnitor_name:
            for key in ("indemnitor_name", "IndemnitorName", "IndName"):
                if values.get(key) == indemnitor_header:
                    values[key] = indemnitor_name
            if values.get("FullName") == indemnitor_header:
                values["FullName"] = indemnitor_name
        if "coindemnitor_phone" in template_names and coindemnitor_phone:
            values["coindemnitor_phone"] = coindemnitor_phone
        if "coindemnitor_email" in template_names and coindemnitor_email:
            values["coindemnitor_email"] = coindemnitor_email
        if "coindemnitor_block_label" in template_names and coindemnitor_name:
            values["coindemnitor_block_label"] = "Co-Indemnitor"
        if "schedule_a" in template_names and verbatim_rows:
            schedule_lines: List[str] = []
            for index, row in enumerate(verbatim_rows, start=1):
                poa_text = row.poa_number or (poa_list[index - 1] if index - 1 < len(poa_list) else poa)
                bond_text = _schedule_money(row.bond_amount)
                parts = [f"{index}. {row.charge}"]
                if poa_text:
                    parts.append(f"POA {poa_text}")
                if bond_text:
                    parts.append(f"Bond {bond_text}")
                schedule_lines.append(" — ".join(parts))
            if bond_formatted_dollar:
                schedule_lines.append(f"Total bond: {bond_formatted_dollar}")
            if prem_formatted_dollar:
                schedule_lines.append(f"Premium: {prem_formatted_dollar}")
            # Amount paid is a confirmed ledger receipt. The write-time down
            # payment is not printed, and the balance is premium minus that
            # receipt.
            schedule_lines.extend(schedule_a_money_lines(bond_data, prem_float))
            values["schedule_a"] = "\n".join(schedule_lines)
            if "schedule_a_label_indemnitor" in template_names and indemnitor_name:
                values["schedule_a_label_indemnitor"] = indemnitor_name
            if "schedule_a_label_coindemnitor" in template_names and coindemnitor_name:
                values["schedule_a_label_coindemnitor"] = coindemnitor_name
            if (
                "schedule_a_label_defendant" in template_names
                and defendant_name
                and defendant_name != "To Be Named"
            ):
                values["schedule_a_label_defendant"] = defendant_name
        # Drop empty strings so DocuSeal doesn't overwrite blank required fields with "".
        # Then drop charge names the live template does not have. DocuSeal would
        # ignore those and the charge would never appear on the signed packet.
        kept = {k: v for k, v in values.items() if v is not None and str(v).strip() != ""}
        return filter_unknown_charge_fields(kept, surety_id, template_id=template_id)

    def normalize_create_response(self, raw: Any) -> Dict[str, Any]:
        """
        Create submission returns either a list of submitters or a submission object.
        Normalize to { submission_id, submitters: [{id, role, email, slug, sign_url, ...}] }
        """
        submitters: List[Dict[str, Any]] = []
        submission_id = None

        if isinstance(raw, list):
            submitters = list(raw)
            if submitters:
                submission_id = submitters[0].get("submission_id")
        elif isinstance(raw, dict):
            submission_id = raw.get("id") or raw.get("submission_id")
            submitters = list(raw.get("submitters") or [])
            if not submitters and raw.get("slug"):
                # single-submitter shape
                submitters = [raw]
                submission_id = raw.get("submission_id") or submission_id

        normalized = []
        for s in submitters:
            slug = s.get("slug") or ""
            embed = s.get("embed_src") or ""
            sign_url = embed or self.sign_url_for_slug(slug)
            normalized.append(
                {
                    "id": s.get("id"),
                    "uuid": s.get("uuid"),
                    "submission_id": s.get("submission_id") or submission_id,
                    "role": s.get("role"),
                    "email": s.get("email"),
                    "name": s.get("name"),
                    "phone": s.get("phone"),
                    "external_id": s.get("external_id"),
                    "status": s.get("status"),
                    "slug": slug,
                    "sign_url": sign_url,
                    "metadata": s.get("metadata") or {},
                }
            )
        if submission_id is None and normalized:
            submission_id = normalized[0].get("submission_id")

        return {
            "submission_id": submission_id,
            "submitters": normalized,
            "raw": raw,
        }

    async def create_submission_for_packet(
        self,
        *,
        template_id: Union[int, str],
        packet_id: str,
        bond_data: Dict[str, Any],
        indemnitors: Optional[List[Dict[str, Any]]] = None,
        defendant: Optional[Dict[str, Any]] = None,
        send_email: bool = False,
        order: str = "random",
        include_defendant: bool = True,
        completed_redirect_url: Optional[str] = None,
        skip_bond_binding: bool = False,
        staff_test_case: bool = False,
        enforce_identity: bool = False,
        staff_authenticated: bool = False,
        template_field_names: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Build multi-party submitters from bond/packet context and create submission.

        indemnitors: list of {name, email, phone, ...}; falls back to bond_data indemnitor.
        defendant: optional override; falls back to bond_data defendant fields.
        """
        from dashboard.services.agency_billing import suspension_block
        from dashboard.services.surety_entitlements import SuretyEntitlementError, assert_entitled

        if await suspension_block():
            raise DocuSealPacketValidationError("tenant_suspended")
        packet_surety = str((bond_data or {}).get("surety_id") or "").strip()
        if packet_surety:
            try:
                await assert_entitled(packet_surety)
            except SuretyEntitlementError as exc:
                raise DocuSealPacketValidationError(exc.code) from exc
        bond_data = dict(bond_data or {})
        if template_id is None or str(template_id).strip() in ("", "0", "null", "none"):
            raise DocuSealPacketValidationError("DocuSeal packet blocked: a valid template_id is required.")
        # Identity gate first, before binding, the field payload, the HTTP
        # client, and any status change. Synthetic TEST- packets skip it
        # unless enforce_identity is honored. validate_docuseal_packet_binding
        # is unchanged and runs next.
        from dashboard.services.identity_verification_service import require_verified_indemnitors

        if not skip_bond_binding:
            await require_verified_indemnitors(
                bond_data=bond_data,
                indemnitors=indemnitors,
                bond_case_id=str(bond_data.get("bond_case_id") or ""),
                booking_number=str(bond_data.get("booking_number") or ""),
                packet_id=str(packet_id or ""),
                staff_test_case=bool(staff_test_case),
                enforce_identity=bool(enforce_identity),
                staff_authenticated=bool(staff_authenticated),
            )
        if skip_bond_binding:
            validate_shannon_voice_packet(
                packet_id=packet_id,
                bond_data=bond_data,
                indemnitors=indemnitors,
                defendant=defendant,
            )
        else:
            validate_docuseal_packet_binding(
                packet_id=packet_id,
                bond_data=bond_data,
                indemnitors=indemnitors,
                defendant=defendant,
                include_defendant=include_defendant,
            )
        if skip_bond_binding:
            await require_verified_indemnitors(
                bond_data=bond_data,
                indemnitors=indemnitors,
                bond_case_id=str(bond_data.get("bond_case_id") or ""),
                booking_number=str(bond_data.get("booking_number") or ""),
                packet_id=str(packet_id or ""),
                staff_test_case=bool(staff_test_case),
                enforce_identity=bool(enforce_identity),
                staff_authenticated=bool(staff_authenticated),
            )
        bond_data = dict(bond_data or {})
        agent_name, agent_license = resolve_writing_agent(bond_data)
        apply_writing_agent(bond_data, agent_name, agent_license)
        await attach_schedule_payment_sources(bond_data, template_id)
        raw_values = self.prefill_values_from_bond(bond_data, template_id=template_id)
        # Published "mapped" sureties add their PDF field names. OSI/Palmetto
        # seeds stay on canonical_prefill, so this dict is unchanged for them.
        surety_for_alias = str(
            bond_data.get("surety_id") or bond_data.get("surety") or ""
        ).strip().lower()
        if surety_for_alias:
            from dashboard.services.surety_packet_fill import (
                SuretyDataMissing,
                docuseal_mapped_aliases,
            )
            try:
                for key, val in docuseal_mapped_aliases(surety_for_alias, bond_data).items():
                    if key not in raw_values and str(val or "").strip():
                        raw_values[key] = val
            except SuretyDataMissing:
                raise
            except Exception:
                logger.warning("[docuseal] published field aliases skipped for surety=%s", surety_for_alias)

        from dashboard.services.charge_verbatim import filter_unknown_charge_fields

        raw_values = filter_unknown_charge_fields(
            raw_values,
            surety_for_alias or str(bond_data.get("surety_id") or "osi"),
            template_id=template_id,
        )

        in_person = bool(bond_data.get("in_person") or bond_data.get("in_person_scan"))
        payload_values: Dict[str, Any] = raw_values

        from dashboard.collateral_payment_method import (
            collateral_prefill_for_template,
            payment_source as collateral_payment_source,
        )
        from dashboard.services.docuseal_signing_ux import (
            field_names_for_template_id,
            omit_unknown_template_fields,
        )

        # Collateral boxes follow the vault method. A built-in inventory
        # (templates 5 and 6) drops a checkbox name that template lacks.
        # Passing template_field_names also drops every other unknown name.
        # Omitting it leaves the rest of the prefill in place.
        explicit_names = template_field_names
        inventory = explicit_names
        if inventory is None:
            inventory = field_names_for_template_id(template_id)
        payload_values, collateral_warnings = collateral_prefill_for_template(
            payload_values,
            inventory,
            collateral_payment_source(bond_data),
        )
        if explicit_names is not None:
            payload_values = omit_unknown_template_fields(payload_values, explicit_names)

        # Collect indemnitors (primary + co-indemnitors)
        inds: List[Dict[str, Any]] = []
        if indemnitors:
            inds = [i for i in indemnitors if _nonempty_party(i)]
        elif isinstance(bond_data.get("indemnitors"), list):
            inds = [i for i in bond_data["indemnitors"] if _nonempty_party(i)]
        if not inds:
            primary = {
                "name": raw_values.get("indemnitor_name") or bond_data.get("indemnitor_name"),
                "email": raw_values.get("indemnitor_email") or bond_data.get("indemnitor_email"),
                "phone": raw_values.get("indemnitor_phone") or bond_data.get("indemnitor_phone"),
            }
            if _nonempty_party(primary):
                inds = [primary]
        assert_single_coindemnitor_capacity(
            inds,
            template_id=template_id,
            surety_id=str(bond_data.get("surety_id") or bond_data.get("surety") or ""),
            template_field_names=explicit_names,
        )

        submitters: List[Dict[str, Any]] = []
        from dashboard.services.docuseal_signing_ux import (
            IDENTITY_READONLY_FIELD_NAMES,
            paperwork_done_url,
            paperwork_done_url_for,
            submission_fields_from_values,
        )

        extra_readonly = IDENTITY_READONLY_FIELD_NAMES if in_person else set()
        # OpenAPI: default_value hydrates Prefillable boxes; readonly locks staff facts.
        signer_fields = submission_fields_from_values(
            payload_values,
            extra_readonly=extra_readonly,
            template_field_names=explicit_names,
        )
        # Per-submitter redirect after that person finishes (not the whole packet).
        # Packet id and role only. The amount is loaded later from the bond.
        def _done_for(role_token: str) -> str:
            if completed_redirect_url:
                return completed_redirect_url
            if str(packet_id or "").strip():
                return paperwork_done_url_for(packet_id, role_token)
            return paperwork_done_url()

        # Optional Bondsman / agent role (template may require signature block)
        # Live OSI/Palmetto templates always define a bondsman submitter role (B5 smoke,
        # template editor field ownership). Default ON; set include_bondsman=false or
        # DOCUSEAL_INCLUDE_BONDSMAN=false only for explicit no-agent packets.
        if "include_bondsman" in bond_data:
            include_bondsman = bool(bond_data.get("include_bondsman"))
        else:
            include_bondsman = os.getenv("DOCUSEAL_INCLUDE_BONDSMAN", "true").lower() not in (
                "0", "false", "no",
            )
        if include_bondsman:
            agent_email = (
                bond_data.get("bondsman_email")
                or os.getenv("BOND_AGENT_EMAIL", "admin@shamrockbailbonds.biz")
            )
            agent_phone = bond_data.get("bondsman_phone") or os.getenv("BOND_AGENT_PHONE", "2393322245")
            submitters.append(
                self.build_submitter(
                    role=ROLE_BONDSMAN,
                    email=agent_email,
                    name=agent_name,
                    phone=agent_phone,
                    external_id=f"{packet_id}:bondsman",
                    values=payload_values,
                    metadata={"packet_id": packet_id, "party_role": "bondsman"},
                    send_email=send_email,
                    send_sms=False,
                    fields=signer_fields,
                    completed_redirect_url=_done_for(ROLE_BONDSMAN),
                )
            )

        for idx, ind in enumerate(inds):
            # Template roles: Indemnitor, Co-Indemnitor, Indemnitor 3+
            role = _role_for_indemnitor_index(idx)
            email = (ind.get("email") or "").strip()
            name = (
                ind.get("name")
                or ind.get("full_name")
                or " ".join(
                    filter(
                        None,
                        [
                            ind.get("firstName") or ind.get("first_name"),
                            ind.get("lastName") or ind.get("last_name"),
                        ],
                    )
                )
                or ""
            ).strip()
            phone = (ind.get("phone") or "").strip()
            party_role = "indemnitor" if idx == 0 else "co_indemnitor"
            submitters.append(
                self.build_submitter(
                    role=role,
                    email=email,
                    name=name,
                    phone=phone,
                    external_id=f"{packet_id}:indemnitor:{idx}",
                    values=payload_values,
                    metadata={
                        "packet_id": packet_id,
                        "party_role": party_role,
                        "indemnitor_index": idx,
                    },
                    send_email=send_email,
                    send_sms=False,
                    fields=signer_fields,
                    completed_redirect_url=_done_for(party_role),
                )
            )

        if include_defendant:
            # An automatic iMessage to the defendant remains blocked unless this
            # immutable packet snapshot carries separately recorded contact
            # verification and iMessage opt-in evidence from the active bond.
            defendant_delivery_authorization = authorized_defendant_delivery_snapshot(bond_data)
            def_info = defendant if isinstance(defendant, dict) else (
                bond_data.get("defendant") if isinstance(bond_data.get("defendant"), dict) else {}
            )
            def_name = (
                def_info.get("name")
                or raw_values.get("defendant_name")
                or bond_data.get("defendant_name")
                or ""
            )
            def_email = (
                def_info.get("email")
                or bond_data.get("defendant_email")
                or ""
            )
            def_phone = (
                def_info.get("phone")
                or bond_data.get("defendant_phone")
                or ""
            )
            submitters.append(
                self.build_submitter(
                    role=ROLE_DEFENDANT,
                    email=def_email,
                    name=def_name,
                    phone=def_phone,
                    external_id=f"{packet_id}:defendant",
                    values=payload_values,
                    metadata={
                        "packet_id": packet_id,
                        "party_role": "defendant",
                        "defendant_delivery_authorization": defendant_delivery_authorization,
                    },
                    send_email=send_email,
                    send_sms=False,
                    fields=signer_fields,
                    completed_redirect_url=_done_for(ROLE_DEFENDANT),
                )
            )

        if not submitters:
            raise ValueError("No submitters to create DocuSeal submission")

        if staff_test_case:
            from dashboard.services.staff_test_case import (
                force_test_submitter,
                resolve_signer_email,
            )

            signer_email = resolve_signer_email()
            submitters = [force_test_submitter(item, signer_email) for item in submitters]
            send_email = False

        portal = (os.getenv("PAPERWORK_PUBLIC_URL") or "").rstrip("/")
        redirect = completed_redirect_url or (
            paperwork_done_url_for(packet_id) if str(packet_id or "").strip()
            else (f"{portal}/done" if portal else None)
        )

        raw = await self.create_submission(
            template_id=template_id,
            submitters=submitters,
            send_email=send_email,
            order=order,
            completed_redirect_url=redirect,
            send_sms=False,
        )
        result = self.normalize_create_response(raw)
        result["packet_id"] = packet_id
        result["template_id"] = template_id
        result["created_at"] = datetime.now(timezone.utc).isoformat()
        result["esign_provider"] = "docuseal"
        result["warnings"] = collateral_warnings
        return result

    # ── Drive archive ───────────────────────────────────────────────────────

    def file_signed_pdf_to_drive(
        self,
        pdf_bytes: bytes,
        *,
        defendant_name: str,
        surety_id: str = "osi",
        packet_id: str = "",
        booking_number: str = "",
    ) -> Dict[str, Any]:
        """
        Upload signed packet to:
          Completed Bonds / {OSI|PALMETTO} / {Last, F_YYYYMMDD} /
        """
        from dashboard.services.google_drive_service import GoogleDriveService

        if not pdf_bytes:
            return {"ok": False, "error": "empty_pdf"}

        drive = GoogleDriveService()
        if not drive.is_configured:
            logger.warning("[docuseal] Google Drive not configured — skip archive")
            return {
                "ok": False,
                "error": "google_drive_not_configured",
                "error_code": "not_configured",
                "hint": (
                    "Set GOOGLE_APPLICATION_CREDENTIALS (preferred) or OAuth "
                    "refresh token with Drive scope. See scripts/verify_drive_auth.py"
                ),
            }

        root = (
            os.getenv("COMPLETED_BONDS_FOLDER_ID")
            or os.getenv("GOOGLE_DRIVE_OUTPUT_FOLDER_ID")
            or DEFAULT_COMPLETED_BONDS_FOLDER
        )
        from dashboard.services.surety_registry import normalize_surety, is_supported_surety

        surety = normalize_surety(surety_id)
        if not is_supported_surety(surety):
            # Never file a signed packet under the wrong carrier's folder.
            logger.warning("[docuseal] Drive archive skipped: unsupported surety %r", surety_id)
            return {
                "ok": False,
                "error": "unsupported_surety",
                "error_code": "unsupported_surety",
                "surety": surety,
            }
        surety_label = surety.upper()

        mmddyy = datetime.now().strftime("%m%d%y")
        safe_full = (defendant_name or "Unknown").replace("/", "-").strip() or "Unknown"

        # Extract defendant's last name (handles "Doe, John" or "John Doe")
        if "," in safe_full:
            last_name = safe_full.split(",")[0].strip()
        else:
            parts = safe_full.split()
            last_name = parts[-1].strip() if parts else "Unknown"

        last_name_clean = re.sub(r"[^\w\-]", "", last_name.replace(" ", "_")) or "Unknown"
        date_str = datetime.now().strftime("%Y%m%d")
        folder_name = f"{safe_full.replace(' ', '_')}_{date_str}"
        filename = f"{last_name_clean}_{mmddyy}_{surety_label}.pdf"

        # Prefer Completed Bonds / {Surety} / {Defendant_YYYYMMDD}/
        # Fall back to surety folder, then root, if nested create fails.
        upload_folder = None
        try:
            surety_folder = drive.get_or_create_folder(surety_label, root)
            if surety_folder:
                upload_folder = drive.get_or_create_folder(folder_name, surety_folder) or surety_folder
            else:
                logger.warning(
                    "[docuseal] surety folder failed — uploading under Completed Bonds root "
                    "(drive_error=%s)",
                    drive.last_error,
                )
                # If auth itself failed, do not pretend root upload will work
                if drive.last_error_code in (
                    "invalid_scope",
                    "invalid_grant",
                    "access_denied",
                    "not_configured",
                    "auth_failed",
                ):
                    payload = drive.error_payload()
                    return {
                        "ok": False,
                        "error": payload.get("error") or "drive_auth_failed",
                        "error_code": payload.get("error_code"),
                        "auth_mode": payload.get("auth_mode"),
                    }
                upload_folder = root
        except Exception as exc:
            logger.warning("[docuseal] Drive folder create error: %s — using root", exc)
            upload_folder = root

        if not upload_folder:
            payload = drive.error_payload()
            return {
                "ok": False,
                "error": payload.get("error") or "no_upload_folder",
                "error_code": payload.get("error_code") or "no_upload_folder",
            }

        try:
            link = drive.upload_pdf(pdf_bytes, filename, upload_folder)
        except Exception as exc:
            logger.error("[docuseal] Drive upload exception: %s", exc)
            return {"ok": False, "error": f"upload_exception:{exc}"[:200], "error_code": "upload_exception"}

        if not link:
            payload = drive.error_payload()
            return {
                "ok": False,
                "error": payload.get("error") or "upload_failed",
                "error_code": payload.get("error_code") or "upload_failed",
                "auth_mode": payload.get("auth_mode"),
            }
        return {
            "ok": True,
            "drive_url": link,
            "drive_folder_id": upload_folder,
            "filename": filename,
            "surety": surety_label,
            "auth_mode": drive.auth_mode,
        }


def resolve_template_id_for_surety(
    surety_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> Optional[str]:
    """
    DocuSeal template id for (surety, tenant).

    The published version comes from
    resolve_active_published_template(surety, tenant). Default tenant is
    shamrock. For shamrock, registry env vars still win:

      osi       — DOCUSEAL_TEMPLATE_ID_OSI, then DOCUSEAL_TEMPLATE_ID
      palmetto  — DOCUSEAL_TEMPLATE_ID_PALMETTO only (no OSI fallback)
      published — if no env id is set, the active published version's id
      inactive  — Lexington / Roche / Universal / Bankers → None until
                  staff publish a version (env alone does not activate them)

    Another tenant never receives Shamrock's env template ids. It gets the
    id stored on a platform version it is entitled to, or on its private
    version. Missing, unknown, unentitled, or inactive → None (fail closed).
    """
    from dashboard.services.surety_registry import template_id_for
    from dashboard.services.surety_template_store import (
        DEFAULT_TENANT_ID,
        SuretyTemplateError,
        normalize_tenant_id,
        resolve_active_published_template,
    )

    try:
        tenant = normalize_tenant_id(tenant_id) if tenant_id else DEFAULT_TENANT_ID
    except SuretyTemplateError:
        return None
    if tenant == DEFAULT_TENANT_ID:
        return template_id_for(surety_id)
    try:
        doc = resolve_active_published_template(surety_id or "", tenant)
    except SuretyTemplateError:
        return None
    if not doc:
        return None
    tid = str(doc.get("docuseal_template_id") or "").strip()
    return tid or None


BOND_AGENTS = {
    "P139768": {
        "agent_name": "Brendan O'Neal",
        "agent_email": "admin@shamrockbailbonds.biz",
        "agent_phone": "2393322245",
    },
    "G356764": {
        "agent_name": "Kayla Lukesic",
        "agent_email": "kaylalynn123992@gmail.com",
        "agent_phone": "2393322245",
    },
    "W214323": {
        "agent_name": "Jason Taylor",
        "agent_email": "crabman23999@me.com",
        "agent_phone": "2393322245",
    },
}


_HOUSE_AGENT_LICENSE = "P139768"
_AGENT_NAME_KEYS = ("writing_agent_name", "agent_name", "bondsman_name", "writing_agent")
_AGENT_LICENSE_KEYS = (
    "writing_agent_license",
    "agent_license",
    "bondsman_license",
    "license_number",
)


def _agent_text(data: Mapping[str, Any], keys: tuple) -> str:
    if not isinstance(data, Mapping):
        return ""
    for key in keys:
        value = data.get(key)
        if value is None or isinstance(value, (dict, list, tuple, set, bool)):
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _usable_agent_name(source: Mapping[str, Any]) -> str:
    """First name key that is a person, skipping filtered labels.

    Order is writing_agent_name, agent_name, bondsman_name, writing_agent.
    Shamrock Bail Bonds, Master Admin, staff, and dashboard are not agents.
    """
    if not isinstance(source, Mapping):
        return ""
    for key in _AGENT_NAME_KEYS:
        value = source.get(key)
        if value is None or isinstance(value, (dict, list, tuple, set, bool)):
            continue
        text = str(value).strip()
        if not text or _ignored_writing_label(text):
            continue
        return text
    return ""


def _is_template_sample_name(name: str) -> bool:
    """Baked-in blank text without an apostrophe. Never a writing agent."""
    raw = str(name or "")
    compact = re.sub(r"\s+", "", raw).casefold()
    if compact != "brendanoneal":
        return False
    return "'" not in raw and "\u2019" not in raw


def _ignored_writing_label(name: str) -> bool:
    raw = str(name or "").strip()
    if not raw:
        return False
    if _is_template_sample_name(raw):
        return True
    from dashboard.bond_pdf_service import writing_agent_name

    return writing_agent_name({"agent_name": raw}) == ""


def _registry_pair_for_license(license_no: str) -> Optional[tuple]:
    key = str(license_no or "").strip().upper()
    entry = BOND_AGENTS.get(key)
    if not entry:
        return None
    return str(entry.get("agent_name") or "").strip(), key


def _registry_pair_for_name(name: str) -> Optional[tuple]:
    raw = str(name or "").strip()
    if not raw or _ignored_writing_label(raw):
        return None
    for license_no, entry in BOND_AGENTS.items():
        if str(entry.get("agent_name") or "").strip().lower() == raw.lower():
            return str(entry.get("agent_name") or "").strip(), license_no
    return None


def house_default_agent(tenant=None) -> tuple:
    """House writing agent as one name + license pair.

    ``tenant`` is a hook for a later per-tenant pair. The default is the
    ``BOND_AGENTS`` house row. ``BOND_AGENT_NAME`` and ``BOND_AGENT_LICENSE``
    override that row only when both are non-empty. A half-set env is ignored.
    The template sample name is never returned.
    """
    _ = tenant
    env_name = (os.getenv("BOND_AGENT_NAME") or "").strip()
    env_license = (os.getenv("BOND_AGENT_LICENSE") or "").strip()
    if env_name and env_license and not _is_template_sample_name(env_name):
        return env_name, env_license
    entry = BOND_AGENTS[_HOUSE_AGENT_LICENSE]
    return str(entry["agent_name"]).strip(), _HOUSE_AGENT_LICENSE


def _pair_from_agent_source(source: Any) -> Optional[tuple]:
    """One source's writing agent, or None when this source has no agent fact.

    A registry name returns that entry's own license. A registered license
    with no usable name returns that holder's full ``BOND_AGENTS`` pair.
    A name that misses the registry is kept only when a non-registry license
    is present. A usable name with no license at all returns None so
    resolution continues to the signed-in sub-agent, then the house pair.
    An unregistered license with no usable name returns None for the same
    reason. Filtered labels are skipped so the next name key can match.
    """
    if not isinstance(source, Mapping):
        return None
    clean_name = _usable_agent_name(source)
    raw_license = _agent_text(source, _AGENT_LICENSE_KEYS)
    if not clean_name and not raw_license:
        return None
    by_name = _registry_pair_for_name(clean_name)
    if by_name:
        return by_name
    by_license = _registry_pair_for_license(raw_license)
    if by_license:
        return by_license
    if clean_name and raw_license:
        return clean_name, raw_license
    return None


def resolve_writing_agent(
    *sources: Any,
    session: Optional[Mapping[str, Any]] = None,
    tenant=None,
) -> tuple:
    """Name and license from the same agent entry.

    1. Explicit writing agent on body, case context, or intake when it is a
       ``BOND_AGENTS`` pair (license or exact case-insensitive name). Filtered
       labels are skipped and the next name key is used. A registered license
       alone returns that holder's name and license. A non-registry name is
       kept only with a license that is not in ``BOND_AGENTS``. A usable
       name with no license, and an unregistered license with no usable
       name, are dropped so the session or the house pair can fill the agent.
    2. Signed-in sub-agent, matched to ``BOND_AGENTS`` by license or name.
    3. Staff login with no agent on the session, and machine paths, use
       ``house_default_agent``.
    """
    for source in sources:
        pair = _pair_from_agent_source(source)
        if pair is not None:
            return pair
    if isinstance(session, Mapping) and str(session.get("role") or "") != "recovery":
        pair = _pair_from_agent_source(
            {
                "agent_name": session.get("agent_name") or "",
                "license_number": session.get("license_number") or session.get("agent_license") or "",
            },
        )
        if pair is not None and pair[0]:
            return pair
    return house_default_agent(tenant)


def apply_writing_agent(target: Dict[str, Any], name: str, license_no: str) -> Dict[str, Any]:
    """Write one resolved pair onto every agent key the packet readers check."""
    target["writing_agent_name"] = name
    target["agent_name"] = name
    target["bondsman_name"] = name
    target["writing_agent"] = name
    target["writing_agent_license"] = license_no
    target["agent_license"] = license_no
    target["bondsman_license"] = license_no
    target["license_number"] = license_no
    return target


def _registry_contact(name: str, license_no: str) -> tuple:
    """Email and phone for this pair. Never another agent's contact."""
    entry = BOND_AGENTS.get(str(license_no or "").strip().upper()) or {}
    same = str(entry.get("agent_name") or "").strip().lower() == str(name or "").strip().lower()
    if same and entry:
        email = entry.get("agent_email") or os.getenv("BOND_AGENT_EMAIL", "admin@shamrockbailbonds.biz")
        phone = entry.get("agent_phone") or os.getenv("BOND_AGENT_PHONE", "2393322245")
        return email, phone
    return (
        os.getenv("BOND_AGENT_EMAIL", "admin@shamrockbailbonds.biz"),
        os.getenv("BOND_AGENT_PHONE", "2393322245"),
    )


def build_bond_data_from_dashboard(
    *,
    ctx: Optional[Dict[str, Any]] = None,
    intake_doc: Optional[Dict[str, Any]] = None,
    field_overrides: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
    surety_id: str = "osi",
    session: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Merge packet-builder context + UI overrides into the shape expected by
    prefill_values_from_bond / create_submission_for_packet.

    This is the single alignment point between the dashboard and DocuSeal.
    """
    ctx = ctx or {}
    intake_doc = intake_doc or {}
    overrides = field_overrides if isinstance(field_overrides, dict) else {}
    body = body if isinstance(body, dict) else {}
    def_ = ctx.get("defendant") if isinstance(ctx.get("defendant"), dict) else {}
    ind = ctx.get("indemnitor") if isinstance(ctx.get("indemnitor"), dict) else {}
    # Intake parties keep wizard camelCase (street, dlState, employerAddress).
    # Packet context uses the snake_case copy. Read both so a blank packet
    # field does not drop what the website application already stored.
    def_src = intake_doc.get("defendant") if isinstance(intake_doc.get("defendant"), dict) else {}
    ind_src = intake_doc.get("indemnitor") if isinstance(intake_doc.get("indemnitor"), dict) else {}

    # Structured charges. Precedence (first non-empty list):
    #   1. request body charge_details, else body charge_list
    #   2. case context charge_details, else charge_list
    #      (context is arrest.charge_details, then arrest.extra.charge_details,
    #      then BondCase charge_details / charge_list — see
    #      charge_details_from_sources)
    #   3. intake charge_details, else charge_list
    # The plain charges string is context, then intake, then the body.
    # See dashboard/services/charge_verbatim.py.
    charge_details = (
        body.get("charge_details")
        or body.get("charge_list")
        or ctx.get("charge_details")
        or ctx.get("charge_list")
        or intake_doc.get("charge_details")
        or intake_doc.get("charge_list")
    )
    charges = ctx.get("charges") or intake_doc.get("charges") or body.get("charges")

    # Legal financial fields come only from the resolved BondCase context.
    # Request-body values must never alter a packet's binding or obligation.
    bond_amount = ctx.get("bond_amount") or intake_doc.get("bond_amount") or 0
    premium_amount = (
        body.get("premium_amount")
        or ctx.get("premium_amount")
        or intake_doc.get("premium_amount")
    )

    # POA identity is a surety-controlled case binding, never a UI override.
    # poa_numbers is the bonded case's full list when resolve_case_context
    # copied it. The singular poa_number is only the fallback.
    poa = ctx.get("poa_number") or ""
    listed = ctx.get("poa_numbers")
    if listed is None:
        listed = ctx.get("POA_Numbers")
    poa_numbers = listed if isinstance(listed, list) and any(str(item).strip() for item in listed) else poa

    bondsman_name, bondsman_license = resolve_writing_agent(
        body, ctx, intake_doc, session=session,
    )
    bondsman_email, bondsman_phone = _registry_contact(bondsman_name, bondsman_license)

    bond_data: Dict[str, Any] = {
        **intake_doc,
        "bondsman_name": bondsman_name,
        "bondsman_license": bondsman_license,
        "agent_name": bondsman_name,
        "agent_license": bondsman_license,
        "writing_agent_name": bondsman_name,
        "writing_agent_license": bondsman_license,
        "writing_agent": bondsman_name,
        "license_number": bondsman_license,
        "bondsman_email": bondsman_email,
        "bondsman_phone": bondsman_phone,
        "surety_id": (surety_id or ctx.get("surety_id") or "").lower(),
        "bond_case_id": ctx.get("bond_case_id") or "",
        "match_id": ctx.get("match_id") or "",
        "match_status": ctx.get("match_status") or "",
        "defendant_id": ctx.get("defendant_id") or "",
        "indemnitor_id": ctx.get("indemnitor_id") or "",
        "defendant": def_ or intake_doc.get("defendant") or {},
        "indemnitor": ind or intake_doc.get("indemnitor") or {},
        "defendant_name": def_.get("name")
            or intake_doc.get("defendant_name")
            or ctx.get("defendant_name")
            or "",
        "defendant_dob": def_.get("dob") or "",
        "defendant_phone": def_.get("phone") or "",
        "defendant_email": def_.get("email") or "",
        "defendant_address": overrides.get("defendant_address") or def_.get("address") or def_.get("street") or def_src.get("address") or def_src.get("street") or "",
        "defendant_city": def_.get("city") or def_src.get("city") or "",
        "defendant_state": def_.get("state") or def_src.get("state") or "FL",
        "defendant_zip": def_.get("zip") or def_src.get("zip") or "",
        "defendant_dl": def_.get("dl") or def_src.get("dl") or "",
        "defendant_dl_state": def_.get("dl_state") or def_.get("dlState") or def_src.get("dlState") or def_src.get("dl_state") or "FL",
        "defendant_ssn": def_.get("ssn") or def_src.get("ssn") or "",
        "defendant_employer": def_.get("employer") or def_src.get("employer") or "",
        "defendant_employer_phone": def_.get("employer_phone") or def_.get("employerPhone") or def_src.get("employerPhone") or "",
        "defendant_employer_address": def_.get("employer_address") or def_.get("employerAddress") or def_src.get("employerAddress") or "",
        "defendant_height": def_.get("height") or def_src.get("height") or "",
        "defendant_weight": def_.get("weight") or def_src.get("weight") or "",
        "defendant_hair": def_.get("hair") or def_.get("hair_color") or def_src.get("hair") or "",
        "defendant_eyes": def_.get("eyes") or def_.get("eye_color") or def_src.get("eyes") or "",
        "defendant_race": def_.get("race") or def_src.get("race") or "",
        "defendant_sex": def_.get("sex") or def_.get("gender") or def_src.get("sex") or "",
        "defendant_alias": def_.get("alias") or def_src.get("alias") or "",
        "indemnitor_name": ind.get("name")
            or intake_doc.get("indemnitor_name")
            or "",
        "indemnitor_phone": ind.get("phone") or "",
        "indemnitor_email": ind.get("email") or "",
        "indemnitor_address": overrides.get("indemnitor_address") or ind.get("address") or "",
        "indemnitor_dob": overrides.get("indemnitor_dob") or ind.get("dob") or "",
        "indemnitor_dl": ind.get("dl") or "",
        "indemnitor_ssn": ind.get("ssn") or "",
        "indemnitor_city": ind.get("city") or "",
        "indemnitor_state": ind.get("state") or "FL",
        "indemnitor_zip": ind.get("zip") or "",
        "indemnitor_employer": ind.get("employer") or ind_src.get("employer") or "",
        "indemnitor_employer_phone": ind.get("employer_phone") or ind.get("employerPhone") or ind_src.get("employerPhone") or "",
        "indemnitor_employer_address": ind.get("employer_address") or ind.get("employerAddress") or ind_src.get("employerAddress") or "",
        "indemnitor_vehicle_year": ind.get("vehicle_year") or "",
        "indemnitor_vehicle_make": ind.get("vehicle_make") or "",
        "indemnitor_vehicle_model": ind.get("vehicle_model") or "",
        "indemnitor_vehicle_color": ind.get("vehicle_color") or "",
        "reference_1_name": ind.get("ref1Name") or ind.get("reference_1_name") or "",
        "reference_1_phone": ind.get("ref1Phone") or ind.get("reference_1_phone") or "",
        "reference_1_address": ind.get("ref1Address") or ind.get("reference_1_address") or "",
        "reference_1_relation": ind.get("ref1Relation") or ind.get("reference_1_relation") or "",
        "reference_2_name": ind.get("ref2Name") or ind.get("reference_2_name") or "",
        "reference_2_phone": ind.get("ref2Phone") or ind.get("reference_2_phone") or "",
        "reference_2_address": ind.get("ref2Address") or ind.get("reference_2_address") or "",
        "reference_2_relation": ind.get("ref2Relation") or ind.get("reference_2_relation") or "",
        "relationship": ind.get("relationship") or "",
        "county": ctx.get("county") or intake_doc.get("defendant_county") or intake_doc.get("county") or "",
        "case_number": ctx.get("case_number") or intake_doc.get("case_number") or "",
        "booking_number": ctx.get("booking_number") or intake_doc.get("defendant_booking_number") or "",
        "poa_number": poa,
        "poa_numbers": poa_numbers,
        "bond_amount": bond_amount,
        "premium_amount": premium_amount,
        # Collateral receipt method is the vault record on the packet context.
        # Premium down_payment_method and the finalize body do not tick a box.
        "collateral_payment_method": _text(ctx.get("collateral_payment_method")),
        "collateral_other_description": _text(ctx.get("collateral_other_description")),
        "court_date": ctx.get("court_date") or body.get("court_date") or "TBN",
        "court_time": ctx.get("court_time") or body.get("court_time") or "",
        "court_type": ctx.get("court_type") or body.get("court_type") or "",
        "charges": charges,
        "charge_details": charge_details,
        # Payment plan (optional UI / body). The case context uses the same names.
        "down_payment_amount": body.get("down_payment_amount") or body.get("down_payment") or ctx.get("down_payment_amount") or ctx.get("down_payment"),
        "balance_financed_amount": body.get("balance_financed_amount") or body.get("balance_financed") or ctx.get("balance_financed_amount") or ctx.get("balance_financed"),
        "number_of_payments": body.get("number_of_payments") or body.get("num_payments") or ctx.get("number_of_payments") or ctx.get("num_payments"),
        "payment_amount": body.get("payment_amount") or ctx.get("payment_amount"),
        "first_payment_due_date": body.get("first_payment_due_date") or body.get("first_due_date") or ctx.get("first_payment_due_date") or ctx.get("first_due_date"),
        "final_payment_due_date": body.get("final_payment_due_date") or body.get("final_due_date") or ctx.get("final_payment_due_date") or ctx.get("final_due_date"),
        "payment_due_date_1": body.get("payment_due_date_1") or ctx.get("payment_due_date_1"),
        "payment_amount_1": body.get("payment_amount_1") or ctx.get("payment_amount_1"),
        "payment_due_date_2": body.get("payment_due_date_2") or ctx.get("payment_due_date_2"),
        "payment_amount_2": body.get("payment_amount_2") or ctx.get("payment_amount_2"),
        "payment_due_date_3": body.get("payment_due_date_3") or ctx.get("payment_due_date_3"),
        "payment_amount_3": body.get("payment_amount_3") or ctx.get("payment_amount_3"),
        "payment_due_date_4": body.get("payment_due_date_4") or ctx.get("payment_due_date_4"),
        "payment_amount_4": body.get("payment_amount_4") or ctx.get("payment_amount_4"),
    }
    # The packet-context flag from apply_self_indemnitor. Not inferred.
    from dashboard.services.identity_verification_service import explicit_self_indemnitor

    if explicit_self_indemnitor(ctx) or explicit_self_indemnitor(intake_doc):
        bond_data["self_indemnitor"] = True

    # Multi-indemnitor list for Co-Indemnitor role
    inds = ctx.get("indemnitors") or intake_doc.get("indemnitors")
    if isinstance(inds, list) and inds:
        bond_data["indemnitors"] = inds
    else:
        bond_data["indemnitors"] = [
            {
                "name": bond_data.get("indemnitor_name"),
                "email": bond_data.get("indemnitor_email"),
                "phone": bond_data.get("indemnitor_phone"),
            }
        ]

    # Vault rows are not a second payment method. Only a list already on the
    # bond context is kept. Intake cannot add rows that retick the receipt.
    if isinstance(ctx.get("collateral_items"), list):
        bond_data["collateral_items"] = ctx["collateral_items"]
    else:
        bond_data.pop("collateral_items", None)

    return bond_data


def readiness_report(bond_data: Optional[Dict[str, Any]] = None, surety_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Dashboard-facing readiness check: env + template + sample prefill key count.
    """
    svc = get_docuseal_service()
    tid = resolve_template_id_for_surety(surety_id)
    values = DocuSealService.prefill_values_from_bond(bond_data or {})
    required_for_sign = ["defendant_name", "indemnitor_name", "county"]
    missing = [k for k in required_for_sign if not values.get(k)]
    return {
        "configured": svc.is_configured,
        "public_url": svc.public_url,
        "base_url": svc.base_url,
        "surety_id": surety_id,
        "template_id": tid,
        "template_ready": bool(tid),
        "prefill_key_count": len(values),
        "prefill_keys": sorted(values.keys()),
        "sample_values": {k: values[k] for k in sorted(values.keys())[:40]},
        "missing_core_fields": missing,
        "ready_to_send": bool(svc.is_configured and tid and not missing),
        "hints": [
            h
            for h in [
                None if svc.is_configured else "Set DOCUSEAL_API_KEY (+ DOCUSEAL_URL)",
                None if tid else (
                    "Set DOCUSEAL_TEMPLATE_ID_PALMETTO for Palmetto"
                    if surety_id == "palmetto"
                    else "Set DOCUSEAL_TEMPLATE_ID_OSI or DOCUSEAL_TEMPLATE_ID"
                ),
                None if not missing else f"Missing prefill: {', '.join(missing)}",
            ]
            if h
        ],
    }


_DOCUSEAL_SINGLETON: Optional[DocuSealService] = None


def get_docuseal_service() -> DocuSealService:
    """
    Process-wide DocuSeal client so httpx connection pooling is shared.
    Tests may construct DocuSealService(...) directly to avoid the singleton.
    """
    global _DOCUSEAL_SINGLETON
    if _DOCUSEAL_SINGLETON is None:
        _DOCUSEAL_SINGLETON = DocuSealService()
    return _DOCUSEAL_SINGLETON


async def close_docuseal_service() -> None:
    """Release the shared AsyncClient (call on app shutdown)."""
    global _DOCUSEAL_SINGLETON
    if _DOCUSEAL_SINGLETON is not None:
        try:
            await _DOCUSEAL_SINGLETON.aclose()
        except Exception:
            pass
        _DOCUSEAL_SINGLETON = None
