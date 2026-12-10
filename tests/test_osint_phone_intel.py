"""
Unit & contract tests for the Unified Passive Phone Intelligence Suite:
  - PhoneInfoga / PhoneIntel / SearchPhone / phonsint passive engine (`osint-worker/phone_intel.py`)
  - Ignorant selectable platform filtering & `execute_scan_v2` `phone_intel` integration
  - `osint-worker` `POST /v2/phone/batch` (auth, concurrency, summary aggregation)
  - Dashboard `GET /api/osint/phone/skip-batch` & `POST /api/osint/phone/recon` (admin-gated, bounded)
  - `OSINTService.run_scan` auto-inclusion of `phone_intel` when `phone` is provided
  - Frontend Phone Intel Suite UI/UX contracts & Dockerfile smoke assertion
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import phone_intel as worker_phone_intel  # noqa: E402
import runners as worker_runners  # noqa: E402
from dashboard.models.osint import EngineType, OSINTScanRequest, PhoneReconItem, PhoneReconRequest  # noqa: E402
from dashboard.routers import osint_api  # noqa: E402
from dashboard.services.osint_service import OSINTService  # noqa: E402


def _make_osint_client(monkeypatch, *, admin_key: str = "test-admin-key") -> TestClient:
    monkeypatch.setattr(osint_api, "OSINT_ADMIN_KEY", admin_key)
    monkeypatch.setattr(osint_api, "DASHBOARD_PIN", admin_key)
    app = FastAPI()
    app.include_router(osint_api.router)
    return TestClient(app)


def _load_worker_main(mod_name: str = "osint_worker_main_phone"):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "osint-worker" / "main.py")
    assert spec is not None and spec.loader is not None
    worker_main = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = worker_main
    spec.loader.exec_module(worker_main)
    return worker_main


# ── Offline Phone Metadata, Burner Risk & Categorized Dorks ───────────────────

def test_parse_phone_metadata_us_intl_and_invalid():
    us = worker_phone_intel.parse_phone_metadata("(239) 332-2245")
    assert us["valid"] is True
    assert us["e164"] == "+12393322245"
    assert us["region_code"] == "US"
    assert us["formats"]["dashed"] == "239-332-2245"
    assert us["formats"]["dotted"] == "239.332.2245"
    assert us["formats"]["paren"] == "(239) 332-2245"
    assert us["formats"]["digits"] == "2393322245"
    assert us["formats"]["digits_with_cc"] == "12393322245"
    assert us["rfc3966"] == "tel:+1-239-332-2245"

    uk = worker_phone_intel.parse_phone_metadata("+44 20 7946 0958")
    assert uk["possible"] is True
    assert uk["country_code"] == "44"
    assert uk["region_code"] == "GB"

    empty = worker_phone_intel.parse_phone_metadata("   ")
    assert empty["valid"] is False
    assert "empty" in empty["error"]

    bad = worker_phone_intel.parse_phone_metadata("not-a-phone-!!!")
    assert bad["valid"] is False


def test_assess_burner_risk_heuristics():
    risk, reasons = worker_phone_intel.assess_burner_risk(
        line_type="voip", carrier_name="Bandwidth.com / TextNow", valid=True
    )
    assert risk == "high"
    assert any("VoIP" in r for r in reasons)
    assert any("textnow" in r.lower() or "bandwidth" in r.lower() for r in reasons)

    risk_gv, _ = worker_phone_intel.assess_burner_risk(
        line_type="mobile", carrier_name="Google Voice", valid=True
    )
    assert risk_gv == "high"

    risk_ll, reasons_ll = worker_phone_intel.assess_burner_risk(
        line_type="landline", carrier_name="CenturyLink", valid=True
    )
    assert risk_ll == "low"
    assert any("landline" in r.lower() for r in reasons_ll)

    risk_inv, _ = worker_phone_intel.assess_burner_risk(
        line_type="unknown", carrier_name=None, valid=False
    )
    assert risk_inv == "medium"


def test_build_phone_dorks_all_five_categories_and_non_us():
    us_meta = worker_phone_intel.parse_phone_metadata("+12393322245")
    dorks = worker_phone_intel.build_phone_dorks(us_meta)
    assert set(dorks.keys()) == {"social", "people", "reputation", "disposable", "web"}
    for cat, items in dorks.items():
        assert len(items) >= 3, f"expected >=3 dorks in {cat}"
        for d in items:
            assert d["url"].startswith("https://")
    rep_engines = {d["engine"] for d in dorks["reputation"]}
    assert "Tellows" in rep_engines
    assert "SpamCalls" in rep_engines
    web_engines = {d["engine"] for d in dorks["web"]}
    assert {"Google", "DuckDuckGo", "Bing"}.issubset(web_engines)

    uk_meta = worker_phone_intel.parse_phone_metadata("+44 20 7946 0958")
    uk_dorks = worker_phone_intel.build_phone_dorks(uk_meta)
    assert any("sync.me" in d["url"] for d in uk_dorks["people"])


# ── Unified Passive Phone Intelligence Orchestration ──────────────────────────

class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        return self._json


@pytest.mark.asyncio
async def test_run_phone_intel_full_passive_aggregation(monkeypatch):
    monkeypatch.setenv("VERIPHONE_API_KEY", "vp-test-key")
    monkeypatch.setenv("SERPAPI_KEY", "serp-test-key")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    async def _fake_get(self, url: str, **kwargs):
        if "veriphone.io" in url:
            return _FakeResponse(
                200,
                {
                    "status": "success",
                    "phone_valid": True,
                    "carrier": "TextNow / Bandwidth",
                    "phone_type": "voip",
                    "phone_region": "Florida",
                },
            )
        if "reddit.com" in url:
            return _FakeResponse(
                200,
                {
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "title": "Anyone recognize 239-332-2245?",
                                    "subreddit_name_prefixed": "r/FortMyers",
                                    "permalink": "/r/FortMyers/comments/abc123/test/",
                                    "author": "swfl_local",
                                }
                            }
                        ]
                    }
                },
            )
        if "api.github.com" in url:
            return _FakeResponse(
                200,
                {
                    "items": [
                        {
                            "title": "Contact phone in issue",
                            "repository_url": "https://api.github.com/repos/org/sample-repo",
                            "html_url": "https://github.com/org/sample-repo/issues/1",
                        }
                    ]
                },
            )
        if "hudsonrock.com" in url:
            return _FakeResponse(
                200,
                {
                    "message": "Found 1 stealer log",
                    "stealers": [
                        {
                            "date_compromised": "2025-11-01",
                            "operating_system": "Windows 11",
                            "computer_name": "DESKTOP-XYZ",
                            "malware_path": "C:\\Users\\secret\\malware.exe",
                            "top_logins": ["victim@example.com:hunter2"],
                            "top_passwords": ["hunter2"],
                        }
                    ],
                },
            )
        if "tellows.com" in url:
            return _FakeResponse(
                200,
                text='<img src="/images/scoreimage/7.png" /> 14 comments reported',
            )
        if "serpapi.com" in url:
            return _FakeResponse(
                200,
                {
                    "organic_results": [
                        {
                            "title": "Directory Listing",
                            "link": "https://example.org/listing/2393322245",
                            "snippet": "Fort Myers FL listing",
                        }
                    ]
                },
            )
        if "nominatim.openstreetmap.org" in url:
            return _FakeResponse(
                200,
                [
                    {
                        "lat": "26.6406",
                        "lon": "-81.8723",
                        "display_name": "Fort Myers, Lee County, Florida, United States",
                    }
                ],
            )
        return _FakeResponse(404, {})

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    res = await worker_phone_intel.run_phone_intel(
        "(239) 332-2245",
        options={
            "check_carrier_api": True,
            "check_reddit": True,
            "check_github": True,
            "check_hudsonrock": True,
            "check_reputation": True,
            "check_serpapi": True,
            "geocode_region": True,
            "generate_dorks": True,
        },
    )

    assert res["ok"] is True
    pi = res["phone_intel"]
    assert pi["burner_risk"] == "high"
    assert pi["metadata"]["carrier"] == "TextNow / Bandwidth"
    assert pi["metadata"]["carrier_provider"] == "veriphone"
    assert len(res["geo_points"]) == 1
    assert pytest.approx(res["geo_points"][0]["latitude"], rel=1e-3) == 26.6406
    assert any("Reddit" in a["platform"] for a in res["accounts"])
    assert any("GitHub" in a["platform"] for a in res["accounts"])
    assert any("SerpAPI" in a["platform"] for a in res["accounts"])
    assert any(e["type"] == "breach" and "Hudson Rock" in e["value"] for e in res["entities"])
    hr_hits = pi["checks"]["hudsonrock"]["hits"]
    assert hr_hits and hr_hits[0]["operating_system"] == "Windows 11"
    assert "top_logins" not in hr_hits[0]
    assert "computer_name" not in hr_hits[0]
    dumped = repr(res)
    assert "DESKTOP-XYZ" not in dumped
    assert "hunter2" not in dumped
    assert "victim@example.com" not in dumped
    assert "malware.exe" not in dumped
    assert any("Tellows Reputation Score: 7/9" in e["value"] for e in res["entities"])
    assert pi["checks"]["reputation"]["comment_count"] == 14
    assert set(pi["dorks"].keys()) == {"social", "people", "reputation", "disposable", "web"}


@pytest.mark.asyncio
async def test_run_phone_intel_degrades_gracefully_on_rate_limits_and_timeouts(monkeypatch):
    monkeypatch.delenv("VERIPHONE_API_KEY", raising=False)
    monkeypatch.delenv("NUMVERIFY_API_KEY", raising=False)
    monkeypatch.delenv("SERPAPI_KEY", raising=False)

    async def _flaky_get(self, url: str, **kwargs):
        if "reddit.com" in url:
            return _FakeResponse(429, {})
        if "nominatim.openstreetmap.org" in url:
            raise httpx.ConnectTimeout("timeout")
        return _FakeResponse(503, {})

    monkeypatch.setattr(httpx.AsyncClient, "get", _flaky_get)

    res = await worker_phone_intel.run_phone_intel("+12393322245")
    assert res["ok"] is True
    assert res["phone_intel"]["checks"]["reddit"]["status"] == "rate_limited"
    assert res["phone_intel"]["checks"]["carrier_api"]["status"] == "not_configured"
    assert res["geo_points"] == []
    # Offline dorks & phonenumbers metadata still work cleanly
    assert res["phone_intel"]["metadata"]["e164"] == "+12393322245"
    assert len(res["phone_intel"]["dorks"]["web"]) >= 3


# ── Worker Batch Endpoint & execute_scan_v2 Integration ───────────────────────

@pytest.mark.asyncio
async def test_execute_scan_v2_runs_phone_intel_and_ignorant_platforms(monkeypatch):
    monkeypatch.setattr(
        worker_runners,
        "probe_tools",
        lambda: {"phone_intel": {"available": True}, "ignorant": {"available": True}},
    )
    seen: Dict[str, Any] = {}

    async def _fake_pi(phone: str, *, options=None):
        seen["phone_intel"] = {"phone": phone, "options": options}
        return {
            "tool": "phone_intel",
            "ok": True,
            "accounts": [],
            "entities": [{"type": "phone", "value": "+12393322245", "source": "phone_intel"}],
            "geo_points": [{"latitude": 26.64, "longitude": -81.87, "source": "phone_intel", "label": "Lee"}],
            "phone_intel": {"burner_risk": "low"},
            "raw": {},
        }

    async def _fake_ignorant(phone: str, *, platforms=None):
        seen["ignorant"] = {"phone": phone, "platforms": platforms}
        return {
            "tool": "ignorant",
            "ok": True,
            "accounts": [{"platform": "Snapchat", "url": "https://www.snapchat.com", "source": "ignorant"}],
            "entities": [],
            "raw": {},
        }

    monkeypatch.setattr(worker_runners, "run_phone_intel", _fake_pi)
    monkeypatch.setattr(worker_runners, "run_ignorant", _fake_ignorant)

    out = await worker_runners.execute_scan_v2(
        usernames=[],
        email=None,
        phone="+12393322245",
        full_name="Test Skip",
        deep_scan=False,
        engines=["phone_intel", "ignorant"],
        cli_options={
            "ignorant_platforms": ["snapchat", "instagram"],
            "phone_intel_options": {"check_reddit": False, "geocode_region": True},
        },
    )
    assert out["status"] == "completed"
    assert seen["phone_intel"]["options"] == {"check_reddit": False, "geocode_region": True}
    assert seen["ignorant"]["platforms"] == ["snapchat", "instagram"]
    assert len(out["geo_points"]) == 1
    assert out["tool_results"]["phone_intel"]["burner_risk"] == "low"


def test_worker_v2_phone_batch_auth_and_summary(monkeypatch):
    worker_main = _load_worker_main()
    monkeypatch.setattr(worker_main, "WORKER_KEY", "wk-phone-secret")

    async def _fake_pi(phone: str, *, options=None):
        is_burner = "9999" in phone
        return {
            "tool": "phone_intel",
            "ok": True,
            "accounts": [],
            "entities": [{"type": "phone", "value": phone, "source": "phone_intel"}],
            "geo_points": [{"latitude": 26.64, "longitude": -81.87, "label": "Florida"}],
            "phone_intel": {
                "metadata": {"e164": phone, "valid": True},
                "burner_risk": "high" if is_burner else "low",
                "risk_reasons": ["VoIP"] if is_burner else [],
                "dorks": {},
                "checks": {},
            },
        }

    async def _fake_ig(phone: str, *, platforms=None):
        return {
            "tool": "ignorant",
            "ok": True,
            "accounts": [{"platform": "Instagram", "url": "https://instagram.com", "source": "ignorant"}],
            "entities": [],
        }

    monkeypatch.setattr(worker_main, "run_phone_intel", _fake_pi)
    monkeypatch.setattr(worker_main, "run_ignorant", _fake_ig)

    client = TestClient(worker_main.app)

    # Missing key → 401
    unauth = client.post("/v2/phone/batch", json={"items": [{"phone": "+12393322245"}]})
    assert unauth.status_code == 401

    r = client.post(
        "/v2/phone/batch",
        headers={"X-Worker-Key": "wk-phone-secret"},
        json={
            "items": [
                {"phone": "+12393322245", "label": "Regular Skip", "county": "Lee", "status": "active"},
                {"phone": "+12395559999", "label": "Burner Skip", "county": "Collier", "status": "forfeited"},
            ],
            "run_phone_intel": True,
            "run_ignorant": True,
            "run_spiderfoot": False,
            "ignorant_platforms": ["instagram", "snapchat"],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["count"] == 2
    assert body["summary"]["total"] == 2
    assert body["summary"]["high_burner_risk"] == 1
    assert body["summary"]["silent_social_hits"] == 2
    assert body["summary"]["geo_points_count"] == 2

    indemnitor = client.post(
        "/v2/phone/batch",
        headers={"X-Worker-Key": "wk-phone-secret"},
        json={
            "items": [{
                "phone": "+12395550199",
                "label": "Jane Indemnitor",
                "subject_id": "ind-9",
                "subject_type": "indemnitor",
                "role": "indemnitor",
            }],
            "run_phone_intel": True,
            "run_ignorant": False,
            "run_spiderfoot": False,
        },
    )
    assert indemnitor.status_code == 200, indemnitor.text
    row = indemnitor.json()["results"][0]
    assert row["subject_type"] == "indemnitor"
    assert row["role"] == "indemnitor"
    assert row["subject_id"] == "ind-9"


# ── Dashboard API Routes & Service Auto-Wiring ────────────────────────────────

def test_dashboard_phone_endpoints_admin_gate_and_validation(monkeypatch):
    client = _make_osint_client(monkeypatch)
    fake_svc = MagicMock()
    fake_svc.probe_tools.return_value = {"ready_for_scans": True}

    async def _fake_batch_loader(limit: int = 20):
        return [
            {
                "phone": "+12395550100",
                "label": "Skip One",
                "subject_id": "def-1",
                "county": "Lee",
                "status": "forfeited",
            }
        ]

    async def _fake_run_batch(payload: Dict[str, Any], actor: str = "admin"):
        return {
            "ok": True,
            "count": len(payload["items"]),
            "summary": {"total": len(payload["items"]), "high_burner_risk": 0, "silent_social_hits": 1, "geo_points_count": 1},
            "results": [{"phone": payload["items"][0]["phone"], "burner_risk": "low"}],
        }

    fake_svc.get_skip_phone_batch = _fake_batch_loader
    fake_svc.run_phone_batch = _fake_run_batch
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)

    # Admin gate enforced
    assert client.get("/api/osint/phone/skip-batch").status_code == 403
    assert client.post("/api/osint/phone/recon", json={"items": [{"phone": "+12393322245"}]}).status_code == 403

    # Skip-batch loader succeeds with admin key
    r_list = client.get("/api/osint/phone/skip-batch", headers={"X-Admin-Key": "test-admin-key"})
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 1
    assert r_list.json()["items"][0]["status"] == "forfeited"

    # Empty items or >25 items rejected with 422
    assert client.post(
        "/api/osint/phone/recon",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"items": []},
    ).status_code == 422

    too_many = [{"phone": f"+1239555{1000 + i}"} for i in range(26)]
    assert client.post(
        "/api/osint/phone/recon",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"items": too_many},
    ).status_code == 422

    # Valid recon call succeeds
    r_ok = client.post(
        "/api/osint/phone/recon",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"items": [{"phone": "+12393322245", "label": "Test"}]},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True

    # Worker not ready fails closed with 503
    fake_svc.probe_tools.return_value = {"ready_for_scans": False}
    r_503 = client.post(
        "/api/osint/phone/recon",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"items": [{"phone": "+12393322245"}]},
    )
    assert r_503.status_code == 503


@pytest.mark.asyncio
async def test_osint_service_run_scan_auto_includes_phone_intel(monkeypatch):
    svc = OSINTService()
    inserted_docs = []

    class _FakeInsertResult:
        inserted_id = "65f000000000000000000999"

    fake_col = MagicMock()

    async def _fake_insert(doc):
        inserted_docs.append(doc)
        return _FakeInsertResult()

    fake_col.insert_one = _fake_insert
    monkeypatch.setattr(svc, "_get_db", lambda: {"osint_scans": fake_col})
    monkeypatch.setattr("dashboard.services.osint_service.AuditService.log_event", AsyncMock())
    monkeypatch.setattr(svc, "_execute_scan", AsyncMock())

    # Prevent real background task warnings by capturing coroutine cleanly
    scheduled = []

    def _fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return MagicMock()

    monkeypatch.setattr("dashboard.services.osint_service.asyncio.create_task", _fake_create_task)

    req = OSINTScanRequest(
        full_name="John Phone",
        phone="+12393322245",
        engines=[EngineType.maigret],
    )
    scan_id = await svc.run_scan(req, actor="admin")
    assert scan_id == "65f000000000000000000999"
    assert len(inserted_docs) == 1
    assert "phone_intel" in inserted_docs[0]["engines_requested"]
    assert "ignorant" in inserted_docs[0]["engines_requested"]


# ── Frontend & Dockerfile Contracts ───────────────────────────────────────────

def test_phone_intel_suite_frontend_and_docker_contracts():
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "dashboard" / "sl-osint.js").read_text(encoding="utf-8")
    css = (ROOT / "dashboard" / "sl-osint.css").read_text(encoding="utf-8")
    dockerfile = (ROOT / "osint-worker" / "Dockerfile").read_text(encoding="utf-8")

    # Accessible 5th subtab + map + 1-click batch loader + all 10 clickable intelligence checkboxes
    for el_id in (
        'id="osintTabBtnPhone"',
        'id="osintSubtabViewPhone"',
        'id="osintPhoneSingleInput"',
        'id="osintPhoneBatchInput"',
        'id="osintPhoneBatchFile"',
        'id="osintPhoneMap"',
        'id="osintPhoneResults"',
        'id="piChkCarrier"',
        'id="piChkIgnorant"',
        'id="piChkDorks"',
        'id="piChkGeo"',
        'id="piChkReddit"',
        'id="piChkGithub"',
        'id="piChkHudsonRock"',
        'id="piChkReputation"',
        'id="piChkSpiderfoot"',
        'id="piChkSerpApi"',
        "sl-osint.css?v=8",
        "sl-osint.js?v=18",
    ):
        assert el_id in html, f"Missing {el_id} in dashboard/index.html"

    # Key JS actions wired and exposed
    for fn in (
        "setPhoneMode",
        "applyPhonePreset",
        "toggleIgnorantPlatform",
        "loadSkipPhoneBatch",
        "runPhoneSuite",
        "_renderPhoneMap",
        "exportPhoneResultsCSV",
        "exportPhoneResultsJSON",
        "sendPhoneToTrape",
        "/api/osint/phone/skip-batch",
        "/api/osint/phone/recon",
    ):
        assert fn in js, f"Missing {fn} in dashboard/sl-osint.js"

    # CSS classes present
    for cls in (
        ".osint-phone-mode-bar",
        ".osint-check-grid",
        ".osint-phone-map",
        ".osint-phone-result-card",
        ".osint-burner-badge",
        ".osint-dork-grid",
    ):
        assert cls in css, f"Missing {cls} in dashboard/sl-osint.css"

    # Build-time smoke assertion in worker Dockerfile
    assert "assert p['phone_intel']['available'] is True" in dockerfile

    # Result actions must not interpolate names or numbers into inline handlers.
    assert 'data-osint-act="trape-phone"' in js
    assert 'data-osint-act="pivot"' in js
    assert 'onclick="SLOSINT.sendPhoneToTrape(' not in js
    assert 'onclick="SLOSINT.pivotToScan(' not in js
    worker_main_src = (ROOT / "osint-worker" / "main.py").read_text(encoding="utf-8")
    assert worker_main_src.count('@app.post("/v2/phone/batch")') == 1


def test_select_ignorant_websites_fails_closed():
    def _mod(name: str):
        def _fn():
            return None

        _fn.__name__ = name
        _fn.__module__ = f"ignorant.modules.{name}"
        return _fn

    sites = [_mod("instagram"), _mod("snapchat"), _mod("amazon")]
    selected, err = worker_runners.select_ignorant_websites(sites, ["snapchat"])
    assert err is None
    assert [s.__name__ for s in selected] == ["snapchat"]

    selected, err = worker_runners.select_ignorant_websites(sites, ["not-a-site"])
    assert selected == []
    assert err and "matched" in err

    selected, err = worker_runners.select_ignorant_websites(sites, [])
    assert selected == []
    assert err and "no platforms" in err

    selected, err = worker_runners.select_ignorant_websites(sites, None)
    assert err is None
    assert len(selected) == 3


class _AsyncCursor:
    def __init__(self, docs):
        self.docs = list(docs)
        self._skip = 0
        self._limit = None

    def sort(self, key, direction=1):
        self.docs.sort(key=lambda d: str(d.get(key) or ""), reverse=int(direction) < 0)
        return self

    def skip(self, n):
        self._skip = int(n)
        return self

    def limit(self, n):
        self._limit = int(n)
        return self

    def __aiter__(self):
        docs = self.docs[self._skip:]
        if self._limit is not None:
            docs = docs[: self._limit]

        async def _gen():
            for doc in docs:
                yield doc

        return _gen()


def _doc_matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    status_q = query.get("status") or {}
    status = str(doc.get("status") or "")
    if "$in" in status_q and status not in status_q["$in"]:
        return False
    if "$nin" in status_q and status in status_q["$nin"]:
        return False
    clauses = query.get("$or") or []
    if not clauses:
        return True
    for clause in clauses:
        for field, cond in clause.items():
            val = doc.get(field)
            if isinstance(cond, dict) and "$regex" in cond:
                import re as _re
                flags = _re.I if "i" in str(cond.get("$options") or "") else 0
                if isinstance(val, str) and _re.search(cond["$regex"], val, flags):
                    return True
            elif isinstance(cond, dict) and ("$exists" in cond or "$nin" in cond):
                banned = cond.get("$nin") or [None, ""]
                if cond.get("$exists", True) and val not in banned and val not in (None, ""):
                    return True
    return False


class _FakeBonds:
    def __init__(self, docs):
        self.docs = docs

    def find(self, query, projection=None):
        return _AsyncCursor([d for d in self.docs if _doc_matches(d, query)])


@pytest.mark.asyncio
async def test_skip_phone_batch_prioritizes_forfeited_and_includes_indemnitor():
    active = [
        {
            "defendant_name": f"Active {i}",
            "defendant_id": f"a{i}",
            "status": "active",
            "defendant_phone": f"239555{1000 + i:04d}",
            "updated_at": "2026-12-01",
        }
        for i in range(30)
    ]
    docs = active + [
        {
            "defendant_name": "Gone",
            "defendant_id": "ex",
            "status": "exonerated",
            "defendant_phone": "2395550888",
            "updated_at": "2026-12-08",
        },
        {
            "defendant_name": "Dual Line",
            "defendant_id": "dual",
            "status": "alert",
            "defendant_phone": "2395550301",
            "indemnitor_phone": "2395550302",
            "indemnitor_name": "Indy Dual",
            "updated_at": "2026-06-01",
        },
        {
            "defendant_name": "Skip Target",
            "defendant_id": "forf-1",
            "status": "Forfeited",
            "indemnitor_phone": "(239) 555-0299",
            "indemnitor_name": "Pat Cosigner",
            "indemnitor_id": "ind-pat",
            "updated_at": "2020-01-01",
        },
    ]
    svc = OSINTService()

    async def _rows():
        return await svc.get_skip_phone_batch(limit=4)

    # Bind after construction so the method uses the fake collection.
    svc._get_db = lambda: {"active_bonds": _FakeBonds(docs)}  # type: ignore[method-assign]
    rows = await _rows()
    assert rows[0]["status"] == "Forfeited"
    assert rows[0]["role"] == "indemnitor"
    assert rows[0]["subject_type"] == "indemnitor"
    assert rows[0]["subject_id"] == "ind-pat"
    assert rows[0]["subject_id"] != "forf-1"
    assert "0299" in "".join(ch for ch in rows[0]["phone"] if ch.isdigit())
    roles = {(r["role"], "".join(ch for ch in r["phone"] if ch.isdigit())[-4:]) for r in rows}
    assert ("defendant", "0301") in roles
    assert ("indemnitor", "0302") in roles
    assert all("0888" not in "".join(ch for ch in r["phone"] if ch.isdigit()) for r in rows)
    assert rows[0]["status"].lower() == "forfeited"
    assert all(r["status"].lower() != "active" or rows.index(r) > 0 for r in rows)
    indemnitor_rows = [r for r in rows if r["role"] == "indemnitor" and r["label"].startswith("Indy")]
    assert indemnitor_rows and indemnitor_rows[0]["subject_id"] == ""
    assert indemnitor_rows[0]["subject_id"] != "dual"


@pytest.mark.asyncio
async def test_skip_phone_batch_pages_past_duplicate_numbers():
    """Twenty-plus copies of one forfeited number must not hide the next distinct one."""
    docs = []
    for i in range(30):
        docs.append({
            "defendant_name": f"Dup {i}",
            "defendant_id": f"dup-{i}",
            "status": "forfeited",
            "defendant_phone": "2395550001",
            "updated_at": f"2026-11-{i + 1:02d}",
        })
    docs.append({
        "defendant_name": "Older Distinct",
        "defendant_id": "old-1",
        "status": "forfeited",
        "defendant_phone": "2395550002",
        "updated_at": "2020-01-01",
    })
    docs.append({
        "defendant_name": "Active Filler",
        "defendant_id": "act-1",
        "status": "active",
        "defendant_phone": "2395550003",
        "updated_at": "2026-12-31",
    })
    svc = OSINTService()
    svc._get_db = lambda: {"active_bonds": _FakeBonds(docs)}  # type: ignore[method-assign]
    rows = await svc.get_skip_phone_batch(limit=2)
    last4 = ["".join(ch for ch in r["phone"] if ch.isdigit())[-4:] for r in rows]
    assert last4 == ["0001", "0002"]
    assert all(r["status"] == "forfeited" for r in rows)
    assert all(r["subject_type"] == "defendant" for r in rows)


@pytest.mark.asyncio
async def test_subject_lookup_ranks_forfeited_and_matches_indemnitor_phone():
    docs = [
        {
            "defendant_name": "Ann Smith",
            "defendant_id": "ann",
            "status": "active",
            "defendant_phone": "2395550101",
            "defendant_email": "ann@example.test",
            "social_handles": ["annsmith"],
            "license_plate": "ABC123",
            "indemnitor_phone": "(239) 555-0199",
            "indemnitor_name": "Pat Cosigner",
            "indemnitor_id": "ind-pat",
            "indemnitor_email": "pat@example.test",
        },
        {
            "defendant_name": "Bob Smith",
            "defendant_id": "bob",
            "status": "forfeited",
            "defendant_phone": "2395550102",
        },
    ]
    svc = OSINTService()
    svc._get_db = lambda: {  # type: ignore[method-assign]
        "active_bonds": _FakeBonds(docs),
        "defendants": _FakeBonds([]),
        "indemnitors": _FakeBonds([]),
    }
    ranked = await svc.lookup_subjects("Smith", limit=1)
    assert len(ranked) == 1
    assert ranked[0]["full_name"] == "Bob Smith"
    assert ranked[0]["status"] == "forfeited"

    by_phone = await svc.lookup_subjects("555-0199", limit=5)
    assert len(by_phone) == 1
    assert by_phone[0]["subject_type"] == "indemnitor"
    assert by_phone[0]["full_name"] == "Pat Cosigner"
    assert by_phone[0]["subject_id"] == "ind-pat"
    assert by_phone[0]["subject_id"] != "ann"
    assert by_phone[0]["email"] == "pat@example.test"
    assert by_phone[0]["usernames"] == []
    assert by_phone[0]["license_plate"] is None
    assert "0199" in "".join(ch for ch in (by_phone[0]["phone"] or "") if ch.isdigit())
    assert "0101" not in "".join(ch for ch in (by_phone[0]["phone"] or "") if ch.isdigit())

    as_defendant = await svc.lookup_subjects("Ann Smith", limit=5)
    assert as_defendant and as_defendant[0]["subject_type"] == "defendant"
    assert as_defendant[0]["subject_id"] == "ann"
    assert as_defendant[0]["phone"] == "2395550101"
    assert all(row["subject_type"] != "indemnitor" for row in as_defendant)


def test_phone_recon_error_does_not_echo_the_number(monkeypatch):
    client = _make_osint_client(monkeypatch)
    fake_svc = MagicMock()
    fake_svc.probe_tools.return_value = {"ready_for_scans": True}

    async def _boom(payload, actor="admin"):
        raise RuntimeError("worker rejected +12395550199")

    fake_svc.run_phone_batch = _boom
    monkeypatch.setattr(osint_api, "get_osint_service", lambda: fake_svc)
    r = client.post(
        "/api/osint/phone/recon",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"items": [{"phone": "+12395550100"}]},
    )
    assert r.status_code == 502
    assert "12395550199" not in r.text
    assert "worker rejected" not in r.text
