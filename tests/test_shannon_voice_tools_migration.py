"""Unit tests for the 9 migrated ElevenLabs voice tools on Hetzner FastAPI.

Covers:
  - Fail-closed 401 auth on every route
  - /transfer-to-bondsman (Twilio redirect, loop guard, staff alert, fallback)
  - /check-client-account (active bond + court + balance + discharge + ambiguity + PII)
  - /save-paperwork-answers (incremental non-wiping upsert + intake sync + CallSid guard)
  - /email-paperwork (jail email block, DocuSeal + Gmail + BlueBubbles + staff alert)
  - /schedule-office-visit (1528 Broadway directions text + audit + staff alert)
  - /send-payment-link (SwipeSimple link via BlueBubbles, blocks 727)
  - /send-directions (office, jail, courthouse, verbal fallback)
  - /send-sms (BlueBubbles only, blocks 727)
  - /caller-history (MongoDB + Mem0 returning caller summary)
"""
from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.requests import Request


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = list(rows)

    def sort(self, *_args, **_kwargs):
        return self

    def limit(self, n: int):
        self._rows = self._rows[:n]
        return self

    async def to_list(self, length: int = 100):
        return list(self._rows[:length])


class _FakeCollection:
    def __init__(self, docs: list[dict[str, Any]] | None = None):
        self.docs: list[dict[str, Any]] = list(docs or [])
        self.inserted: list[dict[str, Any]] = []
        self.updates: list[tuple[dict[str, Any], dict[str, Any], bool]] = []

    def _matches(self, doc: dict[str, Any], flt: dict[str, Any]) -> bool:
        import re

        if not flt:
            return True
        for k, v in flt.items():
            if k == "$and":
                if not all(self._matches(doc, sub) for sub in v):
                    return False
            elif k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif isinstance(v, dict) and "$regex" in v:
                flags = re.I if "i" in str(v.get("$options") or "") else 0
                if not re.search(v["$regex"], str(doc.get(k) or ""), flags):
                    return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    def find(self, flt: dict[str, Any] | None = None, _proj=None):
        matched = [dict(d) for d in self.docs if self._matches(d, flt or {})]
        return _FakeCursor(matched)

    async def find_one(self, flt: dict[str, Any] | None = None, _proj=None):
        for d in self.docs:
            if self._matches(d, flt or {}):
                return dict(d)
        return None

    async def insert_one(self, doc: dict[str, Any]):
        self.inserted.append(dict(doc))
        self.docs.append(dict(doc))
        return MagicMock(inserted_id="fake_id")

    async def update_one(self, flt: dict[str, Any], update: dict[str, Any], upsert: bool = False):
        self.updates.append((flt, update, upsert))
        for d in self.docs:
            if self._matches(d, flt):
                for k, v in (update.get("$set") or {}).items():
                    d[k] = v
                return MagicMock(matched_count=1)
        if upsert:
            new_doc = {}
            for k, v in (update.get("$setOnInsert") or {}).items():
                new_doc[k] = v
            for k, v in (update.get("$set") or {}).items():
                new_doc[k] = v
            self.docs.append(new_doc)
        return MagicMock(matched_count=0)


class _FakeDB:
    def __init__(self, initial: dict[str, list[dict[str, Any]]] | None = None):
        self.cols: dict[str, _FakeCollection] = {
            name: _FakeCollection(rows) for name, rows in (initial or {}).items()
        }

    def get_collection(self, name: str) -> _FakeCollection:
        if name not in self.cols:
            self.cols[name] = _FakeCollection()
        return self.cols[name]


def _make_request(
    path: str,
    body: dict[str, Any] | None = None,
    *,
    api_key: str = "test-secret",
) -> Request:
    raw = json.dumps(body or {}).encode("utf-8")
    headers = [(b"content-type", b"application/json")]
    if api_key:
        headers.append((b"x-api-key", api_key.encode("utf-8")))

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "query_string": b"",
        "headers": headers,
    }
    return Request(scope, receive)


@pytest.fixture(autouse=True)
def _set_voice_secret(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_TOOL_SECRET", "test-secret")
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)


