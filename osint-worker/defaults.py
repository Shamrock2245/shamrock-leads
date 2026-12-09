"""
OSINT scan policy defaults — ShamrockLeads osint-worker v2
===========================================================
Noise control and underwriting-friendly defaults.
Engines: Maigret · Sherlock · Blackbird · SpiderFoot · Ignorant · Holehe
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

# ── Timeouts ──────────────────────────────────────────────────────────────────
MAIGRET_TIMEOUT = int(os.getenv("OSINT_MAIGRET_TIMEOUT", "180"))
TOOKIE_TIMEOUT = int(os.getenv("OSINT_TOOKIE_TIMEOUT", "120"))
SHERLOCK_TIMEOUT = int(os.getenv("OSINT_SHERLOCK_TIMEOUT", "120"))
BLACKBIRD_TIMEOUT = int(os.getenv("OSINT_BLACKBIRD_TIMEOUT", "150"))
SPIDERFOOT_TIMEOUT = int(os.getenv("OSINT_SPIDERFOOT_TIMEOUT", "300"))
IGNORANT_TIMEOUT = int(os.getenv("OSINT_IGNORANT_TIMEOUT", "45"))
HOLEHE_TIMEOUT = int(os.getenv("OSINT_HOLEHE_TIMEOUT", "90"))
HIBF_TIMEOUT = int(os.getenv("OSINT_HIBF_TIMEOUT", "20"))
HIBF_BASE_URL = os.getenv("OSINT_HIBF_BASE_URL", "https://haveibeenflocked.com").rstrip("/")
TOUTATIS_TIMEOUT = int(os.getenv("OSINT_TOUTATIS_TIMEOUT", "60"))
GHUNT_TIMEOUT = int(os.getenv("OSINT_GHUNT_TIMEOUT", "90"))
H8MAIL_TIMEOUT = int(os.getenv("OSINT_H8MAIL_TIMEOUT", "90"))
MAX_TOUTATIS_USERNAMES = int(os.getenv("OSINT_MAX_TOUTATIS_USERNAMES", "3"))
MAIGRET_SITE_TIMEOUT = int(os.getenv("OSINT_MAIGRET_SITE_TIMEOUT", "12"))

# ── Quick vs deep site coverage ───────────────────────────────────────────────
# First-pass Maigret used to hit 250 sites while Holehe slammed 120+ modules
# concurrently — that looks like a rate-limit storm on a single lookup.
QUICK_TOP_SITES = int(os.getenv("OSINT_QUICK_TOP_SITES", "80"))
DEEP_TOP_SITES = int(os.getenv("OSINT_DEEP_TOP_SITES", "800"))
MAX_NAME_DERIVED_USERNAMES = int(os.getenv("OSINT_MAX_NAME_USERNAMES", "2"))
MAX_MAIGRET_USERNAMES = int(os.getenv("OSINT_MAX_MAIGRET_USERNAMES", "2"))

# Holehe: never fire 120 modules at once from one VPS IP.
HOLEHE_CONCURRENCY = max(1, int(os.getenv("OSINT_HOLEHE_CONCURRENCY", "3")))
HOLEHE_GAP_S = float(os.getenv("OSINT_HOLEHE_GAP_S", "0.25"))
IGNORANT_GAP_S = float(os.getenv("OSINT_IGNORANT_GAP_S", "0.6"))

# Underwriting-useful first-pass email checks. Deep scan still runs the rest.
HOLEHE_QUICK_MODULES = frozenset(
    os.getenv(
        "OSINT_HOLEHE_QUICK_MODULES",
        "instagram,facebook,twitter,x,google,microsoft,apple,amazon,paypal,"
        "venmo,cashapp,snapchat,tiktok,linkedin,yahoo,protonmail,discord,"
        "reddit,github,pinterest,ebay,uber,lyft,spotify,netflix,onlyfans,"
        "twitch,skype,whatsapp,telegram,signal,wordpress,dropbox,adobe",
    ).lower().replace(" ", "").split(",")
) - {""}

# Chronic first-hit rate-limiters with low bail-bond value.
HOLEHE_SKIP_MODULES = frozenset(
    os.getenv(
        "OSINT_HOLEHE_SKIP_MODULES",
        "voxmedia,atlassian,nimblr,teamleader,office365,envato,rambler,"
        "seoclerks,freelancer,codecademy,codechef",
    ).lower().replace(" ", "").split(",")
) - {""}

USERNAME_ENGINES = frozenset({"maigret", "tookie", "sherlock", "blackbird", "whatsmyname"})

# Always disable Maigret recursion / ID permutation noise
MAIGRET_NO_RECURSION = True
MAIGRET_NO_AUTOUPDATE = True

# Degraded quality thresholds
DEGRADED_ACCESS_DENIED_RATIO = float(os.getenv("OSINT_DEGRADED_ACCESS_RATIO", "0.15"))
DEGRADED_BOT_RATIO = float(os.getenv("OSINT_DEGRADED_BOT_RATIO", "0.10"))


def resolve_tool_flags(
    *,
    email: Optional[str],
    run_maigret: Optional[bool],
    run_blackbird: Optional[bool],
    second_opinion: bool = False,
) -> Tuple[bool, bool, List[str]]:
    """
    Legacy v1 policy resolver.
    Policy:
      - Maigret ON by default.
      - Blackbird OFF by default.
      - Blackbird ON when email is provided.
      - Blackbird ON when second_opinion=True.
    """
    notes: List[str] = []

    if run_maigret is None:
        want_maigret = True
        notes.append("policy: maigret default ON")
    else:
        want_maigret = bool(run_maigret)
        notes.append(f"policy: maigret explicit={'on' if want_maigret else 'off'}")

    if run_blackbird is None:
        if email and str(email).strip():
            want_blackbird = True
            notes.append("policy: blackbird ON (email-focused)")
        elif second_opinion:
            want_blackbird = True
            notes.append("policy: blackbird ON (second opinion)")
        else:
            want_blackbird = False
            notes.append("policy: blackbird default OFF")
    else:
        want_blackbird = bool(run_blackbird)
        notes.append(f"policy: blackbird explicit={'on' if want_blackbird else 'off'}")

    if second_opinion and want_blackbird and want_maigret:
        notes.append("policy: dual-engine second-opinion scan")

    return want_maigret, want_blackbird, notes


def build_username_candidates(
    usernames: Optional[List[str]],
    full_name: Optional[str],
) -> List[str]:
    """
    Prefer explicit usernames. Cap low-quality name-derived guesses.
    """
    ordered: List[str] = []
    seen: set[str] = set()

    def _add(u: str) -> None:
        key = (u or "").strip()
        if len(key) < 3:
            return
        low = key.lower()
        if low in seen:
            return
        if key.isdigit():
            return
        seen.add(low)
        ordered.append(key)

    for u in usernames or []:
        _add(u)

    derived: List[str] = []
    if full_name:
        parts = full_name.lower().split()
        if len(parts) >= 2:
            first, last = parts[0], parts[-1]
            candidates = [
                f"{first}.{last}",
                f"{first}{last}",
                f"{first}_{last}",
                f"{first[0]}{last}",
            ]
            for c in candidates:
                if len(derived) >= MAX_NAME_DERIVED_USERNAMES:
                    break
                low = c.lower()
                if low in seen:
                    continue
                derived.append(c)
                seen.add(low)

    ordered.extend(derived)
    return ordered[:max(MAX_MAIGRET_USERNAMES + 2, 4)]


def maigret_site_args(deep_scan: bool) -> List[str]:
    """CLI args for site coverage."""
    if deep_scan:
        return ["--top-sites", str(DEEP_TOP_SITES)]
    return ["--top-sites", str(QUICK_TOP_SITES)]


def module_short_name(mod: Any) -> str:
    raw = getattr(mod, "__name__", "") or str(mod)
    return str(raw).rsplit(".", 1)[-1].lower().strip()


def select_holehe_modules(modules: List[Any], *, deep: bool = False) -> List[Any]:
    """Drop junk rate-limit bait; on a first pass keep underwriting-useful sites."""
    kept: List[Any] = []
    for mod in modules or []:
        name = module_short_name(mod)
        if not name or name in HOLEHE_SKIP_MODULES:
            continue
        kept.append(mod)
    if deep or not HOLEHE_QUICK_MODULES:
        return kept
    quick = [mod for mod in kept if module_short_name(mod) in HOLEHE_QUICK_MODULES]
    return quick or kept


def dedupe_accounts(accounts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Dedupe by (source, platform lower, url host+path)."""
    from urllib.parse import urlparse

    out: List[Dict[str, Any]] = []
    seen: set = set()
    for a in accounts:
        if not isinstance(a, dict):
            continue
        url = str(a.get("url") or "")
        host = ""
        path = ""
        try:
            p = urlparse(url)
            host = (p.netloc or "").lower().removeprefix("www.")
            path = (p.path or "").rstrip("/").lower()
        except Exception:
            host = url.lower()
        platform = str(a.get("platform") or "").lower().strip()
        source = str(a.get("source") or "")
        key = (source, platform, host, path) if host else (source, platform, url)
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def score_signals(accounts: List[Dict], subject_type: str = "defendant") -> Tuple[int, List[Dict]]:
    """0-40 OSINT risk delta + signals (advisory only)."""
    import json as _json

    signals: List[Dict] = []
    score = 0
    total = len(accounts)

    if total >= 30:
        score += 20
        signals.append({
            "signal_type": "high_account_count",
            "severity": "high",
            "detail": f"{total} accounts found — possible multiple identities.",
            "source": "osint_engine",
        })
    elif total >= 15:
        score += 10
        signals.append({
            "signal_type": "high_account_count",
            "severity": "medium",
            "detail": f"{total} accounts found — above-average digital footprint.",
            "source": "osint_engine",
        })

    platforms = {str(a.get("platform", "")).lower() for a in accounts}
    oos = platforms & {"craigslist", "nextdoor", "meetup"}
    if oos:
        score += 8
        signals.append({
            "signal_type": "out_of_state",
            "severity": "medium",
            "detail": f"Active on platforms suggesting possible relocation: {', '.join(sorted(oos))}.",
            "source": "osint_engine",
        })

    # Phone-linked social (Ignorant): IG / Snap / Amazon registration checks
    phone_linked = [
        a for a in accounts
        if str(a.get("source") or "") == "ignorant"
        and (a.get("profile_data") or {}).get("phone_registered")
    ]
    if phone_linked:
        names = sorted({str(a.get("platform") or "") for a in phone_linked if a.get("platform")})
        score += min(12, 4 * len(phone_linked))
        signals.append({
            "signal_type": "phone_linked_social",
            "severity": "medium" if len(phone_linked) < 3 else "high",
            "detail": (
                f"Phone number appears registered on: {', '.join(names)}. "
                "(Ignorant passive check — does not message the target.)"
            ),
            "source": "ignorant",
        })

    # Flock LE search audit (Have I Been Flocked): public FOIA logs, not camera hits
    hibf_hits = [
        a for a in accounts
        if str(a.get("source") or "") == "hibf"
        and (a.get("profile_data") or {}).get("le_searched")
    ]
    if hibf_hits:
        score += min(12, 4 * len(hibf_hits))
        signals.append({
            "signal_type": "flock_le_search",
            "severity": "medium" if len(hibf_hits) < 5 else "high",
            "detail": (
                f"Public Flock audit logs show {len(hibf_hits)} LE search record(s) "
                f"for this plate (Have I Been Flocked — incomplete FOIA data, "
                f"not a live camera hit)."
            ),
            "source": "hibf",
        })

    # Email-linked accounts (Holehe): which sites this address is registered on
    holehe_hits = [
        a for a in accounts
        if str(a.get("source") or "") == "holehe"
        and (a.get("profile_data") or {}).get("email_registered")
    ]
    if holehe_hits:
        names = sorted({str(a.get("platform") or "") for a in holehe_hits if a.get("platform")})
        score += min(14, 3 * len(holehe_hits))
        signals.append({
            "signal_type": "email_linked_accounts",
            "severity": "medium" if len(holehe_hits) < 8 else "high",
            "detail": (
                f"Email appears registered on {len(holehe_hits)} site(s): "
                f"{', '.join(names[:12])}{'…' if len(names) > 12 else ''}. "
                "(Holehe passive check — does not notify the target.)"
            ),
            "source": "holehe",
        })

    # Instagram PII enrichment (Toutatis): public/obfuscated email or phone on profile
    toutatis_hits = [a for a in accounts if str(a.get("source") or "") == "toutatis"]
    pii_hits = []
    for a in toutatis_hits:
        pd = a.get("profile_data") or {}
        if pd.get("public_email") or pd.get("obfuscated_email"):
            pii_hits.append("email")
        if pd.get("public_phone") or pd.get("obfuscated_phone"):
            pii_hits.append("phone")
    if pii_hits:
        score += min(15, 5 * len(set(pii_hits)) + 3 * len(toutatis_hits))
        signals.append({
            "signal_type": "instagram_contact_pii",
            "severity": "high" if "email" in pii_hits and "phone" in pii_hits else "medium",
            "detail": (
                f"Toutatis recovered Instagram contact fields "
                f"({', '.join(sorted(set(pii_hits)))}) on {len(toutatis_hits)} profile(s)."
            ),
            "source": "toutatis",
        })

    ghunt_locs = [
        a for a in accounts
        if str(a.get("source") or "") == "ghunt"
        and (a.get("profile_data") or {}).get("has_location")
    ]
    if ghunt_locs:
        score += min(16, 6 + 2 * len(ghunt_locs))
        signals.append({
            "signal_type": "google_maps_footprint",
            "severity": "high",
            "detail": (
                f"GHunt recovered Google Maps/review location footprint "
                "from the Google account (not a phone ping)."
            ),
            "source": "ghunt",
        })

    h8mail_hits = [
        a for a in accounts
        if str(a.get("source") or "") == "h8mail"
        and (a.get("profile_data") or {}).get("pwned")
    ]
    if h8mail_hits:
        score += min(14, 4 + 2 * len(h8mail_hits))
        signals.append({
            "signal_type": "email_breach_exposure",
            "severity": "high" if len(h8mail_hits) >= 3 else "medium",
            "detail": (
                f"h8mail found this email in {len(h8mail_hits)} breach source(s). "
                "Passwords are not logged; open the raw report for staff review."
            ),
            "source": "h8mail",
        })

    legal_keywords = {"arrest", "mugshot", "inmate", "offender", "warrant", "felony", "conviction"}
    for acct in accounts:
        profile_text = _json.dumps(acct.get("profile_data") or {}).lower()
        found = legal_keywords & set(profile_text.split())
        if found:
            score += 15
            signals.append({
                "signal_type": "criminal_record_mention",
                "severity": "high",
                "detail": (
                    f"Criminal/legal keywords found on {acct.get('platform', 'unknown')}: "
                    f"{', '.join(sorted(found))}."
                ),
                "source": acct.get("source", "osint_engine"),
            })
            break

    crypto_platforms = platforms & {"binance", "coinbase", "kraken", "localbitcoins", "paxful", "bybit"}
    if crypto_platforms:
        score += 5
        signals.append({
            "signal_type": "crypto_footprint",
            "severity": "medium",
            "detail": f"Discovered accounts on cryptocurrency exchange(s): {', '.join(sorted(crypto_platforms))}.",
            "source": "osint_engine",
        })

    stealth_platforms = platforms & {"telegram", "signal", "session", "element", "keybase"}
    if len(stealth_platforms) >= 2:
        score += 5
        signals.append({
            "signal_type": "encrypted_comms_footprint",
            "severity": "medium",
            "detail": f"Discovered accounts on encrypted/privacy messaging channels: {', '.join(sorted(stealth_platforms))}.",
            "source": "osint_engine",
        })

    if total == 0:
        score += 12
        signals.append({
            "signal_type": "social_inactivity",
            "severity": "medium",
            "detail": "No social media presence found — subject may be using aliases.",
            "source": "osint_engine",
        })

    return min(score, 40), signals


def assess_maigret_quality(stderr: str, stdout: str = "") -> Dict[str, Any]:
    """Heuristic quality from Maigret console output."""
    import re
    text = f"{stderr or ''}\n{stdout or ''}"
    reasons: List[str] = []
    degraded = False

    ratios = {}
    for m in re.finditer(
        r'Too many errors of type "([^"]+)"\s*\(([0-9.]+)%\)', text, re.I,
    ):
        kind = m.group(1).lower()
        pct = float(m.group(2)) / 100.0
        ratios[kind] = pct

    access = max(
        (v for k, v in ratios.items() if "access denied" in k or "forbidden" in k),
        default=0.0,
    )
    bot = max(
        (v for k, v in ratios.items() if "bot" in k or "cloudflare" in k or "just a moment" in k),
        default=0.0,
    )

    if access >= DEGRADED_ACCESS_DENIED_RATIO:
        degraded = True
        reasons.append(f"high access-denied rate ({access:.0%})")
    if bot >= DEGRADED_BOT_RATIO:
        degraded = True
        reasons.append(f"high bot/challenge rate ({bot:.0%})")

    return {"degraded": degraded, "reasons": reasons, "error_ratios": ratios}
