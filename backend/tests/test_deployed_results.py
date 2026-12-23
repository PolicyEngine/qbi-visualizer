"""Made-up households give the results the deployed server gave on 2026-12-23.

These need the versions in modal_requirements.txt, which are the ones it runs.
"""

import json
from importlib.metadata import version
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

CASES = json.loads(Path(__file__).with_name("deployed_results.json").read_text())


def test_the_model_is_the_deployed_one():
    assert version("policyengine-us") == "1.669.0"
    assert version("policyengine-core") == "3.25.2"


@pytest.mark.parametrize("case", CASES)
def test_results_match_the_deployed_server(case):
    # The address makes this a visitor of its own, so other tests' requests
    # don't count towards its rate limit.
    answer = TestClient(app).post(
        "/api/qbi/calculate",
        json=case["request"],
        headers={"x-forwarded-for": "deployed-results"},
    )
    assert answer.status_code == 200
    result = answer.json()
    assert result.keys() == case["response"].keys()
    for name, expected in case["response"].items():
        if isinstance(expected, dict):
            expected = pytest.approx(expected, rel=1e-6, abs=0.011)
        assert result[name] == expected, name
