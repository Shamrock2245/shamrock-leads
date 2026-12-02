"""Contract tests for direct FastAPI Shannon ID photo request & status endpoints."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from dashboard.main import app

client = TestClient(app)


class _FakeCol:
    def __init__(self, doc=None):
        self.doc = doc
        self.updates = []

    async def find_one(self, _q, _proj=None):
        return self.doc

    async def update_one(self, filt, upd, upsert=False):
        self.updates.append((filt, upd, upsert))
        return MagicMock(modified_count=1)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PIN", "synthetic-test-pin-0000")
    monkeypatch.setenv("SECRET_KEY", "synthetic-test-secret-key-not-real")
    monkeypatch.setenv("ELEVENLABS_TOOL_SECRET", "synthetic-el-secret-777")
    monkeypatch.setenv("PAPERWORK_PUBLIC_URL", "https://paperwork.shamrockbailbonds.biz")
    monkeypatch.delenv("GAS_API_KEY", raising=False)
    monkeypatch.delenv("LEADS_INTERNAL_TOKEN", raising=False)


def test_direct_id_endpoints_fail_closed_without_auth():
    r1 = client.post("/api/paperwork/shannon/request-id-photo", json={"method": "upload", "phone": "+12395550100"})
    assert r1.status_code == 401
    r2 = client.post("/api/paperwork/shannon/id-status", json={"case_reference": "SH-1"})
    assert r2.status_code == 401


def test_request_id_photo_mints_token_and_texts_via_bluebubbles(monkeypatch):
    col = _FakeCol()
    sent = {}

    async def fake_send(phone, sms):
        sent["phone"] = phone
        sent["sms"] = sms
        return {"success": True, "sent": True, "rail": "bluebubbles"}

    monkeypatch.setattr("dashboard.routers.shannon_id.get_collection", lambda _n: col)
    monkeypatch.setattr("dashboard.services.bb_client.send_shannon_voice_text", fake_send)

    resp = client.post(
        "/api/paperwork/shannon/request-id-photo",
        headers={"X-API-Key": "synthetic-el-secret-777"},
        json={
            "method": "upload",
            "caller_role": "indemnitor",
            "phone": "+12395550199",
            "caller_name": "Jane Cosigner",
            "defendant_name": "John Doe",
            "case_reference": "CA1234567890abcdef1234567890abcdef",  # CallSid must be rewritten
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["status"] == "sent"
    assert data["sent_text"] is True
    assert data["case_reference"].startswith("SH-")
    assert not data["case_reference"].startswith("CA")
    assert data["upload_url"].startswith("https://paperwork.shamrockbailbonds.biz/paperwork/shannon/id/")
    assert sent["phone"] == "+12395550199"
    assert data["upload_url"] in sent["sms"]
    assert col.updates


def test_request_id_photo_blocks_jail_email_and_727_phone(monkeypatch):
    col = _FakeCol()
    monkeypatch.setattr("dashboard.routers.shannon_id.get_collection", lambda _n: col)

    r_jail = client.post(
        "/api/paperwork/shannon/request-id-photo",
        headers={"X-API-Key": "synthetic-el-secret-777"},
        json={"method": "email", "caller_role": "defendant", "email": "booking@leecountyjail.com"},
    )
    assert r_jail.status_code == 200
    assert r_jail.json()["status"] == "error"

    r_jail2 = client.post(
        "/api/paperwork/shannon/request-id-photo",
        headers={"X-API-Key": "synthetic-el-secret-777"},
        json={"method": "email", "caller_role": "indemnitor", "email": "inmate@sheriff.gov"},
    )
    assert r_jail2.status_code == 200
    assert r_jail2.json()["status"] == "error"

    r_727 = client.post(
        "/api/paperwork/shannon/request-id-photo",
        headers={"X-API-Key": "synthetic-el-secret-777"},
        json={"method": "upload", "caller_role": "indemnitor", "phone": "+17272952245"},
    )
    assert r_727.status_code == 200
    assert r_727.json()["sent_text"] is False
    assert r_727.json()["error"] == "shannon_public_line_blocked"


def test_id_status_accepts_elevenlabs_secret_and_returns_message(monkeypatch):
    col = _FakeCol(
        doc={
            "packet_id": "SH-TEST-1",
            "id_photos": {"govt_id_front": {"filename": "front.jpg"}},
            "id_ocr_fields": {"indemnitor_name": "Brendan O'Neal", "indemnitor_city": "Fort Myers"},
            "id_ocr_name_source": "confirmed",
        }
    )
    monkeypatch.setattr("dashboard.routers.shannon_id.get_collection", lambda _n: col)

    resp = client.post(
        "/api/paperwork/shannon/id-status",
        headers={"X-API-Key": "synthetic-el-secret-777"},
        json={"case_reference": "SH-TEST-1"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["status"] == "received"
    assert data["received"] is True
    assert data["case_reference"] == "SH-TEST-1"
    assert "Brendan O'Neal" in data["message"]
