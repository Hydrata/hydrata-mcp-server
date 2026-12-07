"""TASK-4059 (epic 4051 W3.1) — list_terrain_sources + create_terrain_from_source.

Both wrap existing Hydrata routes. The listing keeps the server's finest-first order
(GA 5 m before Copernicus 30 m for the Sullivans Creek box); the create call polls with
get_terrain's helper and carries source, resolution, licence and datum; refusals are words.
"""

import json

import httpx
import pytest
import respx

from tests.helpers import BASE, CALLER_KEY, _call_as_caller, _tool_error_text, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

SULLIVANS = [149.105, -35.285, 149.135, -35.255]
SOURCES = f"{BASE}/projects/1114/terrain/sources/"
FINDING_URL = f"{BASE}/projects/1114/terrain/catchment-finding/"
PENDING = {"status": "pending", "url": "/api/v2/anuga/projects/1114/terrain/catchment-finding/?bbox=1,2,3,4"}
CREATE = f"{BASE}/projects/1114/terrain/create-from-bbox/"

GA = {
    "key": "ga_lidar_5m",
    "name": "Geoscience Australia 5 m LiDAR",
    "resolution_m": 5.0,
    "coverage_pct": 100.0,
    "cap": {"state": "ok", "area_km2": 11.0, "max_area_km2": 2500.0, "max_span_deg": 1.0, "message": None},
    "vertical_datum": "AHD",
    "credit": "Geoscience Australia",
    "licence": "CC BY 4.0",
}
COP = {
    "key": "copernicus_glo30",
    "name": "Copernicus GLO-30",
    "resolution_m": 30.0,
    "coverage_pct": 100.0,
    "cap": {"state": "ok", "area_km2": 11.0, "max_area_km2": 40000.0, "max_span_deg": 5.0, "message": None},
    "vertical_datum": "EGM2008",
    "credit": "Copernicus",
    "licence": "Copernicus licence",
}


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _project():
    respx.get(url__regex=r".*/projects/1114/?$").mock(return_value=httpx.Response(200, json={"base_map": 7}))


@respx.mock
async def test_sullivans_bbox_lists_ga_5m_first_with_licence_datum_and_caps(_server):
    route = respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": SULLIVANS, "sources": [GA, COP]}))
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": SULLIVANS}))
    assert route.calls[0].request.url.params["bbox"] == "149.105,-35.285,149.135,-35.255"
    assert route.calls[0].request.headers["authorization"] == CALLER_KEY
    assert [s["key"] for s in data["sources"]] == ["ga_lidar_5m", "copernicus_glo30"]
    first = data["sources"][0]
    assert first["resolution_m"] == 5.0 and first["licence"] == "CC BY 4.0" and first["vertical_datum"] == "AHD"
    assert first["cap"]["state"] == "ok" and data["outcome"] == "listed"
    assert "Geoscience Australia 5 m" in data["say_to_user"] and data["ui_url"]
    assert data["summary"]["sources"][0]["cap_state"] == "ok"


@respx.mock
async def test_no_coverage_is_plain_words(_server):
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": [1, 1, 2, 2], "sources": []}))
    _project()
    data = _tool_json(
        await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": [1, 1, 2, 2]})
    )
    assert data["outcome"] == "no_coverage" and "No terrain source" in data["say_to_user"]


@respx.mock
async def test_all_sources_over_cap_says_draw_a_smaller_box(_server):
    big = dict(
        COP,
        cap={
            "state": "too_large",
            "area_km2": 50000.0,
            "max_area_km2": 40000.0,
            "max_span_deg": 5.0,
            "message": "Selected area is 50,000 km2. Please draw a smaller box.",
        },
    )
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": [0, 0, 4, 4], "sources": [big]}))
    _project()
    data = _tool_json(
        await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": [0, 0, 4, 4]})
    )
    assert "too large" in data["say_to_user"] and "smaller box" in data["say_to_user"]


@respx.mock
async def test_bad_bbox_is_refused_without_a_request(_server):
    route = respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"sources": []}))
    for bad in ([1, 2, 3], [5, 5, 1, 1], ["a", 1, 2, 3]):
        text = _tool_error_text(
            await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": bad})
        )
        assert text
    assert not route.called


def _terrain(status="ready"):
    return {
        "id": 55,
        "status": status,
        "source": "ga_lidar_5m",
        "dem_elev_min": 540.1,
        "dem_elev_max": 610.2,
        "nodata_fraction": 0.0,
        "native_crs": "EPSG:7855",
        "recorded_vertical_datum": "AHD",
        "gn_layer_name": "ele_1114",
    }


@respx.mock
async def test_create_posts_source_and_bbox_then_polls_and_carries_source_facts(_server):
    post = respx.post(CREATE).mock(return_value=httpx.Response(202, json=_terrain("creating")))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(
        side_effect=[httpx.Response(200, json=_terrain("creating")), httpx.Response(200, json=_terrain("ready"))]
    )
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": SULLIVANS, "sources": [GA, COP]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": SULLIVANS,
                "source": "ga_lidar_5m",
                "levels_datum": "AHD",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    assert json.loads(post.calls[0].request.content) == {
        "source": "ga_lidar_5m",
        "bbox": SULLIVANS,
        "levels_datum": "AHD",
    }
    assert data["outcome"] == "ready" and data["polls"] == 2 and data["terrain_id"] == 55
    ts = data["terrain_source"]
    assert (ts["key"], ts["resolution_m"], ts["licence"], ts["vertical_datum"]) == (
        "ga_lidar_5m",
        5.0,
        "CC BY 4.0",
        "AHD",
    )
    assert "5.0 m" in data["say_to_user"] and "CC BY 4.0" in data["say_to_user"] and data["ui_url"]


@respx.mock
async def test_create_refusal_over_cap_is_plain_and_creates_nothing(_server):
    msg = "Selected area is 9,000 km². The maximum is 2,500 km². Please draw a smaller box."
    respx.post(CREATE).mock(return_value=httpx.Response(400, json={"error_code": "VALIDATION_ERROR", "detail": msg}))
    poll = respx.get(f"{BASE}/projects/1114/terrain/").mock(return_value=httpx.Response(200, json=[]))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {"project_id": 1114, "bbox": SULLIVANS, "source": "ga_lidar_5m", "levels_datum": "AHD"},
        )
    )
    assert (
        data["outcome"] == "refused" and "9,000" in data["say_to_user"] and "Nothing was created" in data["say_to_user"]
    )
    assert data["ui_url"] and not poll.called


@respx.mock
async def test_create_refusal_no_coverage_is_plain(_server):
    respx.post(CREATE).mock(
        return_value=httpx.Response(
            400,
            json={
                "error_code": "VALIDATION_ERROR",
                "detail": "Geoscience Australia 5 m LiDAR has no data in the selected area. Draw an area it covers, or use Copernicus.",
            },
        )
    )
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {"project_id": 1114, "bbox": [10, 10, 10.1, 10.1], "source": "ga_lidar_5m", "levels_datum": "AHD"},
        )
    )
    assert data["outcome"] == "refused" and "has no data" in data["say_to_user"]


@respx.mock
async def test_create_timeout_zero_returns_creating_without_waiting(_server):
    respx.post(CREATE).mock(return_value=httpx.Response(202, json=_terrain("creating")))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=_terrain("creating")))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"sources": [GA]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": SULLIVANS,
                "source": "ga_lidar_5m",
                "levels_datum": "AHD",
                "timeout_seconds": 0,
            },
        )
    )
    assert data["outcome"] == "timed_out" and data["terrain_id"] == 55


@respx.mock
@pytest.mark.parametrize("missing", [None, "", "   "])
async def test_create_refuses_without_levels_datum_before_any_request(_server, missing):
    """TASK-4118 (D32): a required slot for the person's answer; nothing is sent or created without it."""
    post = respx.post(CREATE).mock(return_value=httpx.Response(202, json=_terrain("creating")))
    args = {"project_id": 1114, "bbox": SULLIVANS, "source": "ga_lidar_5m"}
    if missing is not None:
        args["levels_datum"] = missing
    text = _tool_error_text(await _call_as_caller(_server, "create_terrain_from_source", args))
    assert "levels_datum" in text
    if missing is not None:  # an absent argument is refused by the tool schema itself, before the function runs
        assert "ask them, do not guess" in text
    assert not post.called