def test_all_migrated_routes_fail_closed_without_auth():
    from dashboard.routers import shannon_voice_tools as svt

    handlers = [
        svt.shannon_transfer_to_bondsman,
        svt.shannon_check_client_account,
        svt.shannon_save_paperwork_answers,
        svt.shannon_email_paperwork_tool,
        svt.shannon_schedule_office_visit,
        svt.shannon_send_payment_link,
        svt.shannon_send_directions,
        svt.shannon_send_sms,
        svt.shannon_caller_history,
    ]
    for fn in handlers:
        req = _make_request("/api/paperwork/shannon/test", {}, api_key="")
        resp = asyncio.run(fn(req))
        assert resp.status_code == 401, f"{fn.__name__} must reject unauthenticated calls"


def test_transfer_to_bondsman_redirects_twilio_and_alerts_staff(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "fake-twilio-sid")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "fake-token")

    fake_alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "dashboard.services.staff_lead_alerts.schedule_staff_event_alert",
        lambda key, msg: fake_alerts.append((key, msg)),
    )

    with patch.object(
        svt,
        "_twilio_redirect_call",
        new=AsyncMock(return_value=(True, "CA11111111111111111111111111111111", "")),
    ):
        req = _make_request(
            "/api/paperwork/shannon/transfer-to-bondsman",
            {
                "caller_phone": "+12395550199",
                "defendant_name": "Carlos Perez",
                "county": "Lee",
                "reason": "Wants live bondsman",
                "call_sid": "CA11111111111111111111111111111111",
            },
        )
        resp = asyncio.run(svt.shannon_transfer_to_bondsman(req))
        data = json.loads(resp.body.decode())

    assert resp.status_code == 200
    assert data["success"] is True
    assert data["transferred"] is True
    assert data["status"] == "transferring"
    assert "239-332-2245" in data["message"]
    assert len(fake_alerts) == 1
    assert "LIVE TRANSFER REQUESTED" in fake_alerts[0][1]
    assert len(db.get_collection("audit_events").inserted) == 1


def test_transfer_fallback_when_twilio_unconfigured(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)
    monkeypatch.setattr(
        "dashboard.services.staff_lead_alerts.schedule_staff_event_alert",
        lambda *_a, **_kw: None,
    )
    req = _make_request(
        "/api/paperwork/shannon/transfer-to-bondsman",
        {"caller_phone": "2395550144", "reason": "Speak with agent"},
    )
    resp = asyncio.run(svt.shannon_transfer_to_bondsman(req))
    data = json.loads(resp.body.decode())
    assert data["success"] is True
    assert data["transferred"] is False
    assert data["status"] == "callback_fallback"
    assert "239-332-2245" in data["message"]


