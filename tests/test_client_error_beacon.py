"""Zero-PII client-side error beacon and CRM summary tests."""
from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from dashboard.auth.pin_middleware import _sign_token
from dashboard.main import app as main_app
from dashboard.services.client_error_monitor import reset_rate_limiters
from tests._inmem_mongo import FakeDB


def test_client_error_beacon_public_cors_scrubs_pii_and_throttles_slack():
    reset_rate_limiters()
    db = FakeDB()
    slack_calls = []

    class _FakeResp:
        status_code = 200

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            slack_calls.append((url, json))
            return _FakeResp()

    with patch.dict(
        os.environ,
        {
            "ENV": "test",
            "DASHBOARD_PIN": "9999",
            "SECRET_KEY": "test-secret-not-real",
            "SLACK_WEBHOOK_ERRORS": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    ), \
         patch("dashboard.auth.pin_middleware.DASHBOARD_PIN", "9999"), \
         patch("dashboard.routers.pin_portal.get_collection", side_effect=db.get_collection), \
         patch("dashboard.services.client_error_monitor.httpx.AsyncClient", _FakeAsyncClient):
        client = TestClient(main_app)

        # Preflight CORS check for Netlify embed origin
        opt = client.options(
            "/api/portal/client-error",
            headers={
                "Origin": "https://shamrock-embeds.netlify.app",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert opt.status_code == 204
        assert opt.headers.get("access-control-allow-origin") == "https://shamrock-embeds.netlify.app"
        assert "access-control-allow-credentials" not in opt.headers

        # Disallowed origin is rejected fail-closed
        bad_origin = client.post(
            "/api/portal/client-error",
            headers={"Origin": "https://evil-site.example"},
            json={"surface": "pin_portal", "message": "boom"},
        )
        assert bad_origin.status_code == 403

        # Oversize payload (>4KB) rejected
        big = client.post(
            "/api/portal/client-error",
            headers={"Origin": "https://shamrock-embeds.netlify.app"},
            content=b'{"message":"' + (b"x" * 5000) + b'"}',
        )
        assert big.status_code == 413

        # Invalid JSON rejected
        bad_json = client.post(
            "/api/portal/client-error",
            headers={"Origin": "https://shamrock-embeds.netlify.app"},
            content=b"{not-json",
        )
        assert bad_json.status_code == 400

        # Public POST via sendBeacon text/plain with PII + secret query tokens
        r1 = client.post(
            "/api/portal/client-error",
            headers={
                "Origin": "https://paperwork.shamrockbailbonds.biz",
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1",
                "Content-Type": "text/plain;charset=UTF-8",
            },
            content=(
                '{"surface":"pin_portal","error_type":"camera_error",'
                '"message":"Camera failed for jane@example.com phone 239-555-0199 ssn 123-45-6789 at https://paperwork.shamrockbailbonds.biz/?ht=secret123&phone=2395550199",'
                '"source_file":"https://paperwork.shamrockbailbonds.biz/app.js?token=abc",'
                '"lineno":42,"path":"/portal-ui?ht=secret123"}'
            ),
        )
        assert r1.status_code == 202, r1.text
        assert r1.json()["ok"] is True
        assert r1.headers.get("access-control-allow-origin") == "https://paperwork.shamrockbailbonds.biz"
        assert "access-control-allow-credentials" not in r1.headers

        # Second identical critical error within 15m should persist but throttle Slack
        r2 = client.post(
            "/api/portal/client-error",
            headers={"Origin": "https://paperwork.shamrockbailbonds.biz"},
            json={
                "surface": "pin_portal",
                "error_type": "camera_error",
                "message": "Camera failed for jane@example.com phone 239-555-0199 ssn 123-45-6789 at https://paperwork.shamrockbailbonds.biz/?ht=secret123&phone=2395550199",
                "source_file": "https://paperwork.shamrockbailbonds.biz/app.js?token=abc",
                "lineno": 42,
                "path": "/portal-ui?ht=secret123",
            },
        )
        assert r2.status_code == 202

        docs = db["error_log"].docs
        assert len(docs) == 2
        stored = docs[0]
        assert stored["source"] == "client.pin_portal"
        assert stored["context"]["ua_family"] == "iOS Safari"
        assert stored["context"]["path"] == "/portal-ui"
        assert "jane@example.com" not in stored["message"]
        assert "239-555-0199" not in stored["message"]
        assert "123-45-6789" not in stored["message"]
        assert "secret123" not in stored["message"]
        assert "?token=" not in stored["context"]["source_file"]
        assert len(slack_calls) == 1
        assert "secret123" not in slack_calls[0][1]["text"]

        # Staff analytics summary returns sanitized counts
        token = _sign_token(role="admin", is_admin=True)
        with patch("dashboard.routers.analytics.get_db", return_value=db):
            sum_resp = client.get("/api/analytics/client-errors?days=7", cookies={"sl_session": token})
            assert sum_resp.status_code == 200
            body = sum_resp.json()
            assert body["total_errors"] == 2
            assert body["by_surface"]["pin_portal"] == 2
            assert body["top_errors"][0]["count"] == 2


def test_client_error_rate_limit_enforced():
    reset_rate_limiters()
    db = FakeDB()
    with patch.dict(os.environ, {"ENV": "test", "DASHBOARD_PIN": "9999", "SECRET_KEY": "test-secret"}), \
         patch("dashboard.routers.pin_portal.get_collection", side_effect=db.get_collection):
        client = TestClient(main_app)
        for i in range(20):
            resp = client.post(
                "/api/portal/client-error",
                headers={"X-Forwarded-For": "203.0.113.77"},
                json={"surface": "embed_bail_school", "error_type": "onerror", "message": f"Err {i}"},
            )
            assert resp.status_code == 202
        limited = client.post(
            "/api/portal/client-error",
            headers={"X-Forwarded-For": "203.0.113.77"},
            json={"surface": "embed_bail_school", "error_type": "onerror", "message": "Err 21"},
        )
        assert limited.status_code == 429


def test_portal_ui_includes_client_error_beacon():
    client = TestClient(main_app)
    resp = client.get("/paperwork")
    assert resp.status_code == 200
    assert "/api/portal/client-error" in resp.text
    assert "__slReportClientError" in resp.text
