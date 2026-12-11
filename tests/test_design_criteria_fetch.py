"""TASK-5107 (epic 5142 W1; D1, D2): an agent asks for the ARR Data Hub fetch (fetch_design_data) and reads whether the record is there, its date,
its storm losses and whether the engineer acknowledged it (get_design_criteria `design_data`). The doc shapes are hydrata's own
(``hydrology.datahub_history.status_doc``, recorded from the tests of the route, the Towradgi page trimmed)."""

import json

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

P = f"{BASE}/projects/42"
CRITERIA = f"{P}/design-criteria/"
FETCH = f"{P}/design-data/fetch/"

RECORD = {
    "id": 9,
    "fetched_at": "2026-12-11T09:00:00+00:00",
    "point": {"lat": -34.38, "lon": 150.9},
    "source": "ARR Data Hub",
    "grade": "B",
    "datahub_version": "2016_v1",
    "licence": "CC BY 4.0",
    "attribution": "Australian Rainfall and Runoff Data Hub",
    "region": {"division": "South East Coast (NSW)", "river_number": "14", "river_name": "Wollongong Coast"},
    "losses": {
        "basis": "storm",
        "rows": [{"aep_pct": 1.0, "initial_loss_mm": 30.0, "continuing_loss_mm_h": 1.0}],
        "version": "2026_v1",
        "not_for_direct_use_in_urban_areas": True,
        "note": "Storm losses as the Data Hub gives them; no burst loss is worked out here.",
    },
    "temporal_patterns": {
        "code": "SSmainland",
        "label": "Southern Slopes",
        "version": "2016_v2",
        "durations_min": [60],
    },
    "asked_by": {"kind": "automatic"},
    "point_basis": "confirmed_sub_catchments",
    "acknowledged": False,
    "acknowledged_at": None,
    "acknowledged_by": None,
}
FAILED = {
    "when": "2026-12-11T08:00:00+00:00",
    "ok": False,
    "asked_by": {"kind": "agent", "agent": "Hydro agent (hk_ab12)"},
    "point": {"lat": -34.38, "lon": 150.9},
    "record": None,
    "error": {
        "code": "arr_datahub_out_of_coverage",
        "params": {},
        "detail": "the Data Hub has no ARF parameters for this point",
    },
    "sentence": "could not fetch the ARR Data Hub record",
}


def _criteria(design_data):
    return {
        "minor_aep_pct": 10,
        "major_aep_pct": 1,
        "tc_formula": None,
        "rainfall_table": None,
        "warnings": [],
        "design_data": design_data,
    }


@pytest.fixture
def _server(env_vars):
    return reload_server()


@respx.mock
async def test_fetch_design_data_asks_hydrata_and_says_the_engineer_acknowledges(_server):
    route = respx.post(FETCH).mock(
        return_value=httpx.Response(202, json={"state": "started", "point": {"lat": -34.38, "lon": 150.9}, "next": "x"})
    )
    data = _tool_json(await _call_as_caller(_server, "fetch_design_data", {"project_id": 42}))
    assert route.called and data["outcome"] == "started" and data["http_status"] == 202
    assert data["point"] == {"lat": -34.38, "lon": 150.9} and "-34.38, 150.9" in data["say_to_user"]
    assert "Only the engineer acknowledges" in data["rule"] and "Project History" in data["say_to_user"]


@respx.mock
async def test_fetch_design_data_says_when_one_is_already_running(_server):
    respx.post(FETCH).mock(return_value=httpx.Response(202, json={"state": "running", "point": None}))
    data = _tool_json(await _call_as_caller(_server, "fetch_design_data", {"project_id": 42}))
    assert data["outcome"] == "already_running" and data["say_to_user"].startswith("A fetch of")


@respx.mock
async def test_fetch_design_data_relays_a_refusal_by_name(_server):
    refusal = {
        "code": "datahub_no_point",
        "params": {},
        "detail": "The project has no confirmed sub-catchments.",
        "error_code": "DATAHUB_NO_POINT",
    }
    respx.post(FETCH).mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(await _call_as_caller(_server, "fetch_design_data", {"project_id": 42}))
    assert data["outcome"] == "refused" and data["code"] == "datahub_no_point" and data["http_status"] == 409
    assert "confirmed sub-catchments" in data["say_to_user"]


