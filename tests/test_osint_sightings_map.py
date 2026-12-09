"""Sightings stay on one subject and the admin route audits the view."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import identity_sweep as sweep  # noqa: E402
from dashboard.routers import osint_api  # noqa: E402
from dashboard.services.osint_sightings import filter_sightings, prepare_sightings  # noqa: E402


def test_collect_sightings_keeps_photo_gps_and_ungeocoded_address():
    rows = sweep.collect_sightings(
        geo_points=[{
            "latitude": 26.6406,
            "longitude": -81.8723,
            "source": "exiftool",
            "kind": "photo_gps",
            "confidence": "high",
            "confidence_score": 90,
            "label": "Fort Myers",
            "observed_at": "2026-03-01T15:04:00",
        }, {
            "latitude": 26.1,
            "longitude": -81.7,
            "source": "phone_intel",
            "kind": "area_code",
            "label": "Area code",
        }],
        accounts=[{
            "source": "ghunt",
            "platform": "Google Maps",
            "profile_data": {"addresses": ["12 Main St, Fort Myers, FL"]},
        }],
        entities=[],
    )
    kinds = {r["kind"] for r in rows}
    assert "photo_gps" in kinds
    assert "area_code" in kinds
    assert "address" in kinds
    photo = next(r for r in rows if r["kind"] == "photo_gps")
    assert photo["confidence_score"] == 90
    assert photo["observed_at"] == "2026-03-01T15:04:00"
    address = next(r for r in rows if r["kind"] == "address")
    assert address["plotted"] is False
    assert address["latitude"] is None


def test_filter_separates_defendant_and_drops_undated_inside_a_window():
    rows = prepare_sightings(
        [{
            "latitude": 1.0, "longitude": 2.0, "source": "exiftool", "kind": "photo_gps",
            "observed_at": "2026-04-02T00:00:00Z", "label": "A",
        }],
        [],
        subject_type="defendant",
        subject_id="def-1",
    ) + prepare_sightings(
        [{
            "latitude": 3.0, "longitude": 4.0, "source": "exiftool", "kind": "photo_gps",
            "observed_at": "2026-04-02T00:00:00Z", "label": "B",
        }],
        [],
        subject_type="indemnitor",
        subject_id="ind-1",
    )
    defendant = filter_sightings(rows, subject_type="defendant", subject_id="def-1")
    assert len(defendant) == 1
    assert defendant[0]["label"] == "A"
    indemnitor = filter_sightings(rows, subject_type="indemnitor", subject_id="def-1")
    assert indemnitor == []
    dated = filter_sightings(
        rows, subject_type="defendant", subject_id="def-1", date_from="2026-04-01", date_to="2026-04-03",
    )
    assert len(dated) == 1
    undated = prepare_sightings(
        [{"latitude": 5, "longitude": 6, "source": "maigret", "kind": "post", "label": "no time"}],
        [],
        subject_type="defendant",
        subject_id="def-1",
    )
    assert filter_sightings(
        undated, subject_type="defendant", subject_id="def-1", date_from="2026-01-01",
    ) == []


def test_worker_normalizes_exif_colon_timestamp():
    assert sweep.normalize_observed_at("2026:12:07 14:22:10") == "2026-12-07T14:22:10"
    rows = sweep.collect_sightings(
        geo_points=[{
            "latitude": 26.64,
            "longitude": -81.87,
            "source": "exiftool",
            "kind": "photo_gps",
            "observed_at": "2026:12:07 14:22:10",
            "label": "photo",
        }],
        accounts=[],
        entities=[],
    )
    assert rows[0]["observed_at"] == "2026-12-07T14:22:10"
    assert rows[0]["plotted"] is True
    address = sweep.collect_sightings(
        geo_points=[],
        accounts=[{"source": "ghunt", "platform": "Google Maps", "profile_data": {"addresses": ["12 Main St"]}}],
        entities=[],
    )
    assert address[0]["latitude"] is None
    assert address[0]["plotted"] is False


def test_exif_colon_timestamp_stays_inside_the_date_window():
    rows = prepare_sightings(
        [{
            "latitude": 26.64,
            "longitude": -81.87,
            "source": "exiftool",
            "kind": "photo_gps",
            "label": "photo",
            "observed_at": "2026:12:07 14:22:10",
        }],
        [],
        subject_type="defendant",
        subject_id="def-1",
    )
    kept = filter_sightings(
        rows,
        subject_type="defendant",
        subject_id="def-1",
        date_from="2026-12-01",
        date_to="2026-12-31",
    )
    assert len(kept) == 1
    assert kept[0]["label"] == "photo"


def test_area_code_hidden_unless_requested():
    rows = prepare_sightings(
        [{"latitude": 26.1, "longitude": -81.7, "source": "phone_intel", "kind": "area_code", "label": "area"}],
        [],
        subject_type="defendant",
        subject_id="def-1",
    )
    assert filter_sightings(rows, subject_type="defendant", subject_id="def-1") == []
    shown = filter_sightings(rows, subject_type="defendant", subject_id="def-1", include_area_code=True)
    assert len(shown) == 1
    assert shown[0]["confidence"] == "low"


def _client(monkeypatch):
    monkeypatch.setattr(osint_api, "OSINT_ADMIN_KEY", "test-admin-key")
    monkeypatch.setattr(osint_api, "DASHBOARD_PIN", "test-admin-key")
    app = FastAPI()
    app.include_router(osint_api.router)
    return TestClient(app)


def test_sightings_route_requires_admin(monkeypatch):
    client = _client(monkeypatch)
    res = client.get("/api/osint/sightings", params={"subject_type": "defendant", "subject_id": "def-1"})
    assert res.status_code == 403


def test_sightings_route_audits_without_coordinates(monkeypatch):
    client = _client(monkeypatch)
    points = [{
        "latitude": 26.64,
        "longitude": -81.87,
        "source": "exiftool",
        "kind": "photo_gps",
        "confidence": "high",
        "confidence_score": 90,
        "label": "photo",
        "observed_at": "2026-05-01",
        "subject_type": "defendant",
        "subject_id": "def-9",
        "plotted": True,
    }]
    svc = MagicMock()
    svc.list_sightings = AsyncMock(return_value=points)
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: svc)
    logged = {}

    async def _log(**kwargs):
        logged.update(kwargs)

    monkeypatch.setattr(osint_api.AuditService, "log_event", _log)
    res = client.get(
        "/api/osint/sightings",
        params={"subject_type": "defendant", "subject_id": "def-9", "source": "exiftool"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 1
    assert "consumer report" in body["disclaimer"].lower() or "FCRA" in body["disclaimer"]
    assert logged["action"] == "osint_sightings_view"
    assert logged["entity_id"] == "def-9"
    assert logged["entity_type"] == "defendant"
    assert "26.64" not in str(logged["details"])
    svc.list_sightings.assert_awaited()


def test_sightings_route_fails_closed_when_audit_fails(monkeypatch):
    client = _client(monkeypatch)
    svc = MagicMock()
    svc.list_sightings = AsyncMock(return_value=[])
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: svc)

    async def _boom(**kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr(osint_api.AuditService, "log_event", _boom)
    res = client.get(
        "/api/osint/sightings",
        params={"subject_type": "indemnitor", "subject_id": "ind-1"},
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert res.status_code == 503


def test_frontend_sightings_and_sweep_controls():
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "dashboard" / "sl-osint.js").read_text(encoding="utf-8")
    css = (ROOT / "dashboard" / "sl-osint.css").read_text(encoding="utf-8")
    assert 'id="osintSightingsMap"' in html
    assert 'id="osintSightSource"' in html
    assert "whatsmyname" in html
    assert "sl-osint.js?v=17" in html
    assert "function _plotCoords" in js
    assert "pt.plotted === false" in js
    assert "rawLat === null" in js
    assert "function _observedDay" in js
    assert "subject_type: role" in js
    assert "row.subject_type || row.role" in js
    assert "applySweepFilter" in js
    assert "exportSweepCsv" in js
    assert "_renderSightingsBoard" in js
    assert "data-osint-act=\"export-sweep\"" in js
    assert "PhoneInfoga footprint" in js
    assert ".osint-sightings-map" in css
    assert "min-height: 44px" in css
