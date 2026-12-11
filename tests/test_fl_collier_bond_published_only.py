"""Collier: bond only from this person's published bond span; "" when absent; published $0 kept."""
from scrapers.counties.collier import CollierCountyScraper
from tests.test_collier_glades_published_bond import _collier, _collier_person


def test_charge_text_dollars_never_bond_even_with_bonded_summary():
    recs = _collier(_collier_person("ctl02", "202600000601", "GRAND THEFT $750-$5K $20,000", "10/07/2026  BONDED"))
    assert recs["202600000601"].Bond_Amount == ""


def test_published_zero_bond_kept():
    recs = _collier(_collier_person("ctl02", "202600000602", "DUI", "No information available.", bond_amount="$0.00"))
    assert recs["202600000602"].Bond_Amount == "0"


def test_amount_format_and_unknown():
    f = CollierCountyScraper._published_bond_amount
    assert f("$1,500.00") == "1500"
    assert f("$250.50") == "250.5"
    assert f("No information available.") == ""
    assert f("") == ""


def test_status_from_published_custody_span_only():
    recs = _collier(_collier_person("ctl02", "202600000603", "DUI", "No information available."))
    rec = recs["202600000603"]
    assert rec.Status == "IN CUSTODY"
    assert rec.extra_data["status_source"] == "published_lblInCustody"


def test_missing_or_blank_custody_span_stays_unknown():
    missing = _collier_person("ctl02", "202600000604", "DUI", "No information available.")
    missing = missing.replace(
        '<td><span id="gvReport_ctl02_ReportUC_lblInCustody">IN CUSTODY</span></td>',
        "<td></td>",
    )
    blank = _collier_person("ctl04", "202600000605", "DUI", "No information available.")
    blank = blank.replace(">IN CUSTODY<", "><")
    spaces = _collier_person("ctl06", "202600000609", "DUI", "No information available.")
    spaces = spaces.replace("IN CUSTODY", "   ")
    zero = _collier_person("ctl05", "202600000606", "DUI", "No information available.")
    zero = zero.replace(">IN CUSTODY<", ">0<")
    recs = _collier(missing, blank, spaces, zero)
    assert recs["202600000604"].Status == ""
    assert "status_source" not in recs["202600000604"].extra_data
    assert recs["202600000605"].Status == ""
    assert "status_source" not in recs["202600000605"].extra_data
    assert recs["202600000609"].Status == ""
    assert "status_source" not in recs["202600000609"].extra_data
    assert recs["202600000606"].Status == "0"
    assert recs["202600000606"].extra_data["status_source"] == "published_lblInCustody"


def test_custody_does_not_come_from_the_next_person():
    first = _collier_person("ctl02", "202600000607", "GRAND THEFT $750-$5K", "No information available.")
    first = first.replace('<span id="gvReport_ctl02_ReportUC_lblInCustody">IN CUSTODY</span>', "")
    second = _collier_person("ctl03", "202600000608", "BATTERY", "No information available.")
    second = second.replace(">IN CUSTODY<", ">RELEASED<")
    recs = _collier(first, second)
    assert recs["202600000607"].Status == ""
    assert recs["202600000607"].Bond_Amount == ""
    assert "status_source" not in recs["202600000607"].extra_data
    assert recs["202600000608"].Status == "RELEASED"
    assert recs["202600000608"].extra_data["status_source"] == "published_lblInCustody"
