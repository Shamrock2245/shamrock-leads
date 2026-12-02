"""Synthetic Manatee booking-detail fixtures. No network and no real personal data."""
import pytest

from core.models import ArrestRecord
from scrapers.access_strategy import FAIL_CLOSED, MAC_RELAY, RELAY_TOKEN_ENV, RELAY_URL_ENV
from scrapers.counties.manatee import (
    DETAIL_CAP,
    DETAIL_PAUSE_S,
    ManateeCountyScraper,
    apply_booking_detail,
    enrich_from_relay,
    parse_booking_detail,
    walk_booking_details,
)
from scrapers.scraper_resilience import ParseDriftError

BOOKING = "2026012345"


def _record():
    return ArrestRecord(
        County="Manatee",
        State="FL",
        Booking_Number=BOOKING,
        First_Name="ALEX",
        Last_Name="TESTER",
        Full_Name="TESTER, ALEX",
        Charges="LISTING CHARGE",
        Bond_Amount="",
        extra_data={
            "charge_details": [{"charge": "LISTING CHARGE", "description": "LISTING CHARGE"}],
            "bond_published": False,
        },
    )


def _page(*, dob="1991-03-04", bonds=("150.00", "0.00"), header="Bond Amt.", include_dob=True, released="In Custody (Hold)"):
    dob_block = ""
    if include_dob:
        dob_block = (
            '<div class="col-lg-6"><label class="form-label">Date of Birth</label>'
            f'<input class="form-control" readonly type="text" value="{dob}"/></div>'
        )
    charge_rows = "".join(
        "<tr><td>01-02-2026</td><td>810.02</td><td>BATTERY</td><td></td>"
        f"<td>0000000000</td><td>{bond}</td></tr>"
        for bond in bonds
    )
    return f"""
    <div class="card"><div class="card-header">Personal Information</div><div class="card-body">
      <div class="row"><div class="col-lg-6"><label class="form-label">First Name</label>
        <input class="form-control" value="ALEX"/></div>
        <div class="col-lg-6"><label class="form-label">Last Name</label>
        <input class="form-control" value="TESTER"/></div></div>
      <div class="row">{dob_block}</div>
    </div></div>
    <table class="table" id="bookings-table">
      <thead><tr><th></th><th>Book #</th><th>Book Date</th><th>Released Date</th></tr></thead>
      <tbody>
        <tr data-booking="1"><td><button>v</button></td><td>{BOOKING}</td><td>01-02-2026</td><td>{released}</td></tr>
        <tr data-arrest="1"><td colspan="6">
          <table class="table arrest-table">
            <thead><tr>
              <th>Arrest Date</th><th>Statute</th><th>Desc.</th><th>Sec. Desc.</th><th>OBTS.</th><th>{header}</th>
            </tr></thead>
            <tbody>{charge_rows}</tbody>
          </table>
        </td></tr>
      </tbody>
    </table>
    <table class="table" id="bookings-table-mobile">
      <tr><td><span class="mobile-row">Bond</span><span>99999.99</span></td></tr>
      <tr><td><span class="mobile-row">Bond</span><span>99999.99</span></td></tr>
    </table>
    """


def test_detail_page_keeps_published_dob_and_per_charge_bonds():
    detail = parse_booking_detail(_page(), BOOKING)
    record = apply_booking_detail(_record(), detail)
    assert record.DOB == "1991-03-04"
    assert record.Bond_Amount == ""
    assert record.Status == "In Custody"
    assert record.extra_data["status_source"] == "In Custody (Hold)"
    bonds = [row["bond_amount"] for row in record.extra_data["charge_details"]]
    assert bonds == ["150.00", "0.00"]
    assert "99999.99" not in bonds
    assert record.extra_data["bond_published"] is True
    assert ManateeCountyScraper.SOURCE_CONTRACT_VALIDATED is False


def test_blank_bond_and_missing_dob_stay_empty():
    detail = parse_booking_detail(_page(dob="", bonds=("0", "")), BOOKING)
    record = apply_booking_detail(_record(), detail)
    assert record.DOB == ""
    assert [row["bond_amount"] for row in record.extra_data["charge_details"]] == ["0", ""]
    assert record.Bond_Amount == ""

    missing = parse_booking_detail(_page(include_dob=False, bonds=("",)), BOOKING)
    bare = apply_booking_detail(_record(), missing)
    assert bare.DOB == ""
    assert bare.extra_data["charge_details"][0]["bond_amount"] == ""
    assert bare.extra_data["bond_published"] is False


