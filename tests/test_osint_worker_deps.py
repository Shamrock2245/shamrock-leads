"""OSINT worker dependency isolation. No live network and no image build."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "osint-worker") not in sys.path:
    sys.path.insert(0, str(ROOT / "osint-worker"))

import runners as worker_runners  # noqa: E402


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_app_requirements_omit_conflicting_tools():
    req_lines = [
        line.strip()
        for line in _read("osint-worker/requirements.txt").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    blob = "\n".join(req_lines).lower()
    assert "maigret" not in blob
    assert "ghunt" not in blob
    assert "selenium" not in blob
    assert "httpx>=0.28.1" in blob
    assert "ignorant==1.2" in blob
    assert "holehe==1.61" in blob


def test_dockerfile_isolates_conflicting_venvs_and_checks_them():
    docker = _read("osint-worker/Dockerfile")
    assert "maigret==0.6.7" in docker
    assert "ghunt==2.3.4" in docker
    assert "selenium==4.54.0" in docker
    assert "/opt/venvs/maigret" in docker
    assert "/opt/venvs/ghunt" in docker
    assert "/opt/venvs/tookie" in docker
    assert "/opt/venvs/spiderfoot" in docker
    assert "/opt/venvs/blackbird" in docker
    assert 'pip install --no-cache-dir --no-deps "ghunt==2.3.4"' not in docker
    # The closing smoke fails the image when the app interpreter is inconsistent.
    smoke = docker.split("App interpreter must be conflict-free", 1)[1]
    assert "set -eu" in smoke
    assert "pip check" in smoke
    assert "/opt/venvs/maigret/bin/pip check" in smoke
    assert "/opt/venvs/ghunt/bin/pip check" in smoke
    assert "/opt/venvs/tookie/bin/pip check" in smoke
    assert "import ghunt" not in smoke.split("python -c", 1)[0]


def test_runners_launch_isolated_interpreters():
    src = _read("osint-worker/runners.py")
    assert 'isolated_python("GHUNT_PYTHON"' in src
    assert 'isolated_python("MAIGRET_PYTHON"' in src
    assert 'isolated_python("TOOKIE_PYTHON"' in src
    assert 'isolated_python("SPIDERFOOT_PYTHON"' in src
    assert 'isolated_python("BLACKBIRD_PYTHON"' in src
    assert "ghunt_session.py" in src
    session = _read("osint-worker/ghunt_session.py")
    assert "GHUNT_SESSION_JSON" in session
    assert "save_creds" in session


def test_ghunt_login_uses_venv_python_and_hides_the_token(tmp_path, monkeypatch):
    token = "oauth2_4/super-secret-token-value"
    recorded = tmp_path / "stdin.txt"
    fake = tmp_path / "ghunt-python"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "raw = sys.stdin.read()\n"
        f"Path({str(recorded)!r}).write_text(raw)\n"
        "body = json.loads(raw)\n"
        "assert body.get('oauth_token')\n"
        "home = Path(os.environ['HOME'])\n"
        "dest = home / '.malfrats' / 'ghunt'\n"
        "dest.mkdir(parents=True, exist_ok=True)\n"
        "(dest / 'creds.m').write_text('persisted-session-material-ok')\n"
        "sys.stdout.write('noise from ghunt\\n')\n"
        "sys.stdout.write('GHUNT_SESSION_JSON ' + json.dumps({\n"
        "    'ok': True,\n"
        "    'account_email': 'research@example.com',\n"
        "    'account_name': 'Research',\n"
        "}) + '\\n')\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("GHUNT_PYTHON", str(fake))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    result = asyncio.run(
        worker_runners.complete_ghunt_login(oauth_token=token)
    )
    assert result["ok"] is True
    assert result["account_email"] == "research@example.com"
    saved = recorded.read_text(encoding="utf-8")
    assert token in saved
    assert token not in json.dumps(result)


def test_ghunt_session_failure_does_not_echo_the_token():
    token = "oauth2_4/super-secret-token-value"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "osint-worker" / "ghunt_session.py")],
        input=json.dumps({"oauth_token": token}),
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
        env={**os.environ, "HOME": "/tmp"},
    )
    assert token not in proc.stdout
    assert token not in proc.stderr
    assert "GHUNT_SESSION_JSON" in proc.stdout


def test_maigret_db_copy_uses_its_venv_python(tmp_path, monkeypatch):
    dest = tmp_path / "maigret-home" / "data.json"
    recorded = tmp_path / "argv.txt"
    fake = tmp_path / "maigret-python"
    fake.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {recorded}\n"
        "last=\n"
        "for a in \"$@\"; do last=$a; done\n"
        "mkdir -p \"$(dirname \"$last\")\"\n"
        "printf '%s' '{\"sites\":[]}' > \"$last\"\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("MAIGRET_PYTHON", str(fake))
    worker_runners._copy_maigret_resources_db(str(dest))
    assert dest.read_text(encoding="utf-8") == '{"sites":[]}'
    assert str(dest) in recorded.read_text(encoding="utf-8")


def test_tookie_script_uses_selenium_venv(tmp_path, monkeypatch):
    recorded = tmp_path / "argv.txt"
    fake = tmp_path / "tookie-python"
    script = tmp_path / "brib.py"
    script.write_text("raise SystemExit('app interpreter')\n", encoding="utf-8")
    fake.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {recorded}\n"
        "printf '%s' '{}' > \"$PWD/out.json\"\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("TOOKIE_PYTHON", str(fake))
    monkeypatch.setenv("TOOKIE_PATH", str(script))
    result = asyncio.run(worker_runners.run_tookie("sampleuser"))
    argv = recorded.read_text(encoding="utf-8").splitlines()
    assert argv[0] == str(script)
    assert result["ok"] is True
    assert result["tool"] == "tookie"