def test_check_client_account_returns_non_pii_summary_and_handles_ambiguity(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB(
        {
            "active_bonds": [
                {
                    "bond_case_id": "BC-1",
                    "defendant_name": "Maria Gomez",
                    "county": "Lee",
                    "case_number": "26-CF-001122",
                    "status": "active",
                    "bond_amount": 5000,
                    "indemnitor_phone": "+12395550188",
                    "indemnitor_ssn": "999-99-9999",
                },
                {
                    "bond_case_id": "BC-2",
                    "defendant_name": "Maria Gonzalez",
                    "county": "Collier",
                    "case_number": "26-MM-009988",
                    "status": "active",
                    "bond_amount": 1500,
                },
            ],
            "court_reminders": [
                {
                    "case_number": "26-CF-001122",
                    "court_date": "2026-12-20",
                    "court_time": "8:30 AM",
                    "court_location": "Lee County Justice Center",
                }
            ],
            "payment_plans": [
                {
                    "bond_case_id": "BC-1",
                    "balance_remaining": 250.0,
                    "next_due_date": "2026-12-15",
                }
            ],
            "payments": [{"bond_case_id": "BC-1", "amount": 250.0, "status": "approved"}],
            "discharge_queue": [],
        }
    )
    monkeypatch.setattr(svt, "get_collection", db.get_collection)

    # Exact account lookup (accent-folded!)
    req = _make_request(
        "/api/paperwork/shannon/check-client-account",
        {"defendant_name": "María Gómez"},
    )
    resp = asyncio.run(svt.shannon_check_client_account(req))
    data = json.loads(resp.body.decode())
    assert data["success"] is True
    assert data["found"] is True
    assert data["account"]["case_number"] == "26-CF-001122"
    assert data["account"]["balance_due"] == 250.0
    assert data["account"]["total_paid"] == 250.0
    assert "2026-12-20" in data["account"]["next_court_date"]
    assert "999-99-9999" not in resp.body.decode()
    assert "5550188" not in resp.body.decode()

    # Ambiguity fail-closed when 2 distinct people share the same query
    req_amb = _make_request(
        "/api/paperwork/shannon/check-client-account",
        {"defendant_name": "Maria Go"},
    )
    resp_amb = asyncio.run(svt.shannon_check_client_account(req_amb))
    amb = json.loads(resp_amb.body.decode())
    assert amb["found"] is False
    assert amb["ambiguous"] is True


def test_save_paperwork_answers_merges_without_wiping_and_rejects_call_sid(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)
    monkeypatch.setattr(
        "dashboard.services.intake_fanout.schedule_after_save",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "dashboard.routers.intake.get_collection",
        db.get_collection,
        raising=False,
    )

    req1 = _make_request(
        "/api/paperwork/shannon/save-paperwork-answers",
        {
            "case_reference": "CA99999999999999999999999999999999",  # Must NOT become packet_id!
            "caller_phone": "2395550111",
            "defendant_name": "John Smith",
            "indemnitor_name": "Jane Smith",
            "county": "Lee",
            "section": "identity",
        },
    )
    resp1 = asyncio.run(svt.shannon_save_paperwork_answers(req1))
    d1 = json.loads(resp1.body.decode())
    assert d1["success"] is True
    assert d1["packet_id"].startswith("SH-2395550111-")
    assert not d1["packet_id"].startswith("CA")

    # Partial follow-up save with empty defendant_name must NOT wipe defendant_name
    req2 = _make_request(
        "/api/paperwork/shannon/save-paperwork-answers",
        {
            "case_reference": d1["packet_id"],
            "defendant_name": "",
            "employer_name": "Acme Roofing",
            "section": "employment",
        },
    )
    resp2 = asyncio.run(svt.shannon_save_paperwork_answers(req2))
    d2 = json.loads(resp2.body.decode())
    assert d2["success"] is True
    stored = db.get_collection("paperwork_packets").docs[0]
    assert stored["defendant_name"] == "John Smith"
    assert stored["employer_name"] == "Acme Roofing"
    assert stored["indemnitor_employer"] == "Acme Roofing"


def test_email_paperwork_blocks_jail_email_and_sends_gmail_bb_and_staff_alert(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)

    # 1. Jail email blocked
    req_jail = _make_request(
        "/api/paperwork/shannon/email-paperwork",
        {
            "indemnitor_email": "inmates@leecountysheriff.org",
            "defendant_name": "John Doe",
        },
    )
    resp_jail = asyncio.run(svt.shannon_email_paperwork_tool(req_jail))
    assert json.loads(resp_jail.body.decode())["success"] is False

    # 2. Valid indemnitor: DocuSeal + Gmail + BlueBubbles + Staff Alert
    fake_alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "dashboard.services.staff_lead_alerts.schedule_staff_event_alert",
        lambda key, msg: fake_alerts.append((key, msg)),
    )

    fake_gmail = MagicMock()
    fake_gmail.send_email.return_value = {"success": True, "id": "msg_123", "error": None}

    packet_mock = AsyncMock(
        return_value=(
            {
                "success": True,
                "packet_id": "SH-TEST-1",
                "submission_id": 42,
                "indemnitor_sign_url": "https://sign.shamrockbailbonds.biz/s/abc",
                "payment_link": "https://swipesimple.com/links/lnk_test",
                "portal_url": "https://paperwork.shamrockbailbonds.biz",
                "surety_id": "osi",
                "pending_staff_match": True,
            },
            200,
        )
    )
    with patch(
        "dashboard.routers.paperwork.create_shannon_docuseal_packet",
        new=packet_mock,
    ), patch(
        "dashboard.services.gmail_reader.GmailReaderService",
        return_value=fake_gmail,
    ), patch.object(
        svt,
        "_send_bounded_bb_text",
        new=AsyncMock(return_value=(True, "")),
    ):
        req_ok = _make_request(
            "/api/paperwork/shannon/email-paperwork",
            {
                "case_reference": "SH-TEST-1",
                "defendant_name": "John Doe",
                "indemnitor_name": "Jane Doe",
                "indemnitor_email": "jane@example.com",
                "indemnitor_phone": "2395550177",
                "county": "Lee",
            },
        )
        resp_ok = asyncio.run(svt.shannon_email_paperwork_tool(req_ok))
        data_ok = json.loads(resp_ok.body.decode())

    assert data_ok["success"] is True
    assert data_ok["emailed"] is True
    assert data_ok["texted"] is True
    assert data_ok["status"] == "sent"
    assert packet_mock.await_args.kwargs.get("skip_bond_binding") is True
    fake_gmail.send_email.assert_called_once()
    assert len(fake_alerts) == 1
    assert "DOCUSEAL PACKET SENT" in fake_alerts[0][1]


