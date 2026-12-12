"""TASK-4849 (epic 4814 W5.5, D16, H6): an agent reads the hydrograph settings, the run history and one run, previews and
requests a run, and proposes a value; only a person accepts. Recorded shapes are the live replies of the hydrograph API
(project 1, network 1, runs 4 and 10), trimmed, and audited against the code that builds them (hydrology.hydrograph_settings
settings_doc / value_doc / proposal_doc / role_doc, hydrology.hydrograph_runs run_doc / results_doc / what_it_was / preview,
hydrology.hms.ensemble.summarise, gn_anuga.api_hms refusals). The API's own sentences ('what.sentence', 'formula') are NOT relied on:
the fixtures keep the old wording ('storms') on purpose, and the replies are built from the machine keys."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_error_text, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

NET = f"{BASE}/projects/42/sub-catchments/1"
SETTINGS = f"{NET}/hydrograph-settings/"
PROPOSALS = f"{NET}/hydrograph-proposals/"
RUNS = f"{BASE}/projects/42/hms-runs/"
PREVIEW = f"{RUNS}preview/"
SRC = Path(__file__).resolve().parent.parent / "hydrata_mcp"

ENGINE = {"name": "HEC-HMS", "model_version": "4.14", "image_digest": "sha256:e1ac", "backend": "batch"}
UNACCEPTED = [
    {"name": "", "what": "reach_routing", "value": 0.167, "method": "lag", "element": "R2"},
    {"name": "", "what": "reach_routing", "value": 3.477, "method": "lag", "element": "R3"},
]
YOU_AGENT = {
    "role": "owner",
    "agent": True,
    "can_edit": False,
    "can_propose": True,
    "can_accept": False,
    "reason_edit": "Agents propose a value; a person edits it.",
    "reason_accept": "Agents propose; only a person accepts, reverts or rejects (D16).",
}
REACH = {
    "key": "reach:R2",
    "acceptable": True,
    "accepted": None,
    "changed": None,
    "proposal": None,
    "state": "not_accepted",
    "label": "Reach R2",
    "name": None,
    "method": "lag",
    "methods": ["lag", "muskingum_cunge"],
    "element": {"from": "J2", "to": "J1"},
    "lag_note": "Lag = length / flood wave speed. It is worked out, not typed: change the length or the speed.",
    "other_method_fields": {
        "slope": {
            "value": 0.01,
            "unit": "m/m",
            "source": "default",
            "default": {"value": 0.01, "source": "the terrain as supplied (fall over length)"},
        }
    },
    "fields": {
        "length": {
            "value": 10.0,
            "unit": "m",
            "source": "default",
            "default": {"value": 10.0, "source": "the line (stored reach length)"},
        },
        "speed": {
            "value": 1.0,
            "unit": "m/s",
            "source": "default",
            "default": {"value": 1.0, "source": "decision D23"},
        },
        "lag_min": {
            "value": 0.167,
            "unit": "min",
            "source": "default",
            "default": {"value": 0.167, "source": "length over the flood wave speed; worked out, not typed"},
            "read_only": True,
            "derived_from": ["length", "speed"],
        },
    },
}
PROPOSED_REACH = {
    **REACH,
    "key": "reach:R3",
    "label": "Reach R3",
    "state": "proposed",
    "proposal": {
        "id": 5,
        "key": "reach:R3",
        "status": "proposed",
        "value": {"speed": 2.0},
        "from": {"speed": 1.0},
        "basis": "Measured 2 m/s in the 1998 flood",
        "proposed_by": {"agent": "claude (hk_ab12)", "key_owner": {"id": 9, "name": "Dana"}},
        "proposed_at": "2026-12-05T01:00:00+00:00",
        "edited_after": False,
        "decided_by": None,
        "decided_at": None,
        "needs_own_accept": False,
        "needs_own_accept_reason": None,
    },
}
SETTINGS_DOC = {
    "network": 1,
    "project": 42,
    "version": 1,
    "you": YOU_AGENT,
    "methods": {
        "transform": {
            "key": "transform",
            "acceptable": False,
            "accepted": None,
            "changed": None,
            "proposal": None,
            "choices": ["clark", "snyder"],
            "state": "set",
            "label": "Transform",
            "value": "clark",
            "unit": "",
            "source": "default",
            "default": {"value": "clark", "source": "the default method (W5.1)"},
        },
        "reach_speed_m_s": {
            "key": "reach_speed_m_s",
            "state": "set",
            "label": "Flood wave speed",
            "value": 1.0,
            "unit": "m/s",
            "source": "default",
            "default": {"value": 1.0, "source": "decision D23: 1 m/s unless stated"},
        },
    },
    "snyder": {
        "key": "snyder",
        "acceptable": True,
        "accepted": None,
        "changed": None,
        "proposal": None,
        "state": "not_accepted",
        "label": "Snyder Ct and Cp",
        "applies": False,
        "warnings": [],
        "fields": {
            "ct": {
                "value": None,
                "unit": "",
                "source": "default",
                "default": {"value": None, "source": "the design criteria"},
            },
            "cp": {
                "value": None,
                "unit": "",
                "source": "default",
                "default": {"value": None, "source": "no default: enter it with its basis"},
            },
        },
    },
    "reaches": [REACH, PROPOSED_REACH],
    "diversions": [],
    "proposals": [PROPOSED_REACH["proposal"]],
    "accepted": [],
    "unaccepted": ["reach:R2", "reach:R3"],
    "land_use": {"note": "Land-use values are accepted on the land-use panel (land-use/accept/)."},
    "used_by_a_run": {"transform": "clark"},
}


def _ensemble_run(**over):
    cell = {"n": 10, "max": 24.697061, "min": 20.901118, "statistic": 22.9756399, "design_pattern": 9}
    outlet = {**cell, "statistic": 22.9756399}
    run = {
        "id": 10,
        "status": "succeeded",
        "backend": "batch",
        "model_version": "4.14",
        "image_digest": "sha256:e1ac",
        "job_id": "job-1",
        "timings": {"runner_s": 4.27},
        "created_at": "2026-12-05T06:38:44.954721+00:00",
        "started_at": "2026-12-05T06:38:44.957901+00:00",
        "finished_at": "2026-12-05T06:40:18.396862+00:00",
        "error": None,
        "network": 1,
        "network_version": 1,
        "what": {
            "kind": "ensemble",
            "aep_pct": 1,
            "window": "rare",
            "durations_min": [60],
            "patterns_per_duration": 10,
            "storms": 10,
            "sentence": "1 % AEP, 1 duration x 10 patterns = 10 storms",  # the API's old wording: never passed on
        },
        "asked_by": {"kind": "person", "user": {"id": 9, "name": "Dana"}, "agent": None, "sentence": "Dana"},
        "engine": ENGINE,
        "draft": True,
        "unaccepted": UNACCEPTED,
        "retry_of": None,
        "statistic": "mean",
        "statistic_choices": ["mean", "median"],
        "out_of_date": False,
        "out_of_date_reason": None,
        "can_try_again": False,
        "results": {
            "schema": "1",
            "reference_utc": "2031-03-15T12:00:00+00:00",
            "methods": {"loss": "il_cl", "transform": "clark"},
            "warnings": [],
            "provenance": {"reaches": {"R2": {"method": "Lag", "lag_min": "the reach length / 1.0 m/s"}}},
            "points": {},
            "ensemble": {
                "statistic": "mean",
                "summary": {
                    "60": {
                        "complete": True,
                        "patterns": 10,
                        "succeeded": 10,
                        "failed": [],
                        "excluded_locations": [],
                        "locations": {"J1": cell, "Outlet": outlet},
                    }
                },
                "critical": {
                    "J1": {"statistic": 22.9756399, "duration_min": 60, "design_pattern": 9},
                    "Outlet": {"statistic": 22.9756399, "duration_min": 60, "design_pattern": 9},
                },
                "edge_critical": [],  # one duration: nothing to be edge of (summarise needs two durations run)
                "excluded_durations": [],
                "patterns_needed": 10,
                "design": {
                    loc: {
                        "series": {
                            "peak": 23.1,
                            "units": "M3/S",
                            "values": [0.0, 1.0, 23.1],
                            "volume": 148651.5,
                            "step_min": 5.0,
                            "start_utc": "2031-03-15T12:00:00+00:00",
                            "time_of_peak": "2031-03-15T13:40:00+00:00",
                        },
                        "statistic": 22.9756399,
                        "duration_min": 60,
                        "design_pattern": 9,
                    }
                    for loc in ("J1", "Outlet")
                },
                "storms": [
                    {
                        "ok": True,
                        "pattern": 1,
                        "duration_min": 60,
                        "locations": {"J1": {"kind": "junction", "peak": 24.4}},
                    }
                ]
                * 10,
                "failed_storms": [],
                "excluded_locations": {},
            },
        },
    }
    return {**run, **over}


def _single_run():
    return _ensemble_run(
        id=4,
        what={"kind": "storm", "step_min": 5, "storms": 1, "total_depth_mm": 92, "sentence": "one storm"},
        draft=False,
        unaccepted=[],
        statistic=None,
        statistic_choices=[],
        results={
            "schema": "1",
            "reference_utc": "2026-12-05T00:00:00+00:00",
            "methods": {},
            "warnings": [],
            "provenance": {},
            "points": {
                "J1": {
                    "kind": "junction",
                    "name": "Outlet",
                    "peak": 39.132666,
                    "units": "M3/S",
                    "values": [0.0, 39.13, 1.0],
                    "volume": 1.5e5,
                    "volume_units": "M3",
                    "step_min": 5,
                    "start_utc": "2026-12-05T00:00:00+00:00",
                    "time_of_peak": "2026-12-05T00:50:00+00:00",
                }
            },
        },
    )


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _body(route):
    return json.loads(route.calls[0].request.content)


@respx.mock
async def test_settings_every_value_with_unit_source_accepted_state_and_open_proposals(_server):
    route = respx.get(SETTINGS).mock(return_value=httpx.Response(200, json=SETTINGS_DOC))
    data = _tool_json(
        await _call_as_caller(_server, "get_hydrograph_settings", {"project_id": 42, "sub_catchments_id": 1})
    )
    assert route.called and route.calls[0].request.method == "GET"
    r2 = data["reaches"][0]
    assert r2["fields"]["speed"]["unit"] == "m/s" and r2["fields"]["speed"]["source"] == "default"
    assert r2["fields"]["lag_min"]["default"]["source"].endswith("worked out, not typed")
    assert r2["state"] == "not_accepted" and data["methods"]["transform"]["default"]["source"]
    assert data["unaccepted"] == ["reach:R2", "reach:R3"] and data["accepted"] == []
    [proposal] = data["open_proposals"]
    assert proposal["key"] == "reach:R3" and proposal["basis"] == "Measured 2 m/s in the 1998 flood"
    assert "2 not accepted" in data["say_to_user"] and "1 open proposal" in data["say_to_user"]
    assert "only a person accepts" in data["say_to_user"]


@respx.mock
async def test_settings_passes_the_version(_server):
    route = respx.get(SETTINGS).mock(return_value=httpx.Response(200, json=SETTINGS_DOC))
    await _call_as_caller(_server, "get_hydrograph_settings", {"project_id": 42, "sub_catchments_id": 1, "version": 3})
    assert route.calls[0].request.url.params["version"] == "3"


@respx.mock
async def test_propose_sends_key_value_and_basis_and_says_a_person_must_accept(_server):
    made = {**PROPOSED_REACH["proposal"], "id": 6, "status": "proposed"}
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json=made))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {
                "project_id": 42,
                "sub_catchments_id": 1,
                "key": "reach:R3",
                "value": {"speed": 2.0},
                "basis": "Measured 2 m/s in the 1998 flood",
            },
        )
    )
    assert _body(route) == {"key": "reach:R3", "value": {"speed": 2.0}, "basis": "Measured 2 m/s in the 1998 flood"}
    assert data["outcome"] == "proposed" and data["status"] == "waiting" and data["proposal"]["id"] == 6
    assert "A person must accept it in Hydrata" in data["say_to_user"]
    assert "cannot accept" in data["rule"]


@respx.mock
async def test_propose_says_the_reach_by_its_name_and_never_by_its_key(_server):
    """TASK-5148 (D15): the sentence a person reads names the reach; the key reach:R3 is only what is sent."""
    made = {
        **PROPOSED_REACH["proposal"],
        "id": 6,
        "status": "proposed",
        "key": "reach:R3",
        "element_name": "CH0+100-03A-R",
    }
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json=made))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {
                "project_id": 42,
                "sub_catchments_id": 1,
                "key": "reach:R3",
                "value": {"speed": 2.0},
                "basis": "Measured 2 m/s",
            },
        )
    )
    assert _body(route)["key"] == "reach:R3"
    assert "CH0+100-03A-R" in data["say_to_user"] and "R3" not in data["say_to_user"]


@respx.mock
async def test_propose_without_a_basis_is_refused_before_anything_is_sent(_server):
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json={}))
    for basis in ("", "   "):
        result = await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {"project_id": 42, "sub_catchments_id": 1, "key": "snyder", "value": {"ct": 1.5}, "basis": basis},
        )
        assert result["isError"] is True and "basis" in _tool_error_text(result)
    assert not route.called


@respx.mock
async def test_propose_relays_the_apis_refusal_by_name(_server):
    refusal = {
        "code": "method_unknown",
        "params": {"value": "zzz", "allowed": ["clark", "snyder"]},
        "detail": "'zzz' is not written for transform.",
        "error_code": "METHOD_UNKNOWN",
    }
    respx.post(PROPOSALS).mock(return_value=httpx.Response(400, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {"project_id": 42, "sub_catchments_id": 1, "key": "transform", "value": "zzz", "basis": "because"},
        )
    )
    assert data["outcome"] == "refused" and data["error_code"] == "METHOD_UNKNOWN"
    assert data["params"]["allowed"] == ["clark", "snyder"] and "cannot accept" in data["rule"]
    assert "Nothing changed" in data["say_to_user"]


async def test_there_is_no_tool_an_agent_can_accept_with(_server):
    names = {t.name for t in await _server.mcp.list_tools()}
    banned = [n for n in names if "hydrograph" in n and any(w in n for w in ("accept", "revert", "reject", "approve"))]
    assert banned == []
    src = (SRC / "hydrographs.py").read_text()
    assert "/accept/" not in src and "/revert/" not in src and "/reject/" not in src


@respx.mock
async def test_run_history_lists_each_run_with_who_asked_status_and_the_engine_line(_server):
    failed = _ensemble_run(
        id=11,
        status="failed",
        results=None,
        error={"code": "run_failed", "params": {}, "detail": "The model run failed."},
        asked_by={"kind": "agent", "user": {"id": 9, "name": "Dana"}, "agent": "claude (hk_ab12)", "sentence": "x"},
    )
    route = respx.get(RUNS).mock(
        return_value=httpx.Response(200, json={"project": 42, "you": YOU_AGENT, "runs": [failed, _ensemble_run()]})
    )
    data = _tool_json(
        await _call_as_caller(_server, "list_hydrograph_runs", {"project_id": 42, "sub_catchments_id": 1})
    )
    assert route.calls[0].request.url.params["network"] == "1"
    first, second = data["runs"]
    assert first["id"] == 11 and first["status"] == "failed" and first["error"]["code"] == "run_failed"
    assert first["asked_by"]["kind"] == "agent" and first["asked_by"]["agent"] == "claude (hk_ab12)"
    assert (
        second["what"] == "1% AEP, 1 duration x 10 patterns = 10 events"
    )  # built from the machine keys, not the API's sentence
    assert second["network"] == 1 and second["network_version"] == 1 and second["can_try_again"] is False
    assert second["engine"] == "HEC-HMS 4.14" and second["draft"] is True and second["unaccepted_count"] == 2
    assert second["created_at"].endswith("+00:00")
    assert "2 hydrograph runs" in data["say_to_user"]
    assert first["can_try_again"] is False


@respx.mock
async def test_one_ensemble_run_gives_the_statistic_the_critical_duration_per_location_and_the_engine_line(_server):
    respx.get(f"{RUNS}10/").mock(return_value=httpx.Response(200, json=_ensemble_run()))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 10}))
    assert data["status"] == "succeeded" and data["draft"] is True and data["unaccepted"] == UNACCEPTED
    assert data["engine"] == {"line": "HEC-HMS 4.14", "image_digest": "sha256:e1ac", "backend": "batch"}
    ens = data["results"]["ensemble"]
    assert ens["statistic"] == "mean" and ens["critical"]["J1"] == {
        "statistic": 22.9756399,
        "duration_min": 60,
        "design_pattern": 9,
    }
    assert ens["summary"]["60"]["locations"]["J1"]["max"] == 24.697061
    assert ens["edge_critical"] == [] and ens["patterns_needed"] == 10
    assert "series" not in json.dumps(ens["design"])  # a series stays in the export, the reply keeps its peak
    assert ens["design"]["J1"]["peak"] == 23.1 and ens["design"]["J1"]["n_values"] == 3
    assert ens["design"]["J1"]["design_pattern"] == 9 and ens["design"]["J1"]["duration_min"] == 60
    say = data["say_to_user"]
    assert "Mean" in say and "J1" in say and "22.98" in say and "60 min" in say and "design pattern 9" in say
    assert say.index("Outlet 60 min 22.98") < say.index("J1 60 min")  # the Outlet is said first
    assert "storm" not in say.lower() and data["what"] == "1% AEP, 1 duration x 10 patterns = 10 events"
    assert data["rain"]["sentence"] == data["what"] and data["rain"]["storms"] == 10  # the machine key stays
    assert "a person switches it" in say.lower() or "A person switches it" in say
    assert "Draft" in say and "2 values not accepted" in say and "HEC-HMS 4.14" in say
    assert "hydrograph-csv" in data["export_note"]


@respx.mock
async def test_one_single_storm_run_gives_each_location_peak_and_time(_server):
    respx.get(f"{RUNS}4/").mock(return_value=httpx.Response(200, json=_single_run()))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 4}))
    point = data["results"]["points"]["J1"]
    assert point["peak"] == 39.132666 and point["units"] == "M3/S" and point["time_of_peak"].endswith("+00:00")
    assert point["n_values"] == 3 and "values" not in point
    assert data["draft"] is False and "ensemble" not in data["results"]
    assert (
        "39.13" in data["say_to_user"]
        and "one event" in data["say_to_user"]
        and "storm" not in data["say_to_user"].lower()
    )
    assert "Outlet" in data["say_to_user"]


@respx.mock
async def test_a_failed_run_says_why_and_that_it_can_be_tried_again_by_a_person(_server):
    failed = _ensemble_run(
        status="failed",
        results=None,
        error={"code": "run_failed", "params": {}, "detail": "The model run failed."},
        can_try_again=True,
    )
    respx.get(f"{RUNS}9/").mock(return_value=httpx.Response(200, json=failed))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 9}))
    assert data["results"] is None and data["error"]["code"] == "run_failed"
    assert "The model run failed." in data["say_to_user"]


PREVIEW_DOC = {
    "kind": "design",
    "run_count": 20,
    "aep_pcts": [1],
    "durations_min": [60, 120],
    "patterns_per_duration": 10,
    "australia": True,
    "formula": "1 AEP x 2 durations x 10 patterns = 20",
    "runs_to_create": 1,
    "cost": {"usd": 0.0, "note": "A model run has no cost to the project."},
    "storms": [{"aep_pct": 1, "duration_min": 60, "pattern": 1, "step_min": 10, "depth_mm": 50.4, "arf_factor": 1.0}],
}


@respx.mock
async def test_preview_gives_the_run_count_and_formula_at_no_cost_and_names_no_scenario_count(_server):
    route = respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=PREVIEW_DOC))
    data = _tool_json(
        await _call_as_caller(
            _server, "preview_hydrograph_run", {"project_id": 42, "aep_pcts": [1], "durations_min": [60, 120]}
        )
    )
    assert _body(route) == {"rain": {"kind": "design", "aep_pcts": [1], "durations_min": [60, 120]}}
    assert data["run_count"] == 20 and data["formula"].endswith("= 20 events") and data["cost"]["usd"] == 0.0
    assert data["flood_scenario_runs"] is None
    assert "No flood scenarios use these hydrographs yet" in data["say_to_user"]
    assert "20 events" in data["say_to_user"] and "no cost" in data["say_to_user"]
    assert data["formula"] == "1 AEP x 2 durations x 10 patterns = 20 events" and data["event_count"] == 20
    assert "storm" not in data["say_to_user"].lower() and "rule" not in data  # no accept rule on a preview


READINESS_DOC = {
    **PREVIEW_DOC,
    "run_count": None,
    "counted": False,
    "why_not_counted": {"code": "ifd_not_chosen", "params": {}, "detail": "No IFD dataset has been chosen."},
    "readiness": {
        "ready": False,
        "blocking": ["ifd_dataset"],
        "draft_if_run": True,
        "network": 7,
        "version": 2,
        "note": "A request is refused only for the blocking items listed here.",
        "items": [
            {
                "order": 1,
                "key": "ifd_dataset",
                "state": "open",
                "blocks_run": True,
                "who": "engineer",
                "where": "Design rainfall panel, Source tab",
                "say": "No IFD dataset has been chosen.",
                "refusal_code": "ifd_not_chosen",
            },
            {
                "order": 2,
                "key": "datahub_fetch",
                "state": "open",
                "blocks_run": False,
                "who": "engineer",
                "where": "Design rainfall panel, Source tab",
                "say": "Present but not acknowledged.",
                "acknowledged": False,
            },
            {
                "order": 3,
                "key": "sub_catchments",
                "state": "done",
                "blocks_run": False,
                "who": "engineer",
                "where": "Sub-catchments panel",
                "say": "Version 2 is confirmed.",
            },
            {
                "order": 5,
                "key": "land_cover",
                "state": "open",
                "blocks_run": False,
                "who": "engineer",
                "where": "Land use panel",
                "say": "66 land-use values not accepted.",
                "unaccepted_count": 66,
                "unaccepted_examples": [{"element": "S1", "field": "cn"}],
            },
        ],
    },
}


@respx.mock
async def test_preview_readiness_lists_what_is_missing_in_order_and_says_the_first_thing_to_clear(_server):
    route = respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=READINESS_DOC))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "preview_hydrograph_run",
            {"project_id": 42, "aep_pcts": [1], "durations_min": [60], "sub_catchments_id": 7},
        )
    )
    assert _body(route)["network"] == 7 and "version" not in _body(route)
    assert data["event_count"] is None and data["counted"] is False and data["ready"] is False
    assert [i["key"] for i in data["readiness"]] == ["ifd_dataset", "datahub_fetch", "sub_catchments", "land_cover"]
    assert data["readiness"][0]["blocks_run"] is True and data["readiness"][0]["who"] == "engineer"
    say = data["say_to_user"]
    assert "No IFD dataset has been chosen" in say and "Design rainfall panel" in say and "Draft" in say
    assert "Say the count" not in say and "0 events" not in say  # nothing was counted: no count to say


@respx.mock
async def test_preview_readiness_a_counted_preview_carries_the_list_and_still_says_the_count(_server):
    doc = {**PREVIEW_DOC, "counted": True, "readiness": {**READINESS_DOC["readiness"], "ready": True, "blocking": []}}
    doc["readiness"]["items"] = [dict(i, blocks_run=False) for i in doc["readiness"]["items"]]
    respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=doc))
    data = _tool_json(
        await _call_as_caller(
            _server, "preview_hydrograph_run", {"project_id": 42, "aep_pcts": [1], "durations_min": [60, 120]}
        )
    )
    assert data["ready"] is True and "20 events" in data["say_to_user"] and "Draft" in data["say_to_user"]
    assert [i["key"] for i in data["readiness"]][0] == "ifd_dataset"


@respx.mock
async def test_preview_passes_arf_only_when_given(_server):
    route = respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=PREVIEW_DOC))
    await _call_as_caller(
        _server,
        "preview_hydrograph_run",
        {"project_id": 42, "aep_pcts": [1], "durations_min": [60], "arf": {"60": 0.9}},
    )
    assert _body(route)["rain"] == {"kind": "design", "aep_pcts": [1], "durations_min": [60], "arf": {"60": 0.9}}


@respx.mock
async def test_preview_relays_a_missing_design_rainfall_by_name(_server):
    refusal = {
        "code": "temporal_patterns_missing",
        "params": {},
        "detail": "This project has none yet.",
        "error_code": "TEMPORAL_PATTERNS_MISSING",
    }
    respx.post(PREVIEW).mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server, "preview_hydrograph_run", {"project_id": 42, "aep_pcts": [1], "durations_min": [60]}
        )
    )
    assert data["outcome"] == "refused" and data["error_code"] == "TEMPORAL_PATTERNS_MISSING"
    assert (
        data["code"] == "temporal_patterns_missing" and "rule" not in data and "accept" not in json.dumps(data).lower()
    )


@respx.mock
async def test_request_a_run_shows_the_count_then_asks_and_says_it_is_credited_in_project_history(_server):
    preview = respx.post(PREVIEW).mock(
        return_value=httpx.Response(
            200, json={**PREVIEW_DOC, "run_count": 10, "formula": "1 AEP x 1 duration x 10 patterns = 10"}
        )
    )
    queued = _ensemble_run(
        id=12,
        status="queued",
        results=None,
        asked_by={"kind": "agent", "user": {"id": 9, "name": "Dana"}, "agent": "claude (hk_ab12)", "sentence": "x"},
    )
    ask = respx.post(RUNS).mock(return_value=httpx.Response(201, json=queued))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "request_hydrograph_run",
            {"project_id": 42, "sub_catchments_id": 1, "aep_pct": 1, "durations_min": [60]},
        )
    )
    assert _body(preview)["rain"]["aep_pcts"] == [1]
    assert _body(ask) == {
        "network": 1,
        "rain": {"kind": "design", "aep_pcts": [1], "durations_min": [60]},
    }  # no statistic
    assert data["outcome"] == "asked" and data["created"] is True and data["run"]["id"] == 12
    assert data["run_count"] == 10 and data["formula"].endswith("= 10 events") and data["flood_scenario_runs"] is None
    assert data["run"]["network"] == 1 and data["run"]["network_version"] == 1 and "can_try_again" in data["run"]
    say = data["say_to_user"]
    assert "Project History" in say and "Dana" in say and "claude (hk_ab12)" in say and "no cost" in say
    assert "10 events" in say and "storm" not in say.lower() and "No flood scenarios use these hydrographs yet" in say
    assert "a person switches it" in say.lower()


@respx.mock
async def test_request_a_run_that_is_already_live_says_so_and_asks_nothing_new(_server):
    respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=PREVIEW_DOC))
    respx.post(RUNS).mock(return_value=httpx.Response(200, json=_ensemble_run(status="running", results=None)))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "request_hydrograph_run",
            {"project_id": 42, "sub_catchments_id": 1, "aep_pct": 1, "durations_min": [60]},
        )
    )
    assert data["outcome"] == "already_asked" and data["created"] is False
    assert "same inputs" in data["say_to_user"] and "Nothing new was asked" in data["say_to_user"]


@respx.mock
async def test_request_stops_at_a_refused_preview_and_posts_no_run(_server):
    refusal = {
        "code": "design_rainfall_missing",
        "params": {},
        "detail": "The project has no design rainfall table in use.",
        "error_code": "DESIGN_RAINFALL_MISSING",
    }
    respx.post(PREVIEW).mock(return_value=httpx.Response(409, json=refusal))
    ask = respx.post(RUNS).mock(return_value=httpx.Response(201, json={}))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "request_hydrograph_run",
            {"project_id": 42, "sub_catchments_id": 1, "aep_pct": 1, "durations_min": [60]},
        )
    )
    assert data["outcome"] == "refused" and not ask.called


@respx.mock
async def test_request_relays_a_refusal_of_the_run_itself(_server):
    respx.post(PREVIEW).mock(return_value=httpx.Response(200, json=PREVIEW_DOC))
    refusal = {
        "code": "role_too_low",
        "params": {"role": "viewer", "needed": "contributor"},
        "detail": "Only a project contributor can do this.",
        "error_code": "ROLE_TOO_LOW",
    }
    respx.post(RUNS).mock(return_value=httpx.Response(403, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "request_hydrograph_run",
            {"project_id": 42, "sub_catchments_id": 1, "aep_pct": 1, "durations_min": [60]},
        )
    )
    assert data["outcome"] == "refused" and data["error_code"] == "ROLE_TOO_LOW"
    assert data["params"] == {"role": "viewer", "needed": "contributor"} and "rule" not in data


async def test_there_is_no_tool_that_switches_the_statistic_and_the_source_never_patches_a_run(_server):
    names = {t.name for t in await _server.mcp.list_tools()}
    assert not [n for n in names if "statistic" in n]
    src = (SRC / "hydrographs.py").read_text()
    assert "client.patch" not in src


@respx.mock
async def test_an_agents_basis_and_key_label_are_people_text_inside_the_envelope(_server):
    respx.get(SETTINGS).mock(return_value=httpx.Response(200, json=SETTINGS_DOC))
    result = await _call_as_caller(_server, "get_hydrograph_settings", {"project_id": 42, "sub_catchments_id": 1})
    text = result["content"][0]["text"]
    assert "<untrusted-data>Measured 2 m/s in the 1998 flood</untrusted-data>" in text
    assert "<untrusted-data>claude (hk_ab12)</untrusted-data>" in text


async def test_the_module_says_hec_nowhere_but_the_engine_line():
    lines = [
        ln
        for ln in (SRC / "hydrographs.py").read_text().splitlines()
        if "hec" in ln.lower().replace("check", "").replace("hecked", "")
    ]
    assert lines == []


async def test_tool_texts_use_the_glossary_words_events_not_storms_and_never_number_a_step(_server):
    mine = {
        t.name: t for t in await _server.mcp.list_tools() if "hydrograph" in t.name and t.name != "get_flow_hydrograph"
    }
    assert len(mine) == 7
    for name, tool in mine.items():
        text = f"{tool.description} {json.dumps(tool.parameters)}"
        assert "HEC" not in text.upper().replace("CHECK", ""), name
        assert "step 1" not in text.lower() and "flip" not in text.lower(), name
        assert "storm" not in text.lower(), (
            name,
            "counts inside a hydrograph run are events (glossary: Event, Hydrograph run)",
        )
    assert "person must accept" in mine["propose_hydrograph_value"].description
    assert "cannot accept" in mine["propose_hydrograph_value"].description
    assert "no flood scenarios" in mine["preview_hydrograph_run"].description.lower()
    assert (
        "arf" in mine["preview_hydrograph_run"].description.lower()
        and "pre-burst" in mine["preview_hydrograph_run"].description.lower()
    )
    assert "events" in mine["preview_hydrograph_run"].description


async def test_the_hydrograph_source_never_says_storms_in_a_sentence_it_builds():
    import ast

    tree = ast.parse((SRC / "hydrographs.py").read_text())
    docstrings = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef))
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    machine_keys = {"storm", "storms", "storm_count", "failed_storms", "storms_total"}  # the API's own names
    said = [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
        if "storm" in n.value.lower() and n.value not in machine_keys
    ]
    assert said == []


async def test_request_hydrograph_run_is_a_compute_spender_with_its_annotations(_server):
    tool = next(t for t in await _server.mcp.list_tools() if t.name == "request_hydrograph_run")
    ann = tool.annotations
    assert ann.read_only_hint is False and ann.destructive_hint is False and "model job" in ann.title


# ---------------------------------------------------------------------------
# The real shapes (audit of the recorded fixtures against the code that builds them)
# ---------------------------------------------------------------------------
EDGE_CRITICAL = [
    {"location": "J1", "duration_min": 60, "edge": "first", "durations_run": [60, 120, 180]},
    {"location": "Outlet", "duration_min": 180, "edge": "last", "durations_run": [60, 120, 180]},
]  # hydrology.hms.ensemble.summarise: a list of {location, duration_min, edge, durations_run}


@respx.mock
async def test_edge_critical_in_its_real_shape_is_told_not_crashed_on(_server):
    run = _ensemble_run()
    run["results"]["ensemble"]["edge_critical"] = EDGE_CRITICAL
    respx.get(f"{RUNS}10/").mock(return_value=httpx.Response(200, json=run))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 10}))
    assert data["results"]["ensemble"]["edge_critical"] == EDGE_CRITICAL
    say = data["say_to_user"]
    assert "J1 at 60 min (the shortest of the durations run: 60, 120, 180 min)" in say
    assert "Outlet at 180 min (the longest of the durations run: 60, 120, 180 min)" in say


@respx.mock
async def test_a_person_run_with_no_user_and_an_agent_run_say_who_asked(_server):
    anon = _ensemble_run(asked_by={"kind": "person", "user": None, "agent": None, "sentence": "a person"})
    respx.get(f"{RUNS}10/").mock(return_value=httpx.Response(200, json=anon))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 10}))
    assert "asked by a person" in data["say_to_user"]


@respx.mock
async def test_propose_takes_a_table_rule_as_a_list_of_pairs(_server):
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json=PROPOSED_REACH["proposal"]))
    result = await _call_as_caller(
        _server,
        "propose_hydrograph_value",
        {
            "project_id": 42,
            "sub_catchments_id": 1,
            "key": "diversion:D3",
            "value": {"kind": "table", "table": [[0, 0], [10, 5]]},
            "basis": "The weir table from the design report",
        },
    )
    assert not result.get("isError"), result
    assert _body(route)["value"] == {"kind": "table", "table": [[0, 0], [10, 5]]}


# ---- TASK-5146 (epic 5142, D5): the engineer chooses land cover, Tc formula and losses; the agent proposes with a basis ----------------
CHOICES = {
    "land_cover_source": {
        "key": "land_cover_source",
        "chosen": False,
        "value": None,
        "state": "not_chosen",
        "options": {"covers_the_site": True, "sources": [{"key": "dea_landcover", "name": "DEA Land Cover"}]},
    },
    "tc_formula": {
        "key": "tc_formula",
        "chosen": True,
        "value": "kirpich",
        "state": "chosen",
        "options": {"formulas": []},
    },
    "losses": {
        "key": "losses",
        "chosen": False,
        "value": None,
        "state": "not_chosen",
        "options": {
            "starting_point": {"il_mm": 27.0, "cl_mm_h": 4.5},
            "nsw_continuing_loss_factor": {"factor": 0.4, "cl_mm_h": 1.8},
        },
    },
}


@respx.mock
async def test_settings_shows_the_choices_and_says_which_the_engineer_has_not_made_land_cover_and_losses(_server):
    respx.get(SETTINGS).mock(return_value=httpx.Response(200, json={**SETTINGS_DOC, "choices": CHOICES}))
    data = _tool_json(
        await _call_as_caller(_server, "get_hydrograph_settings", {"project_id": 42, "sub_catchments_id": 1})
    )
    assert data["choices"]["losses"]["options"]["nsw_continuing_loss_factor"]["factor"] == 0.4
    assert "Not chosen by the engineer: land_cover_source, losses" in data["say_to_user"]
    assert "Never pick one for them" in data["say_to_user"]


@respx.mock
async def test_settings_says_nothing_is_open_when_the_tc_formula_land_cover_and_losses_are_all_chosen(_server):
    done = {k: {**v, "chosen": True} for k, v in CHOICES.items()}
    respx.get(SETTINGS).mock(return_value=httpx.Response(200, json={**SETTINGS_DOC, "choices": done}))
    data = _tool_json(
        await _call_as_caller(_server, "get_hydrograph_settings", {"project_id": 42, "sub_catchments_id": 1})
    )
    assert "Land cover, Tc formula and losses are chosen." in data["say_to_user"]


@respx.mock
@pytest.mark.parametrize(
    "key,value,basis",
    [
        ("land_cover_source", "dea_landcover", "Covers the site at 30 m"),
        ("tc_formula", "kirpich", "Channelised flow path, slope known"),
        ("losses", {"initial_loss_mm": 27.0, "continuing_loss_mm_h": 1.8}, "Data Hub row with the NSW 0.4 factor"),
    ],
)
async def test_propose_land_cover_tc_formula_and_losses_send_the_key_value_and_basis_and_change_nothing(
    _server, key, value, basis
):
    made = {"id": 9, "key": key, "status": "proposed", "value": value, "from": None, "basis": basis}
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json=made))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {"project_id": 42, "sub_catchments_id": 1, "key": key, "value": value, "basis": basis},
        )
    )
    assert _body(route) == {"key": key, "value": value, "basis": basis}
    assert (
        data["outcome"] == "proposed"
        and data["status"] == "waiting"
        and "Nothing has changed yet" in data["say_to_user"]
    )


@respx.mock
async def test_propose_a_tc_formula_without_a_basis_is_refused_before_anything_is_sent_and_a_refusal_is_told_by_name(
    _server,
):
    route = respx.post(PROPOSALS).mock(return_value=httpx.Response(201, json={}))
    result = await _call_as_caller(
        _server,
        "propose_hydrograph_value",
        {"project_id": 42, "sub_catchments_id": 1, "key": "tc_formula", "value": "kirpich", "basis": " "},
    )
    assert result["isError"] is True and not route.called
    refusal = {
        "code": "source_not_covering",
        "params": {"key": "nlcd_2021"},
        "detail": "That land-cover source does not cover the site.",
        "error_code": "SOURCE_NOT_COVERING",
    }
    respx.post(PROPOSALS).mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_hydrograph_value",
            {"project_id": 42, "sub_catchments_id": 1, "key": "land_cover_source", "value": "nlcd_2021", "basis": "x"},
        )
    )
    assert data["outcome"] == "refused" and data["code"] == "source_not_covering" and "cannot accept" in data["rule"]


# ---- TASK-5149 (epic 5142): propose an inflow link from a point; read one point's series; the map route ---------------------------------

LINKS = f"{BASE}/projects/42/inflow-links/"
LOCATIONS = f"{BASE}/projects/42/inflow-locations/"
PROPOSED_LINK = {
    "id": 9,
    "network": 1,
    "point": "J2",
    "point_name": "CH0+100-03A-J",
    "point_kind": "junction",
    "inflow": 3,
    "feature_id": "inf_1_north.1",
    "location_name": "North inflow",
    "status": "not_accepted",
    "accepted": False,
    "proposed_by_agent": True,
    "scenario": {"id": 5, "name": "Towradgi 1% AEP", "inflow": 3, "duration_s": 7200, "event": 12},
    "series": {"name": "1pct_60min_tp3_J2", "display_name": "1%AEP 60min TP3 CH0+100-03A-J", "run": 10, "usable": True},
    "checks": [
        {
            "id": "time_base",
            "status": "warn",
            "code": "time_base_shifted",
            "detail": "Hydrograph starts 2031-03-15T12:00:00Z · shifted +1 h",
            "params": {},
        },
        {
            "id": "run_length",
            "status": "ok",
            "code": "run_length_ok",
            "detail": "Towradgi ends later · 100 % of the volume is inside",
        },
        {"id": "counted_twice", "status": "ok", "code": "counted_once", "detail": "Nothing here is counted twice."},
        {"id": "draft", "status": "ok", "code": "accepted_inputs", "detail": "Run 10 used accepted values only."},
    ],
}


@respx.mock
async def test_propose_inflow_by_the_points_name_returns_the_four_checks_and_says_a_person_accepts_on_the_map(_server):
    route = respx.post(LINKS).mock(return_value=httpx.Response(201, json=PROPOSED_LINK))
    respx.get(f"{BASE}/projects/42/").mock(return_value=httpx.Response(200, json={"id": 42, "base_map": 7}))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_inflow_link",
            {
                "project_id": 42,
                "sub_catchments_id": 1,
                "point": "CH0+100-03A-J",
                "inflow_id": 3,
                "feature_id": "inf_1_north.1",
                "scenario_id": 5,
            },
        )
    )
    assert _body(route) == {
        "network": 1,
        "point": "CH0+100-03A-J",
        "inflow": 3,
        "feature_id": "inf_1_north.1",
        "scenario": 5,
    }
    assert data["outcome"] == "proposed" and data["status"] == "waiting" and data["link"]["id"] == 9
    assert [c["id"] for c in data["checks"]] == ["time_base", "run_length", "counted_twice", "draft"]
    assert "shifted +1 h" in data["say_to_user"] and "a person must accept it on the map" in data["say_to_user"]
    assert "Use as ANUGA inflow" in data["map_route"] and data["ui_url"].endswith("/catalogue/#/map/7?panel=hydrology")
    assert "cannot accept" in data["rule"]


CLOSING = {
    "added": True,
    "sentence": "A closing 0 row was added one step (5 min) after the last value, because the tail had fallen to 1 % of the peak "
    "(0.1 of 10 m3/s), at most 2 %.",
}


@respx.mock
async def test_propose_inflow_says_the_closing_zero_row_as_a_fact_and_says_nothing_when_none_was_added(_server):
    args = {
        "project_id": 42,
        "sub_catchments_id": 1,
        "point": "J2",
        "inflow_id": 3,
        "feature_id": "f.1",
        "scenario_id": 5,
    }
    respx.get(f"{BASE}/projects/42/").mock(return_value=httpx.Response(200, json={"id": 42, "base_map": 7}))
    closed = {**PROPOSED_LINK, "series": {**PROPOSED_LINK["series"], "closing_zero": CLOSING}}
    respx.post(LINKS).mock(return_value=httpx.Response(201, json=closed))
    data = _tool_json(await _call_as_caller(_server, "propose_inflow_link", args))
    assert CLOSING["sentence"] in data["say_to_user"] and data["series"]["closing_zero"]["added"] is True
    plain = {**PROPOSED_LINK, "series": {**PROPOSED_LINK["series"], "closing_zero": None}}
    respx.post(LINKS).mock(return_value=httpx.Response(201, json=plain))
    data = _tool_json(await _call_as_caller(_server, "propose_inflow_link", args))
    assert "closing 0 row" not in data["say_to_user"] and data["series"]["closing_zero"] is None


@respx.mock
async def test_propose_inflow_without_a_scenario_carries_the_four_checks_two_of_them_not_checked(_server):
    not_checked = [
        {
            "id": i,
            "status": "not_checked",
            "state": "not_checked",
            "reason": "no scenario given",
            "code": "not_checked",
            "detail": "x",
        }
        for i in ("time_base", "run_length")
    ]
    plain = {k: v for k, v in PROPOSED_LINK.items() if k not in ("scenario", "checks", "series")} | {
        "scenario": None,
        "series": {"unavailable": {"code": "scenario_required", "detail": "Say a scenario."}},
        "checks": [
            *not_checked,
            {"id": "counted_twice", "status": "ok", "code": "counted_once", "detail": "Nothing here is counted twice."},
            {"id": "draft", "status": "ok", "code": "accepted_inputs", "detail": "Run 10 used accepted values only."},
        ],
    }
    respx.post(LINKS).mock(return_value=httpx.Response(201, json=plain))
    respx.get(f"{BASE}/projects/42/").mock(return_value=httpx.Response(200, json={"id": 42, "base_map": 7}))
    args = {"project_id": 42, "sub_catchments_id": 1, "point": "J2", "inflow_id": 3, "feature_id": "f.1"}
    data = _tool_json(await _call_as_caller(_server, "propose_inflow_link", args))
    by_id = {c["id"]: c for c in data["checks"]}
    assert set(by_id) == {"time_base", "run_length", "counted_twice", "draft"}
    assert all(
        (by_id[i]["state"], by_id[i]["reason"]) == ("not_checked", "no scenario given")
        for i in ("time_base", "run_length")
    )


@respx.mock
async def test_propose_inflow_without_a_location_lists_the_inflow_locations_and_posts_nothing(_server):
    route = respx.post(LINKS).mock(return_value=httpx.Response(201, json=PROPOSED_LINK))
    respx.get(LOCATIONS).mock(
        return_value=httpx.Response(
            200,
            json={
                "project": 42,
                "locations": [{"inflow": 3, "feature_id": "inf_1_north.1", "name": "North inflow", "link": None}],
            },
        )
    )
    data = _tool_json(
        await _call_as_caller(
            _server, "propose_inflow_link", {"project_id": 42, "sub_catchments_id": 1, "point": "CH0+100-03A-J"}
        )
    )
    assert (
        data["outcome"] == "choose_a_location"
        and data["locations"][0]["feature_id"] == "inf_1_north.1"
        and not route.called
    )


@respx.mock
async def test_propose_inflow_on_a_draft_hydrograph_run_is_refused_by_name(_server):
    refusal = {
        "code": "draft_fetch_not_acknowledged",
        "params": {"run": 10, "draft": True},
        "detail": "Draft: run 10 stands on an ARR Data Hub fetch the engineer has not acknowledged, so it cannot feed an inflow.",
        "error_code": "DRAFT_FETCH_NOT_ACKNOWLEDGED",
    }
    respx.post(LINKS).mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(
        await _call_as_caller(
            _server,
            "propose_inflow_link",
            {"project_id": 42, "sub_catchments_id": 1, "point": "J2", "inflow_id": 3, "feature_id": "inf_1_north.1"},
        )
    )
    assert (
        data["outcome"] == "refused"
        and data["code"] == "draft_fetch_not_acknowledged"
        and "cannot feed an inflow" in json.dumps(data)
    )


SERIES_HEAD = {
    "run": 10,
    "point": "J2",
    "point_name": "CH0+100-03A-J",
    "duration_min": 60,
    "pattern": 3,
    "is_design": True,
    "units": "m3/s",
    "step_s": 300,
    "start_utc": "2031-03-15T12:00:00+00:00",
    "peak": 39.1,
    "time_of_peak": "2031-03-15T12:50:00+00:00",
    "draft": False,
    "draft_reasons": [],
}


@respx.mock
async def test_series_of_one_point_and_event_is_values_only_and_the_91_rows_fit_whole(_server):
    values = [round(i * 0.4321, 3) for i in range(91)]
    route = respx.get(f"{RUNS}10/series/").mock(
        return_value=httpx.Response(200, json={**SERIES_HEAD, "count": 91, "values": values})
    )
    result = await _call_as_caller(
        _server, "get_hydrograph_series", {"project_id": 42, "run_id": 10, "point": "CH0+100-03A-J", "duration_min": 60}
    )
    data = _tool_json(result)
    assert dict(route.calls[0].request.url.params) == {"point": "CH0+100-03A-J", "duration": "60"}
    assert (
        data["values"] == values
        and data["next_offset"] is None
        and data["step_s"] == 300
        and "91 values" in data["say_to_user"]
    )
    assert len(result["content"][0]["text"].encode()) < 20_000


@respx.mock
async def test_series_read_says_a_closing_zero_row_follows_when_linked_and_nothing_when_the_tail_is_flat_to_zero(
    _server,
):
    said = {
        "added": False,
        "sentence": "These values are as the run kept them; an inflow link made from them gets a closing 0 row added.",
    }
    respx.get(f"{RUNS}10/series/").mock(
        return_value=httpx.Response(200, json={**SERIES_HEAD, "count": 3, "values": [0, 5, 0.1], "closing_zero": said})
    )
    args = {"project_id": 42, "run_id": 10, "point": "J2", "duration_min": 60}
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_series", args))
    assert said["sentence"] in data["say_to_user"] and data["closing_zero"]["added"] is False
    respx.get(f"{RUNS}10/series/").mock(
        return_value=httpx.Response(200, json={**SERIES_HEAD, "count": 3, "values": [0, 5, 0], "closing_zero": None})
    )
    assert (
        "closing 0 row" not in _tool_json(await _call_as_caller(_server, "get_hydrograph_series", args))["say_to_user"]
    )


@respx.mock
async def test_series_size_a_long_series_comes_in_pages_each_under_20_kb(_server):
    values = [round(i * 0.123457, 3) for i in range(6000)]
    respx.get(f"{RUNS}10/series/").mock(
        return_value=httpx.Response(200, json={**SERIES_HEAD, "count": 6000, "values": values})
    )
    seen, offset = [], 0
    while offset is not None:
        result = await _call_as_caller(
            _server,
            "get_hydrograph_series",
            {"project_id": 42, "run_id": 10, "point": "J2", "duration_min": 60, "offset": offset},
        )
        assert len(result["content"][0]["text"].encode()) < 20_000
        data = _tool_json(result)
        seen += data["values"]
        offset = data["next_offset"]
        assert data["returned"] == len(data["values"]) > 0
    assert seen == values


@respx.mock
async def test_series_of_a_draft_run_says_so(_server):
    respx.get(f"{RUNS}10/series/").mock(
        return_value=httpx.Response(
            200,
            json={
                **SERIES_HEAD,
                "draft": True,
                "draft_reasons": [{"code": "losses_not_chosen"}],
                "count": 2,
                "values": [0.0, 1.0],
            },
        )
    )
    data = _tool_json(
        await _call_as_caller(
            _server, "get_hydrograph_series", {"project_id": 42, "run_id": 10, "point": "J2", "duration_min": 60}
        )
    )
    assert data["draft"] is True and "Draft run" in data["say_to_user"]


@respx.mock
async def test_get_hydrograph_run_names_the_map_route_for_an_inflow(_server):
    respx.get(f"{RUNS}10/").mock(return_value=httpx.Response(200, json=_ensemble_run()))
    respx.get(f"{BASE}/projects/42/").mock(return_value=httpx.Response(200, json={"id": 42, "base_map": 7}))
    data = _tool_json(await _call_as_caller(_server, "get_hydrograph_run", {"project_id": 42, "run_id": 10}))
    assert "Use as ANUGA inflow" in data["map_route"] and data["ui_url"].endswith("?panel=hydrology")
    assert "propose_inflow_link" in data["say_to_user"]


async def test_the_no_event_refusal_says_where_the_engineer_chooses_the_event_and_the_agent_never_sets_it(_server):
    from hydrata_mcp import hydrographs

    body = {"code": "scenario_has_no_event", "params": {"scenario": 7}, "detail": "This scenario has no event yet."}
    out = json.loads(hydrographs.refusal_text(body, 409, "the inflow link"))
    assert out["code"] == "scenario_has_no_event"
    assert "Use for this scenario" in out["say_to_user"] and "event switcher" in out["say_to_user"]
    assert "never set" in out["say_to_user"] or "cannot set" in out["say_to_user"]
    assert "critical duration and pattern" in out["next_step"]


async def test_propose_inflow_says_the_scenario_needs_an_event_chosen_on_the_event_switcher():
    from hydrata_mcp import hydrographs

    assert "Use for this scenario" in hydrographs.EVENT_RULE and "event switcher" in hydrographs.EVENT_RULE
