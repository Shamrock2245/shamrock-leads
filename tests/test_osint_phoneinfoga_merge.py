"""PhoneInfoga text parse and merge. No binary and no network."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import phone_intel  # noqa: E402
import phoneinfoga_cli as pcli  # noqa: E402


def test_parse_phoneinfoga_fixture_splits_footprint_and_reputation():
    text = (ROOT / "tests" / "fixtures" / "osint" / "phoneinfoga_scan.txt").read_text(encoding="utf-8")
    parsed = pcli.parse_phoneinfoga_scan(text)
    assert parsed["status"] == "ok"
    assert parsed["version"] == "2.11.0"
    assert parsed["local"]["country"] == "US"
    assert parsed["local"]["carrier"] == "Verizon"
    assert parsed["local"]["line_type"] == "mobile"
    assert parsed["local"]["e164"] == "+12015550123"
    assert len(parsed["footprint"]) == 1
    assert parsed["footprint"][0]["category"] == "Social media"
    assert len(parsed["reputation"]) == 1
    assert "tellows" in parsed["reputation"][0]["url"]


def test_merge_does_not_overwrite_conflicting_carrier():
    meta = {"carrier": "AT&T", "line_type": "mobile", "carrier_provider": "phonenumbers_offline", "valid": True}
    checks = {}
    accounts = []
    parsed = pcli.parse_phoneinfoga_scan(
        (ROOT / "tests" / "fixtures" / "osint" / "phoneinfoga_scan.txt").read_text(encoding="utf-8")
    )
    pcli.merge_phoneinfoga_result(meta, checks, accounts, parsed)
    assert meta["carrier"] == "AT&T"
    assert meta["carrier_provider"] == "phonenumbers_offline"
    assert checks["phoneinfoga"]["agreement"] == "conflict"
    assert checks["phoneinfoga"]["carrier"] == "Verizon"
    assert checks["phoneinfoga"]["passive"] is True
    assert accounts and accounts[0]["source"] == "phoneinfoga"
    assert "+12015550123" not in json_accounts(accounts)


def json_accounts(accounts):
    import json
    return json.dumps(accounts)


def test_merge_fills_carrier_only_when_native_is_empty():
    meta = {"carrier": None, "line_type": None, "valid": True}
    checks = {}
    accounts = []
    parsed = {
        "status": "ok",
        "version": "2.11.0",
        "scanners": ["local"],
        "local": {"carrier": "T-Mobile", "line_type": "mobile", "country": "US", "e164": "+15555550100"},
        "numverify": None,
        "footprint": [],
        "reputation": [],
    }
    pcli.merge_phoneinfoga_result(meta, checks, accounts, parsed)
    assert meta["carrier"] == "T-Mobile"
    assert meta["line_type"] == "mobile"
    assert meta["carrier_provider"] == "phoneinfoga"
    assert checks["phoneinfoga"]["agreement"] == "phoneinfoga_only"


def test_empty_output_does_not_invent_a_carrier():
    parsed = pcli.parse_phoneinfoga_scan("phoneinfoga: something went wrong\n")
    meta = {"carrier": None, "line_type": "unknown", "valid": False}
    checks = {}
    pcli.merge_phoneinfoga_result(meta, checks, [], parsed)
    assert meta["carrier"] is None
    assert checks["phoneinfoga"]["status"] == "empty"
    assert checks["phoneinfoga"]["agreement"] == "unavailable"


@pytest.mark.asyncio
async def test_scan_fails_closed_without_binary(monkeypatch):
    monkeypatch.setattr(pcli, "resolve_phoneinfoga", lambda: None)
    parsed = await pcli.run_phoneinfoga_scan("+15555550100")
    assert parsed["status"] == "unavailable"
    assert parsed["footprint"] == []


@pytest.mark.asyncio
async def test_run_phone_intel_records_phoneinfoga_status(monkeypatch):
    async def _no_binary(phone):
        return {"status": "unavailable", "error": "phoneinfoga binary not installed", "local": {}, "footprint": [], "reputation": [], "scanners": []}

    monkeypatch.setattr(pcli, "run_phoneinfoga_scan", _no_binary)

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            raise AssertionError("network should not be required for this assertion path")

    monkeypatch.setattr(phone_intel.httpx, "AsyncClient", _Client)
    result = await phone_intel.run_phone_intel("+12393322245", options={
        "check_carrier_api": False,
        "check_reddit": False,
        "check_github": False,
        "check_hudsonrock": False,
        "check_reputation": False,
        "check_serpapi": False,
        "geocode_region": False,
        "generate_dorks": False,
    })
    assert result["ok"] is True
    pi = result["phone_intel"]["checks"]["phoneinfoga"]
    assert pi["status"] == "unavailable"
    assert pi["passive"] is True
    assert result["phone_intel"]["metadata"]["e164"] == "+12393322245"


def test_dockerfile_pins_phoneinfoga_checksum():
    docker = (ROOT / "osint-worker" / "Dockerfile").read_text(encoding="utf-8")
    src = (ROOT / "osint-worker" / "phoneinfoga_cli.py").read_text(encoding="utf-8")
    assert "PHONEINFOGA_VERSION=2.11.0" in docker
    assert "6173dfc4ec009a6fe688068bac5a250646f5a8f56409098f5edcc7e404b12a52" in docker
    assert "package main" not in src
