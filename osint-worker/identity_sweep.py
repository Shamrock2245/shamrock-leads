"""Username and email sweep normalization for the OSINT worker.

This module is Shamrock code. It does not import Maigret, Holehe, or PhoneInfoga.
Holehe (GPL-3) is invoked only as a separate console-script process by runners.py.
WhatsMyName is the CC BY-SA 4.0 dataset; this file implements our own checker.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

WMN_COMMIT = "abcb19d6809f0e963e353819c571133b45b6a106"
WMN_MAX_SITES_QUICK = max(1, int(os.getenv("OSINT_WMN_MAX_SITES", "40")))
WMN_MAX_SITES_DEEP = max(WMN_MAX_SITES_QUICK, int(os.getenv("OSINT_WMN_MAX_SITES_DEEP", "120")))
WMN_CONCURRENCY = max(1, int(os.getenv("OSINT_WMN_CONCURRENCY", "6")))
WMN_SITE_TIMEOUT = max(2, int(os.getenv("OSINT_WMN_SITE_TIMEOUT", "8")))
WMN_OVERALL_TIMEOUT = max(5, int(os.getenv("OSINT_WMN_TIMEOUT", "75")))
WMN_BODY_LIMIT = 65536

SOURCE_CONFIDENCE = {
    "whatsmyname": 70,
    "maigret": 68,
    "sherlock": 66,
    "blackbird": 64,
    "tookie": 60,
    "holehe": 74,
    "ignorant": 80,
    "phoneinfoga": 55,
}

FetchResult = Tuple[int, str]
Fetcher = Callable[[str, str, Dict[str, str], Optional[str], float], Awaitable[FetchResult]]

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_HOLEHE_LINE = re.compile(
    r"^\[(?P<mark>[+\-x!])\]\s+(?P<domain>\S+)(?:\s*/\s*(?P<extra>.*))?$",
    re.I,
)
_COORD_PAIR = re.compile(
    r"(?P<lat>-?\d{1,2}\.\d{3,})\s*,\s*(?P<lon>-?\d{1,3}\.\d{3,})"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_observed_at(value: Any) -> Optional[str]:
    """Turn ExifTool ``2026:12:07 14:22:10`` into ``2026-12-07T14:22:10``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) >= 10 and text[4] == ":" and text[7] == ":":
        text = f"{text[:4]}-{text[5:7]}-{text[8:]}"
        if len(text) > 10 and text[10] == " ":
            text = text[:10] + "T" + text[11:]
    return text


