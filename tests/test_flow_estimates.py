"""TASK-4716 (epic 4674 W8.5): get_flow_estimates reads a set's flows and tells the agent to show the table, never to
choose a formula or a coefficient."""

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

FLOWS = f"{BASE}/projects/42/sub-catchments/7/flows/"
FP = "b" * 64
ROW = {
    "kind": "sub_catchment",
    "id": 1,
    "uid": "u1",
    "name": "CH0+235-01A",
    "area_ha": 33.66,
    "drains_to": 10,
    "typed": {"tc_min": True, "runoff_c": False},
    "inputs": {"length_m": 944.4, "slope": 0.0143, "equal_area_slope": 0.0126, "centroid_length_m": 400.0, "ct": None},
    "formula": "bransby_williams",
    "tc_min": 20.0,
    "duration_min": 20.0,
    "tc": {"bransby_williams": {"tc_min": 31.234}, "kirpich": {"tc_min": 12.08}},
    "peaks": {
        "minor": {
            "c": 0.5,
            "intensity_mm_h": 102.0,
            "rows": [{"duration_min": 20, "intensity_mm_h": 102}],
            "q_m3s": 4.77,
            "shown": {"c": 0.5, "intensity_mm_h": 102.0, "area_ha": 30.0, "q_m3s": 4.77},
            "sentence": None,
        },
        "major": {
            "c": 0.7,
            "intensity_mm_h": 174.0,
            "rows": [{"duration_min": 20, "intensity_mm_h": 174}],
            "q_m3s": 11.39,
            "shown": {"c": 0.7, "intensity_mm_h": 174.0, "area_ha": 30.0, "q_m3s": 11.39},
            "sentence": None,
        },
    },
    "out_of_range": None,
}
DOC = {
    "ready": True,
    "blockers": [],
    "version": 2,
    "criteria": {"tc_formula": "bransby_williams", "tc_formula_name": "Bransby Williams", "min_tc_min": 5.0},
    "storms": [
        {"storm": "minor", "aep_pct": 10.0, "column_yr": 9.49},
        {"storm": "major", "aep_pct": 1.0, "column_yr": 99.5},
    ],
    "formulas": [
        {"value": "bransby_williams", "name": "Bransby Williams", "canonical": True},
        {"value": "kirpich", "name": "Kirpich", "canonical": False},
    ],
    "sub_catchments": [ROW],
    "nodes": [{**ROW, "kind": "total_catchment", "id": 10, "sub_count": 1, "figure": {"minor": 4.77, "major": 11.4}}],
    "diversions": [],
    "method_warnings": [
        {
            "code": "rational_area",
            "row": ["total_catchment", 10],
            "name": "CH0+100",
            "params": {"value_ha": 90.0, "limit_ha": 80.0},
        }
    ],
    "warnings": [
        {
            "code": "out_of_range",
            "sentence": "3 outside the stated range of Kirpich",
            "fingerprint": FP,
            "dismissed": None,
        }
    ],
}


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _mock_project(base_map=77):
    respx.get(url__regex=r".*/projects/42/?$").mock(return_value=httpx.Response(200, json={"base_map": base_map}))


@respx.mock
async def test_flow_estimates_reads_peaks_formulas_inputs_and_typed_marks(_server):
    _mock_project()
    route = respx.get(FLOWS).mock(return_value=httpx.Response(200, json=DOC))
    data = _tool_json(await _call_as_caller(_server, "get_flow_estimates", {"project_id": 42, "sub_catchments_id": 7}))
    assert route.called and route.calls[0].request.method == "GET"
    [row] = data["sub_catchments"]
    assert row["tc_min"] == 20.0 and row["typed"] == {"tc_min": True, "runoff_c": False}
    assert row["tc_by_formula"] == {"bransby_williams": 31.2, "kirpich": 12.1}
    assert row["peaks"]["major"] == {
        "q_m3s": 11.39,  # TASK-4818: the server's rounded peak, never a 3-figure cut of it
        "c": 0.7,
        "intensity_mm_h": 174.0,
        "rainfall_rows": [{"duration_min": 20, "intensity_mm_h": 174}],
        "no_flow": None,
    }
    assert row["inputs"]["length_m"] == 944.4
    assert data["nodes"][0]["figure"] == {"minor": 4.77, "major": 11.4}
    # TASK-4820: the method-limit warnings pass through as a code and parameters
    assert data["method_warnings"] == [
        {
            "code": "rational_area",
            "piece": "CH0+100",
            "row": ["total_catchment", 10],
            "params": {"value_ha": 90.0, "limit_ha": 80.0},
        }
    ]
    [warning] = data["warnings"]
    assert (warning["subject_type"], warning["subject_id"], warning["fingerprint"]) == ("flow_estimates", 7, FP)
    assert "Never choose a time of concentration formula" in data["rule"]
    assert "Bransby Williams" in data["say_to_user"] and "the person chooses" in data["say_to_user"]