@respx.mock
async def test_create_levels_datum_mismatch_reaches_say_to_user(_server):
    """TASK-4118: the API's mismatch sentence is relayed, and levels_datum rides beside the terrain datum."""
    sentence = "Your levels are on NAVD88 but this terrain is on AHD (EPSG:5711)."
    levels = {"datum": "NAVD88", "label": "NAVD88", "declared_by": "dave", "declared_at": "2026-11-02T00:00:00"}
    ready = _terrain("ready")
    ready.update(levels_datum=levels, levels_datum_mismatch=sentence)
    respx.post(CREATE).mock(return_value=httpx.Response(202, json=_terrain("creating")))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=ready))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"sources": [GA]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": SULLIVANS,
                "source": "ga_lidar_5m",
                "levels_datum": "NAVD88",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    assert sentence in data["say_to_user"] and data["levels_datum"] == levels


# ---------------------------------------------------------------------------
# TASK-4892 (epic 4882 W2.1): the pre-fetch catchment finding is relayed, data first, fixes in order
# ---------------------------------------------------------------------------

FINDING = {
    "status": "ok",
    "bbox": [39.254, -6.824, 39.286, -6.791],
    "interest": None,
    "box_area_km2": 12.9,
    "interest_area_km2": None,
    "box_share_of_total_pct": 4.4,
    "box_covers_catchment": False,
    "no_river_enters": False,
    "inflow_area_km2": 280.0,
    "inflow_river_count": 2,
    "entering_river_count": 2,
    "flagged_inflows": [],
    "tiny_river_count": 0,
    "margin_river_count": 0,
    "direction_assumed_count": 0,
    "upstream_partial_coverage_count": 0,
    "coverage": "full",
    "catchment_basis": {"source": "HydroSHEDS", "version": "v1", "grade": "screening"},
    "entering_rivers": [
        {
            "origin": "hydrorivers",
            "source": "HydroRIVERS",
            "side": "west",
            "role": "drives",
            "name": "Msimbazi River",
            "upstream_area_km2": 263.6,
        },
        {
            "origin": "hydrorivers",
            "source": "HydroRIVERS",
            "side": "west",
            "role": "drives",
            "name": "Ng'ombe River",
            "upstream_area_km2": 12.4,
        },
    ],
    "suggested_box": [38.987, -6.975, 39.283, -6.766],
    "suggested_box_area_km2": 756.0,
    "suggested_box_limits": {"state": "ok", "message": None},
    "fixes": [{"order": 1, "fix": "own_terrain"}, {"order": 2, "fix": "extend_terrain_to_catchment"}],
}
UNAVAILABLE = {
    "status": "unavailable",
    "reason": "timeout",
    "message": "Catchment check unavailable: the check took too long, so the box was not checked.",
}
MSIMBAZI = [39.254, -6.824, 39.286, -6.791]


async def _list(_server, finding, **extra):
    """The list answers fast with a pending marker; the finding comes from its own endpoint."""
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": PENDING})
    )
    respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=finding))
    _project()
    args = {"project_id": 1114, "bbox": MSIMBAZI, **extra}
    return _tool_json(await _call_as_caller(_server, "list_terrain_sources", args))


@respx.mock
async def test_list_relays_the_catchment_finding_data_first_and_asks_without_acknowledging(_server):
    data = await _list(_server, FINDING)
    assert data["catchment_finding"]["inflow_area_km2"] == 280.0
    say = data["say_to_user"]
    assert say.startswith(
        "2 mapped rivers enter this box on its west edge, draining about 280 km² upstream in total "
        "(HydroSHEDS v1, screening grade). This box is 12.9 km²: 4.4% of it and what those rivers drain together."
    )
    assert "Msimbazi River" in say and "Ng'ombe River" in say and "direction not yet verified" in say
    assert say.index("Do you have terrain for the upstream area?") < say.index(
        "longitude 38.98700 to 39.28300, latitude -6.97500 to -6.76600, about 756 km²"
    )
    assert " N," not in say and " E," not in say and "Two" not in say and "of a catchment of" not in say
    assert "acknowledge" not in say.lower() and "cut" not in say.lower().split()
    assert data["summary"]["catchment_finding"]["inflow_area_km2"] == 280.0
    assert data["summary"]["catchment_finding"]["box_share_of_total_pct"] == 4.4


@respx.mock
async def test_list_says_catchment_check_unavailable_and_the_fetch_can_go_ahead(_server):
    data = await _list(_server, UNAVAILABLE)
    assert data["say_to_user"].startswith("Catchment check unavailable: the check took too long")
    assert "fetch can still go ahead" in data["say_to_user"] and data["outcome"] == "listed"


@respx.mock
async def test_list_without_a_finding_is_unchanged(_server):
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": SULLIVANS, "sources": [GA, COP]}))
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": SULLIVANS}))
    assert "catchment_finding" not in data and "catchment" not in data["say_to_user"].lower()


@respx.mock
async def test_list_a_covered_box_says_only_that(_server):
    covered = {
        "status": "ok",
        "box_covers_catchment": True,
        "no_river_enters": True,
        "entering_river_count": 0,
        "inflow_river_count": 0,
        "inflow_area_km2": None,
        "entering_rivers": [],
        "coverage": "full",
    }
    say = (await _list(_server, covered))["say_to_user"]
    assert say.startswith("No mapped river enters this box (HydroRIVERS v10, screening grade).")
    assert "drains" not in say and "suggested box" not in say and "not shown" not in say


