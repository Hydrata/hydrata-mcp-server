"""TASK-4849 / TASK-4031 (rescoped, layering design 2.9): an agent reads the rainfall (IDF) tables and temporal patterns,
previews a design storm and derives one as a TimeSeries. Recorded shapes: the IDF table doc and the preview reply are the
live replies of project 1 (table 7, 1% AEP, 60 min), trimmed; the design-criteria doc is hydrology's criteria doc
(rainfall_tables with grade and bands, rainfall_picks); the derive reply is the TimeSeries serializer's shape
(hydrology.serializers_v2) around the real compute_design_storm dict. A derive POST is CSRF-blocked for an agent key on the
dev box, so derive mode is proved from these recorded shapes."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from tests.helpers import BASE, _call_as_caller, _tool_json, reload_server

pytestmark = pytest.mark.asyncio

P = f"{BASE}/projects/42"
TABLES = f"{P}/idf-tables/"
TABLE7 = f"{TABLES}7/"
PATTERNS = f"{P}/temporal-patterns/"
CRITERIA = f"{P}/design-criteria/"
STORM = f"{P}/time-series/derive-design-storm/"
SRC = Path(__file__).resolve().parent.parent / "hydrata_mcp"

DURATIONS = [5, 10, 15, 30, 60, 120]
ARIS = [1.0, 2.0, 5.0, 10.0, 25.0, 50.0, 100.0]
# intensities mm/hr per duration row, one column per return period
INTENSITY = [
    [60.0, 84.0, 108.0, 132.0, 168.0, 192.0, 228.0],
    [48.0, 60.0, 78.0, 96.0, 120.0, 144.0, 162.0],
    [36.0, 48.0, 64.0, 76.0, 96.0, 116.0, 136.0],
    [28.0, 34.0, 44.0, 54.0, 68.0, 80.0, 94.0],
    [17.0, 21.0, 27.0, 33.0, 42.0, 49.0, 57.0],
    [10.0, 12.5, 16.0, 19.5, 25.0, 29.5, 34.0],
]
TABLE = {
    "id": 7,
    "name": "Verifier 4959 NOAA upload",
    "source": "csv_import",
    "source_key": "csv_import",
    "authored_grant": None,
    "authored_client": "",
    "authored_method": None,
    "climate_scenario": "baseline",
    "is_variant": False,
    "base": None,
    "scale_factor": 1.0,
    "durations_min": DURATIONS,
    "return_periods_yr": ARIS,
    "intensities_mm_per_hr": INTENSITY,
    "effective_intensities": INTENSITY,
    "provenance": {
        "layout": "noaa_pfds",
        "location": {"lat": 39.7392, "lon": -104.9903},
        "stated_source": "NOAA Atlas 14 PFDS, Denver",
        "original": {"kind": "depth", "unit": "mm", "values": [[5.0, 7.0]]},
    },
    "created_at": "2026-12-04T12:25:04.390546Z",
    "project": 42,
}
CRITERIA_DOC = {
    "rainfall_table": 7,
    "rainfall_tables": [
        {"id": 7, "grade": "A", "display_grade": "Engineer", "source_name": "csv_import", "bands": ["short", "long"]}
    ],
    "rainfall_picks": {"short": {"table": 7, "by": "person"}, "long": {"table": 7, "by": "auto"}},
}
PREVIEW_OK = {
    "mode": "preview",
    "idf_table_id": 7,
    "previews": [
        {
            "pattern": "alternating_block",
            "pattern_type": "alternating_block",
            "ari": 99.49916247342207,
            "aep": 1.0,
            "duration_min": 60,
            "timestep_min": 10,
            "total_depth_mm": 56.91986599574753,
            "name": "Verifier 4959 NOAA upload 99yr 1hr",
            "source": "design_storm|pattern=alternating_block|idf_table_id=7|ari=99.50yr|aep=1.0000pct",
            "rowData": [
                {"timestamp": "2000-01-01T00:00:00+00:00", "value": 19.979966},
                {"timestamp": "2000-01-01T00:10:00+00:00", "value": 19.979966},
                {"timestamp": "2000-01-01T00:20:00+00:00", "value": 55.879799},
                {"timestamp": "2000-01-01T00:30:00+00:00", "value": 161.819698},
                {"timestamp": "2000-01-01T00:40:00+00:00", "value": 63.879799},
                {"timestamp": "2000-01-01T00:50:00+00:00", "value": 19.979966},
            ],
            "persisted": False,
        }
    ],
}
NEGATIVE_PREVIEW = {
    "mode": "preview",
    "previews": [{**PREVIEW_OK["previews"][0], "rowData": [{"timestamp": "2000-01-01T00:00:00+00:00", "value": -4.0}]}],
}
DERIVED = {
    "id": 31,
    "name": "Verifier 4959 NOAA upload 99yr 1hr",
    "source": "design_storm|pattern=alternating_block|idf_table_id=7|ari=99.50yr|aep=1.0000pct|duration_min=60|total_depth_mm=56.9199",
    "description": "Design storm from table 7: 1% AEP, 60 min, total depth 56.92 mm",
    "series_type": "hyetograph",
    "units": "mm/hr",
    "rainfall_basis": "gross",
    "event_kind": "design",
    "pattern": "alternating_block",
    "derived_from_idf": 7,
    "authored_grant": 12,
    "authored_client": "claude-desktop",
    "authored_method": "design_storm",
    "summary": {"n_rows": 6, "peak_value": 161.82},
    "data": {"rowData": PREVIEW_OK["previews"][0]["rowData"]},
}
ARGS = {"project_id": 42, "idf_table_id": 7, "aep_pct": 1.0, "duration_min": 60, "timestep_min": 10}


@pytest.fixture
def _server(env_vars):
    return reload_server()


def _bodies(route):
    return [json.loads(c.request.content) for c in route.calls]


@respx.mock
async def test_get_idf_table_lists_depths_by_aep_and_duration_with_source_grade_and_pick(_server):
    respx.get(TABLES).mock(return_value=httpx.Response(200, json={"count": 1, "next": None, "results": [TABLE]}))
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=CRITERIA_DOC))
    data = _tool_json(await _call_as_caller(_server, "get_idf_table", {"project_id": 42}))
    t = data["tables"][0]
    assert t["grade"] == "Engineer" and t["chosen_for_bands"] == {"short": "person", "long": "auto"}
    assert t["source_key"] == "csv_import" and "NOAA Atlas 14 PFDS, Denver" in json.dumps(t["provenance"])
    # 60 min row, 1.0 yr column: 17 mm/hr x 60 / 60 = 17 mm; 2 yr / AEP 39.35 %
    assert t["depth_mm"][DURATIONS.index(60)][0] == 17.0
    assert t["aep_pcts"][0] == 63.21 and t["return_periods_yr"] == ARIS
    assert data["chosen_table_id"] == 7 and "Australia" in data["coverage"] and "arr_bom_2016" in data["coverage"]


@respx.mock
async def test_get_idf_table_one_table_survives_a_missing_criteria_doc(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    respx.get(CRITERIA).mock(return_value=httpx.Response(403, json={"detail": "no"}))
    data = _tool_json(await _call_as_caller(_server, "get_idf_table", {"project_id": 42, "table_id": 7}))
    assert [t["id"] for t in data["tables"]] == [7] and data["tables"][0]["grade"] is None
    assert "no tool sets it" in data["say_to_user"]


@respx.mock
async def test_get_idf_table_empty_project_says_so(_server):
    respx.get(TABLES).mock(return_value=httpx.Response(200, json={"count": 0, "next": None, "results": []}))
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json={}))
    data = _tool_json(await _call_as_caller(_server, "get_idf_table", {"project_id": 42}))
    assert data["tables"] == [] and "no rainfall (IDF) table" in data["say_to_user"]


@respx.mock
async def test_list_temporal_patterns_gives_items_and_the_built_in_keys(_server):
    item = {
        "id": 3,
        "name": "Mine",
        "pattern_type": "custom",
        "pattern_key": "custom",
        "source": "typed",
        "description": None,
        "authored_grant": None,
        "data": {"rowData": [{"t": 0, "v": 1}, {"t": 1, "v": 2}]},
    }
    respx.get(PATTERNS).mock(return_value=httpx.Response(200, json={"count": 1, "next": None, "results": [item]}))
    data = _tool_json(await _call_as_caller(_server, "list_temporal_patterns", {"project_id": 42}))
    assert data["items"][0]["n_points"] == 2 and data["items"][0]["written_by_agent"] is False
    keys = [p["key"] for p in data["built_in_patterns"]]
    assert "alternating_block" in keys and "custom" not in keys and len(keys) == 10
    assert "ten patterns per duration" in data["say_to_user"]


@respx.mock
async def test_preview_sends_preview_mode_and_tells_the_table_depth_and_peak(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    route = respx.post(STORM).mock(return_value=httpx.Response(200, json=PREVIEW_OK))
    data = _tool_json(await _call_as_caller(_server, "preview_design_storm", ARGS))
    assert _bodies(route)[0]["mode"] == "preview"
    assert data["outcome"] == "previewed" and data["persisted"] is False
    assert data["hyetograph"]["peak_intensity_mm_per_hr"] == 161.819698 and len(data["hyetograph"]["rows"]) == 6
    assert "56.9" in data["say_to_user"] and "Nothing is stored" in data["say_to_user"]
    assert "warnings" not in data


@respx.mock
async def test_preview_warns_of_negative_rain(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    respx.post(STORM).mock(return_value=httpx.Response(200, json=NEGATIVE_PREVIEW))
    data = _tool_json(await _call_as_caller(_server, "preview_design_storm", ARGS))
    assert data["warnings"][0]["code"] == "negative_rain"


@respx.mock
@pytest.mark.parametrize("tool", ["preview_design_storm", "derive_design_storm"])
@pytest.mark.parametrize("change", [{"duration_min": 1440, "timestep_min": 60}, {"aep_pct": 0.001}])
async def test_outside_the_table_is_refused_and_nothing_is_posted(_server, tool, change):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    route = respx.post(STORM).mock(return_value=httpx.Response(200, json=PREVIEW_OK))
    data = _tool_json(await _call_as_caller(_server, tool, {**ARGS, **change}))
    assert data["outcome"] == "refused" and data["code"] == "outside_table" and data["persisted"] is False
    assert route.call_count == 0 and "clamp" in data["detail"]


@respx.mock
async def test_derive_previews_then_derives_and_tells_the_stored_series_and_its_provenance(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    route = respx.post(STORM).mock(
        side_effect=[httpx.Response(200, json=PREVIEW_OK), httpx.Response(201, json=DERIVED)]
    )
    data = _tool_json(await _call_as_caller(_server, "derive_design_storm", {**ARGS, "name": " Storm A "}))
    first, second = _bodies(route)
    assert first["mode"] == "preview" and second["mode"] == "derive" and second["name"] == "Storm A"
    s = data["series"]
    assert data["outcome"] == "derived" and data["persisted"] is True and s["id"] == 31
    assert s["rainfall_basis"] == "gross" and s["event_kind"] == "design" and s["units"] == "mm/hr"
    assert s["derived_from_idf"] == 7 and s["authored_grant"] == 12 and s["n_rows"] == 6
    assert "attaches it to nothing" not in data["say_to_user"] and "person's act" in data["rule"]


@respx.mock
async def test_derive_refuses_negative_rain_and_sends_no_derive_post(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    route = respx.post(STORM).mock(return_value=httpx.Response(200, json=NEGATIVE_PREVIEW))
    data = _tool_json(await _call_as_caller(_server, "derive_design_storm", ARGS))
    assert data["code"] == "negative_rain" and data["persisted"] is False
    assert [b["mode"] for b in _bodies(route)] == ["preview"]


@respx.mock
async def test_a_drf_400_body_is_told_by_name(_server):
    respx.get(TABLE7).mock(return_value=httpx.Response(200, json=TABLE))
    respx.post(STORM).mock(
        return_value=httpx.Response(400, json={"timestep_min": ["Ensure this value is greater than or equal to 1."]})
    )
    result = await _call_as_caller(_server, "preview_design_storm", ARGS)
    body = result["content"][0]["text"]
    assert "timestep_min" in body and "greater than or equal to 1" in body


async def test_there_is_no_attach_accept_or_table_write_path_in_the_source():
    src = (SRC / "design_rainfall.py").read_text()
    code = src.split('"""', 2)[2]
    assert "attach-design-storm" not in code and '"attach"' not in code and "client.patch" not in code
    assert "import-csv" not in code and "idf-tables/derive" not in code
    assert code.count("client.post") == 1


