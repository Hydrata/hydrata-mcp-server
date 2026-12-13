"""TASK-5227 (W2, epic 5223) - start_project_from_line: plan first (estimate_only), then the project and the job.

The server side (TASK-5225 / 5226) answers POST /start-from-line/estimate/ (writes nothing) and POST
/projects/<id>/start-from-line/. These tests pin: levels_datum is required; estimate_only creates nothing; AGENT_CEILING is
relayed plainly and creates nothing; the happy path creates the project in the line's zone, starts the job and returns
project_id, job_id, ui_url and the plan; get_terrain_extension reads a start job correctly.
"""

import json

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_error_text, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

ESTIMATE = f"{BASE}/start-from-line/estimate/"
PROJECTS = f"{BASE}/projects/"
START = f"{BASE}/projects/55/start-from-line/"
JOB = f"{BASE}/projects/55/terrain/extend-to-catchment/9/"
LINE = {"type": "LineString", "coordinates": [[102.55, 17.95], [102.62, 18.0]]}
PLAN = {
    "allowed": True,
    "refusal": None,
    "line_bbox": [102.55, 17.95, 102.62, 18.0],
    "box": [102.5, 17.9, 102.7, 18.1],
    "box_basis": "padded line",
    "area_km2": 480.0,
    "source": {"key": "copernicus_glo30", "name": "Copernicus GLO-30", "resolution_m": 30.0, "coverage_pct": 100.0},
    "crs": {"epsg": "EPSG:32648", "label": "WGS 84 / UTM 48N", "from": "line"},
    "time": {"seconds": {"low": 300, "high": 1500}, "words": "5 minutes to 25 minutes"},
    "finding": {},
    "sentence": "Fetch 480 km² of Copernicus GLO-30 around your line and set the project to WGS 84 / UTM 48N, then run the "
    "line. About 5 minutes to 25 minutes in all.",
    "agent_ceiling": {"max_km2": 2500.0, "max_seconds": 7200, "over": False, "sentence": None},
}
CEILING_SENTENCE = (
    "This start is too large for an agent to start: 3,100 km² is over the 2,500 km² an agent may start. Draw a shorter line, "
    "or ask the person to start it in the app."
)
OVER = {
    **PLAN,
    "allowed": False,
    "area_km2": 3100.0,
    "refusal": {
        "code": "AGENT_CEILING",
        "sentence": CEILING_SENTENCE,
        "ceiling": {"max_km2": 2500.0, "over": True},
    },
}
JOB_FETCHING = {
    "id": 9,
    "project_id": 55,
    "state": "fetching",
    "live": True,
    "step": "Fetching the terrain",
    "mode": "start",
    "terrain_id": None,
    "new_terrain_id": 20,
    "result_terrain_id": None,
    "delineation_id": None,
    "run": None,
    "carried": None,
    "failure": None,
    "summary": "Fetching the terrain for the line.",
}
JOB_DONE = {
    **JOB_FETCHING,
    "state": "done",
    "live": False,
    "step": "Done",
    "delineation_id": 4,
    "result_terrain_id": 20,
    "carried": {"catchments": {"count": 4, "largest_km2": 301.5, "total_km2": 700.0}},
    "summary": "Done. The terrain was fetched and the line was run on it. The line has 4 catchments, the largest 301.5 km².",
}


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _mock_project(base_map=77):
    respx.get(url__regex=r".*/projects/55/?$").mock(return_value=httpx.Response(200, json={"base_map": base_map}))
    return respx.post(PROJECTS).mock(
        return_value=httpx.Response(
            201, json={"id": 55, "name": "Vientiane", "projection": "EPSG:32648", "base_map": 77}
        )
    )


ARGS = {"name": "Vientiane", "line": LINE, "levels_datum": "EGM2008"}


@respx.mock
async def test_levels_datum_is_required_and_nothing_is_called(_server):
    est = respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=PLAN))
    for missing in ({"name": "V", "line": LINE}, {"name": "V", "line": LINE, "levels_datum": "  "}):
        result = await _call_as_caller(_server, "start_project_from_line", missing)
        assert result.get("isError") is True
    result = await _call_as_caller(_server, "start_project_from_line", {"name": "V", "line": LINE, "levels_datum": ""})
    assert "levels_datum is required" in _tool_error_text(result)
    assert not est.called