@respx.mock
async def test_list_a_box_with_no_entering_river_that_is_not_shown_to_hold_the_upstream_says_so(_server):
    finding = dict(
        FINDING,
        box_covers_catchment=False,
        no_river_enters=True,
        entering_river_count=0,
        inflow_river_count=0,
        inflow_area_km2=None,
        box_share_of_total_pct=None,
        entering_rivers=[],
        suggested_box=None,
        message="No mapped river enters this box (HydroRIVERS v10, screening grade), but it is not shown to hold all the "
        "ground that drains to it: the ground draining to the streams in it reaches outside it.",
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert say.startswith(
        "No mapped river enters this box (HydroRIVERS v10, screening grade), but this box is not shown to hold"
    )
    assert "reaches outside it" in say and "smaller stream than the map shows" in say
    assert "of a catchment" not in say and "suggested box" not in say and " km²" not in say.split("Hydrata")[0]


@respx.mock
async def test_list_counts_are_digits(_server):
    one = dict(FINDING, inflow_river_count=1, entering_river_count=1, entering_rivers=FINDING["entering_rivers"][:1])
    for finding, words in ((FINDING, "2 mapped rivers enter"), (one, "1 mapped river enters")):
        say = (await _list(_server, finding))["say_to_user"]
        assert words in say and "One" not in say and "Two" not in say


@respx.mock
async def test_list_over_the_limits_names_the_external_catchment_option_last(_server):
    over = dict(
        FINDING,
        suggested_box_limits={
            "state": "too_large",
            "area_km2": 90000.0,
            "max_area_km2": 40000,
            "max_span_deg": 5.0,
            "message": "Selected area is 90,000 km². The maximum is 40,000 km². Please draw a smaller box.",
        },
    )
    say = (await _list(_server, over))["say_to_user"]
    assert "over the terrain limit" in say and "terrain for the upstream area" in say
    assert "90,000 km²" in say and "40,000 km²" in say and "smaller box" not in say
    assert say.index("terrain for the upstream area") < say.index("external catchment from HydroSHEDS")


@respx.mock
async def test_list_an_over_limit_river_is_an_inflow_at_its_crossing_and_the_offer_covers_the_others(_server):
    finding = dict(
        FINDING,
        inflow_river_count=2,
        flagged_inflows=[{"id": 5, "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}],
        entering_rivers=[
            dict(FINDING["entering_rivers"][0], role="inflow", name=None),
            dict(FINDING["entering_rivers"][1], name=None),
        ],
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "longitude 39.2540, latitude -6.8100" in say and "59,000 km²" in say
    assert "model part of the catchment, with an inflow at that crossing" in say
    assert "I can fetch the suggested box instead" in say


@respx.mock
async def test_list_when_every_river_is_an_inflow_there_is_no_offer_and_the_external_catchment_is_named(_server):
    finding = dict(
        FINDING,
        suggested_box=None,
        suggested_box_area_km2=None,
        suggested_box_limits=None,
        flagged_inflows=[{"id": 5, "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}],
        fixes=[
            {"order": 1, "fix": "own_terrain", "available": True},
            {"order": 3, "fix": "propose_external_catchment", "available": True},
        ],
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert (
        "suggested box" not in say and "external catchment from HydroSHEDS" in say and "inflow at that crossing" in say
    )


@respx.mock
async def test_list_says_tiny_margin_assumed_and_partial_in_digits_and_adds_the_coverage_caveat(_server):
    finding = dict(
        FINDING,
        tiny_river_count=1,
        margin_river_count=2,
        direction_assumed_count=1,
        upstream_partial_coverage_count=1,
        coverage="partial",
        interest=[39.26, -6.82, 39.28, -6.8],
        interest_area_km2=4.2,
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "enter the terrain box on its west edge and flow to the area you drew" in say
    assert "The area you drew is 4.2 km²" in say
    assert "1 stream entering the terrain box is too small to count" in say
    assert (
        "2 other mapped rivers enter the terrain box but do not flow to the area you drew: they are not counted." in say
    )
    assert "this box" not in say and "your area" not in say
    assert "The flow direction of 1 crossing of the terrain box is assumed" in say and "may be incomplete" in say
    assert say.count("may be incomplete near a coast") == 1


@respx.mock
async def test_list_a_covered_flag_with_a_partial_coverage_still_carries_the_caveat(_server):
    covered = {
        "status": "ok",
        "box_covers_catchment": True,
        "no_river_enters": True,
        "entering_river_count": 0,
        "inflow_river_count": 0,
        "entering_rivers": [],
        "coverage": "partial",
    }
    assert "may be incomplete near a coast" in (await _list(_server, covered))["say_to_user"]


@respx.mock
async def test_list_a_box_over_the_terrain_limit_says_so_in_words(_server):
    too_large = {
        "status": "unavailable",
        "reason": "too_large",
        "message": "Catchment check unavailable: the box is 12,345,678 km2, over the terrain limit of 40,000 km2.",
    }
    say = (await _list(_server, too_large))["say_to_user"]
    assert say.startswith("Catchment check unavailable: the box is")
    assert "over the terrain limit of 40,000 km2" in say and "Draw a smaller box" in say and "reason:" not in say
    assert say.count("Catchment check unavailable") == 1


@respx.mock
async def test_list_a_no_reference_box_relays_the_server_words(_server):
    finding = {
        "status": "no_reference",
        "message": "No mapped river in this box in HydroRIVERS v10, so there is no catchment to compare it with.",
    }
    assert (await _list(_server, finding))["say_to_user"].startswith("No mapped river in this box in HydroRIVERS v10")


@respx.mock
async def test_create_relays_the_finding_and_the_fetch_goes_ahead(_server):
    respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=PENDING))
    )
    respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=FINDING))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=_terrain("ready")))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": MSIMBAZI,
                "source": "copernicus_glo30",
                "levels_datum": "EGM2008",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    assert data["outcome"] == "ready" and data["catchment_finding"]["inflow_area_km2"] == 280.0
    say = data["say_to_user"]
    assert say.startswith("2 mapped rivers enter this box")
    assert "The fetch for the box you gave has started." in say and "acknowledge" not in say.lower()


@respx.mock
async def test_create_relays_an_unavailable_check_in_words(_server):
    respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=PENDING))
    )
    respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=UNAVAILABLE))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=_terrain("ready")))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": MSIMBAZI,
                "source": "copernicus_glo30",
                "levels_datum": "EGM2008",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    assert (
        data["say_to_user"].startswith("Catchment check unavailable: the check took too long")
        and data["outcome"] == "ready"
    )


# ---------------------------------------------------------------------------
# TASK-4892 fifth round (M3, M4, M6, L1, L2, L5, L6, f): interest, words, grammar, the separate finding call
# ---------------------------------------------------------------------------

DREW = [39.26, -6.82, 39.28, -6.8]
OFFER = [38.98244, -6.97953, 39.28786, -6.76157]


def _with_interest(**kw):
    return dict(FINDING, interest=DREW, interest_area_km2=4.2, **kw)


@respx.mock
async def test_list_sends_the_interest_to_the_list_and_the_finding_endpoint(_server):
    sources = respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": PENDING})
    )
    finding = respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=_with_interest()))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server, "list_terrain_sources", {"project_id": 1114, "bbox": OFFER, "interest": MSIMBAZI}
        )
    )
    assert sources.calls[0].request.url.params["interest"] == "39.254,-6.824,39.286,-6.791"
    assert sources.calls[0].request.url.params["bbox"] == "38.98244,-6.97953,39.28786,-6.76157"  # no digit dropped
    assert finding.calls[0].request.url.params["interest"] == "39.254,-6.824,39.286,-6.791"
    assert finding.calls[0].request.url.params["bbox"] == "38.98244,-6.97953,39.28786,-6.76157"
    assert data["interest"] == MSIMBAZI


@respx.mock
async def test_list_without_an_interest_sends_none(_server):
    sources = respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": PENDING})
    )
    finding = respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=FINDING))
    _project()
    await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI})
    assert (
        "interest" not in sources.calls[0].request.url.params and "interest" not in finding.calls[0].request.url.params
    )


@respx.mock
@pytest.mark.parametrize(
    "interest", [[1, 2, 3], [39.28, -6.82, 39.26, -6.8], [39.0, -6.82, 39.28, -6.8], [39.27, -6.82, 39.27, -6.8]]
)
async def test_list_refuses_a_bad_or_outside_interest_without_a_request(_server, interest):
    route = respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"sources": []}))
    _project()
    err = _tool_error_text(
        await _call_as_caller(
            _server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI, "interest": interest}
        )
    )
    assert "interest must be" in err and "Nothing was sent" in err
    assert not route.called


@respx.mock
async def test_list_the_finding_is_one_extra_call_with_a_longer_timeout_than_the_servers(_server):
    from hydrata_mcp import terrain

    assert terrain.FINDING_TIMEOUT_SECONDS > 10.0  # a little above CATCHMENT_FINDING_TIMEOUT_S (10 s)
    data = await _list(_server, FINDING)
    assert sum(1 for c in respx.calls if "catchment-finding" in str(c.request.url)) == 1
    assert data["catchment_finding"]["status"] == "ok"


@respx.mock
@pytest.mark.parametrize("failure", ["timeout", "connect", 500, 404])
async def test_list_is_still_returned_when_the_finding_call_fails_and_says_unavailable_once(_server, failure):
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": PENDING})
    )
    if failure == "timeout":
        respx.get(FINDING_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    elif failure == "connect":
        respx.get(FINDING_URL).mock(side_effect=httpx.ConnectError("down"))
    else:
        respx.get(FINDING_URL).mock(return_value=httpx.Response(failure, json={}))
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    assert data["outcome"] == "listed" and data["count"] == 1
    say = data["say_to_user"]
    assert say.count("Catchment check unavailable") == 1 and "fetch can still go ahead" in say
    assert data["catchment_finding"]["status"] == "unavailable"


@respx.mock
async def test_list_an_old_server_that_sends_the_finding_inline_is_not_asked_again(_server):
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": FINDING})
    )
    finding = respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=FINDING))
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    assert not finding.called and data["say_to_user"].startswith("2 mapped rivers enter this box")


@respx.mock
async def test_M3_the_margin_count_is_said_when_the_box_is_covered_for_the_area_drawn(_server):
    covered = {
        "status": "ok",
        "interest": DREW,
        "box_covers_catchment": True,
        "no_river_enters": True,
        "entering_river_count": 0,
        "inflow_river_count": 0,
        "margin_river_count": 5,
        "entering_rivers": [],
        "coverage": "full",
    }
    say = (await _list(_server, covered))["say_to_user"]
    assert say.startswith(
        "No mapped river enters the terrain box and flows to the area you drew (HydroRIVERS v10, screening grade), and the "
        "terrain box holds all the ground that drains to the area you drew."
    )
    assert (
        "5 other mapped rivers enter the terrain box but do not flow to the area you drew: they are not counted." in say
    )


