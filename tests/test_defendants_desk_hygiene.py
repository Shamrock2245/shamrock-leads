"""Regression tests for Defendants Desk hygiene, enrichment, and scraper junk guards."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from core.record_hygiene import (
    is_junk_arrest_record,
    is_junk_booking_number,
    is_junk_name,
    junk_arrest_mongo_nor_clauses,
)
from dashboard.extensions import SCRAPER_SOURCE_STATES
from dashboard.models.leads import LeadsQueryModel
from dashboard.routers import stats as stats_router
from dashboard.services import defendant_enrichment as enrich_mod
from scrapers.base_scraper import BaseScraper

ROOT = Path(__file__).resolve().parents[1]


# ── 1. Record hygiene & BaseScraper ingestion gate ───────────────────────────

@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        "Unknown",
        "unknown",
        "N/A",
        "Sorted By:",
        "Sort By:",
        "Order:",
        "Skip to Main Content Logout My Account Help",
        "Order: | Ascending Descending",
        "Inmate Name",
        "No Records Found",
        "Statute",
        "City/State/Zip:",
        "100011",
    ],
)
def test_junk_names_are_rejected(bad_name):
    assert is_junk_name(bad_name) is True
    assert is_junk_arrest_record(full_name=bad_name, booking_number="20260001") is True


@pytest.mark.parametrize(
    "good_name",
    [
        "Smith, John",
        "DE LA CRUZ, MARIA ELENA",
        "O'Connor, Sean",
        "Jean-Baptiste, Pierre",
        "Doe, Jane A.",
    ],
)
def test_real_human_names_pass_hygiene(good_name):
    assert is_junk_name(good_name) is False
    assert is_junk_arrest_record(full_name=good_name, booking_number="2026-004123") is False


def test_blank_name_allowed_for_verified_source_key_in_base_scraper():
    # PII-free fixtures / listing-only rows with a verified source key pass when allow_blank_name=True
    assert is_junk_arrest_record(full_name="", booking_number="1034500", allow_blank_name=True) is False
    # Still blocked if the booking key itself is synthetic or the name is explicit chrome
    assert is_junk_arrest_record(full_name="", booking_number="_1776021045", allow_blank_name=True) is True
    assert is_junk_arrest_record(full_name="Sorted By:", booking_number="1034500", allow_blank_name=True) is True


@pytest.mark.parametrize(
    "bad_bk",
    [
        "",
        "_1776021045",
        "SORTED_BY:_20261211",
        "SKIP TO MAIN CONTENT LOGOUT MY ACCOUNT HELP_20261211",
        "ORDER:_20261211",
        "STATUTE_Statute\nOffense\nCourt\nWarrant\nBond",
    ],
)
def test_synthetic_chrome_booking_numbers_are_rejected(bad_bk):
    assert is_junk_booking_number(bad_bk) is True
    assert BaseScraper._has_source_booking_identifier(bad_bk) is False


@pytest.mark.parametrize(
    "good_bk",
    [
        "202600123",
        "TCSO26JBN000142",
        "SCSO26JBN000811",
        "26-004819",
    ],
)
def test_real_booking_numbers_pass_guard(good_bk):
    assert is_junk_booking_number(good_bk) is False
    assert BaseScraper._has_source_booking_identifier(good_bk) is True


def test_broken_ga_scrapers_are_fail_closed():
    from scrapers.counties_ga.fayette import FayetteScraper
    from scrapers.counties_ga.putnam import PutnamScraper
    from scrapers.counties_ga.sumter import SumterScraper
    from scrapers.counties_ga.taylor import TaylorScraper
    from scrapers.counties_ga.walton import WaltonScraper

    for cls, label in [
        (FayetteScraper, "Fayette (GA)"),
        (PutnamScraper, "Putnam (GA)"),
        (SumterScraper, "Sumter (GA)"),
        (TaylorScraper, "Taylor (GA)"),
        (WaltonScraper, "Walton (GA)"),
    ]:
        assert getattr(cls, "SOURCE_CONTRACT_VALIDATED", True) is False, label
        assert SCRAPER_SOURCE_STATES.get(label) == "fail_closed", label


# ── 2. /api/leads query builder upgrades & backward compatibility ────────────

def test_build_leads_query_new_filters_and_defaults():
    # Default query remains backward compatible (no extra clauses beyond fail_closed $nor)
    q_default = LeadsQueryModel(include_fail_closed=True)
    assert stats_router._build_leads_query(q_default) == {}

    # exclude_junk adds $nor clauses without breaking fail_closed exclusion
    q_clean = LeadsQueryModel(exclude_junk=True, min_score=1, custody="true", min_bond=500)
    mongo_q = stats_router._build_leads_query(q_clean)
    assert mongo_q["lead_score"] == {"$gte": 1}
    assert mongo_q["bond_amount"] == {"$gte": 500}
    assert "$nor" in mongo_q
    assert len(mongo_q["$nor"]) >= len(junk_arrest_mongo_nor_clauses())

    # needs_bond targets $0 / unset bonds
    q_zero = LeadsQueryModel(include_fail_closed=True, needs_bond=True, custody="true")
    mongo_zero = stats_router._build_leads_query(q_zero)
    assert "$or" in mongo_zero
    assert any(c.get("bond_amount") == {"$lte": 0} for c in mongo_zero["$or"])


# ── 3. Batch enrichment for Defendants Desk ──────────────────────────────────

class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return dict(next(self._it))
        except StopIteration:
            raise StopAsyncIteration


class _FakeCol:
    def __init__(self, docs):
        self._docs = list(docs)

    def find(self, query, projection=None):
        return _FakeCursor(self._docs)

    async def distinct(self, field, query=None):
        return [d.get(field) for d in self._docs if d.get(field)]


def test_enrich_leads_for_desk_attaches_indemnitor_intake_ids_and_premium(monkeypatch):
    collections = {
        "prospective_bonds": _FakeCol([
            {
                "booking_number": "LEE-100",
                "stage": "contacted",
                "indemnitors": [{"name": "Jane Doe", "phone": "(239) 555-0199", "relationship": "Mother"}],
                "id_photos": {"govt_id_front": {"saved_as": "a.jpg"}, "selfie": {"saved_as": "b.jpg"}},
            }
        ]),
        "active_bonds": _FakeCol([]),
        "intake_queue": _FakeCol([
            {
                "booking_number": "LEE-100",
                "status": "pending",
                "source": "pin_portal",
                "indemnitor_name": "Jane Doe",
                "indemnitor_phone": "(239) 555-0199",
            }
        ]),
        "paperwork_packets": _FakeCol([
            {"booking_number": "LEE-100", "docuseal_status": "sent", "surety": "osi"}
        ]),
        "contacts": _FakeCol([
            {
                "booking_number": "LEE-200",
                "candidates": [{"name": "Bob Smith", "phone": "(239) 555-0144", "relationship": "Brother"}],
            }
        ]),
        "defendants": _FakeCol([
            {"latest_booking_number": "LEE-100", "total_arrests": 3}
        ]),
    }
    monkeypatch.setattr(enrich_mod, "get_collection", lambda name: collections[name])

    leads = [
        {
            "booking_number": "LEE-100",
            "full_name": "Doe, John",
            "county": "Lee",
            "state": "FL",
            "bond_amount": 15000,
            "lead_score": 88,
            "lead_status": "Hot",
            "case_number": "26-CF-001122",
            "extra_data": {"fta_risk_score": 32, "fta_risk_level": "low"},
        },
        {
            "booking_number": "LEE-200",
            "full_name": "Smith, Alex",
            "county": "Collier",
            "state": "FL",
            "bond_amount": 5000,
            "lead_score": 72,
            "lead_status": "Hot",
        },
    ]

    summary = asyncio.run(enrich_mod.enrich_leads_for_desk(leads))
    d1 = leads[0]["desk"]
    d2 = leads[1]["desk"]

    assert d1["estimated_premium"] == 1500.0
    assert d1["write_eligible"] is True
    assert d1["indemnitor_count"] == 1
    assert d1["indemnitors"][0]["name"] == "Jane Doe"
    assert d1["indemnitors"][0]["phone"] == "(239) 555-0199"
    assert d1["intake"]["source"] == "pin_portal"
    assert d1["packet_status"] == "sent"
    assert d1["id_photo_count"] == 2
    assert d1["repeat_arrests"] == 3
    assert d1["outreach_ready"] is True
    assert leads[0]["fta_risk_score"] == 32

    assert d2["estimated_premium"] == 500.0
    assert d2["discovered_contacts_count"] == 1
    assert d2["top_contact"]["name"] == "Bob Smith"
    assert d2["outreach_ready"] is True

    assert summary["page_bond_total"] == 20000.0
    assert summary["page_premium_est"] == 2000.0
    assert summary["hot_count"] == 2
    assert summary["outreach_ready_count"] == 2
    assert summary["has_indemnitor_count"] == 1
    assert summary["paperwork_ready_count"] == 1


# ── 4. Frontend Defendants Desk contracts ────────────────────────────────────

def test_defendants_tab_frontend_contracts():
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "dashboard" / "sl-features.js").read_text(encoding="utf-8")

    # Saved view buttons & handler exist and default to Actionable Desk
    assert "data-view=\"actionable\"" in html
    assert "function applySavedView(" in js
    assert "window.applySavedView = applySavedView" in js

    # Defendants loader always excludes scraped junk and requests batch enrichment
    assert "exclude_junk: 'true'" in js
    assert "enrich: 'true'" in js

    # Lazy ID drawer replaces N+1 eager /uploads fetch loop on every card
    assert "function toggleDefIdDrawer(" in js
    assert "Loading ID photos…" not in js

    # Stray closing div bug is gone
    assert "</div>    </div>" not in js

    # KPI bar present in HTML and updated by JS
    for kpi_id in ("defKpiTotal", "defKpiValue", "defKpiHot", "defKpiReady"):
        assert kpi_id in html
        assert kpi_id in js