def test_email_paperwork_refuses_bound_packet_and_defendant_email():
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    same = _make_request(
        "/api/paperwork/shannon/email-paperwork",
        {
            "indemnitor_email": "same@example.com",
            "defendant_email": "same@example.com",
            "defendant_name": "John Doe",
        },
    )
    with patch.object(svt, "get_collection", db.get_collection):
        refused = json.loads(asyncio.run(svt.shannon_email_paperwork_tool(same)).body.decode())
    assert refused["success"] is False
    assert refused["error"] == "signer_is_defendant"

    bound = AsyncMock(
        return_value=(
            {
                "success": True,
                "packet_id": "SH-BOUND",
                "pending_staff_match": False,
                "indemnitor_sign_url": "https://sign.shamrockbailbonds.biz/s/abc",
            },
            200,
        )
    )
    with patch.object(svt, "get_collection", db.get_collection), patch(
        "dashboard.routers.paperwork.create_shannon_docuseal_packet", new=bound
    ), patch(
        "dashboard.services.gmail_reader.GmailReaderService"
    ) as gmail:
        resp = asyncio.run(
            svt.shannon_email_paperwork_tool(
                _make_request(
                    "/api/paperwork/shannon/email-paperwork",
                    {
                        "indemnitor_email": "jane@example.com",
                        "indemnitor_name": "Jane Doe",
                        "defendant_name": "John Doe",
                    },
                )
            )
        )
    body = json.loads(resp.body.decode())
    assert body["success"] is False
    assert body["error"] == "staff_match_required"
    gmail.assert_not_called()


def test_unapproved_voice_link_is_not_texted():
    from dashboard.routers import shannon_voice_tools as svt

    req = _make_request(
        "/api/paperwork/shannon/send-sms",
        {"to_phone": "2395550199", "message": "Pay here https://evil.example/pay"},
    )
    with patch(
        "dashboard.services.bb_client.send_shannon_voice_text", new=AsyncMock()
    ) as mock_bb:
        resp = asyncio.run(svt.shannon_send_sms(req))
    data = json.loads(resp.body.decode())
    assert data["success"] is False
    assert data["error"] == "unapproved_link"
    mock_bb.assert_not_awaited()


def test_arrest_lookup_fails_closed_on_ambiguous_name_or_booking():
    from dashboard.routers.paperwork import _lookup_unambiguous_arrest

    arrests = _FakeCollection(
        [
            {"full_name": "John Smith", "booking_number": "B1", "state": "FL", "county": "Lee", "bond_amount": 5000, "charges": "BATTERY"},
            {"full_name": "John Smith", "booking_number": "B2", "state": "FL", "county": "Lee", "bond_amount": 9000, "charges": "THEFT"},
            {"full_name": "Maria Gomez", "booking_number": "SHARED", "state": "FL", "county": "Lee", "charges": "DUI"},
            {"full_name": "Maria Gomez", "booking_number": "SHARED", "state": "GA", "county": "Lee", "charges": "OTHER"},
        ]
    )

    async def _run():
        with patch("dashboard.routers.paperwork.get_collection", return_value=arrests):
            ambiguous = await _lookup_unambiguous_arrest("John Smith", "", "", state="FL")
            unique = await _lookup_unambiguous_arrest("Maria Gomez", "Lee", "SHARED", state="FL")
            mismatch = await _lookup_unambiguous_arrest("Other Person", "", "B1", state="FL")
        return ambiguous, unique, mismatch

    ambiguous, unique, mismatch = asyncio.run(_run())
    assert ambiguous == {}
    assert unique.get("booking_number") == "SHARED"
    assert unique.get("state") == "FL"
    assert unique.get("charges") == "DUI"
    assert mismatch == {}


