"""
FirstAppearanceWatcher — ShamrockLeads
======================================

Automatically re-evaluates "No Bond / Disqualified / Cold" arrest records
for up to 3 days after arrest, catching bond amounts set at first appearance.

Background
----------
Florida law requires a first-appearance hearing within 24 hours of arrest
(Fla. R. Crim. P. 3.130). Defendants with holds or detainers may appear
before a judge on days 2 or 3 as well. Until the judge sets bond, the jail
roster shows bond_amount = 0 / bond_type = "NO BOND", causing our scorer to
mark the record as Disqualified or Cold — even though it may become a Hot
lead within hours.

Strategy
--------
1. Every 30 minutes, query MongoDB for records that are:
   - status = "In Custody" (still jailed)
   - bond_amount = 0 OR bond_type contains NO BOND / HOLD
   - created_at within the last WATCH_WINDOW_DAYS (default: 3)
   - NOT already graduated (lead_status not in Hot/Warm with bond > 0)

2. For each candidate, re-fetch its detail page via detail_url using the
   county's registered scraper (if available) or a generic HTTP fetch.

3. Compare the newly-fetched bond_amount to the stored value:
   - If bond was set (new_bond > 0 and old_bond == 0): re-score, upsert,
     fire a 🔔 BOND SET Slack alert.
   - If bond changed (new_bond != old_bond): re-score, upsert silently.
   - If no change: update last_checked timestamp only.

4. Records older than WATCH_WINDOW_DAYS are automatically dropped from
   the watch list (no further re-checks).

Configuration (env vars)
------------------------
WATCH_WINDOW_DAYS       Days to watch a no-bond record (default: 3)
WATCH_INTERVAL_MINUTES  How often the watcher runs (default: 30)
WATCH_MAX_BATCH         Max records to re-check per run (default: 50)
WATCH_COUNTIES          Ops override of the county filter. Unset = write-book
                        union (fa_watch_counties + stored automation_config).
                        ``*`` = all counties.
"""

import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict, Any, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

from pymongo import MongoClient, UpdateOne

from config.settings import settings
from config.write_counties import fa_query_county_values, resolve_fa_watch_counties
from core.models import ArrestRecord
from core.staff_edits import protect_scraped_update, staff_provenance
from scoring.lead_scorer import LeadScorer

from scrapers.scraper_resilience import AntiBotBlocked
logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────
WATCH_WINDOW_DAYS   = int(os.getenv("WATCH_WINDOW_DAYS",   "3"))
WATCH_MAX_BATCH     = int(os.getenv("WATCH_MAX_BATCH",     "50"))

# Bond-type strings that indicate "no bond set yet"
_NO_BOND_TYPES = {"NO BOND", "HOLD", "NONE", "DETAINER", "ICE HOLD", "IMMIGRATION"}

# ── County Court Windows (Eastern Time) ───────────────────────────────────────
# First appearance hearing schedules by county across Florida circuits.
# Format: { county: { day_range: (start_hour, start_min, end_hour, end_min) } }
# "weekday" = Mon-Fri, "weekend" = Sat-Sun
#
# Hearings usually run for 1-2 hours; we extend the watch window to +2.5 hours
# after hearing start to allow the clerk and jail desk time to enter the set bonds.
_ET = ZoneInfo("America/New_York")

