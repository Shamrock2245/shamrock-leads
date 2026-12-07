"""
Contract & unit tests for ExifTool evidence image upload across:
  1. osint-worker/runners.py (`run_exiftool`, `execute_scan_v2`, base64 decoding & temp cleanup)
  2. osint-worker/main.py (`/v2/scan` accepting uploaded image without other identifiers)
  3. dashboard/routers/osint_api.py (`POST /api/osint/scan/upload` auth, validation, size limit)
  4. dashboard/services/osint_service.py (never persisting raw `image_b64` in MongoDB)
  5. dashboard/index.html & dashboard/sl-osint.js (upload dropzone & structured EXIF output)
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import runners as worker_runners  # noqa: E402
from dashboard.models.osint import EngineType, OSINTScanRequest  # noqa: E402
from dashboard.routers import osint_api  # noqa: E402
from dashboard.services.osint_service import OSINTService  # noqa: E402


# ── Worker ExifTool Upload & Parsing Tests ────────────────────────────────────

@pytest.mark.asyncio
async def test_run_exiftool_uploaded_bytes_extracts_metadata_and_cleans_temp(monkeypatch):
    """run_exiftool stages bytes with safe suffix, strips internal paths, and removes temp file."""
    captured = {}
    exif_json = json.dumps([
        {
            "SourceFile": "/tmp/secret_worker_path.heic",
            "Directory": "/tmp",
            "FileName": "tmp1234.heic",
            "FilePermissions": "-rw-------",
            "FileType": "HEIC",
            "MIMEType": "image/heic",
            "FileSize": "2.4 MB",
            "Make": "Apple",
            "Model": "iPhone 15 Pro",
            "LensModel": "iPhone 15 Pro back triple camera 6.765mm f/1.78",
            "DateTimeOriginal": "2026:12:07 14:22:10",
            "Software": "18.1.1",
            "ImageWidth": 4032,
            "ImageHeight": 3024,
            "Megapixels": 12.2,
            "GPSLatitude": 26.640628,
            "GPSLongitude": -81.872308,
            "GPSAltitude": 5.2,
        }
    ]).encode("utf-8")

    class _FakeProc:
        async def communicate(self):
            return exif_json, b""

    async def _fake_exec(*cmd, **kwargs):
        captured["cmd"] = cmd
        captured["tmp_exists_during_run"] = os.path.exists(cmd[-1])
        return _FakeProc()

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"display_name": "1528 Broadway, Fort Myers, FL 33901, USA"}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(worker_runners, "resolve_exiftool", lambda: "/usr/bin/exiftool")
    monkeypatch.setattr(worker_runners.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(worker_runners.httpx, "AsyncClient", _FakeAsyncClient)

    res = await worker_runners.run_exiftool(
        image_bytes=b"\xff\xd8\xff\xe0fake-photo-bytes",
        image_filename="../../DCIM/evidence photo.HEIC",
    )

    assert res["ok"] is True
    assert captured["tmp_exists_during_run"] is True
    assert captured["cmd"][-1].endswith(".heic")
    # Temporary file must be deleted after execution
    assert not os.path.exists(captured["cmd"][-1])

    # Internal worker temp paths must be stripped
    assert "SourceFile" not in res["raw"]
    assert "Directory" not in res["raw"]
    assert "FilePermissions" not in res["raw"]
    assert res["file_name"] == "evidence photo.HEIC"
    assert res["metadata"]["make"] == "Apple"
    assert res["metadata"]["model"] == "iPhone 15 Pro"
    assert res["metadata"]["create_date"] == "2026:12:07 14:22:10"
    assert res["metadata"]["software"] == "18.1.1"
    assert res["gps"]["latitude"] == pytest.approx(26.640628)
    assert res["gps"]["longitude"] == pytest.approx(-81.872308)
    assert res["address"] == "1528 Broadway, Fort Myers, FL 33901, USA"


@pytest.mark.asyncio
async def test_execute_scan_v2_exiftool_uploaded_image_populates_tool_results_and_entities(monkeypatch):
    """execute_scan_v2 decodes image_b64, runs exiftool, and surfaces metadata + tags + geo_points."""
    monkeypatch.setattr(
        worker_runners,
        "probe_tools",
        lambda: {"exiftool": {"available": True}},
    )

    async def _fake_run_exiftool(image_url_or_path=None, *, image_bytes=None, image_filename=None):
        assert image_bytes == b"PNGDATA"
        assert image_filename == "suspect_car.png"
        return {
            "tool": "exiftool",
            "ok": True,
            "error": None,
            "warning": None,
            "file_name": "suspect_car.png",
            "raw": {
                "FileType": "PNG",
                "Make": "Canon",
                "Model": "EOS R5",
                "DateTimeOriginal": "2026:12:01 09:15:00",
                "Software": "Adobe Photoshop 26.0",
                "GPSLatitude": 26.6406,
                "GPSLongitude": -81.8723,
            },
            "metadata": {
                "file_name": "suspect_car.png",
                "file_type": "PNG",
                "mime_type": "image/png",
                "file_size": "512 kB",
                "make": "Canon",
                "model": "EOS R5",
                "lens_model": "RF24-70mm",
                "create_date": "2026:12:01 09:15:00",
                "modify_date": None,
                "software": "Adobe Photoshop 26.0",
                "artist": "Jane Photographer",
                "copyright": None,
                "image_width": 1920,
                "image_height": 1080,
                "megapixels": 2.1,
                "orientation": None,
            },
            "gps": {"latitude": 26.6406, "longitude": -81.8723, "altitude": None},
            "address": "Fort Myers, FL",
        }

    monkeypatch.setattr(worker_runners, "run_exiftool", _fake_run_exiftool)

    payload_b64 = "data:image/png;base64," + base64.b64encode(b"PNGDATA").decode("ascii")
    out = await worker_runners.execute_scan_v2(
        usernames=[],
        email=None,
        phone=None,
        full_name=None,
        deep_scan=False,
        engines=["exiftool"],
        image_b64=payload_b64,
        image_filename="suspect_car.png",
    )

    assert out["status"] == "completed"
    assert len(out["geo_points"]) == 1
    assert out["geo_points"][0]["source"] == "exiftool"
    assert out["geo_points"][0]["label"] == "Fort Myers, FL"

    tr = out["tool_results"]["exiftool"]
    assert tr["ok"] is True
    assert tr["file_name"] == "suspect_car.png"
    assert tr["metadata"]["make"] == "Canon"
    assert tr["exif"]["Software"] == "Adobe Photoshop 26.0"
    assert tr["tag_count"] == 7

    modules = {e.get("module") for e in out["entities"]}
    assert {"gps", "camera", "timestamp", "software", "author", "file_info"}.issubset(modules)
    assert out["progress"]["exiftool"]["entities_found"] >= 6


@pytest.mark.asyncio
async def test_execute_scan_v2_rejects_invalid_base64(monkeypatch):
    monkeypatch.setattr(worker_runners, "probe_tools", lambda: {"exiftool": {"available": True}})
    out = await worker_runners.execute_scan_v2(
        usernames=[],
        email=None,
        phone=None,
        full_name=None,
        deep_scan=False,
        engines=["exiftool"],
        image_b64="!!!not-valid-base64!!!",
        image_filename="broken.jpg",
    )
    assert out["status"] == "failed"
    assert "base64" in (out["progress"]["exiftool"]["error"] or "").lower()


# ── Dashboard Upload Endpoint & Non-Persistence Tests ─────────────────────────

def _make_osint_test_client(monkeypatch, *, admin_key: str = "test-admin-key"):
    monkeypatch.setattr(osint_api, "OSINT_ADMIN_KEY", admin_key)
    monkeypatch.setattr(osint_api, "DASHBOARD_PIN", admin_key)
    app = FastAPI()
    app.include_router(osint_api.router)
    return TestClient(app)


def test_dashboard_upload_endpoint_accepts_image_and_requires_admin(monkeypatch):
    client = _make_osint_test_client(monkeypatch)

    fake_svc = MagicMock()
    fake_svc.probe_tools.return_value = {"ready_for_scans": True, "exiftool": {"available": True}}
    captured_req = {}

    async def _fake_run_scan(req: OSINTScanRequest, actor: str = "admin"):
        captured_req["req"] = req
        return "65f000000000000000000001"

    fake_svc.run_scan = _fake_run_scan
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)

    # Unauthorized request must fail closed with 403
    unauth = client.post(
        "/api/osint/scan/upload",
        files={"file": ("photo.jpg", b"\xff\xd8\xff\xe0test", "image/jpeg")},
    )
    assert unauth.status_code == 403

    # Authorized upload succeeds and builds OSINTScanRequest with exiftool + base64
    resp = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("../nested/suspect_photo.jpg", b"\xff\xd8\xff\xe0test-jpeg", "image/jpeg")},
        data={"engines": "exiftool", "subject_type": "defendant"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["scan_id"] == "65f000000000000000000001"
    assert body["filename"] == "suspect_photo.jpg"
    assert body["size_bytes"] == len(b"\xff\xd8\xff\xe0test-jpeg")
    assert "exiftool" in body["engines"]

    req: OSINTScanRequest = captured_req["req"]
    assert req.image_filename == "suspect_photo.jpg"
    assert base64.b64decode(req.image_b64) == b"\xff\xd8\xff\xe0test-jpeg"
    assert EngineType.exiftool in req.engines


def test_dashboard_upload_endpoint_rejects_empty_svg_and_oversized(monkeypatch):
    client = _make_osint_test_client(monkeypatch)
    fake_svc = MagicMock()
    fake_svc.probe_tools.return_value = {"ready_for_scans": True}
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)

    # Empty file -> 400
    r_empty = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("empty.jpg", b"", "image/jpeg")},
    )
    assert r_empty.status_code == 400

    # SVG -> 400
    r_svg = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("x.svg", b"<svg></svg>", "image/svg+xml")},
    )
    assert r_svg.status_code == 400

    # Disallowed script -> 400
    r_exe = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("payload.sh", b"#!/bin/sh", "text/x-shellscript")},
    )
    assert r_exe.status_code == 400

    # Oversized (> cap) -> 413
    monkeypatch.setattr(osint_api, "_EXIF_MAX_UPLOAD_BYTES", 16)
    r_big = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("huge.jpg", b"0" * 32, "image/jpeg")},
    )
    assert r_big.status_code == 413


@pytest.mark.asyncio
async def test_osint_service_never_stores_image_b64_in_mongodb(monkeypatch):
    """Raw base64 image bytes must never be written to MongoDB osint_scans."""
    inserted_docs = []

    class _FakeCol:
        async def insert_one(self, doc):
            inserted_docs.append(doc)
            return SimpleNamespace(inserted_id="65f000000000000000000099")

    svc = OSINTService()
    svc._db = {"osint_scans": _FakeCol()}

    monkeypatch.setattr(
        "dashboard.services.osint_service.AuditService.log_event",
        AsyncMock(return_value=None),
    )

    scheduled = []

    def _fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return MagicMock()

    monkeypatch.setattr("dashboard.services.osint_service.asyncio.create_task", _fake_create_task)

    req = OSINTScanRequest(
        image_b64=base64.b64encode(b"SECRET_IMAGE_BYTES").decode("ascii"),
        image_filename="/Users/staff/Desktop/evidence.jpg",
        engines=[EngineType.maigret],
    )
    scan_id = await svc.run_scan(req, actor="admin")
    assert scan_id == "65f000000000000000000099"
    assert len(inserted_docs) == 1

    doc = inserted_docs[0]
    assert "exiftool" in doc["engines_requested"]
    assert "image_b64" not in doc["scan_params"]
    assert "SECRET_IMAGE_BYTES" not in json.dumps(doc, default=str)
    assert doc["scan_params"]["image_uploaded"] is True
    assert doc["scan_params"]["image_filename"] == "evidence.jpg"


# ── Frontend Wiring Contract Checks ───────────────────────────────────────────

def test_frontend_exiftool_upload_controls_wired():
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "dashboard" / "sl-osint.js").read_text(encoding="utf-8")

    # Single-Engine Quick Test upload controls
    assert 'id="osintTestImageUploadWrap"' in html
    assert 'id="osintTestImageFile"' in html
    assert 'id="osintTestDropzone"' in html
    assert 'id="osintTestFilePreview"' in html
    assert 'onchange="SLOSINT.onTestEngineChange()"' in html

    # Geo & Media EXIF upload controls + Multi-Engine Scanner upload control
    assert 'id="osintExifImageFile"' in html
    assert 'id="osintExifDropzone"' in html
    assert 'id="osintScanImageFile"' in html

    # JS posts multipart uploads to /api/osint/scan/upload and fixes analyzeExifUrl to use image_url
    assert "/api/osint/scan/upload" in js
    assert "function onTestEngineChange()" in js
    assert "function _renderExifResultHtml(" in js
    assert "function _renderGeoPointsList()" in js
    assert "if (_uiBound) return;" in js
    assert "document.addEventListener('paste'" in js
    assert "email: url, // image URL passed in email context" not in js

    dockerfile = (ROOT / "osint-worker" / "Dockerfile").read_text(encoding="utf-8")
    assert "assert p['exiftool']['available'] is True" in dockerfile


@pytest.mark.asyncio
async def test_run_exiftool_blocks_ssrf_internal_and_private_urls(monkeypatch):
    """run_exiftool must fail closed on loopback, link-local, RFC1918, and single-label Docker hosts."""
    monkeypatch.setattr(worker_runners, "resolve_exiftool", lambda: "/usr/bin/exiftool")

    for bad_url in (
        "http://127.0.0.1:5050/secret.jpg",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/photo.jpg",
        "http://192.168.1.10/photo.jpg",
        "http://localhost/photo.jpg",
        "http://osint-worker:5065/status",
    ):
        res = await worker_runners.run_exiftool(bad_url)
        assert res["ok"] is False, f"Expected SSRF rejection for {bad_url}"
        assert "not permitted" in (res["error"] or "").lower()


@pytest.mark.asyncio
async def test_execute_scan_v2_caps_raw_outputs_exiftool(monkeypatch):
    """raw_outputs['exiftool'] is capped to safe_exif so oversized XMP/MakerNotes cannot bloat MongoDB."""
    monkeypatch.setattr(worker_runners, "probe_tools", lambda: {"exiftool": {"available": True}})

    huge_raw = {f"Tag{i}": ("X" * 2000 if i == 0 else f"val{i}") for i in range(320)}

    async def _fake_run_exiftool(image_url_or_path=None, *, image_bytes=None, image_filename=None):
        return {
            "tool": "exiftool",
            "ok": True,
            "error": None,
            "warning": None,
            "file_name": "big_xmp.jpg",
            "raw": huge_raw,
            "metadata": {"file_name": "big_xmp.jpg"},
            "gps": None,
            "address": None,
        }

    monkeypatch.setattr(worker_runners, "run_exiftool", _fake_run_exiftool)
    out = await worker_runners.execute_scan_v2(
        usernames=[],
        email=None,
        phone=None,
        full_name=None,
        deep_scan=False,
        engines=["exiftool"],
        image_b64=base64.b64encode(b"IMG").decode("ascii"),
        image_filename="big_xmp.jpg",
    )
    assert out["status"] == "completed"
    assert len(out["raw_outputs"]["exiftool"]) <= 250
    assert len(out["raw_outputs"]["exiftool"]["Tag0"]) <= 505


@pytest.mark.asyncio
async def test_run_exiftool_reports_corrupt_file_error(monkeypatch):
    """When exiftool emits a JSON Error object (e.g. corrupt/unsupported file), run_exiftool must fail closed."""
    err_json = json.dumps([{"SourceFile": "/tmp/x.jpg", "Error": "Unknown file type"}]).encode("utf-8")

    class _FakeProc:
        returncode = 1

        async def communicate(self):
            return err_json, b""

    async def _fake_exec(*cmd, **kwargs):
        return _FakeProc()

    monkeypatch.setattr(worker_runners, "resolve_exiftool", lambda: "/usr/bin/exiftool")
    monkeypatch.setattr(worker_runners.asyncio, "create_subprocess_exec", _fake_exec)

    res = await worker_runners.run_exiftool(image_bytes=b"not-an-image", image_filename="broken.jpg")
    assert res["ok"] is False
    assert "Unknown file type" in (res["error"] or "")


def test_dashboard_json_scan_rejects_oversized_image_b64(monkeypatch):
    client = _make_osint_test_client(monkeypatch)
    monkeypatch.setattr(osint_api, "_EXIF_MAX_UPLOAD_BYTES", 16)
    resp = client.post(
        "/api/osint/scan",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"engines": ["exiftool"], "image_b64": "A" * 2048, "image_filename": "big.jpg"},
    )
    assert resp.status_code == 413


def test_osint_worker_v2_scan_accepts_uploaded_image_only(monkeypatch):
    """osint-worker /v2/scan accepts image_b64 without requiring name/email/phone/image_url."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "osint_worker_main", ROOT / "osint-worker" / "main.py"
    )
    assert spec is not None and spec.loader is not None
    worker_main = importlib.util.module_from_spec(spec)
    sys.modules["osint_worker_main"] = worker_main
    spec.loader.exec_module(worker_main)
    monkeypatch.setattr(worker_main, "WORKER_KEY", "wk-secret")

    captured = {}

    async def _fake_exec_v2(**kwargs):
        captured.update(kwargs)
        return {"status": "completed", "accounts": [], "entities": [], "geo_points": [], "tool_results": {"exiftool": {"ok": True}}}

    monkeypatch.setattr(worker_main, "execute_scan_v2", _fake_exec_v2)

    client = TestClient(worker_main.app)
    r = client.post(
        "/v2/scan",
        headers={"X-Worker-Key": "wk-secret"},
        json={
            "engines": ["exiftool"],
            "image_b64": base64.b64encode(b"IMG").decode("ascii"),
            "image_filename": "doorbell.jpg",
        },
    )
    assert r.status_code == 200, r.text
    assert captured["engines"] == ["exiftool"]
    assert captured["image_filename"] == "doorbell.jpg"
    assert captured["image_b64"] == base64.b64encode(b"IMG").decode("ascii")


def test_osint_report_includes_uploaded_photo_filename():
    from dashboard.services.osint_report import build_osint_report

    report = build_osint_report({
        "_id": "abc",
        "status": "completed",
        "engines_requested": ["exiftool"],
        "scan_params": {"image_uploaded": True, "image_filename": "evidence_01.heic"},
        "entities": [],
        "accounts": [],
        "geo_points": [],
    })
    assert ["Uploaded photo", "evidence_01.heic"] in report["inputs"]

