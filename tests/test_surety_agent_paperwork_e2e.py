"""End-to-end contract tests for multi-surety (OSI & Palmetto) agent paperwork + Drive filing."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from dashboard.main import app
from dashboard.services.docuseal_service import DocuSealService

client = TestClient(app)


class _FakeCursor:
    def __init__(self, rows):
        self._rows = list(rows)

    def sort(self, *_a, **_kw):
        return self

    def limit(self, n):
        self._rows = self._rows[:n]
        return self

    async def to_list(self, length=None):
        return self._rows[:length] if length is not None else list(self._rows)


class _FakeCol:
    def __init__(self, rows=None, one=None):
        self._rows = list(rows or [])
        self._one = one
        self.upserts = []

    def find(self, _q, _proj=None):
        return _FakeCursor(self._rows)

    async def find_one(self, _q, _proj=None):
        return self._one

    async def update_one(self, filt, update, upsert=False):
        self.upserts.append((filt, update, upsert))
        return MagicMock(modified_count=1)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PIN", "synthetic-test-pin-0000")
    monkeypatch.setenv("SECRET_KEY", "synthetic-test-secret-key-not-real")
    monkeypatch.setenv("GAS_API_KEY", "synthetic-gas-key-999")
    monkeypatch.setenv("DOCUSEAL_TEMPLATE_ID_OSI", "1")
    monkeypatch.setenv("DOCUSEAL_TEMPLATE_ID_PALMETTO", "5")


def test_prefill_values_fills_both_osi_and_palmetto_underwriting_fields():
    bond = {
        "surety_id": "palmetto",
        "state": "SC",
        "county": "Jasper",
        "state_notary": "SC",
        "county_notary": "Jasper",
        "defendant_name": "DOE, JOHN",
        "defendant_dob": "1990-04-12",
        "defendant_phone": "8435550111",
        "defendant_address": "100 Oak St",
        "defendant_out_on_bail_now": "No",
        "defendant_other_surety": "None",
        "defendant_spouse_employment_address": "200 Pine Ave",
        "spouse_employment_phone_number": "8435550122",
        "indemnitor_name": "JANE DOE",
        "indemnitor_phone": "8435550199",
        "indemnitor_phone2": "8435550188",
        "indemnitor_email": "jane.doe@example.com",
        "indemnitor_dob": "1988-06-15",
        "indemnitor_address": "100 Oak St",
        "indemnitor_city": "Ridgeland",
        "indemnitor_state": "SC",
        "indemnitor_zip": "29936",
        "relationship": "Spouse",
        "indemnitor_employer": "Lowcountry Health",
        "indemnitor_employer_address": "400 Main St",
        "indemnitor_spouse_name": "JOHN DOE",
        "indemnitor_spouse_dob": "1990-04-12",
        "indemnitor_spouse_email": "john.doe@example.com",
        "indemnitor_spouse_employer": "Port Logistics",
        "indemnitor_parents_names": "Mary & Bob Smith",
        "indemnitor_spouse_parents_address": "50 River Rd",
        "indemnitor_vehicle_year": "2022",
        "indemnitor_vehicle_make": "Toyota",
        "indemnitor_vehicle_model": "Camry",
        "indemnitor_vehicle_color": "Silver",
        "indemnitor_mortgage_co": "Wells Fargo",
        "reference_1_name": "Alice Carter",
        "reference_1_relation": "Sister",
        "reference_1_phone": "8435550101",
        "reference_1_address": "11 Elm St",
        "reference_2_name": "Bob Miller",
        "reference_2_relation": "Friend",
        "reference_2_phone": "8435550102",
        "reference_2_address": "22 Birch St",
        "reference_3_name": "Carol White",
        "reference_3_relation": "Coworker",
        "reference_3_phone": "8435550103",
        "reference_3_address": "33 Cedar St",
        "bond_amount": 5000,
        "charges": "GRAND LARCENY",
        "poa_number": "PSC5-123456",
        "case_number": "26-GS-001",
        "indemnitors": [
            {"name": "JANE DOE", "email": "jane.doe@example.com", "phone": "8435550199"},
            {"name": "SAM DOE", "email": "sam.doe@example.com", "phone": "8435550177"},
        ],
    }

    vals = DocuSealService.prefill_values_from_bond(bond, template_id=5)
    assert vals["state"] == "SC"
    assert vals["state_notary"] == "SC"
    assert vals["county_notary"] == "Jasper"
    assert vals["indemnitor_alternate_phone"] == "8435550188"
    assert vals["indemnitor_spouse_dob"] == "1990-04-12"
    assert vals["indemnitor_spouse_email"] == "john.doe@example.com"
    assert vals["indemnitor_parents_names"] == "Mary & Bob Smith"
    assert vals["indemnitor_spouse_parents_address"] == "50 River Rd"
    assert vals["reference_1_name"] == "Alice Carter"
    assert vals["reference_2_name"] == "Bob Miller"
    assert vals["reference_3_name"] == "Carol White"
    assert vals["reference_3_phone"] == "8435550103"
    assert vals["reference_3_address"] == "33 Cedar St"
    assert vals["defendant_out_on_bail_now"] == "No"
    assert vals["defendant_spouse_employment_address"] == "200 Pine Ave"
    assert vals["spouse_employment_phone_number"] == "8435550122"
    assert vals["indemnitor_vehicle_year"] == "2022"
    assert vals["indemnitor_mortgage_co"] == "Wells Fargo"


@pytest.mark.parametrize(
    "state,requested_surety,expected_surety,expected_template",
    [
        ("FL", "osi", "osi", 1),
        ("FL", "palmetto", "palmetto", 5),
        ("SC", "osi", "palmetto", 5),  # OSI is FL-only -> auto-selects Palmetto
        ("NC", "", "palmetto", 5),     # Out-of-state Palmetto state -> Palmetto
    ],
)
def test_shannon_email_hydrates_all_underwriting_fields_and_surety(
    monkeypatch, state, requested_surety, expected_surety, expected_template
):
    captured = {}

    class _FakeDS:
        async def create_submission_for_packet(self, **kwargs):
            captured.update(kwargs)
            return {
                "submission_id": 9991,
                "submitters": [
                    {"role": "indemnitor", "sign_url": "https://sign.shamrockbailbonds.biz/s/ind1"},
                    {"role": "coindemnitor", "sign_url": "https://sign.shamrockbailbonds.biz/s/co1"},
                    {"role": "defendant", "sign_url": "https://sign.shamrockbailbonds.biz/s/def1"},
                ],
            }

    pkts_col = _FakeCol(one=None)
    arrests_col = _FakeCol(
        rows=[
            {
                "full_name": "ROE, RICHARD",
                "booking_number": "BK-2026-4455",
                "county": "Lee",
                "state": state,
                "bond_amount": 7500,
                "charges": ["GRAND THEFT"],
                "case_number": "26-CF-004455",
                "dob": "1991-02-03",
                "height": "5'11\"",
                "weight": "185",
            }
        ]
    )

    def _get_col(name):
        if name == "arrests":
            return arrests_col
        return pkts_col

    monkeypatch.setattr("dashboard.routers.paperwork.get_collection", _get_col)
    monkeypatch.setattr("dashboard.services.docuseal_service.get_docuseal_service", lambda: _FakeDS())

    payload = {
        "case_reference": "SH-2395550100-ROE",
        "surety_id": requested_surety,
        "state": state,
        "county": "Lee",
        "defendant_name": "Richard Roe",
        "indemnitor_name": "Mary Roe",
        "indemnitor_email": "mary.roe@example.com",
        "indemnitor_phone": "2395550100",
        "relationship": "Mother",
        "indemnitor_address": "123 Palm Ave",
        "indemnitor_city": "Fort Myers",
        "indemnitor_zip": "33901",
        "indemnitor_dob": "1965-08-20",
        "employer_name": "Lee Health",
        "job_title": "RN",
        "employer_phone": "2395550200",
        "marital_status": "married",
        "spouse_name": "Robert Roe",
        "spouse_phone": "2395550201",
        "spouse_dob": "1964-01-10",
        "spouse_email": "rob.roe@example.com",
        "spouse_employer": "City Works",
        "home_ownership": "own",
        "indemnitor_mortgage_co": "Chase",
        "indemnitor_vehicle": "2021 Honda Civic Blue",
        "indemnitor_parents_names": "Helen & George Roe",
        "reference_1": "Jane Smith, Sister, 239-555-0301, 10 First St",
        "reference_2": "Tom Jones, Uncle, 239-555-0302, 20 Second St",
        "reference_3": "Pat Green, Neighbor, 239-555-0303, 30 Third St",
        "coindemnitor_name": "Robert Roe",
        "coindemnitor_phone": "2395550201",
        "coindemnitor_email": "rob.roe@example.com",
    }

    resp = client.post(
        "/api/paperwork/shannon/email",
        headers={"X-API-Key": "synthetic-gas-key-999"},
        json=payload,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["success"] is True
    assert data["surety_id"] == expected_surety
    assert data["indemnitor_sign_url"].endswith("/s/ind1")
    assert data["coindemnitor_sign_url"].endswith("/s/co1")
    assert data["defendant_sign_url"].endswith("/s/def1")

    assert str(captured["template_id"]) == str(expected_template)
    bd = captured["bond_data"]
    assert bd["surety_id"] == expected_surety
    assert bd["booking_number"] == "BK-2026-4455"
    assert bd["bond_amount"] == 7500
    assert bd["case_number"] == "26-CF-004455"
    assert bd["defendant_dob"] == "1991-02-03"
    assert bd["relationship"] == "Mother"
    assert bd["indemnitor_employer"] == "Lee Health (RN)"
    assert bd["indemnitor_spouse_name"] == "Robert Roe"
    assert bd["indemnitor_spouse_dob"] == "1964-01-10"
    assert bd["indemnitor_vehicle_year"] == "2021"
    assert bd["indemnitor_vehicle_make"] == "Honda"
    assert bd["indemnitor_vehicle_model"] == "Civic"
    assert bd["indemnitor_vehicle_color"] == "Blue"
    assert bd["reference_1_name"] == "Jane Smith"
    assert bd["reference_1_relation"] == "Sister"
    assert bd["reference_1_phone"] == "239-555-0301"
    assert bd["reference_3_name"] == "Pat Green"
    assert bd["reference_3_phone"] == "239-555-0303"
    assert len(captured["indemnitors"]) == 2
    assert captured["indemnitors"][1]["name"] == "Robert Roe"
    # Persisted to paperwork_packets with underwriting fields + surety_id
    assert pkts_col.upserts
    saved = pkts_col.upserts[-1][1]["$set"]
    assert saved["surety_id"] == expected_surety
    assert saved["reference_3_name"] == "Pat Green"
    assert saved["defendant_sign_url"].endswith("/s/def1")


@pytest.mark.parametrize("surety_id,expected_folder_label", [("osi", "OSI"), ("palmetto", "PALMETTO")])
def test_file_signed_pdf_to_drive_routes_to_surety_subfolder(monkeypatch, surety_id, expected_folder_label):
    folders_created = []
    uploaded = {}

    class _FakeDrive:
        is_configured = True
        auth_mode = "oauth"
        last_error = None
        last_error_code = None

        def get_or_create_folder(self, name, parent_id):
            folders_created.append((name, parent_id))
            return f"folder-{name}"

        def upload_pdf(self, pdf_bytes, filename, folder_id=None, **_kw):
            uploaded["filename"] = filename
            uploaded["folder_id"] = folder_id
            uploaded["size"] = len(pdf_bytes)
            return f"https://drive.google.com/file/d/fake-{surety_id}/view"

    monkeypatch.setenv("COMPLETED_BONDS_FOLDER_ID", "root-completed-bonds")
    monkeypatch.setattr("dashboard.services.google_drive_service.GoogleDriveService", _FakeDrive)

    ds = DocuSealService()
    res = ds.file_signed_pdf_to_drive(
        b"%PDF-1.4 synthetic",
        defendant_name="DOE, JANE",
        surety_id=surety_id,
        packet_id=f"PKT-{surety_id.upper()}-1",
    )
    assert res["ok"] is True
    assert folders_created[0] == (expected_folder_label, "root-completed-bonds")
    assert folders_created[1][1] == f"folder-{expected_folder_label}"
    assert uploaded["filename"].endswith(f"_{expected_folder_label}.pdf")
    assert uploaded["folder_id"] == folders_created[1][0] or uploaded["folder_id"] == f"folder-{folders_created[1][0]}"


def test_agent_brain_uses_canonical_office_phone_and_docuseal():
    from dashboard.routers import agent_brain

    assert "(239) 332-2245" in agent_brain.SYSTEM_PROMPT
    assert "(239) 332-2245" in agent_brain.TEMPLATES["after_hours"]
    assert "(239) 332-2245" in agent_brain.TEMPLATES["default"]
    assert "955-0178" not in agent_brain.TEMPLATES["after_hours"]
    assert "955-0178" not in agent_brain.TEMPLATES["default"]
    assert "DocuSeal" in agent_brain.SYSTEM_PROMPT
    assert "Palmetto" in agent_brain.SYSTEM_PROMPT