async def test_the_tool_docs_carry_the_arr_coverage_and_say_where_the_ifd_comes_from(_server):
    tools = {t.name: t for t in await _server.mcp.list_tools()}
    for name in ("get_idf_table", "preview_design_storm", "derive_design_storm"):
        doc = tools[name].description
        assert "ARR 2019 covers Australia" in doc and "2016 IFD" in doc and "does not fetch the IFD" not in doc, name
        assert "the ARR Data Hub fetch brings the IFD" in doc, name
    assert "ten temporal patterns per duration are NOT listed" in tools["list_temporal_patterns"].description


# ---- TASK-5147 (epic 5142 W1; D3): the IFD datasets the ARR Data Hub gave, and the engineer's choice -------------------------------------

IFD_LIST = json.loads((Path(__file__).resolve().parent / "fixtures" / "ifd_list_towradgi_5147.json").read_text())
IFD_BUDGET_BYTES = 20_000
IFD_RECORD = {
    "id": 9,
    "fetched_at": "2026-12-11T09:00:00+00:00",
    "point": {"lat": -34.38, "lon": 150.9},
    "acknowledged": False,
}


def _ifd_criteria(ifd):
    return {
        "minor_aep_pct": 10,
        "major_aep_pct": 1,
        "tc_formula": None,
        "rainfall_table": None,
        "warnings": [],
        "design_data": {
            "present": True,
            "record": IFD_RECORD,
            "fetching": False,
            "fetch_point": None,
            "last_fetch": None,
            "ifd": ifd,
        },
    }


