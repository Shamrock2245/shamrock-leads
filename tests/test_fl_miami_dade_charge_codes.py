"""Miami-Dade statute codes from the published ChargeCode fields.

Synthetic fixture only. The layer publishes ChargeCode1-3 beside the
description text. Bond, custody and a booking number are not on the layer.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scrapers.counties import miami_dade
from scrapers.counties.miami_dade import MiamiDadeContractError, MiamiDadeCountyScraper, md_dedupe_key
from tests.test_fl_miami_dade_arcgis_contract import _install

FIXTURE = Path(__file__).resolve().parents[0] / "fixtures" / "fl_miami_dade_charge_codes.json"


def _features():
    return json.loads(FIXTURE.read_text())["features"]


def _parse(feature):
    return MiamiDadeCountyScraper()._parse_record(feature)


def test_fixture_parses_published_statute_codes():
    first, _second, third = (_parse(row) for row in _features())

    assert first.Booking_Number == ""
    assert first.Bond_Amount == ""
    assert first.Status == ""
    assert "status_source" not in first.extra_data
    assert first.extra_data["bond_published"] is False
    assert first.Charges == "BATTERY | THEFT"
    assert first.extra_data["charge_details"] == [
        {"charge": "BATTERY", "description": "BATTERY", "statute": "784.03", "bond_amount": None},
        {"charge": "THEFT", "description": "THEFT", "statute": "812.014", "bond_amount": None},
        {"charge": "", "description": "", "statute": "0", "bond_amount": None},
    ]

    assert third.Charges == "BATTERY"
    assert third.DOB == ""
    assert third.extra_data["md_key_fallback"] is True
    assert [row["statute"] for row in third.extra_data["charge_details"]] == ["784.03", "901.01"]
    assert third.extra_data["charge_details"][1]["charge"] == ""


def test_statute_does_not_change_the_no_dob_fallback_key():
    row = dict(_features()[2])
    rec = _parse(row)
    changed = dict(row)
    changed["ChargeCode1"] = "999.99"
    changed["ChargeCode3"] = "111.11"
    other = _parse(changed)
    assert rec.Charges == other.Charges == "BATTERY"
    assert rec.extra_data["md_dedupe"] == other.extra_data["md_dedupe"]
    assert rec.extra_data["md_dedupe"] == md_dedupe_key(rec.Full_Name, rec.DOB, rec.Booking_Date, rec.Charges)[0]


def test_same_person_merges_statute_rows(monkeypatch):
    rows = _features()[:2]
    _install(monkeypatch, 2, [(rows, False)])
    recs = MiamiDadeCountyScraper().scrape()
    assert len(recs) == 1
    assert recs[0].Charges == "BATTERY | THEFT | HOLD"
    assert [(row["statute"], row["charge"]) for row in recs[0].extra_data["charge_details"]] == [
        ("784.03", "BATTERY"),
        ("812.014", "THEFT"),
        ("0", ""),
        ("948.01", "HOLD"),
    ]
    assert recs[0].Bond_Amount == "" and recs[0].Status == "" and recs[0].Booking_Number == ""


def test_numeric_zero_statute_is_kept_and_a_nested_value_is_not():
    row = dict(_features()[2])
    row["ChargeCode3"] = 0
    kept = _parse(row)
    assert kept.extra_data["charge_details"][1] == {
        "charge": "", "description": "", "statute": "0", "bond_amount": None,
    }
    row["ChargeCode3"] = {"code": "784.03"}
    dropped = _parse(row)
    assert [item["statute"] for item in dropped.extra_data["charge_details"]] == ["784.03"]
    assert dropped.Charges == "BATTERY"


def test_query_requests_statute_codes_and_not_address():
    assert "ChargeCode1" in miami_dade.OUT_FIELDS
    assert "ChargeCode2" in miami_dade.OUT_FIELDS
    assert "ChargeCode3" in miami_dade.OUT_FIELDS
    for excluded in ("Address", "Zip", "ZIP", "City", "CityStateZip", "GlobalID"):
        assert excluded not in miami_dade.OUT_FIELDS.split(",")


def test_missing_statute_field_is_drift(monkeypatch):
    row = dict(_features()[0])
    del row["ChargeCode2"]
    _install(monkeypatch, 1, [([row], False)])
    with pytest.raises(MiamiDadeContractError, match="attribute drift"):
        MiamiDadeCountyScraper().scrape()
