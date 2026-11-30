"""Exercise the calculator with synthetic situations, outside the HTTP limiter."""

import math
from typing import get_args

import pytest
from pydantic import ValidationError

from app.api.calculator import CalculateRequest, FilingStatus, StateCode
from app.services import pe_parameters as pe
from app.services.calculator import QBI_INCOME_INPUTS, QBI_OUTPUTS, calculate

QBID = "qualified_business_income_deduction"
QBI = "qualified_business_income"
SSTB_QBI = "sstb_qualified_business_income"
PRE_QBID = "taxable_income_less_qbid"
STATUSES = get_args(FilingStatus)
RECENT_FILERS = [(year, status) for year in (2025, 2026) for status in STATUSES]
YEAR_STATUS_SWEEP = [
    (year, status)
    for year in range(2018, 2036)
    for status in STATUSES
    if status in ("SINGLE", "JOINT") or year in (2025, 2026)
]


@pytest.mark.parametrize("year,filing_status", YEAR_STATUS_SWEEP)
def test_year_outputs_and_taxable_income(year, filing_status):
    inputs = {
        "year": year,
        "filing_status": filing_status,
        "self_employment_income": 50_000,
        "long_term_capital_gains": 30_000,
        "short_term_capital_gains": -5_000,
        "qualified_dividend_income": 2_000,
    }
    result = calculate(inputs)
    context = (inputs, result)
    outputs = result["outputs"]
    params = result["parameters"]
    assert result["errors"] == {}, context
    assert result["year"] == year and result["filing_status"] == filing_status, context
    assert outputs.keys() == {output["name"] for output in QBI_OUTPUTS}, context
    assert all(map(math.isfinite, outputs.values())), context
    assert params and all(map(math.isfinite, params.values())), context
    assert params["phase_out_start"] == pe.qbi_threshold(filing_status, year), context
    assert params["phase_out_length"] == pe.qbi_phase_out_length(
        filing_status, year
    ), context
    assert params["max_rate"] == 0.20, context

    # Only the filer has business income. This case has no SSTB QBI, so the
    # model's eligible QBI for the floor is the filer's reported non-SSTB QBI.
    cap = 0.20 * max(0, outputs[PRE_QBID] - outputs["adjusted_net_capital_gain"])
    floor = (
        pe.qbi_floor_amount(outputs[QBI], year) if pe.qbi_floor_in_effect(year) else 0
    )
    assert 0 <= outputs[QBID] <= max(cap, floor) + 0.02, context
    assert outputs["taxable_income"] == pytest.approx(
        max(0, outputs[PRE_QBID] - outputs[QBID]), abs=0.02
    ), context


@pytest.mark.parametrize(
    "year,rental_income,employment_income",
    [(2025, 1_000, 0), (2026, 999, 0), (2026, 1_000, 0), (2026, 1_000, 16_000)],
)
def test_minimum_deduction_can_exceed_taxable_income_cap(
    year, rental_income, employment_income
):
    inputs = {
        "year": year,
        "rental_income": rental_income,
        "employment_income": employment_income,
    }
    result = calculate(inputs)
    outputs = result["outputs"]
    cap = 0.20 * outputs[PRE_QBID]
    ordinary = min(0.20 * rental_income, cap)
    floor = (
        pe.qbi_floor_amount(rental_income, year) if pe.qbi_floor_in_effect(year) else 0
    )
    assert outputs[QBID] == pytest.approx(max(ordinary, floor), abs=0.02), (
        inputs,
        result,
    )
    assert outputs["taxable_income"] == pytest.approx(
        max(0, outputs[PRE_QBID] - outputs[QBID]), abs=0.02
    ), (inputs, result)


@pytest.mark.parametrize("year,filing_status", RECENT_FILERS)
def test_below_phase_out_wages_ubia_and_sstb_do_not_change_deduction(
    year, filing_status
):
    base = {"year": year, "filing_status": filing_status}
    requests = [
        dict(base, self_employment_income=50_000),
        dict(
            base, self_employment_income=50_000, w2_wages_from_qualified_business=50_000
        ),
        dict(
            base,
            self_employment_income=50_000,
            unadjusted_basis_qualified_property=1_000_000,
        ),
        dict(base, sstb_self_employment_income=50_000),
    ]
    results = [calculate(inputs) for inputs in requests]
    context = list(zip(requests, results))
    start = results[0]["parameters"]["phase_out_start"]
    assert all(result["outputs"][PRE_QBID] < start for result in results), context
    deductions = [result["outputs"][QBID] for result in results]
    assert deductions[0] > 0, context
    assert deductions == [deductions[0]] * len(deductions), context


@pytest.mark.parametrize("year,filing_status", RECENT_FILERS)
def test_above_phase_out_wages_and_ubia_are_monotonic_and_sstb_is_excluded(
    year, filing_status
):
    end = pe.qbi_threshold(filing_status, year) + pe.qbi_phase_out_length(
        filing_status, year
    )
    base = {
        "year": year,
        "filing_status": filing_status,
        "taxable_interest_income": end + 50_000,
    }
    non_sstb = dict(base, self_employment_income=50_000)
    requests = [
        non_sstb,
        dict(non_sstb, w2_wages_from_qualified_business=4_000),
        dict(non_sstb, w2_wages_from_qualified_business=100_000),
        dict(non_sstb, unadjusted_basis_qualified_property=40_000),
        dict(non_sstb, unadjusted_basis_qualified_property=2_000_000),
        dict(
            base,
            sstb_self_employment_income=50_000,
            w2_wages_from_qualified_business=100_000,
        ),
    ]
    results = [calculate(inputs) for inputs in requests]
    context = list(zip(requests, results))
    assert all(result["outputs"][PRE_QBID] > end for result in results), context
    base_qbid, low_wages, high_wages, low_ubia, high_ubia, sstb = (
        result["outputs"][QBID] for result in results
    )
    assert base_qbid <= low_wages <= high_wages and base_qbid < high_wages, context
    assert base_qbid <= low_ubia <= high_ubia and base_qbid < high_ubia, context
    assert sstb == 0, context