@pytest.fixture
def _ifd_server(env_vars):
    return reload_server()


@respx.mock
async def test_ifd_list_size_stays_under_20_kb_for_the_recorded_towradgi_page(_ifd_server):
    """The doc is hydrata's own ``datahub_ifd.list_doc`` for the recorded 11-12-26 page: 29 datasets (3 default, 2 all, 24 climate change)."""
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=_ifd_criteria({**IFD_LIST, "chosen": None})))
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_ifd_server, "get_design_criteria", {"project_id": 42}))
    ifd = data["design_data"]["ifd"]
    assert len(ifd["datasets"]) == 29 and ifd["chosen"] is None
    size = len(json.dumps(ifd).encode())
    assert size < IFD_BUDGET_BYTES, size
    assert len(json.dumps(IFD_LIST).encode()) < IFD_BUDGET_BYTES  # and the API's own list, before the envelope


@respx.mock
async def test_ifd_list_lets_an_agent_explain_each_dataset_and_says_nothing_is_chosen(_ifd_server):
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=_ifd_criteria({**IFD_LIST, "chosen": None})))
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_ifd_server, "get_design_criteria", {"project_id": 42}))
    ifd = data["design_data"]["ifd"]
    illawarra = next(d for d in ifd["datasets"] if d["key"] == "all:illawarra-ifd-depths")
    assert "Illawarra IFD Depths" in illawarra["name"] and illawarra["version"] == "2020_v1"
    assert "Wollongong City Council" in ifd["descriptions"][illawarra["description"]]
    assert (
        ifd["grids"][next(d for d in ifd["datasets"] if d["key"] == "all:bom-ifd-depths")["grid"]]["aeps_pct"][2]
        == 39.35
    )
    assert "Only the engineer chooses" in ifd["rule"] and "nothing is preselected" in ifd["rule"]
    assert "not chosen one" in data["say_to_user"] or "has not chosen" in json.dumps(data)


