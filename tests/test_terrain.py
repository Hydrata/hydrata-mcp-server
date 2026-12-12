"""Terrain tools: create_project, presign, finalize and get_terrain."""

import json
import time

import httpx
import pytest
import respx

from tests.helpers import (
    BASE,
    CALLER_KEY,
    DEM_NAME,
    KEY_HEADERS,
    PROCESS_ID,
    STAGING_KEY,
    _asgi_client,
    _call_as_caller,
    _parse,
    _rpc,
    _terrain,
    _tool_json,
)

pytestmark = pytest.mark.asyncio


DEM_SIZE = 31_833_087


class TestCreateProjectTool:
    async def test_projection_description_names_the_three_families_and_the_mga_rule(self, _server):
        """TASK-4283 (grill Q4): the server accepts WGS84 UTM, GDA94 MGA and GDA2020 MGA only; the agent uses the
        person's MGA zone when their own data is in it, otherwise the site's UTM zone, and asks when unclear."""
        async with _asgi_client(_server) as c:
            resp = await c.post("/", headers=KEY_HEADERS, json=_rpc("tools/list"))
        tool = {t["name"]: t for t in _parse(resp)["result"]["tools"]}["create_project"]
        text = tool["inputSchema"]["properties"]["projection"]["description"] + " " + tool["description"]
        for needle in ("WGS84 UTM", "GDA94 MGA", "GDA2020 MGA", "EPSG:283", "EPSG:78", "not supported"):
            assert needle in text, needle
        assert "MGA zone" in text and "survey" in text and "ask" in text

    @respx.mock
    async def test_create_project_posts_name_projection_and_forwards_the_key(self, _server):
        route = respx.post(f"{BASE}/projects/").mock(
            return_value=httpx.Response(201, json={"id": 42, "name": "mcp-w1-2469-t", "projection": "EPSG:32756"})
        )
        # TASK-3203 — the create body's base_map is null (the map is made async):
        # the tool re-reads the detail once.
        respx.get(f"{BASE}/projects/42/").mock(return_value=httpx.Response(200, json={"id": 42, "base_map": 1525}))
        result = await _call_as_caller(_server, "create_project", {"name": "mcp-w1-2469-t", "projection": "EPSG:32756"})
        assert route.calls[0].request.headers["authorization"] == CALLER_KEY
        # Exactly the two writable fields of ProjectCreateSerializerV2.
        assert json.loads(route.calls[0].request.content) == {
            "name": "mcp-w1-2469-t",
            "projection": "EPSG:32756",
        }
        data = _tool_json(result)
        assert data["id"] == 42
        assert data["http_status"] == 201
        assert data["base_map"] == 1525


class TestPresignTerrainUploadTool:
    @respx.mock
    async def test_presign_terrain_upload_posts_filename_type_size_and_forwards_the_key(self, _server):
        presigned = {
            "process_id": PROCESS_ID,
            "staging_key": STAGING_KEY,
            "upload_url": "https://anuga-test-storage.s3.amazonaws.com/x?X-Amz-Signature=abc",
            "method": "PUT",
            "expires_in": 3600,
            "content_type": "image/tiff",
        }
        route = respx.post(f"{BASE}/projects/42/terrain/upload/presign/").mock(
            return_value=httpx.Response(201, json=presigned)
        )
        result = await _call_as_caller(
            _server,
            "presign_terrain_upload",
            {"project_id": 42, "filename": DEM_NAME, "content_type": "image/tiff", "size": DEM_SIZE},
        )
        assert route.calls[0].request.headers["authorization"] == CALLER_KEY
        assert json.loads(route.calls[0].request.content) == {
            "filename": DEM_NAME,
            "content_type": "image/tiff",
            "size": DEM_SIZE,
        }
        data = _tool_json(result)
        assert data["upload_url"] == presigned["upload_url"]
        assert data["staging_key"] == STAGING_KEY
        assert data["process_id"] == PROCESS_ID
        assert data["method"] == "PUT"
        assert data["http_status"] == 201

    @respx.mock
    async def test_presign_terrain_upload_defaults_image_tiff_and_omits_unknown_size(self, _server):
        """content_type defaults to image/tiff (the signed header the PUT must repeat);
        an unknown size is left OUT of the body — the API treats absent as unchecked."""
        route = respx.post(f"{BASE}/projects/42/terrain/upload/presign/").mock(
            return_value=httpx.Response(201, json={"upload_url": "u", "staging_key": STAGING_KEY})
        )
        await _call_as_caller(_server, "presign_terrain_upload", {"project_id": 42, "filename": DEM_NAME})
        assert route.calls[0].request.headers["authorization"] == CALLER_KEY
        assert json.loads(route.calls[0].request.content) == {
            "filename": DEM_NAME,
            "content_type": "image/tiff",
        }