def test_empty_detail_charge_table_keeps_roster_charges():
    detail = parse_booking_detail(_page(bonds=()), BOOKING)
    record = apply_booking_detail(_record(), detail)
    assert record.DOB == "1991-03-04"
    assert record.Charges == "LISTING CHARGE"
    assert record.extra_data["charge_details"] == [
        {"charge": "LISTING CHARGE", "description": "LISTING CHARGE"},
    ]
    assert record.extra_data["bond_published"] is False
    assert record.Bond_Amount == ""


def test_detail_header_drift_fails_closed():
    with pytest.raises(ParseDriftError, match="bond amt."):
        parse_booking_detail(_page(header="Bond"), BOOKING)
    with pytest.raises(ParseDriftError, match="desktop bookings table"):
        parse_booking_detail("<table id='bookings-table-mobile'></table>", BOOKING)


def test_missing_fetcher_leaves_the_listing_record_unchanged():
    record = _record()
    assert walk_booking_details([record], None, sleep=lambda _s: None) == [record]
    assert record.DOB == ""
    assert record.Bond_Amount == ""
    assert record.extra_data["charge_details"][0]["description"] == "LISTING CHARGE"


def test_detail_walk_paces_and_caps_like_hernando():
    assert DETAIL_CAP == 200
    assert DETAIL_PAUSE_S == 0.4
    sleeps = []
    fetched = []

    def fetch(booking):
        fetched.append(booking)
        return _page()

    records = [_record(), _record()]
    out = walk_booking_details(records, fetch, sleep=sleeps.append, limit=1, pause_s=0.1)
    assert sleeps == [0.4]
    assert fetched == [BOOKING]
    assert out[0].DOB == "1991-03-04"
    assert out[1].DOB == ""
    assert out[1].Bond_Amount == ""


def test_published_per_charge_bonds_are_not_a_booking_total(monkeypatch):
    from types import SimpleNamespace

    from core.first_appearance_watcher import FirstAppearanceWatcher

    seen = {}

    class _Arrests:
        def find(self, query, *args, **kwargs):
            seen["query"] = query
            return SimpleNamespace(sort=lambda *a, **k: SimpleNamespace(limit=lambda n: []))

    watcher = FirstAppearanceWatcher.__new__(FirstAppearanceWatcher)
    watcher._arrests = _Arrests()
    watcher._stored_fa_target_counties = lambda: ["Lee"]
    monkeypatch.delenv("WATCH_COUNTIES", raising=False)
    watcher._query_candidates()
    assert seen["query"]["extra.bond_published"] == {"$ne": True}

    doc = {
        "county": "Manatee",
        "booking_number": BOOKING,
        "detail_url": f"https://manatee-sheriff.revize.com/bookings/{BOOKING}",
        "bond_amount_raw": "",
        "extra": {
            "bond_published": True,
            "charge_details": [
                {"description": "BATTERY", "bond_amount": "150.00"},
                {"description": "THEFT", "bond_amount": "0.00"},
            ],
        },
    }
    watcher._scrapers = {}
    kept = watcher._refetch_record(doc)
    assert kept is not None
    assert kept.Bond_Amount == ""
    assert [row["bond_amount"] for row in kept.extra_data["charge_details"]] == ["150.00", "0.00"]


def test_relay_strategy_fetches_the_detail_url_and_fail_closed_does_not():
    seen = []

    def relay_get(url, token, county, state, target):
        seen.append(target)
        return 200, _page(dob="1991-03-04", bonds=("0.00",))

    def page_fetch(*_args):
        raise AssertionError("page fetch")

    env = {RELAY_URL_ENV: "http://127.0.0.1:9", RELAY_TOKEN_ENV: "tok"}
    record = _record()
    enriched = enrich_from_relay([record], MAC_RELAY, env, relay_get, page_fetch, sleep=lambda _s: None)
    assert seen == [f"https://manatee-sheriff.revize.com/bookings/{BOOKING}"]
    assert enriched[0].DOB == "1991-03-04"
    assert enriched[0].extra_data["charge_details"][0]["bond_amount"] == "0.00"
    assert enriched[0].Bond_Amount == ""

    seen.clear()
    untouched = _record()
    same = enrich_from_relay([untouched], FAIL_CLOSED, env, relay_get, page_fetch, sleep=lambda _s: None)
    assert same[0] is untouched
    assert seen == []
    assert untouched.DOB == ""
    assert ManateeCountyScraper().scrape() == []
