"""
ShamrockLeads Dashboard — Extension Initialization
Centralized init for MongoDB (Motor), Redis, and BlueBubbles config.
Avoids circular imports by keeping all singletons here.
"""
from __future__ import annotations

import os
import re as re_mod
from motor.motor_asyncio import AsyncIOMotorClient

# ── MongoDB (Motor — async) ──
_mongo_client = None
_mongo_db = None


def get_mongo_client():
    """Lazy-init the Motor async MongoDB client."""
    global _mongo_client, _mongo_db
    if _mongo_client is not None:
        try:
            loop = getattr(_mongo_client, "get_io_loop", lambda: None)()
            if loop is not None and loop.is_closed():
                _mongo_client = None
                _mongo_db = None
        except Exception:
            _mongo_client = None
            _mongo_db = None

    if _mongo_client is None:
        uri = os.getenv("MONGODB_URI", "")
        if not uri:
            raise RuntimeError("MONGODB_URI not set — copy .env.example to .env and fill it in")
        _mongo_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10000)
    return _mongo_client


def get_raw_db():
    """Return the Motor database with no tenant proxy.

    Startup work and the membership lookup use this only when they are about
    to bind a tenant themselves, or when they must read the platform directory
    before a request tenant exists. Request and job paths stay on ``get_db``.
    """
    global _mongo_db
    client = get_mongo_client()
    if _mongo_db is None:
        db_name = os.getenv("MONGODB_DB_NAME", "ShamrockBailDB")
        _mongo_db = client[db_name]
    return _mongo_db


def get_db():
    """Return the database handle (Motor async).

    This is the tenancy chokepoint, together with ``get_collection``.
    ``SAAS_MULTI_TENANT`` defaults off, and this function then returns the
    raw Motor database so Shamrock's queries are unchanged.

    When the flag is on, the handle is a proxy: global collections (the
    allowlist in ``dashboard.tenancy.constants``) stay raw, and every other
    collection is pinned to the current tenant or rejected.
    """
    raw = get_raw_db()
    from dashboard.tenancy.flag import multi_tenant_enabled
    if not multi_tenant_enabled():
        return raw
    from dashboard.tenancy.scope import TenantScopedDatabase
    return TenantScopedDatabase(raw)


# Convenience collection accessors. Always go through get_db() so the flag
# lives in one place. Do not open a second Motor client for request paths.
def get_collection(name: str):
    return get_db()[name]


# ── BlueBubbles iMessage Config (Multi-Server) ──

BB_SERVERS = {}

# Runtime URL overrides (updated dynamically by iMac sync script)
_BB_URL_OVERRIDES = {}

_BB_PHONES = [
    ("0178", "(239) 955-0178", "shamrockbailoffice@gmail.com"),
    ("0314", "(239) 955-0314", "admin@shamrockbailbonds.biz"),
]

# Shared API key for iMac → VPS config updates (no hardcoded fallback; fail closed when unset)
BB_CONFIG_API_KEY = (os.getenv("BB_CONFIG_API_KEY") or "").strip()


def init_bluebubbles():
    """Load BlueBubbles server configs from environment variables.

    Mutates BB_SERVERS in place (clear + update). Do not rebind the name —
    many modules hold ``from dashboard.extensions import BB_SERVERS`` and
    would keep pointing at a discarded empty dict if we assigned a new object.

    Preferred path for 0178 (best practice):
      1. Runtime override
      2. Tailscale direct (100.x iMac) when reachable
      3. BLUEBUBBLES_URL_0178 / BLUEBUBBLES_URL env (ngrok/frp)
      4. BLUEBUBBLES_FRP_URL last-resort
    """
    import socket
    from urllib.parse import urlparse

    loaded: dict = {}
    for suffix, label, email in _BB_PHONES:
        # Check runtime overrides first, then env vars
        url = _BB_URL_OVERRIDES.get(suffix, "") or os.getenv(f"BLUEBUBBLES_URL_{suffix}", "").rstrip("/")
        pw = os.getenv(f"BLUEBUBBLES_PASSWORD_{suffix}", "")
        # Legacy single-server fallback for first server
        if not url and suffix == "0178":
            url = _BB_URL_OVERRIDES.get("0178", "") or os.getenv("BLUEBUBBLES_URL", "").rstrip("/")
            pw = pw or os.getenv("BLUEBUBBLES_PASSWORD", "")
        # Prefer Tailscale direct for primary BB even if Firebase/ngrok overrode
        if suffix == "0178":
            try:
                from config.tailscale import ts_config
                preferred = ts_config.get_bb_url_with_fallback(url)
                if preferred:
                    url = preferred.rstrip("/")
            except Exception as ts_err:
                print(f"  ⚠️  BB Tailscale resolve skipped: {ts_err}")
        if url:
            loaded[f"239955{suffix}"] = {
                "url": url,
                "password": pw,
                "label": label,
                "email": email,
                "suffix": suffix,
            }
            # DNS resolution check at init time (helps diagnose tunnel connectivity)
            try:
                parsed = urlparse(url)
                hostname = parsed.hostname or ""
                port = parsed.port or (443 if (parsed.scheme or "https") == "https" else 80)
                if hostname:
                    resolved = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
                    ip = resolved[0][4][0] if resolved else "unknown"
                    print(f"  ✅ BB [{suffix}] DNS OK: {hostname}:{port} -> {ip}")
            except Exception as dns_err:
                print(f"  ⚠️  BB [{suffix}] DNS FAILED for {url}: {dns_err}")

    BB_SERVERS.clear()
    BB_SERVERS.update(loaded)


def update_bb_url(suffix: str, new_url: str):
    """Update a BlueBubbles server URL at runtime (no restart needed)."""
    _BB_URL_OVERRIDES[suffix] = new_url.rstrip("/")
    # Re-init to pick up the change
    init_bluebubbles()
    return BB_SERVERS


def get_bb_server(from_number: str):
    """Look up the BlueBubbles server config for a given from_number."""
    global BB_SERVERS
    if not BB_SERVERS:
        init_bluebubbles()
    if not BB_SERVERS:
        return None
    if from_number in BB_SERVERS:
        return BB_SERVERS[from_number]
    for key, srv in BB_SERVERS.items():
        if from_number and key.endswith(str(from_number)[-4:]):
            return srv
    return next(iter(BB_SERVERS.values()), None)


