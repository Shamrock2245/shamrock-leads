"""Manatee: only a published Released label or date sets Status, with status_source."""
import pytest

from scrapers.counties.manatee import build_records, parse_roster_page
from scrapers.scraper_resilience import ParseDriftError
from tests.test_fl_sarasota_manatee_audit import _page, _row


def _rec(*released):
    return build_records(parse_roster_page(_page([_row(charge=f"C{i}", released=r) for i, r in enumerate(released)])))[0]


@pytest.mark.parametrize("value", ["", "No", "N/A", "-"])
def test_blank_no_na_give_empty_status(value):
    rec = _rec(value)
    assert rec.Status == "" and "status_source" not in rec.extra_data


def test_in_custody_label():
    rec = _rec("In Custody")
    assert (rec.Status, rec.extra_data["status_source"]) == ("In Custody", "published_released_cell_label")


def test_release_date():
    rec = _rec("10/07/2026 09:15")
    assert (rec.Status, rec.Release_Date, rec.extra_data["status_source"]) == (
        "Released", "2026-10-07", "published_release_date")


def test_released_date_header_is_mapped():
    headers = ["Booking #", "Last Name", "First Name", "Middle", "Charge", "Arrest Date", "Released Date"]
    row = _row(last="TESTER", first="ALEX", middle="Q", released="10/07/2026")
    rec = build_records(parse_roster_page(_page([row], headers=headers)))[0]
    assert rec.Status == "Released"
    assert rec.Release_Date == "2026-10-07"
    assert rec.extra_data["status_source"] == "published_release_date"


def test_unknown_released_header_fails_closed():
    headers = ["Booking #", "Last Name", "First Name", "Middle", "Charge", "Arrest Date", "Mystery Column"]
    with pytest.raises(ParseDriftError, match="missing column"):
        parse_roster_page(_page([_row(last="TESTER", first="ALEX")], headers=headers))


def test_released_label():
    rec = _rec("Released")
    assert (rec.Status, rec.extra_data["status_source"]) == ("Released", "published_released_cell_label")


def test_mixed_rows_label_wins_over_blank():
    assert _rec("", "In Custody").Status == "In Custody"
    assert _rec("", "Released").Status == ""
