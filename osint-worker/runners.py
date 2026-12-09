"""
CLI runners for Maigret, Sherlock, Blackbird, SpiderFoot, Ignorant, Holehe, Toutatis
— osint-worker v2. Writable filesystem assumed (not read-only dashboard rootfs).
"""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import httpx

from phone_intel import run_phone_intel

from defaults import (
    BLACKBIRD_TIMEOUT,
    HIBF_BASE_URL,
    HIBF_TIMEOUT,
    GHUNT_TIMEOUT,
    H8MAIL_TIMEOUT,
    HOLEHE_TIMEOUT,
    IGNORANT_TIMEOUT,
    MAIGRET_NO_AUTOUPDATE,
    MAIGRET_NO_RECURSION,
    MAIGRET_SITE_TIMEOUT,
    MAIGRET_TIMEOUT,
    MAX_MAIGRET_USERNAMES,
    MAX_TOUTATIS_USERNAMES,
    SHERLOCK_TIMEOUT,
    SPIDERFOOT_TIMEOUT,
    TOOKIE_TIMEOUT,
    TOUTATIS_TIMEOUT,
    USERNAME_ENGINES,
    assess_maigret_quality,
    dedupe_accounts,
    maigret_site_args,
)

log = logging.getLogger("osint_worker.runners")
PYTHON_CMD = shutil.which("python3") or shutil.which("python") or "python3"


def isolated_python(env_name: str, default_path: str) -> Optional[str]:
    """Python for a tool that cannot share the app interpreter.

    Returns None when the venv is absent so local same-env installs still work.
    """
    path = (os.getenv(env_name) or default_path).strip()
    if path and os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return None


def _redact(value: Optional[str]) -> str:
    if not value:
        return "[empty]"
    return f"[redacted:{hashlib.sha256(value.encode()).hexdigest()[:8]}]"


# ══════════════════════════════════════════════════════════════════════════════
# Tool Resolution
# ══════════════════════════════════════════════════════════════════════════════

