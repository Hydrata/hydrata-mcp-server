"""TASK-4849 (epic 4814 W5.5, D16, H6): an agent reads the hydrograph settings, the run history and one run, previews and
requests a run, and proposes a value; only a person accepts. Recorded shapes are the live replies of the hydrograph API
(project 1, network 1, runs 4 and 10), trimmed."""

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
    "fields": {
        "length": {"value": 10.0, "unit": "m", "source": "default", "default": {"value": 10.0, "source": "the line"}},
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
        "needs_own_accept": False,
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
    "snyder": {"key": "snyder", "state": "not_accepted", "label": "Snyder Ct and Cp", "fields": {}, "applies": False},
    "reaches": [REACH, PROPOSED_REACH],
    "diversions": [],
    "proposals": [PROPOSED_REACH["proposal"]],
    "accepted": [],
    "unaccepted": ["reach:R2", "reach:R3"],
    "used_by_a_run": {"transform": "clark"},
}


def _ensemble_run(**over):
    cell = {"n": 10, "max": 24.697061, "min": 20.901118, "statistic": 22.9756399, "design_pattern": 9}
    run = {
        "id": 10,
        "status": "succeeded",
        "backend": "batch",
        "model_version": "4.14",
        "created_at": "2026-12-05T06:38:44.954721+00:00",
        "started_at": "2026-12-05T06:38:44.957901+00:00",
        "finished_at": "2026-12-05T06:40:18.396862+00:00",
        "error": None,
        "network": 1,
        "network_version": 1,
        "what": {
            "kind": "ensemble",
            "aep_pct": 1,
            "durations_min": [60],
            "patterns_per_duration": 10,
            "storms": 10,
            "sentence": "1 % AEP, 1 duration x 10 patterns = 10 storms",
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
                "summary": {"60": {"complete": True, "patterns": 10, "locations": {"J1": cell}}},
                "critical": {"J1": {"statistic": 22.9756399, "duration_min": 60, "design_pattern": 9}},
                "edge_critical": ["J1"],
                "excluded_durations": [],
                "patterns_needed": 10,
                "design": {"J1": {"series": {"peak": 23.1, "units": "M3/S", "values": [0.0, 1.0, 23.1]}}},
                "storms": [{"ok": True, "pattern": 1}] * 10,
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
        "params": {},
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
    assert second["what"] == "1 % AEP, 1 duration x 10 patterns = 10 storms"
    assert second["engine"] == "HEC-HMS 4.14" and second["draft"] is True and second["unaccepted_count"] == 2
    assert second["created_at"].endswith("+00:00")
    assert "2 runs" in data["say_to_user"]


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
    assert ens["edge_critical"] == ["J1"] and ens["patterns_needed"] == 10
    assert "series" not in json.dumps(ens["design"])  # a series stays in the export, the reply keeps its peak
    assert ens["design"]["J1"]["peak"] == 23.1 and ens["design"]["J1"]["n_values"] == 3
    say = data["say_to_user"]
    assert "Mean" in say and "J1" in say and "22.98" in say and "60 min" in say and "design pattern 9" in say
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
    assert "39.13" in data["say_to_user"] and "one storm" in data["say_to_user"]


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
    assert data["run_count"] == 20 and data["formula"].endswith("= 20") and data["cost"]["usd"] == 0.0
    assert data["flood_scenario_runs"] is None
    assert "No flood scenarios use these hydrographs yet" in data["say_to_user"]
    assert "20 storms" in data["say_to_user"] and "no cost" in data["say_to_user"]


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
            {"project_id": 42, "sub_catchments_id": 1, "aep_pct": 1, "durations_min": [60], "statistic": "mean"},
        )
    )
    assert _body(preview)["rain"]["aep_pcts"] == [1]
    assert _body(ask) == {
        "network": 1,
        "rain": {"kind": "design", "aep_pcts": [1], "durations_min": [60]},
        "statistic": "mean",
    }
    assert data["outcome"] == "asked" and data["created"] is True and data["run"]["id"] == 12
    assert data["run_count"] == 10 and data["formula"].endswith("= 10") and data["flood_scenario_runs"] is None
    say = data["say_to_user"]
    assert "Project History" in say and "Dana" in say and "claude (hk_ab12)" in say and "no cost" in say
    assert "10 storms" in say and "No flood scenarios use these hydrographs yet" in say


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
        "params": {},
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


@respx.mock
async def test_switching_the_statistic_patches_only_the_statistic_and_reads_back_the_new_critical(_server):
    median = _ensemble_run(statistic="median")
    median["results"]["ensemble"]["statistic"] = "median"
    median["results"]["ensemble"]["critical"]["J1"]["statistic"] = 23.262
    route = respx.patch(f"{RUNS}10/").mock(return_value=httpx.Response(200, json=median))
    data = _tool_json(
        await _call_as_caller(
            _server, "set_hydrograph_statistic", {"project_id": 42, "run_id": 10, "statistic": "median"}
        )
    )
    assert _body(route) == {"statistic": "median"}
    assert data["statistic"] == "median" and "23.26" in data["say_to_user"]
    assert "runs nothing" in data["say_to_user"] and "Project History" in data["say_to_user"]


@respx.mock
async def test_switching_a_single_storm_is_refused_by_name(_server):
    refusal = {
        "code": "not_an_ensemble_result",
        "params": {},
        "detail": "A single storm has no statistic.",
        "error_code": "NOT_AN_ENSEMBLE_RESULT",
    }
    respx.patch(f"{RUNS}4/").mock(return_value=httpx.Response(409, json=refusal))
    data = _tool_json(
        await _call_as_caller(_server, "set_hydrograph_statistic", {"project_id": 42, "run_id": 4, "statistic": "mean"})
    )
    assert data["outcome"] == "refused" and data["error_code"] == "NOT_AN_ENSEMBLE_RESULT"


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


async def test_tool_texts_use_the_glossary_word_run_and_never_number_a_step(_server):
    mine = {
        t.name: t for t in await _server.mcp.list_tools() if "hydrograph" in t.name and t.name != "get_flow_hydrograph"
    }
    assert len(mine) == 7
    for name, tool in mine.items():
        text = f"{tool.description} {json.dumps(tool.parameters)}"
        assert "HEC" not in text.upper().replace("CHECK", ""), name
        assert "step 1" not in text.lower() and "flip" not in text.lower(), name
    assert "person must accept" in mine["propose_hydrograph_value"].description
    assert "cannot accept" in mine["propose_hydrograph_value"].description
    assert "no flood scenarios" in mine["preview_hydrograph_run"].description.lower()
    assert (
        "arf" in mine["preview_hydrograph_run"].description.lower()
        and "pre-burst" in mine["preview_hydrograph_run"].description.lower()
    )
