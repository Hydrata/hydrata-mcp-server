"""TASK-4818: the agent tool rounds with the same rule as the screen, the server and the download (half up on the
shortest decimal form). Driven from the shared case table, a copy of hydrata's fixtures/peak_rounding_cases.json."""

import json
from pathlib import Path

import pytest

DATA = Path(__file__).parent / "data" / "peak_rounding_cases.json"
HYDRATA = Path("/opt/hydrata/apps/gn_anuga/tests/fixtures/peak_rounding_cases.json")
CASES = json.loads(DATA.read_text())


@pytest.fixture
def round_half_up(_server):
    import hydrata_mcp.flow_estimates as fe

    return fe.round_half_up


def test_the_case_table_equals_hydratas_where_the_hydrata_clone_is_present():
    if HYDRATA.exists():
        assert json.loads(HYDRATA.read_text()) == CASES


@pytest.mark.parametrize("x", CASES["peak_cases"], ids=lambda x: f"{x['c']}-{x['i']}-{x['a']}")
def test_shown_inputs_match_the_shared_table(x, round_half_up):
    assert float(round_half_up(x["c"], 2)) == x["shown_c"]
    assert float(round_half_up(x["i"], 1)) == x["shown_i"]
    assert float(round_half_up(x["a"], 2)) == x["shown_a"]


def test_the_80_005_case_is_80_01_not_80_00(round_half_up):
    assert any(x["a"] == 80.005 for x in CASES["peak_cases"])
    assert float(round_half_up(80.005, 2)) == 80.01
    assert float(round_half_up(100.005, 2)) == 100.01
    assert float(round_half_up(0.345, 2)) == 0.35