_COURT_WINDOWS: Dict[str, Dict[str, Tuple[int, int, int, int]]] = {
    # 20th Circuit (SWFL Core)
    "Lee": {
        "weekday": (10, 0, 13, 0),    # Hearing 10:00 AM ET (check window until 1:00 PM)
        "weekend": (8, 30, 11, 30),   # Sat-Sun 8:30 AM ET
    },
    "Collier": {
        "weekday": (13, 0, 16, 0),    # Hearing 1:00 PM ET
        "weekend": (9, 0, 12, 0),
    },
    "Charlotte": {
        "weekday": (13, 30, 16, 30),  # Hearing 1:30 PM ET
        "weekend": (9, 0, 12, 0),
    },
    "Hendry": {
        "weekday": (9, 0, 12, 30),    # Zoom hearing 9:00 AM ET
        "weekend": (8, 30, 11, 30),
    },
    "DeSoto": {
        "weekday": (9, 0, 12, 30),
        "weekend": (8, 30, 11, 30),
    },
    "Glades": {
        "weekday": (9, 0, 12, 30),
        "weekend": (8, 30, 11, 30),
    },

    # 13th & 6th Circuits (Tampa Bay / Pinellas)
    "Hillsborough": {
        "weekday": (13, 30, 17, 0),   # Hearing 1:30 PM ET
        "weekend": (9, 0, 12, 30),
    },
    "Pinellas": {
        "weekday": (8, 30, 16, 30),   # Sessions 8:30 AM & 1:30 PM ET
        "weekend": (9, 0, 12, 30),
    },
    "Pasco": {
        "weekday": (8, 30, 16, 0),
        "weekend": (8, 30, 11, 30),
    },

    # 9th & 18th Circuits (Orlando / Central FL / Space Coast)
    "Orange": {
        "weekday": (8, 30, 16, 30),   # 9th Circuit: 8:30 AM & 1:00 PM ET
        "weekend": (9, 0, 12, 30),
    },
    "Osceola": {
        "weekday": (8, 30, 16, 0),
        "weekend": (8, 30, 11, 30),
    },
    "Seminole": {
        "weekday": (8, 30, 16, 0),
        "weekend": (8, 30, 11, 30),
    },
    "Brevard": {
        "weekday": (9, 0, 16, 30),    # 9:00 AM & 1:15 PM ET
        "weekend": (8, 30, 11, 30),
    },

    # 17th, 11th & 15th Circuits (South Florida Metro)
    "Broward": {
        "weekday": (8, 30, 17, 0),    # 8:30 AM & 1:30 PM ET
        "weekend": (8, 30, 12, 30),
    },
    "Miami-Dade": {
        "weekday": (9, 0, 17, 0),     # 9:00 AM & 1:30 PM ET
        "weekend": (9, 0, 12, 30),
    },
    "Palm Beach": {
        "weekday": (8, 30, 16, 30),   # 8:30 AM & 1:00 PM ET
        "weekend": (8, 30, 11, 30),
    },

    # 4th, 7th & 10th Circuits (Jacksonville, Daytona, Polk)
    "Duval": {
        "weekday": (9, 0, 16, 0),     # 9:00 AM & 1:00 PM ET
        "weekend": (9, 0, 12, 0),
    },
    "Polk": {
        "weekday": (8, 30, 16, 0),
        "weekend": (8, 30, 11, 30),
    },
    "Volusia": {
        "weekday": (8, 30, 16, 30),
        "weekend": (8, 30, 11, 30),
    },
    "Sarasota": {
        "weekday": (13, 0, 16, 0),
        "weekend": (9, 0, 12, 0),
    },
    "Manatee": {
        "weekday": (8, 30, 16, 0),
        "weekend": (8, 30, 11, 30),
    },

    # 16th Circuit (Florida Keys)
    "Monroe": {
        "weekday": (9, 0, 13, 0),     # 9:00 AM ET hearing
        "weekend": (9, 0, 12, 0),
    },

    # 19th Circuit (Treasure Coast / Lake Okeechobee)
    "Martin": {
        "weekday": (8, 30, 13, 30),   # 8:30 AM ET hearing
        "weekend": (8, 30, 12, 0),
    },
    "St. Lucie": {
        "weekday": (8, 30, 13, 30),   # 8:30 AM ET hearing
        "weekend": (8, 30, 12, 0),
    },
    "Indian River": {
        "weekday": (8, 30, 13, 30),   # 8:30 AM ET hearing
        "weekend": (8, 30, 12, 0),
    },
    "Okeechobee": {
        "weekday": (8, 30, 13, 30),
        "weekend": (8, 30, 12, 0),
    },

    # 10th Circuit (Heartland)
    "Highlands": {
        "weekday": (8, 30, 13, 0),
        "weekend": (8, 30, 11, 30),
    },
    "Hardee": {
        "weekday": (8, 30, 13, 0),
        "weekend": (8, 30, 11, 30),
    },
}