def wmn_data_path() -> Optional[str]:
    candidates = [
        (os.getenv("WMN_DATA_PATH") or "").strip(),
        "/opt/wmn/wmn-data.json",
        "/opt/blackbird/data/wmn-data.json",
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.path.getsize(path) > 100:
            return path
    return None


def _host_is_public(host: str) -> bool:
    name = (host or "").strip().lower().rstrip(".")
    if not name or name in {"localhost", "localhost.localdomain"} or name.endswith(".local"):
        return False
    if name.endswith(".internal") or name.endswith(".arpa"):
        return False
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return True
    return bool(ip.is_global)


def _host_of(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host


def classify_wmn_http(site: Dict[str, Any], status_code: int, body: str) -> Dict[str, Any]:
    """Decide one WhatsMyName site from status code plus body markers.

    Status code alone is never a hit. Both the exist marker and the missing
    marker in one body is a false positive, not a profile.
    """
    name = str(site.get("name") or "site")
    e_code = int(site.get("e_code") or 0)
    m_code = int(site.get("m_code") or 0)
    e_string = str(site.get("e_string") or "")
    m_string = str(site.get("m_string") or "")
    text = body or ""
    e_hit = bool(e_string) and e_string in text and status_code == e_code
    m_hit = status_code == m_code and (not m_string or m_string in text)

    row = {
        "site": name,
        "status": "uncertain",
        "confidence": 0,
        "false_positive": False,
        "false_positive_reason": None,
        "http_status": status_code,
        "evidence": None,
        "source": "whatsmyname",
    }
    if status_code in (429, 503):
        row["status"] = "rate_limited"
        row["evidence"] = f"HTTP {status_code}"
        return row
    if status_code in (401, 403, 407):
        row["status"] = "error"
        row["evidence"] = f"HTTP {status_code}"
        return row
    if e_hit and m_string and m_string in text:
        row["status"] = "uncertain"
        row["false_positive"] = True
        row["false_positive_reason"] = "exist and missing markers both present"
        row["confidence"] = 30
        row["evidence"] = "conflicting body markers"
        return row
    if e_hit and not (m_string and m_string in text):
        row["status"] = "found"
        row["confidence"] = SOURCE_CONFIDENCE["whatsmyname"]
        row["evidence"] = "exist marker matched"
        return row
    if m_hit:
        row["status"] = "not_found"
        row["evidence"] = "missing marker matched"
        return row
    if status_code == e_code and not e_string:
        row["status"] = "uncertain"
        row["false_positive"] = True
        row["false_positive_reason"] = "status code matched with no exist marker"
        row["confidence"] = 35
        row["evidence"] = "code-only match"
        return row
    row["status"] = "uncertain"
    row["evidence"] = "response matched neither marker"
    row["confidence"] = 20
    return row


def _prepare_username(username: str, strip_chars: str) -> str:
    cleaned = username.strip()
    for ch in strip_chars or "":
        cleaned = cleaned.replace(ch, "")
    return cleaned


def _iter_wmn_sites(payload: Dict[str, Any], *, deep: bool, allow_nsfw: bool) -> List[Dict[str, Any]]:
    sites = payload.get("sites") if isinstance(payload, dict) else None
    if not isinstance(sites, list):
        return []
    chosen: List[Dict[str, Any]] = []
    cap = WMN_MAX_SITES_DEEP if deep else WMN_MAX_SITES_QUICK
    for site in sites:
        if not isinstance(site, dict):
            continue
        if site.get("valid") is False:
            continue
        cat = str(site.get("cat") or "")
        if not allow_nsfw and "nsfw" in cat.lower():
            continue
        if not deep and site.get("post_body"):
            continue
        uri = str(site.get("uri_check") or "")
        if "{account}" not in uri:
            continue
        host = _host_of(uri.replace("{account}", "user"))
        if not _host_is_public(host):
            continue
        chosen.append(site)
        if len(chosen) >= cap:
            break
    return chosen


async def sweep_whatsmyname_sites(
    username: str,
    sites: Sequence[Dict[str, Any]],
    fetch: Fetcher,
    *,
    concurrency: int = WMN_CONCURRENCY,
    per_site_timeout: float = WMN_SITE_TIMEOUT,
    overall_timeout: float = WMN_OVERALL_TIMEOUT,
) -> List[Dict[str, Any]]:
    """Check a username against dataset rows. `fetch` is injected so tests stay offline."""
    handle = (username or "").strip()
    if not handle or len(handle) > 64 or any(c in handle for c in " \t\r\n/\\"):
        return [{
            "site": "whatsmyname",
            "status": "error",
            "confidence": 0,
            "false_positive": False,
            "false_positive_reason": None,
            "source": "whatsmyname",
            "identifier": "",
            "identifier_kind": "username",
            "evidence": "invalid username",
            "url": "",
            "host": "",
            "category": "other",
            "http_status": None,
            "checked_at": _now_iso(),
        }]

    sem = asyncio.Semaphore(max(1, concurrency))
    rows: List[Dict[str, Any]] = []

    async def _one(site: Dict[str, Any]) -> None:
        prepared = _prepare_username(handle, str(site.get("strip_bad_char") or ""))
        uri = str(site.get("uri_check") or "").replace("{account}", prepared)
        pretty = str(site.get("uri_pretty") or uri).replace("{account}", prepared)
        host = _host_of(uri)
        base = {
            "site": str(site.get("name") or host or "site"),
            "url": pretty if pretty.startswith("http") else uri,
            "host": host,
            "identifier": prepared,
            "identifier_kind": "username",
            "source": "whatsmyname",
            "category": str(site.get("cat") or "other"),
            "checked_at": _now_iso(),
        }
        if not prepared or not _host_is_public(host):
            rows.append({
                **base,
                "status": "skipped",
                "confidence": 0,
                "false_positive": False,
                "false_positive_reason": None,
                "http_status": None,
                "evidence": "blocked or empty target",
            })
            return
        method = "POST" if site.get("post_body") else "GET"
        body = None
        headers = site.get("headers") if isinstance(site.get("headers"), dict) else {}
        safe_headers = {str(k): str(v)[:200] for k, v in headers.items() if str(k).lower() != "cookie"}
        if site.get("post_body"):
            body = str(site.get("post_body")).replace("{account}", prepared)[:8000]
        async with sem:
            try:
                status_code, text = await fetch(method, uri, safe_headers, body, float(per_site_timeout))
            except asyncio.TimeoutError:
                rows.append({
                    **base,
                    "status": "error",
                    "confidence": 0,
                    "false_positive": False,
                    "false_positive_reason": None,
                    "http_status": None,
                    "evidence": "site timeout",
                })
                return
            except Exception:
                rows.append({
                    **base,
                    "status": "error",
                    "confidence": 0,
                    "false_positive": False,
                    "false_positive_reason": None,
                    "http_status": None,
                    "evidence": "request failed",
                })
                return
        judged = classify_wmn_http(site, int(status_code), (text or "")[:WMN_BODY_LIMIT])
        rows.append({**base, **judged})

    async def _run() -> None:
        await asyncio.gather(*[_one(site) for site in sites])

    try:
        await asyncio.wait_for(_run(), timeout=float(overall_timeout))
    except asyncio.TimeoutError:
        rows.append({
            "site": "whatsmyname",
            "url": "",
            "host": "",
            "identifier": handle,
            "identifier_kind": "username",
            "source": "whatsmyname",
            "category": "other",
            "status": "error",
            "confidence": 0,
            "false_positive": False,
            "false_positive_reason": None,
            "http_status": None,
            "evidence": "overall timeout",
            "checked_at": _now_iso(),
        })
    return rows


def holehe_stdout_to_rows(text: str) -> List[Dict[str, Any]]:
    """Parse Holehe console output. Recovery text is not kept."""
    rows: List[Dict[str, Any]] = []
    for raw_line in (text or "").splitlines():
        line = _ANSI.sub("", raw_line).strip()
        if not line or line.startswith("*") or line.lower().startswith("email used"):
            continue
        if "websites checked" in line.lower():
            continue
        match = _HOLEHE_LINE.match(line)
        if not match:
            continue
        domain = match.group("domain").lower().rstrip(".,")
        if domain in {"email", "websites"} or "@" in domain:
            continue
        mark = match.group("mark")
        extra = match.group("extra") or ""
        exists = mark == "+"
        rate = mark.lower() == "x"
        error = mark == "!"
        name = domain.split(".")[0]
        rows.append({
            "name": name,
            "domain": domain,
            "exists": exists,
            "rateLimit": rate,
            "error": error,
            "emailrecovery": None,
            "phoneNumber": None,
            "others": None,
            "has_extra": bool(extra.strip()),
        })
    return rows


def holehe_rows_to_site_results(rows: Iterable[Dict[str, Any]], *, email: str) -> List[Dict[str, Any]]:
    local, _, domain = (email or "").partition("@")
    ident = f"{local[:1]}***@{domain}" if local and domain else ""
    out: List[Dict[str, Any]] = []
    checked = _now_iso()
    for item in rows:
        if not isinstance(item, dict):
            continue
        site_domain = str(item.get("domain") or item.get("name") or "")
        if item.get("rateLimit"):
            status, conf, fp, reason = "rate_limited", 0, False, None
        elif item.get("error"):
            status, conf, fp, reason = "error", 0, False, None
        elif item.get("exists"):
            status, conf, fp, reason = "found", SOURCE_CONFIDENCE["holehe"], False, None
        else:
            status, conf, fp, reason = "not_found", 0, False, None
        out.append({
            "site": site_domain or str(item.get("name") or "site"),
            "url": f"https://{site_domain}" if site_domain else "",
            "host": _host_of(f"https://{site_domain}") if site_domain else "",
            "identifier": ident,
            "identifier_kind": "email",
            "status": status,
            "confidence": conf,
            "source": "holehe",
            "sources": ["holehe"],
            "category": "other",
            "false_positive": fp,
            "false_positive_reason": reason,
            "http_status": None,
            "evidence": "holehe cli",
            "has_recovery_hint": bool(item.get("has_extra") or item.get("emailrecovery") or item.get("phoneNumber")),
            "checked_at": checked,
        })
    return out


def accounts_to_site_rows(accounts: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    checked = _now_iso()
    for acct in accounts or []:
        if not isinstance(acct, dict):
            continue
        source = str(acct.get("source") or "unknown")
        url = str(acct.get("url") or "")
        host = _host_of(url)
        ident = str(acct.get("username") or "")
        kind = "username"
        if not ident and source == "holehe":
            kind = "email"
        if source == "ignorant":
            kind = "phone"
            ident = ""
        conf = SOURCE_CONFIDENCE.get(source, 50)
        label = str(acct.get("confidence") or "")
        if label == "uncertain":
            conf = min(conf, 40)
        rows.append({
            "site": str(acct.get("platform") or host or source),
            "url": url,
            "host": host,
            "identifier": ident,
            "identifier_kind": kind,
            "status": "found",
            "confidence": conf,
            "source": source,
            "sources": [source],
            "category": str(acct.get("category") or "other"),
            "false_positive": False,
            "false_positive_reason": None,
            "http_status": None,
            "evidence": "engine account",
            "checked_at": checked,
        })
    return rows


def _group_key(row: Dict[str, Any]) -> Tuple[str, str, str]:
    kind = str(row.get("identifier_kind") or "username")
    ident = str(row.get("identifier") or "").strip().lower()
    host = str(row.get("host") or "")
    if not host:
        host = re.sub(r"[^a-z0-9]+", "", str(row.get("site") or "").lower())
    return (kind, ident, host)


def merge_site_rows(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Dedupe by subject identifier + site host and score agreement."""
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    order: List[Tuple[str, str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = _group_key(row)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)

    merged: List[Dict[str, Any]] = []
    for key in order:
        group = groups[key]
        statuses = {str(r.get("status") or "") for r in group}
        sources: List[str] = []
        for r in group:
            src = str(r.get("source") or "")
            if src and src not in sources:
                sources.append(src)
            for extra in r.get("sources") or []:
                if extra and extra not in sources:
                    sources.append(str(extra))
        found_sources = [
            str(r.get("source") or "")
            for r in group
            if r.get("status") == "found" and not r.get("false_positive") and r.get("source")
        ]
        found_unique = list(dict.fromkeys(found_sources))
        false_positive = any(bool(r.get("false_positive")) for r in group)
        reason = next((r.get("false_positive_reason") for r in group if r.get("false_positive_reason")), None)
        if "found" in statuses and "not_found" in statuses:
            status = "uncertain"
            false_positive = True
            reason = reason or "sources disagree"
        elif "found" in statuses:
            status = "found"
        elif "uncertain" in statuses:
            status = "uncertain"
        elif "not_found" in statuses:
            status = "not_found"
        elif "rate_limited" in statuses:
            status = "rate_limited"
        elif "error" in statuses:
            status = "error"
        else:
            status = "skipped"

        base = max(int(r.get("confidence") or 0) for r in group)
        if status == "found" and not false_positive:
            confidence = min(95, base + 12 * max(0, len(found_unique) - 1))
        elif false_positive or status == "uncertain":
            confidence = min(base or 30, 40)
        else:
            confidence = 0

        best = next((r for r in group if r.get("url")), group[0])
        merged.append({
            "site": best.get("site") or key[2] or "site",
            "url": best.get("url") or "",
            "host": key[2],
            "identifier": best.get("identifier") or "",
            "identifier_kind": key[0],
            "status": status,
            "confidence": confidence,
            "source": sources[0] if sources else str(best.get("source") or ""),
            "sources": sources,
            "category": best.get("category") or "other",
            "false_positive": bool(false_positive),
            "false_positive_reason": reason,
            "http_status": next((r.get("http_status") for r in group if r.get("http_status") is not None), None),
            "evidence": best.get("evidence"),
            "checked_at": best.get("checked_at") or _now_iso(),
        })

    rank = {"found": 0, "uncertain": 1, "rate_limited": 2, "error": 3, "not_found": 4, "skipped": 5}
    merged.sort(key=lambda r: (rank.get(str(r.get("status")), 9), -int(r.get("confidence") or 0), str(r.get("site") or "")))
    return merged


def _finite_coord(lat: Any, lon: Any) -> Optional[Tuple[float, float]]:
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return None
    if abs(lat_f) < 0.000001 and abs(lon_f) < 0.000001:
        return None
    return (round(lat_f, 6), round(lon_f, 6))


def _coords_from_mapping(data: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    lat = data.get("latitude", data.get("lat"))
    lon = data.get("longitude", data.get("lon", data.get("lng")))
    found = _finite_coord(lat, lon)
    if found:
        return found
    loc = data.get("location")
    if isinstance(loc, dict):
        return _coords_from_mapping(loc)
    if isinstance(loc, str):
        match = _COORD_PAIR.search(loc)
        if match:
            return _finite_coord(match.group("lat"), match.group("lon"))
    return None


def collect_sightings(
    *,
    geo_points: Iterable[Dict[str, Any]] | None = None,
    accounts: Iterable[Dict[str, Any]] | None = None,
    entities: Iterable[Dict[str, Any]] | None = None,
) -> List[Dict[str, Any]]:
    """Build map rows from photo GPS and coordinate-bearing posts. No geocoding."""
    sightings: List[Dict[str, Any]] = []
    seen = set()

    def _add(row: Dict[str, Any]) -> None:
        coords = _finite_coord(row.get("latitude"), row.get("longitude"))
        if coords:
            key = (coords[0], coords[1], row.get("source"), row.get("kind"))
            if key in seen:
                return
            seen.add(key)
            row = {**row, "latitude": coords[0], "longitude": coords[1], "plotted": True}
        else:
            if row.get("kind") != "address":
                return
            row = {**row, "latitude": None, "longitude": None, "plotted": False}
        sightings.append(row)

    for pt in geo_points or []:
        if not isinstance(pt, dict):
            continue
        source = str(pt.get("source") or "unknown")
        kind = str(pt.get("kind") or ("area_code" if source == "phone_intel" else "photo_gps" if source == "exiftool" else "post"))
        if kind == "area_code":
            confidence, score = "low", 25
        elif source == "exiftool" or kind == "photo_gps":
            confidence, score = "high", 90
            kind = "photo_gps"
        else:
            confidence, score = "medium", 60
        _add({
            "latitude": pt.get("latitude"),
            "longitude": pt.get("longitude"),
            "source": source,
            "kind": kind,
            "label": pt.get("label") or "",
            "observed_at": normalize_observed_at(pt.get("observed_at")),
            "confidence": pt.get("confidence") or confidence,
            "confidence_score": int(pt.get("confidence_score") or score),
            "context": pt.get("context"),
        })

    for acct in accounts or []:
        if not isinstance(acct, dict):
            continue
        pd = acct.get("profile_data") if isinstance(acct.get("profile_data"), dict) else {}
        coords = _coords_from_mapping(pd)
        addresses = pd.get("addresses") if isinstance(pd.get("addresses"), list) else []
        source = str(acct.get("source") or "sweep")
        if coords:
            _add({
                "latitude": coords[0],
                "longitude": coords[1],
                "source": source,
                "kind": "checkin" if "check" in str(pd.get("type") or "").lower() else "post",
                "label": str(acct.get("platform") or source),
                "observed_at": normalize_observed_at(pd.get("observed_at") or pd.get("timestamp")),
                "confidence": "medium",
                "confidence_score": 60,
                "context": str(acct.get("url") or "")[:180] or None,
            })
        for addr in addresses[:8]:
            if not isinstance(addr, str) or len(addr) < 6:
                continue
            match = _COORD_PAIR.search(addr)
            if match:
                _add({
                    "latitude": match.group("lat"),
                    "longitude": match.group("lon"),
                    "source": source,
                    "kind": "post",
                    "label": addr[:160],
                    "observed_at": None,
                    "confidence": "medium",
                    "confidence_score": 55,
                    "context": "coordinate in post text",
                })
            else:
                _add({
                    "latitude": None,
                    "longitude": None,
                    "source": source,
                    "kind": "address",
                    "label": addr[:180],
                    "observed_at": None,
                    "confidence": "medium",
                    "confidence_score": 45,
                    "context": "Address lead from a public post. Not plotted.",
                })

    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        if str(ent.get("type") or "") not in {"location", "address"}:
            continue
        value = str(ent.get("value") or "")
        match = _COORD_PAIR.search(value)
        if not match:
            if str(ent.get("type")) == "address" and len(value) > 6:
                _add({
                    "latitude": None,
                    "longitude": None,
                    "source": str(ent.get("source") or "sweep"),
                    "kind": "address",
                    "label": value[:180],
                    "observed_at": None,
                    "confidence": "medium",
                    "confidence_score": 45,
                    "context": "Address lead. Not plotted.",
                })
            continue
        _add({
            "latitude": match.group("lat"),
            "longitude": match.group("lon"),
            "source": str(ent.get("source") or "sweep"),
            "kind": "post",
            "label": value[:180],
            "observed_at": None,
            "confidence": "medium",
            "confidence_score": 55,
            "context": ent.get("context"),
        })
    return sightings


def found_accounts_from_sites(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Promote confirmed, non-false-positive hits into the existing account shape."""
    accounts = []
    for row in rows or []:
        if row.get("status") != "found" or row.get("false_positive"):
            continue
        if row.get("source") != "whatsmyname":
            continue
        accounts.append({
            "platform": row.get("site"),
            "url": row.get("url") or "",
            "username": row.get("identifier") or "",
            "profile_data": {
                "confidence_score": row.get("confidence"),
                "sources": row.get("sources") or [row.get("source")],
            },
            "source": "whatsmyname",
            "confidence": "found" if int(row.get("confidence") or 0) >= 60 else "uncertain",
            "category": row.get("category") or "other",
            "relevance": "unreviewed",
        })
    return accounts


async def run_whatsmyname_sweep(username: str, *, deep: bool = False, allow_nsfw: bool = False) -> Dict[str, Any]:
    """Load the pinned dataset and check one username. Fail closed without the file."""
    result: Dict[str, Any] = {
        "tool": "whatsmyname",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
        "site_results": [],
    }
    path = wmn_data_path()
    if not path:
        result["error"] = "WhatsMyName dataset not found"
        return result
    try:
        import json
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        result["error"] = "WhatsMyName dataset could not be read"
        return result

    sites = _iter_wmn_sites(payload, deep=deep, allow_nsfw=allow_nsfw)
    if not sites:
        result["error"] = "WhatsMyName dataset has no usable sites"
        return result

    try:
        import httpx
    except ImportError:
        result["error"] = "httpx required for WhatsMyName checks"
        return result

    async def _fetch(method: str, url: str, headers: Dict[str, str], body: Optional[str], timeout: float) -> FetchResult:
        host = _host_of(url)
        if not _host_is_public(host):
            raise RuntimeError("blocked host")
        req_timeout = httpx.Timeout(timeout)
        async with httpx.AsyncClient(timeout=req_timeout, follow_redirects=False) as client:
            response = await client.request(method, url, headers=headers, content=body)
            text = response.text[:WMN_BODY_LIMIT]
            return response.status_code, text

    try:
        site_rows = await sweep_whatsmyname_sites(username, sites, _fetch)
    except Exception:
        result["error"] = "WhatsMyName sweep failed"
        return result

    safe_rows = []
    for row in site_rows:
        safe_rows.append({k: v for k, v in row.items() if k != "body"})
    accounts = found_accounts_from_sites(safe_rows)
    found = sum(1 for r in safe_rows if r.get("status") == "found" and not r.get("false_positive"))
    result.update({
        "ok": True,
        "accounts": accounts,
        "site_results": safe_rows,
        "raw": {
            "dataset_commit": WMN_COMMIT,
            "sites_checked": len(safe_rows),
            "sites_found": found,
        },
        "warning": None if found else "whatsmyname ran and confirmed no profiles in the checked set",
    })
    return result