@pytest.mark.parametrize("year,filing_status", RECENT_FILERS)
@pytest.mark.parametrize("sstb", [False, True], ids=["non-sstb", "sstb"])
def test_phase_out_interpolates_and_is_continuous_at_both_ends(
    year, filing_status, sstb
):
    income_source = "sstb_self_employment_income" if sstb else "self_employment_income"
    base = dict(
        year=year,
        filing_status=filing_status,
        w2_wages_from_qualified_business=6_000,
        taxable_interest_income=100_000,
        **{income_source: 50_000},
    )
    baseline = calculate(base)
    params = baseline["parameters"]
    start = params["phase_out_start"]
    length = params["phase_out_length"]
    end = start + length
    targets = [start - 1, start, start + 1, start + length / 2, end - 1, end, end + 1]
    # Shift only interest so the business QBI and wage limit stay fixed.
    requests = [
        dict(
            base,
            taxable_interest_income=100_000 + target - baseline["outputs"][PRE_QBID],
        )
        for target in targets
    ]
    results = [calculate(inputs) for inputs in requests]
    context = list(zip(requests, results))
    outputs = [result["outputs"] for result in results]
    assert [out[PRE_QBID] for out in outputs] == pytest.approx(
        targets, abs=0.05
    ), context

    qbi = baseline["outputs"][SSTB_QBI if sstb else QBI]
    full = params["max_rate"] * qbi
    limited = 0 if sstb else min(full, 6_000 * params["w2_wages_rate"])
    deductions = [out[QBID] for out in outputs]
    assert deductions[0] == pytest.approx(full, abs=0.02), context
    assert deductions[-1] == pytest.approx(limited, abs=0.02), context
    assert all(limited - 0.02 <= value <= full + 0.02 for value in deductions), context
    assert limited < deductions[3] < full, context
    # One dollar changes the applicable fraction by 1/length. SSTB can
    # change both that fraction and the wage-limited deduction it multiplies.
    max_step = 2 * full / length + 0.02
    for left, right in ((0, 1), (1, 2), (4, 5), (5, 6)):
        assert abs(deductions[left] - deductions[right]) <= max_step, context


@pytest.fixture(scope="module")
def texas_calculation():
    inputs = {
        "year": 2026,
        "filing_status": "JOINT",
        "state_code": "TX",
        "self_employment_income": 70_000,
        "sstb_self_employment_income": 25_000,
        "employment_income": 375_000,
        "long_term_capital_gains": 10_000,
        "w2_wages_from_qualified_business": 20_000,
    }
    return inputs, calculate(inputs)


@pytest.mark.parametrize(
    "state_code", [code for code in get_args(StateCode) if code != "TX"]
)
def test_state_does_not_change_federal_outputs(state_code, texas_calculation):
    texas, expected = texas_calculation
    inputs = dict(texas, state_code=state_code)
    result = calculate(inputs)
    assert result == expected, ((inputs, result), (texas, expected))
    assert result["errors"] == {}, (inputs, result)


@pytest.mark.parametrize("year", [2025, 2026])
@pytest.mark.parametrize(
    "income_source",
    [
        "self_employment_income",
        "partnership_s_corp_income",
        "farm_operations_income",
        "farm_rent_income",
        "rental_income",
        "estate_income",
        "sstb_self_employment_income",
    ],
)
def test_qualification_flags_change_qbi_but_not_agi(year, income_source):
    flagged = {income_source + "_would_be_qualified": False}
    qualified = dict(year=year, filing_status="JOINT", **{income_source: 50_000})
    disqualified = dict(qualified, **flagged)
    before = calculate(qualified)["outputs"]
    after = calculate(disqualified)["outputs"]
    context = ((qualified, before), (disqualified, after))
    qbi = SSTB_QBI if income_source == "sstb_self_employment_income" else QBI
    assert before[qbi] > 0 and before[QBID] > 0, context
    assert after[QBI] == after[SSTB_QBI] == after[QBID] == 0, context
    assert (
        before["adjusted_gross_income"] == after["adjusted_gross_income"] > 0
    ), context


@pytest.mark.parametrize("year", [2017, 2036])
def test_request_rejects_year_outside_bounds(year):
    with pytest.raises(ValidationError):
        CalculateRequest(year=year)


@pytest.mark.parametrize(
    "field",
    [entry["name"] for entry in QBI_INCOME_INPUTS if entry["type"] == "currency"],
)
@pytest.mark.parametrize("amount", [-100_000_000, 100_000_000])
def test_request_accepts_inclusive_money_bounds(field, amount):
    assert getattr(CalculateRequest(**{field: amount}), field) == amount


@pytest.mark.parametrize(
    "field",
    [entry["name"] for entry in QBI_INCOME_INPUTS if entry["type"] == "currency"],
)
@pytest.mark.parametrize(
    "amount", [-100_000_001, 100_000_001, float("nan"), float("inf"), -float("inf")]
)
def test_request_rejects_outside_bounds_and_nonfinite_money(field, amount):
    with pytest.raises(ValidationError):
        CalculateRequest(**{field: amount})
