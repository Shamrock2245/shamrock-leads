"""Persist a GHunt session from the GHunt virtualenv.

The worker invokes this with ``/opt/venvs/ghunt/bin/python`` so GHunt's
httpx/pillow/rich pins never enter the application interpreter. One JSON
object arrives on stdin. The only machine-readable stdout line is prefixed
``GHUNT_SESSION_JSON``. Tokens are not written to stdout or stderr.
"""
from __future__ import annotations

import asyncio
import json
import sys


def _emit(payload: dict) -> None:
    sys.stdout.write("GHUNT_SESSION_JSON " + json.dumps(payload) + "\n")
    sys.stdout.flush()


async def _login(token: str, master: str) -> dict:
    from ghunt.helpers import auth
    from ghunt.helpers.utils import get_httpx_client
    from ghunt.objects.base import GHuntCreds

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
    return {
        "ok": True,
        "account_email": owner_email or None,
        "account_name": owner_name or None,
    }


def main() -> int:
    try:
        body = json.loads(sys.stdin.read() or "{}")
    except Exception:
        _emit({"ok": False, "error": "invalid_input"})
        return 2
    if not isinstance(body, dict):
        _emit({"ok": False, "error": "invalid_input"})
        return 2
    token = str(body.get("oauth_token") or "").strip()
    master = str(body.get("master_token") or "").strip()
    if not token and not master:
        _emit({"ok": False, "error": "missing_token"})
        return 2
    try:
        result = asyncio.run(_login(token, master))
    except Exception as exc:
        _emit({"ok": False, "error": type(exc).__name__})
        return 1
    _emit(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