class TestFinalizeTerrainUploadTool:
    @respx.mock
    async def test_finalize_terrain_upload_posts_key_process_title_and_forwards_the_key(self, _server):
        route = respx.post(f"{BASE}/projects/42/terrain/upload/finalize/").mock(
            return_value=httpx.Response(202, json=_terrain(7, "creating"))
        )
        result = await _call_as_caller(
            _server,
            "finalize_terrain_upload",
            {
                "project_id": 42,
                "staging_key": STAGING_KEY,
                "process_id": PROCESS_ID,
                "title": "mcp-w1-2469-dem",
            },
        )
        assert route.calls[0].request.headers["authorization"] == CALLER_KEY
        assert json.loads(route.calls[0].request.content) == {
            "staging_key": STAGING_KEY,
            "process_id": PROCESS_ID,
            "title": "mcp-w1-2469-dem",
        }
        data = _tool_json(result)
        assert data["id"] == 7
        assert data["status"] == "creating"
        assert data["http_status"] == 202

    @respx.mock
    async def test_finalize_terrain_upload_400_surfaces_the_api_detail(self, _server):
        """A finalize against a key whose PUT never landed is a 400 UPLOAD_NOT_FOUND.
        The client used to drop every 4xx body (reason phrase only), so the agent
        saw 'Bad Request' and could not tell a missing PUT from a bad key. The
        error text must now carry the API's error_code/detail."""
        from hydrata_mcp.client import HydrataAPIError

        respx.post(f"{BASE}/projects/42/terrain/upload/finalize/").mock(
            return_value=httpx.Response(
                400,
                json={
                    "error_code": "UPLOAD_NOT_FOUND",
                    "detail": "No uploaded file found for that staging key.",
                },
            )
        )
        with pytest.raises(HydrataAPIError, match="400.*UPLOAD_NOT_FOUND") as exc_info:
            await _server.finalize_terrain_upload(project_id=42, staging_key=STAGING_KEY, process_id=PROCESS_ID)
        assert "No uploaded file found" in str(exc_info.value)