@respx.mock
async def test_fetch_design_data_with_a_viewer_key_is_refused_not_hidden(_server):
    respx.post(FETCH).mock(
        return_value=httpx.Response(
            403,
            json={"code": "role_too_low", "params": {}, "detail": "Only a contributor.", "error_code": "ROLE_TOO_LOW"},
        )
    )
    data = _tool_json(await _call_as_caller(_server, "fetch_design_data", {"project_id": 42}))
    assert data["outcome"] == "refused" and data["code"] == "role_too_low"


@respx.mock
async def test_design_criteria_fetch_fields_say_present_date_losses_and_acknowledged(_server):
    doc = _criteria(
        {
            "present": True,
            "record": RECORD,
            "fetching": False,
            "fetch_point": {"lat": -34.38, "lon": 150.9},
            "last_fetch": None,
            "fetches": [],
        }
    )
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=doc))
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_server, "get_design_criteria", {"project_id": 42}))
    dd = data["design_data"]
    assert dd["present"] is True and dd["record"]["fetched_at"] == "2026-12-11T09:00:00+00:00"
    assert dd["record"]["storm_losses"]["rows"][0]["initial_loss_mm"] == 30.0
    assert dd["record"]["storm_losses"]["not_for_direct_use_in_urban_areas"] is True
    assert dd["record"]["acknowledged"] is False and dd["record"]["acknowledged_by"] is None
    assert "waiting for the engineer to acknowledge it" in data["say_to_user"]
    assert (
        "by_duration" not in json.dumps(data) and len(json.dumps(data)) < 6000
    )  # the 720 patterns are not in the read


@respx.mock
async def test_design_criteria_fetch_fields_when_acknowledged_and_when_a_fetch_failed(_server):
    acked = {**RECORD, "acknowledged": True, "acknowledged_at": "2026-12-11T10:00:00+00:00", "acknowledged_by": "dave"}
    respx.get(CRITERIA).mock(
        return_value=httpx.Response(
            200,
            json=_criteria(
                {
                    "present": True,
                    "record": acked,
                    "fetching": False,
                    "fetch_point": None,
                    "last_fetch": FAILED,
                    "fetches": [FAILED],
                }
            ),
        )
    )
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_server, "get_design_criteria", {"project_id": 42}))
    dd = data["design_data"]
    assert dd["record"]["acknowledged"] is True and dd["record"]["acknowledged_by"] == "dave"
    assert dd["last_fetch"]["ok"] is False and dd["last_fetch"]["error"]["code"] == "arr_datahub_out_of_coverage"
    assert dd["last_fetch"]["asked_by"] == "agent"
    assert "acknowledged" in data["say_to_user"]


@respx.mock
async def test_design_criteria_fetch_fields_with_no_record_point_at_the_tool(_server):
    respx.get(CRITERIA).mock(
        return_value=httpx.Response(
            200,
            json=_criteria(
                {
                    "present": False,
                    "record": None,
                    "fetching": True,
                    "fetch_point": None,
                    "last_fetch": None,
                    "fetches": [],
                }
            ),
        )
    )
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_server, "get_design_criteria", {"project_id": 42}))
    assert (
        data["design_data"]["present"] is False
        and data["design_data"]["fetching"] is True
        and "record" not in data["design_data"]
    )
    assert "fetch_design_data" in data["say_to_user"]


@respx.mock
async def test_design_criteria_fetch_an_older_hydrata_without_design_data_reads_as_none(_server):
    respx.get(CRITERIA).mock(
        return_value=httpx.Response(200, json={"minor_aep_pct": 10, "major_aep_pct": 1, "warnings": []})
    )
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_server, "get_design_criteria", {"project_id": 42}))
    assert data["design_data"]["present"] is False


@respx.mock
async def test_the_missing_patterns_refusal_names_the_tool_that_fetches_them(_server):
    refusal = {
        "code": "temporal_patterns_missing",
        "params": {"fetch": "started"},
        "detail": "Not fetched yet.",
        "error_code": "TEMPORAL_PATTERNS_MISSING",
    }
    respx.post(f"{P}/hms-runs/preview/").mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server, "preview_hydrograph_run", {"project_id": 42, "aep_pcts": [1], "durations_min": [60]}
        )
    )
    assert "fetch_design_data" in data["next_step"]
