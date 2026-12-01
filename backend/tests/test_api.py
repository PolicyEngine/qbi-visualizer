"""End-to-end tests against the FastAPI app via TestClient."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_endpoint():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "healthy"}


def test_root_endpoint():
    r = client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "version" in body


def test_law_structure_endpoint():
    r = client.get("/api/law/structure")
    assert r.status_code == 200
    body = r.json()
    assert body["sunset_date"] is None
    assert body["total_sections"] == 12
    assert len(body["adjacent_sections"]) >= 13


def test_law_structure_b1_is_complete():
    r = client.get("/api/law/structure")
    body = r.json()
    sec_b1 = next(s for s in body["sections"] if s["id"] == "sec_b1_combined_qbi")
    assert sec_b1["status"] == "complete"


def test_forms_mapping_endpoint():
    r = client.get("/api/forms/mapping")
    assert r.status_code == 200
    body = r.json()
    assert [f["form_number"] for f in body["forms"]] == ["8995", "8995-A"]
    gap_ids = [g["id"] for g in body["critical_gaps"]]
    assert "reit_ptp" not in gap_ids


def test_qbi_inputs_endpoint():
    r = client.get("/api/qbi/inputs")
    assert r.status_code == 200
    body = r.json()
    assert "inputs" in body
    assert len(body["inputs"]) > 0


def test_qbi_outputs_endpoint():
    r = client.get("/api/qbi/outputs")
    assert r.status_code == 200
    body = r.json()
    assert "outputs" in body
    assert len(body["outputs"]) > 0


def test_qbi_calculate_zero_income():
    r = client.post(
        "/api/qbi/calculate",
        json={"filing_status": "SINGLE", "year": 2025},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["outputs"]["qualified_business_income_deduction"] == 0


def test_qbi_calculate_with_qbi_below_threshold():
    """Single filer with $50k SE income — well below threshold, full 20% deduction."""
    r = client.post(
        "/api/qbi/calculate",
        json={
            "filing_status": "SINGLE",
            "year": 2025,
            "self_employment_income": 50_000,
        },
    )
    assert r.status_code == 200
    body = r.json()
    qbid = body["outputs"]["qualified_business_income_deduction"]
    # QBID should be roughly 20% of QBI after SE deductions; positive.
    assert qbid > 0
    assert qbid < 50_000 * 0.20  # Not full 20% — SE tax deduction reduces QBI first


def test_qbi_calculate_returns_parameters_and_section_199a_net_capital_gain():
    """The response includes the parameter snapshot and the QBI cap input."""
    r = client.post(
        "/api/qbi/calculate",
        json={
            "filing_status": "SINGLE",
            "year": 2025,
            "long_term_capital_gains": 2_000,
            "short_term_capital_gains": -500,
            "qualified_dividend_income": 1_000,
        },
    )
    body = r.json()
    assert "parameters" in body
    assert body["parameters"]["max_rate"] == 0.20
    assert body["errors"] == {}
    assert body["outputs"]["section_199a_net_capital_gain"] == 2_500
    assert body["outputs"]["adjusted_net_capital_gain"] == 2_500


def _calc(**kwargs):
    """POST /calculate with defaults and return the parsed 200 body."""
    r = client.post("/api/qbi/calculate", json={"year": 2025, **kwargs})
    assert r.status_code == 200, r.text
    return r.json()


# At $250k of self-employment income, pre-QBID taxable income crosses the
# 2025 QBI threshold for single filers and qualifying surviving spouses.
PHASE_OUT_STRADDLING_INCOME = 250_000

QBID = "qualified_business_income_deduction"


# Values from PolicyEngine US 2.155.5's QBI phase_out/start.yaml and length.yaml.
@pytest.mark.parametrize(
    "year, standard_start, separate_start, joint_start, standard_length",
    [
        pytest.param(2024, 191_950, 191_950, 383_900, 50_000, id="2024"),
        pytest.param(2025, 197_300, 197_300, 394_600, 50_000, id="2025"),
        pytest.param(2026, 201_750, 201_775, 403_500, 75_000, id="2026"),
    ],
)
@pytest.mark.parametrize(
    "filing_status",
    ["SINGLE", "JOINT", "SEPARATE", "HEAD_OF_HOUSEHOLD", "SURVIVING_SPOUSE"],
)
def test_qbi_calculate_simulation_applies_requested_filing_status(
    filing_status,
    year,
    standard_start,
    separate_start,
    joint_start,
    standard_length,
    caplog,
):
    """Read back the simulated filing status and its phase-out parameters."""
    calculator_logger = "app.services.calculator"
    with caplog.at_level(logging.ERROR, logger=calculator_logger):
        body = _calc(
            year=year, filing_status=filing_status, self_employment_income=50_000
        )

    calculator_errors = [
        record.getMessage()
        for record in caplog.records
        if record.name == calculator_logger and record.levelno >= logging.ERROR
    ]
    assert not calculator_errors, calculator_errors
    assert body["year"] == year
    assert body["filing_status"] == filing_status
    assert body["errors"] == {}
    assert body["outputs"][QBID] > 0
    expected_start = {"JOINT": joint_start, "SEPARATE": separate_start}.get(
        filing_status, standard_start
    )
    expected_length = standard_length * (2 if filing_status == "JOINT" else 1)
    assert body["parameters"]["phase_out_start"] == expected_start
    assert body["parameters"]["phase_out_length"] == expected_length


def test_qbi_calculate_phase_out_params_differ_single_vs_joint():
    single = _calc(filing_status="SINGLE")["parameters"]
    joint = _calc(filing_status="JOINT")["parameters"]
    assert single["phase_out_start"] == single["phase_out_start_single"]
    assert joint["phase_out_start"] == joint["phase_out_start_joint"]
    assert joint["phase_out_start"] > single["phase_out_start"]
    assert joint["phase_out_length"] > single["phase_out_length"]


def test_qbi_calculate_filing_status_changes_phase_out_outcome():
    """The wage limit phases in for SINGLE and SURVIVING_SPOUSE filers."""
    single = _calc(
        filing_status="SINGLE",
        self_employment_income=PHASE_OUT_STRADDLING_INCOME,
    )
    joint = _calc(
        filing_status="JOINT",
        self_employment_income=PHASE_OUT_STRADDLING_INCOME,
    )
    surviving = _calc(
        filing_status="SURVIVING_SPOUSE",
        self_employment_income=PHASE_OUT_STRADDLING_INCOME,
    )
    # The 2025 Form 8995 instructions use the single QBI threshold and
    # phase-in range for all returns other than married filing jointly.
    assert surviving["parameters"]["phase_out_start"] == 197_300
    assert surviving["parameters"]["phase_out_length"] == 50_000
    assert single["outputs"][QBID] < surviving["outputs"][QBID] < joint["outputs"][QBID]


def test_qbi_calculate_current_year_business_losses():
    """Business losses offset positive QBI and cannot make the QBID negative."""
    body = _calc(filing_status="SINGLE", self_employment_income=-50_000)
    assert body["errors"] == {}
    assert body["outputs"][QBID] == 0
    assert body["outputs"]["adjusted_gross_income"] < 0
    assert body["outputs"]["qualified_business_income"] == -50_000

    mixed = _calc(
        filing_status="SINGLE",
        partnership_s_corp_income=100_000,
        sstb_self_employment_income=-20_000,
    )
    assert mixed["errors"] == {}
    assert mixed["outputs"]["qualified_business_income"] == 100_000
    assert mixed["outputs"]["sstb_qualified_business_income"] == -20_000
    assert mixed["outputs"]["qbid_amount"] == 16_000

    above_range = _calc(
        filing_status="SINGLE",
        employment_income=400_000,
        partnership_s_corp_income=100_000,
        sstb_self_employment_income=-20_000,
        w2_wages_from_qualified_business=100_000,
    )
    assert above_range["errors"] == {}
    assert above_range["outputs"]["qualified_business_income"] == 100_000
    assert above_range["outputs"]["sstb_qualified_business_income"] == -20_000
    assert above_range["outputs"]["qbid_amount"] == 20_000

    wage_limited = _calc(
        filing_status="SINGLE",
        employment_income=400_000,
        partnership_s_corp_income=100_000,
        sstb_self_employment_income=-90_000,
        w2_wages_from_qualified_business=20_000,
    )
    assert wage_limited["errors"] == {}
    assert wage_limited["outputs"]["qualified_business_income"] == 100_000
    assert wage_limited["outputs"]["sstb_qualified_business_income"] == -90_000
    assert wage_limited["outputs"]["qbid_amount"] == 10_000


def test_qbi_calculate_above_threshold_wage_limitation():
    """Above the fully-phased-in threshold, the W-2 wage limitation binds:
    zero wages/UBIA means zero QBID; sufficient wages restore it."""
    no_wages = _calc(filing_status="SINGLE", self_employment_income=500_000)
    assert no_wages["outputs"][QBID] == 0
    with_wages = _calc(
        filing_status="SINGLE",
        self_employment_income=500_000,
        w2_wages_from_qualified_business=200_000,
    )
    assert with_wages["outputs"][QBID] > 0


@pytest.mark.parametrize(
    "bad_field",
    [
        {"filing_status": "MARRIED"},
        {"filing_status": "single"},
        {"state_code": "ZZ"},
        {"year": 2017},
        {"year": 2050},
        {"self_employment_income": 1e12},
        {"employment_income": -1e12},
    ],
)
def test_qbi_calculate_invalid_input_returns_422(bad_field):
    r = client.post("/api/qbi/calculate", json={"year": 2025, **bad_field})
    assert r.status_code == 422