def _is_in_court_window(county: str) -> bool:
    """
    Check if the current time (Eastern) falls within the county's
    first-appearance court window. Returns True if:
      - County has no configured window (always eligible), OR
      - Current ET time is within the configured window.
    """
    from config.write_counties import parse_county_state
    bare, _st = parse_county_state(county or "", None)
    windows = _COURT_WINDOWS.get(bare) or _COURT_WINDOWS.get(county)
    if not windows:
        return True  # No restriction — always eligible

    now_et = datetime.now(_ET)
    is_weekend = now_et.weekday() >= 5  # 5=Sat, 6=Sun
    key = "weekend" if is_weekend else "weekday"
    window = windows.get(key)
    if not window:
        return True

    start_h, start_m, end_h, end_m = window
    current_minutes = now_et.hour * 60 + now_et.minute
    start_minutes = start_h * 60 + start_m
    end_minutes = end_h * 60 + end_m

    return start_minutes <= current_minutes <= end_minutes



def _is_no_bond(record_doc: Dict[str, Any]) -> bool:
    """Return True if this record is a no-bond / pending-first-appearance case."""
    bond_amount = float(record_doc.get("bond_amount", 0) or 0)
    bond_type   = str(record_doc.get("bond_type", "") or "").upper()
    lead_status = str(record_doc.get("lead_status", "") or "")

    if bond_amount > 0:
        return False  # Bond already set — not a candidate

    if any(nb in bond_type for nb in _NO_BOND_TYPES):
        return True

    # Also watch Disqualified / Cold records with zero bond even if bond_type is blank
    if lead_status in ("Disqualified", "Cold", "") and bond_amount == 0:
        return True

    return False


def _checked_update(doc: Dict[str, Any], now: datetime, mode: str) -> Dict[str, Any]:
    """Failure / no-change timestamp write.

    Goes through ``protect_scraped_update`` so a legacy
    ``MANUAL_CHARGE_BONDS`` marker is copied onto ``staff_edits`` before
    ``last_checked_mode`` moves on.
    """
    fields = {
        "last_checked": now.isoformat(),
        "last_checked_mode": mode,
        "updated_at": now,
    }
    fields, _ = protect_scraped_update(fields, doc, now=now)
    return fields