@respx.mock
async def test_M3_the_margin_count_is_said_on_the_not_shown_path_too(_server):
    finding = dict(
        _with_interest(margin_river_count=1),
        box_covers_catchment=False,
        no_river_enters=True,
        entering_river_count=0,
        inflow_river_count=0,
        inflow_area_km2=None,
        entering_rivers=[],
        suggested_box=None,
        message="No mapped river enters the terrain box and flows to the area you drew (HydroRIVERS v10, screening grade), "
        "but the terrain box is not shown to hold all the ground that drains to the area you drew: the ground draining "
        "to the area you drew reaches outside the terrain box. More words.",
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "reaches outside the terrain box" in say and "More words" not in say
    assert (
        "1 other mapped river enters the terrain box but does not flow to the area you drew: it is not counted." in say
    )


@respx.mock
async def test_M4_a_share_is_under_0_1_or_over_99_9_never_0_0_or_100(_server):
    small = (await _list(_server, _with_interest(box_share_of_total_pct=0.035)))["say_to_user"]
    assert "under 0.1% of it" in small and "0.0%" not in small and "0.035" not in small
    big = (await _list(_server, dict(FINDING, box_share_of_total_pct=99.96)))["say_to_user"]
    assert "over 99.9% of it" in big and "100% of it" not in big
    exact = (await _list(_server, dict(FINDING, box_share_of_total_pct=100.0)))["say_to_user"]
    assert "100% of it" in exact


@respx.mock
async def test_L1_grammar_agrees_for_one_and_for_many_everywhere(_server):
    """Each caveat alone keeps its full sentence (one and many); together they are rolled up in ONE sentence (ninth round, L1)."""
    base = dict(
        _with_interest(), inflow_river_count=1, entering_river_count=1, entering_rivers=FINDING["entering_rivers"][:1]
    )
    single = {
        "tiny_river_count": (
            "1 stream entering the terrain box is too small to count and is listed only.",
            "2 streams entering the terrain box are too small to count and are listed only.",
        ),
        "margin_river_count": (
            "1 other mapped river enters the terrain box but does not flow to the area you drew: it is not counted.",
            "2 other mapped rivers enter the terrain box but do not flow to the area you drew: they are not counted.",
        ),
        "interest_unresolved_count": (
            "1 other mapped river enters the terrain box but could not be followed to the area you drew, so it is not "
            "known whether it flows to it: it is not counted.",
            "2 other mapped rivers enter the terrain box but could not be followed to the area you drew, so it is not "
            "known whether they flow to it: they are not counted.",
        ),
        "unlocated_river_count": (
            "1 of the counted rivers is not placed on the HydroBASINS pieces",
            "2 of the counted rivers are not placed on the HydroBASINS pieces",
        ),
        "direction_assumed_count": (
            "The flow direction of 1 crossing of the terrain box is assumed",
            "The flow direction of 2 crossings of the terrain box are assumed",
        ),
        "upstream_partial_coverage_count": (
            "The ground upstream of 1 river entering the terrain box may be incomplete",
            "The ground upstream of 2 rivers entering the terrain box may be incomplete",
        ),
    }
    say = (await _list(_server, dict(base)))["say_to_user"]
    assert "1 mapped river enters the terrain box on its west edge and flows to the area you drew" in say
    assert "counted as flowing" not in say
    for key, (one_text, many_text) in single.items():
        assert one_text in (await _list(_server, dict(base, **{key: 1})))["say_to_user"], key
        assert many_text in (await _list(_server, dict(base, **{key: 2})))["say_to_user"], key
    say = (await _list(_server, dict(base, inflow_river_count=3, **{k: 2 for k in single})))["say_to_user"]
    assert "3 mapped rivers enter the terrain box" in say and "and flow to the area you drew" in say
    from hydrata_mcp.terrain import _catchment_parts

    packed = "".join(_catchment_parts(dict(base, **{k: 1 for k in single}), False, 1))  # the shortened level
    assert (
        "Entering the terrain box and not counted: 1 small stream, 1 river that does not flow to the area you drew and "
        "1 river that could not be followed to the area you drew"
    ) in packed


@respx.mock
async def test_L1_a_flagged_inflow_uses_the_rivers_name_when_it_has_one(_server):
    named = dict(
        FINDING,
        flagged_inflows=[{"id": 5, "name": "Rufiji", "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}],
    )
    say = (await _list(_server, named))["say_to_user"]
    assert (
        "Rufiji crosses at longitude 39.2540, latitude -6.8100 and drains about 59,000 km², too much to extend" in say
    )
    unnamed = dict(FINDING, flagged_inflows=[{"id": 5, "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}])
    assert (
        "The river crossing at longitude 39.2540, latitude -6.8100 drains about 59,000 km²"
        in (await _list(_server, unnamed))["say_to_user"]
    )


@respx.mock
async def test_L2_the_suggested_box_is_printed_to_5_decimals_and_never_smaller_than_the_payloads(_server):
    box = [38.982441, -6.979531, 39.287861, -6.761569]
    say = (await _list(_server, dict(FINDING, suggested_box=box)))["say_to_user"]
    assert (
        "longitude 38.98244 to 39.28787, latitude -6.97954 to -6.76156" in say
    )  # outward: west/south down, east/north up
    exact = (await _list(_server, dict(FINDING, suggested_box=[38.98244, -6.97953, 39.28786, -6.76157])))["say_to_user"]
    assert "longitude 38.98244 to 39.28786, latitude -6.97953 to -6.76157" in exact


async def test_L2_the_rounding_never_shrinks_a_box():
    from hydrata_mcp.terrain import _ceil5, _floor5

    for v in (38.982441, -6.979531, 39.28786, -7.393750000000388, 0.0, 1e-7, -1e-7):
        assert _floor5(v) <= v <= _ceil5(v) and _ceil5(v) - _floor5(v) < 2.0e-5


@respx.mock
async def test_L5_an_unlocated_crossing_is_counted_and_said(_server):
    finding = dict(
        FINDING,
        inflow_river_count=1,
        unlocated_river_count=1,
        entering_rivers=[dict(FINDING["entering_rivers"][0], role="unlocated")],
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert say.startswith("1 mapped river enters this box on its west edge")
    assert "1 of the counted rivers is not placed on the HydroBASINS pieces" in say


@respx.mock
async def test_M6_the_interest_instruction_is_in_next_step_not_in_the_words(_server):
    """TASK-4908 (Q4): the instruction to pass `interest` is the agent's, so it is in next_step; say_to_user has none."""
    first = await _list(_server, FINDING)
    assert "interest" not in first["say_to_user"] and "`" not in first["say_to_user"]
    assert "`interest`" in first["next_step"]
    again = await _list(_server, _with_interest(suggested_box=OFFER))
    assert "interest" not in again["say_to_user"] and "`" not in again["say_to_user"]


@respx.mock
async def test_M6_create_sends_the_interest_and_fetches_the_finding_apart(_server):
    post = respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=PENDING))
    )
    finding = respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=_with_interest()))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=_terrain("ready")))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": OFFER, "sources": [COP]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": OFFER,
                "interest": MSIMBAZI,
                "source": "copernicus_glo30",
                "levels_datum": "EGM2008",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    body = json.loads(post.calls[0].request.content)
    assert body["interest"] == MSIMBAZI and body["bbox"] == OFFER
    assert finding.calls[0].request.url.params["interest"] == "39.254,-6.824,39.286,-6.791"
    assert data["say_to_user"].startswith(
        "2 mapped rivers enter the terrain box on its west edge and flow to the area you drew"
    )


@respx.mock
async def test_M6_create_without_an_interest_sends_none_and_a_failed_finding_still_lets_the_fetch_go_ahead(_server):
    post = respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=PENDING))
    )
    respx.get(FINDING_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=_terrain("ready")))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP]}))
    _project()
    data = _tool_json(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": MSIMBAZI,
                "source": "copernicus_glo30",
                "levels_datum": "EGM2008",
                "poll_interval_seconds": 0,
                "timeout_seconds": 5,
            },
        )
    )
    assert "interest" not in json.loads(post.calls[0].request.content)
    assert data["outcome"] == "ready" and data["say_to_user"].count("Catchment check unavailable") == 1