# ── Phone Formatter ──

def format_phone(raw):
    """Normalize a US phone number to +1XXXXXXXXXX."""
    digits = re_mod.sub(r"\D", "", str(raw))
    if len(digits) == 10:
        digits = "1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return None


# ── Outreach Config Helpers (used by imessage_automation + agent_brain) ──

def is_business_hours(config: dict) -> bool:
    """Check if current time (US Eastern) is within configured business hours."""
    from datetime import datetime, timezone, timedelta
    # US Eastern = UTC-4 (EDT) or UTC-5 (EST) — approximate with -4
    et_now = datetime.now(timezone.utc) + timedelta(hours=-4)
    hour = et_now.hour
    bh = config.get("business_hours", {"start": 8, "end": 20})
    return bh.get("start", 8) <= hour < bh.get("end", 20)


# ── POA Receipt Data (seed inventory on first boot) ──

POA_RECEIPT_DATA = [
    # OSI — Receipt dated 04/20/2026, exp 31-Dec-26
    {"surety_id": "osi", "prefix": "OSI3",   "max_bond": 3_000,   "start": 20134295, "end": 20134324, "exp": "2026-12-31"},
    {"surety_id": "osi", "prefix": "OSI6",   "max_bond": 6_000,   "start": 20132136, "end": 20132150, "exp": "2026-12-31"},
    {"surety_id": "osi", "prefix": "OSI16",  "max_bond": 16_000,  "start": 20136624, "end": 20136639, "exp": "2026-12-31"},
    {"surety_id": "osi", "prefix": "OSI51",  "max_bond": 51_000,  "start": 20127651, "end": 20127660, "exp": "2026-12-31"},
    {"surety_id": "osi", "prefix": "OSI101", "max_bond": 101_000, "start": 20128283, "end": 20128284, "exp": "2026-12-31"},
    {"surety_id": "osi", "prefix": "OSI251", "max_bond": 251_000, "start": 20129019, "end": 20129020, "exp": "2026-12-30"},
    # Palmetto — Package #192184, dated 04/20/2026
    {"surety_id": "palmetto", "prefix": "PSC2",   "max_bond": 2_000,   "start": 2644650, "end": 2644669, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC5",   "max_bond": 5_000,   "start": 2644670, "end": 2644777, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC15",  "max_bond": 15_000,  "start": 2644778, "end": 2644790, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC25",  "max_bond": 25_000,  "start": 2644791, "end": 2644809, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC50",  "max_bond": 50_000,  "start": 2644810, "end": 2644813, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC75",  "max_bond": 75_000,  "start": 2644814, "end": 2644814, "exp": None},
    {"surety_id": "palmetto", "prefix": "PSC105", "max_bond": 105_000, "start": 2644815, "end": 2644815, "exp": None},
]

# ── Master list of all registered scraper counties (FL + GA + SC + NC + TN + TX + LA) ──
# Format: "County (ST)" so multi-state name collisions (Lee, Sumter, Polk…) stay unique.
# Mongo stores bare county + separate state field — parsers strip the (ST) for queries.
REGISTERED_COUNTIES = sorted([
    # ── Florida (all 67 counties — Wave 2 full coverage registered in main.py) ──
    "Alachua (FL)",
    "Baker (FL)",
    "Bay (FL)",
    "Bradford (FL)",
    "Brevard (FL)",
    "Broward (FL)",
    "Calhoun (FL)",
    "Charlotte (FL)",
    "Citrus (FL)",
    "Clay (FL)",
    "Collier (FL)",
    "Columbia (FL)",
    "DeSoto (FL)",
    "Dixie (FL)",
    "Duval (FL)",
    "Escambia (FL)",
    "Flagler (FL)",
    "Franklin (FL)",
    "Gadsden (FL)",
    "Gilchrist (FL)",
    "Glades (FL)",
    "Gulf (FL)",
    "Hamilton (FL)",
    "Hardee (FL)",
    "Hendry (FL)",
    "Hernando (FL)",
    "Highlands (FL)",
    "Hillsborough (FL)",
    "Holmes (FL)",
    "Indian River (FL)",
    "Jackson (FL)",
    "Jefferson (FL)",
    "Lafayette (FL)",
    "Lake (FL)",
    "Lee (FL)",
    "Leon (FL)",
    "Levy (FL)",
    "Liberty (FL)",
    "Madison (FL)",
    "Manatee (FL)",
    "Manatee Clerk (FL)",
    "Marion (FL)",
    "Martin (FL)",
    "Miami-Dade (FL)",
    "Monroe (FL)",
    "Nassau (FL)",
    "Okaloosa (FL)",
    "Okeechobee (FL)",
    "Orange (FL)",
    "Osceola (FL)",
    "Palm Beach (FL)",
    "Pasco (FL)",
    "Pinellas (FL)",
    "Polk (FL)",
    "Putnam (FL)",
    "Santa Rosa (FL)",
    "Sarasota (FL)",
    "Seminole (FL)",
    "St. Johns (FL)",
    "St. Lucie (FL)",
    "Sumter (FL)",
    "Suwannee (FL)",
    "Taylor (FL)",
    "Union (FL)",
    "Volusia (FL)",
    "Wakulla (FL)",
    "Walton (FL)",
    "Washington (FL)",
    # ── Georgia ──
    "Bacon (GA)",
    "Baker (GA)",
    "Banks (GA)",
    "Barrow (GA)",
    "Bartow (GA)",
    "Bibb (GA)",
    "Brantley (GA)",
    "Bryan (GA)",
    "Bulloch (GA)",
    "Camden (GA)",
    "Carroll (GA)",
    "Catoosa (GA)",
    "Chatham (GA)",
    "Cherokee (GA)",
    "Clarke (GA)",
    "Cobb (GA)",
    "Columbia (GA)",
    "Coweta (GA)",
    "Crawford (GA)",
    "Dawson (GA)",
    "Decatur (GA)",
    "DeKalb (GA)",
    "Dodge (GA)",
    "Dougherty (GA)",
    "Douglas (GA)",
    "Echols (GA)",
    "Emanuel (GA)",
    "Fayette (GA)",
    "Floyd (GA)",
    "Forsyth (GA)",
    "Fulton (GA)",
    "Glynn (GA)",
    "Grady (GA)",
    "Gwinnett (GA)",
    "Habersham (GA)",
    "Hall (GA)",
    "Hancock (GA)",
    "Haralson (GA)",
    "Heard (GA)",
    "Henry (GA)",
    "Houston (GA)",
    "Jasper (GA)",
    "Johnson (GA)",
    "Jones (GA)",
    "Lee (GA)",
    "Liberty (GA)",
    "Lowndes (GA)",
    "Lumpkin (GA)",
    "Macon (GA)",
    "McIntosh (GA)",
    "Miller (GA)",
    "Murray (GA)",
    "Muscogee (GA)",
    "Oconee (GA)",
    "Oglethorpe (GA)",
    "Paulding (GA)",
    "Pickens (GA)",
    "Polk (GA)",
    "Pulaski (GA)",
    "Putnam (GA)",
    "Randolph (GA)",
    "Richmond (GA)",
    "Rockdale (GA)",
    "Spalding (GA)",
    "Sumter (GA)",
    "Tattnall (GA)",
    "Taylor (GA)",
    "Thomas (GA)",
    "Toombs (GA)",
    "Treutlen (GA)",
    "Troup (GA)",
    "Twiggs (GA)",
    "Upson (GA)",
    "Walton (GA)",
    "Gordon (GA)",
    "Walker (GA)",
    "Whitfield (GA)",
    "Tift (GA)",
    "Ware (GA)",
    "Coffee (GA)",
    "Appling (GA)",
    "Bleckley (GA)",
    "Crisp (GA)",
    "Laurens (GA)",
    "Effingham (GA)",
    # ── South Carolina (all 46) ──
    "Abbeville (SC)",
    "Aiken (SC)",
    "Allendale (SC)",
    "Anderson (SC)",
    "Bamberg (SC)",
    "Barnwell (SC)",
    "Beaufort (SC)",
    "Berkeley (SC)",
    "Calhoun (SC)",
    "Charleston (SC)",
    "Cherokee (SC)",
    "Chester (SC)",
    "Chesterfield (SC)",
    "Clarendon (SC)",
    "Colleton (SC)",
    "Darlington (SC)",
    "Dillon (SC)",
    "Dorchester (SC)",
    "Edgefield (SC)",
    "Fairfield (SC)",
    "Florence (SC)",
    "Georgetown (SC)",
    "Greenville (SC)",
    "Greenwood (SC)",
    "Hampton (SC)",
    "Horry (SC)",
    "Jasper (SC)",
    "Kershaw (SC)",
    "Lancaster (SC)",
    "Laurens (SC)",
    "Lee (SC)",
    "Lexington (SC)",
    "Marion (SC)",
    "Marlboro (SC)",
    "McCormick (SC)",
    "Newberry (SC)",
    "Oconee (SC)",
    "Orangeburg (SC)",
    "Pickens (SC)",
    "Richland (SC)",
    "Saluda (SC)",
    "Spartanburg (SC)",
    "Sumter (SC)",
    "Union (SC)",
    "Williamsburg (SC)",
    "York (SC)",
    # ── North Carolina (wave-1 registered scrapers) ──
    "Alamance (NC)",
    "Anson (NC)",
    "Brunswick (NC)",
    "Cabarrus (NC)",
    "Cleveland (NC)",
    "Davidson (NC)",
    "Davie (NC)",
    "Duplin (NC)",
    "Durham (NC)",
    "Edgecombe (NC)",
    "Gaston (NC)",
    "Harnett (NC)",
    "Henderson (NC)",
    "Hoke (NC)",
    "Iredell (NC)",
    "Lincoln (NC)",
    "Mecklenburg (NC)",
    "New Hanover (NC)",
    "Pender (NC)",
    "Polk (NC)",
    "Rutherford (NC)",
    "Sampson (NC)",
    "Scotland (NC)",
    "Stokes (NC)",
    "Surry (NC)",
    "Transylvania (NC)",
    "Union (NC)",
    "Wake (NC)",
    "Guilford (NC)",
    "Forsyth (NC)",
    "Cumberland (NC)",
    # Wave-3 NC metros
    "Buncombe (NC)",
    "Johnston (NC)",
    "Onslow (NC)",
    # Wave-4 NC: DCN cluster + Pitt
    "Halifax (NC)",
    "Lee (NC)",
    "Moore (NC)",
    "Pitt (NC)",
    "Richmond (NC)",
    # Wave-5 NC: Craven ArcGIS + Randolph
    "Craven (NC)",
    "Randolph (NC)",
    # Wave-6 NC mid-market
    "Caldwell (NC)",
    "Carteret (NC)",
    "Catawba (NC)",
    # Wave-7 NC: OCV + Orange
    "Chatham (NC)",
    "Orange (NC)",
    "Robeson (NC)",
    "Rowan (NC)",
    "Stanly (NC)",
    "Wayne (NC)",
    "Wilkes (NC)",
    "Nash (NC)",
    "Vance (NC)",
    "Rockingham (NC)",
    "Granville (NC)",
    "Person (NC)",
    "Warren (NC)",
    "Caswell (NC)",
    "Chowan (NC)",
    "Perquimans (NC)",
    # ── Tennessee (wave-1 + TnCIS statewide + wave-2 + wave-3 + wave-4) ──
    "Blount (TN)",
    "Bradley (TN)",
    "Davidson (TN)",
    "Hamilton (TN)",
    "Knox (TN)",
    "Montgomery (TN)",
    "Rutherford (TN)",
    "Sevier (TN)",
    "Shelby (TN)",
    "Sumner (TN)",
    "TnCIS (TN)",
    "Washington (TN)",
    "Williamson (TN)",
    "Wilson (TN)",
    "Maury (TN)",
    "Robertson (TN)",
    "Hamblen (TN)",
    "Bedford (TN)",
    "Coffee (TN)",
    "Lincoln (TN)",
    "Giles (TN)",
    "Putnam (TN)",
    # ── Texas (wave-1 + wave-2 + wave-3 + wave-4 + wave-5) ──
    "Bell (TX)",
    "Bexar (TX)",
    "Brazoria (TX)",
    "Brazos (TX)",
    "Cameron (TX)",
    "Collin (TX)",
    "Dallas (TX)",
    "Denton (TX)",
    "El Paso (TX)",
    "Fort Bend (TX)",
    "Galveston (TX)",
    "Harris (TX)",
    "Hays (TX)",
    "Hidalgo (TX)",
    "Jefferson (TX)",
    "Lubbock (TX)",
    "McLennan (TX)",
    "Montgomery (TX)",
    "Nueces (TX)",
    "Tarrant (TX)",
    "Travis (TX)",
    "Webb (TX)",
    "Williamson (TX)",
    "Ellis (TX)",
    "Johnson (TX)",
    "Ector (TX)",
    "Midland (TX)",
    "Potter (TX)",
    "Bastrop (TX)",
    "Guadalupe (TX)",
    "Comal (TX)",
    "Victoria (TX)",
    "Walker (TX)",
    "Randall (TX)",
    # ── Louisiana (wave-1 + wave-2) ──
    "Caddo (LA)",
    "Calcasieu (LA)",
    "East Baton Rouge (LA)",
    "Jefferson (LA)",
    "Lafayette (LA)",
    "Orleans (LA)",
    "Ouachita (LA)",
    "St. Tammany (LA)",
    "St. Mary (LA)",
    "Ascension (LA)",
    "Bossier (LA)",
    "Livingston (LA)",
    "Tangipahoa (LA)",
    # ── Alabama (wave-1 + wave-2) ──
    "Baldwin (AL)",
    "Jefferson (AL)",
    "Madison (AL)",
    "Mobile (AL)",
    "Montgomery (AL)",
    "Shelby (AL)",
    "Tuscaloosa (AL)",
    "Houston (AL)",
    "Morgan (AL)",
    "Etowah (AL)",
    "Cullman (AL)",
    "DeKalb (AL)",
    "Jackson (AL)",
    "Lee (AL)",
    "Marshall (AL)",
    "St. Clair (AL)",
    # ── Connecticut (wave-1 + wave-2 + wave-3) ──
    "Bridgeport (CT)",
    "CT DOC (CT)",
    "Hartford (CT)",
    "New Haven (CT)",
    "Stamford (CT)",
    "Statewide (CT)",
    # ── Mississippi (wave-1 + wave-2) ──
    "DeSoto (MS)",
    "Harrison (MS)",
    "Hinds (MS)",
    "Jackson (MS)",
    "Rankin (MS)",
    "Lauderdale (MS)",
    "Forrest (MS)",
    "Jones (MS)",
    "Madison (MS)",
    # ── Ohio guarded source-contract pilot ──
    "Clermont (OH)",
    "Clinton (OH)",
    "Huron (OH)",
])

# Registered scraper scopes that are a second source for a county, not a county
# themselves (REGISTERED_COUNTIES still lists them so Health shows them). County
# counts (67 FL, 361 county-level scopes) exclude them.
# Manatee Clerk (FL): court filings, owner exception (Brendan 2026-10-10).
NON_COUNTY_SOURCE_SCOPES = frozenset({"Manatee Clerk (FL)"})


# ── Source-contract state for dashboard truthfulness ─────────────────────────
# This is intentionally separate from Mongo run health. A run may be fresh while
# its source contract is unverified; conversely a fail-closed guard may be
# healthy infrastructure but must never be represented as data-producing.
# Any registered county omitted here remains ``unverified`` rather than being
# inferred as active. Keep this registry scoped to source decisions that have
# been locally validated and deployed; update it with the county registry docs.
SCRAPER_SOURCE_STATES: dict[str, str] = {
    # Listing-only parsers with verified public contracts and bounded source smoke.
    "Putnam (TN)": "verified_public",
    "Randall (TX)": "verified_public",
    "Bossier (LA)": "verified_public",
    "Tangipahoa (LA)": "verified_public",
    "St. Mary (LA)": "verified_public",
    "Lee (AL)": "verified_public",
    "Marshall (AL)": "verified_public",
    "Etowah (AL)": "verified_public",
    "St. Clair (AL)": "verified_public",
    "Rankin (MS)": "verified_public",
    "Charleston (SC)": "verified_public",  # 2026-09-23 ListView+Inmate#+recaptcha write smoke
    "Dorchester (SC)": "verified_public",  # 2026-09-24 SSW Citizen Connect write smoke (source BookingID)
    "Chesterfield (SC)": "verified_public",  # 2026-09-24 SSW Citizen Connect write smoke (source BookingID)
    "Aiken (SC)": "verified_public",  # 2026-09-24 DTNSearch Inmate ID# / qSO_NO write smoke
    "Darlington (SC)": "verified_public",  # 2026-09-24 DCN HTTP bid write smoke; 2026-09-25 all pages (233) via DevExpress pager callback
    "Florence (SC)": "verified_public",  # 2026-09-23 live_write 624 Mongo; 2026-10-07 Name ID + detail charges/bond
    "Newberry (SC)": "verified_public",  # 2026-09-23 live_write 19 Mongo; 2026-10-07 PDF source IDs + charges
    # 2026-09-25 NC/TX gap queue Mac write smokes (docs/recon/GAP_QUEUE_NC_TX_SC_2026-09-25.md)
    "Gaston (NC)": "verified_public",  # New World detail Booking # YYYY-NNNNNNNN; 45 new, status ok
    "Pitt (NC)": "verified_public",  # Detainee Search GridView Booking Number (6 digits); 477 (164 new / 313 updated), ok
    "Orange (NC)": "verified_public",  # OCSO daily confinement PDF Bk # (5 digits); 101 new, ok
    "Denton (TX)": "verified_public",  # Denton PD Athena JailView bookno (8 digits; city jail only); 8 new, ok
    "Bay (FL)": "verified_public",  # 2026-09-25 baysomobile.org/is write smoke 940 new (source Booking # YYYY-NNNNNN)
    "Suwannee (FL)": "verified_public",  # 2026-09-25 SmartWEB JAIL View write smoke 44 new (source Booking No SCSO<YY>JBN<NNNNNN>)
    # Owner decision (Brendan 2026-09-25): Lake handled like Broward — SolveCaptcha
    # Turnstile token for LCSO /inmate-search/api/inmates recent_data.
    # 2026-09-25 Mac write smoke 17 new / status ok (source Booking # = pin, 8 digits).
    "Lake (FL)": "verified_public",
    # 2026-09-29 Tennessee broad-listing write smokes (docs/recon/TENNESSEE_SCRAPERS_PROMOTION_2026-09-29.md)
    "Davidson (TN)": "verified_public",  # DCSO RecentBookings + Details (JMS Number)
    "Knox (TN)": "verified_public",  # Knox Sheriff 24h arrests + inmate pop (IDN#)
    "Sumner (TN)": "verified_public",  # MyOCV inmatesV3 real-time feed (Inmate ID)
    "Shelby (TN)": "verified_public",  # IML portal 201 Poplar (Booking # 8 digits)
    "Hamilton (TN)": "verified_public",  # HCSO Corrections booking API + Inmates-app roster (R_ID / SPN)
    "Sevier (TN)": "verified_public",  # SCSO Next.js / MyOCV public roster (Inmate ID)
    "Washington (TN)": "verified_public",  # WCSO 30-day rolling booking sheet PDF (numeric Booking #)
    "Hamblen (TN)": "verified_public",  # HCSO public ISOMS current inmate portal (deterministic surrogate)
    # 2026-09-23 BSO Arrest Search write smoke (source JMS_NUMBER; e591b45 lifted
    # the guard and set SOURCE_CONTRACT_VALIDATED=True but the Health label was
    # never added). Registry now matches the code + matrix.
    "Broward (FL)": "verified_public",
    # Deployed guards: no source fetches and no record emission pending revalidation.
    "Calcasieu (LA)": "fail_closed",
    "East Baton Rouge (LA)": "fail_closed",
    "Jefferson (LA)": "fail_closed",
    "Ascension (LA)": "fail_closed",
    "Caddo (LA)": "fail_closed",
    "Lafayette (LA)": "fail_closed",
    "Livingston (LA)": "fail_closed",
    "Ouachita (LA)": "fail_closed",
    "Forsyth (NC)": "fail_closed",
    "Madison (AL)": "fail_closed",
    "Mobile (AL)": "fail_closed",
    "Statewide (CT)": "fail_closed",
    "Bridgeport (CT)": "fail_closed",
    "Hartford (CT)": "fail_closed",
    "New Haven (CT)": "fail_closed",
    "Stamford (CT)": "fail_closed",
    "Anderson (SC)": "fail_closed",
    "Bamberg (SC)": "fail_closed",
    "Beaufort (SC)": "fail_closed",
    "Berkeley (SC)": "fail_closed",
    "Cherokee (SC)": "fail_closed",
    "Chester (SC)": "fail_closed",
    "Colleton (SC)": "fail_closed",
    "Greenville (SC)": "fail_closed",
    "Greenwood (SC)": "fail_closed",
    "Horry (SC)": "fail_closed",
    "Jasper (SC)": "fail_closed",
    "Kershaw (SC)": "fail_closed",
    "Laurens (SC)": "fail_closed",
    "Oconee (SC)": "fail_closed",
    "Pickens (SC)": "fail_closed",
    "Lee (SC)": "fail_closed",
    "Lexington (SC)": "fail_closed",
    "Marion (SC)": "fail_closed",
    "Saluda (SC)": "fail_closed",
    "Union (SC)": "fail_closed",
    "Sumter (SC)": "fail_closed",
    "Richland (SC)": "fail_closed",
    "Caldwell (NC)": "fail_closed",
    "Chatham (NC)": "fail_closed",
    "Cumberland (NC)": "fail_closed",
    "Guilford (NC)": "fail_closed",
    "Halifax (NC)": "fail_closed",
    "Randolph (NC)": "fail_closed",
    "Union (NC)": "fail_closed",
    "Wake (NC)": "fail_closed",
    "Montgomery (TN)": "fail_closed",
    "Rutherford (TN)": "fail_closed",
    "Williamson (TN)": "fail_closed",
    "Wilson (TN)": "fail_closed",
    "Orleans (LA)": "fail_closed",
    "St. Tammany (LA)": "fail_closed",
    "Blount (TN)": "fail_closed",
    "Bradley (TN)": "fail_closed",
    "Maury (TN)": "fail_closed",
    "Robertson (TN)": "fail_closed",
    "Bedford (TN)": "fail_closed",
    "Coffee (TN)": "fail_closed",
    "Lincoln (TN)": "fail_closed",
    "Giles (TN)": "fail_closed",
    "Baldwin (AL)": "fail_closed",
    "Cullman (AL)": "fail_closed",
    "DeKalb (AL)": "fail_closed",
    "Houston (AL)": "fail_closed",
    "Jackson (AL)": "fail_closed",
    "Jefferson (AL)": "fail_closed",
    "Morgan (AL)": "fail_closed",
    "Shelby (AL)": "fail_closed",
    "Tuscaloosa (AL)": "fail_closed",
    "DeSoto (MS)": "fail_closed",
    "Forrest (MS)": "fail_closed",
    "Harrison (MS)": "fail_closed",
    "Hinds (MS)": "fail_closed",
    "Jackson (MS)": "fail_closed",
    "Jones (MS)": "fail_closed",
    "Lauderdale (MS)": "fail_closed",
    "Madison (MS)": "fail_closed",
    "Sarasota (FL)": "fail_closed",
    # Miami-Dade (FL) is deliberately absent, so Health reads "unverified".
    # Owner exception (Brendan 2026-10-09 9:32 AM ET): the ArcGIS jail layer has
    # no booking/jail/case number and its ObjectId/GlobalID are reissued on
    # republish (840/841 changed, 2026-10-09), so rows are keyed on an approved
    # internal natural key (md_dedupe_v2 = sha256 of defendant + DOB + BookDate;
    # core/booking_identity.py). Booking_Number stays blank. Not verified_public
    # until a Leads Ops write smoke after the backed-up cleanup.
    # 2026-10-09: Revize rosters answer a Cloudflare challenge from every tested
    # exit (box, T-Mobile AS21928, Comcast AS7922); no other official source
    # publishes a booking roster with a source booking number. Relay skips them.
    "Charlotte (FL)": "fail_closed",
    "Manatee (FL)": "fail_closed",
    # Manatee Clerk (FL) is deliberately absent, so Health reads "unverified".
    # Owner exception (Brendan 2026-10-10): the Clerk's court-records site
    # (records.manateeclerk.com, plain HTTPS) is read as court filings, keyed on
    # an internal key (mc_case_v1 = sha256 of the normalised case number;
    # core/booking_identity.py). Booking_Number stays blank; case number and OBTS
    # have their own fields. Separate from the fail_closed Manatee (FL) jail
    # scraper. Not verified_public until a Leads Ops write smoke.
    # Runtime-gated FL scopes aligned to Health Source Guards (SCRAPER_SOURCE_STATES).
    # Broward: cleared 2026-09-23 after Turnstile+prefix write smoke (action=arrest_search).
    # Baker/Calhoun/Gulf/Holmes/Levy/Wakulla/Washington: FL JailTracker wrappers
    # gated by jailtracker_base.SOURCE_CONTRACT_VALIDATED=False.
    "Baker (FL)": "fail_closed",
    "Calhoun (FL)": "fail_closed",
    "Gulf (FL)": "fail_closed",
    "Holmes (FL)": "fail_closed",
    "Levy (FL)": "fail_closed",
    "Wakulla (FL)": "fail_closed",
    "Washington (FL)": "fail_closed",
    # Code-level guards (SOURCE_CONTRACT_VALIDATED=False) that Health was still
    # showing as "unverified". These modules already refuse every source fetch;
    # the label only makes Health and the matrix truthful. Enforced by
    # tests/test_source_state_drift.py.
    "Montgomery (AL)": "fail_closed",
    "Columbia (GA)": "fail_closed",
    "Coweta (GA)": "fail_closed",
    "Dawson (GA)": "fail_closed",
    "Dougherty (GA)": "fail_closed",
    "Fayette (GA)": "fail_closed",
    "Forsyth (GA)": "fail_closed",
    "Gordon (GA)": "fail_closed",
    "Hall (GA)": "fail_closed",
    "Pickens (GA)": "fail_closed",
    "Putnam (GA)": "fail_closed",
    "Spalding (GA)": "fail_closed",
    "Sumter (GA)": "fail_closed",
    "Taylor (GA)": "fail_closed",
    "Walker (GA)": "fail_closed",
    "Walton (GA)": "fail_closed",
    "Whitfield (GA)": "fail_closed",
    "Alamance (NC)": "fail_closed",
    "Cabarrus (NC)": "fail_closed",
    "Cleveland (NC)": "fail_closed",
    "Iredell (NC)": "fail_closed",
    "New Hanover (NC)": "fail_closed",
    "Abbeville (SC)": "fail_closed",
    "Allendale (SC)": "fail_closed",
    "Barnwell (SC)": "fail_closed",
    "Calhoun (SC)": "fail_closed",
    "Clarendon (SC)": "fail_closed",
    "Dillon (SC)": "fail_closed",
    "Edgefield (SC)": "fail_closed",
    "Fairfield (SC)": "fail_closed",
    "Georgetown (SC)": "fail_closed",
    "McCormick (SC)": "fail_closed",
    "Orangeburg (SC)": "fail_closed",
    "Spartanburg (SC)": "fail_closed",
    "Williamsburg (SC)": "fail_closed",
    # SC holds (docs/recon/SC_WRITE_SMOKE_2026-09-24.md): 403/Cloudflare to
    # ordinary public access — fail closed in code; never reopened via proxy/Obscura.
    "Hampton (SC)": "fail_closed",
    "Marlboro (SC)": "fail_closed",
    # TnCIS statewide (non-county scope): Cloudflare-protected, no proven public
    # contract. Owner decision 2026-09-25: Obscura/proxy/stealth fallback OFF;
    # fail closed in code (tennessee_tncis_v2_ape.SOURCE_CONTRACT_VALIDATED=False).
    "TnCIS (TN)": "fail_closed",
    # FL gap queue 2026-09-25 (docs/recon/FL_GAP_QUEUE_2026-09-25.md): fail
    # closed in code (SOURCE_CONTRACT_VALIDATED=False). Leon: Akamai 403 to
    # datacenter egress + no listing booking number. Gadsden: official page only
    # iframes an unreachable bare-IP SmartWEB host. (Lake reopened 2026-09-25 —
    # see verified_public above.)
    "Leon (FL)": "fail_closed",
    "Gadsden (FL)": "fail_closed",
    # FL idle eight 2026-10-07 (docs/recon/FL_IDLE_EIGHT_2026-10-07.md):
    # Clay — public detention listing has Name/Booking Date only (no source booking ID).
    # Columbia — legacy SmartWEB IP 503; no replacement public roster URL.
    # Okeechobee — Wix inmate-search shell with no roster feed.
    "Clay (FL)": "fail_closed",
    "Columbia (FL)": "fail_closed",
    "Okeechobee (FL)": "fail_closed",
    # 2026-10-07 SmartWEB legacy-paging check: no reachable public roster.
    # St. Johns jail.aspx is 403 (Cloudflare/nginx). Hardee links only the
    # OCV mobile app (inmates.json 403). Do not invent a roster.
    "Hardee (FL)": "fail_closed",
    "St. Johns (FL)": "fail_closed",
    # 2026-10-07 (docs/recon/FL_ALACHUA_FAIL_CLOSED_2026-10-07.md): Alachua
    # View All grid has no source booking number (person-level MNI only); the
    # old parser keyed rows on FirstName. Person IDs are not booking keys.
    "Alachua (FL)": "fail_closed",
    # 2026-10-08 (docs/recon/FL_67_STATUS_2026-10-08.md): Nassau is an owner
    # hold. dssinmate.nassauso.com sends only its leaf cert (GoDaddy G2
    # intermediate missing); the old verify=False parser keyed every row on
    # "History". Closed until the chain is fixed or the intermediate is approved.
    "Nassau (FL)": "fail_closed",
    # 2026-10-08 (docs/recon/FL_HENDRY_FAIL_CLOSED_2026-10-08.md):
    # Hendry's MyOCV inmates.json has only inmateID = HCSO<YY>MNI<NNNNNN>, a
    # person (Master Name Index) id, not a booking number. CoS approved.
    "Hendry (FL)": "fail_closed",
    # 2026-10-14 (docs/recon/FL_RULE_CONFLICT_FAIL_CLOSED_2026-10-14.md):
    # Hillsborough needs login + reCAPTCHA solving + proxy; Marion needs a
    # residential proxy + TLS impersonation. Both break the no-CAPTCHA (except
    # Broward/Lake) / no-proxy / no-impersonation rules. Proposed for CoS.
    "Hillsborough (FL)": "fail_closed",
    "Marion (FL)": "fail_closed",
    # 2026-10-15 (docs/recon/FL_MONROE_FAIL_CLOSED_2026-10-15.md, CoS): Keys SO
    # arrest log has no booking number; rows key on a person-level MNI or a
    # synthesized MONROE-{OffenseNo|CADno}. Closed until the offense-number key
    # is proven per booking. Highlands stays unverified.
    "Monroe (FL)": "fail_closed",
    # 2026-10-15 (docs/recon/FL_DESOTO_FAIL_CLOSED_2026-10-15.md, CoS option 1
    # on #222): DCN roster has no booking number; the only key is the site's
    # internal bid. Closed until a source booking number is proven.
    "DeSoto (FL)": "fail_closed",
    # 2026-10-21 (docs/recon/FL_DUVAL_HONEST.md): Duval's inmatesearch host
    # omits its intermediate cert (honest GET = tls_cert_invalid) and the SPA
    # sits behind an ATIMS robot gate. DrissionPage retired; no verify=False,
    # no gate click. Closed until a verified read is proven (CoS decision).
    "Duval (FL)": "fail_closed",
    # Pinellas (FL) is deliberately absent, so Health reads "unverified".
    # Owner exception (Brendan 2026-10-08 1:38 PM ET, CoS agreed): Who's In Jail
    # (Blazor Server, no plain-HTTP listing) runs relay-only through the Leads
    # Ops home residential relay with a non-stealth stock Playwright Chromium and
    # an honest User-Agent (config/relay_only.py,
    # docs/recon/FL_PINELLAS_RELAY_ONLY_2026-10-08.md). Not verified_public until
    # a Leads Ops write smoke goes through the relay.
    # Ohio pilot scopes are registered for truthful health visibility only.
    # They remain blocked before source fetch until county-specific approval.
    "Clermont (OH)": "fail_closed",
    "Clinton (OH)": "fail_closed",
    "Huron (OH)": "fail_closed",
}


def scraper_source_state(label: str) -> str:
    """Return the explicit source-contract state for a registered county label.

    The default is deliberately ``unverified``; a successful run must never
    upgrade a source contract without a documented validation decision.
    """
    return SCRAPER_SOURCE_STATES.get(label, "unverified")


# States we actively scrape / surface in the dashboard
ACTIVE_STATE_CODES = ("FL", "GA", "SC", "NC", "TN", "TX", "LA", "AL", "CT", "MS", "OH")

# SWFL core — never drop from schedule; UI must always show them as registered.
# Lee is primary production; Sarasota is required coverage for the bond desk.
KEY_FL_COUNTIES = (
    "Lee",
    "Sarasota",
    "Collier",
    "Charlotte",
    "Manatee",
    "DeSoto",
    "Hendry",
)

KEY_FL_COUNTY_LABELS = tuple(f"{c} (FL)" for c in KEY_FL_COUNTIES)


def parse_registered_county(label: str) -> tuple[str, str | None]:
    """Split ``Lee (FL)`` → ``("Lee", "FL")``; bare names keep state None."""
    raw = (label or "").strip()
    m = re_mod.match(r"^(.+?)\s*\(([A-Za-z]{2})\)$", raw)
    if m:
        return m.group(1).strip(), m.group(2).upper()
    return raw, None


def county_label(name: str, state: str | None = None) -> str:
    """Normalize to ``County (ST)`` for UI / registry keys."""
    bare, st = parse_registered_county(name or "")
    st = (st or state or "FL").upper()
    if not bare:
        return ""
    return f"{bare} ({st})"


def _county_slug(name: str) -> str:
    """Normalize county name to a stable job/trigger slug.

    Strips periods so ``St. Johns`` → ``st_johns`` (not ``st._johns``).
    """
    return (
        (name or "")
        .lower()
        .replace(".", "")
        .replace(" ", "_")
        .replace("-", "_")
        .strip("_")
    )


def registered_county_to_trigger_key(label: str) -> str:
    """Map REGISTERED_COUNTIES label to scheduler trigger key.

    FL → bare county (``lee``). Other states → ``sc_lee`` / ``nc_mecklenburg``.

    Special case: ``CT DOC (CT)`` → ``ct_doc`` (slug already starts with ``ct_``;
    avoid double-prefix ``ct_ct_doc``).
    """
    name, st = parse_registered_county(label)
    slug = _county_slug(name)
    if not st or st == "FL":
        return slug
    st_l = st.lower()
    # If county slug already starts with the state code, don't double-prefix
    if slug.startswith(f"{st_l}_"):
        return slug
    return f"{st_l}_{slug}"


def _registered_by_bare() -> dict[str, list[str]]:
    """Map lowercased bare county name → list of ``County (ST)`` labels."""
    by_bare: dict[str, list[str]] = {}
    for label in REGISTERED_COUNTIES:
        bare, _st = parse_registered_county(label)
        if not bare:
            continue
        by_bare.setdefault(bare.lower(), []).append(label)
    return by_bare


def merge_county_list_for_ui(db_counties: list | None = None) -> list[str]:
    """Build a de-duplicated ``County (ST)`` list for dashboard dropdowns.

    Mongo historically stores bare county names (``Lee``) while the registry
    uses multi-state labels (``Lee (FL)``). Naively unioning those lists makes
    the UI show both. This helper:

    1. Always includes every registered label
    2. Absorbs bare DB names into matching registered labels (no bare leftover)
    3. Labels unknown DB counties as ``County (FL)`` for legacy FL data
    """
    out: set[str] = set(REGISTERED_COUNTIES)
    by_bare = _registered_by_bare()

    for raw in db_counties or []:
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        bare, st = parse_registered_county(text)
        if not bare:
            continue
        if st:
            out.add(county_label(bare, st))
            continue
        # Bare name from Mongo — if registered under any state, labels already cover it
        if bare.lower() in by_bare:
            continue
        out.add(county_label(bare, "FL"))

    return sorted(out)


def normalize_county_ui_name(name: str, state: str | None = None) -> str:
    """Normalize a free-form county string to the UI label form."""
    bare, st = parse_registered_county(name or "")
    if not bare:
        return ""
    return county_label(bare, st or state or "FL")


def index_scraper_status_docs(docs: list[dict]) -> dict[str, dict]:
    """Index scraper_status docs under bare, labeled, and trigger-key forms.

    Writers historically stored bare county names (``Lee``). Multi-state needs
    ``Lee (FL)`` labels. Lookups try every known key so dashboards stay accurate.
    """
    by_key: dict[str, dict] = {}
    for doc in docs:
        if not doc:
            continue
        county_raw = (doc.get("county") or "").strip()
        if not county_raw:
            continue
        bare, st_from_label = parse_registered_county(county_raw)
        st = (doc.get("state") or st_from_label or "").upper() or None
        keys = {county_raw, bare}
        if st:
            keys.add(county_label(bare, st))
            keys.add(registered_county_to_trigger_key(county_label(bare, st)))
        sid = doc.get("scraper_id") or doc.get("job_id")
        if sid:
            keys.add(str(sid))
        for k in keys:
            if not k:
                continue
            # Prefer more recently updated docs when keys collide
            existing = by_key.get(k)
            if existing is None:
                by_key[k] = doc
                continue
            ex_ts = existing.get("last_run") or existing.get("updated_at")
            new_ts = doc.get("last_run") or doc.get("updated_at")
            if new_ts and (not ex_ts or new_ts >= ex_ts):
                by_key[k] = doc
    return by_key


def _registered_states_for_bare(bare: str) -> list[str]:
    """Which state codes have this bare county name in REGISTERED_COUNTIES."""
    target = (bare or "").strip().lower()
    if not target:
        return []
    out = []
    for label in REGISTERED_COUNTIES:
        name, st = parse_registered_county(label)
        if name.lower() == target and st:
            out.append(st)
    return out


def resolve_scraper_status(
    index: dict[str, dict],
    county_name: str,
    state: str | None = None,
) -> dict:
    """Resolve a scraper_status doc for a county (+ optional state).

    Matching order:
    1. Labeled key ``County (ST)`` / trigger key (preferred, multi-state safe)
    2. Bare key when name is unique across the registry (e.g. Cobb → GA only)
    3. Bare key for FL / unknown state (legacy Florida writers)
    """
    bare, st_from_label = parse_registered_county(county_name)
    st = (state or st_from_label or "").upper() or None
    candidates: list[str] = []
    if st:
        label = county_label(bare, st)
        candidates.append(label)
        candidates.append(registered_county_to_trigger_key(label))

    states_for_name = _registered_states_for_bare(bare)
    unique_name = len(states_for_name) <= 1
    allow_bare = (not st) or st == "FL" or unique_name
    if allow_bare:
        candidates.append(county_name)
        candidates.append(bare)

    seen: set[str] = set()
    for key in candidates:
        if not key or key in seen:
            continue
        seen.add(key)
        doc = index.get(key)
        if not doc:
            continue
        doc_st = (doc.get("state") or "").upper()
        if not doc_st:
            _, parsed = parse_registered_county(doc.get("county") or "")
            doc_st = (parsed or "").upper()
        if st and doc_st and doc_st != st:
            continue
        # Shared names (Lee): never attach unlabeled bare docs to non-FL
        if st and st != "FL" and not doc_st and not unique_name:
            continue
        return doc
    return {}



# ── App Factory Init ──

async def _seed_poa_inventory_async():
    """Async POA inventory seeding — runs once on first boot."""
    try:
        poa_inv = get_collection("poa_inventory")
        count = await poa_inv.count_documents({})
        if count > 0:
            return
        docs = []
        for tier in POA_RECEIPT_DATA:
            for serial in range(tier["start"], tier["end"] + 1):
                docs.append({
                    "poa_number": str(serial),
                    "poa_prefix": tier["prefix"],
                    "poa_full": f"{tier['prefix']} {serial}",
                    "surety_id": tier["surety_id"],
                    "max_bond_value": tier["max_bond"],
                    "status": "available",
                    "expiration": tier["exp"],
                    "book_number": "receipt_2026-04-20",
                    "assigned_to_agent": "Brendan",
                    "received_at": "2026-04-20T00:00:00Z",
                    "bond_case_id": None,
                    "used_at": None,
                })
        if docs:
            await poa_inv.create_index("poa_number", unique=True)
            await poa_inv.create_index([("surety_id", 1), ("status", 1)])
            await poa_inv.create_index([("poa_prefix", 1), ("status", 1)])
            await poa_inv.insert_many(docs, ordered=False)
            osi_count = sum(1 for d in docs if d["surety_id"] == "osi")
            palm_count = len(docs) - osi_count
            print(f"✅ POA inventory seeded: {len(docs)} powers ({osi_count} OSI + {palm_count} Palmetto)")
    except Exception as e:
        print(f"⚠️  POA seed: {e}")


# ── init_app() RETIRED (2026-05-19) ──────────────────────────────────────────
# The Quart app factory pattern has been replaced by FastAPI.
# Startup logic now lives in dashboard/main.py lifespan():
#   - init_bluebubbles() called directly
#   - _seed_poa_inventory_async() awaited at startup
#   - Settings injected via dashboard/deps.py get_settings()
# This stub is kept so any legacy caller (dashboard/__init__.py, run.py)
# does not crash at import time.

def init_app(app=None):
    """No-op stub — Quart factory retired. FastAPI lifespan handles startup."""
    pass
