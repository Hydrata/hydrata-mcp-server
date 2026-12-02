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
    "box_area_km2": 12.9,
    "box_share_pct": 4.6,
    "box_covers_catchment": False,
    "upstream_area_km2": 280.0,
    "coverage": "full",
    "reference": {"source": "HydroSHEDS", "version": "v1", "grade": "screening"},
    "entering_rivers": [
        {
            "origin": "hydrorivers",
            "source": "HydroRIVERS",
            "side": "west",
            "name": "Msimbazi River",
            "upstream_area_km2": 263.6,
        },
        {
            "origin": "hydrorivers",
            "source": "HydroRIVERS",
            "side": "west",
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
    "message": "Catchment check unavailable (reason: timeout).",
}
MSIMBAZI = [39.254, -6.824, 39.286, -6.791]


@respx.mock
async def test_list_relays_the_catchment_finding_data_first_and_asks_without_acknowledging(_server):
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": FINDING})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    assert data["catchment_finding"]["upstream_area_km2"] == 280.0
    say = data["say_to_user"]
    assert say.startswith("This box is 12.9 km² of a catchment of about 280 km² (HydroSHEDS v1, screening grade).")
    assert (
        "Msimbazi River" in say
        and "Ng'ombe River" in say
        and "west edge" in say
        and "direction not yet verified" in say
    )
    assert say.index("Do you have terrain for the upstream area?") < say.index(
        "longitude 38.987 to 39.283, latitude -6.975 to -6.766, about 756 km²"
    )
    assert " N," not in say and " E," not in say and "2 mapped rivers enter" in say and "Two" not in say
    assert "acknowledge" not in say.lower() and "cut" not in say.lower().split()
    assert data["summary"]["catchment_finding"]["upstream_area_km2"] == 280.0


@respx.mock
async def test_list_says_catchment_check_unavailable_and_the_fetch_can_go_ahead(_server):
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": UNAVAILABLE})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    assert data["say_to_user"].startswith("Catchment check unavailable (reason: timeout)")
    assert "fetch can still go ahead" in data["say_to_user"] and data["outcome"] == "listed"


@respx.mock
async def test_list_without_a_finding_is_unchanged(_server):
    respx.get(SOURCES).mock(return_value=httpx.Response(200, json={"bbox": SULLIVANS, "sources": [GA, COP]}))
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": SULLIVANS}))
    assert "catchment_finding" not in data and "catchment" not in data["say_to_user"].lower()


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
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": over})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    say = data["say_to_user"]
    assert "over the terrain limit" in say and "terrain of the upstream area" in say
    assert "90,000 km²" in say and "40,000 km²" in say and "smaller box" not in say
    assert say.index("terrain of the upstream area") < say.index("external catchment from HydroSHEDS")


@respx.mock
async def test_list_a_box_with_no_entering_river_says_only_that(_server):
    covered = {
        "status": "ok",
        "box_covers_catchment": True,
        "upstream_area_km2": None,
        "entering_river_count": 0,
        "entering_rivers": [],
        "reference": {"source": "HydroSHEDS", "version": "v1", "grade": "screening", "area_km2": 40.9},
        "message": "No mapped river enters this box (HydroRIVERS v10, screening grade).",
    }
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": covered})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    say = data["say_to_user"]
    assert say.startswith("No mapped river enters this box (HydroRIVERS v10, screening grade).")
    assert "of a catchment" not in say and "suggested box" not in say


@respx.mock
async def test_list_counts_are_digits(_server):
    rivers = [{"origin": "hydrorivers", "source": "HydroRIVERS", "side": "west", "name": f"R{i}"} for i in range(3)]
    one = rivers[:1]
    for entering, words in ((rivers, "3 mapped rivers enter"), (one, "1 mapped river enters")):
        respx.get(SOURCES).mock(
            return_value=httpx.Response(
                200,
                json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": dict(FINDING, entering_rivers=entering)},
            )
        )
        _project()
        data = _tool_json(
            await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI})
        )
        assert words in data["say_to_user"] and "One" not in data["say_to_user"] and "Three" not in data["say_to_user"]


@respx.mock
async def test_create_relays_the_finding_and_the_fetch_goes_ahead(_server):
    respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=FINDING))
    )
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
    assert data["outcome"] == "ready" and data["catchment_finding"]["upstream_area_km2"] == 280.0
    say = data["say_to_user"]
    assert say.startswith("This box is 12.9 km² of a catchment of about 280 km²")
    assert "The fetch for the box you gave has started." in say and "acknowledge" not in say.lower()


@respx.mock
async def test_create_relays_an_unavailable_check_in_words(_server):
    respx.post(CREATE).mock(
        return_value=httpx.Response(202, json=dict(_terrain("creating"), catchment_finding=UNAVAILABLE))
    )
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
        data["say_to_user"].startswith("Catchment check unavailable (reason: timeout)") and data["outcome"] == "ready"
    )


@respx.mock
async def test_list_a_small_box_with_no_entering_river_says_what_is_known_and_offers_the_extend(_server):
    small = dict(
        FINDING,
        box_area_km2=29.3,
        box_share_pct=71.6,
        upstream_area_km2=40.9,
        entering_river_count=0,
        entering_rivers=[],
        suggested_box_basis="hydrobasins_piece",
        reference={"source": "HydroSHEDS", "version": "v1", "grade": "screening", "area_agrees": False},
    )
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": small})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    say = data["say_to_user"]
    assert say.startswith(
        "No mapped river enters this box, but the stream in it drains about 41 km² and the box is 29.3 km² "
        "(HydroSHEDS v1, screening grade)."
    )
    assert "of a catchment" not in say and "Do you have terrain for the upstream area?" in say
    assert "may be larger than needed" in say


@respx.mock
async def test_list_a_box_over_the_terrain_limit_says_so_in_words(_server):
    too_large = {
        "status": "unavailable",
        "reason": "too_large",
        "message": "Catchment check unavailable (reason: too_large). The box is 12,345,678 km2, over the terrain limit of 40,000 km2.",
    }
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": too_large})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    say = data["say_to_user"]
    assert say.startswith("Catchment check unavailable (reason: too_large)")
    assert "over the terrain limit of 40,000 km2" in say and "Draw a smaller box" in say


@respx.mock
async def test_list_a_covered_flag_with_entering_rivers_still_names_the_rivers_and_offers_the_box(_server):
    finding = dict(FINDING, box_covers_catchment=True, entering_river_count=2)
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": finding})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    say = data["say_to_user"]
    assert "holds the whole catchment" not in say
    assert "2 mapped rivers enter" in say and "suggested box" in say


@respx.mock
async def test_list_too_large_says_the_unavailable_words_once(_server):
    too_large = {
        "status": "unavailable",
        "reason": "too_large",
        "message": "Catchment check unavailable (reason: too_large). The box is 9 km2, over the terrain limit of 4 km2.",
    }
    respx.get(SOURCES).mock(
        return_value=httpx.Response(200, json={"bbox": MSIMBAZI, "sources": [COP], "catchment_finding": too_large})
    )
    _project()
    data = _tool_json(await _call_as_caller(_server, "list_terrain_sources", {"project_id": 1114, "bbox": MSIMBAZI}))
    assert data["say_to_user"].count("Catchment check unavailable") == 1