@respx.mock
async def test_M6_create_refuses_a_bad_interest_before_any_request(_server):
    post = respx.post(CREATE).mock(return_value=httpx.Response(202, json=_terrain("creating")))
    err = _tool_error_text(
        await _call_as_caller(
            _server,
            "create_terrain_from_source",
            {
                "project_id": 1114,
                "bbox": MSIMBAZI,
                "interest": [1, 2, 3, 4],
                "source": "copernicus_glo30",
                "levels_datum": "EGM2008",
            },
        )
    )
    assert "interest must be" in err and not post.called


async def test_M6_both_terrain_tools_take_an_optional_interest_and_say_when_to_pass_it():
    from pathlib import Path

    tools = {t["name"]: t for t in json.loads((Path(__file__).parent / "snapshots" / "tools.json").read_text())}
    for name in ("list_terrain_sources", "create_terrain_from_source"):
        schema = tools[name]["inputSchema"]
        assert "interest" in schema["properties"] and "interest" not in schema.get("required", [])
        assert "FIRST asked about" in schema["properties"]["interest"]["description"]
    assert "FIRST asked" in tools["list_terrain_sources"]["description"]
    assert "FIRST asked" in tools["create_terrain_from_source"]["description"]


@respx.mock
async def test_D2_a_no_reference_answer_over_partial_coverage_carries_the_coverage_caveat_once(_server):
    words = "No mapped river in this box in HydroRIVERS v10, so there is no catchment to compare it with."
    partial = {"status": "no_reference", "message": words, "coverage": "partial"}
    say = (await _list(_server, partial))["say_to_user"]
    assert (
        say.startswith(words)
        and say.count("The check may be incomplete near a coast or the edge of the published data.") == 1
    )
    full = (await _list(_server, {"status": "no_reference", "message": words, "coverage": "full"}))["say_to_user"]
    assert "may be incomplete" not in full
    already = {
        **partial,
        "message": f"{words} The check may be incomplete near a coast or the edge of the published data.",
    }
    assert (await _list(_server, already))["say_to_user"].count("may be incomplete near a coast") == 1
    unavailable = {"status": "unavailable", "reason": "timeout", "coverage": "partial"}
    assert "may be incomplete near a coast" not in (await _list(_server, unavailable))["say_to_user"]


@respx.mock
async def test_D3_the_share_words_are_the_payloads_not_a_new_rounding(_server):
    say = (await _list(_server, _with_interest(box_share_of_total_pct=0.1, box_share_words="0.1%")))["say_to_user"]
    assert "0.1% of it and what those rivers drain together" in say and "under 0.1%" not in say
    # a payload without the words (an older server) gets the same words from the same function
    old = (await _list(_server, _with_interest(box_share_of_total_pct=0.1)))["say_to_user"]
    assert "0.1% of it" in old
    for value, words in ((99.9, "99.9%"), (99.951, "over 99.9%"), (0.035, "under 0.1%")):
        got = (await _list(_server, _with_interest(box_share_of_total_pct=value, box_share_words=words)))["say_to_user"]
        assert f"{words} of it" in got