@respx.mock
async def test_ifd_list_shows_the_choice_with_its_label(_ifd_server):
    chosen = {
        "dataset": "all:illawarra-ifd-depths",
        "label": "ARR Data Hub: Illawarra IFD Depths, fetched 11-12-26",
        "record": 9,
        "idf_table_id": 3,
        "chosen_at": "2026-12-11T10:00:00+00:00",
        "chosen_by": "ann",
        "from_newest_record": True,
    }
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=_ifd_criteria({**IFD_LIST, "chosen": chosen})))
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_ifd_server, "get_design_criteria", {"project_id": 42}))
    got = data["design_data"]["ifd"]["chosen"]
    assert "Illawarra IFD Depths, fetched 11-12-26" in got["label"] and got["chosen_by"] == "ann"
    assert "Illawarra IFD Depths, fetched 11-12-26" in data["say_to_user"]


@respx.mock
async def test_ifd_list_is_absent_for_a_hydrata_without_it(_ifd_server):
    respx.get(CRITERIA).mock(return_value=httpx.Response(200, json=_ifd_criteria(None)))
    respx.get(url__regex=r".*/maps/.*").mock(return_value=httpx.Response(404))
    data = _tool_json(await _call_as_caller(_ifd_server, "get_design_criteria", {"project_id": 42}))
    assert data["design_data"]["ifd"] is None


async def test_the_coverage_text_and_fetch_design_data_say_the_data_hub_brings_the_ifd_and_the_engineer_chooses():
    from hydrata_mcp import design_criteria, design_rainfall

    assert "not fetch the IFD" not in design_rainfall.COVERAGE
    assert "the ARR Data Hub fetch brings the IFD datasets for the point" in design_rainfall.COVERAGE
    assert "engineer chooses one on the Design rainfall panel" in design_rainfall.COVERAGE
    doc = design_criteria.fetch_design_data.__doc__ if hasattr(design_criteria.fetch_design_data, "__doc__") else ""
    src = (Path(design_criteria.__file__)).read_text()
    assert "IFD datasets" in src.split("async def fetch_design_data")[1].split('"""')[1]
