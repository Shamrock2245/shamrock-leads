"""
Unified Passive Phone Intelligence Engine — ShamrockLeads osint-worker
======================================================================
Consolidates the ethical public-data capabilities of:
  - PhoneInfoga  : E.164/RFC3966/national parsing, carrier, line type, region,
                   timezones, categorized multi-format Google/DDG/Bing dorks
  - PhoneIntel   : VoIP/burner risk heuristics, Tellows/SpamCalls reputation,
                   OpenStreetMap Nominatim region geocoding, batch processing
  - SearchPhone  : Reddit public mentions, GitHub public code mentions,
                   Hudson Rock Cavalier infostealer exposure, optional
                   Veriphone/Numverify live carrier & SerpAPI live web search
  - phonsint     : Silent high-throughput recon (zero SMS/2FA triggers)

Security & Compliance:
  - Strictly passive / public-data only: NEVER sends SMS, calls, or OTPs.
  - Phone numbers are redacted in logs.
  - Every external lookup has a tight timeout and degrades cleanly without
    crashing the scan or fabricating data.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

import httpx
try:
    import phonenumbers
    from phonenumbers import PhoneNumberFormat, PhoneNumberType, carrier, geocoder, timezone as pn_timezone
    _HAS_PHONENUMBERS = True
except ImportError:  # pragma: no cover — fallback when tested outside osint-worker image
    phonenumbers = None  # type: ignore[assignment]
    PhoneNumberFormat = None  # type: ignore[assignment]
    PhoneNumberType = None  # type: ignore[assignment]
    carrier = None  # type: ignore[assignment]
    geocoder = None  # type: ignore[assignment]
    pn_timezone = None  # type: ignore[assignment]
    _HAS_PHONENUMBERS = False

log = logging.getLogger("osint_worker.phone_intel")

_VOIP_BURNER_KEYWORDS = (
    "textnow", "bandwidth", "twilio", "google voice", "onvoy", "sinch",
    "peerless", "burner", "telnyx", "plivo", "vonage", "magicjack",
    "pinger", "textfree", "talkatone", "dingtone", "skype", "ooma",
    "ringcentral", "voip", "inteliquent", "level 3", "neutral tandem",
    "aerialink", "fractel", "commio", "thinq", "flowroute", "nexmo",
)

_LINE_TYPE_LABELS = (
    {
        PhoneNumberType.MOBILE: "mobile",
        PhoneNumberType.FIXED_LINE: "landline",
        PhoneNumberType.FIXED_LINE_OR_MOBILE: "fixed_or_mobile",
        PhoneNumberType.VOIP: "voip",
        PhoneNumberType.TOLL_FREE: "toll_free",
        PhoneNumberType.PREMIUM_RATE: "premium_rate",
        PhoneNumberType.SHARED_COST: "shared_cost",
        PhoneNumberType.PERSONAL_NUMBER: "personal_number",
        PhoneNumberType.PAGER: "pager",
        PhoneNumberType.UAN: "uan",
        PhoneNumberType.VOICEMAIL: "voicemail",
        PhoneNumberType.UNKNOWN: "unknown",
    }
    if _HAS_PHONENUMBERS
    else {}
)

_FALLBACK_CC_REGION = {
    "1": "US",
    "44": "GB",
    "52": "MX",
    "33": "FR",
    "49": "DE",
    "34": "ES",
    "61": "AU",
}

_HUDSON_ROCK_USER_URL = "https://cavalier.hudsonrock.com/api/json/v2/osint-tools/search-by-username"
_VERIPHONE_URL = "https://api.veriphone.io/v2/verify"
_NUMVERIFY_URL = "http://apilayer.net/api/validate"
_SERPAPI_URL = "https://serpapi.com/search.json"
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
_REDDIT_SEARCH_URL = "https://www.reddit.com/search.json"
_GITHUB_CODE_URL = "https://api.github.com/search/code"
_USER_AGENT = "ShamrockLeads-OSINT/2.7 (ethical public-data phone recon)"


def _redact_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) >= 4:
        return f"***{digits[-4:]}"
    return f"[redacted:{hashlib.sha256((raw or '').encode()).hexdigest()[:6]}]"


def _parse_phone_metadata_fallback(cleaned: str, default_region: str = "US") -> Dict[str, Any]:
    """Deterministic regex fallback when phonenumbers is not installed (e.g. non-worker CI)."""
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7 or len(digits) > 15 or re.search(r"[A-Za-z]", cleaned):
        return {"valid": False, "error": "invalid phone format"}

    if cleaned.startswith("+"):
        matched_cc = None
        for cc in sorted(_FALLBACK_CC_REGION.keys(), key=len, reverse=True):
            if digits.startswith(cc) and len(digits) > len(cc) + 5:
                matched_cc = cc
                break
        country_code = matched_cc or digits[:2]
        national_digits = digits[len(country_code):]
        region_code = _FALLBACK_CC_REGION.get(country_code, "INTL")
    elif len(digits) == 10 and default_region.upper() == "US":
        country_code = "1"
        national_digits = digits
        region_code = "US"
    elif len(digits) == 11 and digits.startswith("1") and default_region.upper() == "US":
        country_code = "1"
        national_digits = digits[1:]
        region_code = "US"
    else:
        country_code = "1" if default_region.upper() == "US" else digits[:2]
        national_digits = digits[len(country_code):] if len(digits) > 10 else digits
        region_code = default_region.upper()

    e164 = f"+{country_code}{national_digits}"
    if len(national_digits) == 10 and country_code == "1":
        a, b, c = national_digits[:3], national_digits[3:6], national_digits[6:]
        dashed = f"{a}-{b}-{c}"
        dotted = f"{a}.{b}.{c}"
        paren = f"({a}) {b}-{c}"
        intl = f"+1 {dashed}"
        nat = paren
        rfc3966 = f"tel:+1-{dashed}"
    else:
        dashed = national_digits
        dotted = national_digits
        paren = national_digits
        intl = f"+{country_code} {national_digits}"
        nat = national_digits
        rfc3966 = f"tel:+{country_code}-{national_digits}"

    return {
        "valid": len(national_digits) >= 7,
        "possible": len(national_digits) >= 7,
        "input": cleaned,
        "e164": e164,
        "international": intl,
        "national": nat,
        "rfc3966": rfc3966,
        "country_code": country_code,
        "national_digits": national_digits,
        "region_code": region_code,
        "location": "United States" if region_code == "US" else region_code,
        "carrier": None,
        "line_type": "unknown",
        "timezones": [],
        "formats": {
            "e164": e164,
            "international": intl,
            "national": nat,
            "dashed": dashed,
            "dotted": dotted,
            "paren": paren,
            "digits": national_digits,
            "digits_with_cc": f"{country_code}{national_digits}",
        },
    }


def parse_phone_metadata(raw_phone: str, default_region: str = "US") -> Dict[str, Any]:
    """Validate and format a phone number with phonenumbers (offline, deterministic)."""
    cleaned = str(raw_phone or "").strip()
    if not cleaned:
        return {"valid": False, "error": "empty phone number"}

    if not _HAS_PHONENUMBERS:
        return _parse_phone_metadata_fallback(cleaned, default_region=default_region)

    try:
        region_hint = None if cleaned.startswith("+") else default_region
        pn = phonenumbers.parse(cleaned, region_hint)
    except phonenumbers.NumberParseException as exc:
        return {"valid": False, "error": f"invalid phone format: {exc}"}

    is_valid = phonenumbers.is_valid_number(pn)
    is_possible = phonenumbers.is_possible_number(pn)
    e164 = phonenumbers.format_number(pn, PhoneNumberFormat.E164)
    intl = phonenumbers.format_number(pn, PhoneNumberFormat.INTERNATIONAL)
    nat = phonenumbers.format_number(pn, PhoneNumberFormat.NATIONAL)
    rfc3966 = phonenumbers.format_number(pn, PhoneNumberFormat.RFC3966)

    country_code = str(pn.country_code)
    national_digits = str(pn.national_number)
    region_code = phonenumbers.region_code_for_number(pn) or default_region
    geo_desc = geocoder.description_for_number(pn, "en") or ""
    carrier_name = carrier.name_for_number(pn, "en") or ""
    tz_list = list(pn_timezone.time_zones_for_number(pn) or [])
    num_type = phonenumbers.number_type(pn)
    line_type = _LINE_TYPE_LABELS.get(num_type, "unknown")

    # Build clean search format variants (US 10-digit & international)
    if len(national_digits) == 10 and country_code == "1":
        a, b, c = national_digits[:3], national_digits[3:6], national_digits[6:]
        dashed = f"{a}-{b}-{c}"
        dotted = f"{a}.{b}.{c}"
        paren = f"({a}) {b}-{c}"
    else:
        dashed = re.sub(r"\s+", "-", nat.strip())
        dotted = re.sub(r"[\s-]+", ".", nat.strip())
        paren = nat

    return {
        "valid": is_valid,
        "possible": is_possible,
        "input": cleaned,
        "e164": e164,
        "international": intl,
        "national": nat,
        "rfc3966": rfc3966,
        "country_code": country_code,
        "national_digits": national_digits,
        "region_code": region_code,
        "location": geo_desc or None,
        "carrier": carrier_name or None,
        "line_type": line_type,
        "timezones": tz_list,
        "formats": {
            "e164": e164,
            "international": intl,
            "national": nat,
            "dashed": dashed,
            "dotted": dotted,
            "paren": paren,
            "digits": national_digits,
            "digits_with_cc": f"{country_code}{national_digits}",
        },
    }


def assess_burner_risk(
    *,
    line_type: Optional[str],
    carrier_name: Optional[str],
    valid: bool,
) -> Tuple[str, List[str]]:
    """Compute transparent VoIP / burner flight-risk assessment."""
    reasons: List[str] = []
    lt = (line_type or "").lower()
    carr = (carrier_name or "").lower()

    if not valid:
        reasons.append("Number failed E.164 structural validation")
    if lt == "voip":
        reasons.append("Line type reported as VoIP (virtual / app-based number)")
    elif lt == "toll_free":
        reasons.append("Toll-free number (not a personal mobile handset)")
    elif lt == "landline":
        reasons.append("Fixed landline (cannot receive iMessage/SMS)")

    matched_kw = [kw for kw in _VOIP_BURNER_KEYWORDS if kw in carr]
    if matched_kw:
        reasons.append(f"Carrier matches known VoIP/burner provider ({', '.join(matched_kw)})")

    if lt == "voip" or matched_kw:
        return "high", reasons
    if not valid or lt in ("toll_free", "premium_rate", "pager"):
        return "medium", reasons
    return "low", reasons


def build_phone_dorks(meta: Dict[str, Any]) -> Dict[str, List[Dict[str, str]]]:
    """Generate categorized 1-click OSINT dorks (PhoneInfoga + PhoneIntel + SearchPhone)."""
    fmts = meta.get("formats") or {}
    e164 = fmts.get("e164") or ""
    dashed = fmts.get("dashed") or ""
    paren = fmts.get("paren") or ""
    dotted = fmts.get("dotted") or ""
    digits = fmts.get("digits") or ""
    digits_cc = fmts.get("digits_with_cc") or ""
    region_code = (meta.get("region_code") or "US").upper()

    # Exact-phrase multi-format OR query
    or_terms = []
    for v in dict.fromkeys([e164, dashed, paren, dotted, digits]):
        if v:
            or_terms.append(f'"{v}"')
    base_q = " OR ".join(or_terms[:4])
    g = lambda q: f"https://www.google.com/search?q={quote_plus(q)}"
    ddg = lambda q: f"https://duckduckgo.com/?q={quote_plus(q)}"
    bing = lambda q: f"https://www.bing.com/search?q={quote_plus(q)}"

    social = [
        {"label": "Facebook Mentions", "engine": "Google", "url": g(f'site:facebook.com ({base_q})')},
        {"label": "Instagram Mentions", "engine": "Google", "url": g(f'site:instagram.com ({base_q})')},
        {"label": "LinkedIn Profiles", "engine": "Google", "url": g(f'site:linkedin.com ({base_q})')},
        {"label": "X / Twitter Posts", "engine": "Google", "url": g(f'(site:x.com OR site:twitter.com) ({base_q})')},
        {"label": "TikTok & YouTube", "engine": "Google", "url": g(f'(site:tiktok.com OR site:youtube.com) ({base_q})')},
    ]

    people = [
        {"label": "TruePeopleSearch", "engine": "Directory", "url": f"https://www.truepeoplesearch.com/resultphone?phoneno={quote_plus(digits)}"},
        {"label": "FastPeopleSearch", "engine": "Directory", "url": f"https://www.fastpeoplesearch.com/{quote_plus(dashed)}"},
        {"label": "Whitepages Reverse", "engine": "Directory", "url": f"https://www.whitepages.com/phone/1-{quote_plus(dashed)}"},
        {"label": "ThatsThem Reverse", "engine": "Directory", "url": f"https://thatsthem.com/phone/{quote_plus(dashed)}"},
        {"label": "Public Records & Docs", "engine": "Google", "url": g(f'({base_q}) (filetype:pdf OR filetype:doc OR "court" OR "arrest")')},
    ]

    reputation = [
        {"label": "Tellows Score", "engine": "Tellows", "url": f"https://www.tellows.com/num/{quote_plus(digits_cc or digits)}"},
        {"label": "SpamCalls Lookup", "engine": "SpamCalls", "url": f"https://spamcalls.net/en/number/{quote_plus(digits_cc or digits)}"},
        {"label": "800notes Reports", "engine": "Reputation", "url": f"https://800notes.com/Phone.aspx/{quote_plus(dashed)}"},
        {"label": "ShouldIAnswer", "engine": "Reputation", "url": f"https://www.shouldianswer.com/phone-number/{quote_plus(digits)}"},
        {"label": "Spam / Scam Footprints", "engine": "Google", "url": g(f'({base_q}) ("spam" OR "scam" OR "caller" OR "robocall")')},
    ]

    disposable = [
        {"label": "Temp / Burner SMS Sites", "engine": "Google", "url": g(f'(site:receive-smss.com OR site:sms24.me OR site:quackr.io OR site:temp-number.org OR site:receivesms.cc) ({base_q})')},
        {"label": "TextNow / VoIP Footprints", "engine": "Google", "url": g(f'({base_q}) ("textnow" OR "google voice" OR "burner" OR "voip")')},
        {"label": "Pastebin & Leaks", "engine": "Google", "url": g(f'(site:pastebin.com OR site:ghostbin.com OR site:justpaste.it) ({base_q})')},
    ]

    web = [
        {"label": "Google All-Format Exact", "engine": "Google", "url": g(base_q)},
        {"label": "DuckDuckGo All-Format", "engine": "DuckDuckGo", "url": ddg(base_q)},
        {"label": "Bing All-Format", "engine": "Bing", "url": bing(base_q)},
        {"label": "Classifieds & Marketplace", "engine": "Google", "url": g(f'(site:craigslist.org OR site:offerup.com OR site:ebay.com) ({base_q})')},
        {"label": "Reddit & Forums", "engine": "Google", "url": g(f'(site:reddit.com OR site:quora.com) ({base_q})')},
    ]

    if region_code != "US":
        # Keep non-US people search universal
        people = [p for p in people if p["engine"] != "Directory"] + [
            {"label": "Sync.me Reverse", "engine": "Directory", "url": f"https://sync.me/search/?number={quote_plus(e164)}"},
            {"label": "Google Directory Search", "engine": "Google", "url": g(base_q)},
        ]

    return {
        "social": social,
        "people": people,
        "reputation": reputation,
        "disposable": disposable,
        "web": web,
    }


async def _enrich_carrier_apis(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Optional Veriphone → Numverify live LRN carrier enrichment (when keys exist)."""
    veriphone_key = (os.getenv("VERIPHONE_API_KEY") or "").strip()
    numverify_key = (os.getenv("NUMVERIFY_API_KEY") or "").strip()
    e164 = meta.get("e164") or ""
    digits_cc = (meta.get("formats") or {}).get("digits_with_cc") or ""

    if not veriphone_key and not numverify_key:
        return {"status": "not_configured", "provider": None}

    if veriphone_key:
        try:
            r = await client.get(
                _VERIPHONE_URL,
                params={"phone": e164, "key": veriphone_key},
                timeout=7.0,
            )
            if r.status_code == 200:
                d = r.json()
                if d.get("status") == "success":
                    return {
                        "status": "ok",
                        "provider": "veriphone",
                        "valid": d.get("phone_valid"),
                        "carrier": d.get("carrier") or None,
                        "line_type": (d.get("phone_type") or "").lower() or None,
                        "region": d.get("phone_region") or None,
                    }
        except Exception as exc:
            log.debug("Veriphone lookup failed: %s", type(exc).__name__)

    if numverify_key:
        try:
            r = await client.get(
                _NUMVERIFY_URL,
                params={"access_key": numverify_key, "number": digits_cc},
                timeout=7.0,
            )
            if r.status_code == 200:
                d = r.json()
                if "error" not in d:
                    return {
                        "status": "ok",
                        "provider": "numverify",
                        "valid": d.get("valid"),
                        "carrier": d.get("carrier") or None,
                        "line_type": (d.get("line_type") or "").lower() or None,
                        "region": d.get("location") or None,
                    }
        except Exception as exc:
            log.debug("Numverify lookup failed: %s", type(exc).__name__)

    return {"status": "error", "provider": "veriphone/numverify"}