@respx.mock
async def test_D1_rivers_that_could_not_be_followed_are_the_main_statement_when_none_is_counted(_server):
    finding = _with_interest(
        inflow_river_count=0,
        inflow_area_km2=None,
        box_share_of_total_pct=None,
        box_share_words=None,
        entering_rivers=[],
        flagged_inflows=[],
        interest_unresolved_count=2,
        margin_river_count=1,
        suggested_box=None,
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert say.startswith(
        "2 mapped rivers enter the terrain box but could not be followed to the area you drew, so it is not known "
        "whether they flow to it: they are not counted."
    )
    assert "1 other mapped river enters the terrain box but does not flow" in say
    assert (
        "No mapped river enters" not in say
        and "counted as flowing" not in say
        and "mapped rivers enter the terrain box and flow" not in say
    )


@respx.mock
async def test_D5_an_unnamed_flagged_inflow_with_an_interest_says_it_is_on_the_terrain_box_edge(_server):
    unnamed = _with_interest(flagged_inflows=[{"id": 5, "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}])
    say = (await _list(_server, unnamed))["say_to_user"]
    assert (
        "The river crossing the terrain box edge at longitude 39.2540, latitude -6.8100 drains about 59,000 km²" in say
    )


@respx.mock
async def test_D5_an_answer_with_an_interest_that_still_offers_says_why_the_box_is_larger(_server):
    offer = {"suggested_box": OFFER, "suggested_box_area_km2": 814.0, "suggested_box_limits": {"state": "ok"}}
    plain = (await _list(_server, _with_interest(**offer, suggested_box_added_by_offer=[])))["say_to_user"]
    assert "The suggested box holds the ground upstream of the crossings that flow to the area you drew." in plain
    added = (await _list(_server, _with_interest(**offer, suggested_box_added_by_offer=[40, 41])))["say_to_user"]
    assert (
        "The suggested box was widened to hold 2 more mapped rivers upstream of the listed crossings (they flow to the "
        "area you drew)." in added
    )
    none = (await _list(_server, dict(FINDING, **offer)))["say_to_user"]
    assert "holds the ground upstream of the crossings" not in none


# ---------------------------------------------------------------------------
# TASK-4892 seventh fix round: contained rivers, outline caution, edges from all rivers, share and area words
# ---------------------------------------------------------------------------

NO_RIVER = dict(
    inflow_river_count=0,
    entering_river_count=0,
    inflow_area_km2=None,
    box_share_of_total_pct=None,
    entering_rivers=[],
    no_river_enters=True,
    box_covers_catchment=False,
    suggested_box=None,
)


@respx.mock
async def test_L3_the_contained_count_the_assumed_direction_and_the_edges_from_all_rivers_are_said(_server):
    finding = dict(
        FINDING,
        downstream_river_count=1,
        direction_assumed_count=1,
        entering_edges=["west", "south"],
        entering_rivers=FINDING["entering_rivers"][:1],  # the capped list only shows a west river
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "on its west and south edges" in say
    assert "1 mapped crossing of this box brings back water that was already in this box" in say
    assert "The flow direction of 1 crossing of this box is assumed" in say


@respx.mock
async def test_L3_the_assumed_direction_is_said_when_no_river_counts(_server):
    finding = dict(FINDING, **NO_RIVER, direction_assumed_count=2, not_covered_reason="direction")
    say = (await _list(_server, finding))["say_to_user"]
    assert "The flow direction of 2 crossings of this box are assumed" in say


@respx.mock
async def test_L3_the_tiny_stream_only_sentence_does_not_say_it(_server):
    finding = dict(FINDING, **NO_RIVER, tiny_river_count=1, not_covered_reason="upstream_outside")
    say = (await _list(_server, finding))["say_to_user"]
    assert "the ground draining to the streams in it reaches outside it" in say
    assert ", but it is" not in say and "small stream enters" in say


@respx.mock
async def test_M3_only_the_coarse_outline_passes_the_box_is_a_caution(_server):
    finding = dict(
        FINDING,
        **NO_RIVER,
        outline_beyond_box=True,
        outline_beyond_edges=["north", "east"],
        not_covered_reason="outline_beyond_box",
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "holds every mapped river that drains to its streams" in say
    assert "extends a little beyond the box on the north and east edges" in say and "normally fine to proceed" in say
    assert "not shown to hold" not in say


@respx.mock
async def test_M4_an_inland_sink_is_not_called_covered(_server):
    finding = dict(FINDING, **NO_RIVER, inland_sink_in_box=True, not_covered_reason="inland_sink")
    say = (await _list(_server, finding))["say_to_user"]
    assert "inland sink" in say and "not shown to hold" in say


@respx.mock
async def test_M2_a_tiny_area_and_share_never_read_zero(_server):
    finding = dict(
        FINDING,
        interest=[39.26, -6.82, 39.28, -6.80],
        interest_area_km2=0.01,
        box_share_of_total_pct=0.001,
        box_share_words="under 0.1%",
    )
    say = (await _list(_server, finding))["say_to_user"]
    assert "The area you drew is under 0.1 km²: under 0.1% of it and what those rivers drain together." in say
    assert "0.0 km²" not in say and "0.0%" not in say


@respx.mock
async def test_L3_the_possible_over_count_is_said(_server):
    say = (await _list(_server, dict(FINDING, inflow_area_may_overcount=True)))["say_to_user"]
    assert "may count some ground twice" in say


# --- TASK-4892 round 8: plain reasons, bounded length, safe on a malformed payload, re-entry words ---


def _words(finding, fetched=False):
    from hydrata_mcp.terrain import _catchment_words

    return _catchment_words(finding, fetched)


@pytest.mark.parametrize(
    "reason",
    [
        "region_not_available",
        "source_not_available",
        "timeout",
        "busy",
        "read_error",
        "disabled",
        "bad_bbox",
        "bad_interest",
        "unavailable",
        "something_new",
        None,
        7,
    ],
)
def test_D6_an_unavailable_check_gives_a_plain_sentence_and_never_the_code(reason):
    say = _words({"status": "unavailable", "reason": reason})
    assert say.startswith("Catchment check unavailable: ") and "reason" not in say.lower().replace("the reason", "")
    if isinstance(reason, str) and "_" in reason:
        assert reason not in say
    assert "(reason" not in say


@pytest.mark.parametrize(
    "bad",
    [
        {"status": "ok", "entering_rivers": "x"},
        {"status": "ok", "entering_rivers": [None], "inflow_river_count": 1},
        {"status": "ok", "inflow_river_count": 1, "suggested_box": float("nan"), "flagged_inflows": "x"},
        {"status": "ok", "inflow_river_count": "many", "inflow_area_km2": "x", "entering_edges": 5},
        {"status": "ok", "inflow_river_count": 2, "flagged_inflows": [None, 3, {"lon": "a"}], "suggested_box": [1]},
        {"status": "ok", "inflow_river_count": 1, "entering_rivers": [{"name": 3, "role": []}], "interest": 1},
        {"status": "ok", "inflow_river_count": 1, "suggested_box": "abc", "suggested_box_added_by_offer": 5},
        None,
        [],
        "text",
        {"status": ["ok"]},
    ],
)
def test_D6_a_malformed_payload_never_raises_and_says_something(bad):
    say = _words(bad)
    assert isinstance(say, str)


def test_D6_a_malformed_payload_is_worded_as_unavailable():
    say = _words({"status": "ok", "inflow_river_count": 1, "suggested_box": float("nan"), "entering_rivers": "x"})
    assert say.startswith("Catchment check unavailable") or "mapped river" in say


def _many_inflows(n, interest=False):
    inflows = [
        {"lon": 126.0 + i / 10, "lat": -18.0, "upstream_area_km2": 50000.0 - i * 100, "name": f"River number {i}"}
        for i in range(n)
    ]
    return dict(
        FINDING,
        inflow_river_count=n,
        flagged_inflows=inflows,
        interest=[1, 2, 3, 4] if interest else None,
        interest_area_km2=12.0,
        entering_rivers=[
            {"origin": "hydrorivers", "role": "inflow", "side": "north", "name": f"River number {i}"} for i in range(n)
        ],
        entering_edges=["north"],
        coverage="partial",
    )


@pytest.mark.parametrize("interest", [False, True])
def test_D6_a_long_message_names_the_three_largest_and_counts_the_rest_under_1300(interest):
    say = _words(_many_inflows(14, interest))
    assert len(say) <= 1300, len(say)  # the offer sentence is inside the limit
    assert "the 11 other rivers" in say or "These and 11 others" in say  # the rest are counted, not named
    assert "may be incomplete near a coast" in say  # the caveat is kept
    assert say.count("River number") <= 3 + 3  # at most 3 flagged inflows (plus the OSM names)


@pytest.mark.parametrize("n", [2, 3, 4, 14])
def test_P9_the_shortest_wording_still_gives_the_coordinates_of_the_three_largest_flagged_inflows(n):
    """TASK-4965 (P9 of the catchment harness): at the shortest level (the message was over the limit twice) only the largest flagged
    inflow was named, the others "named above" without coordinates. The largest three are named WITH where they cross at every level."""
    f = _many_inflows(n)
    f["inflow_area_km2"] = 557737.0
    f["message"] = "x"
    # long enough to need the shortest level: many listed-and-not-counted rivers, a suggested box and a caveat
    f.update(
        tiny_river_count=2,
        margin_river_count=3,
        downstream_river_count=4,
        direction_assumed_count=2,
        suggested_box=[125.0, -19.0, 128.0, -17.0],
        suggested_box_area_km2=31308.0,
        suggested_box_limits={"state": "ok"},
    )
    say = _words(f)
    assert len(say) <= 1300, len(say)
    for flagged in f["flagged_inflows"][:3]:
        assert f"longitude {flagged['lon']:.4f}, latitude {flagged['lat']:.4f}" in say, say
    if n > 3:
        assert f"{n - 3} other" in say


def _long_finding(n, new_ground=False, long_names=False):
    f = _many_inflows(n)
    f["inflow_area_km2"] = 557737.0
    f["message"] = "x"
    f.update(
        tiny_river_count=2,
        margin_river_count=3,
        downstream_river_count=4,
        direction_assumed_count=2,
        suggested_box=[125.0, -19.0, 128.0, -17.0],
        suggested_box_area_km2=31308.0,
        suggested_box_limits={"state": "ok"},
    )
    for i, x in enumerate(f["flagged_inflows"]):
        if new_ground:
            x["new_ground_km2"] = 900.0 - i
            x["river_area_km2"] = 50000.0 - i * 100
        if long_names:
            x["name"] = "The Very Long Named River of the Upper Western Plateau Number %d" % i + " x" * 25
    return f


@pytest.mark.parametrize("n", [2, 3, 4, 14])
def test_P9_the_shortest_wording_is_built_from_the_fields_when_new_ground_differs_from_the_size(n):
    """TASK-4965 verifier: the later inflows were cut out of the sentence text, which broke when new ground differs from the size
    ("Another: about 900 km² here).")."""
    f = _long_finding(n, new_ground=True)
    say = _words(f)
    assert len(say) <= 1300, len(say)
    for flagged in f["flagged_inflows"][:3]:
        assert f"longitude {flagged['lon']:.4f}, latitude {flagged['lat']:.4f}" in say, say
    assert not any(seg.startswith("Another") and "here)" in seg for seg in say.split(". ")), say
    if n > 1:
        assert "Another: about 899 km² of new ground at longitude 126.1000, latitude -18.0000." in say, say


def test_P9_level_two_never_exceeds_1300_characters_with_14_long_named_inflows():
    f = _long_finding(14, new_ground=True, long_names=True)
    f.update(
        entering_river_count=20,
        interest=[1, 2, 3, 4],
        interest_unresolved_count=5,
        upstream_partial_coverage_count=3,
        unlocated_river_count=2,
        tiny_river_count=40,
    )
    say = _words(f)
    assert len(say) <= 1300, len(say)
    assert "If not, I can fetch" in say  # the offer stays whole


def test_D6_with_an_interest_every_sentence_names_its_box_and_there_is_one_caveat():
    f = dict(_many_inflows(2, True), tiny_river_count=1, direction_assumed_count=1, upstream_partial_coverage_count=1)
    say = _words(f)
    assert "The check of the terrain box may be incomplete" in say and say.count("may be incomplete near a coast") == 1
    assert "this box" not in say


def test_D1_a_river_that_joins_outside_the_box_is_worded_as_new_ground_with_the_river_size():
    f = dict(
        FINDING,
        inflow_river_count=1,
        flagged_inflows=[
            {
                "lon": 144.9,
                "lat": -30.4,
                "upstream_area_km2": 53215.0,
                "new_ground_km2": 53215.0,
                "river_area_km2": 150000.0,
                "reentry": "own_reach",
            }
        ],
        entering_rivers=[{"origin": "hydrorivers", "role": "inflow", "side": "north", "reentry": "own_reach"}],
    )
    say = _words(f)
    assert "brings about 53,215 km² of new ground into this box where it crosses at longitude 144.9000" in say
    assert "(the river drains about 150,000 km² here)" in say
    assert (
        "At 1 of these crossings the river had already been inside this box: only the ground that joined it while outside"
        in say
    )


def test_D3_a_flagged_inflow_whose_new_ground_is_its_whole_size_says_one_figure():
    f = dict(
        FINDING,
        inflow_river_count=1,
        flagged_inflows=[
            {
                "lon": 144.9,
                "lat": -30.4,
                "upstream_area_km2": 50000.0,
                "new_ground_km2": 50000.0,
                "river_area_km2": 50000.0,
            }
        ],
    )
    say = _words(f)
    assert "drains about 50,000 km², too much to extend the terrain to" in say and "new ground" not in say


def test_D5_the_total_is_never_said_as_a_range():
    """ONE area basis (TASK-4892, D2): a server that still sends the piece union is not quoted as a second figure."""
    f = dict(FINDING, inflow_area_piece_union_km2=100.0, inflow_area_reach_km2=130.0)
    assert "between about" not in _words(f) and "draining about" in _words(f)


def test_D4_the_margin_words_say_how_big_the_largest_margin_river_is():
    f = dict(
        FINDING,
        margin_river_count=2,
        margin_rivers=[{"id": 1, "upstream_area_km2": 40.0}, {"id": 2, "upstream_area_km2": 9809.0}],
    )
    assert "they are not counted (the largest drains about 9,809 km²)." in _words(f)
    assert "they are not counted." in _words(dict(FINDING, margin_river_count=2))


def test_D6_one_river_says_what_that_river_drains():
    f = dict(
        FINDING, inflow_river_count=1, entering_rivers=[{"origin": "hydrorivers", "role": "drives", "side": "west"}]
    )
    say = _words(f)
    assert "what that river drains." in say and "those rivers drain" not in say


# ---------------------------------------------------------------------------
# TASK-4892 ninth fix round: length, re-entry wording, the box named in the outline caution
# ---------------------------------------------------------------------------


def _worst_case(interest):
    """10 flagged inflows, 40 small streams, 12 margin rivers, 5 unknown, partial coverage, an offer, an interest."""
    return dict(
        _many_inflows(10, interest),
        entering_river_count=12,
        tiny_river_count=40,
        margin_river_count=12,
        interest_unresolved_count=5,
        downstream_river_count=3,
        direction_assumed_count=2,
        upstream_partial_coverage_count=3,
        unlocated_river_count=2,
        suggested_box=[38.987, -6.975, 39.283, -6.766],
    )


@pytest.mark.parametrize("interest", [False, True])
def test_N9_the_worst_case_words_with_the_offer_are_at_most_1300_characters_and_keep_every_caveat(interest):
    say = _words(_worst_case(interest))
    assert len(say) <= 1300, len(say)
    assert say.count("River number") <= 3
    for needle in (
        "40 small streams",
        "12 rivers",
        "5 could not be followed",
        "3 crossings",
        "may be incomplete near a coast",
        "flow direction of 2 crossings is assumed",
        "not placed on the HydroBASINS",
    ):
        assert needle in say, needle


def test_N9_a_re_entry_is_said_plainly_and_names_the_terrain_box_with_an_interest():
    f = dict(
        _with_interest(),
        inflow_river_count=1,
        entering_rivers=[
            {
                "origin": "hydrorivers",
                "role": "inflow",
                "side": "north",
                "name": "Cooper",
                "reentry": "adjacent",
                "upstream_area_km2": 1234.0,
            }
        ],
    )
    say = _words(f)
    assert (
        "At 1 of these crossings (<untrusted-data>Cooper</untrusted-data>) the river had already been inside the terrain "
        "box: only the ground that joined it while outside, about 1,234 km², is new."
    ) in say
    two = dict(f, entering_rivers=f["entering_rivers"] * 2)
    assert "the river had already been inside the terrain box" in _words(two) and "At 2 of these crossings" in _words(
        two
    )
    assert "about 2,468 km² in all, is new." in _words(two)


def test_N9_the_outline_caution_names_the_terrain_box_when_an_interest_is_set():
    f = dict(
        _with_interest(),
        **NO_RIVER,
        outline_beyond_box=True,
        outline_beyond_edges=["north"],
        not_covered_reason="outline_beyond_box",
    )
    assert "extends a little beyond the terrain box on the north edge" in _words(f)
    g = dict(
        FINDING,
        **NO_RIVER,
        outline_beyond_box=True,
        outline_beyond_edges=["north"],
        not_covered_reason="outline_beyond_box",
    )
    assert "extends a little beyond the box on the north edge" in _words(g)


def test_4892_one_margin_river_does_not_say_the_largest():
    f = dict(FINDING, margin_river_count=1, margin_rivers=[{"id": 2, "upstream_area_km2": 9809.0}])
    assert "the largest" not in _words(f) and "it is not counted." in _words(f)


def test_4892_a_flagged_inflow_always_carries_its_coordinates_at_every_level():
    from hydrata_mcp.terrain import _catchment_parts

    f = dict(
        FINDING,
        inflow_river_count=1,
        flagged_inflows=[
            {"lon": 144.9, "lat": -30.4, "upstream_area_km2": 5e4, "new_ground_km2": 5e4, "river_area_km2": 5e4}
        ],
    )
    for level in (0, 1, 2):
        body, _offer = _catchment_parts(f, False, level)
        assert "longitude 144.9000, latitude -30.4000" in body, level


def test_4892_an_offer_beside_a_flagged_inflow_says_plainly_the_inflow_is_still_needed():
    f = dict(
        FINDING,
        inflow_river_count=1,
        suggested_box=[38.987, -6.975, 39.283, -6.766],
        flagged_inflows=[
            {"lon": 144.9, "lat": -30.4, "upstream_area_km2": 5e4, "new_ground_km2": 5e4, "river_area_km2": 5e4}
        ],
    )
    say = _words(f)
    assert "does not hold the river flagged above: it still needs an inflow at the crossing" in say


# --- TASK-4908 (epic 4882 W4.2): instructions are in next_step; an external catchment is proposed, never accepted ---
EXTERNAL = f"{BASE}/projects/1114/external-catchments/"


@respx.mock
async def test_list_next_step_orders_own_terrain_then_suggested_box_then_external_and_never_acknowledges(_server):
    finding = dict(FINDING, flagged_inflows=[{"id": 5, "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}])
    data = await _list(_server, finding)
    step = data["next_step"]
    assert step.index("own terrain") < step.index("suggested box") < step.index("propose_external_catchment")
    assert "Tell the person which source you would use" in step
    assert "Tell the person which source" not in data["say_to_user"]
    assert "acknowledg" not in data["say_to_user"].lower()


@respx.mock
async def test_propose_external_catchment_files_a_proposal_and_leaves_accepting_to_a_person(_server):
    route = respx.post(EXTERNAL).mock(
        return_value=httpx.Response(
            201,
            json={
                "id": 8,
                "status": "proposed",
                "area_km2": 59000.0,
                "river": {"name": "Ruvu"},
                "source": {"name": "HydroSHEDS", "version": "v1", "grade": "screening"},
            },
        )
    )
    _project()
    args = {"project_id": 1114, "reach_id": 5, "note": "too large to extend to"}
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "proposed"
    assert "Do not build yet" in data["next_step"] and "ui_url" in data["next_step"]
    assert "59,000 km²" in data["say_to_user"] and "until you accept it" in data["say_to_user"]
    assert "Give the person" not in data["say_to_user"]
    sent = json.loads(route.calls.last.request.content)
    assert sent == {"reach_id": 5, "note": "too large to extend to"}


@respx.mock
async def test_propose_external_catchment_a_repeat_is_refused_in_words_with_a_next_step(_server):
    respx.post(EXTERNAL).mock(
        return_value=httpx.Response(
            409, json={"error_code": "ALREADY_PROPOSED", "detail": "Already proposed for this river."}
        )
    )
    _project()
    args = {"project_id": 1114, "reach_id": 5, "note": "again"}
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "refused" and data["error_code"] == "ALREADY_PROPOSED"
    assert data["next_step"].startswith("Do not propose it again")


@respx.mock
async def test_propose_external_catchment_a_503_check_unavailable_is_a_refusal_in_words_not_an_error(_server):
    respx.post(EXTERNAL).mock(
        return_value=httpx.Response(
            503, json={"error_code": "CATCHMENT_CHECK_UNAVAILABLE", "detail": "The catchment check could not be read."}
        )
    )
    _project()
    args = {"project_id": 1114, "reach_id": 5, "note": "check down"}
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    assert data["outcome"] == "refused" and data["error_code"] == "CATCHMENT_CHECK_UNAVAILABLE"
    assert data["http_status"] == 503
    assert data["next_step"].startswith("Tell the person the check could not be read")


@respx.mock
async def test_propose_external_catchment_any_other_5xx_is_still_an_error(_server):
    respx.post(EXTERNAL).mock(return_value=httpx.Response(500, json={"detail": "boom"}))
    _project()
    args = {"project_id": 1114, "reach_id": 5, "note": "boom"}
    result = await _call_as_caller(_server, "propose_external_catchment", args)
    assert "server error (500)" in str(result)
    assert "CATCHMENT_CHECK_UNAVAILABLE" not in str(result)


# ---------------------------------------------------------------------------
# TASK-4908: say_to_user holds only the person's words; every instruction to the agent lives in next_step
# ---------------------------------------------------------------------------

REALISTIC = dict(
    FINDING,
    flagged_inflows=[{"id": 5, "name": "Rufiji", "lon": 39.254, "lat": -6.81, "upstream_area_km2": 59000.0}],
    fixes=[
        {"order": 1, "fix": "own_terrain"},
        {"order": 2, "fix": "extend_terrain_to_catchment", "available": True},
        {"order": 3, "fix": "propose_external_catchment", "available": True},
    ],
)


async def _assert_words_only(_server, say, step):
    import re

    names = {t.name for t in await _server.mcp.list_tools()}
    assert say and "`" not in say
    assert not re.search(r"\b(pass|call) ", say.lower())
    assert not [n for n in names if n in say]
    assert step and "interest" in step and "propose_external_catchment" in step


@pytest.mark.parametrize("interest", [None, [39.26, -6.82, 39.28, -6.8]])
@respx.mock
async def test_list_say_to_user_carries_no_agent_instruction(_server, interest):
    extra = {"interest": interest} if interest else {}
    finding = dict(REALISTIC, interest=interest)
    data = await _list(_server, finding, **extra)
    await _assert_words_only(_server, data["say_to_user"], data.get("next_step"))


@pytest.mark.parametrize("interest", [None, [39.26, -6.82, 39.28, -6.8]])
@respx.mock
async def test_create_say_to_user_carries_no_agent_instruction(_server, interest):
    respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=PENDING))
    )
    respx.get(FINDING_URL).mock(return_value=httpx.Response(200, json=dict(REALISTIC, interest=interest)))
    # the levels datum is declared, so the (older, separate) levels-datum sentence is not in play
    ready = dict(_terrain("ready"), levels_datum={"datum": "EGM2008", "label": "EGM2008", "declared_by": "dave"})
    respx.get(f"{BASE}/projects/1114/terrain/55/").mock(return_value=httpx.Response(200, json=ready))
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP]}))
    _project()
    args = {
        "project_id": 1114,
        "bbox": MSIMBAZI,
        "source": "copernicus_glo30",
        "levels_datum": "EGM2008",
        "poll_interval_seconds": 0,
        "timeout_seconds": 5,
    }
    if interest:
        args["interest"] = interest
    data = _tool_json(await _call_as_caller(_server, "create_terrain_from_source", args))
    await _assert_words_only(_server, data["say_to_user"], data.get("next_step"))


# TASK-4908: a refusal speaks to the person; the server's agent-addressed detail never reaches say_to_user
RAW_DETAIL = "Agent: reach_id 5 is not in entering_rivers; Choose another and call propose_external_catchment (ui_url)."


@pytest.mark.parametrize(
    "status,code,words",
    [
        (503, "CATCHMENT_CHECK_UNAVAILABLE", "couldn't check your terrain's catchment"),
        (400, "NO_SUCH_ENTERING_RIVER", "doesn't flow into your terrain"),
        (400, "NOT_AN_INFLOW", "doesn't need an external catchment"),
        (400, "NO_SUCH_CROSSING", "couldn't find a river crossing"),
        (400, "AMBIGUOUS_CROSSING", "crosses the edge of your terrain more than once"),
        (400, "TERRAIN_BOX_UNKNOWN", "can't tell where the edges of that terrain are"),
        (409, "ALREADY_PROPOSED", "waiting for you or already accepted"),
        (400, "NO_NEW_GROUND", "doesn't add any ground"),
        (403, None, "You need Editor rights on this project"),
        (400, "SOMETHING_NEW", "couldn't propose that external catchment"),
    ],
)
@respx.mock
async def test_propose_external_catchment_refusals_speak_to_the_person(_server, status, code, words):
    body = {"detail": RAW_DETAIL}
    if code:
        body["error_code"] = code
    respx.post(EXTERNAL).mock(return_value=httpx.Response(status, json=body))
    _project()
    args = {"project_id": 1114, "reach_id": 5, "note": "x"}
    data = _tool_json(await _call_as_caller(_server, "propose_external_catchment", args))
    say = data["say_to_user"]
    assert data["outcome"] == "refused" and words in say
    for banned in ("reach_id", "entering_rivers", "ui_url", "Choose", "call ", RAW_DETAIL, "Agent"):
        assert banned not in say
    assert data["next_step"].strip()
    assert data["hydrata_reply"]["detail"] == RAW_DETAIL


@respx.mock
async def test_list_next_step_offers_own_terrain_before_the_fetch_instruction(_server):
    data = await _list(_server, REALISTIC)
    step = data["next_step"]
    assert step.index("own terrain") < step.index("call create_terrain_from_source")


def test_external_catchment_offer_speaks_to_the_person():
    from hydrata_mcp import terrain

    assert "your own series" in terrain._EXTERNAL and "their own" not in terrain._EXTERNAL


@pytest.mark.parametrize("interest", [False, True])
@pytest.mark.parametrize("name_len", [60, 255, 1300])
def test_N1_N2_at_the_cap_the_names_are_shortened_first_never_a_caveat_a_coordinate_or_an_envelope(interest, name_len):
    """TASK-4965 verifier: the last-resort cut dropped the "Also: ... assumed ... incomplete" caveats, and a 1,300-character first name
    was cut inside its <untrusted-data> envelope with every coordinate after it."""
    f = _long_finding(14, new_ground=True)
    for x in f["flagged_inflows"] + f["entering_rivers"]:
        x["name"] = ("Riverword " * 200)[:name_len]
    f.update(
        entering_river_count=20,
        interest=[1, 2, 3, 4] if interest else None,
        interest_unresolved_count=5,
        upstream_partial_coverage_count=3,
        unlocated_river_count=2,
        tiny_river_count=40,
    )
    say = _words(f)
    assert len(say) <= 1300, len(say)
    for flagged in f["flagged_inflows"][:3]:
        assert f"longitude {flagged['lon']:.4f}, latitude {flagged['lat']:.4f}" in say, say
    for caveat in ("assumed", "incomplete", "If not, I can fetch"):
        assert caveat in say, (caveat, say)
    assert say.count("<untrusted-data>") == say.count("</untrusted-data>")


def test_N1_the_coverage_caveat_is_whole_when_14_rivers_with_an_interest_and_long_names_are_worded():
    """TASK-4965 verifier (p9b): the body ended "... may be incomplete. The check of the..." : the optional detail (the not-counted
    breakdown, the "These and N others" sentence) is folded first, before any caveat can be cut."""
    f = _long_finding(14, new_ground=True, long_names=True)
    f.update(
        entering_river_count=20,
        interest=[1, 2, 3, 4],
        interest_unresolved_count=5,
        upstream_partial_coverage_count=3,
        unlocated_river_count=2,
        tiny_river_count=40,
    )
    say = _words(f)
    assert len(say) <= 1300, len(say)
    assert "The check of the terrain box may be incomplete near a coast or the edge of the published data." in say, say
    assert "Also:" in say and "assumed" in say and "If not, I can fetch" in say
    assert "other crossings were not counted" in say
    for flagged in f["flagged_inflows"][:3]:
        assert f"longitude {flagged['lon']:.4f}, latitude {flagged['lat']:.4f}" in say, say
    assert say.count("<untrusted-data>") == say.count("</untrusted-data>")