@respx.mock
async def test_estimate_only_returns_the_plan_and_creates_nothing(_server):
    est = respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=PLAN))
    created = respx.post(PROJECTS).mock(return_value=httpx.Response(201, json={"id": 55}))
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", {**ARGS, "estimate_only": True}))
    assert data["outcome"] == "estimate" and data["agent_may_start"] is True
    assert data["plan"]["crs"]["epsg"] == "EPSG:32648" and "project_id" not in data
    assert not created.called
    assert json.loads(est.calls[0].request.content) == {"line": LINE, "source": "auto", "levels_datum": "EGM2008"}
    say = data["say_to_user"]
    assert "480 km²" in say and "UTM 48N" in say and "Shall I go ahead?" in say and "no project was made" in say
    assert "estimate_only" in data["next_step"] and "false" in data["next_step"]


@respx.mock
async def test_agent_ceiling_is_relayed_plainly_and_nothing_is_created(_server):
    respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=OVER))
    created = respx.post(PROJECTS).mock(return_value=httpx.Response(201, json={"id": 55}))
    for flag in (True, False):
        data = _tool_json(await _call_as_caller(_server, "start_project_from_line", {**ARGS, "estimate_only": flag}))
        assert data["outcome"] == "refused" and data["error_code"] == "AGENT_CEILING"
        say = data["say_to_user"]
        assert (
            "3,100 km²" in say and "2,500 km²" in say and "Draw a shorter line" in say and "start it in the app" in say
        )
        assert "Nothing was fetched" in say and "no project was made" in say
        assert "Do not shorten the line" in data["next_step"]
    assert not created.called


@respx.mock
async def test_another_refusal_says_the_servers_sentence(_server):
    refusal = {"code": "OVER_CAP", "sentence": "This is over the cap. Draw a shorter line."}
    respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json={**PLAN, "allowed": False, "refusal": refusal}))
    created = respx.post(PROJECTS).mock(return_value=httpx.Response(201, json={"id": 55}))
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", ARGS))
    assert data["outcome"] == "refused" and data["error_code"] == "OVER_CAP" and "over the cap" in data["say_to_user"]
    assert not created.called


@respx.mock
async def test_a_bad_levels_datum_is_refused_by_the_plan_so_no_project_is_made(_server):
    """TASK-5231: the server's own check runs on the estimate call, before the empty project exists."""
    est = respx.post(ESTIMATE).mock(
        return_value=httpx.Response(
            400, json={"error_code": "VALIDATION_ERROR", "detail": "levels_datum: not a vertical datum."}
        )
    )
    created = respx.post(PROJECTS).mock(return_value=httpx.Response(201, json={"id": 55}))
    started = respx.post(url__regex=r".*/start-from-line/$").mock(return_value=httpx.Response(202, json=JOB_FETCHING))
    data = _tool_json(
        await _call_as_caller(
            _server, "start_project_from_line", {**ARGS, "levels_datum": "EPSG:12", "estimate_only": False}
        )
    )
    assert data["outcome"] == "refused" and data["http_status"] == 400
    assert "levels_datum" in data["say_to_user"] and "no project was made" in data["say_to_user"]
    assert json.loads(est.calls[0].request.content)["levels_datum"] == "EPSG:12"
    assert not created.called and not started.called


@respx.mock
async def test_a_bad_line_is_the_servers_400_in_words(_server):
    respx.post(ESTIMATE).mock(
        return_value=httpx.Response(
            400, json={"error_code": "VALIDATION_ERROR", "detail": "line must be a LineString."}
        )
    )
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", ARGS))
    assert data["outcome"] == "refused" and data["http_status"] == 400 and "LineString" in data["say_to_user"]


@respx.mock
async def test_happy_path_makes_the_project_in_the_lines_zone_starts_the_job_and_returns_the_four_keys(_server):
    est = respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=PLAN))
    created = _mock_project()
    start = respx.post(START).mock(return_value=httpx.Response(202, json=JOB_FETCHING))
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", ARGS))
    assert est.call_count == 1 and created.call_count == 1 and start.call_count == 1
    assert json.loads(created.calls[0].request.content) == {"name": "Vientiane", "projection": "EPSG:32648"}
    assert json.loads(start.calls[0].request.content) == {"line": LINE, "source": "auto", "levels_datum": "EGM2008"}
    assert data["outcome"] == "started" and data["project_id"] == 55 and data["job_id"] == 9
    assert data["ui_url"] and "77" in data["ui_url"] and data["plan"]["area_km2"] == 480.0
    assert "get_terrain_extension(project_id=55, extension_id=9)" in data["next_step"]
    assert "do not wait in a loop" in data["next_step"]
    assert "has started" in data["say_to_user"] and "5 minutes to 25 minutes" in data["say_to_user"]


