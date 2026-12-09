"""Username/email sweep: WhatsMyName scoring, Holehe CLI parse, no live network."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "osint"
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import identity_sweep as sweep  # noqa: E402
import runners as worker_runners  # noqa: E402


def _sites():
    return json.loads((FIXTURES / "wmn-mini.json").read_text(encoding="utf-8"))["sites"]


def test_wmn_dataset_commit_is_pinned():
    assert sweep.WMN_COMMIT == "abcb19d6809f0e963e353819c571133b45b6a106"


def test_public_host_blocks_metadata_and_loopback():
    assert sweep._host_is_public("github.com") is True
    assert sweep._host_is_public("127.0.0.1") is False
    assert sweep._host_is_public("169.254.169.254") is False
    assert sweep._host_is_public("localhost") is False


def test_iter_sites_skips_nsfw_invalid_and_private():
    payload = json.loads((FIXTURES / "wmn-mini.json").read_text(encoding="utf-8"))
    names = [s["name"] for s in sweep._iter_wmn_sites(payload, deep=False, allow_nsfw=False)]
    assert names == ["GitHub", "Soft404"]
    with_nsfw = [s["name"] for s in sweep._iter_wmn_sites(payload, deep=True, allow_nsfw=True)]
    assert "NSFWExample" in with_nsfw
    assert "LocalTrap" not in with_nsfw


def test_classify_code_only_is_false_positive():
    row = sweep.classify_wmn_http(
        {"name": "Example", "e_code": 200, "e_string": "", "m_code": 404, "m_string": "missing"},
        200,
        "hello",
    )
    assert row["status"] == "uncertain"
    assert row["false_positive"] is True


@pytest.mark.asyncio
async def test_whatsmyname_sweep_uses_injected_fetch_only():
    calls = {"n": 0, "inflight": 0, "max": 0}

    async def fetch(method, url, headers, body, timeout):
        calls["n"] += 1
        calls["inflight"] += 1
        calls["max"] = max(calls["max"], calls["inflight"])
        try:
            if "github.com" in url and url.endswith("/octocat"):
                return 200, "<div>profile-readme</div>"
            if "soft.example" in url:
                return 200, "profile-ok No such user"
            if "github.com" in url:
                return 404, "Not Found"
            raise AssertionError(url)
        finally:
            calls["inflight"] -= 1

    rows = await sweep.sweep_whatsmyname_sites(
        "octocat",
        [s for s in _sites() if s["name"] in {"GitHub", "Soft404"}],
        fetch,
        concurrency=2,
    )
    by_site = {r["site"]: r for r in rows}
    assert by_site["GitHub"]["status"] == "found"
    assert by_site["GitHub"]["false_positive"] is False
    assert by_site["Soft404"]["false_positive"] is True
    assert by_site["Soft404"]["status"] == "uncertain"
    assert calls["n"] == 2
    assert calls["max"] <= 2
    assert "profile-readme" not in json.dumps(by_site["GitHub"])


def test_holehe_stdout_statuses_and_no_recovery_text():
    text = (FIXTURES / "holehe_stdout.txt").read_text(encoding="utf-8")
    parsed = sweep.holehe_stdout_to_rows(text)
    by_domain = {r["domain"]: r for r in parsed}
    assert set(by_domain) == {"github.com", "adobe.com", "instagram.com", "spotify.com", "twitter.com"}
    assert by_domain["github.com"]["exists"] is True
    assert by_domain["instagram.com"]["exists"] is False
    assert by_domain["spotify.com"]["rateLimit"] is True
    assert by_domain["twitter.com"]["error"] is True
    sites = sweep.holehe_rows_to_site_results(parsed, email="jdoe@example.com")
    blob = json.dumps(sites)
    assert "ex****e@gmail.com" not in blob
    assert "jdoe@example.com" not in blob
    assert any(r["status"] == "not_found" and r["site"] == "instagram.com" for r in sites)


def test_merge_disagreement_is_false_positive_and_agreement_raises_confidence():
    rows = sweep.merge_site_rows([
        {
            "site": "GitHub", "url": "https://github.com/octocat", "host": "github.com",
            "identifier": "octocat", "identifier_kind": "username", "status": "found",
            "confidence": 68, "source": "maigret", "category": "professional",
        },
        {
            "site": "GitHub", "url": "https://github.com/octocat", "host": "github.com",
            "identifier": "octocat", "identifier_kind": "username", "status": "not_found",
            "confidence": 0, "source": "whatsmyname", "category": "coding",
        },
        {
            "site": "Instagram", "url": "https://instagram.com/octocat", "host": "instagram.com",
            "identifier": "octocat", "identifier_kind": "username", "status": "found",
            "confidence": 68, "source": "maigret", "category": "social",
        },
        {
            "site": "Instagram", "url": "https://instagram.com/octocat", "host": "instagram.com",
            "identifier": "octocat", "identifier_kind": "username", "status": "found",
            "confidence": 70, "source": "whatsmyname", "category": "social",
        },
    ])
    by_host = {r["host"]: r for r in rows}
    assert by_host["github.com"]["status"] == "uncertain"
    assert by_host["github.com"]["false_positive"] is True
    assert by_host["github.com"]["confidence"] <= 40
    assert by_host["instagram.com"]["status"] == "found"
    assert by_host["instagram.com"]["confidence"] == 82
    assert set(by_host["instagram.com"]["sources"]) == {"maigret", "whatsmyname"}


@pytest.mark.asyncio
async def test_execute_scan_v2_merges_maigret_and_whatsmyname(monkeypatch):
    async def _maigret(*args, **kwargs):
        return {
            "ok": True,
            "accounts": [{
                "platform": "GitHub",
                "url": "https://github.com/octocat",
                "username": "octocat",
                "source": "maigret",
                "category": "professional",
                "confidence": "found",
            }],
            "entities": [],
            "raw": {},
        }

    async def _wmn(*args, **kwargs):
        return {
            "ok": True,
            "accounts": [],
            "entities": [],
            "raw": {"sites_checked": 1},
            "site_results": [{
                "site": "GitHub",
                "url": "https://github.com/octocat",
                "host": "github.com",
                "identifier": "octocat",
                "identifier_kind": "username",
                "status": "found",
                "confidence": 70,
                "source": "whatsmyname",
                "category": "coding",
                "false_positive": False,
            }],
        }

    monkeypatch.setattr(worker_runners, "probe_tools", lambda: {
        "maigret": {"available": True},
        "whatsmyname": {"available": True},
    })
    monkeypatch.setattr(worker_runners, "run_maigret", _maigret)
    monkeypatch.setattr("identity_sweep.run_whatsmyname_sweep", _wmn)

    out = await worker_runners.execute_scan_v2(
        usernames=["octocat"],
        email=None,
        phone=None,
        full_name=None,
        deep_scan=False,
        engines=["maigret", "whatsmyname"],
    )
    assert out["status"] == "completed"
    github = next(r for r in out["site_results"] if r["host"] == "github.com")
    assert github["status"] == "found"
    assert github["confidence"] >= 80
    assert "maigret" in github["sources"] and "whatsmyname" in github["sources"]


@pytest.mark.asyncio
async def test_run_holehe_rejects_bad_email_without_importing():
    src = (ROOT / "osint-worker" / "runners.py").read_text(encoding="utf-8")
    assert "import holehe\n" not in src
    assert "import holehe " not in src
    assert "from holehe " not in src
    assert "from holehe." not in src
    result = await worker_runners.run_holehe("not-an-email")
    assert result["ok"] is False
    assert "email" in (result.get("error") or "").lower()


def test_holehe_requirements_and_dockerfile_are_pinned_subprocess():
    req = (ROOT / "osint-worker" / "requirements.txt").read_text(encoding="utf-8")
    docker = (ROOT / "osint-worker" / "Dockerfile").read_text(encoding="utf-8")
    assert "holehe==1.61" in req
    assert "holehe==1.61" in docker
    assert "from holehe.core import" not in docker
    assert "abcb19d6809f0e963e353819c571133b45b6a106" in docker
