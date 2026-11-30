"""Per-county roster fetch strategy.

Owner directive (Brendan, 2026-11-13): "Yes use a solver and a stealth browser
if you'd like. I acknowledge that every county will be different and our tech
stack should be adaptable to each county." He also asked that Manatee jail and
Sarasota jail run through his Mac when that relay is up.

That exception is only those two jails. Hillsborough never gets a solver.
Every other county keeps a plain plan and is not fetched by this module.

Order for Manatee jail and Sarasota jail, once a later PR allows a fetch:
1. Owner Mac residential relay (same idea as Pinellas: the Mac's own exit).
2. Stealth browser plus the existing SolveCaptcha helper, only if the relay
   is unreachable and ``SOLVECAPTCHA_KEY`` is set.
3. Fail closed: emit nothing and record a reason code. No names and no keys.

``SOURCE_CONTRACT_VALIDATED`` stays False on both scrapers, so
``BaseScraper.run`` still returns before any source request.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MAC_RELAY = "mac_relay"
STEALTH_SOLVER = "stealth_solver"
FAIL_CLOSED = "fail_closed"
PLAIN = "plain"

RELAY_URL_ENV = "SHAMROCK_MAC_RELAY_URL"
RELAY_TOKEN_ENV = "SHAMROCK_MAC_RELAY_TOKEN"
SOLVER_ENV = "SOLVECAPTCHA_KEY"

CHALLENGE_ORDER = (MAC_RELAY, STEALTH_SOLVER, FAIL_CLOSED)

MANATEE_BOOKINGS_URL = "https://manatee-sheriff.revize.com/bookings"
SARASOTA_LISTING_URL = "https://cms.revize.com/revize/apps/sarasota/"

# The Mac relay may fetch only these two listing pages, plus the detail
# URLs anchored below. It is not an open proxy.
RELAY_ALLOWLIST: Dict[Tuple[str, str], str] = {
    ("Manatee", "FL"): MANATEE_BOOKINGS_URL,
    ("Sarasota", "FL"): SARASOTA_LISTING_URL,
}
# Same shape as scrapers.counties.manatee._BOOKING_RE (a digit, 4-20 of
# letters, digits, or hyphens). The relay does not import that module.
_MANATEE_BOOKING_ID = re.compile(r"^(?=.*\d)[A-Za-z0-9][A-Za-z0-9-]{3,19}$")
_SARASOTA_DETAIL = re.compile(
    r"^https://cms\.revize\.com/revize/apps/sarasota/viewInmate\.php\?id=([0-9]+)$"
)
_MANATEE_DETAIL = re.compile(
    r"^https://manatee-sheriff\.revize\.com/bookings/([A-Za-z0-9-]+)$"
)

_CHALLENGE_MARKERS = (
    "cf-mitigated",
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "sorry, you have been blocked",
)


@dataclass(frozen=True)
class AccessPlan:
    county: str
    state: str
    order: Tuple[str, ...]
    target_url: str = ""
    allow_solver: bool = False


MANATEE_JAIL = AccessPlan(
    "Manatee", "FL", CHALLENGE_ORDER, MANATEE_BOOKINGS_URL, allow_solver=True,
)
SARASOTA_JAIL = AccessPlan(
    "Sarasota", "FL", CHALLENGE_ORDER, SARASOTA_LISTING_URL, allow_solver=True,
)


def plan_for(county: str, state: str = "FL") -> AccessPlan:
    """The fetch plan for one county. Unknown counties stay plain."""
    name = " ".join(str(county or "").split())
    st = " ".join(str(state or "FL").split()).upper() or "FL"
    key = (name.casefold(), st)
    if key == ("hillsborough", "FL"):
        return AccessPlan("Hillsborough", "FL", (PLAIN,), allow_solver=False)
    if key == ("manatee", "FL"):
        return MANATEE_JAIL
    if key == ("sarasota", "FL"):
        return SARASOTA_JAIL
    return AccessPlan(name or county, st, (PLAIN,), allow_solver=False)


@dataclass
class Attempt:
    strategy: str
    ok: bool
    reason: str
    body: str = ""


@dataclass
class AccessResult:
    ok: bool
    strategy: str
    reason: str
    body: str = ""
    attempts: List[Attempt] = field(default_factory=list)


RelayGet = Callable[[str, str, str, str, str], Tuple[int, str]]
StealthFetch = Callable[[str, str], Tuple[int, str]]


def looks_like_challenge(body: str, status: int = 200) -> bool:
    """True for a Cloudflare challenge page. The body is not logged."""
    if status in (403, 429, 503):
        return True
    low = (body or "")[:20000].lower()
    return any(marker in low for marker in _CHALLENGE_MARKERS)


def _mac_relay(plan: AccessPlan, env: Mapping[str, str], relay_get: RelayGet) -> Attempt:
    url = str(env.get(RELAY_URL_ENV) or "").strip()
    token = str(env.get(RELAY_TOKEN_ENV) or "").strip()
    if not url or not token:
        return Attempt(MAC_RELAY, False, "relay_not_configured")
    try:
        status, body = relay_get(url, token, plan.county, plan.state, plan.target_url)
    except Exception as exc:
        logger.warning("[access] mac relay unreachable error_type=%s", type(exc).__name__)
        return Attempt(MAC_RELAY, False, "relay_unreachable")
    if status != 200 or looks_like_challenge(body, status):
        # 403, 429, 503, and a challenge body are all relay_blocked. The solver
        # runs only when the relay is missing or does not answer.
        reason = "relay_blocked" if looks_like_challenge(body, status) else "relay_rejected"
        return Attempt(MAC_RELAY, False, reason)
    return Attempt(MAC_RELAY, True, "relay_ok", body)


def _stealth(plan: AccessPlan, env: Mapping[str, str], stealth_fetch: StealthFetch) -> Attempt:
    if not plan.allow_solver:
        return Attempt(STEALTH_SOLVER, False, "solver_not_allowed")
    key = str(env.get(SOLVER_ENV) or "").strip()
    if not key:
        logger.warning("[access] stealth solver skipped code=solver_missing county=%s", plan.county)
        return Attempt(STEALTH_SOLVER, False, "solver_missing")
    try:
        status, body = stealth_fetch(plan.target_url, key)
    except Exception as exc:
        logger.warning("[access] stealth browser unavailable error_type=%s", type(exc).__name__)
        return Attempt(STEALTH_SOLVER, False, "stealth_unavailable")
    if status != 200 or looks_like_challenge(body, status):
        return Attempt(STEALTH_SOLVER, False, "stealth_blocked")
    return Attempt(STEALTH_SOLVER, True, "stealth_ok", body)


def run_access(
    plan: AccessPlan,
    *,
    env: Mapping[str, str],
    relay_get: RelayGet,
    stealth_fetch: StealthFetch,
) -> AccessResult:
    """Try the plan in order. A failed step never raises and never logs a body.

    ``relay_get(url, token, county, state, target_url) -> (status, body)``.
    ``stealth_fetch(target_url, solver_key) -> (status, body)``.
    The key and token are not logged.
    """
    attempts: List[Attempt] = []
    for step in plan.order:
        if step == MAC_RELAY:
            attempt = _mac_relay(plan, env, relay_get)
        elif step == STEALTH_SOLVER:
            attempt = _stealth(plan, env, stealth_fetch)
        elif step == PLAIN:
            attempt = Attempt(PLAIN, False, "plain_fetcher_not_configured")
        else:
            attempt = Attempt(FAIL_CLOSED, False, "all_paths_failed")
        attempts.append(attempt)
        logger.info(
            "[access] county=%s state=%s strategy=%s ok=%s reason=%s",
            plan.county, plan.state, attempt.strategy, attempt.ok, attempt.reason,
        )
        if attempt.ok:
            return AccessResult(True, attempt.strategy, attempt.reason, attempt.body, attempts)
        # The solver runs only when the relay is missing or the connection
        # fails. Any answer from a reachable relay (challenge, 401, 404, 500,
        # 502) stops here with an empty body.
        if (
            attempt.strategy == MAC_RELAY
            and attempt.reason not in {"relay_not_configured", "relay_unreachable"}
        ):
            attempts.append(Attempt(FAIL_CLOSED, False, attempt.reason))
            return AccessResult(False, FAIL_CLOSED, attempt.reason, "", attempts)
        if attempt.strategy == FAIL_CLOSED:
            break
    return AccessResult(False, FAIL_CLOSED, "all_paths_failed", "", attempts)


def relay_target(county: str, state: str) -> Optional[str]:
    """The listing URL the Mac relay may fetch for this county, or None."""
    name = " ".join(str(county or "").split())
    st = " ".join(str(state or "").split()).upper()
    return RELAY_ALLOWLIST.get((name, st))


def canonical_relay_url(raw: str) -> Optional[str]:
    """Return ``raw`` when it is a listing or an anchored detail URL.

    Anything else is rejected: another host, another path, an extra query
    parameter, a fragment, a userinfo, a non-443 port, percent-encoding, or
    ``..``. Sarasota detail ids are digits only. A Manatee detail id must
    match the scraper's booking-id shape.
    """
    text = str(raw or "").strip()
    if not text or text != raw:
        return None
    if any(mark in text for mark in ("%", "..", "\\", "@", "#", " ", "\t", "\r", "\n")):
        return None
    if text in (MANATEE_BOOKINGS_URL, SARASOTA_LISTING_URL):
        return text
    parts = urlsplit(text)
    if parts.scheme != "https" or parts.username or parts.password or parts.fragment:
        return None
    if parts.port not in (None, 443) or parts.netloc != (parts.hostname or ""):
        return None
    sarasota = _SARASOTA_DETAIL.fullmatch(text)
    if sarasota and parts.hostname == "cms.revize.com":
        return text
    manatee = _MANATEE_DETAIL.fullmatch(text)
    if manatee and parts.hostname == "manatee-sheriff.revize.com":
        if _MANATEE_BOOKING_ID.fullmatch(manatee.group(1)):
            return text
    return None


def relay_fetch_url(county: str, state: str, requested: str = "") -> Optional[str]:
    """Listing for this county, or ``requested`` when it is that county's detail URL."""
    listing = relay_target(county, state)
    if not listing:
        return None
    if not str(requested or "").strip():
        return listing
    canon = canonical_relay_url(requested)
    if canon is None:
        return None
    listing_host = urlsplit(listing).hostname
    if urlsplit(canon).hostname != listing_host:
        return None
    if listing == SARASOTA_LISTING_URL and "/revize/apps/sarasota/" not in urlsplit(canon).path and canon != listing:
        return None
    return canon


def fetch_allowlisted(
    plan: AccessPlan,
    target_url: str,
    strategy: str,
    *,
    env: Mapping[str, str],
    relay_get: RelayGet,
    page_fetch: StealthFetch,
) -> Tuple[int, str]:
    """Fetch one allowlisted URL with the strategy already chosen for this run.

    ``MAC_RELAY`` calls ``relay_get`` with that exact URL. Any other strategy
    does not use the relay. A URL outside the allowlist returns ``(404, "")``
    and calls neither fetcher.
    """
    canon = relay_fetch_url(plan.county, plan.state, target_url)
    if canon is None:
        return 404, ""
    if strategy == MAC_RELAY:
        url = str(env.get(RELAY_URL_ENV) or "").strip()
        token = str(env.get(RELAY_TOKEN_ENV) or "").strip()
        if not url or not token:
            return 0, ""
        return relay_get(url, token, plan.county, plan.state, canon)
    if strategy == STEALTH_SOLVER:
        key = str(env.get(SOLVER_ENV) or "").strip()
        if not key or not plan.allow_solver:
            return 0, ""
        return page_fetch(canon, key)
    return 0, ""
