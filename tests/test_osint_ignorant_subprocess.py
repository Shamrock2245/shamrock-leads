"""Ignorant runs as a console script. Fixtures only. No live network."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import runners as worker_runners  # noqa: E402

FIXTURE = (ROOT / "tests" / "fixtures" / "osint" / "ignorant_stdout.txt").read_text(encoding="utf-8")
PHONE = "+15555550100"


def test_worker_source_does_not_import_ignorant():
    src = (ROOT / "osint-worker" / "runners.py").read_text(encoding="utf-8")
    docker = (ROOT / "osint-worker" / "Dockerfile").read_text(encoding="utf-8")
    req = (ROOT / "osint-worker" / "requirements.txt").read_text(encoding="utf-8")
    assert "import ignorant" not in src
    assert "from ignorant" not in src
    assert "import ignorant" not in docker
    assert "from ignorant" not in docker
    assert "ignorant==1.2" in req
    assert "ignorant==1.2" in docker


def test_stdout_parser_drops_the_printed_number():
    rows = worker_runners.ignorant_stdout_to_rows(FIXTURE)
    by_name = {row["name"]: row for row in rows}
    assert set(by_name) == {"instagram", "snapchat", "amazon"}
    assert by_name["instagram"]["exists"] is True
    assert by_name["snapchat"]["exists"] is False
    assert by_name["amazon"]["rateLimit"] is True
    blob = str(rows)
    assert "5550100" not in blob
    assert "+1" not in blob


class _Proc:
    def __init__(self, stdout: bytes, returncode: int = 0):
        self.returncode = returncode
        self.killed = False
        self._stdout = stdout

    def kill(self):
        self.killed = True

    async def communicate(self):
        return self._stdout, b""


def _patch_cli(monkeypatch, stdout: bytes, launched: list):
    monkeypatch.setattr(worker_runners, "resolve_ignorant", lambda: "/usr/local/bin/ignorant")

    async def _spawn(*args, **kwargs):
        launched.append(args)
        return _Proc(stdout)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)


@pytest.mark.asyncio
async def test_unmatched_platform_does_not_launch(monkeypatch):
    launched = []

    async def _spawn(*args, **kwargs):
        launched.append(args)
        raise AssertionError("subprocess should not start")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
    monkeypatch.setattr(worker_runners, "resolve_ignorant", lambda: "/usr/local/bin/ignorant")

    missing = await worker_runners.run_ignorant(PHONE, platforms=["not-a-site"])
    assert missing["ok"] is False
    assert "matched" in (missing.get("error") or "")

    empty = await worker_runners.run_ignorant(PHONE, platforms=[])
    assert empty["ok"] is False
    assert "no platforms" in (empty.get("error") or "")
    assert launched == []

    blank = await worker_runners.run_ignorant(PHONE, platforms=["", "  "])
    assert blank["ok"] is False
    assert "no platforms" in (blank.get("error") or "")


@pytest.mark.asyncio
async def test_selected_platform_filters_fixture_output(monkeypatch):
    launched = []
    _patch_cli(monkeypatch, FIXTURE.encode("utf-8"), launched)
    result = await worker_runners.run_ignorant(PHONE, platforms=["instagram"])
    assert result["ok"] is True
    assert launched and launched[0][0] == "/usr/local/bin/ignorant"
    assert [a["platform"] for a in result["accounts"]] == ["Instagram"]
    assert result["raw"]["platforms"] == ["instagram"]
    assert "5550100" not in str(result["raw"])
    assert result.get("warning") in (None, "")


@pytest.mark.asyncio
async def test_snapchat_rate_limit_stays_a_false_alarm(monkeypatch):
    text = "[x] snapchat.com\n[+] Phone number used, [-] Phone number not used, [x] Rate limit\n"
    _patch_cli(monkeypatch, text.encode("utf-8"), [])
    result = await worker_runners.run_ignorant(PHONE, platforms=["snapchat"])
    assert result["ok"] is True
    assert result["accounts"] == []
    assert result.get("warning") in (None, "")


@pytest.mark.asyncio
async def test_other_rate_limit_is_reported(monkeypatch):
    _patch_cli(monkeypatch, FIXTURE.encode("utf-8"), [])
    result = await worker_runners.run_ignorant(PHONE, platforms=None)
    assert result["ok"] is True
    assert any(a["platform"] == "Instagram" for a in result["accounts"])
    assert "amazon" in (result.get("warning") or "")
    assert "snapchat" not in (result.get("warning") or "").lower()


@pytest.mark.asyncio
async def test_invalid_phone_stops_before_the_cli():
    result = await worker_runners.run_ignorant("12")
    assert result["ok"] is False
    assert "phone" in (result.get("error") or "").lower()
