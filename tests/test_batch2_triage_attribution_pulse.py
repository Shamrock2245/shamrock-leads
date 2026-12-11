"""Tests for Batch 2 ecosystem improvements:
  #2 Unified Live Inbound Triage Queue (/api/triage/queue, /claim, /send-portal-link)
  #3 Closed-Loop Revenue by Referral Channel (by_referral_source in attribution_analytics)
  #4 Zero-PII Live County Pulse Public API (/api/public/county-pulse/{county})
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.requests import Request


class _FakeCur:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = list(rows)

    def sort(self, *_a, **_kw):
        return self

    def limit(self, n: int):
        self._rows = self._rows[:n]
        return self

    async def to_list(self, length: int = 100):
        return list(self._rows[:length])


def _make_req(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Request:
    raw = json.dumps(body or {}).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": list(headers or [(b"content-type", b"application/json")]),
    }
    return Request(scope, receive)


def _desk_session(_request):
    return {
        "auth": True,
        "role": "god_admin",
        "email": "brendan@shamrockbailbonds.biz",
    }


def test_triage_queue_claim_and_send_portal_link():
    from dashboard.routers import inbound_triage as it

    now = datetime.now(timezone.utc)
    sample_intake = {
        "intake_id": "IN-TRIAGE-1",
        "source": "wix_webhook",
        "status": "pending",
        "defendant_name": "Carlos Ruiz",
        "indemnitor_name": "Elena Ruiz",
        "indemnitor_phone": "2395550199",
        "defendant_county": "Lee",
        "bond_amount": "5000",
        "landing": {"utm_source": "google", "landing_county": "Lee"},
        "created_at": (now - timedelta(minutes=20)).isoformat(),
    }

    fake_intake_col = MagicMock()
    fake_intake_col.find = MagicMock(return_value=_FakeCur([sample_intake]))
    fake_intake_col.find_one = AsyncMock(side_effect=lambda *a, **k: dict(sample_intake))
    fake_intake_col.update_one = AsyncMock(return_value=MagicMock(matched_count=1))
    fake_intake_col.find_one_and_update = AsyncMock(return_value={"intake_id": "IN-TRIAGE-1", "claimed_by": ""})

    fake_audit_col = MagicMock()
    fake_audit_col.insert_one = AsyncMock()

    def _get_col(name: str):
        return fake_audit_col if name == "audit_events" else fake_intake_col

    with patch.object(it, "get_collection", side_effect=_get_col), patch(
        "dashboard.auth.pin_middleware.get_session_from_request", side_effect=_desk_session
    ), patch(
        "dashboard.auth.pin_middleware.session_is_god_admin", return_value=True
    ):
        # 1. Queue lists item with urgent SLA (>15m unclaimed) & masked phone_last4
        resp = asyncio.run(
            it.get_triage_queue(_make_req("GET", "/api/triage/queue"), limit=20, include_claimed=True)
        )
        data = json.loads(resp.body.decode())
        assert data["success"] is True
        assert data["unclaimed_count"] == 1
        assert data["items"][0]["source_label"] == "Website Wizard"
        assert data["items"][0]["sla_level"] == "urgent"
        assert data["items"][0]["phone_last4"] == "0199"
        assert "2395550199" not in resp.body.decode()

        # 2. Claim marks intake claimed + writes audit event
        req_claim = _make_req("POST", "/api/triage/IN-TRIAGE-1/claim", {"action": "claim", "actor": "Brendan"})
        resp_c = asyncio.run(it.claim_triage_item("IN-TRIAGE-1", req_claim))
        dc = json.loads(resp_c.body.decode())
        assert dc["success"] is True
        assert dc["claimed_by"] == "brendan@shamrockbailbonds.biz"
        fake_audit_col.insert_one.assert_awaited()

        # 3. 1-click send portal link sends via BlueBubbles (zero PII in URL)
        with patch(
            "dashboard.services.bb_client.send_shannon_voice_text",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_bb:
            req_send = _make_req(
                "POST",
                "/api/triage/IN-TRIAGE-1/send-portal-link",
                {"message": "WIRE THIS NOW"},
            )
            resp_s = asyncio.run(it.send_triage_portal_link("IN-TRIAGE-1", req_send))
            ds = json.loads(resp_s.body.decode())

        assert ds["success"] is True
        assert ds["sent"] is True
        assert ds["portal_url"].startswith("https://paperwork.shamrockbailbonds.biz/")
        assert "Carlos" not in ds["portal_url"]
        assert "0199" not in ds["portal_url"]
        mock_bb.assert_awaited_once()
        assert "WIRE THIS NOW" not in mock_bb.await_args.args[1]

        sample_intake["portal_link_sent_at"] = datetime.now(timezone.utc).isoformat()
        with patch(
            "dashboard.services.bb_client.send_shannon_voice_text",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_again:
            again = asyncio.run(
                it.send_triage_portal_link(
                    "IN-TRIAGE-1",
                    _make_req("POST", "/api/triage/IN-TRIAGE-1/send-portal-link", {}),
                )
            )
            again_data = json.loads(again.body.decode())
        assert again_data["already_sent"] is True
        mock_again.assert_not_awaited()


class _ClaimStore:
    """Applies the claim filters the handler builds. Enough to prove CAS."""

    def __init__(self, doc: dict):
        self.doc = dict(doc)

    def _matches(self, flt: dict) -> bool:
        if flt.get("intake_id") not in (None, self.doc.get("intake_id")) and "claimed_by" not in flt and "$or" not in flt:
            return False
        if "$or" in flt:
            return any(self._matches(part) for part in flt["$or"])
        claimed = flt.get("claimed_by", "__missing__")
        current = self.doc.get("claimed_by", None)
        if isinstance(claimed, dict) and "$in" in claimed:
            return current in claimed["$in"]
        if isinstance(claimed, dict) and "$nin" in claimed:
            return current not in claimed["$nin"] and current not in (None, "")
        if isinstance(claimed, dict) and "$exists" in claimed:
            present = "claimed_by" in self.doc
            return present if claimed["$exists"] else not present
        if "intake_id" in flt and flt["intake_id"] != self.doc.get("intake_id"):
            return False
        return True

    async def find_one_and_update(self, flt, update):
        if not self._matches(flt):
            return None
        prior = dict(self.doc)
        self.doc.update(update["$set"])
        return prior

    async def find_one(self, flt, _proj=None):
        if flt.get("intake_id") != self.doc.get("intake_id"):
            return None
        return dict(self.doc)


def test_legacy_staff_claim_can_be_taken_and_admin_released():
    from dashboard.routers import inbound_triage as it

    store = _ClaimStore({"intake_id": "IN-LEGACY", "claimed_by": "Staff"})
    audit = MagicMock()
    audit.insert_one = AsyncMock()

    def _cols(name: str):
        return audit if name == "audit_events" else store

    staff = {"auth": True, "role": "staff", "email": "agent@shamrockbailbonds.biz"}
    owner = {"auth": True, "role": "god_admin", "email": "owner@shamrockbailbonds.biz"}

    with patch.object(it, "get_collection", side_effect=_cols), patch(
        "dashboard.auth.pin_middleware.get_session_from_request", return_value=staff
    ), patch("dashboard.auth.pin_middleware.session_is_god_admin", return_value=False):
        taken = asyncio.run(
            it.claim_triage_item("IN-LEGACY", _make_req("POST", "/api/triage/IN-LEGACY/claim", {"action": "claim"}))
        )
        taken_body = json.loads(taken.body.decode())
        # A second agent cannot take a real email claim.
        other = {"auth": True, "role": "staff", "email": "other@shamrockbailbonds.biz"}

    assert taken.status_code == 200
    assert taken_body["claimed_by"] == "agent@shamrockbailbonds.biz"
    assert store.doc["claimed_by"] == "agent@shamrockbailbonds.biz"
    assert audit.insert_one.await_args.args[0]["legacy_claim"] is True

    with patch.object(it, "get_collection", side_effect=_cols), patch(
        "dashboard.auth.pin_middleware.get_session_from_request", return_value=other
    ), patch("dashboard.auth.pin_middleware.session_is_god_admin", return_value=False):
        blocked = asyncio.run(
            it.claim_triage_item("IN-LEGACY", _make_req("POST", "/api/triage/IN-LEGACY/claim", {"action": "unclaim"}))
        )
    assert blocked.status_code == 409
    assert json.loads(blocked.body.decode())["error"] == "claim_held"
    assert store.doc["claimed_by"] == "agent@shamrockbailbonds.biz"

    with patch.object(it, "get_collection", side_effect=_cols), patch(
        "dashboard.auth.pin_middleware.get_session_from_request", return_value=owner
    ), patch("dashboard.auth.pin_middleware.session_is_god_admin", return_value=True):
        released = asyncio.run(
            it.claim_triage_item("IN-LEGACY", _make_req("POST", "/api/triage/IN-LEGACY/claim", {"action": "unclaim"}))
        )
    assert released.status_code == 200
    assert store.doc["claimed_by"] == ""
    last_audit = audit.insert_one.await_args.args[0]
    assert last_audit["admin_release"] is True
    assert last_audit["previous_claimed_by"] == "agent@shamrockbailbonds.biz"


def test_attribution_roi_includes_by_referral_source_revenue():
    from dashboard.services.attribution_analytics import get_attribution_roi

    now = datetime.now(timezone.utc).isoformat()
    intakes = [
        {
            "intake_id": "IN-W1",
            "source": "wix_webhook",
            "matched_booking_number": "BK-100",
            "defendant_county": "Lee",
            "landing": {"utm_source": "google", "landing_county": "Lee"},
            "created_at": now,
        },
        {
            "intake_id": "IN-V1",
            "source": "shannon_voice",
            "defendant_county": "Collier",
            "created_at": now,
        },
    ]
    bonds = [
        {
            "bond_case_id": "BC-100",
            "intake_id": "IN-W1",
            "booking_number": "BK-100",
            "bond_amount": 10000,
            "premium_amount": 1000,
            "created_at": now,
        }
    ]
    payments = [{"bond_case_id": "BC-100", "booking_number": "BK-100", "amount": 1000, "status": "approved"}]

    with patch(
        "dashboard.services.attribution_analytics._load_attribution_inputs",
        new=AsyncMock(return_value=(intakes, bonds, payments)),
    ):
        res = asyncio.run(get_attribution_roi(None, days=30))

    assert res["success"] is True
    by_ch = {r["channel"]: r for r in res["by_referral_source"]}
    assert "Website Wizard" in by_ch
    assert by_ch["Website Wizard"]["written_bonds"] == 1
    assert by_ch["Website Wizard"]["total_collected"] == 1000.0
    assert by_ch["Website Wizard"]["conversion_rate"] == 100.0
    assert "Voice AI (Brendan/Sofía)" in by_ch
    assert by_ch["Voice AI (Brendan/Sofía)"]["intakes"] == 1


def test_public_county_pulse_suppresses_small_counts_and_rejects_unknown():
    from dashboard.auth.pin_middleware import OPEN_PREFIXES
    from dashboard.routers import public_county_pulse as pcp

    assert "/api/public/county-pulse" in OPEN_PREFIXES
    pcp._PULSE_CACHE.clear()
    pcp.reset_pulse_limits()

    now = datetime.now(timezone.utc)
    small_rows = [
        {"scraped_at": (now - timedelta(hours=2)).isoformat(), "bond_amount": 2500},
        {"scraped_at": (now - timedelta(hours=6)).isoformat(), "bond_amount": 5000},
        {"scraped_at": (now - timedelta(days=3)).isoformat(), "bond_amount": 10000},
        {"scraped_at": (now - timedelta(days=4)).isoformat(), "bond_amount": 1500},
    ]
    published_rows = [
        {"scraped_at": (now - timedelta(hours=i)).isoformat(), "bond_amount": 1000 * (i + 1)}
        for i in range(10)
    ]
    queries: list[dict[str, Any]] = []

    class _RecordingCur(_FakeCur):
        def __init__(self, rows, query):
            super().__init__(rows)
            queries.append(query)

    def _find(query, proj):
        assert "full_name" not in proj
        assert "booking_number" not in proj
        rows = published_rows if query.get("county", {}).get("$regex") == "^Collier$" else small_rows
        return _RecordingCur(rows, query)

    fake_arrests = MagicMock()
    fake_arrests.find = MagicMock(side_effect=_find)

    req = _make_req(
        "GET",
        "/api/public/county-pulse/lee",
        headers=[(b"origin", b"https://www.shamrockbailbonds.biz")],
    )
    evil = _make_req(
        "GET",
        "/api/public/county-pulse/lee",
        headers=[(b"origin", b"https://evil.example")],
    )
    with patch.object(pcp, "get_collection", return_value=fake_arrests):
        resp = asyncio.run(pcp.public_county_pulse_one("lee", req))
        data = json.loads(resp.body.decode())
        unknown = asyncio.run(pcp.public_county_pulse_one("not-a-county", req))
        collier = asyncio.run(pcp.public_county_pulse_one("collier", req))
        collier_data = json.loads(collier.body.decode())
        no_cors = asyncio.run(pcp.public_county_pulse_one("lee", evil))

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "https://www.shamrockbailbonds.biz"
    assert no_cors.headers.get("access-control-allow-origin") is None
    assert data["success"] is True
    assert data["county"] == "Lee"
    assert data["bookings_24h"] is None
    assert data["bookings_7d"] is None
    assert data["counts_suppressed"] is True
    assert data["bond_range"] is None
    assert data["office_phone"] == "(239) 332-2245"
    assert unknown.status_code == 404
    assert queries and "$or" in queries[0]
    fl_or = queries[0]["$or"]
    assert any("FL" in (clause.get("state") or {}).get("$in", []) for clause in fl_or if isinstance(clause.get("state"), dict))
    assert {"state": {"$exists": False}} in fl_or
    assert all("GA" not in str(clause) and "SC" not in str(clause) for clause in fl_or)
    assert collier_data["bookings_24h"] == 10
    assert collier_data["bookings_7d"] == 10
    assert collier_data["bond_range"]["sample_at_least"] == 10
    assert "sample_size" not in collier_data["bond_range"]
    for forbidden in ("full_name", "booking_number", "charges", "dob", "ssn", "phone_number"):
        assert forbidden not in resp.body.decode()
        assert forbidden not in collier.body.decode()

    pcp.reset_pulse_limits()
    assert pcp.pulse_rate_allowed("203.0.113.9") is True
    pcp._RATE_HITS["203.0.113.9"].clear()
    for _ in range(pcp._RATE_MAX_PER_IP):
        pcp._RATE_HITS["203.0.113.9"].append(time.monotonic())
    assert pcp.pulse_rate_allowed("203.0.113.9") is False
