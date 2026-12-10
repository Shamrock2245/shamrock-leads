"""Tests for unified staff lead alerts (9365/7008/0178) & hardened Shannon voice tools."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from dashboard.main import app
from dashboard.services import intake_fanout as fo
from dashboard.services import staff_lead_alerts as sla
from tests._inmem_mongo import FakeDB

client = TestClient(app)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def fake_db():
    db = FakeDB()
    with patch("dashboard.extensions.get_collection", side_effect=db.get_collection):
        yield db


def test_default_staff_alert_phones_include_9365_7008_0178(fake_db, monkeypatch):
    monkeypatch.delenv("STAFF_LEAD_ALERT_PHONES", raising=False)
    phones = _run(sla.get_staff_lead_alert_phones())
    assert phones == ["+12397849365", "+12393197008", "+12399550178"]


def test_set_staff_phones_rejects_empty_shannon_and_keeps_valid(fake_db):
    empty = _run(sla.set_staff_lead_alert_phones([]))
    assert empty["success"] is False
    blocked = _run(sla.set_staff_lead_alert_phones(["727-295-2245"]))
    assert blocked["success"] is False
    assert blocked["error"] == "no_valid_staff_phones"
    saved = _run(sla.set_staff_lead_alert_phones(["(239) 784-9365", "7272952245"]))
    assert saved["success"] is True
    assert saved["phones"] == ["+12397849365"]


def test_lead_alert_test_is_admin_gated_and_ignores_body_destination():
    from dashboard.routers.notifications import reset_lead_test_cooldown, test_staff_alert

    reset_lead_test_cooldown()
    calls = []

    async def _fake_send(message, **kwargs):
        calls.append((message, kwargs))
        return {"success": True, "sent": 1, "total": 1, "channels": {"9365": "bluebubbles"}}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/notifications/staff-alert-test",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
    }

    async def _receive():
        return {
            "type": "http.request",
            "body": b'{"phones":["+15555550199"],"to":"+15555550199"}',
            "more_body": False,
        }

    request = Request(scope, _receive)
    denied = _run(test_staff_alert(request))
    assert denied.status_code == 403
    assert calls == []

    audit = MagicMock()
    audit.insert_one = AsyncMock()
    with patch("dashboard.auth.pin_middleware.session_is_god_admin", return_value=True), patch(
        "dashboard.auth.pin_middleware.get_session_from_request",
        return_value={"auth": True, "role": "god_admin", "email": "owner@shamrockbailbonds.biz"},
    ), patch(
        "dashboard.services.staff_lead_alerts.get_staff_lead_alert_phones",
        new=AsyncMock(return_value=["+12397849365"]),
    ), patch(
        "dashboard.services.staff_lead_alerts.send_staff_lead_alert",
        side_effect=_fake_send,
    ), patch(
        "dashboard.routers.notifications.get_collection",
        return_value=audit,
    ):
        ok = _run(test_staff_alert(request))
        again = _run(test_staff_alert(request))

    assert getattr(ok, "status_code", 200) == 200
    assert calls and calls[0][1] == {}
    assert "5550199" not in calls[0][0]
    assert again.status_code == 429
    assert len(calls) == 1
    audit.insert_one.assert_awaited()


def test_normalize_blocks_shannon_727_line():
    assert sla.normalize_staff_phone("727-295-2245") == ""
    assert sla.normalize_staff_phone("+17272952245") == ""
    assert sla.normalize_staff_phone("(239) 784-9365") == "+12397849365"
    assert sla.normalize_staff_phone("239-319-7008") == "+12393197008"
    assert sla.normalize_staff_phone("239.955.0178") == "+12399550178"


def test_send_staff_alert_uses_bluebubbles_primary_and_twilio_fallback(fake_db, monkeypatch):
    monkeypatch.delenv("STAFF_LEAD_ALERTS_DISABLED", raising=False)
    monkeypatch.setenv("STAFF_ALERT_TWILIO_FALLBACK", "1")

    bb_calls = []

    async def fake_bb(phone, message):
        bb_calls.append(phone)
        if phone.endswith("9365"):
            return {"success": True, "status": 200}
        return {"success": False, "error": "bb_offline"}

    tw_calls = []

    class FakeTwilio:
        def _is_configured(self):
            return True

        async def send_sms(self, to, body):
            tw_calls.append(to)
            return {"sid": "SM_TEST"}

    with patch("dashboard.services.bb_client.send_imessage", side_effect=fake_bb), \
         patch("dashboard.services.twilio_service.TwilioService", return_value=FakeTwilio()):
        res = _run(sla.send_staff_lead_alert("New lead alert"))

    assert res["success"] is True
    assert res["sent"] == 3
    assert res["channels"] == {
        "9365": "bluebubbles",
        "7008": "twilio_fallback",
        "0178": "twilio_fallback",
    }
    assert set(bb_calls) == {"+12397849365", "+12393197008", "+12399550178"}
    assert set(tw_calls) == {"+12393197008", "+12399550178"}


def test_format_intake_staff_alert_strips_sensitive_pii_and_includes_referral():
    doc = {
        "intake_id": "WX-999",
        "source": "wix_webhook",
        "source_detail": "wix_contact_form",
        "form_type": "contact_inquiry",
        "defendant_name": "John Doe",
        "defendant_county": "Lee",
        "indemnitor_name": "Jane Doe",
        "indemnitor_phone": "2395551212",
        "indemnitor": {"ssn": "123-45-6789", "dob": "01/01/1980", "dl": "D999999"},
        "landing": {"utm_source": "google", "utm_medium": "cpc", "utm_campaign": "lee_bail"},
    }
    msg = sla.format_intake_staff_alert(doc)
    assert "Website Contact Form" in msg
    assert "John Doe" in msg
    assert "(239) 555-1212" in msg
    assert "google/cpc · lee_bail" in msg
    for secret in ("123-45-6789", "01/01/1980", "D999999"):
        assert secret not in msg


def test_enqueue_staff_event_deduplicates_in_outbox(fake_db):
    send_mock = AsyncMock(return_value={"success": True, "sent": 3, "total": 3, "errors": []})
    with patch.object(sla, "send_staff_lead_alert", send_mock):
        out1 = _run(sla.enqueue_and_send_staff_event("docuseal_signed:PKT-1", "Signed!"))
        out2 = _run(sla.enqueue_and_send_staff_event("docuseal_signed:PKT-1", "Signed!"))
    assert out1 == {"staff_sms": "sent"}
    assert out2 == {}
    send_mock.assert_awaited_once()


def test_voice_lookup_handles_spanish_accents_and_existing_submission(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_TOOL_SECRET", "voice-test-secret")
    from dashboard.routers import shannon_voice_lookup as svl

    assert svl._name_tokens("Yudier Gómez Blanco") == ["Yudier", "Gomez", "Blanco"]
    assert svl._name_tokens("Mayela Sánchez Hernández") == ["Mayela", "Sanchez", "Hernandez"]

    class _FakeCursor:
        def __init__(self, rows):
            self._rows = list(rows)
        def sort(self, *_a, **_k):
            return self
        def limit(self, n):
            self._rows = self._rows[:n]
            return self
        async def to_list(self, length=None):
            return self._rows

    class _FakeCol:
        def __init__(self, rows=None, one=None):
            self._rows = rows or []
            self._one = one
        def find(self, _q, _p=None):
            return _FakeCursor(self._rows)
        async def find_one(self, _q, _p=None):
            return self._one

    cols = {
        "arrests": _FakeCol(rows=[{
            "full_name": "GOMEZ BLANCO, YUDIER",
            "booking_number": "HCSO26JBN000835",
            "county": "Hamilton",
            "state": "FL",
            "custody_status": "In Custody",
            "bond_amount": None,
            "charges": ["OUT OF COUNTY WARRANT"],
        }]),
        "active_bonds": _FakeCol(one=None),
        "court_reminders": _FakeCol(one=None),
        "intake_queue": _FakeCol(one={
            "intake_id": "WX-YUDIER1",
            "status": "pending",
            "source": "wix_portal",
        }),
        "paperwork_packets": _FakeCol(one={
            "packet_id": "PKT-YUDIER1",
            "status": "draft",
            "shannon_id_received_at": "2026-11-25T17:00:00Z",
        }),
    }
    monkeypatch.setattr(svl, "get_collection", lambda name: cols.get(name, _FakeCol()))

    resp = client.post(
        "/api/paperwork/shannon/inmate-status",
        headers={"X-API-Key": "voice-test-secret"},
        json={"defendant_name": "Yudier Gómez Blanco", "county": "Hamilton", "state": "FL"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["found"] is True
    assert data["existing_submission"]["intake_on_file"] is True
    assert data["existing_submission"]["id_photo_on_file"] is True
    assert "already on file" in data["message"].lower()
    assert "online feed does not show a published dollar bond amount" in data["message"].lower()


def test_fast_shannon_calculate_premium_and_notify_bondsman(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_TOOL_SECRET", "voice-test-secret")
    resp = client.post(
        "/api/paperwork/shannon/calculate-premium",
        headers={"X-API-Key": "voice-test-secret"},
        json={"bail_amount": "7500", "county": "Hamilton"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["premium"] == 750.0
    assert body["transfer_fee"] == 100.0
    assert body["total_due"] == 850.0

    # Notify bondsman persists intake + schedules staff alert + returns 239-332-2245
    db = FakeDB()
    scheduled_events = []
    with patch("dashboard.extensions.get_collection", side_effect=db.get_collection), \
         patch("dashboard.routers.intake.get_collection", side_effect=db.get_collection), \
         patch("dashboard.routers.shannon_voice_lookup.get_collection", side_effect=db.get_collection), \
         patch.object(fo, "schedule_after_save", MagicMock()), \
         patch.object(sla, "schedule_staff_event_alert", side_effect=lambda k, m: scheduled_events.append((k, m))):
        nresp = client.post(
            "/api/paperwork/shannon/notify-bondsman",
            headers={"X-API-Key": "voice-test-secret"},
            json={
                "caller_name": "Maria Lopez",
                "caller_phone": "7865550199",
                "defendant_name": "Yudier Gomez Blanco",
                "county": "Hamilton",
                "bond_amount": "7500",
            },
        )
    assert nresp.status_code == 200
    nb = nresp.json()
    assert nb["success"] is True
    assert "239-332-2245" in nb["message"]
    assert len(scheduled_events) == 1
    assert "Yudier Gomez Blanco" in scheduled_events[0][1]
    assert "(786) 555-0199" in scheduled_events[0][1]


def test_crm_staff_tab_wires_lead_alert_phones_settings_card():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html_src = (root / "dashboard" / "index.html").read_text(encoding="utf-8")
    js_src = (root / "dashboard" / "sl-staff.js").read_text(encoding="utf-8")

    assert 'id="staffLeadAlertPhones"' in html_src
    assert "SLStaff.saveLeadAlertPhones()" in html_src
    assert "SLStaff.testLeadAlert()" in html_src
    assert "SLStaff.loadLeadAlertPhones()" in html_src
    assert "/api/notifications/staff-alert-phones" in js_src
    assert "/api/notifications/staff-alert-test" in js_src
    assert "loadLeadAlertPhones" in js_src
    assert "saveLeadAlertPhones" in js_src
    assert "testLeadAlert" in js_src