class TestGetTerrainTool:
    @respx.mock
    async def test_get_terrain_polls_until_ready_and_forwards_the_key(self, _server):
        route = respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            side_effect=[
                httpx.Response(200, json=_terrain(7, "creating")),
                httpx.Response(200, json=_terrain(7, "styling")),
                httpx.Response(200, json=_terrain(7, "ready", gn_layer=1234)),
            ]
        )
        result = await _call_as_caller(
            _server,
            "get_terrain",
            {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0},
        )
        assert route.call_count == 3
        for call in route.calls:
            assert call.request.headers["authorization"] == CALLER_KEY
        data = _tool_json(result)
        assert data["outcome"] == "ready"
        assert data["status"] == "ready"
        assert data["polls"] == 3
        assert data["terrain"]["gn_layer"] == 1234

    @respx.mock
    async def test_get_terrain_error_is_terminal_no_further_polls(self, _server):
        route = respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            return_value=httpx.Response(200, json=_terrain(7, "error"))
        )
        data = _tool_json(
            await _call_as_caller(
                _server, "get_terrain", {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0}
            )
        )
        assert route.call_count == 1
        assert data["outcome"] == "error"
        assert data["status"] == "error"

    @respx.mock
    async def test_get_terrain_timeout_is_bounded(self, _server):
        """timeout_seconds=0 → exactly ONE poll, then `timed_out` with the LAST status.

        The side effect answers `creating` five times and then a 500, so a
        regression that ignores the bound fails loudly (HydrataAPIError) instead
        of spinning forever under poll_interval_seconds=0.
        """
        calls = {"n": 0}

        def creating_then_500(request):
            calls["n"] += 1
            if calls["n"] > 5:
                return httpx.Response(500)
            return httpx.Response(200, json=_terrain(7, "creating"))

        route = respx.get(f"{BASE}/projects/42/terrain/7/").mock(side_effect=creating_then_500)
        data = _tool_json(
            await _call_as_caller(
                _server,
                "get_terrain",
                {
                    "project_id": 42,
                    "terrain_id": 7,
                    "timeout_seconds": 0,
                    "poll_interval_seconds": 0,
                },
            )
        )
        assert route.call_count == 1
        assert data["outcome"] == "timed_out"
        assert data["status"] == "creating"
        assert data["polls"] == 1

    @respx.mock
    async def test_get_terrain_sleep_is_capped_by_the_remaining_timeout(self, _server):
        """A poll interval LONGER than the timeout must not overshoot the bound.

        W1a sweep (epic 2467): the docstring promises "bounded by
        timeout_seconds", but an uncapped `asyncio.sleep(poll_interval_seconds)`
        made the wall clock ~interval when interval > timeout (interval 600 →
        one 600 s sleep → prod's 300 s /mcp/ proxy cuts the call and the agent
        gets nothing back). The sleep is now min(interval, remaining). This is
        a REAL 1 s wait on purpose: patching asyncio.sleep or time.monotonic
        would also patch the event loop's clock.
        """
        route = respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            return_value=httpx.Response(200, json=_terrain(7, "creating"))
        )
        started = time.monotonic()
        data = _tool_json(
            await _call_as_caller(
                _server,
                "get_terrain",
                {
                    "project_id": 42,
                    "terrain_id": 7,
                    "timeout_seconds": 1,
                    "poll_interval_seconds": 60,
                },
            )
        )
        wall = time.monotonic() - started
        assert wall < 5, f"sleep was not capped by the timeout: {wall:.1f}s"
        assert data["outcome"] == "timed_out"
        assert data["status"] == "creating"
        # It DID sleep and re-poll (not an early return), just not for 60 s.
        assert route.call_count >= 2
        assert data["polls"] == route.call_count
        assert data["elapsed_seconds"] < 5

    @respx.mock
    async def test_get_terrain_without_id_reads_bare_list_and_picks_newest(self, _server):
        """GET /projects/<id>/terrain/ is a BARE JSON array (no count/results);
        with no terrain_id the tool follows the newest (highest id) row."""
        route = respx.get(f"{BASE}/projects/42/terrain/").mock(
            return_value=httpx.Response(200, json=[_terrain(3, "ready"), _terrain(9, "ready"), _terrain(5, "error")])
        )
        data = _tool_json(await _call_as_caller(_server, "get_terrain", {"project_id": 42, "poll_interval_seconds": 0}))
        assert route.calls[0].request.headers["authorization"] == CALLER_KEY
        assert data["terrain"]["id"] == 9
        assert data["outcome"] == "ready"
        assert data["terrain_count"] == 3

    @respx.mock
    async def test_get_terrain_empty_list_is_not_found_not_a_loop(self, _server):
        route = respx.get(f"{BASE}/projects/42/terrain/").mock(return_value=httpx.Response(200, json=[]))
        data = _tool_json(await _call_as_caller(_server, "get_terrain", {"project_id": 42, "poll_interval_seconds": 0}))
        assert route.call_count == 1
        assert data["outcome"] == "not_found"
        assert data["terrain"] is None

    async def test_terrain_tools_listed_with_cap_and_agent_moves_the_bytes(self, _server):
        """AC3: the descriptions carry the platform cap + 'the agent moves the bytes';
        no tool input is file contents (bytes/base64/path)."""
        async with _asgi_client(_server) as c:
            resp = await c.post("/", headers=KEY_HEADERS, json=_rpc("tools/list"))
        tools = {t["name"]: t for t in _parse(resp)["result"]["tools"]}
        for name in ("create_project", "presign_terrain_upload", "finalize_terrain_upload", "get_terrain"):
            assert name in tools, name
        presign = tools["presign_terrain_upload"]["description"]
        assert "5°" in presign and "40,000 km²" in presign
        assert "curl" in presign and "--upload-file" in presign
        # TASK-4064: a shell-less connector agent is sent to the platform source first.
        assert "create_terrain_from_source" in presign
        assert "moves the bytes" in presign
        for name in ("presign_terrain_upload", "finalize_terrain_upload"):
            props = tools[name]["inputSchema"]["properties"]
            for forbidden in ("file", "bytes", "base64", "content", "data", "path"):
                assert forbidden not in props, (name, forbidden)


# ---------------------------------------------------------------------------
# TASK-4459 (epic 4445 W3.3, D11, D16): the extrapolated-ground warning rides the terrain read. An agent can only tell
# the person; leaving the ground out is a person's act on the map (the API refuses an agent key).
# ---------------------------------------------------------------------------

