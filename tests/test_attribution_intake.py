"""Attribution ingestion & PIN portal tracking tests (shamrock-leads)."""
from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dashboard.main import app as main_app
from dashboard.routers.pin_portal import (
    _sanitize_portal_attribution,
    _upsert_deferred_client_intake,
    pin_portal_router,
)
from dashboard.routers.webhooks import webhooks_bp
from dashboard.services import wix_wizard_adapter as wiz
from tests._inmem_mongo import FakeDB

SECRET = "wix-test-secret-not-real"


def test_extract_landing_reads_nested_attribution_and_strips_pii():
    landing = wiz.extract_landing({
        "pageUrl": "https://www.shamrockbailbonds.biz/florida-bail-bonds/lee?secret=1",
        "attribution": {
            "utm_source": "google",
            "utm_medium": "cpc",
            "utm_campaign": "lee_bail_24_7",
            "gclid": "EAIaIQobChMI12345",
            "landing_page": "/florida-bail-bonds/lee",
            "landing_county": "lee",
            "referrer_host": "google.com",
            "email": "leak@example.com",
            "utm_term": "2395550199",
            "utm_content": "123-45-6789",
        },
    })
    assert landing["utm_source"] == "google"
    assert landing["utm_medium"] == "cpc"
    assert landing["utm_campaign"] == "lee_bail_24_7"
    assert landing["gclid"] == "EAIaIQobChMI12345"
    assert landing["landing_path"] == "/florida-bail-bonds/lee"
    assert landing["landing_county"] == "lee"
    assert landing["county_hint"] == "lee"
    assert landing["page"] == "/florida-bail-bonds/lee"
    assert "email" not in landing
    assert "utm_term" not in landing
    assert "utm_content" not in landing


def test_wix_intake_persists_landing_for_wizard_and_legacy_flat():
    db = FakeDB()
    engine = MagicMock()
    engine.match_intake = AsyncMock(return_value={"matched": False, "auto_linked": False, "confidence": 0})
    sched = MagicMock()
    published = []

    async def fake_publish(event_type, payload):
        published.append((event_type, payload))

    with patch.dict(os.environ, {"WIX_WEBHOOK_SECRET": SECRET}), \
         patch("dashboard.routers.webhooks.get_collection", side_effect=db.get_collection), \
         patch("dashboard.routers.intake.get_collection", side_effect=db.get_collection), \
         patch("dashboard.extensions.get_db", return_value=db), \
         patch("dashboard.services.matching_engine.MatchingEngine", return_value=engine), \
         patch("dashboard.services.intake_fanout.schedule_after_save", sched), \
         patch("dashboard.routers.events.publish_event", side_effect=fake_publish):
        app = FastAPI()
        app.include_router(webhooks_bp)
        client = TestClient(app)

        r1 = client.post(
            "/api/webhooks/wix-intake",
            headers={"X-Wix-Webhook-Secret": SECRET},
            json={
                "formType": "defendant",
                "clientNonce": "attr-wiz-1",
                "pageUrl": "https://www.shamrockbailbonds.biz/portal-defendant",
                "attribution": {
                    "utm_source": "google",
                    "utm_medium": "cpc",
                    "utm_campaign": "collier_ads",
                    "gclid": "GCLID_555",
                    "landing_county": "collier",
                },
                "payload": {"defendant": {"firstName": "Jane", "lastName": "Doe"}},
            },
        )
        assert r1.status_code == 201, r1.text

        r2 = client.post(
            "/api/webhooks/wix-intake",
            headers={"X-Wix-Webhook-Secret": SECRET},
            json={
                "DefFirstName": "John",
                "DefLastName": "Smith",
                "attribution": {
                    "utm_source": "facebook",
                    "utm_campaign": "lee_retarget",
                    "fbclid": "FBCLID_777",
                },
            },
        )
        assert r2.status_code == 201, r2.text

    docs = db["intake_queue"].docs
    assert len(docs) == 2
    assert docs[0]["landing"]["utm_source"] == "google"
    assert docs[0]["landing"]["gclid"] == "GCLID_555"
    assert docs[0]["landing"]["county_hint"] == "collier"
    assert docs[1]["landing"]["utm_source"] == "facebook"
    assert docs[1]["landing"]["fbclid"] == "FBCLID_777"
    assert published[0][1]["utm_source"] == "google"
    assert published[0][1]["utm_campaign"] == "collier_ads"


def test_sanitize_portal_attribution_and_send_pin_persistence():
    clean = _sanitize_portal_attribution({
        "utm_source": "google",
        "utm_campaign": "swfl_bail",
        "gclid": "GCLID_PORTAL_1",
        "landing_page": "/florida-bail-bonds/charlotte",
        "landing_county": "charlotte",
        "utm_term": "user@example.com",
        "phone": "2395550199",
    })
    assert clean == {
        "utm_source": "google",
        "utm_campaign": "swfl_bail",
        "gclid": "GCLID_PORTAL_1",
        "landing_path": "/florida-bail-bonds/charlotte",
        "landing_county": "charlotte",
    }

    db = FakeDB()
    main_app.include_router(pin_portal_router)
    client = TestClient(main_app)

    bb_send = AsyncMock(return_value={"sent": True, "channel": "imessage"})
    with patch("dashboard.routers.pin_portal.get_collection", side_effect=db.get_collection), \
         patch("dashboard.services.bb_client.send_message_universal", bb_send):
        r = client.post("/api/portal/send-pin", json={
            "phone": "2395550101",
            "attribution": {
                "utm_source": "google",
                "utm_medium": "cpc",
                "utm_campaign": "pin_test",
                "landing_county": "lee",
                "email": "drop@example.com",
            },
        })
    assert r.status_code == 200, r.text
    [pin_doc] = db["portal_pins"].docs
    assert pin_doc["intake_channel"] == ""
    assert pin_doc["landing"] == {
        "utm_source": "google",
        "utm_medium": "cpc",
        "utm_campaign": "pin_test",
        "landing_county": "lee",
    }


async def _run_deferred_check():
    db = FakeDB()
    session = {
        "session_token": "PORTAL-attr-1",
        "phone": "2395550101",
        "id_scanned_at": "2026-12-07T12:00:00+00:00",
        "landing": {
            "utm_source": "google",
            "utm_campaign": "swfl_bail",
            "landing_county": "lee",
        },
        "id_extracted": {"full_name": "Jamie Client"},
    }
    with patch("dashboard.routers.pin_portal.get_collection", side_effect=db.get_collection):
        intake_id = await _upsert_deferred_client_intake(
            session=session,
            role="indemnitor",
            fields={"indemnitor_name": "Jamie Client"},
            staff_review_acknowledged=True,
        )
    assert intake_id.startswith("WX-")
    [saved] = db["intake_queue"].docs
    assert saved["landing"] == {
        "utm_source": "google",
        "utm_campaign": "swfl_bail",
        "landing_county": "lee",
    }


def test_deferred_client_intake_carries_session_landing():
    import asyncio
    asyncio.run(_run_deferred_check())


def test_portal_ui_includes_sl_portal_attribution_capture():
    main_app.include_router(pin_portal_router)
    client = TestClient(main_app)
    r = client.get("/api/portal/portal-ui")
    assert r.status_code == 200
    assert "sl_portal_attribution" in r.text
    assert "capturePortalAttribution" in r.text
    assert "pinBody.attribution = portalHints.attribution" in r.text