@respx.mock
async def test_a_refused_start_names_the_project_that_was_made(_server):
    respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=PLAN))
    _mock_project()
    body = {"error_code": "AGENT_CEILING", "detail": CEILING_SENTENCE, "area_km2": 3100.0}
    respx.post(START).mock(return_value=httpx.Response(403, json=body))
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", ARGS))
    assert data["outcome"] == "refused" and data["http_status"] == 403 and data["project_id"] == 55
    assert "project 55" in data["say_to_user"] and "empty" in data["say_to_user"]


@respx.mock
async def test_estimate_only_must_be_the_json_boolean(_server):
    est = respx.post(ESTIMATE).mock(return_value=httpx.Response(200, json=PLAN))
    created = respx.post(PROJECTS).mock(return_value=httpx.Response(201, json={"id": 55}))
    data = _tool_json(await _call_as_caller(_server, "start_project_from_line", {**ARGS, "estimate_only": "false"}))
    assert data["outcome"] == "not_started" and not est.called and not created.called


@respx.mock
async def test_get_terrain_extension_reads_a_running_start_job(_server):
    _mock_project()
    respx.get(JOB).mock(
        return_value=httpx.Response(
            200,
            json={
                **JOB_FETCHING,
                "state": "running",
                "step": "Running the line on the new terrain",
                "delineation_id": 4,
                "summary": "Running the line on the new terrain.",
            },
        )
    )
    data = _tool_json(
        await _call_as_caller(
            _server, "get_terrain_extension", {"project_id": 55, "extension_id": 9, "timeout_seconds": 0}
        )
    )
    assert data["outcome"] == "timed_out" and data["state"] == "running"
    assert "running the line" in data["say_to_user"].lower() and "old terrain" not in data["say_to_user"]


@respx.mock
async def test_get_terrain_extension_done_for_a_start_job_says_catchments_not_carried_over_work(_server):
    _mock_project()
    respx.get(JOB).mock(return_value=httpx.Response(200, json=JOB_DONE))
    data = _tool_json(
        await _call_as_caller(
            _server, "get_terrain_extension", {"project_id": 55, "extension_id": 9, "timeout_seconds": 0}
        )
    )
    say = data["say_to_user"]
    assert data["outcome"] == "done" and "4 catchments" in say and "terrain 20" in say
    assert "Carried to it" not in say and "partial-catchment" not in say and "old terrain" not in say.lower()
    assert "get_delineation" in data["next_step"] and "4" in data["next_step"]


@respx.mock
async def test_get_terrain_extension_failed_fetch_says_the_project_is_empty_again(_server):
    _mock_project()
    failed = {
        **JOB_FETCHING,
        "state": "failed",
        "live": False,
        "failure": {"code": "FETCH_FAILED", "step": "fetch", "sentence": "The DEM service did not answer."},
        "summary": "The DEM service did not answer.",
    }
    respx.get(JOB).mock(return_value=httpx.Response(200, json=failed))
    data = _tool_json(
        await _call_as_caller(
            _server, "get_terrain_extension", {"project_id": 55, "extension_id": 9, "timeout_seconds": 0}
        )
    )
    assert data["outcome"] == "failed" and "DEM service did not answer" in data["say_to_user"]
    assert "start it again" not in data["say_to_user"]
    assert "empty" in data["next_step"] and "start_project_from_line" in data["next_step"]


@respx.mock
async def test_get_terrain_extension_failed_run_keeps_the_line_and_terrain(_server):
    _mock_project()
    failed = {
        **JOB_FETCHING,
        "state": "failed",
        "live": False,
        "delineation_id": 4,
        "failure": {"code": "RUN_FAILED", "step": "run", "sentence": "The line did not run."},
    }
    respx.get(JOB).mock(return_value=httpx.Response(200, json=failed))
    data = _tool_json(
        await _call_as_caller(
            _server, "get_terrain_extension", {"project_id": 55, "extension_id": 9, "timeout_seconds": 0}
        )
    )
    assert data["outcome"] == "failed" and "terrain and the line are kept" in data["next_step"]
