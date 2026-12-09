"""Orange (FL) stores the published BestJail CourtLocation.

Synthetic fixture only. No network. CourtLocation is copied as published
(whitespace-collapsed). It is not a drift key.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scrapers.counties import orange
from scrapers.counties.orange import CHARGE_ROW_KEYS, OrangeContractError

FIXTURE = Path(__file__).resolve().parents[0] / "fixtures" / "fl_orange_court_location.json"

PUBLISHED_FIELDS = (
    "ArrestingAgency",
    "BondAmount",
    "CaseSequence",
    "CaseStatus",
    "CaseStatusAdd",
    "Charge",
    "CourtCaseNumber",
    "CourtLocation",
    "Note",
)


def _load():
    return json.loads(FIXTURE.read_text())


def _record(block):
    parsed = orange.parse_charges(block["charges"])
    rec = orange.build_record(block["booking_number"], "ALIAS, X", block["detail"], parsed)
    assert rec is not None
    return parsed, rec


def test_fixture_uses_bestjail_field_names_and_synthetic_bookings():
    data = _load()
    assert data["booking"]["booking_number"] == "26000011"
    assert data["booking_without_location"]["booking_number"] == "26000012"
    present = data["booking"]["charges"][0]
    for key in PUBLISHED_FIELDS:
        assert key in present
    assert "CourtLocation" not in data["booking"]["charges"][5]
    assert data["booking"]["charges"][4]["CourtLocation"] is None
    assert data["booking"]["charges"][3]["CourtLocation"] == ""
    assert data["booking"]["charges"][6]["CourtLocation"] == "0"
    assert data["booking"]["detail"]["BIRTH"] == "40"


def test_per_charge_location_is_published_text_and_booking_joins_distinct():
    block = _load()["booking"]
    parsed, rec = _record(block)
    assert [row["court_location"] for row in parsed["details"]] == [
        "ORANGE COUNTY COURTHOUSE DIV 1",
        "ORANGE COUNTY COURTHOUSE DIV 9",
        "ORANGE COUNTY COURTHOUSE DIV 1",
        "",
        "",
        "",
        "0",
    ]
    assert block["charges"][1]["CourtLocation"] == "  ORANGE COUNTY COURTHOUSE DIV 9  "
    assert rec.Court_Location == (
        "ORANGE COUNTY COURTHOUSE DIV 1 | ORANGE COUNTY COURTHOUSE DIV 9 | 0"
    )
    assert parsed["court_locations"] == [
        "ORANGE COUNTY COURTHOUSE DIV 1",
        "ORANGE COUNTY COURTHOUSE DIV 9",
        "0",
    ]
    for row in rec.extra_data["charge_details"]:
        assert "case_sequence" not in row
        assert "note" not in row
        assert "case_status_add" not in row


def test_blank_null_and_missing_location_stay_empty_and_zero_is_kept():
    parsed, rec = _record(_load()["booking_without_location"])
    assert [row["court_location"] for row in parsed["details"]] == ["", "", ""]
    assert parsed["court_locations"] == []
    assert rec.Court_Location == ""
    assert rec.Charges == "BATTERY | THEFT | VOP"
    assert rec.Bond_Amount == "175.00"
    assert [row["bond_amount"] for row in parsed["details"]] == [100.0, 50.0, 25.0]
    assert rec.Case_Number == "2026MM1100 | 2026MM1101 | 2026MM1102"
    assert rec.Booking_Number == "26000012"
    assert rec.DOB == ""

    kept = orange.parse_charges([
        {"Charge": "AFFRAY", "BondAmount": "0.00", "CourtLocation": "0"},
    ])
    assert kept["details"][0]["court_location"] == "0"
    assert kept["court_locations"] == ["0"]


def test_charges_bond_case_booking_and_dob_are_unchanged():
    parsed, rec = _record(_load()["booking"])
    assert rec.Charges == "BATTERY | THEFT | RESIST | TRESPASS | HOLD | VOP | AFFRAY"
    assert rec.Bond_Amount == "3350.00"
    assert [row["bond_amount"] for row in parsed["details"]] == [
        1500.0, 500.0, 250.0, 100.0, 0.0, 1000.0, 0.0,
    ]
    assert rec.Case_Number == (
        "2026MM1001 | 2026MM1002 | 2026MM1003 | 2026MM1004 | 2026MM1005 | 2026MM1006"
    )
    assert rec.Booking_Number == "26000011"
    assert rec.DOB == ""
    assert rec.Age_At_Arrest == "40"
    assert rec.Status == "In Custody"
    assert rec.extra_data["status_origin"] == "roster_presence"
    assert rec.to_mongo_doc()["court_location"] == rec.Court_Location


def test_drift_rules_are_unchanged():
    assert CHARGE_ROW_KEYS == ("Charge", "BondAmount")
    assert "CourtLocation" not in CHARGE_ROW_KEYS
    missing_location = orange.parse_charges([{"Charge": "BATTERY", "BondAmount": "10.00"}])
    assert missing_location["details"][0]["court_location"] == ""
    assert missing_location["court_locations"] == []
    assert missing_location["bond"] == "10.00"
    assert orange.parse_charges(None)["court_locations"] == []
    assert orange.parse_charges([])["court_locations"] == []

    for bad in (
        {"charges": []},
        "oops",
        [["BATTERY", "250.00"]],
        [{"ChargeDesc": "BATTERY", "BondAmount": "1", "CourtLocation": "DIV 1"}],
        [{"Charge": "BATTERY", "Bond": "250.00", "CourtLocation": "DIV 1"}],
        [{"BondAmount": "10.00", "CourtLocation": "DIV 1"}],
        [{"Charge": "BATTERY", "CourtLocation": "DIV 1"}],
    ):
        with pytest.raises(OrangeContractError):
            orange.parse_charges(bad)
