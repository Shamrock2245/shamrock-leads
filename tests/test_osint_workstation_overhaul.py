"""
Contract & unit tests for the OSINT Workstation overhaul:
  - Typed CLI options (`OSINTCliOptions` / `ScanCliOptions`) forwarded to osint-worker runners
  - Admin-only `GET /api/osint/subject-lookup` for 1-click skip/active-bond autofill
  - `POST /api/osint/scan/upload` `cli_options_json` parsing & validation
  - Frontend contract checks (Quick-Load Skip, Mission Cards, Depth Presets, Clickable CLI Pills,
    Package Launcher filters & Run buttons, accessible tablist, zero bare Loading... strings)
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import runners as worker_runners  # noqa: E402
from dashboard.models.osint import OSINTCliOptions, OSINTScanRequest  # noqa: E402
from dashboard.routers import osint_api  # noqa: E402
from dashboard.services.osint_service import OSINTService  # noqa: E402


def _make_osint_client(monkeypatch, *, admin_key: str = "test-admin-key") -> TestClient:
    monkeypatch.setattr(osint_api, "OSINT_ADMIN_KEY", admin_key)
    monkeypatch.setattr(osint_api, "DASHBOARD_PIN", admin_key)
    app = FastAPI()
    app.include_router(osint_api.router)
    return TestClient(app)


# ── Typed CLI Options Validation & Forwarding ─────────────────────────────────

def test_cli_options_bounds_enforced():
    ok = OSINTCliOptions(
        maigret_site_timeout=20,
        maigret_all_sites=True,
        tookie_webscrape=True,
        tookie_threads=25,
        sherlock_timeout=15,
        sherlock_nsfw=True,
        blackbird_nsfw=False,
        holehe_all_modules=True,
        spiderfoot_profile="deep",
    )
    assert ok.maigret_all_sites is True
    assert ok.tookie_threads == 25

    with pytest.raises(ValidationError):
        OSINTCliOptions(maigret_site_timeout=999)
    with pytest.raises(ValidationError):
        OSINTCliOptions(tookie_threads=200)
    with pytest.raises(ValidationError):
        OSINTCliOptions(sherlock_timeout=1)


@pytest.mark.asyncio
async def test_execute_scan_v2_forwards_cli_options_to_runners(monkeypatch):
    monkeypatch.setattr(
        worker_runners,
        "probe_tools",
        lambda: {
            k: {"available": True}
            for k in ("maigret", "tookie", "sherlock", "blackbird", "holehe", "spiderfoot")
        },
    )

    seen = {}

    async def _fake_maigret(username, deep=False, tmpdir="", top_sites=None, site_timeout=None, all_sites=False):
        seen["maigret"] = {"site_timeout": site_timeout, "all_sites": all_sites, "top_sites": top_sites}
        return {"tool": "maigret", "ok": True, "accounts": [], "raw": {}}

    async def _fake_tookie(username, deep=False, tmpdir="", webscrape=None, threads=None):
        seen["tookie"] = {"webscrape": webscrape, "threads": threads}
        return {"tool": "tookie", "ok": True, "accounts": [], "raw": {}}

    async def _fake_sherlock(username, deep=False, tmpdir="", site_timeout=None, include_nsfw=False):
        seen["sherlock"] = {"site_timeout": site_timeout, "include_nsfw": include_nsfw}
        return {"tool": "sherlock", "ok": True, "accounts": [], "raw": {}}

    async def _fake_blackbird(username=None, email=None, include_nsfw=False):
        seen["blackbird"] = {"include_nsfw": include_nsfw}
        return {"tool": "blackbird", "ok": True, "accounts": [], "raw": {}}

    async def _fake_holehe(email, *, deep=False):
        seen["holehe"] = {"deep": deep}
        return {"tool": "holehe", "ok": True, "accounts": [], "entities": [], "raw": {}}

    async def _fake_spiderfoot(*, email=None, phone=None, full_name=None, username=None, deep=False):
        seen["spiderfoot"] = {"deep": deep}
        return {"tool": "spiderfoot", "ok": True, "accounts": [], "entities": [], "raw": {}}

    monkeypatch.setattr(worker_runners, "run_maigret", _fake_maigret)
    monkeypatch.setattr(worker_runners, "run_tookie", _fake_tookie)
    monkeypatch.setattr(worker_runners, "run_sherlock", _fake_sherlock)
    monkeypatch.setattr(worker_runners, "run_blackbird", _fake_blackbird)
    monkeypatch.setattr(worker_runners, "run_holehe", _fake_holehe)
    monkeypatch.setattr(worker_runners, "run_spiderfoot", _fake_spiderfoot)

    out = await worker_runners.execute_scan_v2(
        usernames=["jsmith239"],
        email="jsmith@example.com",
        phone=None,
        full_name="John Smith",
        deep_scan=False,
        engines=["maigret", "tookie", "sherlock", "blackbird", "holehe", "spiderfoot"],
        cli_options={
            "maigret_site_timeout": 20,
            "maigret_all_sites": True,
            "tookie_webscrape": True,
            "tookie_threads": 25,
            "sherlock_timeout": 25,
            "sherlock_nsfw": True,
            "blackbird_nsfw": True,
            "holehe_all_modules": True,
            "spiderfoot_profile": "deep",
        },
    )

    assert out["status"] == "completed"
    assert seen["maigret"] == {"site_timeout": 20, "all_sites": True, "top_sites": None}
    assert seen["tookie"] == {"webscrape": True, "threads": 25}
    assert seen["sherlock"] == {"site_timeout": 25, "include_nsfw": True}
    assert seen["blackbird"] == {"include_nsfw": True}
    assert seen["holehe"] == {"deep": True}
    assert seen["spiderfoot"] == {"deep": True}


def test_worker_v2_scan_accepts_cli_options(monkeypatch):
    spec = importlib.util.spec_from_file_location("osint_worker_main_cli", ROOT / "osint-worker" / "main.py")
    assert spec is not None and spec.loader is not None
    worker_main = importlib.util.module_from_spec(spec)
    sys.modules["osint_worker_main_cli"] = worker_main
    spec.loader.exec_module(worker_main)
    monkeypatch.setattr(worker_main, "WORKER_KEY", "wk-secret")

    captured = {}

    async def _fake_exec_v2(**kwargs):
        captured.update(kwargs)
        return {"status": "completed", "accounts": [], "entities": [], "geo_points": [], "tool_results": {}}

    monkeypatch.setattr(worker_main, "execute_scan_v2", _fake_exec_v2)
    client = TestClient(worker_main.app)
    r = client.post(
        "/v2/scan",
        headers={"X-Worker-Key": "wk-secret"},
        json={
            "usernames": ["jsmith239"],
            "engines": ["tookie"],
            "cli_options": {"tookie_webscrape": True, "tookie_threads": 25},
        },
    )
    assert r.status_code == 200, r.text
    assert captured["cli_options"]["tookie_webscrape"] is True
    assert captured["cli_options"]["tookie_threads"] == 25


# ── Quick-Load Subject Lookup & Upload CLI Options ────────────────────────────

def test_subject_lookup_requires_admin_and_returns_prioritized_skips(monkeypatch):
    client = _make_osint_client(monkeypatch)

    fake_svc = MagicMock()

    async def _fake_lookup(q: str, limit: int = 8):
        return [
            {
                "source": "active_bond",
                "subject_type": "defendant",
                "subject_id": "def-1",
                "full_name": "John Skip",
                "phone": "+12395550100",
                "email": "john@example.com",
                "usernames": ["jsmith239"],
                "license_plate": "ABC1234",
                "status": "forfeited",
                "county": "Lee",
            }
        ]

    fake_svc.lookup_subjects = _fake_lookup
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)

    assert client.get("/api/osint/subject-lookup?q=John").status_code == 403

    r = client.get(
        "/api/osint/subject-lookup?q=John",
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["results"][0]["full_name"] == "John Skip"
    assert body["results"][0]["status"] == "forfeited"


def test_upload_endpoint_validates_cli_options_json(monkeypatch):
    client = _make_osint_client(monkeypatch)
    fake_svc = MagicMock()
    fake_svc.probe_tools.return_value = {"ready_for_scans": True}
    captured = {}

    async def _fake_run_scan(req: OSINTScanRequest, actor: str = "admin"):
        captured["req"] = req
        return "65f000000000000000000123"

    fake_svc.run_scan = _fake_run_scan
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)

    # Invalid JSON fails closed with 422
    bad = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("evidence.jpg", b"\xff\xd8\xff\xe0jpg", "image/jpeg")},
        data={"cli_options_json": "{not-json"},
    )
    assert bad.status_code == 422

    # Valid cli_options_json attaches typed OSINTCliOptions
    ok = client.post(
        "/api/osint/scan/upload",
        headers={"X-Admin-Key": "test-admin-key"},
        files={"file": ("evidence.jpg", b"\xff\xd8\xff\xe0jpg", "image/jpeg")},
        data={
            "engines": "exiftool,tookie",
            "usernames": "jsmith239",
            "cli_options_json": json.dumps({"tookie_webscrape": True, "tookie_threads": 15}),
        },
    )
    assert ok.status_code == 200
    assert captured["req"].cli_options is not None
    assert captured["req"].cli_options.tookie_webscrape is True
    assert captured["req"].cli_options.tookie_threads == 15


# ── Frontend Workstation Overhaul Contracts ───────────────────────────────────

def test_osint_workstation_overhaul_frontend_contracts():
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "dashboard" / "sl-osint.js").read_text(encoding="utf-8")
    css = (ROOT / "dashboard" / "sl-osint.css").read_text(encoding="utf-8")

    # Quick-Load Skip search + Mission cards + Depth presets + Clickable CLI controls
    assert 'id="osintSubjectSearch"' in html
    assert 'id="osintSubjectSearchResults"' in html
    assert 'class="osint-mission-grid"' in html
    assert 'class="osint-depth-bar"' in html
    assert 'id="osintCliDrawer"' in html
    assert 'id="osintFlagTookieW"' in html
    assert 'id="osintFlagSherlockNsfw"' in html
    assert 'id="osintFlagHoleheAll"' in html
    assert 'id="osintFlagSfDeep"' in html
    assert 'id="osintTestCliOptions"' in html
    assert 'id="osintTestCliPreview"' in html
    assert 'class="osint-pkg-filters"' in html
    assert 'role="tablist"' in html
    assert 'href="/sl-osint.css?v=7"' in html
    assert 'src="/sl-osint.js?v=16"' in html

    # No bare "Loading engine diagnostics..." text in OSINT tab
    assert "Loading engine diagnostics..." not in html

    # JS wires all interactive launchers, skip lookup, CLI flags, and formatted output
    assert "/api/osint/subject-lookup" in js
    assert "function setScanPreset(" in js
    assert "function setPackageFilter(" in js
    assert "function _renderQuickTestSummaryHtml(" in js
    assert "function copyCliCommand(" in js
    assert "cli_options_json" in js

    # CSS defines tactile flag pills, mission cards, quickload, and spinner
    assert ".osint-flag-pill" in css
    assert ".osint-mission-card" in css
    assert ".osint-quickload-dropdown" in css
    assert ".osint-spinner" in css