def test_schedule_office_visit_texts_1528_broadway_and_alerts_staff(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)
    fake_alerts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "dashboard.services.staff_lead_alerts.schedule_staff_event_alert",
        lambda key, msg: fake_alerts.append((key, msg)),
    )
    with patch.object(svt, "_send_bounded_bb_text", new=AsyncMock(return_value=(True, ""))) as mock_bb:
        req = _make_request(
            "/api/paperwork/shannon/schedule-office-visit",
            {
                "caller_name": "Alex Rivera",
                "caller_phone": "2395550123",
                "defendant_name": "Luis Rivera",
                "preferred_date": "Tomorrow",
                "preferred_time": "10:00 AM",
                "purpose": "Sign bond paperwork",
            },
        )
        resp = asyncio.run(svt.shannon_schedule_office_visit(req))
        data = json.loads(resp.body.decode())

    assert data["success"] is True
    assert data["texted"] is True
    assert "1528 Broadway" in data["message"]
    mock_bb.assert_awaited_once()
    assert len(fake_alerts) == 1
    assert "OFFICE VISIT REQUESTED" in fake_alerts[0][1]


def test_send_payment_link_and_sms_block_727_line(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB()
    monkeypatch.setattr(svt, "get_collection", db.get_collection)

    # Attempting to text 727-295-2245 must be blocked cleanly without calling BlueBubbles!
    req_727 = _make_request(
        "/api/paperwork/shannon/send-payment-link",
        {"caller_phone": "+17272952245"},
    )
    resp_727 = asyncio.run(svt.shannon_send_payment_link(req_727))
    d727 = json.loads(resp_727.body.decode())
    assert d727["sent"] is False
    assert d727["error"] == "shannon_public_line_blocked"

    # Normal phone succeeds via BlueBubbles
    with patch.object(svt, "_send_bounded_bb_text", new=AsyncMock(return_value=(True, ""))):
        req_ok = _make_request(
            "/api/paperwork/shannon/send-payment-link",
            {"caller_phone": "2395550155"},
        )
        resp_ok = asyncio.run(svt.shannon_send_payment_link(req_ok))
        dok = json.loads(resp_ok.body.decode())
    assert dok["success"] is True
    assert dok["sent"] is True
    assert "swipesimple.com" in dok["payment_link"]

    # send-sms also blocks 727
    req_sms_727 = _make_request(
        "/api/paperwork/shannon/send-sms",
        {"to_phone": "(727) 295-2245", "message": "hello"},
    )
    resp_sms_727 = asyncio.run(svt.shannon_send_sms(req_sms_727))
    assert json.loads(resp_sms_727.body.decode())["error"] == "shannon_public_line_blocked"


def test_send_directions_and_caller_history(monkeypatch):
    from dashboard.routers import shannon_voice_tools as svt

    db = _FakeDB(
        {
            "intake_queue": [
                {"intake_id": "IN-1", "indemnitor_phone": "(239) 555-0166", "defendant_name": "Sam Taylor"}
            ],
            "paperwork_packets": [],
            "active_bonds": [],
        }
    )
    monkeypatch.setattr(svt, "get_collection", db.get_collection)

    # Directions (verbal-only when no phone passed)
    req_dir = _make_request(
        "/api/paperwork/shannon/send-directions",
        {"county": "Collier", "location_type": "jail"},
    )
    resp_dir = asyncio.run(svt.shannon_send_directions(req_dir))
    ddir = json.loads(resp_dir.body.decode())
    assert ddir["success"] is True
    assert "3315 Tamiami Trail" in ddir["message"]

    # Caller history combines Mongo + Mem0
    with patch(
        "dashboard.services.mem0_service.search_facts",
        new=AsyncMock(return_value=["Called earlier about Sam Taylor in Lee County"]),
    ):
        req_hist = _make_request(
            "/api/paperwork/shannon/caller-history",
            {"caller_phone": "+12395550166"},
        )
        resp_hist = asyncio.run(svt.shannon_caller_history(req_hist))
        dhist = json.loads(resp_hist.body.decode())

    assert dhist["success"] is True
    assert dhist["returning_caller"] is True
    assert "Sam Taylor" in dhist["known_defendants"]
    assert len(dhist["recent_memories"]) == 1