def _parse_date(date_str: str) -> Optional[datetime]:
    """Try to parse a date string in common formats. Returns UTC datetime or None."""
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(date_str.strip()[:10], fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


class FirstAppearanceWatcher:
    """
    Polls MongoDB for no-bond in-custody records and re-checks them
    against the live jail roster until bond is set or the watch window expires.
    """

    def __init__(
        self,
        writers: list = None,
        scraper_registry: Dict[str, Any] = None,
    ):
        """
        Args:
            writers:          List of writer instances (MongoWriter, etc.)
            scraper_registry: Dict mapping county name → BaseScraper instance.
                              Used to call the county-specific detail fetcher.
        """
        self._writers      = writers or []
        self._scrapers     = scraper_registry or {}
        self._scorer       = LeadScorer()
        self._slack        = None
        self._mongo_client = None
        self._db           = None
        self._arrests      = None
        self._connect()

    # ── MongoDB ───────────────────────────────────────────────────────────────

    def _connect(self):
        if not settings.mongo_configured():
            logger.warning("FirstAppearanceWatcher: MongoDB not configured — watcher disabled")
            return
        try:
            self._mongo_client = MongoClient(settings.MONGODB_URI)
            self._db           = self._mongo_client[settings.MONGODB_DB_NAME]
            self._arrests      = self._db["arrests"]
            logger.info("✅ FirstAppearanceWatcher connected to MongoDB")
        except Exception as e:
            logger.error(f"FirstAppearanceWatcher: MongoDB connection failed: {e}")

    def _get_slack(self):
        """Lazy-load SlackNotifier to avoid circular imports."""
        if self._slack is None:
            try:
                from writers.slack_notifier import SlackNotifier
                self._slack = SlackNotifier()
            except Exception:
                pass
        return self._slack

    # ── Candidate Query ───────────────────────────────────────────────────────

    def _query_candidates(self) -> List[Dict[str, Any]]:
        """
        Query MongoDB for in-custody, no-bond records created within
        the watch window.
        """
        if self._arrests is None:
            return []

        cutoff = datetime.now(timezone.utc) - timedelta(days=WATCH_WINDOW_DAYS)

        query: Dict[str, Any] = {
            # Must still be in custody
            "status": {"$regex": "in.custody|incustody", "$options": "i"},
            # Bond must be zero (or missing)
            "$or": [
                {"bond_amount": {"$lte": 0}},
                {"bond_amount": None},
                {"bond_amount_raw": {"$regex": "no.bond|hold|none", "$options": "i"}},
            ],
            # Must have a detail URL to re-fetch
            "detail_url": {"$exists": True, "$ne": ""},
            # A published per-charge bond is not a missing booking total.
            # The generic parser would keep the first charge of at least $100
            # and store it as the booking total.
            "extra.bond_published": {"$ne": True},
        }

        target_counties = resolve_fa_watch_counties(
            stored_targets=self._stored_fa_target_counties(),
        )
        if target_counties is not None:
            # fail_closed counties are never selected (config.source_guard);
            # _refetch_record re-checks every record before any request.
            from config.source_guard import fail_closed_reason

            open_counties = [
                c for c in target_counties if not fail_closed_reason(c, unknown_closed=False)
            ]
            dropped = len(target_counties) - len(open_counties)
            if dropped:
                logger.info("FirstAppearanceWatcher: %d fail_closed watch county(ies) excluded", dropped)
            query["county"] = {"$in": fa_query_county_values(open_counties)}

        query["created_at"] = {"$gte": cutoff}


        try:
            docs = list(
                self._arrests.find(query)
                .sort("created_at", -1)
                .limit(WATCH_MAX_BATCH)
            )
            # Secondary filter: skip if lead_status is Hot or Warm (already resolved)
            candidates = [
                d for d in docs
                if d.get("lead_status", "") not in ("Hot", "Warm")
                or float(d.get("bond_amount", 0) or 0) == 0
            ]
            logger.info(
                f"🔍 FirstAppearanceWatcher: {len(candidates)} candidates "
                f"(from {len(docs)} raw matches, window={WATCH_WINDOW_DAYS}d)"
            )
            return candidates
        except Exception as e:
            logger.error(f"FirstAppearanceWatcher: query failed: {e}")
            return []

    def _stored_fa_target_counties(self) -> Optional[List[str]]:
        """Read first_appearance_watcher.target_counties from automation_config, if present."""
        if self._db is None:
            return None
        try:
            doc = self._db["automation_config"].find_one(
                {"type": "automation_master"},
                {"first_appearance_watcher.target_counties": 1},
            )
            if not doc:
                return None
            targets = (doc.get("first_appearance_watcher") or {}).get("target_counties")
            if not isinstance(targets, list):
                return None
            cleaned = [str(c).strip() for c in targets if str(c).strip()]
            return cleaned or None
        except Exception as exc:
            logger.warning(
                "FirstAppearanceWatcher: could not read automation_config counties: %s",
                exc,
            )
            return None

    # ── Detail Re-fetch ───────────────────────────────────────────────────────

    @staticmethod
    def _source_blocked(doc: Dict[str, Any], detail_url: str, scraper: Any = None) -> bool:
        """True (and no request) when the record's county, scraper or detail
        URL host is fail_closed / SOURCE_CONTRACT_VALIDATED=False."""
        from config.source_guard import fail_closed_reason

        reason = fail_closed_reason(
            doc.get("county", ""), doc.get("state"), scraper=scraper, url=detail_url,
        )
        if reason:
            logger.info(
                "FirstAppearanceWatcher: skip refetch %s/%s (%s); no source request",
                doc.get("county", ""), doc.get("booking_number", ""), reason,
            )
            return True
        return False

    def _refetch_record(self, doc: Dict[str, Any]) -> Optional[ArrestRecord]:
        """
        Re-fetch a single record from the live jail roster.

        Strategy:
        1. If the county has a registered scraper with a _fetch_single_booking()
           method, use it (county-specific, most accurate).
        2. Otherwise, use a generic HTTP GET on the detail_url and parse
           the bond amount from the page HTML.

        Returns an updated ArrestRecord or None on failure.
        """
        county     = doc.get("county", "")
        detail_url = doc.get("detail_url", "")
        booking_id = doc.get("booking_number", "")

        if not detail_url:
            return None

        # Published per-charge bonds stay on the charges. Do not refetch them
        # into one booking total.
        if (doc.get("extra") or {}).get("bond_published") is True:
            record = ArrestRecord.from_mongo_doc(doc)
            record.LastCheckedMode = "UPDATE"
            record.LastChecked = datetime.now(timezone.utc).isoformat()
            return record

        # Fail-closed sources are never contacted (config.source_guard).
        if self._source_blocked(doc, detail_url, self._scrapers.get(county)):
            return None

        # PBSO blotter index is not a per-inmate page. Never generic-GET the search form.
        detail_l = str(detail_url).lower()
        pbso_blotter = "pbso.org" in detail_l and "/blotter" in detail_l
        scraper = self._scrapers.get(county) or (
            self._scrapers.get("Palm Beach") if pbso_blotter else None
        )
        if pbso_blotter:
            if scraper and hasattr(scraper, "_fetch_single_booking"):
                try:
                    record = scraper._fetch_single_booking(booking_id, detail_url)
                    if record:
                        record.LastCheckedMode = "UPDATE"
                        record.LastChecked = datetime.now(timezone.utc).isoformat()
                        return record
                except Exception as e:
                    logger.warning(
                        f"FirstAppearanceWatcher: county scraper re-fetch failed "
                        f"({county}/{booking_id}): {e}"
                    )
            logger.debug(
                "FirstAppearanceWatcher: skip PBSO blotter generic refetch (%s/%s)",
                county,
                booking_id,
            )
            return None

        # ── Strategy 1: County scraper with _fetch_single_booking ────────────
        if scraper and hasattr(scraper, "_fetch_single_booking"):
            try:
                record = scraper._fetch_single_booking(booking_id, detail_url)
                if record:
                    record.LastCheckedMode = "UPDATE"
                    record.LastChecked = datetime.now(timezone.utc).isoformat()
                    return record
            except AntiBotBlocked as e:
                # The source refused the county scraper (block / bad TLS). Never
                # fall through to the generic browser-UA refetch to get around it.
                logger.warning(
                    "FirstAppearanceWatcher: source blocked (%s/%s): %s",
                    county, booking_id, str(e)[:120],
                )
                return None
            except Exception as e:
                logger.warning(
                    f"FirstAppearanceWatcher: county scraper re-fetch failed "
                    f"({county}/{booking_id}): {e}"
                )

        # ── Strategy 2: Generic HTTP bond-amount extraction ──────────────────
        return self._generic_refetch(doc, detail_url)

    def _generic_refetch(
        self, doc: Dict[str, Any], detail_url: str
    ) -> Optional[ArrestRecord]:
        """
        Generic fallback: re-fetch detail page or API endpoint to parse updated bond amount.
        """
        county = doc.get("county", "").lower()
        booking_id = doc.get("booking_number", "")

        if self._source_blocked(doc, detail_url, self._scrapers.get(doc.get("county", ""))):
            return None

        try:
            import requests

            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/html, */*;q=0.8",
                "Referer": "https://www.sheriffleefl.org/",
            }

            # ── Lee County API direct charges fetch ──────────────────────────
            # Use origin-pinned GET — www A-record can point at a dead host
            # while the apex IP still serves the public API (see lee_origin).
            # Skip entirely when the shared 429 cooldown is active so we do not
            # dig the /32 rate-limit hole deeper (dashboard freezes on stale Lee).
            if county == "lee" and booking_id:
                try:
                    from scrapers.lee_rate_limit import is_cooled_down, seconds_remaining

                    if is_cooled_down():
                        logger.warning(
                            "FirstAppearanceWatcher: Lee rate-limit cooldown "
                            "(%.0fs left) — skip charges re-fetch for %s",
                            seconds_remaining(),
                            booking_id,
                        )
                        return None
                except Exception:
                    pass
                try:
                    from scrapers.lee_origin import lee_api_get

                    resp = lee_api_get(
                        f"/public-api/bookings/{booking_id}/charges",
                        headers=headers,
                        timeout=15,
                        max_retries=1,
                    )
                except Exception as lee_exc:
                    logger.debug(
                        "FirstAppearanceWatcher: Lee origin pin failed, "
                        "falling back to plain requests: %s",
                        lee_exc,
                    )
                    c_url = (
                        f"https://www.sheriffleefl.org/public-api/bookings/"
                        f"{booking_id}/charges"
                    )
                    resp = requests.get(c_url, headers=headers, timeout=15)
                if resp is not None and resp.status_code == 200:
                    try:
                        charges_json = resp.json()
                        if isinstance(charges_json, list) and charges_json:
                            total_bond = 0.0
                            charge_details = []
                            for c in charges_json:
                                desc = c.get("offenseDescription", "").strip()
                                amt = 0.0
                                if c.get("bondAmount"):
                                    try:
                                        amt = float(str(c["bondAmount"]).replace(",", ""))
                                        total_bond += amt
                                    except (ValueError, TypeError):
                                        pass
                                bt = str(c.get("bondTypeName", "")).strip().upper() or "SURETY"
                                cn = str(c.get("caseNumber", "")).strip()
                                if desc:
                                    charge_details.append({
                                        "charge": desc,
                                        "bond_amount": amt,
                                        "bond_type": bt,
                                        "case_number": cn,
                                    })
                            record = ArrestRecord.from_mongo_doc(doc)
                            if total_bond > 0:
                                record.Bond_Amount = f"{total_bond:.2f}"
                                if not record.Bond_Type or record.Bond_Type.upper() in ("NO BOND", "NONE", "0"):
                                    record.Bond_Type = "Surety"
                            if charge_details:
                                record.extra_data["charge_details"] = charge_details
                            record.LastCheckedMode = "UPDATE"
                            record.LastChecked = datetime.now(timezone.utc).isoformat()
                            return record
                    except ValueError:
                        pass

            # ── Standard HTML Page Fetch ───────────────────────────────────────
            resp = requests.get(detail_url, timeout=15, headers=headers)
            if resp.status_code != 200:
                logger.debug(f"FirstAppearanceWatcher: HTTP {resp.status_code} for {detail_url}")
                return None

            html = resp.text
            bond_val = _extract_bond_from_html(html)

            record = ArrestRecord.from_mongo_doc(doc)
            record.Bond_Amount     = str(bond_val) if bond_val > 0 else record.Bond_Amount
            record.LastCheckedMode = "UPDATE"
            record.LastChecked     = datetime.now(timezone.utc).isoformat()
            return record

        except Exception as e:
            logger.warning(
                f"FirstAppearanceWatcher: generic re-fetch failed "
                f"({doc.get('county')}/{doc.get('booking_number')}): {e}"
            )
            return None

    # ── Core Run Loop ─────────────────────────────────────────────────────────

    def run(self) -> Dict[str, Any]:
        """
        Execute one watcher cycle:
        1. Query candidates
        2. Re-fetch each
        3. Detect bond upgrades
        4. Upsert changed records
        5. Alert on bond-set events

        Returns a summary dict for logging.
        """
        if self._arrests is None:
            return {"status": "skipped", "reason": "no_mongo"}

        now     = datetime.now(timezone.utc)
        stats   = {
            "candidates":    0,
            "rechecked":     0,
            "bond_set":      0,
            "bond_changed":  0,
            "no_change":     0,
            "errors":        0,
            "run_at":        now.isoformat(),
        }

        candidates = self._query_candidates()
        stats["candidates"] = len(candidates)

        if not candidates:
            logger.info("FirstAppearanceWatcher: no candidates — skipping cycle")
            return stats

        operations = []
        bond_set_records: List[ArrestRecord] = []

        # Track consecutive failures per county to avoid hammering rate-limited APIs.
        # After 3 consecutive failures for a county, skip remaining records for that
        # county in this cycle. This prevents the watcher from burning API quota on
        # counties that are currently 429'd (e.g., Lee County Sheriff API).
        county_fail_count: Dict[str, int] = {}
        county_skip_count: Dict[str, int] = {}

        for doc in candidates:
            county     = doc.get("county", "?")
            booking_id = doc.get("booking_number", "?")
            old_bond   = float(doc.get("bond_amount", 0) or 0)

            # ── Court window guard: continuous 24/7 monitoring for target active counties ──
            # (Court window check bypassed so hearings set at any hour are caught within 30 min)

            # ── Rate-limit guard: skip counties with 3+ consecutive failures ──
            if county_fail_count.get(county, 0) >= 3:
                county_skip_count[county] = county_skip_count.get(county, 0) + 1
                # Still update last_checked so we don't re-query this record next cycle
                operations.append(UpdateOne(
                    {"county": doc["county"], "booking_number": doc["booking_number"]},
                    {"$set": _checked_update(doc, now, "UPDATE_SKIPPED_RATELIMIT")},
                ))
                stats["no_change"] += 1
                continue

            try:
                updated = self._refetch_record(doc)
                if updated is None:
                    stats["errors"] += 1
                    county_fail_count[county] = county_fail_count.get(county, 0) + 1
                    if county_fail_count[county] == 3:
                        logger.warning(
                            f"⚡ FirstAppearanceWatcher: {county} hit 3 consecutive failures — "
                            f"skipping remaining {county} records this cycle (rate-limited?)"
                        )
                    # Still update last_checked so we don't hammer failed URLs
                    operations.append(UpdateOne(
                        {"county": doc["county"], "booking_number": doc["booking_number"]},
                        {"$set": _checked_update(doc, now, "UPDATE")},
                    ))
                    continue

                # Reset failure count on success
                county_fail_count[county] = 0
                stats["rechecked"] += 1
                new_bond = updated._parse_bond_numeric()

                # ── Staff-set bond wins: keep the source value as scraped_* only ──
                if staff_provenance(doc).bond and new_bond > 0:
                    self._scorer.score_and_update(updated)
                    mongo_doc = updated.to_mongo_doc()
                    mongo_doc["updated_at"] = now
                    mongo_doc, _ = protect_scraped_update(mongo_doc, doc, record=updated, now=now)
                    operations.append(UpdateOne(
                        {"county": updated.County, "booking_number": updated.Booking_Number},
                        {"$set": mongo_doc},
                        upsert=True,
                    ))
                    stats["no_change"] += 1
                    logger.info(
                        f"FirstAppearanceWatcher: {county}/{booking_id} source bond "
                        f"${new_bond:,.0f} kept as scraped_bond_amount (staff bond stays)"
                    )

                # ── Detect bond upgrade ──────────────────────────────────────
                elif new_bond > 0 and old_bond == 0:
                    # 🎉 Bond was set at first appearance!
                    self._scorer.score_and_update(updated)
                    mongo_doc = updated.to_mongo_doc()
                    mongo_doc["updated_at"]  = now
                    mongo_doc["bond_set_at"] = now  # Permanent timestamp
                    mongo_doc, _ = protect_scraped_update(mongo_doc, doc, record=updated, now=now)
                    operations.append(UpdateOne(
                        {"county": updated.County, "booking_number": updated.Booking_Number},
                        {"$set": mongo_doc},
                        upsert=True,
                    ))
                    bond_set_records.append(updated)
                    stats["bond_set"] += 1
                    logger.info(
                        f"🔔 BOND SET: {updated.Full_Name} ({county}/{booking_id}) "
                        f"${new_bond:,.0f} — score={updated.Lead_Score} "
                        f"status={updated.Lead_Status}"
                    )

                elif new_bond != old_bond and new_bond > 0:
                    # Bond amount changed (e.g., reduced at hearing)
                    self._scorer.score_and_update(updated)
                    mongo_doc = updated.to_mongo_doc()
                    mongo_doc["updated_at"] = now
                    mongo_doc, _ = protect_scraped_update(mongo_doc, doc, record=updated, now=now)
                    operations.append(UpdateOne(
                        {"county": updated.County, "booking_number": updated.Booking_Number},
                        {"$set": mongo_doc},
                        upsert=True,
                    ))
                    stats["bond_changed"] += 1
                    logger.info(
                        f"💰 BOND CHANGED: {updated.Full_Name} ({county}/{booking_id}) "
                        f"${old_bond:,.0f} → ${new_bond:,.0f}"
                    )

                else:
                    # No change — timestamp only, still through staff-edit protection
                    operations.append(UpdateOne(
                        {"county": doc["county"], "booking_number": doc["booking_number"]},
                        {"$set": _checked_update(doc, now, "UPDATE")},
                    ))
                    stats["no_change"] += 1

            except Exception as e:
                logger.warning(
                    f"FirstAppearanceWatcher: error processing "
                    f"{county}/{booking_id}: {e}"
                )
                stats["errors"] += 1
                county_fail_count[county] = county_fail_count.get(county, 0) + 1

        # ── Bulk write to MongoDB ─────────────────────────────────────────────
        if operations:
            try:
                result = self._arrests.bulk_write(operations, ordered=False)
                logger.info(
                    f"FirstAppearanceWatcher: bulk_write complete — "
                    f"modified={result.modified_count} upserted={result.upserted_count}"
                )
            except Exception as e:
                logger.error(f"FirstAppearanceWatcher: bulk_write failed: {e}")

        # ── Slack alerts for bond-set events ─────────────────────────────────
        slack = self._get_slack()
        if slack and bond_set_records:
            for record in bond_set_records:
                try:
                    slack.notify_bond_set(record)
                except Exception as e:
                    logger.warning(f"FirstAppearanceWatcher: Slack alert failed: {e}")

        # Log skipped counties
        if county_skip_count:
            skip_summary = ", ".join(f"{c}: {n} skipped" for c, n in county_skip_count.items())
            logger.info(f"⚡ FirstAppearanceWatcher rate-limit skips: {skip_summary}")

        logger.info(
            f"✅ FirstAppearanceWatcher cycle complete: "
            f"candidates={stats['candidates']} "
            f"rechecked={stats['rechecked']} "
            f"bond_set={stats['bond_set']} "
            f"bond_changed={stats['bond_changed']} "
            f"no_change={stats['no_change']} "
            f"errors={stats['errors']}"
        )
        return stats

    def close(self):
        """Close MongoDB connection."""
        if self._mongo_client:
            try:
                self._mongo_client.close()
            except Exception:
                pass


# ── HTML Bond Extraction Helper ───────────────────────────────────────────────

# Ordered list of regex patterns to extract bond amounts from HTML.
# Tries most-specific first (labeled fields) then falls back to bare numbers.
_BOND_PATTERNS = [
    # "Bond Amt. 10000.00" or "Bond Amount: $10,000.00"
    re.compile(
        r"bond\s*(?:amt|amount)[^$\d]{0,20}[\$]?\s*([\d,]+(?:\.\d{1,2})?)",
        re.IGNORECASE,
    ),
    # "10000.00" in table cell next to "Bond" / "Amt" / "Amount" label
    re.compile(
        r"(?:bond|amt|amount)[^<]{0,50}<\/td>\s*<td[^>]*>\s*[\$]?\s*([\d,]+(?:\.\d{1,2})?)",
        re.IGNORECASE,
    ),
]


def _extract_bond_from_html(html: str) -> float:
    """
    Attempt to extract a bond amount from raw HTML.
    Returns 0.0 if no amount found or amount is clearly invalid.
    """
    for pattern in _BOND_PATTERNS:
        matches = pattern.findall(html)
        for raw in matches:
            try:
                val = float(raw.replace(",", ""))
                # Sanity check: bond amounts are typically $100–$10M
                if 100 <= val <= 10_000_000:
                    return val
            except (ValueError, TypeError):
                continue
    return 0.0