MARKED = {"type": "Polygon", "coordinates": [[[149.1, -35.2], [149.11, -35.2], [149.11, -35.21], [149.1, -35.2]]]}
FLAGGED = {
    "state": "flagged",
    "cells": 5723544,
    "fraction": 0.4165,
    "geometry": MARKED,
    "can_leave_out": True,
    "excluded_ground_id": None,
    "sentence": "42% of this terrain is extrapolated ground. Catchments over it are not real.",
    "fix_sentence": "Leave it out, or keep a real surface.",
    "agent_note": "Only a person can leave this ground out, in Catchments. Tell the user.",
}


class TestGetTerrainExtrapolatedGround:
    @respx.mock
    async def test_get_terrain_relays_the_extrapolated_ground_warning(self, _server):
        respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            return_value=httpx.Response(200, json=_terrain(7, "ready", gn_layer=1, extrapolated_ground=FLAGGED))
        )
        data = _tool_json(
            await _call_as_caller(
                _server, "get_terrain", {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0}
            )
        )
        say = data["say_to_user"] if "say_to_user" in data else json.dumps(data)
        assert "extrapolated ground" in say
        assert (
            "Catchments over it are not real. Leave it out, or keep a real surface. Only you can leave this ground out, in Catchments."
            in say
        )
        assert "Tell the user" not in say
        assert "only they can leave this ground out" in data["next_step"]
        warning = data["summary"]["extrapolated_ground"]
        assert warning["state"] == "flagged" and warning["fraction"] == pytest.approx(0.4165)
        # the agent reads the warning, not the map geometry (a person sees that on the map)
        assert "geometry" not in warning
        assert "geometry" not in data["terrain"]["extrapolated_ground"]

    @respx.mock
    async def test_get_terrain_says_when_the_extrapolated_ground_is_left_out(self, _server):
        left_out = {
            **FLAGGED,
            "state": "left_out",
            "can_leave_out": False,
            "excluded_ground_id": 3,
            "agent_note": None,
            "sentence": "42% of this terrain is left out as excluded ground.",
        }
        respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            return_value=httpx.Response(200, json=_terrain(7, "ready", gn_layer=1, extrapolated_ground=left_out))
        )
        data = _tool_json(
            await _call_as_caller(
                _server, "get_terrain", {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0}
            )
        )
        say = json.dumps(data)
        assert "42% of this terrain is left out as excluded ground." in say
        assert data["summary"]["extrapolated_ground"]["state"] == "left_out"

    @respx.mock
    async def test_get_terrain_without_extrapolated_ground_says_nothing_of_it(self, _server):
        respx.get(f"{BASE}/projects/42/terrain/7/").mock(
            return_value=httpx.Response(200, json=_terrain(7, "ready", gn_layer=1, extrapolated_ground=None))
        )
        data = _tool_json(
            await _call_as_caller(
                _server, "get_terrain", {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0}
            )
        )
        assert "extrapolated" not in json.dumps(data["summary"])

    async def test_extrapolated_ground_no_tool_lets_an_agent_leave_ground_out(self, _server):
        """D16: an agent proposes; a person leaves the ground out on the map. No tool takes the excluded-ground route."""
        import inspect

        import hydrata_mcp

        for module_name in ("terrain", "delineation"):
            module = __import__(f"hydrata_mcp.{module_name}", fromlist=["x"])
            assert "excluded-ground" not in inspect.getsource(module)
        assert hydrata_mcp is not None


@respx.mock
async def test_get_terrain_merge_does_not_relay_the_marked_ground_geometry_extrapolated(_server):
    respx.get(f"{BASE}/projects/42/analysis-surfaces/5/").mock(
        return_value=httpx.Response(200, json={"id": 5, "output_terrain": 7, "last_derive": {"status": "complete"}})
    )
    respx.get(f"{BASE}/projects/42/terrain/7/").mock(
        return_value=httpx.Response(200, json=_terrain(7, "ready", gn_layer=1, extrapolated_ground=FLAGGED))
    )
    data = _tool_json(
        await _call_as_caller(
            _server, "get_terrain_merge", {"project_id": 42, "analysis_surface_id": 5, "poll_interval_seconds": 0}
        )
    )
    assert data["terrain"]["extrapolated_ground"]["state"] == "flagged"
    assert "geometry" not in data["terrain"]["extrapolated_ground"]
    assert "agent_note" not in data["terrain"]["extrapolated_ground"]


