"""Attribution ROI, intake landing passthrough, and offline ad conversion export tests."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.auth.pin_middleware import _sign_token
from dashboard.main import app as main_app
from dashboard.routers.analytics import analytics_bp
from dashboard.routers.intake import intake_bp
from tests._inmem_mongo import FakeDB


def _seeded_db() -> FakeDB:
    db = FakeDB()
    now = datetime.now(timezone.utc)

    db["intake_queue"].docs.extend([
        {
            "intake_id": "WX-ATTR-1",
            "source": "wix_portal",
            "source_label": "Wix Portal",
            "status": "promoted",
            "created_at": now,
            "updated_at": now,
            "indemnitor": {"firstName": "Alice", "lastName": "Tester", "phone": "2395550101", "email": "alice@example.com"},
            "indemnitor_name": "Alice Tester",
            "indemnitor_phone": "2395550101",
            "indemnitor_email": "alice@example.com",
            "defendant": {"name": "Bob Tester", "county": "Lee", "bookingNumber": "BK-1001"},
            "defendant_name": "Bob Tester",
            "defendant_county": "Lee",
            "defendant_booking_number": "BK-1001",
            "matched_booking_number": "BK-1001",
            "promoted_to_booking": "BK-1001",
            "landing": {
                "utm_source": "google",
                "utm_medium": "cpc",
                "utm_campaign": "lee_bail_search",
                "gclid": "GCLID-LIVE-1001",
                "landing_county": "lee",
                "landing_path": "/florida-bail-bonds/lee",
                "referrer_host": "google.com",
            },
            "_raw": {},
        },
        {
            "intake_id": "WX-ATTR-2",
            "source": "wix_portal",
            "source_label": "Wix Portal",
            "status": "pending",
            "created_at": now,
            "updated_at": now,
            "indemnitor": {"firstName": "Cara", "lastName": "Lead", "phone": "2395550102"},
            "indemnitor_name": "Cara Lead",
            "indemnitor_phone": "2395550102",
            "indemnitor_email": "cara@example.com",
            "defendant": {"name": "Dan Lead", "county": "Collier"},
            "defendant_name": "Dan Lead",
            "defendant_county": "Collier",
            "defendant_booking_number": "",
            "matched_booking_number": "BK-1002",
            "promoted_to_booking": "BK-1002",
            "landing": {
                "utm_source": "facebook",
                "utm_medium": "paid_social",
                "utm_campaign": "collier_retarget",
                "fbclid": "FBCLID-LIVE-2002",
                "landing_county": "collier",
                "referrer_host": "facebook.com",
            },
            "_raw": {},
        },
        {
            "intake_id": "WX-ATTR-3",
            "source": "wix_portal",
            "source_label": "Wix Portal",
            "status": "pending",
            "created_at": now,
            "updated_at": now,
            "indemnitor": {"firstName": "Evan", "lastName": "Open", "phone": "2395550103"},
            "indemnitor_name": "Evan Open",
            "indemnitor_phone": "2395550103",
            "defendant": {"name": "Frank Open", "county": "Lee"},
            "defendant_name": "Frank Open",
            "defendant_county": "Lee",
            "landing": {
                "utm_source": "google",
                "utm_medium": "cpc",
                "utm_campaign": "lee_bail_search",
                "gclid": "=CMD_INJECT_GCLID",
                "landing_county": "lee",
            },
            "_raw": {},
        },
    ])

    db["active_bonds"].docs.extend([
        {
            "bond_case_id": "BC-1001",
            "booking_number": "BK-1001",
            "intake_id": "WX-ATTR-1",
            "county": "Lee",
            "bond_amount": 5000.0,
            "premium": 500.0,
            "total_paid": 500.0,
            "status": "active",
            "created_at": now,
            "landing": {
                "utm_source": "google",
                "utm_medium": "cpc",
                "utm_campaign": "lee_bail_search",
                "gclid": "GCLID-LIVE-1001",
                "landing_county": "lee",
            },
        },
        {
            "bond_case_id": "BC-1002",
            "booking_number": "BK-1002",
            "intake_id": "WX-ATTR-2",
            "county": "Collier",
            "bond_amount": 10000.0,
            "premium": 1000.0,
            "total_paid": 0.0,
            "status": "active",
            "created_at": now,
        },
        {
            "bond_case_id": "BC-1003",
            "booking_number": "BK-1003",
            "intake_id": "WX-ATTR-3",
            "county": "Lee",
            "bond_amount": 2500.0,
            "premium": 250.0,
            "total_paid": 250.0,
            "status": "active",
            "created_at": now,
        },
    ])

    db["payments"].docs.append({
        "bond_id": "BC-1002",
        "booking_number": "BK-1002",
        "amount": 1000.0,
        "status": "completed",
        "timestamp": now,
    })

    return db


def test_intake_queue_process_and_promote_preserve_landing():
    db = FakeDB()
    now = datetime.now(timezone.utc)
    db["arrests"].docs.append({
        "booking_number": "BK-900",
        "full_name": "John Doe",
        "county": "Lee",
        "charges": "PETIT THEFT",
        "bond_amount": 2500.0,
    })
    db["poa_inventory"].docs.append({
        "poa_number": "POA-900",
        "poa_full": "OSI-POA-900",
        "surety_id": "osi",
        "max_bond_value": 50000.0,
        "status": "available",
    })
    db["intake_queue"].docs.append({
        "intake_id": "WX-PROMOTE-1",
        "source": "wix_portal",
        "source_label": "Wix Portal",
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "indemnitor": {"firstName": "Jane", "lastName": "Doe", "phone": "2395550199", "email": "jane@example.com"},
        "indemnitor_name": "Jane Doe",
        "indemnitor_phone": "2395550199",
        "indemnitor_email": "jane@example.com",
        "defendant": {"name": "John Doe", "county": "Lee", "bookingNumber": "BK-900", "bondAmount": "2500", "charges": "PETIT THEFT"},
        "defendant_name": "John Doe",
        "defendant_county": "Lee",
        "defendant_booking_number": "BK-900",
        "matched_booking_number": "BK-900",
        "surety_id": "osi",
        "landing": {
            "utm_source": "google",
            "utm_medium": "cpc",
            "utm_campaign": "swfl_bail",
            "gclid": "GCLID-PROMOTE-900",
            "landing_county": "lee",
        },
        "_raw": {},
    })

    with patch("dashboard.routers.intake.get_collection", side_effect=db.get_collection), \
         patch("dashboard.routers.intake.get_db", return_value=db), \
         patch("dashboard.extensions.get_db", return_value=db), \
         patch("dashboard.routers.events.publish_event", AsyncMock()):
        app = FastAPI()
        app.include_router(intake_bp)
        client = TestClient(app)

        q_resp = client.get("/api/intake/queue?status=all")
        assert q_resp.status_code == 200
        q_item = q_resp.json()["intakes"][0]
        assert q_item["Landing"]["utm_source"] == "google"
        assert q_item["Landing"]["gclid"] == "GCLID-PROMOTE-900"

        p_resp = client.post("/api/intake/WX-PROMOTE-1/process")
        assert p_resp.status_code == 200
        assert p_resp.json()["hydration"]["landing"]["utm_campaign"] == "swfl_bail"

        pr_resp = client.post(
            "/api/intake/WX-PROMOTE-1/promote",
            json={"surety": "osi", "poa_number": "POA-900", "bond_amount": 2500},
        )
        assert pr_resp.status_code == 200, pr_resp.text

    promoted_bond = db["active_bonds"].docs[0]
    assert promoted_bond["landing"]["gclid"] == "GCLID-PROMOTE-900"
    assert promoted_bond["landing"]["utm_source"] == "google"


def test_attribution_roi_and_offline_conversion_exports():
    db = _seeded_db()
    with patch("dashboard.routers.analytics.get_db", return_value=db):
        app = FastAPI()
        app.include_router(analytics_bp)
        client = TestClient(app)

        roi_resp = client.get("/api/analytics/attribution-roi?days=30")
        assert roi_resp.status_code == 200
        roi = roi_resp.json()
        assert roi["success"] is True
        assert roi["summary"]["total_intakes"] == 3
        assert roi["summary"]["written_bonds"] == 3
        assert roi["summary"]["google_click_conversions"] == 2
        assert roi["summary"]["meta_click_conversions"] == 1
        assert roi["summary"]["total_collected"] == 1750.0
        # Zero PII invariant check
        serialized_roi = roi_resp.text
        for pii in ("Alice Tester", "Bob Tester", "2395550101", "alice@example.com", "BK-1001"):
            assert pii not in serialized_roi

        gads_resp = client.get("/api/analytics/offline-conversions?days=30&format=google_ads_csv")
        assert gads_resp.status_code == 200
        assert "text/csv" in gads_resp.headers["content-type"]
        gads_lines = gads_resp.text.strip().splitlines()
        assert gads_lines[0] == "Parameters:TimeZone=America/New_York"
        assert gads_lines[1] == "Google Click ID,Conversion Name,Conversion Time,Conversion Value,Conversion Currency,Order ID"
        assert any("GCLID-LIVE-1001,Bail Bond Written," in line and ",500.00,USD," in line for line in gads_lines)
        # CSV formula injection must be neutralized
        assert any("'=CMD_INJECT_GCLID" in line for line in gads_lines)
        for pii in ("Alice", "Bob", "2395550101", "BK-1001"):
            assert pii not in gads_resp.text

        meta_resp = client.get("/api/analytics/offline-conversions?days=30&format=meta_csv")
        assert meta_resp.status_code == 200
        meta_lines = meta_resp.text.strip().splitlines()
        assert meta_lines[0] == "event_name,event_time,value,currency,fbc,action_source,event_id"
        assert any("Purchase," in line and ",1000.00,USD,fb.1." in line and "FBCLID-LIVE-2002,system_generated," in line for line in meta_lines)
        for pii in ("Cara", "Dan", "2395550102", "BK-1002"):
            assert pii not in meta_resp.text

        bad_fmt = client.get("/api/analytics/offline-conversions?days=30&format=xml")
        assert bad_fmt.status_code == 400


def test_new_analytics_routes_require_staff_auth():
    with patch.dict(os.environ, {"DASHBOARD_PIN": "9999", "SECRET_KEY": "test-secret-not-real"}), \
         patch("dashboard.auth.pin_middleware.DASHBOARD_PIN", "9999"):
        client = TestClient(main_app)
        for path in (
            "/api/analytics/attribution-roi",
            "/api/analytics/offline-conversions",
            "/api/analytics/client-errors",
        ):
            unauth = client.get(path)
            assert unauth.status_code == 401, f"{path} leaked without auth"

        db = _seeded_db()
        token = _sign_token(role="admin", is_admin=True)
        with patch("dashboard.routers.analytics.get_db", return_value=db):
            authed = client.get(
                "/api/analytics/attribution-roi?days=30",
                cookies={"sl_session": token},
            )
            assert authed.status_code == 200
