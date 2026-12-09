"""PhoneInfoga v2.11.0 as a separate process.

PhoneInfoga is GPL-3. This module does not copy its source. It executes the
pinned binary and parses text output. The scan does not call or text the number.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from typing import Any, Dict, List, Optional

PHONEINFOGA_VERSION = "2.11.0"
PHONEINFOGA_TIMEOUT = max(5, int(os.getenv("OSINT_PHONEINFOGA_TIMEOUT", "40")))

_SECTION = re.compile(r"^Results for ([A-Za-z0-9_-]+)\s*$", re.I)
_KV = re.compile(r"^([A-Za-z][A-Za-z0-9 /_-]{0,40}):\s*(.*)$")
_URL = re.compile(r"^URL:\s*(\S+)", re.I)


def resolve_phoneinfoga() -> Optional[str]:
    candidates = [
        (os.getenv("PHONEINFOGA_PATH") or "").strip(),
        shutil.which("phoneinfoga") or "",
        "/usr/local/bin/phoneinfoga",
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def parse_phoneinfoga_scan(text: str) -> Dict[str, Any]:
    """Parse `phoneinfoga scan` text. Does not keep the raw number beyond E.164 fields."""
    scanners: Dict[str, Dict[str, Any]] = {}
    current = None
    group = "general"
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        section = _SECTION.match(line)
        if section:
            current = section.group(1).lower()
            scanners.setdefault(current, {"fields": {}, "groups": {}})
            group = "general"
            continue
        if current is None:
            continue
        url_match = _URL.match(line)
        if url_match:
            bucket = scanners[current]["groups"].setdefault(group, [])
            if url_match.group(1) not in bucket:
                bucket.append(url_match.group(1))
            continue
        if line.endswith(":") and not line.lower().startswith("url"):
            group = line[:-1].strip() or group
            continue
        kv = _KV.match(line)
        if kv and not line.lower().startswith("url:"):
            key = kv.group(1).strip().lower().replace(" ", "_")
            scanners[current]["fields"][key] = kv.group(2).strip()
            continue
        if line.endswith(":") and not line.lower().startswith("url"):
            group = line[:-1].strip()

    local_fields = (scanners.get("local") or {}).get("fields") or {}
    numverify = (scanners.get("numverify") or {}).get("fields") or {}
    ovh = (scanners.get("ovh") or {}).get("fields") or {}
    google_groups = (scanners.get("googlesearch") or {}).get("groups") or {}

    footprint: List[Dict[str, str]] = []
    reputation: List[Dict[str, str]] = []
    for name, urls in google_groups.items():
        target = reputation if "reput" in name.lower() else footprint
        for url in urls:
            target.append({"category": name, "url": url, "scanner": "googlesearch"})

    status = "ok" if scanners else "empty"
    return {
        "status": status,
        "tool": "phoneinfoga",
        "version": PHONEINFOGA_VERSION,
        "scanners": sorted(scanners.keys()),
        "local": {
            "e164": local_fields.get("e164"),
            "international": local_fields.get("international"),
            "raw_local": local_fields.get("raw_local"),
            "local": local_fields.get("local"),
            "country": local_fields.get("country"),
            "carrier": local_fields.get("carrier"),
            "line_type": local_fields.get("line_type"),
        },
        "numverify": {
            "valid": _parse_bool(numverify.get("valid")),
            "carrier": numverify.get("carrier"),
            "line_type": numverify.get("line_type"),
            "country": numverify.get("country") or numverify.get("location"),
        } if numverify else None,
        "ovh": ovh or None,
        "footprint": footprint,
        "reputation": reputation,
        "error": None,
    }


def _parse_bool(value: Optional[str]) -> Optional[bool]:
    if value is None:
        return None
    low = value.strip().lower()
    if low in {"true", "yes", "valid"}:
        return True
    if low in {"false", "no", "invalid"}:
        return False
    return None


def _norm_token(value: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _agrees(left: Optional[str], right: Optional[str]) -> bool:
    a = _norm_token(left)
    b = _norm_token(right)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def merge_phoneinfoga_result(
    meta: Dict[str, Any],
    checks: Dict[str, Any],
    accounts: List[Dict[str, Any]],
    parsed: Dict[str, Any],
) -> None:
    """Fold a PhoneInfoga parse into the existing phone-intel payload.

    A conflicting carrier or line type is kept beside the native value and
    does not replace it.
    """
    local = parsed.get("local") if isinstance(parsed.get("local"), dict) else {}
    numverify = parsed.get("numverify") if isinstance(parsed.get("numverify"), dict) else {}
    remote_carrier = local.get("carrier") or numverify.get("carrier")
    remote_line = local.get("line_type") or numverify.get("line_type")
    native_carrier = meta.get("carrier")
    native_line = meta.get("line_type")

    if parsed.get("status") != "ok":
        agreement = "unavailable"
    elif remote_carrier and native_carrier:
        agreement = "match" if _agrees(native_carrier, remote_carrier) else "conflict"
    elif remote_carrier and not native_carrier:
        agreement = "phoneinfoga_only"
        meta["carrier"] = remote_carrier
        meta["carrier_provider"] = "phoneinfoga"
    elif native_carrier:
        agreement = "native_only"
    else:
        agreement = "unavailable"

    line_agreement = None
    if remote_line and native_line:
        line_agreement = "match" if _agrees(str(native_line), str(remote_line)) else "conflict"
    elif remote_line and not native_line:
        line_agreement = "phoneinfoga_only"
        meta["line_type"] = str(remote_line).lower().replace(" ", "_")
    elif native_line:
        line_agreement = "native_only"

    if numverify.get("valid") is False and meta.get("valid") is True:
        meta["phoneinfoga_valid_conflict"] = True

    footprint = list(parsed.get("footprint") or [])
    reputation = list(parsed.get("reputation") or [])
    checks["phoneinfoga"] = {
        "status": parsed.get("status") or "empty",
        "error": parsed.get("error"),
        "version": parsed.get("version") or PHONEINFOGA_VERSION,
        "scanners": parsed.get("scanners") or [],
        "local": {k: v for k, v in local.items() if v},
        "numverify_present": bool(numverify),
        "ovh_present": bool(parsed.get("ovh")),
        "carrier": remote_carrier,
        "line_type": remote_line,
        "country": local.get("country"),
        "agreement": agreement,
        "line_agreement": line_agreement,
        "footprint_count": len(footprint),
        "reputation_count": len(reputation),
        "passive": True,
    }

    for item in (footprint + reputation)[:30]:
        url = str(item.get("url") or "")
        if not url.startswith("https://"):
            continue
        accounts.append({
            "platform": f"PhoneInfoga {item.get('category') or 'footprint'}",
            "url": url,
            "username": None,
            "profile_data": {
                "scanner": "phoneinfoga",
                "category": item.get("category"),
                "passive_footprint": True,
            },
            "source": "phoneinfoga",
            "confidence": "likely",
            "category": "other",
            "relevance": "unreviewed",
        })


async def run_phoneinfoga_scan(e164: str) -> Dict[str, Any]:
    if os.getenv("OSINT_PHONEINFOGA_DISABLE", "").lower() in {"1", "true", "yes"}:
        return {"status": "skipped", "error": "phoneinfoga disabled", "local": {}, "footprint": [], "reputation": [], "scanners": []}
    binary = resolve_phoneinfoga()
    if not binary:
        return {
            "status": "unavailable",
            "error": "phoneinfoga binary not installed",
            "version": PHONEINFOGA_VERSION,
            "local": {},
            "footprint": [],
            "reputation": [],
            "scanners": [],
        }
    number = (e164 or "").strip()
    if not number.startswith("+") or not number[1:].isdigit():
        return {"status": "error", "error": "phoneinfoga requires E.164", "local": {}, "footprint": [], "reputation": [], "scanners": []}

    proc = await asyncio.create_subprocess_exec(
        binary,
        "scan",
        "-n",
        number,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=PHONEINFOGA_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return {
            "status": "error",
            "error": f"phoneinfoga timed out after {PHONEINFOGA_TIMEOUT}s",
            "local": {},
            "footprint": [],
            "reputation": [],
            "scanners": [],
        }
    parsed = parse_phoneinfoga_scan(stdout.decode("utf-8", "replace"))
    if proc.returncode not in (0, None) and parsed.get("status") != "ok":
        parsed["status"] = "error"
        parsed["error"] = "phoneinfoga exited non-zero"
        parsed["local"] = {}
        parsed["footprint"] = []
        parsed["reputation"] = []
    return parsed


async def attach_phoneinfoga(
    meta: Dict[str, Any],
    checks: Dict[str, Any],
    accounts: List[Dict[str, Any]],
    *,
    phone: str,
) -> None:
    parsed = await run_phoneinfoga_scan(phone)
    merge_phoneinfoga_result(meta, checks, accounts, parsed)
