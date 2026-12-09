"""TASK-4872 - an honest "unknown / unresolved" levels datum, and the platform's local geoid separation.

In every TASK-4813 dog-food run the person's sources disagreed (report: EGM2008; delivered field: Z_m_WGS84) and the
builder guessed a datum and a geoid offset (10-15 m, ~90 m, the wrong sign). Hydrata now stores `unresolved[: note]`
(levels_datum.resolved = false) and reports `geoid_separation` (EGM2008 vs the ellipsoid at the project centre).
"""

import json

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

TERRAIN = f"{BASE}/projects/42/terrain/7/"
LEVELS = f"{BASE}/projects/42/levels-datum/"
UNRESOLVED = {
    "datum": "unresolved: report EGM2008, field WGS84",
    "label": "Unresolved: report EGM2008, field WGS84",
    "resolved": False,
    "note": "report EGM2008, field WGS84",
    "declared_by": "dave",
    "declared_at": None,
}
SEP_SENTENCE = (
    "Here the EGM2008 geoid is 27.6 m below the WGS84 ellipsoid (N = -27.6 m), so a WGS84 ellipsoidal "
    "height is 27.6 m lower than the EGM2008 height of the same point (h = H - 27.6 m)."
)
SEPARATION = {
    "model": "EGM2008",
    "n_m": -27.6,
    "ellipsoid_minus_egm2008_m": -27.6,
    "at": [39.25, -6.85],
    "sentence": SEP_SENTENCE,
}


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _ready(**extra):
    return {
        "id": 7,
        "title": "dem",
        "status": "ready",
        "gn_layer": 1,
        "gn_layer_name": "geonode:dem",
        "dem_elev_min": 0.5,
        "dem_elev_max": 80.0,
        "metadata": {"vertical_datum": "EGM2008"},
        "vertical_datum": None,
        "recorded_vertical_datum": None,
        **extra,
    }


async def _get_terrain(srv, record):
    respx.get(TERRAIN).mock(return_value=httpx.Response(200, json=record))
    respx.get(url__regex=r".*/projects/42/?$").mock(return_value=httpx.Response(200, json={"base_map": 7}))
    return _tool_json(
        await _call_as_caller(srv, "get_terrain", {"project_id": 42, "terrain_id": 7, "poll_interval_seconds": 0})
    )


@respx.mock
async def test_get_terrain_unresolved_levels_quote_the_platform_separation(_server):
    data = await _get_terrain(_server, _ready(levels_datum=UNRESOLVED, geoid_separation=SEPARATION))
    say = data["say_to_user"]
    assert "unresolved" in say.lower() and "27.6 m below" in say
    assert "no levels datum" not in say.lower()
    assert data["summary"]["geoid_separation"] == SEPARATION
    assert "set_levels_datum" in data.get("next_step", "")


@respx.mock
async def test_get_terrain_resolved_levels_still_carry_the_separation(_server):
    levels = {
        "datum": "EPSG:3855",
        "label": "EGM2008 height (EPSG:3855)",
        "resolved": True,
        "note": None,
        "declared_by": "dave",
        "declared_at": None,
    }
    data = await _get_terrain(_server, _ready(levels_datum=levels, geoid_separation=SEPARATION))
    assert data["summary"]["geoid_separation"] == SEPARATION
    assert "unresolved" not in data["say_to_user"].lower()


@respx.mock
async def test_get_project_unresolved_levels_quote_the_separation_and_do_not_ask_again(_server):
    respx.get(url__regex=r".*/projects/42/?$").mock(
        return_value=httpx.Response(
            200, json={"id": 42, "base_map": 7, "levels_datum": UNRESOLVED, "geoid_separation": SEPARATION}
        )
    )
    respx.get(url__regex=r".*/projects/42/terrain/?(\?.*)?$").mock(return_value=httpx.Response(200, json=[]))
    data = _tool_json(await _call_as_caller(_server, "get_project", {"project_id": 42}))
    assert data["geoid_separation"] == SEPARATION
    assert "unresolved" in data["say_to_user"].lower() and "27.6 m below" in data["say_to_user"]
    assert "Ask the person which datum" not in data.get("next_step", "")


@respx.mock
async def test_set_levels_datum_unknown_is_sent_and_said_as_unresolved(_server):
    route = respx.patch(LEVELS).mock(
        return_value=httpx.Response(
            200,
            json={
                "project": 42,
                "levels_datum": UNRESOLVED,
                "levels_datum_mismatch": None,
                "terrain": 7,
                "geoid_separation": SEPARATION,
            },
        )
    )
    respx.get(url__regex=r".*/projects/42/?$").mock(return_value=httpx.Response(200, json={"base_map": 7}))
    data = _tool_json(
        await _call_as_caller(
            _server, "set_levels_datum", {"project_id": 42, "levels_datum": "unresolved: report EGM2008, field WGS84"}
        )
    )
    assert json.loads(route.calls[0].request.content) == {"levels_datum": "unresolved: report EGM2008, field WGS84"}
    assert "unresolved" in data["say_to_user"].lower()
    assert "your levels are on unresolved" not in data["say_to_user"].lower()
    assert "27.6 m below" in data["say_to_user"] and "set_levels_datum" in data["next_step"]


async def test_levels_datum_arguments_offer_unknown(_server):
    tools = {t.name: t for t in await _server.mcp.list_tools()}
    for name in ("create_terrain_from_source", "set_levels_datum"):
        schema = json.dumps(tools[name].parameters)
        assert "unknown" in schema and "unresolved" in schema, name


async def test_instructions_say_record_unknown_when_sources_disagree(_server):
    text = _server.mcp.instructions.lower()
    assert "sources disagree" in text and "unknown" in text and "geoid_separation" in text
