"""Tests for Batch 1 improvements:
  #1 Automatic content-hash cache-busting on dashboard/index.html
  #5 Top-bar Ecosystem Health Strip (/api/ops/ecosystem-strip) & 1-Click Outbox Replay (/api/ops/outbox/replay)
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.requests import Request

from dashboard.services.asset_stamping import hash_asset_file, render_stamped_index, stamp_html_assets

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "dashboard"


def _make_req(method: str, path: str, body: dict | None = None, query: str = "") -> Request:
    raw = json.dumps(body or {}).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode("utf-8"),
        "headers": [(b"content-type", b"application/json")],
    }
    return Request(scope, receive)


def test_stamp_html_assets_rewrites_local_js_and_css_but_keeps_external_cdn_untouched(tmp_path):
    (tmp_path / "sl-test.js").write_text("console.log('v1');", encoding="utf-8")
    (tmp_path / "sl-test.css").write_text("body { color: #fff; }", encoding="utf-8")
    js_hash = hash_asset_file(tmp_path / "sl-test.js")
    css_hash = hash_asset_file(tmp_path / "sl-test.css")
    assert len(js_hash) == 10
    assert len(css_hash) == 10

    html = (
        '<link rel="stylesheet" href="https://cdn.example.com/lib.css">\n'
        '<link rel="stylesheet" href="/sl-test.css?v=1">\n'
        '<script defer src="/sl-test.js?v=99"></script>\n'
        '<script src="/does-not-exist.js?v=1"></script>\n'
    )
    out = stamp_html_assets(html, tmp_path)
    assert 'href="https://cdn.example.com/lib.css"' in out
    assert f'href="/sl-test.css?v={css_hash}"' in out
    assert f'src="/sl-test.js?v={js_hash}"' in out
    # Missing files are left untouched
    assert 'src="/does-not-exist.js?v=1"' in out

    # Updating the JS file produces a brand-new hash immediately
    (tmp_path / "sl-test.js").write_text("console.log('v2-updated');", encoding="utf-8")
    out2 = stamp_html_assets(html, tmp_path)
    js_hash2 = hash_asset_file(tmp_path / "sl-test.js")
    assert js_hash2 != js_hash
    assert f'src="/sl-test.js?v={js_hash2}"' in out2


def test_render_stamped_index_stamps_real_dashboard_scripts():
    stamped = render_stamped_index(DASHBOARD_DIR)
    staff_hash = hash_asset_file(DASHBOARD_DIR / "sl-staff.js")
    eco_hash = hash_asset_file(DASHBOARD_DIR / "sl-ecosystem-health.js")
    osint_hash = hash_asset_file(DASHBOARD_DIR / "sl-osint.js")

    assert f'/sl-staff.js?v={staff_hash}' in stamped
    assert f'/sl-ecosystem-health.js?v={eco_hash}' in stamped
    assert f'/sl-osint.js?v={osint_hash}' in stamped
    assert 'id="ecosystemHealthPill"' in stamped
    assert 'id="ecosystemHealthPanel"' in stamped


def test_ecosystem_health_strip_aggregates_bridges_and_zero_pii(monkeypatch):
    from dashboard.routers import shannon_health as sh

    sh.invalidate_ecosystem_strip_cache()
    monkeypatch.setenv("ELEVENLABS_TOOL_SECRET", "test-secret")

    class _FakeCur:
        def __init__(self, docs):
            self._docs = docs

        def sort(self, *_a, **_kw):
            return self

        def limit(self, n):
            self._docs = self._docs[:n]
            return self

        async def to_list(self, length=20):
            return list(self._docs[:length])

    fake_col = MagicMock()
    fake_col.count_documents = AsyncMock(side_effect=[1, 2, 0, 14])  # pending, failed, dead, sent_24h
    fake_col.find = MagicMock(
        return_value=_FakeCur(
            [
                {
                    "intake_id": "IN-42",
                    "target": "staff_sms",
                    "status": "failed",
                    "attempts": 2,
                    "last_error": "bb_timeout",
                    "updated_at": "2026-12-10T18:00:00+00:00",
                }
            ]
        )
    )

    with patch(
        "dashboard.auth.pin_middleware.get_session_from_request",
        return_value={"auth": True, "role": "god_admin", "email": "owner@shamrockbailbonds.biz"},
    ), patch.object(
        sh, "_check_bluebubbles_fast", new=AsyncMock(return_value={"status": "ok", "label": "BlueBubbles", "detail": "tailscale"})
    ), patch.object(
        sh, "_check_docuseal_fast", new=AsyncMock(return_value={"status": "ok", "label": "DocuSeal", "detail": "sign.shamrockbailbonds.biz"})
    ), patch(
        "dashboard.services.mem0_service.status_snapshot", return_value={"enabled": True, "configured": True}
    ), patch(
        "dashboard.deps.get_collection", return_value=fake_col
    ):
        resp = asyncio.run(sh.ecosystem_health_strip(_make_req("GET", "/api/ops/ecosystem-strip", query="refresh=1")))
        data = json.loads(resp.body.decode())

    assert data["success"] is True
    assert data["overall"] == "warn"
    assert data["bridges"]["bluebubbles"]["status"] == "ok"
    assert data["bridges"]["docuseal"]["status"] == "ok"
    assert data["bridges"]["voice"]["status"] == "ok"
    assert data["bridges"]["outbox"]["failed"] == 2
    assert data["bridges"]["outbox"]["sent_24h"] == 14
    assert data["bridges"]["outbox"]["attention_count"] == 2
    assert data["bridges"]["outbox"]["items"][0]["intake_id"] == "IN-42"


def test_replay_outbox_deliveries_replays_failed_and_dead_rows():
    from dashboard.routers import shannon_health as sh

    class _FakeCur:
        def __init__(self, docs):
            self._docs = docs

        def limit(self, n):
            self._docs = self._docs[:n]
            return self

        async def to_list(self, length=100):
            return list(self._docs[:length])

    fake_col = MagicMock()
    fake_col.find = MagicMock(
        return_value=_FakeCur(
            [
                {"intake_id": "IN-99", "target": "staff_sms", "status": "failed"},
                {"intake_id": "IN-99", "target": "slack", "status": "dead"},
            ]
        )
    )
    fake_col.update_many = AsyncMock()
    fake_col.insert_one = AsyncMock()

    denied = asyncio.run(sh.replay_outbox_deliveries(_make_req("POST", "/api/ops/outbox/replay", {"include_dead": True})))
    assert denied.status_code == 403

    with patch("dashboard.deps.get_collection", return_value=fake_col), patch(
        "dashboard.services.intake_fanout.process_intake",
        new=AsyncMock(return_value={"staff_sms": "sent", "slack": "sent"}),
    ) as mock_proc, patch(
        "dashboard.auth.pin_middleware.session_is_god_admin", return_value=True
    ), patch(
        "dashboard.auth.pin_middleware.get_session_from_request",
        return_value={"auth": True, "role": "god_admin", "email": "owner@shamrockbailbonds.biz"},
    ):
        req = _make_req("POST", "/api/ops/outbox/replay", {"include_dead": True, "limit": 10})
        resp = asyncio.run(sh.replay_outbox_deliveries(req))
        data = json.loads(resp.body.decode())

    assert data["success"] is True
    assert data["replayed_intakes"] == 1
    assert data["sent_count"] == 2
    assert data["failed_count"] == 0
    mock_proc.assert_awaited_once_with("IN-99")
    fake_col.insert_one.assert_awaited()
    query = fake_col.find.call_args.args[0]
    encoded = json.dumps(query, default=str)
    assert "pending" not in encoded
    assert "sent_at" in encoded
