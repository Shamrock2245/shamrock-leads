"""Subject-scoped OSINT sightings. Coordinates stay on the scan that produced them."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

UNVERIFIED_LEAD_DISCLAIMER = (
    "Unverified OSINT leads. Not a consumer report. Do not use for credit, "
    "employment, insurance, tenant screening, or any other purpose covered by "
    "the FCRA. Not a DPPA motor-vehicle record. Confirm every point before acting on it."
)


def _as_float(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num


def _point_from_geo(pt: Dict[str, Any]) -> Dict[str, Any]:
    source = str(pt.get("source") or "unknown")
    kind = str(pt.get("kind") or ("area_code" if source == "phone_intel" else "photo_gps" if source == "exiftool" else "post"))
    lat = _as_float(pt.get("latitude"))
    lon = _as_float(pt.get("longitude"))
    plotted = lat is not None and lon is not None and kind != "address"
    if kind == "area_code":
        confidence, score = "low", 25
    elif kind == "photo_gps":
        confidence, score = "high", 90
    else:
        confidence, score = "medium", int(pt.get("confidence_score") or 55)
    return {
        "latitude": lat if plotted else None,
        "longitude": lon if plotted else None,
        "source": source,
        "kind": kind,
        "label": str(pt.get("label") or "")[:180],
        "observed_at": pt.get("observed_at"),
        "confidence": pt.get("confidence") or confidence,
        "confidence_score": int(pt.get("confidence_score") or score),
        "context": (str(pt.get("context"))[:180] if pt.get("context") else None),
        "plotted": plotted,
    }


def prepare_sightings(
    sightings: Iterable[Dict[str, Any]] | None,
    geo_points: Iterable[Dict[str, Any]] | None,
    *,
    subject_type: str,
    subject_id: str,
) -> List[Dict[str, Any]]:
    """Stamp rows onto one subject. Defendant and indemnitor ids are not mixed."""
    source_rows = list(sightings or [])
    if not source_rows:
        source_rows = list(geo_points or [])
    stamped: List[Dict[str, Any]] = []
    for raw in source_rows:
        if not isinstance(raw, dict):
            continue
        row = _point_from_geo(raw)
        row["subject_type"] = subject_type
        row["subject_id"] = subject_id
        stamped.append(row)
    return stamped


def _observed_date(value: Any) -> Optional[str]:
    if not value:
        return None
    text = str(value).strip()
    # ExifTool DateTimeOriginal uses colons: 2026:12:07 14:22:10
    if len(text) >= 10 and text[4:5] == ":" and text[7:8] == ":":
        text = f"{text[:4]}-{text[5:7]}-{text[8:]}"
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.date().isoformat()


def filter_sightings(
    rows: Iterable[Dict[str, Any]],
    *,
    subject_type: str,
    subject_id: str,
    source: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    include_area_code: bool = False,
) -> List[Dict[str, Any]]:
    """Keep one subject's points. Undated points drop out of a date window."""
    kept: List[Dict[str, Any]] = []
    want_source = (source or "").strip().lower()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("subject_type") or "") != subject_type:
            continue
        if str(row.get("subject_id") or "") != str(subject_id):
            continue
        kind = str(row.get("kind") or "")
        if kind == "area_code" and not include_area_code:
            continue
        if want_source and want_source not in {"all", "*"} and str(row.get("source") or "").lower() != want_source:
            continue
        observed = _observed_date(row.get("observed_at"))
        if date_from or date_to:
            if not observed:
                continue
            if date_from and observed < date_from:
                continue
            if date_to and observed > date_to:
                continue
        kept.append(row)
    return kept