async def _check_reddit_mentions(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Search public Reddit JSON API for posts mentioning the phone number (SearchPhone)."""
    fmts = meta.get("formats") or {}
    q = f'"{fmts.get("dashed")}" OR "{fmts.get("paren")}" OR "{fmts.get("e164")}"'
    try:
        r = await client.get(
            _REDDIT_SEARCH_URL,
            params={"q": q, "limit": 8, "sort": "new"},
            headers={"User-Agent": _USER_AGENT},
            timeout=7.0,
        )
        if r.status_code == 429:
            return {"status": "rate_limited", "hits": []}
        if r.status_code != 200:
            return {"status": f"http_{r.status_code}", "hits": []}
        data = r.json()
        children = ((data.get("data") or {}).get("children") or []) if isinstance(data, dict) else []
        hits = []
        for ch in children[:8]:
            post = ch.get("data") if isinstance(ch, dict) else None
            if not isinstance(post, dict):
                continue
            permalink = post.get("permalink") or ""
            hits.append({
                "title": str(post.get("title") or "")[:160],
                "subreddit": post.get("subreddit_name_prefixed") or post.get("subreddit") or "",
                "url": f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink,
                "author": post.get("author") or None,
            })
        return {"status": "ok" if hits else "no_hits", "hits": hits}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__, "hits": []}


async def _check_github_mentions(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Search GitHub public code/issues for phone mentions (SearchPhone)."""
    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    fmts = meta.get("formats") or {}
    hdrs = {"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
        url = _GITHUB_CODE_URL
        q = f'"{fmts.get("dashed")}" OR "{fmts.get("e164")}"'
    else:
        # Unauthenticated GitHub /search/code returns 401; /search/issues works unauthenticated
        url = "https://api.github.com/search/issues"
        q = f'"{fmts.get("dashed")}" OR "{fmts.get("e164")}"'
    try:
        r = await client.get(url, params={"q": q, "per_page": 6}, headers=hdrs, timeout=7.0)
        if r.status_code in (403, 429):
            return {"status": "rate_limited", "hits": []}
        if r.status_code != 200:
            return {"status": f"http_{r.status_code}", "hits": []}
        data = r.json()
        items = (data.get("items") or []) if isinstance(data, dict) else []
        hits = []
        for it in items[:6]:
            if not isinstance(it, dict):
                continue
            repo_name = (it.get("repository") or {}).get("full_name") or it.get("repository_url", "").rsplit("/", 2)[-2:]
            if isinstance(repo_name, list):
                repo_name = "/".join(repo_name)
            hits.append({
                "title": str(it.get("name") or it.get("title") or "GitHub match")[:140],
                "repo": str(repo_name or ""),
                "url": it.get("html_url") or "",
            })
        return {
            "status": "ok" if hits else "no_hits",
            "scope": "code" if token else "issues_public",
            "hits": hits,
        }
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__, "hits": []}


async def _check_hudsonrock(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Check Hudson Rock Cavalier OSINT endpoint for infostealer logs (SearchPhone)."""
    fmts = meta.get("formats") or {}
    e164 = fmts.get("e164") or ""
    digits = fmts.get("digits") or ""
    query_val = e164 or digits
    if not query_val:
        return {"status": "skipped", "stealers": 0, "hits": []}
    try:
        r = await client.get(
            _HUDSON_ROCK_USER_URL,
            params={"username": query_val},
            headers={"User-Agent": _USER_AGENT},
            timeout=7.0,
        )
        if r.status_code == 429:
            return {"status": "rate_limited", "stealers": 0, "hits": []}
        if r.status_code != 200:
            return {"status": f"http_{r.status_code}", "stealers": 0, "hits": []}
        data = r.json()
        stealers = data.get("stealers") if isinstance(data, dict) else None
        if not isinstance(stealers, list):
            stealers = []
        hits = []
        for st in stealers[:5]:
            if not isinstance(st, dict):
                continue
            # Count and timing only. Computer names, malware paths, and
            # top_logins/top_passwords are stolen-account material and stay off
            # the staff payload.
            hits.append({
                "date_compromised": st.get("date_compromised"),
                "operating_system": st.get("operating_system"),
            })
        return {
            "status": "ok" if hits else "no_hits",
            "stealers": len(stealers),
            "message": data.get("message") if isinstance(data, dict) else None,
            "hits": hits,
        }
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__, "stealers": 0, "hits": []}


async def _check_tellows_reputation(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Check Tellows public reputation score page (PhoneIntel)."""
    fmts = meta.get("formats") or {}
    num = fmts.get("digits_with_cc") or fmts.get("digits") or ""
    tellows_url = f"https://www.tellows.com/num/{quote_plus(num)}"
    spamcalls_url = f"https://spamcalls.net/en/number/{quote_plus(num)}"
    out: Dict[str, Any] = {
        "status": "lookup_links_ready",
        "tellows_score": None,
        "tellows_url": tellows_url,
        "spamcalls_url": spamcalls_url,
        "comment_count": None,
    }
    try:
        r = await client.get(
            tellows_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; ShamrockOSINT/2.7)"},
            timeout=6.0,
            follow_redirects=True,
        )
        if r.status_code == 200:
            body = r.text[:40000]
            m_score = re.search(r"scoreimage/(\d)\.png|tellows\s+Score[:\s]*(\d)", body, re.I)
            if m_score:
                score = int(m_score.group(1) or m_score.group(2))
                out["tellows_score"] = score
                out["status"] = "ok"
            m_comments = re.search(r"(\d+)\s+comments?", body, re.I)
            if m_comments:
                out["comment_count"] = int(m_comments.group(1))
    except Exception:
        pass
    return out


async def _check_serpapi_web(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Optional SerpAPI live Google web search when SERPAPI_KEY is configured (SearchPhone)."""
    api_key = (os.getenv("SERPAPI_KEY") or "").strip()
    if not api_key:
        return {"status": "not_configured", "hits": []}
    fmts = meta.get("formats") or {}
    q = f'"{fmts.get("dashed")}" OR "{fmts.get("paren")}" OR "{fmts.get("e164")}"'
    try:
        r = await client.get(
            _SERPAPI_URL,
            params={"engine": "google", "q": q, "num": 8, "api_key": api_key},
            timeout=8.0,
        )
        if r.status_code != 200:
            return {"status": f"http_{r.status_code}", "hits": []}
        data = r.json()
        organic = (data.get("organic_results") or []) if isinstance(data, dict) else []
        hits = [
            {
                "title": str(x.get("title") or "")[:160],
                "url": x.get("link") or "",
                "snippet": str(x.get("snippet") or "")[:220],
            }
            for x in organic[:8]
            if isinstance(x, dict)
        ]
        return {"status": "ok" if hits else "no_hits", "hits": hits}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__, "hits": []}


async def _geocode_region(client: httpx.AsyncClient, meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Geocode phone area-code / carrier region via OpenStreetMap Nominatim (PhoneIntel)."""
    loc = (meta.get("location") or "").strip()
    region_code = (meta.get("region_code") or "").strip()
    if not loc and not region_code:
        return None
    query = f"{loc}, {region_code}" if (loc and region_code and region_code.lower() not in loc.lower()) else (loc or region_code)
    try:
        r = await client.get(
            _NOMINATIM_URL,
            params={"q": query, "format": "json", "limit": 1},
            headers={"User-Agent": _USER_AGENT},
            timeout=6.0,
        )
        if r.status_code != 200:
            return None
        rows = r.json()
        if isinstance(rows, list) and rows:
            first = rows[0]
            return {
                "latitude": float(first["lat"]),
                "longitude": float(first["lon"]),
                "label": first.get("display_name") or query,
                "query": query,
            }
    except Exception:
        return None
    return None


async def run_phone_intel(
    phone: str,
    *,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Execute unified passive phone intelligence recon for a single phone number.

    Options (all default True except check_serpapi which auto-skips if key unset):
      - check_carrier_api: bool (Veriphone/Numverify live carrier if keys configured)
      - check_reddit: bool (Reddit public mention search)
      - check_github: bool (GitHub public code/issue search)
      - check_hudsonrock: bool (Hudson Rock Cavalier infostealer exposure)
      - check_reputation: bool (Tellows + SpamCalls reputation)
      - check_serpapi: bool (SerpAPI live Google web search when SERPAPI_KEY set)
      - geocode_region: bool (OpenStreetMap Nominatim region coords for map)
      - generate_dorks: bool (5-category Google/DDG/Bing/Directory dorks)
    """
    opts = options if isinstance(options, dict) else {}
    result: Dict[str, Any] = {
        "tool": "phone_intel",
        "ok": False,
        "error": None,
        "warning": None,
        "accounts": [],
        "entities": [],
        "geo_points": [],
        "raw": {},
    }

    meta = parse_phone_metadata(phone)
    if not meta.get("valid") and not meta.get("possible"):
        result["error"] = meta.get("error") or "invalid phone number"
        return result

    log.info("phone_intel start phone=%s region=%s", _redact_phone(phone), meta.get("region_code"))

    want_carrier_api = opts.get("check_carrier_api", True)
    want_reddit = opts.get("check_reddit", True)
    want_github = opts.get("check_github", True)
    want_hudsonrock = opts.get("check_hudsonrock", True)
    want_reputation = opts.get("check_reputation", True)
    want_serpapi = opts.get("check_serpapi", False)
    want_geocode = opts.get("geocode_region", True)
    want_dorks = opts.get("generate_dorks", True)

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        coros: Dict[str, Any] = {}
        if want_carrier_api:
            coros["carrier_api"] = _enrich_carrier_apis(client, meta)
        if want_reddit:
            coros["reddit"] = _check_reddit_mentions(client, meta)
        if want_github:
            coros["github"] = _check_github_mentions(client, meta)
        if want_hudsonrock:
            coros["hudsonrock"] = _check_hudsonrock(client, meta)
        if want_reputation:
            coros["reputation"] = _check_tellows_reputation(client, meta)
        if want_serpapi:
            coros["serpapi"] = _check_serpapi_web(client, meta)
        if want_geocode:
            coros["geo"] = _geocode_region(client, meta)

        keys = list(coros.keys())
        gathered = await asyncio.gather(*coros.values(), return_exceptions=True) if keys else []
        checks: Dict[str, Any] = {}
        for k, val in zip(keys, gathered):
            if isinstance(val, Exception):
                checks[k] = {"status": "error", "error": type(val).__name__}
            else:
                checks[k] = val

    # Merge live carrier API results if present
    carrier_api = checks.get("carrier_api") if isinstance(checks.get("carrier_api"), dict) else {}
    if carrier_api.get("status") == "ok":
        if carrier_api.get("carrier"):
            meta["carrier"] = carrier_api["carrier"]
        if carrier_api.get("line_type"):
            meta["line_type"] = carrier_api["line_type"]
        if carrier_api.get("region") and not meta.get("location"):
            meta["location"] = carrier_api["region"]

    accounts: List[Dict[str, Any]] = []
    if opts.get("check_phoneinfoga", True):
        try:
            from phoneinfoga_cli import attach_phoneinfoga

            await attach_phoneinfoga(
                meta, checks, accounts, phone=str(meta.get("e164") or phone)
            )
        except Exception:
            checks["phoneinfoga"] = {
                "status": "error",
                "error": "phoneinfoga_failed",
                "passive": True,
            }
    else:
        checks["phoneinfoga"] = {"status": "skipped", "passive": True}

    burner_risk, risk_reasons = assess_burner_risk(
        line_type=meta.get("line_type"),
        carrier_name=meta.get("carrier"),
        valid=bool(meta.get("valid")),
    )
    meta["burner_risk"] = burner_risk
    meta["risk_reasons"] = risk_reasons
    if not meta.get("carrier_provider"):
        meta["carrier_provider"] = carrier_api.get("provider") or "phonenumbers_offline"

    dorks = build_phone_dorks(meta) if want_dorks else {}

    entities: List[Dict[str, Any]] = []
    geo_points: List[Dict[str, Any]] = []

    # Core carrier / line-type entity
    carrier_label = meta.get("carrier") or "Unknown / Ported"
    entities.append({
        "type": "phone",
        "value": meta["e164"],
        "source": "phone_intel",
        "module": "carrier",
        "confidence": "high",
        "context": (
            f"Type: {meta.get('line_type', 'unknown')} · Carrier: {carrier_label} · "
            f"Region: {meta.get('location') or meta.get('region_code')} · Burner risk: {burner_risk.upper()}"
        ),
    })

    if burner_risk == "high":
        entities.append({
            "type": "other",
            "value": f"VoIP / Burner Risk: {carrier_label} ({meta.get('line_type')})",
            "source": "phone_intel",
            "module": "voip_risk",
            "confidence": "high",
            "context": "; ".join(risk_reasons),
        })

    # Geocode region for OpenStreetMap visualization
    geo = checks.get("geo") if isinstance(checks.get("geo"), dict) else None
    if geo and geo.get("latitude") is not None and geo.get("longitude") is not None:
        geo_points.append({
            "latitude": geo["latitude"],
            "longitude": geo["longitude"],
            "source": "phone_intel",
            "kind": "area_code",
            "confidence": "low",
            "confidence_score": 25,
            "label": f"Area Code Region: {geo.get('label')}",
            "context": "Approximate area-code region, not a device GPS point",
            "observed_at": None,
        })
        entities.append({
            "type": "location",
            "value": str(geo.get("label") or meta.get("location") or ""),
            "source": "phone_intel",
            "module": "area_code_geo",
            "confidence": "medium",
            "context": "Approximate area-code / carrier region (not live GPS)",
        })

    # Reddit hits
    reddit = checks.get("reddit") if isinstance(checks.get("reddit"), dict) else {}
    for hit in (reddit.get("hits") or []):
        accounts.append({
            "platform": f"Reddit ({hit.get('subreddit') or 'mention'})",
            "url": hit.get("url") or "",
            "username": hit.get("author"),
            "profile_data": {"title": hit.get("title"), "mention_type": "phone"},
            "source": "phone_intel",
            "confidence": "likely",
            "category": "forum",
        })

    # GitHub hits
    github = checks.get("github") if isinstance(checks.get("github"), dict) else {}
    for hit in (github.get("hits") or []):
        accounts.append({
            "platform": f"GitHub ({hit.get('repo') or 'public'})",
            "url": hit.get("url") or "",
            "username": None,
            "profile_data": {"title": hit.get("title"), "mention_type": "phone"},
            "source": "phone_intel",
            "confidence": "likely",
            "category": "professional",
        })

    # Hudson Rock infostealer hits
    hr = checks.get("hudsonrock") if isinstance(checks.get("hudsonrock"), dict) else {}
    if hr.get("stealers"):
        entities.append({
            "type": "breach",
            "value": f"Hudson Rock Infostealer: {hr['stealers']} record(s) linked to phone",
            "source": "phone_intel",
            "module": "hudsonrock",
            "confidence": "high",
            "context": hr.get("message") or "Infostealer log exposure",
        })

    # Reputation / Tellows score
    rep = checks.get("reputation") if isinstance(checks.get("reputation"), dict) else {}
    if rep.get("tellows_score") is not None:
        entities.append({
            "type": "other",
            "value": f"Tellows Reputation Score: {rep['tellows_score']}/9",
            "source": "phone_intel",
            "module": "reputation",
            "confidence": "medium",
            "context": f"{rep.get('comment_count') or 0} community report(s) · 1=trustworthy, 9=spam",
        })

    # SerpAPI organic mentions
    serp = checks.get("serpapi") if isinstance(checks.get("serpapi"), dict) else {}
    for hit in (serp.get("hits") or []):
        accounts.append({
            "platform": "Web Mention (SerpAPI)",
            "url": hit.get("url") or "",
            "username": None,
            "profile_data": {"title": hit.get("title"), "snippet": hit.get("snippet")},
            "source": "phone_intel",
            "confidence": "likely",
            "category": "other",
        })

    summary_payload = {
        "metadata": meta,
        "burner_risk": burner_risk,
        "risk_reasons": risk_reasons,
        "dorks": dorks,
        "checks": {
            "carrier_api": carrier_api,
            "reddit": reddit,
            "github": github,
            "hudsonrock": hr,
            "reputation": rep,
            "serpapi": serp,
            "geo": geo,
            "phoneinfoga": checks.get("phoneinfoga") or {"status": "unavailable", "passive": True},
        },
    }

    result.update({
        "ok": True,
        "accounts": accounts,
        "entities": entities,
        "geo_points": geo_points,
        "phone_intel": summary_payload,
        "raw": summary_payload,
    })
    return result