def resolve_maigret_cmd() -> Optional[str]:
    candidates = [
        os.getenv("MAIGRET_PATH", "").strip(),
        shutil.which("maigret") or "",
        "/usr/local/bin/maigret",
        "/usr/bin/maigret",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util
        if importlib.util.find_spec("maigret") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def resolve_tookie_cmd() -> Optional[str]:
    """Resolve Tookie-OSINT CLI binary or python script entrypoint."""
    candidates = [
        os.getenv("TOOKIE_PATH", "").strip(),
        "/opt/tookie-osint/brib.py",
        "/opt/tookie-osint/tookie-osint.py",
        shutil.which("tookie-osint") or "",
        shutil.which("tookie") or "",
        "/usr/local/bin/tookie-osint",
        "/usr/bin/tookie-osint",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util
        if importlib.util.find_spec("tookie") is not None:
            return "python-module:tookie"
        if importlib.util.find_spec("tookie_osint") is not None:
            return "python-module:tookie_osint"
    except Exception:
        pass
    return None


def resolve_sherlock_cmd() -> Optional[str]:
    """Resolve sherlock CLI binary or python module."""
    candidates = [
        os.getenv("SHERLOCK_PATH", "").strip(),
        shutil.which("sherlock") or "",
        "/usr/local/bin/sherlock",
        "/usr/bin/sherlock",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util
        if importlib.util.find_spec("sherlock_project") is not None:
            return "python-module:sherlock_project"
        if importlib.util.find_spec("sherlock") is not None:
            return "python-module:sherlock"
    except Exception:
        pass
    return None



def resolve_spiderfoot() -> Optional[str]:
    """Resolve SpiderFoot CLI (sf.py or sfcli.py)."""
    candidates = [
        os.getenv("SPIDERFOOT_PATH", "").strip(),
        shutil.which("sf") or "",
        shutil.which("spiderfoot") or "",
        "/opt/spiderfoot/sf.py",
        "/opt/spiderfoot/sfcli.py",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None



def resolve_blackbird() -> tuple[Optional[str], Optional[str]]:
    dirs = [
        os.getenv("BLACKBIRD_DIR", "").strip(),
        "/opt/blackbird",
        os.path.expanduser("~/blackbird"),
    ]
    for d in dirs:
        if not d:
            continue
        script = os.path.join(d, "blackbird.py")
        if os.path.isfile(script):
            return d, script
    return None, None


def resolve_ignorant() -> Optional[str]:
    """Resolve ignorant package / CLI for phone registration checks."""
    candidates = [
        os.getenv("IGNORANT_PATH", "").strip(),
        shutil.which("ignorant") or "",
        "/usr/local/bin/ignorant",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util

        if importlib.util.find_spec("ignorant") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def resolve_holehe() -> Optional[str]:
    """Resolve holehe package / CLI for email registration checks."""
    candidates = [
        os.getenv("HOLEHE_PATH", "").strip(),
        shutil.which("holehe") or "",
        "/usr/local/bin/holehe",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util

        if importlib.util.find_spec("holehe") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def resolve_toutatis() -> Optional[str]:
    """Resolve toutatis package / CLI for Instagram username enrichment."""
    candidates = [
        os.getenv("TOUTATIS_PATH", "").strip(),
        shutil.which("toutatis") or "",
        "/usr/local/bin/toutatis",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util

        if importlib.util.find_spec("toutatis") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def resolve_instaloader() -> Optional[str]:
    """Resolve instaloader package / CLI for Instagram media & profile metadata."""
    candidates = [
        os.getenv("INSTALOADER_PATH", "").strip(),
        shutil.which("instaloader") or "",
        "/usr/local/bin/instaloader",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util

        if importlib.util.find_spec("instaloader") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def resolve_exiftool() -> Optional[str]:
    """Resolve exiftool CLI binary for image metadata & GPS extraction."""
    candidates = [
        os.getenv("EXIFTOOL_PATH", "").strip(),
        shutil.which("exiftool") or "",
        "/usr/bin/exiftool",
        "/usr/local/bin/exiftool",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def resolve_ghunt() -> Optional[str]:
    """Resolve GHunt CLI / python module."""
    candidates = [
        os.getenv("GHUNT_PATH", "").strip(),
        shutil.which("ghunt") or "",
        "/usr/local/bin/ghunt",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util
        if importlib.util.find_spec("ghunt") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def parse_ghunt_companion_blob(raw: str) -> str:
    """Turn Companion Method-2 clipboard (or raw oauth2_4/ token) into an oauth_token.

    Never logs the blob. Raises ValueError on junk input.
    """
    s = str(raw or "").strip().strip('"').strip("'").strip()
    if not s:
        raise ValueError("empty GHunt companion blob")
    if s.startswith("oauth2_4/") or s.startswith("oauth2_"):
        return s
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict) and parsed.get("oauth_token"):
            tok = str(parsed.get("oauth_token") or "").strip()
            if tok:
                return tok
    except Exception:
        pass
    compact = "".join(s.split())
    pad = "=" * ((4 - len(compact) % 4) % 4)
    try:
        decoded = base64.b64decode(compact + pad)
        data = json.loads(decoded.decode("utf-8"))
    except Exception as exc:
        raise ValueError("not valid GHunt Companion Method 2 base64") from exc
    if not isinstance(data, dict):
        raise ValueError("companion blob JSON is not an object")
    tok = str(data.get("oauth_token") or data.get("oauth") or "").strip()
    if not tok:
        raise ValueError("companion blob has no oauth_token")
    return tok


async def complete_ghunt_login(
    *,
    oauth_token: str = "",
    master_token: str = "",
    companion_b64: str = "",
) -> Dict[str, Any]:
    """Exchange Companion/oauth material for a persisted GHunt creds.m session.

    Does not log tokens. Returns owner email of the *research* Google account.
    """
    token = (oauth_token or "").strip()
    master = (master_token or "").strip()
    if not token and companion_b64:
        token = parse_ghunt_companion_blob(companion_b64)
    if not token and not master:
        raise ValueError("oauth_token, master_token, or companion_b64 is required")

    py = isolated_python("GHUNT_PYTHON", "/opt/venvs/ghunt/bin/python")
    script = os.path.join(os.path.dirname(__file__), "ghunt_session.py")
    if py and os.path.isfile(script):
        return await _complete_ghunt_login_venv(py, script, token, master)

    try:
        from ghunt.helpers import auth
        from ghunt.helpers.utils import get_httpx_client
        from ghunt.objects.base import GHuntCreds
    except ImportError as exc:
        raise RuntimeError("ghunt is not installed on the worker") from exc

    as_client = get_httpx_client()
    owner_email = ""
    owner_name = ""
    try:
        creds = GHuntCreds()
        creds.android.authorization_tokens = {}
        if token:
            master, _services, owner_email, owner_name = await auth.android_master_auth(
                as_client, token
            )
        creds.android.master_token = master
        creds.cookies = {"a": "a"}
        creds.osids = {"a": "a"}
        await auth.gen_cookies_and_osids(as_client, creds)
        creds.save_creds(silent=True)
    finally:
        try:
            await as_client.aclose()
        except Exception:
            pass

    ok = ghunt_creds_present()
    log.info("GHunt session saved creds_present=%s", ok)
    return {
        "ok": ok,
        "creds_configured": ok,
        "account_email": owner_email or None,
        "account_name": owner_name or None,
    }


async def _complete_ghunt_login_venv(
    py: str,
    script: str,
    token: str,
    master: str,
) -> Dict[str, Any]:
    """Persist creds.m using the GHunt venv. Tokens stay on stdin and are not logged."""
    payload = json.dumps({"oauth_token": token, "master_token": master}).encode("utf-8")
    env = os.environ.copy()
    env["HOME"] = os.environ.get("HOME") or "/home/appuser"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = await asyncio.create_subprocess_exec(
        py,
        script,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(proc.communicate(payload), timeout=90)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("ghunt login timed out")
    text = (stdout or b"").decode("utf-8", "replace")
    data: Dict[str, Any] = {}
    for line in text.splitlines():
        if not line.startswith("GHUNT_SESSION_JSON "):
            continue
        try:
            parsed = json.loads(line[len("GHUNT_SESSION_JSON "):])
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            data = parsed
    if proc.returncode != 0 or not data.get("ok"):
        err = str(data.get("error") or "ghunt_login_failed")[:120]
        log.warning("GHunt venv login failed: %s", err)
        raise RuntimeError(err)
    ok = ghunt_creds_present()
    log.info("GHunt session saved creds_present=%s", ok)
    return {
        "ok": ok,
        "creds_configured": ok,
        "account_email": data.get("account_email") or None,
        "account_name": data.get("account_name") or None,
    }


async def bootstrap_ghunt_from_env() -> Optional[Dict[str, Any]]:
    """If GHUNT_COMPANION_B64 / GHUNT_OAUTH_TOKEN is set and no creds file, log in."""
    if ghunt_creds_present():
        return None
    b64 = (os.getenv("GHUNT_COMPANION_B64") or "").strip()
    oauth = (os.getenv("GHUNT_OAUTH_TOKEN") or "").strip()
    master = (os.getenv("GHUNT_MASTER_TOKEN") or "").strip()
    if not (b64 or oauth or master):
        return None
    try:
        return await complete_ghunt_login(
            companion_b64=b64, oauth_token=oauth, master_token=master
        )
    except Exception as exc:
        log.warning("GHunt env bootstrap failed: %s", type(exc).__name__)
        return {"ok": False, "error": str(exc)[:200]}


def ghunt_creds_present() -> bool:
    """True when a GHunt login file exists (fail closed otherwise)."""
    env_path = (os.getenv("GHUNT_CREDS_PATH") or "").strip()
    roots = []
    if env_path:
        roots.append(Path(env_path))
    user_home = Path(os.environ.get("HOME") or "/home/appuser")
    roots.extend([
        user_home / ".malfrats" / "ghunt" / "creds.m",
        user_home / ".malfrats" / "ghunt" / "accounts",
        user_home / ".config" / "ghunt",
    ])
    for p in roots:
        try:
            if p.is_file() and p.stat().st_size > 20:
                return True
            if p.is_dir() and any(p.iterdir()):
                return True
        except Exception:
            continue
    return False


def resolve_h8mail() -> Optional[str]:
    """Resolve h8mail CLI / python module."""
    candidates = [
        os.getenv("H8MAIL_PATH", "").strip(),
        shutil.which("h8mail") or "",
        "/usr/local/bin/h8mail",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    try:
        import importlib.util
        if importlib.util.find_spec("h8mail") is not None:
            return "python-module"
    except Exception:
        pass
    return None


def get_instagram_session_id() -> str:
    """
    Instagram sessionid cookie for Toutatis / Instaloader.

    Prefer ``INSTAGRAM_SESSION_ID`` (clear ops name); accept ``TOUTATIS_SESSION_ID``
    as alias. Chrome DevTools often copies the value URL-encoded (``%3A``);
    decode so Instagram APIs see real colons. Never log the raw value.
    """
    from urllib.parse import unquote

    raw = (
        os.getenv("INSTAGRAM_SESSION_ID", "").strip()
        or os.getenv("TOUTATIS_SESSION_ID", "").strip()
    )
    if not raw:
        return ""
    # Strip wrapping quotes from .env editors
    if (raw[0], raw[-1]) in {('"', '"'), ("'", "'")}:
        raw = raw[1:-1]
    return unquote(raw).strip()


def _exif_observed_at(value: Any) -> Optional[str]:
    """Store photo time as ISO so date filters can compare it."""
    from identity_sweep import normalize_observed_at

    return normalize_observed_at(value)


def parse_phone_for_ignorant(phone: str) -> Optional[Tuple[str, str]]:
    """
    Split a phone string into (country_code, national_number) for ignorant.

    Defaults to US/Canada (+1) when given 10-digit NANP numbers — correct for
    Shamrock FL bail-bond intake. Returns None if unusable.
    """
    raw = (phone or "").strip()
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00"):
        digits = digits[2:]
    if not digits or len(digits) < 7:
        return None

    # NANP
    if len(digits) == 11 and digits.startswith("1"):
        return "1", digits[1:]
    if len(digits) == 10:
        return "1", digits

    # International: peel 1–3 digit country code when remainder looks national
    if len(digits) > 10:
        if digits.startswith("1") and len(digits) >= 11:
            return "1", digits[1:11]
        for cc_len in (1, 2, 3):
            cc = digits[:cc_len]
            rest = digits[cc_len:]
            if 6 <= len(rest) <= 12 and not rest.startswith("0"):
                return cc, rest

    if 7 <= len(digits) <= 15:
        return "1", digits
    return None


# ══════════════════════════════════════════════════════════════════════════════
# Tool Probe
# ══════════════════════════════════════════════════════════════════════════════

def _probe_whatsmyname() -> Dict[str, Any]:
    from identity_sweep import WMN_COMMIT, wmn_data_path

    path = wmn_data_path()
    if not path:
        return {
            "available": False,
            "path": "not found",
            "version": WMN_COMMIT,
            "error": "WhatsMyName dataset not found",
            "license": "CC-BY-SA-4.0",
            "note": "Username dataset checker. Unverified leads.",
        }
    return {
        "available": True,
        "path": path,
        "version": WMN_COMMIT,
        "error": None,
        "license": "CC-BY-SA-4.0",
        "note": "Pinned WhatsMyName dataset checked by Shamrock code. Unverified leads.",
    }


def probe_tools() -> Dict[str, Any]:
    """Probe all engines for availability (incl. Tookie-OSINT + Ignorant phone checks)."""
    maigret_cmd = resolve_maigret_cmd()
    tookie_cmd = resolve_tookie_cmd()
    sherlock_cmd = resolve_sherlock_cmd()
    spiderfoot_cmd = resolve_spiderfoot()
    bb_dir, bb_script = resolve_blackbird()
    ignorant_cmd = resolve_ignorant()
    toutatis_cmd = resolve_toutatis()
    ig_session = get_instagram_session_id()

    # Maigret
    maigret_ok = False
    maigret_version = None
    maigret_error = None
    maigret_path = None

    if maigret_cmd == "python-module":
        try:
            import maigret as _m
            maigret_ok = True
            maigret_version = getattr(_m, "__version__", "installed")
            maigret_path = f"{PYTHON_CMD} -m maigret"
        except Exception as e:
            maigret_error = str(e)[:200]
    elif maigret_cmd:
        maigret_ok = True
        maigret_path = maigret_cmd
        try:
            import subprocess
            r = subprocess.run([maigret_cmd, "--version"], capture_output=True, text=True, timeout=8)
            maigret_version = (r.stdout or r.stderr or "").strip().split("\n")[0][:80]
        except Exception as e:
            maigret_version = f"unknown ({e})"
    else:
        maigret_error = "not found — install with: pip install maigret"

    # Tookie-OSINT (v4)
    tookie_ok = False
    tookie_version = None
    tookie_error = None
    tookie_path = None

    if tookie_cmd and (tookie_cmd.endswith(".py") or os.path.isfile(tookie_cmd)):
        tookie_ok = True
        tookie_path = tookie_cmd
        tookie_version = "v4 (installed)"
    elif tookie_cmd and tookie_cmd.startswith("python-module"):
        tookie_ok = True
        mod_name = tookie_cmd.split(":", 1)[1] if ":" in tookie_cmd else "tookie"
        tookie_path = f"{PYTHON_CMD} -m {mod_name}"
        tookie_version = f"installed (module: {mod_name})"
    else:
        tookie_error = "not found — clone tookie-osint to /opt/tookie-osint"

    # Sherlock
    sherlock_ok = False
    sherlock_version = None
    sherlock_error = None
    sherlock_path = None

    if sherlock_cmd and sherlock_cmd.startswith("python-module"):
        sherlock_ok = True
        mod_name = sherlock_cmd.split(":", 1)[1] if ":" in sherlock_cmd else "sherlock_project"
        sherlock_path = f"{PYTHON_CMD} -m {mod_name}"
        sherlock_version = f"installed (module: {mod_name})"
    elif sherlock_cmd:
        sherlock_ok = True
        sherlock_path = sherlock_cmd
        try:
            import subprocess
            r = subprocess.run([sherlock_cmd, "--version"], capture_output=True, text=True, timeout=8)
            sherlock_version = (r.stdout or r.stderr or "").strip().split("\n")[0][:80]
        except Exception as e:
            sherlock_version = f"unknown ({e})"
    else:
        sherlock_error = "not found — install with: pip install sherlock-project"

    # SpiderFoot
    spiderfoot_ok = False
    spiderfoot_version = None
    spiderfoot_error = None
    spiderfoot_path = None

    if spiderfoot_cmd == "python-module":
        spiderfoot_ok = True
        spiderfoot_path = f"{PYTHON_CMD} -m spiderfoot"
        spiderfoot_version = "installed (module)"
    elif spiderfoot_cmd:
        spiderfoot_ok = True
        spiderfoot_path = spiderfoot_cmd
        spiderfoot_version = "installed"
    else:
        spiderfoot_error = "not found — install with: pip install spiderfoot"

    # Blackbird
    blackbird_ok = bool(bb_script and os.path.isfile(bb_script))
    blackbird_error = None
    if blackbird_ok:
        wmn = os.path.join(bb_dir or "", "data", "wmn-data.json")
        if not os.path.isfile(wmn) or os.path.getsize(wmn) < 1000:
            blackbird_ok = False
            blackbird_error = "missing data/wmn-data.json"
    else:
        blackbird_error = "not found — clone blackbird to /opt/blackbird"

    # Ignorant (phone → IG / Snap / Amazon registration)
    ignorant_ok = False
    ignorant_version = None
    ignorant_error = None
    ignorant_path = None
    if ignorant_cmd == "python-module":
        # GPL-3: do not import Ignorant into this process. The console script must be on PATH.
        ignorant_ok = False
        ignorant_path = "python-module"
        ignorant_error = "ignorant console script missing — GPL-3 tool runs only as a separate process"
    elif ignorant_cmd:
        ignorant_ok = True
        ignorant_path = ignorant_cmd
        ignorant_version = "cli"
    else:
        ignorant_error = "not found — install with: pip install ignorant"

    # Holehe (email → 120+ site registration, same family as Ignorant)
    holehe_cmd = resolve_holehe()
    holehe_ok = False
    holehe_version = None
    holehe_error = None
    holehe_path = None
    if holehe_cmd == "python-module":
        # GPL-3: do not import Holehe into this process. The console script must be on PATH.
        holehe_ok = False
        holehe_path = "python-module"
        holehe_error = "holehe console script missing — GPL-3 tool runs only as a separate process"
    elif holehe_cmd:
        holehe_ok = True
        holehe_path = holehe_cmd
        holehe_version = "cli"
    else:
        holehe_error = "not found — install with: pip install holehe"

    # Toutatis (Instagram username enrichment via session cookie)
    toutatis_pkg = False
    toutatis_version = None
    toutatis_error = None
    toutatis_path = None
    if toutatis_cmd == "python-module":
        try:
            import toutatis as _tt  # noqa: F401

            toutatis_pkg = True
            toutatis_version = getattr(_tt, "__version__", "installed")
            toutatis_path = f"{PYTHON_CMD} -m toutatis"
        except Exception as e:
            toutatis_error = str(e)[:200]
    elif toutatis_cmd:
        toutatis_pkg = True
        toutatis_path = toutatis_cmd
        toutatis_version = "cli"
    else:
        toutatis_error = "not found — install with: pip install toutatis"

    session_configured = bool(ig_session)
    # Runnable only when package + session cookie both present
    toutatis_ok = toutatis_pkg and session_configured
    if toutatis_pkg and not session_configured:
        toutatis_error = (
            "set INSTAGRAM_SESSION_ID (or TOUTATIS_SESSION_ID) on osint-worker — "
            "browser cookie 'sessionid' from an Instagram login"
        )

    # Instaloader
    instaloader_cmd = resolve_instaloader()
    instaloader_ok = False
    instaloader_version = None
    instaloader_error = None
    instaloader_path = None

    if instaloader_cmd == "python-module":
        try:
            import instaloader as _il  # noqa: F401

            instaloader_ok = True
            instaloader_version = getattr(_il, "__version__", "installed")
            instaloader_path = f"{PYTHON_CMD} -m instaloader"
        except Exception as e:
            instaloader_error = str(e)[:200]
    elif instaloader_cmd:
        instaloader_ok = True
        instaloader_path = instaloader_cmd
        instaloader_version = "cli"
    else:
        instaloader_error = "not found — install with: pip install instaloader"

    # ExifTool
    exiftool_cmd = resolve_exiftool()
    exiftool_ok = bool(exiftool_cmd)
    exiftool_path = exiftool_cmd or "not found"
    exiftool_version = "installed" if exiftool_ok else None
    exiftool_error = None if exiftool_ok else "not found — install with apt-get install -y exiftool"

    # Unified Phone Intel Suite (PhoneInfoga + PhoneIntel + SearchPhone + phonsint passive recon)
    phone_intel_ok = False
    phone_intel_version = None
    phone_intel_error = None
    try:
        import phonenumbers as _pn  # noqa: F401
        phone_intel_ok = True
        phone_intel_version = getattr(_pn, "__version__", "installed")
    except Exception as exc:
        phone_intel_error = f"phonenumbers unavailable: {exc}"

    ghunt_cmd = resolve_ghunt()
    ghunt_pkg = False
    ghunt_version = None
    ghunt_error = None
    ghunt_path = None
    if ghunt_cmd == "python-module":
        try:
            import ghunt as _gh  # noqa: F401
            ghunt_pkg = True
            ghunt_version = getattr(_gh, "__version__", "installed")
            ghunt_path = f"{PYTHON_CMD} -m ghunt"
        except Exception as e:
            ghunt_error = str(e)[:200]
    elif ghunt_cmd:
        ghunt_pkg = True
        ghunt_path = ghunt_cmd
        ghunt_version = "cli"
    else:
        ghunt_error = "not found — install with: pip install ghunt"
    ghunt_creds_ok = ghunt_creds_present()
    ghunt_ok = ghunt_pkg and ghunt_creds_ok
    if ghunt_pkg and not ghunt_creds_ok:
        ghunt_error = (
            "run `docker exec -it shamrock-osint-worker ghunt login` "
            "and paste GHunt Companion cookies (option 2)"
        )

    h8mail_cmd = resolve_h8mail()
    h8mail_ok = False
    h8mail_version = None
    h8mail_error = None
    h8mail_path = None
    if h8mail_cmd == "python-module":
        try:
            import h8mail as _h8  # noqa: F401
            h8mail_ok = True
            h8mail_version = getattr(_h8, "__version__", "installed")
            h8mail_path = f"{PYTHON_CMD} -m h8mail"
        except Exception:
            try:
                import importlib.util
                if importlib.util.find_spec("h8mail") is not None:
                    h8mail_ok = True
                    h8mail_version = "installed"
                    h8mail_path = f"{PYTHON_CMD} -m h8mail"
            except Exception as e2:
                h8mail_error = str(e2)[:200]
    elif h8mail_cmd:
        h8mail_ok = True
        h8mail_path = h8mail_cmd
        h8mail_version = "cli"
    else:
        h8mail_error = "not found — install with: pip install h8mail"

    return {
        "maigret": {
            "available": maigret_ok,
            "path": maigret_path or "not found",
            "version": maigret_version,
            "error": maigret_error,
        },
        "tookie": {
            "available": tookie_ok,
            "path": tookie_path or "not found",
            "version": tookie_version,
            "error": tookie_error,
            "note": "Tookie-OSINT V4 — High-performance username enumeration & webscraping",
        },
        "sherlock": {
            "available": sherlock_ok,
            "path": sherlock_path or "not found",
            "version": sherlock_version,
            "error": sherlock_error,
        },
        "blackbird": {
            "available": blackbird_ok,
            "path": bb_script or "not found",
            "dir": bb_dir,
            "error": blackbird_error,
        },
        "spiderfoot": {
            "available": spiderfoot_ok,
            "path": spiderfoot_path or "not found",
            "version": spiderfoot_version,
            "error": spiderfoot_error,
        },
        "ignorant": {
            "available": ignorant_ok,
            "path": ignorant_path or "not found",
            "version": ignorant_version,
            "error": ignorant_error,
            "note": "Phone registration check via the ignorant console script (GPL-3, separate process). Does not message the target.",
            "invocation": "subprocess",
            "license": "GPL-3.0",
            "version_pin": "1.2",
        },
        "holehe": {
            "available": holehe_ok,
            "path": holehe_path or "not found",
            "version": holehe_version,
            "error": holehe_error,
            "note": "Email registration check via the holehe console script (GPL-3, separate process). Does not notify the target.",
            "invocation": "subprocess",
            "license": "GPL-3.0",
        },
        "hibf": {
            "available": True,
            "path": f"{HIBF_BASE_URL}/api/search/text",
            "version": "frontend-api",
            "error": None,
            "note": (
                "License plate → public Flock LE search audit logs "
                "(Have I Been Flocked FOIA data — not a live camera hit)."
            ),
        },
        "toutatis": {
            "available": toutatis_ok,
            "package_installed": toutatis_pkg,
            "session_configured": session_configured,
            "path": toutatis_path or "not found",
            "version": toutatis_version,
            "error": toutatis_error,
            "note": (
                "Instagram username → public/obfuscated email & phone. "
                "Requires INSTAGRAM_SESSION_ID cookie."
            ),
        },
        "instaloader": {
            "available": instaloader_ok,
            "session_configured": session_configured,
            "path": instaloader_path or "not found",
            "version": instaloader_version,
            "error": instaloader_error,
            "note": (
                "Instagram username → bio, avatar, links. "
                "Uses INSTAGRAM_SESSION_ID when set (anonymous lookups are blocked)."
            ),
        },
        "exiftool": {
            "available": exiftool_ok,
            "path": exiftool_path,
            "version": exiftool_version,
            "error": exiftool_error,
            "note": "Image URL/file → EXIF metadata, camera fingerprinting & GPS reverse geocoding.",
        },
        "phone_intel": {
            "available": phone_intel_ok,
            "path": "native:phone_intel + phoneinfoga subprocess when installed",
            "version": phone_intel_version,
            "error": phone_intel_error,
            "phoneinfoga": {
                "version": "2.11.0",
                "license": "GPL-3.0",
                "invocation": "subprocess",
                "binary": shutil.which("phoneinfoga") or os.getenv("PHONEINFOGA_PATH") or None,
            },
            "apis_configured": {
                "veriphone": bool((os.getenv("VERIPHONE_API_KEY") or "").strip()),
                "numverify": bool((os.getenv("NUMVERIFY_API_KEY") or "").strip()),
                "serpapi": bool((os.getenv("SERPAPI_KEY") or "").strip()),
                "github": bool((os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()),
            },
            "note": "Unified passive phone recon (PhoneInfoga + PhoneIntel + SearchPhone + phonsint). Never sends SMS.",
        },
        "ghunt": {
            "available": ghunt_ok,
            "package_installed": ghunt_pkg,
            "creds_configured": ghunt_creds_ok,
            "path": ghunt_path or "not found",
            "version": ghunt_version,
            "error": ghunt_error,
            "note": (
                "Google email → GAIA, Maps reviews, linked services. "
                "Requires `docker exec -it shamrock-osint-worker ghunt login` (Companion paste). "
                "Not a phone ping."
            ),
        },
        "h8mail": {
            "available": h8mail_ok,
            "path": h8mail_path or "not found",
            "version": h8mail_version,
            "error": h8mail_error,
            "local_breach_dir": bool((os.getenv("H8MAIL_LOCAL_BREACH_DIR") or "").strip()),
            "note": (
                "Email → breach/dump sources. Optional H8MAIL_LOCAL_BREACH_DIR and Hunter.io key. "
                "Does not email the target. Passwords are not written to logs."
            ),
        },
        "whatsmyname": _probe_whatsmyname(),
        "ready_for_scans": (
            maigret_ok
            or tookie_ok
            or sherlock_ok
            or blackbird_ok
            or spiderfoot_ok
            or ignorant_ok
            or holehe_ok
            or toutatis_ok
            or instaloader_ok
            or exiftool_ok
            or phone_intel_ok
            or ghunt_ok
            or h8mail_ok
            or bool(_probe_whatsmyname().get("available"))
        ),
        "worker": True,
        "version": "2.6.0",
        "defaults": {
            "maigret_default": True,
            "tookie_default": True,
            "sherlock_default": True,
            "blackbird_default": False,
            "spiderfoot_default": False,
            "ignorant_default": False,
            "holehe_default": False,
            "toutatis_default": False,
            "blackbird_on_email": True,
            "holehe_on_email": True,
            "ghunt_on_email": True,
            "h8mail_on_email": True,
            "hibf_on_plate": True,
            "spiderfoot_on_phone": True,
            "ignorant_on_phone": True,
            "toutatis_on_username": True,
            "no_recursion": MAIGRET_NO_RECURSION,
        },
    }


# ══════════════════════════════════════════════════════════════════════════════
# Parsers
# ══════════════════════════════════════════════════════════════════════════════

def parse_maigret_json(raw: Any) -> List[Dict]:
    accounts: List[Dict] = []
    if not raw:
        return accounts
    if isinstance(raw, dict) and "sites" in raw and isinstance(raw["sites"], dict):
        sites = raw["sites"]
    elif isinstance(raw, dict):
        sites = raw
    else:
        return accounts

    for site_name, site_data in sites.items():
        if not isinstance(site_data, dict):
            continue
        if site_name in ("username", "type", "generated_at"):
            continue
        status_blob = site_data.get("status", {})
        if isinstance(status_blob, dict):
            st = str(status_blob.get("status") or status_blob.get("id") or "").lower().strip()
            url = status_blob.get("url") or site_data.get("url_user") or ""
            uname = status_blob.get("username") or site_data.get("username") or ""
            ids = status_blob.get("ids") or site_data.get("ids") or {}
        else:
            st = str(status_blob or "").lower().strip()
            url = site_data.get("url_user") or site_data.get("url") or ""
            uname = site_data.get("username") or ""
            ids = site_data.get("ids") or {}
        if st not in ("found", "claimed"):
            continue
        accounts.append({
            "platform": str(site_name),
            "url": url,
            "username": uname,
            "profile_data": ids if isinstance(ids, dict) else {},
            "source": "maigret",
            "confidence": "found",
            "category": _categorize_platform(site_name),
            "relevance": "unreviewed",
        })
    return accounts


def parse_tookie_json(raw: Any) -> List[Dict]:
    """
    Parse Tookie-OSINT JSON output (dict or list of site findings).
    Tookie-OSINT returns findings across social & web services.
    """
    accounts: List[Dict] = []
    if not raw:
        return accounts

    VALID_STATUSES = {"claimed", "found", "taken", "active", "200", "ok", "exists", "true"}

    def _is_found(val: Any) -> bool:
        if not val:
            return False
        s = str(val).strip().lower()
        return s in VALID_STATUSES or any(w in s for w in ("claimed", "found", "taken"))

    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            st = item.get("status") or item.get("exists") or item.get("claim") or item.get("result")
            if not _is_found(st):
                continue
            platform = str(item.get("site") or item.get("site_name") or item.get("platform") or item.get("name") or "Unknown")
            url = item.get("url") or item.get("url_user") or item.get("link") or ""
            username = item.get("username") or item.get("user") or ""
            accounts.append({
                "platform": platform,
                "url": url,
                "username": username,
                "profile_data": item.get("data") or item.get("metadata") or {},
                "source": "tookie",
                "confidence": "found",
                "category": _categorize_platform(platform),
                "relevance": "unreviewed",
            })
        return accounts

    if isinstance(raw, dict):
        for site_name, site_data in raw.items():
            if site_name in ("summary", "stats", "metadata", "target"):
                continue
            if not isinstance(site_data, dict):
                continue
            st = site_data.get("status") or site_data.get("exists") or site_data.get("claim") or site_data.get("result")
            if not _is_found(st):
                continue
            url = site_data.get("url") or site_data.get("url_user") or site_data.get("link") or ""
            username = site_data.get("username") or site_data.get("user") or ""
            accounts.append({
                "platform": str(site_name),
                "url": url,
                "username": username,
                "profile_data": site_data,
                "source": "tookie",
                "confidence": "found",
                "category": _categorize_platform(str(site_name)),
                "relevance": "unreviewed",
            })
    return accounts


def parse_sherlock_json(raw: Any) -> List[Dict]:
    """
    Parse Sherlock JSON output (dict of site_name → {url_user, exists/status, ...}
    or list of site items).
    Supports standard sherlock-project output where status is in `exists`, `status`, or `claim`.
    """
    accounts: List[Dict] = []
    if not raw:
        return accounts

    VALID_STATUSES = {"claimed", "found", "taken", "active", "200", "ok"}

    def _is_claimed(val: Any) -> bool:
        if not val:
            return False
        s = str(val).strip().lower()
        return s in VALID_STATUSES or any(w in s for w in ("claimed", "found", "taken"))

    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            st = item.get("status") or item.get("exists") or item.get("claim")
            if not _is_claimed(st):
                continue
            site_name = str(item.get("site") or item.get("site_name") or item.get("platform") or "Unknown")
            url = item.get("url_user") or item.get("url") or item.get("url_main") or ""
            resp_time = item.get("response_time_s")
            profile_data = {"response_time_s": resp_time} if resp_time is not None else {}
            accounts.append({
                "platform": site_name,
                "url": url,
                "username": item.get("username", ""),
                "profile_data": profile_data,
                "source": "sherlock",
                "confidence": "found",
                "category": _categorize_platform(site_name),
                "relevance": "unreviewed",
            })
        return accounts

    if not isinstance(raw, dict):
        return accounts

    for site_name, site_data in raw.items():
        if not isinstance(site_data, dict):
            continue
        st = site_data.get("status") or site_data.get("exists") or site_data.get("claim")
        if not _is_claimed(st):
            continue
        url = site_data.get("url_user") or site_data.get("url") or site_data.get("url_main") or ""
        resp_time = site_data.get("response_time_s")
        profile_data = {"response_time_s": resp_time} if resp_time is not None else {}
        accounts.append({
            "platform": str(site_name),
            "url": url,
            "username": site_data.get("username", ""),
            "profile_data": profile_data,
            "source": "sherlock",
            "confidence": "found",
            "category": _categorize_platform(site_name),
            "relevance": "unreviewed",
        })
    return accounts


def parse_sherlock_csv(csv_path: str) -> List[Dict]:
    """Parse Sherlock CSV output file (username,name,url_user,status,response_time_s)."""
    accounts: List[Dict] = []
    if not os.path.isfile(csv_path):
        return accounts
    try:
        with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f)
            for row in reader:
                st = str(row.get("exists") or row.get("status") or row.get("Status") or "").strip().lower()
                # Sherlock CSV "exists" is often Claimed/Available; some builds emit true/false
                if st in ("claimed", "found", "taken", "200", "ok", "true", "yes", "1"):
                    platform = str(row.get("name") or row.get("site") or row.get("platform") or "Unknown")
                    url = str(row.get("url_user") or row.get("url") or "")
                    user = str(row.get("username") or "")
                    resp_time = row.get("response_time_s")
                    profile_data = {"response_time_s": resp_time} if resp_time else {}
                    accounts.append({
                        "platform": platform,
                        "url": url,
                        "username": user,
                        "profile_data": profile_data,
                        "source": "sherlock",
                        "confidence": "found",
                        "category": _categorize_platform(platform),
                        "relevance": "unreviewed",
                    })
    except Exception as exc:
        log.warning("Failed to parse Sherlock CSV file %s: %s", csv_path, exc)
    return accounts



def parse_spiderfoot_json(raw: Any) -> tuple[List[Dict], List[Dict]]:
    """
    Parse SpiderFoot JSON output.
    Returns (accounts, entities).
    SpiderFoot outputs correlations as list of dicts with keys:
      type, data, module, source, confidence
    """
    accounts: List[Dict] = []
    entities: List[Dict] = []

    if not raw:
        return accounts, entities

    results = raw if isinstance(raw, list) else raw.get("results", []) if isinstance(raw, dict) else []

    # SpiderFoot event types that map to social accounts
    social_types = {
        "SOCIAL_MEDIA", "ACCOUNT_EXTERNAL_OWNED",
        "SOCIAL_MEDIA - Profile", "USERNAME",
    }
    # Entity types
    entity_type_map = {
        "EMAILADDR": "email",
        "EMAIL_ADDRESS": "email",
        "PHONE_NUMBER": "phone",
        "PHONE": "phone",
        "PHYSICAL_ADDRESS": "address",
        "GEOINFO": "address",
        "HUMAN_NAME": "name",
        "DOMAIN_NAME": "domain",
        "IP_ADDRESS": "ip",
        "INTERNET_NAME": "domain",
        "AFFILIATE_DOMAIN_NAME": "domain",
        "COMPANY_NAME": "organization",
        "ORGANIZATION": "organization",
    }

    for item in results:
        if not isinstance(item, dict):
            continue
        event_type = item.get("type") or item.get("event_type") or ""
        data = item.get("data") or item.get("value") or ""
        module = item.get("module") or item.get("source_module") or ""
        confidence = item.get("confidence") or "medium"

        if event_type in social_types or "SOCIAL" in event_type.upper():
            # Extract URL if present
            url = data if data.startswith("http") else ""
            platform = _extract_platform_from_url(url) if url else event_type
            accounts.append({
                "platform": platform,
                "url": url,
                "username": "",
                "profile_data": {"module": module},
                "source": "spiderfoot",
                "confidence": "found" if confidence in ("high", "100") else "likely",
                "category": "social",
                "relevance": "unreviewed",
            })
        elif event_type.upper() in entity_type_map or any(
            k in event_type.upper() for k in entity_type_map
        ):
            etype = entity_type_map.get(event_type.upper(), "other")
            if etype == "other":
                for k, v in entity_type_map.items():
                    if k in event_type.upper():
                        etype = v
                        break
            entities.append({
                "type": etype,
                "value": str(data)[:500],
                "source": "spiderfoot",
                "module": module,
                "confidence": str(confidence).lower() if confidence else "medium",
                "context": event_type,
                "relevance": "unreviewed",
            })

    return accounts, entities


def parse_blackbird_json(raw: Any) -> List[Dict]:
    accounts: List[Dict] = []
    if isinstance(raw, list):
        results = raw
    elif isinstance(raw, dict):
        results = raw.get("results") or raw.get("sites") or raw.get("accounts") or []
        if not results and raw.get("name") and raw.get("url"):
            results = [raw]
    else:
        return accounts

    for item in results:
        if not isinstance(item, dict):
            continue
        st = str(item.get("status") or item.get("Status") or "FOUND").upper()
        if st in ("NOT FOUND", "NOT_FOUND", "FALSE", "0"):
            continue
        platform = item.get("name") or item.get("site") or item.get("platform") or "Unknown"
        url = item.get("url") or item.get("app") or ""
        if not url and not platform:
            continue
        accounts.append({
            "platform": str(platform),
            "url": str(url),
            "username": item.get("username") or item.get("user") or "",
            "profile_data": item.get("metadata") or item.get("data") or {},
            "source": "blackbird",
            "confidence": "found",
            "category": _categorize_platform(str(platform)),
            "relevance": "unreviewed",
        })
    return accounts


def parse_ignorant_results(
    raw: Any,
    *,
    country_code: str = "",
    national: str = "",
) -> Tuple[List[Dict], List[Dict]]:
    """
    Parse ignorant module output into (accounts, entities).

    Only sites with exists=True become accounts. Rate-limited sites are omitted
    from accounts but counted in profile_data of a summary entity when useful.
    """
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not raw:
        return accounts, entities

    results = raw if isinstance(raw, list) else raw.get("results") or []
    e164 = f"+{country_code}{national}" if country_code and national else ""
    rate_limited: List[str] = []
    checked: List[str] = []

    for item in results:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "unknown")
        domain = str(item.get("domain") or f"{name}.com")
        checked.append(name)
        if item.get("rateLimit"):
            if name.lower() != "snapchat":
                rate_limited.append(name)
            continue
        if not item.get("exists"):
            continue
        platform = name.capitalize() if name.islower() else name
        accounts.append({
            "platform": platform,
            "url": f"https://{domain}",
            "username": "",
            "profile_data": {
                "phone_registered": True,
                "method": item.get("method") or "",
                "e164": e164,
                "country_code": country_code,
                "check": "ignorant_phone_registration",
            },
            "source": "ignorant",
            "confidence": "found",
            "category": _categorize_platform(platform),
            "relevance": "unreviewed",
        })

    if e164:
        entities.append({
            "type": "phone",
            "value": e164,
            "source": "ignorant",
            "module": "phone_check",
            "confidence": "high" if accounts else "medium",
            "context": (
                f"Checked {', '.join(checked) or 'modules'}"
                + (f"; rate-limited: {', '.join(rate_limited)}" if rate_limited else "")
            ),
            "relevance": "unreviewed",
        })
    return accounts, entities


def parse_holehe_results(raw: Any, *, email: str = "") -> Tuple[List[Dict], List[Dict]]:
    """
    Parse holehe module output into (accounts, entities).

    Only sites with exists=True become accounts. Recovery hints stay on
    profile_data for staff; callers must not log them.
    """
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not raw:
        return accounts, entities

    results = raw if isinstance(raw, list) else raw.get("results") or []
    rate_limited: List[str] = []
    checked: List[str] = []

    for item in results:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "unknown")
        domain = str(item.get("domain") or f"{name}.com")
        checked.append(name)
        if item.get("rateLimit"):
            rate_limited.append(name)
            continue
        if not item.get("exists"):
            continue
        platform = name.capitalize() if name.islower() else name
        pd: Dict[str, Any] = {
            "email_registered": True,
            "check": "holehe_email_registration",
        }
        rec = item.get("emailrecovery")
        phone_hint = item.get("phoneNumber")
        if rec:
            pd["email_recovery_hint"] = str(rec)
        if phone_hint:
            pd["phone_hint"] = str(phone_hint)
        others = item.get("others")
        if others:
            pd["others"] = others
        accounts.append({
            "platform": platform,
            "url": f"https://{domain}",
            "username": "",
            "profile_data": pd,
            "source": "holehe",
            "confidence": "found",
            "category": _categorize_platform(platform),
            "relevance": "unreviewed",
        })

    if email and "@" in email:
        local, _, domain = email.partition("@")
        redacted = f"{local[:1]}***@{domain}" if local else "***"
        entities.append({
            "type": "email",
            "value": redacted,
            "source": "holehe",
            "module": "email_check",
            "confidence": "high" if accounts else "medium",
            "context": (
                f"Checked {len(checked)} sites"
                + (f"; registered on {len(accounts)}" if accounts else "")
                + (f"; rate-limited: {', '.join(rate_limited[:8])}" if rate_limited else "")
            ),
            "relevance": "unreviewed",
        })
    return accounts, entities


def parse_ghunt_email_json(raw: Any) -> Tuple[List[Dict], List[Dict]]:
    """Pull accounts/entities from `ghunt email --json` without logging PII."""
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not isinstance(raw, dict) or not raw:
        return accounts, entities

    emails: List[str] = []
    names: List[str] = []
    phones: List[str] = []
    addresses: List[str] = []
    gaia_ids: List[str] = []
    photos = 0
    services: List[str] = []

    def _walk(obj: Any) -> None:
        nonlocal photos
        if isinstance(obj, dict):
            for k, v in obj.items():
                lk = str(k).lower()
                if lk in ("email", "emails") and isinstance(v, str) and "@" in v:
                    emails.append(v.strip())
                elif lk in ("fullname", "full_name", "displayname", "display_name") and isinstance(v, str) and len(v) > 2:
                    names.append(v.strip())
                elif lk in ("phone", "phonenumber", "phone_number") and isinstance(v, str) and len(re.sub(r"\D", "", v)) >= 7:
                    phones.append(v.strip())
                elif lk in ("address", "formattedaddress", "formatted_address") and isinstance(v, str) and len(v) > 6:
                    addresses.append(v.strip())
                elif lk in ("gaiaid", "gaia_id", "personid", "person_id") and isinstance(v, str) and v.strip():
                    gaia_ids.append(v.strip())
                elif lk in ("profilephoto", "profile_photo", "photo", "url") and isinstance(v, str) and "googleusercontent" in v:
                    photos += 1
                elif lk in ("app", "service", "servicename") and isinstance(v, str) and 2 < len(v) < 40:
                    services.append(v.strip())
                if isinstance(v, dict) and "value" in v and isinstance(v.get("value"), str):
                    val = v["value"].strip()
                    if "@" in val:
                        emails.append(val)
                    elif "name" in lk and len(val) > 2:
                        names.append(val)
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(raw)

    def _uniq(seq: List[str]) -> List[str]:
        seen = set()
        out = []
        for x in seq:
            k = x.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(x)
        return out

    emails = _uniq(emails)
    names = _uniq(names)
    phones = _uniq(phones)
    addresses = _uniq(addresses)
    gaia_ids = _uniq(gaia_ids)
    services = _uniq(services)

    pd: Dict[str, Any] = {
        "google_account": True,
        "has_location": bool(addresses),
        "photo_count": photos,
        "service_count": len(services),
        "maps_review_locations": len(addresses),
    }
    if names:
        pd["display_name"] = names[0]
    if gaia_ids:
        pd["gaia_id"] = gaia_ids[0]
    accounts.append({
        "platform": "Google",
        "url": "",
        "username": emails[0] if emails else "",
        "profile_data": pd,
        "source": "ghunt",
        "confidence": "found",
        "category": "professional",
        "relevance": "unreviewed",
    })
    if addresses:
        accounts.append({
            "platform": "Google Maps",
            "url": "",
            "username": "",
            "profile_data": {
                "has_location": True,
                "location_count": len(addresses),
                "addresses": addresses[:12],
            },
            "source": "ghunt",
            "confidence": "likely",
            "category": "other",
            "relevance": "unreviewed",
        })
    for addr in addresses[:12]:
        entities.append({
            "type": "address",
            "value": addr,
            "source": "ghunt",
            "module": "maps",
            "confidence": "medium",
            "relevance": "unreviewed",
        })
    for em in emails[:6]:
        entities.append({
            "type": "email",
            "value": em,
            "source": "ghunt",
            "module": "people",
            "confidence": "high",
            "relevance": "unreviewed",
        })
    for ph in phones[:6]:
        entities.append({
            "type": "phone",
            "value": ph,
            "source": "ghunt",
            "module": "people",
            "confidence": "medium",
            "relevance": "unreviewed",
        })
    for nm in names[:3]:
        entities.append({
            "type": "name",
            "value": nm,
            "source": "ghunt",
            "module": "people",
            "confidence": "medium",
            "relevance": "unreviewed",
        })
    return accounts, entities


def parse_h8mail_json(raw: Any, *, email: str = "") -> Tuple[List[Dict], List[Dict]]:
    """Parse h8mail JSON. Passwords stay out of accounts; only pwned flags + source names."""
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not raw:
        return accounts, entities

    targets: Dict[str, Any] = {}
    if isinstance(raw, dict):
        targets = raw.get("targets") or raw.get("data") or {}
        if not isinstance(targets, dict):
            targets = {}
        if not targets and any(isinstance(v, dict) and "data" in v for v in raw.values()):
            targets = {k: v for k, v in raw.items() if isinstance(v, dict)}
    if not isinstance(targets, dict):
        return accounts, entities

    seen_sources: set = set()
    pwned = 0
    for _target, blob in targets.items():
        if not isinstance(blob, dict):
            continue
        rows = blob.get("data") or blob.get("leaks") or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            source = ""
            payload = ""
            if isinstance(row, (list, tuple)) and row:
                source = str(row[0] or "").strip()
                payload = str(row[1] if len(row) > 1 else "")
            elif isinstance(row, dict):
                source = str(row.get("source") or row.get("name") or "").strip()
                payload = str(row.get("data") or row.get("line") or "")
            elif isinstance(row, str):
                source = row.strip()
            if not source:
                continue
            key = source.lower()
            if key in seen_sources:
                continue
            seen_sources.add(key)
            pwned += 1
            has_password = bool(payload and ":" in payload)
            accounts.append({
                "platform": f"Breach:{source}",
                "url": "",
                "username": "",
                "profile_data": {
                    "pwned": True,
                    "has_password": has_password,
                    "source": source,
                },
                "source": "h8mail",
                "confidence": "found",
                "category": "other",
                "relevance": "unreviewed",
            })
            entities.append({
                "type": "breach",
                "value": source,
                "source": "h8mail",
                "module": "breach",
                "confidence": "high",
                "relevance": "unreviewed",
            })
    if email and "@" in email:
        local, _, domain = email.partition("@")
        redacted = f"{local[:1]}***@{domain}" if local else "***"
        entities.insert(0, {
            "type": "email",
            "value": redacted,
            "source": "h8mail",
            "module": "target",
            "confidence": "high" if pwned else "medium",
            "context": f"{pwned} breach source(s)",
            "relevance": "unreviewed",
        })
    return accounts, entities


def parse_toutatis_user(
    user: Dict[str, Any],
    *,
    lookup: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Map Toutatis Instagram user dict + optional advanced_lookup into
    (accounts, entities). Redacts nothing in structured fields — callers
    must not log PII.
    """
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not user or not isinstance(user, dict):
        return accounts, entities

    username = str(user.get("username") or "").strip()
    if not username:
        return accounts, entities

    public_email = (user.get("public_email") or "").strip() or None
    public_phone = None
    if user.get("public_phone_number"):
        cc = str(user.get("public_phone_country_code") or "").strip()
        num = str(user.get("public_phone_number") or "").strip()
        public_phone = f"+{cc} {num}".strip() if cc else num

    obfuscated_email = None
    obfuscated_phone = None
    if isinstance(lookup, dict):
        obfuscated_email = (lookup.get("obfuscated_email") or "").strip() or None
        op = lookup.get("obfuscated_phone")
        if op is not None and str(op).strip():
            obfuscated_phone = str(op).strip()

    pic = ""
    try:
        pic = (user.get("hd_profile_pic_url_info") or {}).get("url") or ""
    except Exception:
        pic = ""

    profile_data = {
        "user_id": str(user.get("userID") or user.get("pk") or user.get("id") or ""),
        "full_name": user.get("full_name") or "",
        "biography": (user.get("biography") or "")[:500],
        "is_private": bool(user.get("is_private")),
        "is_verified": bool(user.get("is_verified")),
        "is_business": bool(user.get("is_business")),
        "follower_count": user.get("follower_count"),
        "following_count": user.get("following_count"),
        "media_count": user.get("media_count"),
        "external_url": user.get("external_url") or "",
        "public_email": public_email,
        "public_phone": public_phone,
        "obfuscated_email": obfuscated_email,
        "obfuscated_phone": obfuscated_phone,
        "profile_pic": pic,
        "is_whatsapp_linked": user.get("is_whatsapp_linked"),
    }

    accounts.append({
        "platform": "Instagram",
        "url": f"https://www.instagram.com/{username}/",
        "username": username,
        "profile_data": profile_data,
        "source": "toutatis",
        "confidence": "found",
        "category": "social",
        "relevance": "unreviewed",
    })

    if public_email:
        entities.append({
            "type": "email",
            "value": public_email,
            "source": "toutatis",
            "module": "public_email",
            "confidence": "high",
            "context": f"@{username} public_email",
            "relevance": "unreviewed",
        })
    if obfuscated_email:
        entities.append({
            "type": "email",
            "value": obfuscated_email,
            "source": "toutatis",
            "module": "obfuscated_email",
            "confidence": "medium",
            "context": f"@{username} obfuscated_email",
            "relevance": "unreviewed",
        })
    if public_phone:
        entities.append({
            "type": "phone",
            "value": public_phone,
            "source": "toutatis",
            "module": "public_phone",
            "confidence": "high",
            "context": f"@{username} public_phone",
            "relevance": "unreviewed",
        })
    if obfuscated_phone:
        entities.append({
            "type": "phone",
            "value": obfuscated_phone,
            "source": "toutatis",
            "module": "obfuscated_phone",
            "confidence": "medium",
            "context": f"@{username} obfuscated_phone",
            "relevance": "unreviewed",
        })
    if profile_data.get("full_name"):
        entities.append({
            "type": "name",
            "value": str(profile_data["full_name"])[:200],
            "source": "toutatis",
            "module": "full_name",
            "confidence": "medium",
            "context": f"@{username}",
            "relevance": "unreviewed",
        })

    return accounts, entities


def _categorize_platform(name: str) -> str:
    """Categorize a platform name into a category."""
    name_lower = name.lower()
    social = {"facebook", "twitter", "instagram", "tiktok", "snapchat", "linkedin", "pinterest", "tumblr", "mastodon", "threads", "x"}
    forum = {"reddit", "quora", "stackoverflow", "hackernews", "4chan", "discord"}
    dating = {"tinder", "bumble", "okcupid", "pof", "hinge", "match"}
    professional = {"linkedin", "github", "gitlab", "behance", "dribbble", "upwork", "fiverr"}

    if any(s in name_lower for s in social):
        return "social"
    if any(s in name_lower for s in forum):
        return "forum"
    if any(s in name_lower for s in dating):
        return "dating"
    if any(s in name_lower for s in professional):
        return "professional"
    return "other"


def _extract_platform_from_url(url: str) -> str:
    """Extract platform name from URL."""
    try:
        from urllib.parse import urlparse
        host = urlparse(url).netloc.lower().removeprefix("www.")
        parts = host.split(".")
        if len(parts) >= 2:
            return parts[-2].capitalize()
    except Exception:
        pass
    return "Unknown"


# ══════════════════════════════════════════════════════════════════════════════
# Engine Runners
# ══════════════════════════════════════════════════════════════════════════════

def _copy_maigret_resources_db(db_path: str) -> None:
    """Copy Maigret's bundled data.json. Prefer the Maigret venv so the app env stays clean."""
    if os.path.isfile(db_path):
        return
    snippet = (
        "import os, shutil, sys\n"
        "import maigret\n"
        "pkg = os.path.dirname(getattr(maigret, '__file__', '') or '')\n"
        "src = os.path.join(pkg, 'resources', 'data.json')\n"
        "dest = sys.argv[1]\n"
        "if os.path.isfile(src) and not os.path.isfile(dest):\n"
        "    os.makedirs(os.path.dirname(dest), exist_ok=True)\n"
        "    shutil.copy2(src, dest)\n"
    )
    py = isolated_python("MAIGRET_PYTHON", "/opt/venvs/maigret/bin/python")
    if py:
        try:
            subprocess.run(
                [py, "-c", snippet, db_path],
                check=False,
                timeout=30,
                capture_output=True,
            )
        except Exception:
            pass
        if os.path.isfile(db_path):
            return
    try:
        import maigret as _maigret_mod
        pkg_dir = os.path.dirname(getattr(_maigret_mod, "__file__", "") or "")
        src_db = os.path.join(pkg_dir, "resources", "data.json")
        if os.path.isfile(src_db) and not os.path.isfile(db_path):
            shutil.copy2(src_db, db_path)
    except Exception:
        pass


async def run_maigret(
    username: str,
    deep: bool = False,
    tmpdir: str = "",
    top_sites: Optional[int] = None,
    site_timeout: Optional[int] = None,
    all_sites: bool = False,
) -> Dict[str, Any]:
    """Run Maigret for a single username."""
    result_meta: Dict[str, Any] = {
        "tool": "maigret", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [], "quality": {},
    }
    if not username or len(username) < 2:
        result_meta["error"] = "username too short"
        return result_meta

    maigret_cmd = resolve_maigret_cmd()
    if not maigret_cmd:
        result_meta["error"] = "maigret not installed"
        return result_meta

    safe_user = re.sub(r"[^\w.\-]", "_", username)[:64]
    out_dir = tmpdir or tempfile.mkdtemp(prefix="maigret_")
    maigret_home = os.path.join(out_dir, ".maigret_home")
    os.makedirs(os.path.join(maigret_home, ".cache"), exist_ok=True)
    db_path = os.path.join(maigret_home, "data.json")
    _copy_maigret_resources_db(db_path)

    if maigret_cmd == "python-module":
        cmd = [PYTHON_CMD, "-m", "maigret"]
    else:
        cmd = [maigret_cmd]

    eff_timeout = max(5, min(30, int(site_timeout))) if site_timeout is not None else MAIGRET_SITE_TIMEOUT
    cmd += [
        username, "-J", "simple", "-fo", out_dir,
        "--timeout", str(eff_timeout),
        "--no-progressbar", "--no-color",
    ]
    if MAIGRET_NO_RECURSION:
        cmd += ["--no-recursion"]
    if MAIGRET_NO_AUTOUPDATE:
        cmd += ["--no-autoupdate"]
    if os.path.isfile(db_path):
        cmd += ["--db", db_path]
    if all_sites:
        cmd += ["--all-sites"]
    elif top_sites is not None:
        cmd += ["--top-sites", str(max(20, min(1500, int(top_sites))))]
    else:
        cmd += maigret_site_args(deep)

    log.info("Maigret scan for %s deep=%s", _redact(username), deep)

    child_env = os.environ.copy()
    child_env["HOME"] = maigret_home
    child_env["XDG_CACHE_HOME"] = os.path.join(maigret_home, ".cache")
    child_env["XDG_CONFIG_HOME"] = os.path.join(maigret_home, ".config")

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_env, cwd=out_dir,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=MAIGRET_TIMEOUT)
        stderr_s = (stderr or b"").decode("utf-8", errors="replace")
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")
        quality = assess_maigret_quality(stderr_s, stdout_s)
        result_meta["quality"] = quality

        candidates = [
            os.path.join(out_dir, f"report_{username}_simple.json"),
            os.path.join(out_dir, f"report_{safe_user}_simple.json"),
        ]
        if os.path.isdir(out_dir):
            for fn in os.listdir(out_dir):
                if fn.endswith("_simple.json") or (fn.endswith(".json") and "simple" in fn):
                    candidates.append(os.path.join(out_dir, fn))

        report_path = None
        for p in candidates:
            if os.path.isfile(p) and (
                f"report_{username}" in os.path.basename(p)
                or f"report_{safe_user}" in os.path.basename(p)
            ):
                report_path = p
                break
        if not report_path:
            report_path = next((p for p in candidates if os.path.isfile(p)), None)

        if not report_path:
            result_meta["error"] = f"maigret no JSON report (exit {proc.returncode})"
            return result_meta

        with open(report_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        accounts = parse_maigret_json(raw)
        result_meta.update({"ok": True, "raw": raw, "accounts": accounts})
        if quality.get("degraded"):
            result_meta["warning"] = "maigret quality degraded"
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"maigret timed out after {MAIGRET_TIMEOUT}s"
    except FileNotFoundError:
        result_meta["error"] = f"maigret executable not found ({maigret_cmd})"
    except Exception as exc:
        result_meta["error"] = f"maigret error: {exc}"
    return result_meta


async def run_tookie(
    username: Union[str, List[str]],
    deep: bool = False,
    tmpdir: str = "",
    webscrape: Optional[bool] = None,
    threads: Optional[int] = None,
) -> Dict[str, Any]:
    """Run Tookie-OSINT for username(s). Performs high-performance username enumeration."""
    result_meta: Dict[str, Any] = {
        "tool": "tookie", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [],
    }

    if isinstance(username, str):
        target_users = [username.strip()] if username.strip() else []
    else:
        target_users = [u.strip() for u in (username or []) if u and len(u.strip()) >= 2]

    if not target_users:
        result_meta["error"] = "no valid usernames provided for tookie"
        return result_meta

    tookie_cmd = resolve_tookie_cmd()
    if not tookie_cmd:
        result_meta["error"] = "tookie-osint not installed"
        return result_meta

    out_dir = tmpdir or tempfile.mkdtemp(prefix="tookie_")

    tookie_py = isolated_python("TOOKIE_PYTHON", "/opt/venvs/tookie/bin/python") or PYTHON_CMD
    if tookie_cmd.endswith(".py"):
        cmd = [tookie_py, tookie_cmd]
    elif tookie_cmd.startswith("python-module"):
        mod_name = tookie_cmd.split(":", 1)[1] if ":" in tookie_cmd else "tookie"
        cmd = [tookie_py, "-m", mod_name]
    else:
        cmd = [tookie_cmd]

    eff_threads = str(max(4, min(30, int(threads)))) if threads is not None else ("15" if deep else "10")
    eff_webscrape = bool(webscrape) if webscrape is not None else bool(deep)
    u_arg = ",".join(target_users) if len(target_users) > 1 else target_users[0]

    cmd += ["-u", u_arg, "-o", "json", "-t", eff_threads]
    if eff_webscrape:
        cmd += ["-W"]

    log.info("Tookie-OSINT scan for %s deep=%s", [_redact(u) for u in target_users], deep)

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=out_dir,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=TOOKIE_TIMEOUT)
        stderr_s = (stderr or b"").decode("utf-8", errors="replace")
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")

        all_accounts: List[Dict[str, Any]] = []
        raw_data: Dict[str, Any] = {}

        json_files = []
        if os.path.isdir(out_dir):
            for fn in os.listdir(out_dir):
                if fn.endswith(".json"):
                    json_files.append(os.path.join(out_dir, fn))

        if json_files:
            for jp in json_files:
                try:
                    with open(jp, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    base_fn = os.path.basename(jp).removesuffix(".json")
                    raw_data[base_fn] = data
                    parsed = parse_tookie_json(data)
                    for acct in parsed:
                        if not acct.get("username") and len(target_users) == 1:
                            acct["username"] = target_users[0]
                    all_accounts.extend(parsed)
                except Exception as exc:
                    log.warning("Failed to parse Tookie JSON file %s: %s", jp, exc)

        if not json_files and stdout_s.strip():
            try:
                if stdout_s.strip().startswith(("{", "[")):
                    raw_obj = json.loads(stdout_s)
                    raw_data["stdout"] = raw_obj
                    parsed = parse_tookie_json(raw_obj)
                    all_accounts.extend(parsed)
            except Exception:
                pass

        accounts = dedupe_accounts(all_accounts)
        result_meta.update({"ok": True, "raw": raw_data, "accounts": accounts})
        if not accounts:
            result_meta["warning"] = f"tookie scanned {len(target_users)} username(s) but found 0 accounts"
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"tookie timed out after {TOOKIE_TIMEOUT}s"
    except FileNotFoundError:
        result_meta["error"] = f"tookie executable not found ({tookie_cmd})"
    except Exception as exc:
        result_meta["error"] = f"tookie error: {exc}"
    return result_meta


async def run_sherlock(
    username: Union[str, List[str]],
    deep: bool = False,
    tmpdir: str = "",
    site_timeout: Optional[int] = None,
    include_nsfw: bool = False,
) -> Dict[str, Any]:
    """Run Sherlock for one or multiple usernames."""
    result_meta: Dict[str, Any] = {
        "tool": "sherlock", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [],
    }

    if isinstance(username, str):
        target_users = [username.strip()] if username.strip() else []
    else:
        target_users = [u.strip() for u in (username or []) if u and len(u.strip()) >= 2]

    if not target_users:
        result_meta["error"] = "no valid usernames provided"
        return result_meta

    sherlock_cmd = resolve_sherlock_cmd()
    if not sherlock_cmd:
        result_meta["error"] = "sherlock not installed"
        return result_meta

    out_dir = tmpdir or tempfile.mkdtemp(prefix="sherlock_")

    if sherlock_cmd.startswith("python-module"):
        mod_name = sherlock_cmd.split(":", 1)[1] if ":" in sherlock_cmd else "sherlock_project"
        cmd = [PYTHON_CMD, "-m", mod_name]
    else:
        cmd = [sherlock_cmd]

    timeout_s = str(max(5, min(30, int(site_timeout)))) if site_timeout is not None else ("15" if deep else "10")
    cmd += [
        "--folderoutput", out_dir,
        "--csv",
        "--no-color",
        "--timeout", timeout_s,
    ]
    if include_nsfw:
        cmd += ["--nsfw"]
    cmd += target_users

    log.info("Sherlock scan for %s deep=%s", [_redact(u) for u in target_users], deep)

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=out_dir,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=SHERLOCK_TIMEOUT)
        stderr_s = (stderr or b"").decode("utf-8", errors="replace")
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")

        csv_files = []
        json_files = []
        if os.path.isdir(out_dir):
            for fn in os.listdir(out_dir):
                fp = os.path.join(out_dir, fn)
                if fn.endswith(".csv"):
                    csv_files.append(fp)
                elif fn.endswith(".json"):
                    json_files.append(fp)

        raw_outputs: Dict[str, Any] = {}
        all_accounts: List[Dict[str, Any]] = []

        if csv_files:
            for cp in csv_files:
                parsed = parse_sherlock_csv(cp)
                base_fn = os.path.basename(cp).removesuffix(".csv")
                raw_outputs[base_fn] = {"csv_file": cp, "found_count": len(parsed)}
                for acct in parsed:
                    if not acct.get("username") and len(target_users) == 1:
                        acct["username"] = target_users[0]
                all_accounts.extend(parsed)

        if json_files:
            for jp in json_files:
                try:
                    with open(jp, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    base_fn = os.path.basename(jp).removesuffix(".json")
                    raw_outputs[base_fn] = data
                    parsed = parse_sherlock_json(data)
                    for acct in parsed:
                        if not acct.get("username") and len(target_users) == 1:
                            acct["username"] = target_users[0]
                    all_accounts.extend(parsed)
                except Exception as exc:
                    log.warning("Failed to parse Sherlock JSON %s: %s", jp, exc)

        if not csv_files and not json_files:
            try:
                raw = json.loads(stdout_s) if stdout_s.strip().startswith(("{", "[")) else {}
            except Exception:
                raw = {}
            if raw:
                raw_outputs["stdout"] = raw
                all_accounts = parse_sherlock_json(raw)

        if not raw_outputs and proc.returncode != 0 and not all_accounts:
            result_meta["error"] = f"sherlock failed (exit {proc.returncode}): {stderr_s[:200] or stdout_s[:200]}"
            return result_meta

        accounts = dedupe_accounts(all_accounts)
        result_meta.update({"ok": True, "raw": raw_outputs, "accounts": accounts})
        if not accounts:
            result_meta["warning"] = f"sherlock scanned {len(target_users)} username(s) but found 0 accounts"
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"sherlock timed out after {SHERLOCK_TIMEOUT}s"
    except FileNotFoundError:
        result_meta["error"] = f"sherlock executable not found ({sherlock_cmd})"
    except Exception as exc:
        result_meta["error"] = f"sherlock error: {exc}"
    return result_meta


async def run_spiderfoot(
    *,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    full_name: Optional[str] = None,
    username: Optional[str] = None,
    deep: bool = False,
) -> Dict[str, Any]:
    """Run SpiderFoot CLI scan."""
    result_meta: Dict[str, Any] = {
        "tool": "spiderfoot", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [], "entities": [],
    }

    if not any([email, phone, full_name, username]):
        result_meta["error"] = "no target provided for SpiderFoot"
        return result_meta

    sf_cmd = resolve_spiderfoot()
    if not sf_cmd:
        result_meta["error"] = "spiderfoot not installed"
        return result_meta

    out_dir = tempfile.mkdtemp(prefix="spiderfoot_")
    output_file = os.path.join(out_dir, "sf_results.json")

    # Build target — SpiderFoot accepts various target types
    target = email or phone or full_name or username or ""

    sf_py = isolated_python("SPIDERFOOT_PYTHON", "/opt/venvs/spiderfoot/bin/python") or PYTHON_CMD
    if sf_cmd == "python-module":
        cmd = [sf_py, "-m", "spiderfoot"]
    else:
        cmd = [sf_py, sf_cmd] if sf_cmd.endswith(".py") else [sf_cmd]

    # SpiderFoot CLI mode: sf.py -s <target> -o json -q
    cmd += [
        "-s", target,
        "-o", "json",
        "-q",  # quiet mode
    ]

    # Module selection based on depth
    if not deep:
        # Quick scan: use only passive/safe modules
        modules = [
            "sfp_accounts", "sfp_emailformat", "sfp_hunter",
            "sfp_fullcontact", "sfp_social_media",
            "sfp_names", "sfp_phone",
        ]
        cmd += ["-m", ",".join(modules)]

    log.info("SpiderFoot scan for target=%s deep=%s", _redact(target), deep)

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=out_dir,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=SPIDERFOOT_TIMEOUT)
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")
        stderr_s = (stderr or b"").decode("utf-8", errors="replace")

        # Parse JSON output from stdout
        raw = {}
        try:
            if stdout_s.strip().startswith(("[", "{")):
                raw = json.loads(stdout_s)
            elif os.path.isfile(output_file):
                with open(output_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
        except json.JSONDecodeError:
            # Try line-by-line JSON (JSONL format)
            results = []
            for line in stdout_s.strip().split("\n"):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        results.append(json.loads(line))
                    except Exception:
                        pass
            if results:
                raw = {"results": results}

        if not raw:
            result_meta["error"] = f"spiderfoot no parseable output (exit {proc.returncode})"
            result_meta["stderr_tail"] = stderr_s[-400:]
            return result_meta

        accounts, entities = parse_spiderfoot_json(raw)
        result_meta.update({
            "ok": True,
            "raw": raw if isinstance(raw, dict) else {"results": raw},
            "accounts": accounts,
            "entities": entities,
        })
        if not accounts and not entities:
            result_meta["warning"] = "spiderfoot ran but found 0 results"
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"spiderfoot timed out after {SPIDERFOOT_TIMEOUT}s"
    except FileNotFoundError:
        result_meta["error"] = f"spiderfoot not found at {sf_cmd}"
    except Exception as exc:
        result_meta["error"] = f"spiderfoot error: {exc}"
    return result_meta


async def run_toutatis(
    usernames: List[str],
    *,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run Toutatis Instagram enrichment for one or more usernames.

    Requires a valid Instagram ``sessionid`` cookie
    (``INSTAGRAM_SESSION_ID`` / ``TOUTATIS_SESSION_ID``).
    Never logs the session cookie or recovered PII at INFO level.
    """
    result_meta: Dict[str, Any] = {
        "tool": "toutatis",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
    }

    users = [
        re.sub(r"^@", "", (u or "").strip())
        for u in (usernames or [])
        if u and len((u or "").strip()) >= 2
    ]
    users = users[:MAX_TOUTATIS_USERNAMES]
    if not users:
        result_meta["error"] = "no usernames provided for toutatis"
        return result_meta

    if not resolve_toutatis():
        result_meta["error"] = "toutatis not installed"
        return result_meta

    sid = (session_id or get_instagram_session_id()).strip()
    if not sid:
        result_meta["error"] = (
            "INSTAGRAM_SESSION_ID not set — add Instagram browser cookie "
            "'sessionid' to osint-worker env"
        )
        return result_meta

    log.info(
        "Toutatis scan usernames=%s session=%s",
        [_redact(u) for u in users],
        _redact(sid),
    )

    def _lookup_one(username: str) -> Dict[str, Any]:
        from toutatis.core import advanced_lookup, getInfo

        info = getInfo(username, sid, searchType="username")
        if info.get("error") or not info.get("user"):
            return {
                "username": username,
                "error": info.get("error") or "not found",
                "user": None,
                "lookup": None,
            }
        user = info["user"]
        lookup_raw = advanced_lookup(user.get("username") or username)
        lookup_user = None
        if not lookup_raw.get("error") and isinstance(lookup_raw.get("user"), dict):
            lu = lookup_raw["user"]
            # Ignore "No users found" / rate messages without fields
            if "obfuscated_email" in lu or "obfuscated_phone" in lu:
                lookup_user = lu
            elif lu.get("message") and "No users" not in str(lu.get("message")):
                lookup_user = {"message": lu.get("message")}
        return {
            "username": username,
            "error": None,
            "user": user,
            "lookup": lookup_user,
            "lookup_error": lookup_raw.get("error"),
        }

    try:
        all_accounts: List[Dict] = []
        all_entities: List[Dict] = []
        raw_by_user: Dict[str, Any] = {}
        errors: List[str] = []
        warnings: List[str] = []

        async def _run_all() -> List[Dict[str, Any]]:
            tasks = [
                asyncio.to_thread(_lookup_one, u) for u in users
            ]
            return list(await asyncio.gather(*tasks, return_exceptions=True))

        results = await asyncio.wait_for(
            _run_all(), timeout=float(TOUTATIS_TIMEOUT)
        )

        for u, res in zip(users, results):
            if isinstance(res, Exception):
                errors.append(f"{u}: {res}")
                raw_by_user[u] = {"error": str(res)}
                continue
            if not isinstance(res, dict):
                errors.append(f"{u}: bad result")
                continue
            if res.get("error") or not res.get("user"):
                errors.append(f"{u}: {res.get('error') or 'not found'}")
                raw_by_user[u] = {"error": res.get("error")}
                continue
            if res.get("lookup_error") == "rate limit":
                warnings.append(f"{u}: advanced_lookup rate-limited")

            # Sanitize raw for storage — drop huge nested blobs, keep key fields
            user = res["user"]
            safe_raw = {
                "username": user.get("username"),
                "userID": user.get("userID") or user.get("pk"),
                "full_name": user.get("full_name"),
                "is_private": user.get("is_private"),
                "is_verified": user.get("is_verified"),
                "follower_count": user.get("follower_count"),
                "following_count": user.get("following_count"),
                "media_count": user.get("media_count"),
                "has_public_email": bool(user.get("public_email")),
                "has_public_phone": bool(user.get("public_phone_number")),
                "has_obfuscated_email": bool(
                    (res.get("lookup") or {}).get("obfuscated_email")
                ),
                "has_obfuscated_phone": bool(
                    (res.get("lookup") or {}).get("obfuscated_phone")
                ),
            }
            raw_by_user[u] = safe_raw

            accts, ents = parse_toutatis_user(
                user, lookup=res.get("lookup")
            )
            all_accounts.extend(accts)
            all_entities.extend(ents)

        if not all_accounts and errors:
            result_meta["error"] = "; ".join(errors)[:400]
            result_meta["raw"] = {"profiles": raw_by_user}
            return result_meta

        result_meta.update({
            "ok": True,
            "raw": {"profiles": raw_by_user},
            "accounts": all_accounts,
            "entities": all_entities,
        })
        if errors:
            warnings.append(f"partial failures: {'; '.join(errors)[:200]}")
        if warnings:
            result_meta["warning"] = "; ".join(warnings)
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"toutatis timed out after {TOUTATIS_TIMEOUT}s"
    except Exception as exc:
        result_meta["error"] = f"toutatis error: {exc}"
    return result_meta


async def run_instaloader(usernames: List[str]) -> Dict[str, Any]:
    """
    Run Instaloader profile metadata & HD avatar extraction for one or more Instagram usernames.
    """
    result_meta: Dict[str, Any] = {
        "tool": "instaloader",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
    }
    users = [re.sub(r"^@", "", (u or "").strip()) for u in (usernames or []) if u and len((u or "").strip()) >= 2]
    if not users:
        result_meta["error"] = "no usernames provided for instaloader"
        return result_meta

    if not resolve_instaloader():
        result_meta["error"] = "instaloader not installed"
        return result_meta

    def _scrape_one(u: str) -> Dict[str, Any]:
        try:
            import instaloader
            L = instaloader.Instaloader(
                download_pictures=False,
                download_videos=False,
                download_comments=False,
                save_metadata=False,
                quiet=True,
            )
            sid = get_instagram_session_id()
            if sid:
                L.context._session.cookies.set(
                    "sessionid", sid, domain=".instagram.com", path="/"
                )
                ds_user = sid.split(":", 1)[0]
                if ds_user.isdigit():
                    L.context._session.cookies.set(
                        "ds_user_id", ds_user, domain=".instagram.com", path="/"
                    )
            profile = instaloader.Profile.from_username(L.context, u)
            return {
                "username": profile.username,
                "full_name": profile.full_name,
                "biography": profile.biography,
                "external_url": profile.external_url,
                "profile_pic_url": profile.profile_pic_url,
                "followers": profile.followers,
                "followees": profile.followees,
                "mediacount": profile.mediacount,
                "is_private": profile.is_private,
                "is_verified": profile.is_verified,
                "business_category_name": profile.business_category_name,
                "error": None,
            }
        except Exception as exc:
            return {"username": u, "error": str(exc)}

    try:
        results = await asyncio.gather(*[asyncio.to_thread(_scrape_one, u) for u in users], return_exceptions=True)
        all_accounts = []
        all_entities = []
        raw_by_user = {}
        errors = []

        for u, res in zip(users, results):
            if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
                err_msg = str(res.get("error") if isinstance(res, dict) else res)
                errors.append(f"{u}: {err_msg}")
                raw_by_user[u] = {"error": err_msg}
                continue

            raw_by_user[u] = res
            account_url = f"https://www.instagram.com/{res['username']}/"
            all_accounts.append({
                "site": "Instagram",
                "username": res["username"],
                "url": account_url,
                "source": "instaloader",
                "category": "social",
                "details": f"Followers: {res['followers']} | Following: {res['followees']} | Posts: {res['mediacount']} | Private: {res['is_private']}",
            })
            if res.get("full_name"):
                all_entities.append({"type": "full_name", "value": res["full_name"], "source": "instaloader"})
            if res.get("external_url"):
                all_entities.append({"type": "website", "value": res["external_url"], "source": "instaloader"})
            if res.get("biography"):
                all_entities.append({"type": "bio", "value": res["biography"], "source": "instaloader"})

        if not all_accounts and errors:
            result_meta["error"] = "; ".join(errors)[:400]
            return result_meta

        result_meta.update({
            "ok": True,
            "raw": {"profiles": raw_by_user},
            "accounts": all_accounts,
            "entities": all_entities,
        })
        return result_meta

    except Exception as exc:
        result_meta["error"] = f"instaloader error: {exc}"
        return result_meta


_EXIF_ALLOWED_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".heic", ".heif", ".avif", ".dng", ".cr2", ".cr3", ".nef", ".arw",
    ".orf", ".rw2", ".raf", ".pdf", ".mp4", ".mov", ".m4v", ".3gp",
}
_EXIF_MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB cap
_EXIF_INTERNAL_KEYS = {"SourceFile", "Directory", "FilePermissions", "FileName"}


def _safe_exif_suffix(filename_or_url: Optional[str], default: str = ".img") -> str:
    """Return an allowlisted file extension for temporary ExifTool analysis."""
    raw = str(filename_or_url or "").strip()
    if not raw:
        return default
    # Strip query string / fragment if URL
    raw = raw.split("?", 1)[0].split("#", 1)[0]
    ext = Path(raw).suffix.lower()
    if ext in _EXIF_ALLOWED_EXTS:
        return ext
    return default


def _safe_exif_basename(filename: Optional[str]) -> Optional[str]:
    """Return a sanitized basename (no path separators) or None."""
    raw = str(filename or "").strip()
    if not raw:
        return None
    name = Path(raw.replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip()
    return cleaned[:120] or None


def _validate_public_image_url(url: str) -> None:
    """Reject loopback, link-local, private, and single-label internal URLs (SSRF guard)."""
    import ipaddress
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("image URL must use http or https")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("image URL is missing a hostname")
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal")):
        raise ValueError("internal or loopback image URLs are not permitted")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("private or non-routable IP image URLs are not permitted")
    except ValueError as exc:
        if "not permitted" in str(exc):
            raise
        # Hostname (not a literal IP): block single-label Docker service hostnames like `osint-worker`
        if "." not in host:
            raise ValueError("internal service hostnames are not permitted")


def _decode_image_b64(image_b64: str) -> bytes:
    """Decode base64 image payload (with optional data-URI prefix) enforcing size cap."""
    raw = str(image_b64 or "").strip()
    if not raw:
        raise ValueError("empty image payload")
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1].strip()
    # Fast pre-check before allocating decoded buffer (~4/3 expansion)
    if len(raw) > int(_EXIF_MAX_IMAGE_BYTES * 1.4) + 1024:
        raise ValueError("uploaded image exceeds 20 MB limit")
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception:
        # Fallback for whitespace-wrapped base64
        compact = "".join(raw.split())
        try:
            data = base64.b64decode(compact, validate=True)
        except Exception as exc:
            raise ValueError("invalid base64 image payload") from exc
    if not data:
        raise ValueError("uploaded image is empty")
    if len(data) > _EXIF_MAX_IMAGE_BYTES:
        raise ValueError("uploaded image exceeds 20 MB limit")
    return data


async def run_exiftool(
    image_url_or_path: Optional[str] = None,
    *,
    image_bytes: Optional[bytes] = None,
    image_filename: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run ExifTool image metadata & GPS geolocation extraction.
    Accepts either raw uploaded bytes (`image_bytes`) or an HTTP(S) URL / local path.
    Automatically resolves GPS coordinates to a physical address via OpenStreetMap Nominatim.
    """
    safe_name = _safe_exif_basename(image_filename)
    result_meta: Dict[str, Any] = {
        "tool": "exiftool",
        "ok": False,
        "error": None,
        "warning": None,
        "file_name": safe_name,
        "raw": {},
        "metadata": {},
        "gps": None,
        "address": None,
    }

    exif_cmd = resolve_exiftool()
    if not exif_cmd:
        result_meta["error"] = "exiftool binary not installed"
        return result_meta

    if image_bytes is None and not image_url_or_path:
        result_meta["error"] = "no image file or URL provided"
        return result_meta

    tmp_path = None
    target_file = image_url_or_path or ""

    if image_bytes is not None:
        if len(image_bytes) == 0:
            result_meta["error"] = "uploaded image is empty"
            return result_meta
        if len(image_bytes) > _EXIF_MAX_IMAGE_BYTES:
            result_meta["error"] = "uploaded image exceeds 20 MB limit"
            return result_meta
        suffix = _safe_exif_suffix(safe_name, default=".img")
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        try:
            tmp.write(image_bytes)
            tmp.close()
            tmp_path = tmp.name
            target_file = tmp_path
        except Exception as exc:
            tmp.close()
            result_meta["error"] = f"failed to stage uploaded image: {exc}"
            return result_meta
    elif target_file.startswith(("http://", "https://")):
        try:
            _validate_public_image_url(target_file)
        except ValueError as exc:
            result_meta["error"] = str(exc)
            return result_meta
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(target_file)
                _validate_public_image_url(str(resp.url))
                resp.raise_for_status()
                if len(resp.content) > _EXIF_MAX_IMAGE_BYTES:
                    result_meta["error"] = "downloaded image exceeds 20 MB limit"
                    return result_meta
                suffix = _safe_exif_suffix(target_file, default=".jpg")
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
                tmp.write(resp.content)
                tmp.close()
                tmp_path = tmp.name
                target_file = tmp_path
        except Exception as exc:
            result_meta["error"] = f"failed to download image: {exc}"
            return result_meta

    try:
        proc = await asyncio.create_subprocess_exec(
            exif_cmd, "-j", "-n", target_file,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")

        if not stdout_s.strip():
            err_s = (stderr or b"").decode("utf-8", errors="replace").strip()
            result_meta["error"] = err_s[:240] or "exiftool returned empty output"
            return result_meta

        parsed = json.loads(stdout_s)
        raw_meta = parsed[0] if isinstance(parsed, list) and len(parsed) > 0 else {}
        if not isinstance(raw_meta, dict):
            raw_meta = {}

        # ExifTool emits {"SourceFile": "...", "Error": "Unknown file type"} on corrupt/unreadable files
        exif_err = raw_meta.get("Error")
        if exif_err:
            non_err_keys = [
                k for k in raw_meta.keys()
                if k not in _EXIF_INTERNAL_KEYS and k not in {"Error", "ExifToolVersion"}
            ]
            if not non_err_keys or proc.returncode not in (0, None):
                result_meta["error"] = f"ExifTool could not read image: {exif_err}"
                return result_meta
            result_meta["warning"] = str(exif_err)

        # Remove internal worker temp paths from exposed EXIF tags
        meta = {k: v for k, v in raw_meta.items() if k not in _EXIF_INTERNAL_KEYS}
        if safe_name:
            meta["UploadedFileName"] = safe_name

        gps_data = None
        address = None
        if "GPSLatitude" in meta and "GPSLongitude" in meta:
            lat = meta["GPSLatitude"]
            lon = meta["GPSLongitude"]
            alt = meta.get("GPSAltitude")
            gps_data = {"latitude": lat, "longitude": lon, "altitude": alt}

            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    geo_resp = await client.get(
                        "https://nominatim.openstreetmap.org/reverse",
                        params={"lat": lat, "lon": lon, "format": "json"},
                        headers={"User-Agent": "ShamrockLeads-OSINT/1.0"},
                    )
                    if geo_resp.status_code == 200:
                        address = geo_resp.json().get("display_name")
            except Exception:
                pass

        result_meta.update({
            "ok": True,
            "raw": meta,
            "metadata": {
                "file_name": safe_name,
                "file_type": meta.get("FileType"),
                "mime_type": meta.get("MIMEType"),
                "file_size": meta.get("FileSize"),
                "make": meta.get("Make"),
                "model": meta.get("Model"),
                "lens_model": meta.get("LensModel") or meta.get("LensID"),
                "create_date": meta.get("DateTimeOriginal") or meta.get("CreateDate") or meta.get("MediaCreateDate"),
                "modify_date": meta.get("ModifyDate") or meta.get("FileModifyDate"),
                "software": meta.get("Software") or meta.get("CreatorTool"),
                "artist": meta.get("Artist") or meta.get("Creator") or meta.get("Author"),
                "copyright": meta.get("Copyright"),
                "image_width": meta.get("ImageWidth"),
                "image_height": meta.get("ImageHeight"),
                "megapixels": meta.get("Megapixels"),
                "orientation": meta.get("Orientation"),
            },
            "gps": gps_data,
            "address": address,
        })
        return result_meta

    except Exception as exc:
        result_meta["error"] = f"exiftool execution failed: {exc}"
        return result_meta
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


# Ignorant 1.2 console script checks these three sites and has no per-site flag.
# Names match the upstream module names. This is not a copy of that program.
IGNORANT_CLI_SITES = (
    {"name": "amazon", "domain": "amazon.com"},
    {"name": "instagram", "domain": "instagram.com"},
    {"name": "snapchat", "domain": "snapchat.com"},
)
_IGNORANT_LINE = re.compile(r"^\[(?P<mark>[+\-x])\]\s+(?P<domain>\S+)", re.I)


def _ignorant_cli_site_stubs() -> List[Any]:
    """Stand-ins so select_ignorant_websites can fail closed without importing Ignorant."""
    stubs: List[Any] = []
    for spec in IGNORANT_CLI_SITES:
        def _fn(name: str = spec["name"]) -> str:
            return name

        _fn.__name__ = spec["name"]
        _fn.__module__ = f"ignorant.modules.{spec['name']}"
        stubs.append(_fn)
    return stubs


def ignorant_stdout_to_rows(text: str) -> List[Dict[str, Any]]:
    """Parse Ignorant console output. The printed phone number is not kept."""
    domain_to_name = {spec["domain"]: spec["name"] for spec in IGNORANT_CLI_SITES}
    rows: List[Dict[str, Any]] = []
    for raw_line in (text or "").splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw_line).strip()
        if not line or line.startswith("*"):
            continue
        lowered = line.lower()
        if "websites checked" in lowered or "phone number used" in lowered:
            continue
        match = _IGNORANT_LINE.match(line)
        if not match:
            continue
        domain = match.group("domain").lower().rstrip(".,")
        if "phone" in domain:
            continue
        name = domain_to_name.get(domain, domain.split(".")[0])
        mark = match.group("mark")
        rows.append({
            "name": name,
            "domain": domain,
            "exists": mark == "+",
            "rateLimit": mark.lower() == "x",
        })
    return rows


def select_ignorant_websites(
    websites: List[Any],
    platforms: Optional[List[str]],
) -> Tuple[List[Any], Optional[str]]:
    """Keep only the Ignorant modules the operator selected.

    ``platforms is None`` means no filter (every installed module). An explicit
    list that matches nothing fails closed instead of silently running every
    module, which would check sites the operator turned off.
    """
    sites = list(websites or [])
    if platforms is None:
        if not sites:
            return [], "ignorant: no modules discovered"
        return sites, None
    allow = {str(p).strip().lower() for p in platforms if str(p).strip()}
    if not allow:
        return [], "ignorant: no platforms selected"
    selected: List[Any] = []
    for site in sites:
        name = str(getattr(site, "__name__", "") or "").strip().lower()
        module = str(getattr(site, "__module__", "") or "").rsplit(".", 1)[-1].strip().lower()
        if name in allow or module in allow:
            selected.append(site)
    if not selected:
        return [], "ignorant: no modules matched the selected platforms"
    return selected, None


async def run_ignorant(
    phone: str,
    *,
    platforms: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Run Ignorant 1.2 as a separate process (GPL-3). Does not import the library.

    The console script always checks Instagram, Snapchat, and Amazon. An explicit
    platform list that matches none of those stops before the process starts.
    A matching subset is applied to the parsed output. Snapchat's rate-limit
    flag stays ignored. Does not text the number. A timeout discards partial output.
    """
    result_meta: Dict[str, Any] = {
        "tool": "ignorant",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
    }
    parsed_phone = parse_phone_for_ignorant(phone)
    if not parsed_phone:
        result_meta["error"] = "invalid or empty phone number"
        return result_meta

    websites, filter_error = select_ignorant_websites(_ignorant_cli_site_stubs(), platforms)
    if filter_error:
        result_meta["error"] = filter_error
        return result_meta
    selected_names = {str(getattr(site, "__name__", "")).lower() for site in websites}

    cmd = resolve_ignorant()
    if not cmd or cmd == "python-module":
        result_meta["error"] = "ignorant CLI not installed"
        return result_meta

    country_code, national = parsed_phone
    log.info(
        "Ignorant phone check e164=+%s…%s",
        country_code,
        national[-4:] if len(national) >= 4 else "****",
    )
    per_site = str(max(5, min(int(IGNORANT_TIMEOUT), 20)))
    args = [cmd, country_code, national, "--no-color", "--no-clear", "-T", per_site]

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=float(IGNORANT_TIMEOUT))
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            result_meta["error"] = f"ignorant timed out after {IGNORANT_TIMEOUT}s"
            return result_meta
    except Exception:
        result_meta["error"] = "ignorant error"
        return result_meta

    text = stdout.decode("utf-8", "replace")
    parsed_rows = [
        row for row in ignorant_stdout_to_rows(text)
        if str(row.get("name") or "").lower() in selected_names
    ]
    if proc.returncode not in (0, None) and not parsed_rows:
        result_meta["error"] = "ignorant exited non-zero"
        return result_meta

    accounts, entities = parse_ignorant_results(
        parsed_rows, country_code=country_code, national=national
    )
    # Snapchat's legacy endpoint reports rateLimit as a false alarm.
    rate_limited = [
        row for row in parsed_rows
        if isinstance(row, dict) and row.get("rateLimit") and str(row.get("name") or "").lower() != "snapchat"
    ]
    safe_rows = [
        {"name": row.get("name"), "exists": bool(row.get("exists")), "rateLimit": bool(row.get("rateLimit"))}
        for row in parsed_rows
    ]
    result_meta.update({
        "ok": True,
        "raw": {
            "results": safe_rows,
            "country_code": country_code,
            "national_redacted": f"***{national[-4:]}" if len(national) >= 4 else "****",
            "platforms": sorted(selected_names),
        },
        "accounts": accounts,
        "entities": entities,
    })
    if rate_limited and not accounts:
        result_meta["warning"] = (
            f"ignorant rate-limited on: "
            f"{', '.join(str(row.get('name')) for row in rate_limited)}"
        )
    elif rate_limited:
        result_meta["warning"] = (
            f"partial rate-limit on: "
            f"{', '.join(str(row.get('name')) for row in rate_limited)}"
        )
    return result_meta



def _valid_email(email: str) -> bool:
    e = (email or "").strip()
    if "@" not in e or " " in e:
        return False
    local, _, domain = e.partition("@")
    return bool(local) and "." in domain and len(e) >= 6


def _read_holehe_csv(directory: str) -> List[Dict[str, Any]]:
    """Read Holehe's own CSV if the CLI wrote one. Recovery columns are dropped."""
    from identity_sweep import holehe_stdout_to_rows

    rows: List[Dict[str, Any]] = []
    folder = Path(directory)
    for path in sorted(folder.glob("*.csv")):
        try:
            with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                for item in reader:
                    if not isinstance(item, dict):
                        continue
                    domain = str(item.get("domain") or item.get("name") or "").strip()
                    if not domain:
                        continue
                    exists = str(item.get("exists") or "").strip().lower() in {"true", "1", "yes"}
                    rate = str(item.get("rateLimit") or item.get("ratelimit") or "").strip().lower() in {"true", "1", "yes"}
                    error = str(item.get("error") or "").strip().lower() in {"true", "1", "yes"}
                    rows.append({
                        "name": str(item.get("name") or domain.split(".")[0]),
                        "domain": domain,
                        "exists": exists and not rate and not error,
                        "rateLimit": rate,
                        "error": error,
                        "emailrecovery": None,
                        "phoneNumber": None,
                        "has_extra": bool(item.get("emailrecovery") or item.get("phoneNumber") or item.get("others")),
                    })
        except Exception:
            continue
    if rows:
        return rows
    return holehe_stdout_to_rows("")


async def run_holehe(email: str, *, deep: bool = False) -> Dict[str, Any]:
    """
    Run Holehe as a separate process (GPL-3). Does not import the library.

    Quick mode skips password-recovery modules and uses a shorter per-site wait.
    The CLI has no 35-site filter; every line it prints is kept with a status.
    Does not send mail or otherwise notify the target address.
    A timeout discards partial output (fail closed).
    """
    from identity_sweep import holehe_rows_to_site_results, holehe_stdout_to_rows

    result_meta: Dict[str, Any] = {
        "tool": "holehe",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
        "site_results": [],
    }
    addr = (email or "").strip()
    if not _valid_email(addr):
        result_meta["error"] = "invalid or empty email"
        return result_meta
    cmd = resolve_holehe()
    if not cmd or cmd == "python-module":
        result_meta["error"] = "holehe CLI not installed"
        return result_meta

    local, _, domain = addr.partition("@")
    log.info("Holehe email check local=%s domain=%s", _redact(local), domain)
    per_site = "12" if deep else "8"
    args = [cmd, addr, "--no-color", "--no-clear", "-C", "-T", per_site]
    if not deep:
        args.append("--no-password-recovery")

    try:
        with tempfile.TemporaryDirectory(prefix="sl_holehe_") as tmpdir:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=tmpdir,
            )
            try:
                stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=float(HOLEHE_TIMEOUT))
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                result_meta["error"] = f"holehe timed out after {HOLEHE_TIMEOUT}s"
                return result_meta
            text = stdout.decode("utf-8", "replace")
            csv_rows = _read_holehe_csv(tmpdir)
            parsed = csv_rows if csv_rows else holehe_stdout_to_rows(text)
    except Exception:
        result_meta["error"] = "holehe error"
        return result_meta

    if proc.returncode not in (0, None) and not parsed:
        result_meta["error"] = "holehe exited non-zero"
        return result_meta

    accounts, entities = parse_holehe_results(parsed, email=addr)
    site_results = holehe_rows_to_site_results(parsed, email=addr)
    rate_limited = [r for r in parsed if isinstance(r, dict) and r.get("rateLimit")]
    safe_hits = []
    for r in parsed:
        if not isinstance(r, dict):
            continue
        if not r.get("exists") and not r.get("rateLimit") and not r.get("error"):
            continue
        safe_hits.append({
            "name": r.get("name"),
            "exists": bool(r.get("exists")),
            "rateLimit": bool(r.get("rateLimit")),
            "error": bool(r.get("error")),
            "has_emailrecovery": bool(r.get("has_extra")),
        })
    result_meta.update({
        "ok": True,
        "raw": {
            "hits": safe_hits[:80],
            "checked": len(parsed),
            "domain": domain,
            "mode": "all-modules" if deep else "no-password-recovery",
        },
        "accounts": accounts,
        "entities": entities,
        "site_results": site_results,
    })
    if rate_limited and not accounts:
        result_meta["warning"] = f"holehe rate-limited on {len(rate_limited)} sites"
    elif rate_limited:
        result_meta["warning"] = f"partial rate-limit on {len(rate_limited)} sites"
    return result_meta


def _ghunt_cmd() -> List[str]:
    """GHunt has no ``python -m ghunt`` entry; use the console script."""
    resolved = resolve_ghunt()
    if resolved and resolved != "python-module":
        return [resolved]
    which = shutil.which("ghunt")
    if which:
        return [which]
    return []


def _h8mail_cmd() -> List[str]:
    resolved = resolve_h8mail()
    if resolved == "python-module":
        return [PYTHON_CMD, "-m", "h8mail"]
    if resolved:
        return [resolved]
    return []


def _write_h8mail_config(path: str) -> bool:
    """Optional Hunter.io / HIBP keys. Never logs the keys."""
    hunter = (os.getenv("HUNTER_API_KEY") or os.getenv("H8MAIL_HUNTER_KEY") or "").strip()
    hibp = (os.getenv("H8MAIL_HIBP_KEY") or os.getenv("HIBP_API_KEY") or "").strip()
    if not hunter and not hibp:
        return False
    lines = ["[h8mail]"]
    if hunter:
        lines.append(f"hunterio = {hunter}")
    if hibp:
        lines.append(f"hibp = {hibp}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


async def run_ghunt(email: str) -> Dict[str, Any]:
    """GHunt email module. Fail closed without login creds. Does not contact the target."""
    result_meta: Dict[str, Any] = {
        "tool": "ghunt", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [], "entities": [],
    }
    addr = (email or "").strip()
    if not _valid_email(addr):
        result_meta["error"] = "invalid or empty email"
        return result_meta
    cmd = _ghunt_cmd()
    if not cmd:
        result_meta["error"] = "ghunt not installed"
        return result_meta
    if not ghunt_creds_present():
        boot = await bootstrap_ghunt_from_env()
        if not ghunt_creds_present():
            result_meta["error"] = (
                boot.get("error")
                if isinstance(boot, dict) and boot.get("error")
                else "ghunt not logged in — paste Companion Method 2 on the OSINT Engines tab"
            )
            return result_meta

    local, _, domain = addr.partition("@")
    log.info("GHunt email check local=%s domain=%s", _redact(local), domain)

    with tempfile.TemporaryDirectory(prefix="sl_ghunt_") as tmpdir:
        out_json = os.path.join(tmpdir, "ghunt.json")
        full = cmd + ["email", addr, "--json", out_json]
        try:
            proc = await asyncio.create_subprocess_exec(
                *full,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=float(GHUNT_TIMEOUT))
        except asyncio.TimeoutError:
            result_meta["error"] = f"ghunt timed out after {GHUNT_TIMEOUT}s"
            return result_meta
        except FileNotFoundError:
            result_meta["error"] = "ghunt executable not found"
            return result_meta
        except Exception as exc:
            result_meta["error"] = f"ghunt error: {exc}"
            return result_meta

        raw: Dict[str, Any] = {}
        if os.path.isfile(out_json) and os.path.getsize(out_json) > 2:
            try:
                with open(out_json, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except Exception as exc:
                result_meta["warning"] = f"ghunt json parse: {exc}"
        if not raw and proc.returncode not in (0, None):
            err = (stderr_b or b"").decode("utf-8", "replace")[:200]
            result_meta["error"] = f"ghunt failed (exit {proc.returncode}): {err or 'no output'}"
            return result_meta

        accounts, entities = parse_ghunt_email_json(raw)
        # Strip bulky photo blobs from persisted raw
        safe_raw = {
            "keys": list(raw.keys())[:20] if isinstance(raw, dict) else [],
            "account_count": len(accounts),
            "entity_count": len(entities),
            "found": bool(accounts),
        }
        result_meta.update({
            "ok": True,
            "raw": safe_raw,
            "accounts": accounts,
            "entities": entities,
        })
        if not accounts:
            result_meta["warning"] = "ghunt returned no Google profile"
        return result_meta


async def run_h8mail(email: str) -> Dict[str, Any]:
    """h8mail breach search. Does not email the target. Passwords never logged."""
    result_meta: Dict[str, Any] = {
        "tool": "h8mail", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [], "entities": [],
    }
    addr = (email or "").strip()
    if not _valid_email(addr):
        result_meta["error"] = "invalid or empty email"
        return result_meta
    cmd = _h8mail_cmd()
    if not cmd:
        result_meta["error"] = "h8mail not installed"
        return result_meta

    local, _, domain = addr.partition("@")
    log.info("h8mail email check local=%s domain=%s", _redact(local), domain)

    with tempfile.TemporaryDirectory(prefix="sl_h8mail_") as tmpdir:
        out_json = os.path.join(tmpdir, "h8mail.json")
        cfg_path = os.path.join(tmpdir, "h8mail.ini")
        full = cmd + ["-t", addr, "-j", out_json]
        if _write_h8mail_config(cfg_path):
            full.extend(["-c", cfg_path])
        local_dir = (os.getenv("H8MAIL_LOCAL_BREACH_DIR") or "").strip()
        if local_dir and os.path.isdir(local_dir):
            full.extend(["-lb", local_dir])
        try:
            proc = await asyncio.create_subprocess_exec(
                *full,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=float(H8MAIL_TIMEOUT))
        except asyncio.TimeoutError:
            result_meta["error"] = f"h8mail timed out after {H8MAIL_TIMEOUT}s"
            return result_meta
        except FileNotFoundError:
            result_meta["error"] = "h8mail executable not found"
            return result_meta
        except Exception as exc:
            result_meta["error"] = f"h8mail error: {exc}"
            return result_meta

        raw: Any = {}
        if os.path.isfile(out_json) and os.path.getsize(out_json) > 2:
            try:
                with open(out_json, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except Exception as exc:
                result_meta["warning"] = f"h8mail json parse: {exc}"
        if not raw:
            stdout_s = (stdout_b or b"").decode("utf-8", "replace")
            try:
                if stdout_s.strip().startswith("{"):
                    raw = json.loads(stdout_s)
            except Exception:
                raw = {}
        if not raw and proc.returncode not in (0, None):
            err = (stderr_b or b"").decode("utf-8", "replace")[:200]
            result_meta["error"] = f"h8mail failed (exit {proc.returncode}): {err or 'no output'}"
            return result_meta

        accounts, entities = parse_h8mail_json(raw, email=addr)
        result_meta.update({
            "ok": True,
            "raw": {
                "sources": [
                    (a.get("profile_data") or {}).get("source")
                    for a in accounts
                ],
                "pwned_count": len(accounts),
                "used_local_files": bool(local_dir and os.path.isdir(local_dir)),
            },
            "accounts": accounts,
            "entities": entities,
        })
        if not accounts:
            result_meta["warning"] = (
                "h8mail found no breach hits (add H8MAIL_LOCAL_BREACH_DIR or API keys for more coverage)"
            )
        return result_meta


def normalize_plate(plate: str) -> Optional[str]:
    raw = (plate or "").strip().upper().replace(" ", "")
    if not raw or not re.fullmatch(r"[A-Z0-9-]{2,10}", raw):
        return None
    return raw


def hibf_plate_hash(plate: str) -> str:
    """SHA-256 prefix used by haveibeenflocked.com (lowercase trim, first 8 hex)."""
    return hashlib.sha256(plate.lower().strip().encode("utf-8")).hexdigest()[:8]


def hibf_plate_hashes(plate: str, *, max_variants: int = 10) -> List[str]:
    """Exact plate hash plus O/0 and I/1 lookalikes (same as the HIBF site)."""
    base = normalize_plate(plate)
    if not base:
        return []
    variants = {base}
    slots: List[Tuple[int, Tuple[str, ...]]] = []
    for i, ch in enumerate(base):
        if ch in ("O", "0"):
            slots.append((i, ("O", "0")))
        elif ch in ("I", "1"):
            slots.append((i, ("I", "1")))

    if slots:
        chars = list(base)

        def _walk(idx: int) -> None:
            if len(variants) >= max_variants:
                return
            if idx == len(slots):
                variants.add("".join(chars))
                return
            pos, opts = slots[idx]
            for opt in opts:
                chars[pos] = opt
                _walk(idx + 1)

        _walk(0)

    hashes: List[str] = []
    seen: set[str] = set()
    for variant in list(variants)[:max_variants]:
        digest = hibf_plate_hash(variant)
        if digest not in seen:
            seen.add(digest)
            hashes.append(digest)
    return hashes


def parse_hibf_results(raw: Any) -> Tuple[List[Dict], List[Dict]]:
    """Map HIBF /api/search/text JSON into (accounts, entities). Never stores the plate."""
    accounts: List[Dict] = []
    entities: List[Dict] = []
    if not isinstance(raw, dict):
        return accounts, entities
    rows = raw.get("results") or []
    for item in rows:
        if not isinstance(item, dict):
            continue
        reason = str(item.get("reason") or "").strip()
        agency = str(item.get("org_name") or item.get("agency_name") or item.get("org_id") or "Flock agency")
        search_type = str(item.get("search_type") or "")
        when = str(item.get("search_time_utc") or item.get("start_timeframe_utc") or "")
        pd = {
            "le_searched": True,
            "check": "hibf_flock_audit",
            "reason": reason[:240] if reason and reason.upper() not in {"REDACTED", "***"} else None,
            "search_type": search_type or None,
            "search_time_utc": when or None,
            "devices_searched": item.get("total_devices_searched"),
            "networks_searched": item.get("total_networks_searched"),
            "plate_hash": str(item.get("license_plate_hash") or "")[:8] or None,
        }
        pd = {k: v for k, v in pd.items() if v not in (None, "")}
        accounts.append({
            "platform": f"Flock audit · {agency}",
            "url": f"{HIBF_BASE_URL}/",
            "username": "",
            "profile_data": pd,
            "source": "hibf",
            "confidence": "found",
            "category": "other",
            "relevance": "unreviewed",
        })
    if accounts:
        entities.append({
            "type": "other",
            "value": f"{len(accounts)} Flock LE search record(s)",
            "source": "hibf",
            "module": "plate_audit",
            "confidence": "medium",
            "context": "Public FOIA audit logs — not a live camera sighting.",
            "relevance": "unreviewed",
        })
    return accounts, entities


async def run_hibf(license_plate: str) -> Dict[str, Any]:
    """
    Look up public Flock LE search audit logs via Have I Been Flocked.

    Sends only the site's 8-char SHA-256 plate prefix — never the raw plate.
    Data is incomplete FOIA/transparency-portal logs, not live ALPR hits.
    """
    result_meta: Dict[str, Any] = {
        "tool": "hibf",
        "ok": False,
        "error": None,
        "warning": None,
        "raw": {},
        "accounts": [],
        "entities": [],
    }
    plate = normalize_plate(license_plate)
    if not plate:
        result_meta["error"] = "invalid or empty license plate"
        return result_meta

    hashes = hibf_plate_hashes(plate)
    log.info("HIBF plate check hashes=%d prefix=%s", len(hashes), hashes[0] if hashes else "none")

    url = f"{HIBF_BASE_URL}/api/search/text"
    try:
        async with httpx.AsyncClient(timeout=float(HIBF_TIMEOUT), follow_redirects=True) as client:
            r = await client.post(
                url,
                json={"plates": hashes, "cursor": None},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "User-Agent": "ShamrockLeads-osint-worker/1.0",
                    "Origin": HIBF_BASE_URL,
                    "Referer": f"{HIBF_BASE_URL}/",
                },
            )
        if r.status_code == 429:
            result_meta["error"] = "hibf rate-limited — retry later"
            return result_meta
        if r.status_code >= 400:
            result_meta["error"] = f"hibf HTTP {r.status_code}"
            return result_meta
        payload = r.json() if r.content else {}
        accounts, entities = parse_hibf_results(payload)
        result_meta.update({
            "ok": True,
            "raw": {
                "count": payload.get("count") if isinstance(payload, dict) else 0,
                "total": payload.get("total") if isinstance(payload, dict) else 0,
                "hash_count": len(hashes),
            },
            "accounts": accounts,
            "entities": entities,
        })
        if not accounts:
            result_meta["warning"] = (
                "No public Flock audit-log hits (dataset is incomplete FOIA data)."
            )
        return result_meta
    except httpx.TimeoutException:
        result_meta["error"] = f"hibf timed out after {HIBF_TIMEOUT}s"
    except Exception as exc:
        result_meta["error"] = f"hibf error: {exc}"
    return result_meta


async def run_blackbird(
    username: Optional[str] = None,
    email: Optional[str] = None,
    include_nsfw: bool = False,
) -> Dict[str, Any]:
    """Run Blackbird for username/email."""
    result_meta: Dict[str, Any] = {
        "tool": "blackbird", "ok": False, "error": None,
        "warning": None, "raw": {}, "accounts": [],
    }
    if not username and not email:
        result_meta["error"] = "username or email required"
        return result_meta

    bb_dir, bb_script = resolve_blackbird()
    if not bb_script or not bb_dir:
        result_meta["error"] = "blackbird not installed"
        return result_meta

    wmn_path = os.path.join(bb_dir, "data", "wmn-data.json")
    if not os.path.isfile(wmn_path) or os.path.getsize(wmn_path) < 1000:
        result_meta["error"] = "blackbird missing data/wmn-data.json"
        return result_meta

    os.makedirs(os.path.join(bb_dir, "results"), exist_ok=True)
    os.makedirs(os.path.join(bb_dir, "logs"), exist_ok=True)

    bb_py = isolated_python("BLACKBIRD_PYTHON", "/opt/venvs/blackbird/bin/python") or PYTHON_CMD
    cmd = [bb_py, bb_script, "--json", "--no-update"]
    if not include_nsfw:
        cmd += ["--no-nsfw"]
    if username:
        cmd += ["--username", username]
    if email:
        cmd += ["--email", email]

    log.info("Blackbird scan for %s", _redact(username or email))

    results_root = os.path.join(bb_dir, "results")
    before: set = set()
    if os.path.isdir(results_root):
        for root, _, files in os.walk(results_root):
            for f in files:
                if f.endswith(".json"):
                    before.add(os.path.join(root, f))

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=bb_dir,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=BLACKBIRD_TIMEOUT)
        stderr_s = (stderr or b"").decode("utf-8", errors="replace")
        stdout_s = (stdout or b"").decode("utf-8", errors="replace")

        after: List[str] = []
        if os.path.isdir(results_root):
            for root, _, files in os.walk(results_root):
                for f in files:
                    if f.endswith(".json"):
                        p = os.path.join(root, f)
                        if p not in before:
                            after.append(p)
        if not after:
            candidates = []
            for root, _, files in os.walk(results_root):
                for f in files:
                    if f.endswith(".json"):
                        p = os.path.join(root, f)
                        candidates.append((os.path.getmtime(p), p))
            candidates.sort(reverse=True)
            after = [p for _, p in candidates[:3]]

        raw: Any = {}
        if after:
            after.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            with open(after[0], "r", encoding="utf-8") as f:
                raw = json.load(f)
        else:
            try:
                raw = json.loads(stdout_s) if stdout_s.strip().startswith(("[", "{")) else {}
            except Exception:
                raw = {}
            if not raw:
                result_meta["error"] = f"blackbird no JSON results (exit {proc.returncode})"
                return result_meta

        accounts = parse_blackbird_json(raw)
        result_meta.update({
            "ok": True,
            "raw": raw if isinstance(raw, dict) else {"results": raw},
            "accounts": accounts,
        })
        if not accounts:
            result_meta["warning"] = "blackbird ran but found 0 accounts"
        return result_meta

    except asyncio.TimeoutError:
        result_meta["error"] = f"blackbird timed out after {BLACKBIRD_TIMEOUT}s"
    except FileNotFoundError:
        result_meta["error"] = f"blackbird not found at {bb_script}"
    except Exception as exc:
        result_meta["error"] = f"blackbird error: {exc}"
    return result_meta


# ══════════════════════════════════════════════════════════════════════════════
# Orchestrators
# ══════════════════════════════════════════════════════════════════════════════

async def execute_scan(
    *,
    usernames: List[str],
    email: Optional[str],
    deep_scan: bool,
    want_maigret: bool,
    want_blackbird: bool,
    policy_notes: List[str],
) -> Dict[str, Any]:
    """Legacy v1 scan orchestrator (Maigret + Blackbird only)."""
    from defaults import dedupe_accounts, score_signals

    probe = probe_tools()
    tool_results: Dict[str, Any] = {}
    warnings: List[str] = list(policy_notes)
    error_parts: List[str] = []
    all_maigret: List[Dict] = []
    all_blackbird: List[Dict] = []
    raw_maigret: Any = None
    raw_blackbird: Any = None

    mg_users = list(usernames)[:MAX_MAIGRET_USERNAMES]

    if want_maigret and not probe["maigret"]["available"]:
        error_parts.append("maigret not available")
        want_maigret = False
    if want_blackbird and not probe["blackbird"]["available"]:
        error_parts.append("blackbird not available")
        want_blackbird = False

    with tempfile.TemporaryDirectory(prefix="sl_osint_") as tmpdir:
        if want_maigret and mg_users:
            mg = await run_maigret(mg_users[0], deep=deep_scan, tmpdir=tmpdir)
            raw_maigret = mg.get("raw") or {}
            all_maigret.extend(mg.get("accounts") or [])
            tool_results["maigret"] = {"ok": bool(mg.get("ok")), "accounts": len(mg.get("accounts") or [])}
            if not mg.get("ok"):
                error_parts.append(f"maigret: {mg.get('error')}")

        if want_blackbird:
            bb_user = mg_users[0] if mg_users else None
            bb = await run_blackbird(username=bb_user, email=email)
            raw_blackbird = bb.get("raw") or {}
            all_blackbird.extend(bb.get("accounts") or [])
            tool_results["blackbird"] = {"ok": bool(bb.get("ok")), "accounts": len(bb.get("accounts") or [])}
            if not bb.get("ok"):
                error_parts.append(f"blackbird: {bb.get('error')}")

    all_accounts = dedupe_accounts(all_maigret + all_blackbird)
    status = "complete" if not error_parts else ("partial" if all_accounts else "failed")
    score_delta, signals = score_signals(all_accounts)

    return {
        "status": status,
        "maigret_accounts": all_maigret,
        "blackbird_accounts": all_blackbird,
        "accounts": all_accounts,
        "total_accounts_found": len(all_accounts),
        "platforms_found": sorted({a.get("platform") for a in all_accounts if a.get("platform")}),
        "risk_signals": signals,
        "osint_risk_score": score_delta,
        "tool_results": tool_results,
        "warnings": warnings,
        "error": "; ".join(error_parts) if error_parts else None,
        "raw_maigret_json": raw_maigret,
        "raw_blackbird_json": raw_blackbird,
        "policy": {"maigret": want_maigret, "blackbird": want_blackbird, "notes": policy_notes},
        "risk_is_advisory": True,
    }


async def execute_scan_v2(
    *,
    usernames: List[str],
    email: Optional[str],
    phone: Optional[str],
    full_name: Optional[str],
    deep_scan: bool,
    engines: List[str],
    license_plate: Optional[str] = None,
    image_url: Optional[str] = None,
    image_b64: Optional[str] = None,
    image_filename: Optional[str] = None,
    top_sites: Optional[int] = None,
    cli_options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    v2 multi-engine scan orchestrator.
    Runs requested engines concurrently, returns unified result.
    """
    from defaults import dedupe_accounts, score_signals

    probe = probe_tools()
    progress: Dict[str, Dict] = {}
    tool_results: Dict[str, Any] = {}
    warnings: List[str] = []
    error_parts: List[str] = []
    all_accounts: List[Dict] = []
    all_entities: List[Dict] = []
    geo_points: List[Dict] = []
    engine_site_rows: List[Dict] = []
    raw_outputs: Dict[str, Any] = {}

    mg_users = list(usernames)[:MAX_MAIGRET_USERNAMES]

    # Initialize progress
    for engine in engines:
        progress[engine] = {
            "status": "pending",
            "started_at": None,
            "completed_at": None,
            "accounts_found": 0,
            "entities_found": 0,
            "error": None,
            "warning": None,
        }

    # Preflight checks
    active_engines = []
    for engine in engines:
        if engine in probe and not probe[engine].get("available"):
            progress[engine]["status"] = "failed"
            progress[engine]["error"] = f"{engine} not available on worker"
            error_parts.append(f"{engine} not available")
            tool_results[engine] = {"ok": False, "error": "not installed"}
        else:
            active_engines.append(engine)

    if not active_engines:
        return {
            "status": "failed",
            "accounts": [],
            "entities": [],
            "site_results": [],
            "sightings": [],
            "total_accounts": 0,
            "total_entities": 0,
            "platforms_found": [],
            "risk_signals": [{"signal_type": "osint_scan_failed", "severity": "high", "detail": "No engines available", "source": "osint_worker"}],
            "osint_risk_score": 0,
            "progress": progress,
            "raw_outputs": {},
            "tool_results": tool_results,
            "warnings": warnings,
            "error": "; ".join(error_parts),
        }

    # Run engines concurrently
    tasks = []
    task_map = []

    opts = cli_options if isinstance(cli_options, dict) else {}

    with tempfile.TemporaryDirectory(prefix="sl_osint_v2_") as tmpdir:
        for engine in active_engines:
            from datetime import datetime, timezone
            progress[engine]["status"] = "running"
            progress[engine]["started_at"] = datetime.now(timezone.utc).isoformat()

            if engine == "whatsmyname" and mg_users:
                from identity_sweep import run_whatsmyname_sweep

                tasks.append(run_whatsmyname_sweep(
                    mg_users[0],
                    deep=deep_scan,
                    allow_nsfw=bool(opts.get("blackbird_nsfw")),
                ))
                task_map.append(engine)
            elif engine == "maigret" and mg_users:
                tasks.append(run_maigret(
                    mg_users[0],
                    deep=deep_scan,
                    tmpdir=tmpdir,
                    top_sites=top_sites,
                    site_timeout=opts.get("maigret_site_timeout"),
                    all_sites=bool(opts.get("maigret_all_sites")),
                ))
                task_map.append(engine)
            elif engine == "tookie" and mg_users:
                tasks.append(run_tookie(
                    mg_users,
                    deep=deep_scan,
                    tmpdir=tmpdir,
                    webscrape=opts.get("tookie_webscrape"),
                    threads=opts.get("tookie_threads"),
                ))
                task_map.append(engine)
            elif engine == "sherlock" and mg_users:
                tasks.append(run_sherlock(
                    mg_users,
                    deep=deep_scan,
                    tmpdir=tmpdir,
                    site_timeout=opts.get("sherlock_timeout"),
                    include_nsfw=bool(opts.get("sherlock_nsfw")),
                ))
                task_map.append(engine)
            elif engine == "blackbird":
                bb_user = mg_users[0] if mg_users else None
                tasks.append(run_blackbird(
                    username=bb_user,
                    email=email,
                    include_nsfw=bool(opts.get("blackbird_nsfw")),
                ))
                task_map.append(engine)
            elif engine == "spiderfoot":
                sf_prof = str(opts.get("spiderfoot_profile") or "").strip().lower()
                sf_deep = (sf_prof == "deep") if sf_prof in ("passive", "deep") else deep_scan
                tasks.append(run_spiderfoot(
                    email=email, phone=phone, full_name=full_name,
                    username=mg_users[0] if mg_users else None,
                    deep=sf_deep,
                ))
                task_map.append(engine)
            elif engine == "ignorant":
                if phone and str(phone).strip():
                    tasks.append(run_ignorant(
                        str(phone).strip(),
                        platforms=opts.get("ignorant_platforms"),
                    ))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No phone number for ignorant"
            elif engine == "phone_intel":
                if phone and str(phone).strip():
                    tasks.append(run_phone_intel(
                        str(phone).strip(),
                        options=opts.get("phone_intel_options"),
                    ))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No phone number for phone_intel"
            elif engine == "holehe":
                if email and str(email).strip():
                    hh_deep = (
                        bool(opts.get("holehe_all_modules"))
                        if opts.get("holehe_all_modules") is not None
                        else deep_scan
                    )
                    tasks.append(run_holehe(str(email).strip(), deep=hh_deep))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No email for holehe"
            elif engine == "ghunt":
                if email and str(email).strip():
                    tasks.append(run_ghunt(str(email).strip()))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No email for ghunt"
            elif engine == "h8mail":
                if email and str(email).strip():
                    tasks.append(run_h8mail(str(email).strip()))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No email for h8mail"
            elif engine == "hibf":
                if license_plate and str(license_plate).strip():
                    tasks.append(run_hibf(str(license_plate).strip()))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No license plate for hibf"
            elif engine == "toutatis":
                if mg_users:
                    tasks.append(run_toutatis(mg_users))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No usernames for toutatis"
            elif engine == "instaloader":
                if mg_users:
                    tasks.append(run_instaloader(mg_users))
                    task_map.append(engine)
                else:
                    progress[engine]["status"] = "skipped"
                    progress[engine]["error"] = "No usernames for instaloader"
            elif engine == "exiftool":
                if image_b64 and str(image_b64).strip():
                    try:
                        img_bytes = _decode_image_b64(str(image_b64))
                    except ValueError as exc:
                        progress[engine]["status"] = "failed"
                        progress[engine]["error"] = str(exc)
                        error_parts.append(f"exiftool: {exc}")
                        tool_results[engine] = {"ok": False, "error": str(exc)}
                    else:
                        tasks.append(
                            run_exiftool(
                                image_bytes=img_bytes,
                                image_filename=image_filename,
                            )
                        )
                        task_map.append(engine)
                else:
                    target_img = (
                        image_url.strip()
                        if (image_url and str(image_url).strip().startswith(("http://", "https://")))
                        else (email if (email and email.startswith(("http://", "https://"))) else None)
                    )
                    if target_img:
                        tasks.append(run_exiftool(target_img))
                        task_map.append(engine)
                    else:
                        progress[engine]["status"] = "skipped"
                        progress[engine]["error"] = "No image file or URL provided for exiftool"
            else:
                progress[engine]["status"] = "skipped"
                progress[engine]["error"] = f"No valid input for {engine}"

        # First pass: do not slam the same sites from Maigret + Sherlock + Tookie
        # at the same moment. Deep scans still run username engines together.
        if tasks:
            user_idx = [i for i, eng in enumerate(task_map) if eng in USERNAME_ENGINES]
            other_idx = [i for i, eng in enumerate(task_map) if eng not in USERNAME_ENGINES]
            results = [None] * len(tasks)
            if other_idx:
                other_raw = await asyncio.gather(
                    *[tasks[i] for i in other_idx], return_exceptions=True
                )
                for slot, raw in zip(other_idx, other_raw):
                    results[slot] = raw
            if user_idx:
                if deep_scan:
                    user_raw = await asyncio.gather(
                        *[tasks[i] for i in user_idx], return_exceptions=True
                    )
                    for slot, raw in zip(user_idx, user_raw):
                        results[slot] = raw
                else:
                    for slot in user_idx:
                        try:
                            results[slot] = await tasks[slot]
                        except Exception as exc:
                            results[slot] = exc
        else:
            results = []

    # Process results
    from datetime import datetime, timezone
    for i, result in enumerate(results):
        engine = task_map[i]
        now_iso = datetime.now(timezone.utc).isoformat()
        progress[engine]["completed_at"] = now_iso

        if isinstance(result, Exception):
            progress[engine]["status"] = "failed"
            progress[engine]["error"] = str(result)
            error_parts.append(f"{engine}: {result}")
            tool_results[engine] = {"ok": False, "error": str(result)}
            continue

        if not isinstance(result, dict):
            progress[engine]["status"] = "failed"
            progress[engine]["error"] = "unexpected result type"
            continue

        ok = result.get("ok", False)
        accounts = result.get("accounts") or []
        entities = result.get("entities") or []

        if ok:
            progress[engine]["status"] = "completed"
            progress[engine]["accounts_found"] = len(accounts)
            progress[engine]["entities_found"] = len(entities)
            if result.get("warning"):
                progress[engine]["warning"] = result["warning"]
                warnings.append(f"{engine}: {result['warning']}")
        else:
            progress[engine]["status"] = "failed"
            progress[engine]["error"] = result.get("error")
            error_parts.append(f"{engine}: {result.get('error')}")

        tool_results[engine] = {
            "ok": ok,
            "accounts": len(accounts),
            "entities": len(entities),
            "error": result.get("error"),
            "warning": result.get("warning"),
        }

        all_accounts.extend(accounts)
        all_entities.extend(entities)
        if result.get("site_results"):
            engine_site_rows.extend(result["site_results"])
        if result.get("geo_points"):
            geo_points.extend(result["geo_points"])
        raw_outputs[engine] = result.get("raw") or {}

        if engine == "phone_intel" and ok:
            pi = result.get("phone_intel") or {}
            tool_results[engine].update({
                "phone_intel": pi,
                "burner_risk": pi.get("burner_risk"),
            })

        # ExifTool returns GPS / camera metadata instead of accounts/entities.
        # Surface it so the report, quick test, Geo/EXIF inspector, and recovery dossier can show it.
        if engine == "exiftool" and ok:
            gps = result.get("gps") or {}
            addr = result.get("address")
            meta = result.get("metadata") or {}
            raw_exif = result.get("raw") or {}
            safe_exif: Dict[str, Any] = {}
            if isinstance(raw_exif, dict):
                for k, v in list(raw_exif.items())[:250]:
                    if k in _EXIF_INTERNAL_KEYS:
                        continue
                    if isinstance(v, str) and len(v) > 500:
                        safe_exif[k] = v[:500] + "…"
                    else:
                        safe_exif[k] = v

            added_entities = 0
            try:
                lat = float(gps.get("latitude")) if gps.get("latitude") is not None else None
                lon = float(gps.get("longitude")) if gps.get("longitude") is not None else None
            except (TypeError, ValueError):
                lat = lon = None
            if lat is not None and lon is not None:
                geo_points.append({
                    "latitude": lat,
                    "longitude": lon,
                    "source": "exiftool",
                    "kind": "photo_gps",
                    "confidence": "high",
                    "confidence_score": 90,
                    "label": addr or f"{lat:.5f}, {lon:.5f}",
                    "observed_at": _exif_observed_at(meta.get("create_date")),
                    "context": " · ".join(
                        str(v) for v in (meta.get("make"), meta.get("model")) if v
                    ) or "Photo GPS",
                })
                all_entities.append({
                    "type": "location",
                    "value": addr or f"{lat:.6f}, {lon:.6f}",
                    "source": "exiftool",
                    "module": "gps",
                    "confidence": "high",
                    "context": f"Photo GPS {lat:.6f}, {lon:.6f}",
                })
                added_entities += 1
            device = " ".join(str(v) for v in (meta.get("make"), meta.get("model")) if v)
            if device:
                lens = meta.get("lens_model")
                ctx_parts = []
                if meta.get("create_date"):
                    ctx_parts.append(f"Taken {meta.get('create_date')}")
                if lens:
                    ctx_parts.append(f"Lens: {lens}")
                all_entities.append({
                    "type": "other",
                    "value": f"Camera: {device}",
                    "source": "exiftool",
                    "module": "camera",
                    "confidence": "high",
                    "context": " · ".join(ctx_parts) if ctx_parts else None,
                })
                added_entities += 1
            if meta.get("create_date"):
                all_entities.append({
                    "type": "other",
                    "value": f"Captured: {meta['create_date']}",
                    "source": "exiftool",
                    "module": "timestamp",
                    "confidence": "high",
                    "context": f"Modified: {meta['modify_date']}" if meta.get("modify_date") else None,
                })
                added_entities += 1
            if meta.get("software"):
                all_entities.append({
                    "type": "other",
                    "value": f"Software: {meta['software']}",
                    "source": "exiftool",
                    "module": "software",
                    "confidence": "medium",
                    "context": None,
                })
                added_entities += 1
            if meta.get("artist"):
                all_entities.append({
                    "type": "name",
                    "value": str(meta["artist"]),
                    "source": "exiftool",
                    "module": "author",
                    "confidence": "medium",
                    "context": "EXIF Artist / Author tag",
                })
                added_entities += 1
            w, h = meta.get("image_width"), meta.get("image_height")
            ftype = meta.get("file_type") or meta.get("mime_type")
            if (w and h) or ftype:
                dims = f"{w}×{h}" if (w and h) else ""
                summary_val = " · ".join(p for p in (ftype, dims, meta.get("file_size")) if p)
                if summary_val:
                    all_entities.append({
                        "type": "other",
                        "value": f"File: {summary_val}",
                        "source": "exiftool",
                        "module": "file_info",
                        "confidence": "high",
                        "context": meta.get("file_name"),
                    })
                    added_entities += 1

            progress[engine]["entities_found"] = progress[engine].get("entities_found", 0) + added_entities
            raw_outputs[engine] = safe_exif
            tool_results[engine].update({
                "entities": progress[engine]["entities_found"],
                "file_name": result.get("file_name") or meta.get("file_name"),
                "metadata": meta,
                "gps": gps or None,
                "address": addr,
                "exif": safe_exif,
                "tag_count": len(safe_exif),
            })

    # Deduplicate accounts, then score every site row (found and not-found).
    all_accounts = dedupe_accounts(all_accounts)
    from identity_sweep import accounts_to_site_rows, collect_sightings, merge_site_rows

    site_results = merge_site_rows(engine_site_rows + accounts_to_site_rows(all_accounts))
    sightings = collect_sightings(
        geo_points=geo_points,
        accounts=all_accounts,
        entities=all_entities,
    )

    # Determine overall status
    succeeded = [e for e in active_engines if progress.get(e, {}).get("status") == "completed"]
    failed = [e for e in active_engines if progress.get(e, {}).get("status") == "failed"]

    if not succeeded and failed:
        status = "failed"
    elif succeeded and failed:
        status = "partial"
    elif succeeded:
        status = "completed"
    else:
        status = "failed"

    # Score
    score_delta, signals = score_signals(all_accounts)
    if status == "failed":
        signals.append({
            "signal_type": "osint_scan_failed",
            "severity": "high",
            "detail": "; ".join(error_parts) or "All engines failed",
            "source": "osint_worker",
        })
        score_delta = 0

    return {
        "status": status,
        "accounts": all_accounts,
        "entities": all_entities,
        "site_results": site_results,
        "sightings": sightings,
        "geo_points": geo_points,
        "total_accounts": len(all_accounts),
        "total_entities": len(all_entities),
        "platforms_found": sorted({a.get("platform") for a in all_accounts if a.get("platform")}),
        "risk_signals": signals,
        "osint_risk_score": score_delta,
        "progress": progress,
        "raw_outputs": raw_outputs,
        "tool_results": tool_results,
        "warnings": warnings,
        "error": "; ".join(error_parts) if error_parts else None,
        "risk_is_advisory": True,
    }