# ---- TASK-5150 (epic 5142 W2.2): propose_external_catchment can propose "a hydrograph run" as the basis of its flow ------------------------

EXTERNAL_URL = f"{BASE}/projects/1114/external-catchments/"
BASIS_REPLY = {
    "id": 8,
    "status": "proposed",
    "area_km2": 268.0,
    "river": {"name": "Msimbazi River"},
    "source": {"name": "HydroSHEDS", "version": "v1", "grade": "screening"},
    "hydrograph_basis": {
        "network": 41,
        "network_name": "Towradgi set",
        "point": "J2",
        "point_name": "CH0+100-03A-J",
        "run": 77,
        "sentence": "Proposed: the flow of this external catchment is the hydrograph of CH0+100-03A-J from HEC-HMS run 77 of Towradgi set. "
        "It brings no water until a person applies it on the map.",
    },
}


def _project_1114():
    respx.get(url__regex=r".*/projects/1114/?$").mock(return_value=httpx.Response(200, json={"base_map": 7}))


@respx.mock
async def test_propose_external_catchment_hydrograph_basis_sends_the_set_and_point_by_name_and_says_a_person_applies_it(
    _server,
):
    route = respx.post(EXTERNAL_URL).mock(return_value=httpx.Response(201, json=BASIS_REPLY))
    _project_1114()
    args = {
        "project_id": 1114,
        "reach_id": 111,
        "note": "The Msimbazi is fed by our sub-catchments upstream.",
        "hydrograph_network_id": 41,
        "hydrograph_point": "CH0+100-03A-J",
    }
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert json.loads(route.calls.last.request.content)["hydrograph"] == {"network": 41, "point": "CH0+100-03A-J"}
    assert data["outcome"] == "proposed"
    assert (
        "CH0+100-03A-J" in data["say_to_user"]
        and "run 77" in data["say_to_user"]
        and "Towradgi set" in data["say_to_user"]
    )
    assert "person" in data["say_to_user"] and "apply" in data["say_to_user"]
    assert "own series" not in data["next_step"] or "hydrograph run" in data["next_step"]


@respx.mock
async def test_propose_external_catchment_hydrograph_basis_needs_both_the_set_and_the_point(_server):
    route = respx.post(EXTERNAL_URL).mock(return_value=httpx.Response(201, json=BASIS_REPLY))
    _project_1114()
    args = {"project_id": 1114, "reach_id": 111, "note": "Half a basis.", "hydrograph_network_id": 41}
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "refused" and not route.called
    assert "hydrograph_point" in data["say_to_user"] and "both" in data["say_to_user"]


@respx.mock
async def test_propose_external_catchment_hydrograph_basis_a_draft_run_is_refused_by_name_and_nothing_is_proposed(
    _server,
):
    detail = "Draft: run 77 was made before the engineer chose the losses, so it cannot feed an inflow."
    respx.post(EXTERNAL_URL).mock(
        return_value=httpx.Response(409, json={"error_code": "draft_losses_not_chosen", "detail": detail})
    )
    _project_1114()
    args = {
        "project_id": 1114,
        "reach_id": 111,
        "note": "Fed by the sub-catchments.",
        "hydrograph_network_id": 41,
        "hydrograph_point": "Outlet",
    }
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "refused" and data["error_code"] == "draft_losses_not_chosen"
    assert "Draft" in data["say_to_user"] and "ALREADY" not in data["say_to_user"]
    assert not data["next_step"].startswith("Do not propose it again")
    assert "losses" in data["next_step"]


@respx.mock
async def test_propose_external_catchment_hydrograph_basis_an_unknown_point_lists_the_names_to_choose_from(_server):
    respx.post(EXTERNAL_URL).mock(
        return_value=httpx.Response(
            404,
            json={
                "error_code": "point_unknown",
                "detail": "'Nowhere' is not a point of these sub-catchments. Its points: CH0+100-03A-J, Outlet.",
            },
        )
    )
    _project_1114()
    args = {
        "project_id": 1114,
        "reach_id": 111,
        "note": "x",
        "hydrograph_network_id": 41,
        "hydrograph_point": "Nowhere",
    }
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "refused" and data["error_code"] == "point_unknown"
    assert "CH0+100-03A-J" in data["say_to_user"] or "CH0+100-03A-J" in json.dumps(data["hydrata_reply"])
    assert "name" in data["next_step"]
