"""Tests for Batch 2 ecosystem improvements:
  #2 Unified Live Inbound Triage Queue (/api/triage/queue, /claim, /send-portal-link)
  #3 Closed-Loop Revenue by Referral Channel (by_referral_source in attribution_analytics)
  #4 Zero-PII Live County Pulse Public API (/api/public/county-pulse/{county})
"""
from __future__ import annotations

import asyncio
import json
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
    fake_intake_col.find_one = AsyncMock(return_value=dict(sample_intake))
    fake_intake_col.update_one = AsyncMock(return_value=MagicMock(matched_count=1))

    fake_audit_col = MagicMock()
    fake_audit_col.insert_one = AsyncMock()

    def _get_col(name: str):
        return fake_audit_col if name == "audit_events" else fake_intake_col

    with patch.object(it, "get_collection", side_effect=_get_col):
        # 1. Queue lists item with urgent SLA (>15m unclaimed) & masked phone_last4
        resp = asyncio.run(it.get_triage_queue(limit=20, include_claimed=True))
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
        assert dc["claimed_by"] == "Brendan"
        fake_audit_col.insert_one.assert_awaited()

        # 3. 1-click send portal link sends via BlueBubbles (zero PII in URL)
        with patch(
            "dashboard.services.bb_client.send_shannon_voice_text",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_bb:
            req_send = _make_req("POST", "/api/triage/IN-TRIAGE-1/send-portal-link", {})
            resp_s = asyncio.run(it.send_triage_portal_link("IN-TRIAGE-1", req_send))
            ds = json.loads(resp_s.body.decode())

        assert ds["success"] is True
        assert ds["sent"] is True
        assert ds["portal_url"].startswith("https://paperwork.shamrockbailbonds.biz/")
        assert "Carlos" not in ds["portal_url"]
        assert "0199" not in ds["portal_url"]
        mock_bb.assert_awaited_once()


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


def test_public_county_pulse_returns_zero_pii_aggregates_and_cors():
    from dashboard.auth.pin_middleware import OPEN_PREFIXES
    from dashboard.routers import public_county_pulse as pcp

    assert "/api/public/county-pulse" in OPEN_PREFIXES
    pcp._PULSE_CACHE.clear()

    now = datetime.now(timezone.utc)
    fake_rows = [
        {"scraped_at": (now - timedelta(hours=2)).isoformat(), "bond_amount": 2500},
        {"scraped_at": (now - timedelta(hours=6)).isoformat(), "bond_amount": 5000},
        {"scraped_at": (now - timedelta(days=3)).isoformat(), "bond_amount": 10000},
        {"scraped_at": (now - timedelta(days=4)).isoformat(), "bond_amount": 1500},
    ]
    fake_arrests = MagicMock()
    fake_arrests.find = MagicMock(return_value=_FakeCur(fake_rows))

    req = _make_req(
        "GET",
        "/api/public/county-pulse/lee",
        headers=[(b"origin", b"https://www.shamrockbailbonds.biz")],
    )
    with patch.object(pcp, "get_collection", return_value=fake_arrests):
        resp = asyncio.run(pcp.public_county_pulse_one("lee", req))
        data = json.loads(resp.body.decode())

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "https://www.shamrockbailbonds.biz"
    assert data["success"] is True
    assert data["county"] == "Lee"
    assert data["bookings_24h"] == 2
    assert data["bookings_7d"] == 4
    assert data["bond_range"]["median_bond"] == 3750
    assert data["office_phone"] == "(239) 332-2245"
    # Strictly zero PII keys
    for forbidden in ("full_name", "booking_number", "charges", "dob", "ssn", "phone_number"):
        assert forbidden not in resp.body.decode()
