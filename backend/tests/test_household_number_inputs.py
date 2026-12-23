"""The calculate route gives the model numbers and refuses other text."""

from itertools import count

import pytest
from fastapi.testclient import TestClient

from app.api import calculator as route
from app.main import app
from app.services import calculator
from app.services.number_inputs import NumberInputError

client = TestClient(app, raise_server_exceptions=False)
VISITORS = count()

REQUEST = {
    "year": 2025,
    "filing_status": "JOINT",
    "state_code": "CA",
    "self_employment_income": 30_000,
    "business_is_sstb": True,
}
MEMBERS = ["you", "spouse"]
SITUATION = {
    "people": {
        "you": {
            "age": {"2025": 40},
            **{
                item["name"]: {"2025": item["default"]}
                for item in calculator.QBI_INCOME_INPUTS
            },
            "self_employment_income": {"2025": 30_000},
            "business_is_sstb": {"2025": True},
        },
        "spouse": {"age": {"2025": 40}},
    },
    "tax_units": {
        "tax_unit": {"members": MEMBERS, "filing_status": {"2025": "JOINT"}}
    },
    "families": {"family": {"members": MEMBERS}},
    "spm_units": {"spm_unit": {"members": MEMBERS}},
    "households": {
        "household": {"members": MEMBERS, "state_code": {"2025": "CA"}}
    },
    "marital_units": {"marital_unit": {"members": MEMBERS}},
}


@pytest.fixture
def given_to_the_model(monkeypatch):
    """The households the calculator builds a simulation from."""
    received = []
    system = calculator.Simulation.default_tax_benefit_system_instance

    class Simulation:
        default_tax_benefit_system_instance = system
        tax_benefit_system = system

        def __init__(self, situation):
            received.append(situation)

        def calculate(self, variable, period):
            return [0]

    monkeypatch.setattr(calculator, "Simulation", Simulation)
    return received


def post(**request):
    """Post a request as a new visitor, so the rate limit is never reached."""
    visitor = {"x-forwarded-for": f"visitor-{next(VISITORS)}"}
    return client.post("/api/qbi/calculate", json=request, headers=visitor)


def test_an_ordinary_request_is_unchanged(given_to_the_model):
    response = post(**REQUEST)
    assert response.status_code == 200
    assert response.json()["year"] == 2025
    assert response.json()["filing_status"] == "JOINT"
    assert given_to_the_model == [SITUATION]


def test_number_text_in_a_request_gives_the_same_answer(given_to_the_model):
    number = post(**REQUEST)
    text = post(**REQUEST | {"year": "2025", "self_employment_income": "30000"})
    assert text.status_code == 200
    assert text.json() == number.json()
    assert given_to_the_model == [SITUATION, SITUATION]


def test_number_text_reaches_the_model_as_a_number(given_to_the_model):
    calculator.calculate(REQUEST | {"self_employment_income": "30000"})
    assert given_to_the_model == [SITUATION]


@pytest.mark.parametrize("text", ["abc", "12 apples", "1,200", "nan", ""])
def test_other_text_is_refused_before_the_model(given_to_the_model, text):
    place = "people/you/self_employment_income/2025"
    with pytest.raises(NumberInputError, match=f"{place}` must be a number"):
        calculator.calculate(REQUEST | {"self_employment_income": text})
    assert given_to_the_model == []


@pytest.mark.parametrize("text", ["abc", "12 apples", "1,200", "nan", "inf", ""])
def test_a_request_with_other_text_gets_a_422(given_to_the_model, text):
    response = post(**REQUEST | {"self_employment_income": text})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", "self_employment_income"]
    assert given_to_the_model == []


@pytest.mark.parametrize("field", ["self_employment_income", "year"])
@pytest.mark.parametrize("number", ["NaN", "1e999"])
def test_a_number_that_is_not_finite_gets_a_422(given_to_the_model, field, number):
    response = client.post(
        "/api/qbi/calculate",
        content=f'{{"{field}": {number}}}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", field]
    assert given_to_the_model == []


def test_a_refused_input_is_explained(monkeypatch):
    def refuse(inputs):
        return calculator.calculate(inputs | {"rental_income": "abc"})

    monkeypatch.setattr(route, "calculate", refuse)
    response = post(**REQUEST)
    assert response.status_code == 400
    assert response.json() == {
        "detail": "Value at `people/you/rental_income/2025` must be a number, "
        "but it is text."
    }


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (ValueError("a detail"), 422, "Invalid calculation input"),
        (RuntimeError("a detail"), 500, "Internal calculation error"),
    ],
)
def test_the_apps_own_errors_are_unchanged(monkeypatch, error, status, detail):
    def fail(inputs):
        raise error

    monkeypatch.setattr(route, "calculate", fail)
    response = post(**REQUEST)
    assert response.status_code == status
    assert response.json() == {"detail": detail}


def test_a_failed_check_keeps_fastapis_own_answer():
    response = post(**REQUEST | {"state_code": "ZZ"})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["input"] == "ZZ"