@respx.mock
async def test_flow_estimates_says_what_to_set_first_when_not_ready(_server):
    _mock_project()
    doc = {
        **DOC,
        "ready": False,
        "sub_catchments": [
            {
                "kind": "sub_catchment",
                "id": 1,
                "name": "A",
                "area_ha": 3.0,
                "typed": {"tc_min": False, "runoff_c": False},
            }
        ],
        "nodes": [],
        "warnings": [],
        "blockers": [
            {"code": "no_formula", "sentence": "Set the time of concentration formula", "place": "design_criteria"}
        ],
    }
    respx.get(FLOWS).mock(return_value=httpx.Response(200, json=doc))
    data = _tool_json(await _call_as_caller(_server, "get_flow_estimates", {"project_id": 42, "sub_catchments_id": 7}))
    assert data["ready"] is False and "peaks" not in data["sub_catchments"][0]
    assert "Set the time of concentration formula" in data["to_set_first"][0]
    assert "No flows yet" in data["say_to_user"]


@respx.mock
async def test_flow_estimates_reads_a_version_when_asked(_server):
    _mock_project()
    route = respx.get(FLOWS).mock(return_value=httpx.Response(200, json=DOC))
    await _call_as_caller(_server, "get_flow_estimates", {"project_id": 42, "sub_catchments_id": 7, "version": 1})
    assert route.calls[0].request.url.params["version"] == "1"


@respx.mock
async def test_flow_estimates_reads_a_page_of_each_table_and_says_where_the_next_starts(_server):
    # TASK-4819: a set of thousands of pieces is read a page at a time: each table by its own request
    _mock_project()
    pages = {
        "sub_catchments": {
            **DOC,
            "nodes": [],
            "paging": {"section": "sub_catchments", "offset": 200, "limit": 100, "total": 5000, "next_offset": 300},
        },
        "nodes": {
            **DOC,
            "sub_catchments": [],
            "paging": {"section": "nodes", "offset": 200, "limit": 100, "total": 250, "next_offset": None},
        },
    }
    route = respx.get(FLOWS).mock(side_effect=lambda r: httpx.Response(200, json=pages[r.url.params["section"]]))
    data = _tool_json(
        await _call_as_caller(
            _server, "get_flow_estimates", {"project_id": 42, "sub_catchments_id": 7, "offset": 200, "limit": 100}
        )
    )
    sent = [dict(c.request.url.params) for c in route.calls]
    assert sent == [
        {"offset": "200", "limit": "100", "section": "sub_catchments"},
        {"offset": "200", "limit": "100", "section": "nodes"},
    ]
    assert data["paging"]["sub_catchments"]["next_offset"] == 300 and data["paging"]["sub_catchments"]["total"] == 5000
    assert data["paging"]["nodes"]["next_offset"] is None
    assert len(data["sub_catchments"]) == 1 and len(data["nodes"]) == 1


async def test_flow_estimates_no_tool_types_a_value_or_changes_the_criteria(_server):
    from pathlib import Path

    import hydrata_mcp

    sources = " ".join(p.read_text() for p in Path(hydrata_mcp.__file__).parent.glob("*.py"))
    assert "typed-values/" not in sources
    names = {t.name for t in await _server.mcp.list_tools()}
    assert "get_flow_estimates" in names
    assert not any(n.startswith(("set_", "type_", "write_")) and "flow" in n for n in names)


@respx.mock
async def test_flow_estimates_serves_the_rounded_up_tc_with_what_was_calculated(_server):
    """TASK-4928: a raised row serves tc_min = the minimum plus tc_calc_min and tc_raised; an unraised row neither."""
    _mock_project()
    raised = {
        **ROW,
        "tc_min": 5.0,
        "duration_min": 5.0,
        "tc_calc_min": 3.21,
        "tc_raised": True,
        "tc": {"kirpich": {"tc_min": 5.0, "tc_calc_min": 3.21, "tc_raised": True}},
        "out_of_range": None,
    }
    doc = {**DOC, "sub_catchments": [raised, ROW], "nodes": []}
    respx.get(FLOWS).mock(return_value=httpx.Response(200, json=doc))
    data = _tool_json(await _call_as_caller(_server, "get_flow_estimates", {"project_id": 42, "sub_catchments_id": 7}))
    up, plain = data["sub_catchments"]
    assert (up["tc_min"], up["duration_min"], up["tc_calc_min"], up["tc_raised"]) == (5.0, 5.0, 3.21, True)
    assert up["tc_by_formula"] == {"kirpich": 5.0}
    assert "tc_calc_min" not in plain and "tc_raised" not in plain
