"""Regression tests for OSINT /track/{session_id} and geo /g/{token} tracking links.

Prevents regressions of:
  1. Legacy 404 Wix lure URLs (/court-notice, /client-portal, /verify-checkin)
     in dashboard/index.html, dashboard/sl-osint.js, and existing Mongo sessions.
  2. /g/{token} and /g/{token}/ping accidentally mounted under /api/g/... (404)
     or crashing on `await JSONResponse(...)` / Flask `request.remote_addr`.
  3. /api/geo/pings/{booking_number} double-prefixed as /api/api/geo/pings/...
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.services.osint_service import normalize_trape_lure_url

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_normalize_trape_lure_url_remaps_dead_legacy_wix_paths():
    assert normalize_trape_lure_url("https://shamrockbailbonds.biz/court-notice") == (
        "https://www.shamrockbailbonds.biz/portal-defendant"
    )
    assert normalize_trape_lure_url("https://www.shamrockbailbonds.biz/court-notice/") == (
        "https://www.shamrockbailbonds.biz/portal-defendant"
    )
    assert normalize_trape_lure_url("https://shamrockbailbonds.biz/client-portal") == (
        "https://paperwork.shamrockbailbonds.biz/"
    )
    assert normalize_trape_lure_url("https://shamrockbailbonds.biz/verify-checkin") == (
        "https://www.shamrockbailbonds.biz/portal-landing"
    )
    # Valid custom URLs are preserved verbatim
    assert normalize_trape_lure_url("https://www.shamrockbailbonds.biz/contact") == (
        "https://www.shamrockbailbonds.biz/contact"
    )
    assert normalize_trape_lure_url("https://paperwork.shamrockbailbonds.biz/") == (
        "https://paperwork.shamrockbailbonds.biz/"
    )
    # Blank or invalid scheme falls back to live page
    assert normalize_trape_lure_url("").startswith("https://www.shamrockbailbonds.biz/")
    assert normalize_trape_lure_url("javascript:alert(1)").startswith("https://www.shamrockbailbonds.biz/")
    assert normalize_trape_lure_url("https://evil.example/phish") == (
        "https://www.shamrockbailbonds.biz/portal-defendant"
    )
    assert normalize_trape_lure_url("https://www.shamrockbailbonds.biz.evil.com/contact") == (
        "https://www.shamrockbailbonds.biz/portal-defendant"
    )
    assert normalize_trape_lure_url("https://user:pass@www.shamrockbailbonds.biz/contact") == (
        "https://www.shamrockbailbonds.biz/portal-defendant"
    )


def test_dashboard_html_and_js_use_live_200_lure_templates():
    html = (REPO_ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "dashboard" / "sl-osint.js").read_text(encoding="utf-8")

    for dead in (
        "https://shamrockbailbonds.biz/court-notice",
        "https://shamrockbailbonds.biz/client-portal",
        "https://shamrockbailbonds.biz/verify-checkin",
    ):
        assert dead not in html, f"Dead 404 lure URL still in index.html: {dead}"
        assert dead not in js, f"Dead 404 lure URL still in sl-osint.js: {dead}"

    assert "https://www.shamrockbailbonds.biz/portal-defendant" in html
    assert "https://paperwork.shamrockbailbonds.biz/" in html
    assert "https://www.shamrockbailbonds.biz/portal-landing" in html


def test_track_redirect_remaps_existing_legacy_session_and_logs_ip():
    from dashboard.main import trape_lure_redirect

    fake_col = MagicMock()
    fake_col.find_one = AsyncMock(
        return_value={
            "session_id": "sess-legacy-1",
            "lure_url": "https://shamrockbailbonds.biz/court-notice",
        }
    )
    fake_svc = MagicMock()
    fake_svc.update_trape_session = AsyncMock(return_value=True)

    fake_req = MagicMock()
    fake_req.headers = {
        "X-Forwarded-For": "203.0.113.42, 10.0.0.1",
        "User-Agent": "Mozilla/5.0 Test",
    }
    fake_req.client = MagicMock(host="127.0.0.1")

    with patch("dashboard.deps.get_collection", return_value=fake_col), patch(
        "dashboard.services.osint_service.get_osint_service", return_value=fake_svc
    ):
        resp = asyncio.run(trape_lure_redirect(fake_req, "sess-legacy-1"))

    assert resp.status_code == 302
    assert resp.headers["location"] == "https://www.shamrockbailbonds.biz/portal-defendant"
    assert resp.headers["cache-control"] == "no-store"
    fake_svc.update_trape_session.assert_awaited_once()
    call_kwargs = fake_svc.update_trape_session.await_args.kwargs
    assert call_kwargs["session_id"] == "sess-legacy-1"
    assert call_kwargs["data"]["ip_address"] == "203.0.113.42"


def test_geo_public_routes_mounted_at_root_and_return_html_without_crash():
    from dashboard.routers.geo import geo_bp, geo_public_bp

    app = FastAPI()
    app.include_router(geo_bp)
    app.include_router(geo_public_bp)

    # Included routers can stay lazy, so app.routes does not list their paths.
    # Read the route table from the routers themselves.
    paths = set()
    for router in (geo_bp, geo_public_bp):
        for route in router.routes:
            path = getattr(route, "path", None)
            if path:
                paths.add(path)
    assert "/g/{token}" in paths
    assert "/g/{token}/ping" in paths
    assert "/api/geo/link" in paths
    assert "/api/geo/pings/{booking_number}" in paths
    assert "/api/g/{token}" not in paths
    assert "/api/api/geo/pings/{booking_number}" not in paths

    client = TestClient(app)
    r = client.get("/g/test-token-123")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")
    assert "test-token-123" in r.text
    assert "/g/'+token+'/ping" in r.text


def test_geo_capture_rejects_script_tokens_and_offsite_redirects(monkeypatch):
    import asyncio

    from dashboard.routers.geo import _safe_geo_redirect, geo_capture_page

    monkeypatch.setenv("GEO_REDIRECT_URL", "https://evil.example/phish")
    assert _safe_geo_redirect() == "https://www.shamrockbailbonds.biz"
    page = asyncio.run(geo_capture_page("test-token-123"))
    assert page.status_code == 200
    assert "evil.example" not in page.body.decode()
    assert "https://www.shamrockbailbonds.biz" in page.body.decode()
    rejected = asyncio.run(geo_capture_page("</script><script>alert(1)"))
    assert rejected.status_code == 404
    assert "alert" not in rejected.body.decode()
