"""TASK-4031 (rescoped by the IDF layering design, 2.9) and TASK-4849: an agent reads the project's rainfall tables and
temporal patterns, previews a design storm and derives one as a TimeSeries with its provenance. Thin tools over endpoints Hydrata
already has; nothing here computes rainfall.

get_idf_table          - GET idf-tables/ or idf-tables/<id>/: depths by AEP and duration, source and provenance, which table the
                         person chose in Design criteria. Reads only.
list_temporal_patterns - GET temporal-patterns/: the project's pattern items and the built-in pattern keys a design storm takes.
preview_design_storm   - POST time-series/derive-design-storm/ {mode: 'preview'}: the depth and the hyetograph, nothing stored.
derive_design_storm    - the same with {mode: 'derive'}: stores ONE rainfall TimeSeries (gross rain, a design event), stamped
                         with the agent key like any series an agent writes, so a person reviews it before a build.

Left out on purpose:
* ATTACH. Hydrata's `attach` mode makes the same single TimeSeries as derive; what changes a scenario's input is writing its id
  into a Rainfall feature (rainfalls/<id>/attach-design-storm/, Editor role). That edits a live input, not a draft, so it stays a
  person's act (or the input tools a person already approves).
* IDF-table create (add_idf_table) and the gated derive (idf-tables/derive/, GPEX 3 h and longer; ERA5 is retired). The layering
  design (2.9) lets an agent add a table only as grade 'engineer' under the person's key WITH a stated source, and never below a
  covering table. Hydrata does not enforce that on a write yet: any `source_key` it does not register is an Engineer's table
  (grade A, hydrology.rainfall_sources), and grade A outranks the National (B) sources when a duration band nobody pinned is
  filled automatically (auto_pick_for runs on every table create), so an agent-written table would take the place of a
  national one with no stated source. The CSV import (idf-tables/import-csv/) is a person's upload, with its source stated.
* The ARR temporal patterns (ten per duration). They sit in the ARR Data Hub record, which no endpoint reads; a hydrograph run
  uses them (preview_hydrograph_run). A design storm here uses one pattern shape.
"""

import json
import math
from typing import Annotated, Literal

from fastmcp.exceptions import ToolError

from ._common import _data, _tool, client
from .hydrographs import refusal_text

MAX_PAGES = 5
MAX_ROWS_SHOWN = 288
PATTERNS = (
    "alternating_block",
    "SCS_TYPE_I",
    "SCS_TYPE_IA",
    "SCS_TYPE_II",
    "SCS_TYPE_III",
    "HUFF",
    "HUFF_Q1",
    "HUFF_Q2",
    "HUFF_Q3",
    "HUFF_Q4",
)
PATTERN_NOTES = {
    "alternating_block": "alternating blocks built from the table itself at every duration (the default; exact to the table)",
    "SCS_TYPE_I": "NRCS (SCS) Type I, a 24 h shape",
    "SCS_TYPE_IA": "NRCS (SCS) Type IA, a 24 h shape",
    "SCS_TYPE_II": "NRCS (SCS) Type II, a 24 h shape",
    "SCS_TYPE_III": "NRCS (SCS) Type III, a 24 h shape",
    "HUFF": "Huff, quartile chosen automatically",
    "HUFF_Q1": "Huff first quartile",
    "HUFF_Q2": "Huff second quartile",
    "HUFF_Q3": "Huff third quartile",
    "HUFF_Q4": "Huff fourth quartile",
}
COVERAGE = (
    "Where the rainfall comes from: ARR 2019 (Australian Rainfall and Runoff) covers Australia. Its IFD is the Bureau of "
    "Meteorology 2016 IFD, which a person imports into the project as an IDF table (source key arr_bom_2016); Hydrata does "
    "not fetch the IFD from the ARR Data Hub. The ARR Data Hub record Hydrata does fetch holds the ten temporal patterns per "
    "duration, the storm losses and the ARF parameters (CC BY 4.0; no pre-burst), and a hydrograph run uses them. Outside "
    "Australia there is no ARR: a table is a person's import (NOAA Atlas 14 as noaa_atlas14, or their own CSV) or derived "
    "from the GPEX global surface (3 h and longer), and a hydrograph run uses one pattern. A design storm made here is one "
    "table depth spread by one pattern shape: it is not an ARR ensemble."
)
SOURCE_NOTES = {
    "arr_bom_2016": "the Bureau of Meteorology 2016 IFD as ARR 2019 uses it, imported by a person from its CSV",
    "noaa_atlas14": "NOAA Atlas 14 (PFDS), imported by a person from its CSV",
    "csv_import": "a table a person imported or typed from their own file; the source it states is in `provenance`",
    "gpex_mev_v4": "derived by Hydrata from the GPEX global surface (3 h and longer)",
}
TEXT_PROVENANCE_KEYS = ("source_label", "attribution", "stated_source", "licence", "credit")
TABLE_RULE = (
    "Only a person chooses the rainfall table a project designs on, in Design criteria: no tool sets it. State the table "
    "(its name and source) with every depth you quote."
)
STORM_RULE = (
    "A design storm is gross rain (before losses): the simulation applies none, so a person takes losses into account. Its "
    "clock starts on a convention date, not a real instant. A series an agent writes needs a person's input review before a "
    "build, and attaching it to a scenario's rainfall is a person's act: no tool here attaches it."
)


def _aep_pct(ari_yr: float) -> float:
    return 100.0 * (1.0 - math.exp(-1.0 / ari_yr))


def _label(value: float) -> str:
    return f"{round(value, 2):g}"


def _table_view(table: dict, criteria: dict | None = None) -> dict:
    durations = [d for d in table.get("durations_min") or []]
    aris = [r for r in table.get("return_periods_yr") or []]
    intensity = table.get("effective_intensities") or table.get("intensities_mm_per_hr") or []
    aeps = [round(_aep_pct(r), 2) for r in aris]
    depth = [
        [round(v * d / 60.0, 3) if isinstance(v, (int, float)) else None for v in row]
        for d, row in zip(durations, intensity)
    ]
    prov = table.get("provenance") if isinstance(table.get("provenance"), dict) else {}
    shown = {k: _data(str(prov[k])) for k in TEXT_PROVENANCE_KEYS if prov.get(k)}
    for k in ("layout", "conversion", "series_type", "schema_version"):
        if prov.get(k) is not None:
            shown[k] = prov[k]
    source_key = table.get("source_key")
    criteria = criteria or {}
    meta = next(
        (t for t in criteria.get("rainfall_tables") or [] if isinstance(t, dict) and t.get("id") == table.get("id")), {}
    )
    picks = criteria.get("rainfall_picks") if isinstance(criteria.get("rainfall_picks"), dict) else {}
    return {
        "id": table.get("id"),
        "name": table.get("name"),
        "grade": meta.get("display_grade"),
        "bands": meta.get("bands"),
        "chosen_for_bands": {
            band: pick.get("by")
            for band, pick in picks.items()
            if isinstance(pick, dict) and pick.get("table") == table.get("id")
        },
        "source_key": source_key,
        "where_from": SOURCE_NOTES.get(source_key, "a source Hydrata has no note for: read `provenance`"),
        "provenance": shown,
        "climate_scenario": table.get("climate_scenario"),
        "is_variant": bool(table.get("is_variant")),
        "base": table.get("base"),
        "scale_factor": table.get("scale_factor"),
        "written_by_agent": bool(table.get("authored_grant")),
        "created_at": table.get("created_at"),
        "durations_min": durations,
        "aep_pcts": aeps,
        "return_periods_yr": aris,
        "depth_mm": depth,
        "intensity_mm_per_hr": intensity,
    }


async def _criteria(project_id) -> dict:
    """The Design criteria doc (the grade of each table and who chose one per duration band), or {} (a hint on top of the read:
    it never fails it)."""
    try:
        doc = await client.get(f"/projects/{project_id}/design-criteria/")
    except Exception:  # noqa: BLE001
        return {}
    return doc if isinstance(doc, dict) else {}


@_tool("get_idf_table")
async def get_idf_table(
    project_id: Annotated[int, "The project ID"],
    table_id: Annotated[
        int | None, "One table's id; leave out to list every rainfall (IDF) table of the project"
    ] = None,
) -> str:
    """Read the project's rainfall (IDF) tables, or one: the depth (mm) for each AEP and duration, the intensity (mm/hr), the
    table's grade (Engineer, National or Global), its source key and where it comes from, its provenance (the source label, attribution and the source a person
    stated), whether it is a scaled variant of another (climate change), whether an agent wrote it, and which table the
    person chose in Design criteria. Depths are the table's own cells (intensity x duration / 60), as AEP % (the return
    periods in years are given too). Read-only.
    ARR 2019 covers Australia: its IFD is the Bureau of Meteorology 2016 IFD, which a person imports as a table (Hydrata
    does not fetch the IFD from the ARR Data Hub); its ten temporal patterns per duration, losses and ARF come from the ARR
    Data Hub record and a hydrograph run uses them. Outside Australia a table is a person's import (NOAA Atlas 14 or their
    own CSV) or derived from the GPEX global surface (3 h and longer). No tool adds or derives a table: a person imports one
    in Hydrata, because Hydrata would grade an agent-written table as an Engineer's table (the highest grade) and let it
    take the place of a national one without a stated source. Only a person chooses the table a project designs on.
    """
    criteria = await _criteria(project_id)
    chosen = criteria.get("rainfall_table")
    if table_id is not None:
        doc = await client.get(f"/projects/{project_id}/idf-tables/{table_id}/")
        tables = [doc] if isinstance(doc, dict) else []
    else:
        tables, params = [], {"page": 1, "page_size": 200}
        for _ in range(MAX_PAGES):
            page = await client.get(f"/projects/{project_id}/idf-tables/", params=params)
            rows = page if isinstance(page, list) else (page or {}).get("results", [])
            tables += [r for r in rows if isinstance(r, dict)]
            if not isinstance(page, dict) or not page.get("next"):
                break
            params = dict(params, page=params["page"] + 1)
    views = [_table_view(t, criteria) for t in tables]
    if views:
        say = (
            f"{len(views)} rainfall (IDF) table{'s' if len(views) != 1 else ''}"
            + (
                f"; Design criteria uses table {chosen}"
                if chosen is not None
                else "; none is chosen in Design criteria"
            )
            + f" (`chosen_for_bands` says per duration band whether a person or the automatic choice picked it). {TABLE_RULE} "
            "Depths are mm for each AEP and duration, from the table's own cells."
        )
    else:
        say = f"This project has no rainfall (IDF) table. A person imports or derives one in Hydrata. {TABLE_RULE}"
    return json.dumps(
        {
            "project_id": project_id,
            "tables": views,
            "chosen_table_id": chosen,
            "picks": criteria.get("rainfall_picks"),
            "coverage": COVERAGE,
            "say_to_user": say,
        },
        indent=2,
    )


@_tool("list_temporal_patterns")
async def list_temporal_patterns(
    project_id: Annotated[int, "The project ID"],
) -> str:
    """List the project's temporal pattern items (a pattern is the timing half of a design storm: how a depth spreads over
    time) and the built-in pattern keys preview_design_storm and derive_design_storm take. A pattern is a shape: it fits any
    duration, so there is no list per duration here. Each item: its name, its type (preset, alternating_block or custom),
    the key it uses, its source and how many points its curve has. ARR's ten temporal patterns per duration are NOT listed:
    they sit in the project's ARR Data Hub record, which no endpoint reads; a hydrograph run uses them
    (preview_hydrograph_run). Read-only.
    """
    items, params = [], {"page": 1, "page_size": 200}
    for _ in range(MAX_PAGES):
        page = await client.get(f"/projects/{project_id}/temporal-patterns/", params=params)
        rows = page if isinstance(page, list) else (page or {}).get("results", [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            data = row.get("data") if isinstance(row.get("data"), dict) else {}
            items.append(
                {
                    "id": row.get("id"),
                    "name": row.get("name"),
                    "pattern_type": row.get("pattern_type"),
                    "pattern_key": row.get("pattern_key"),
                    "source": row.get("source"),
                    "description": row.get("description"),
                    "n_points": len(data.get("rowData") or []),
                    "written_by_agent": bool(row.get("authored_grant")),
                }
            )
        if not isinstance(page, dict) or not page.get("next"):
            break
        params = dict(params, page=params["page"] + 1)
    built_in = [{"key": k, "what": v} for k, v in PATTERN_NOTES.items()]
    say = (
        f"{len(items)} temporal pattern item{'s' if len(items) != 1 else ''} in the project; {len(built_in)} built-in keys "
        "a design storm takes (a custom curve cannot be derived by a tool). A pattern is a shape that fits any duration. "
        "ARR's ten patterns per duration are used inside a hydrograph run and are not listed here."
    )
    return json.dumps(
        {"project_id": project_id, "items": items, "built_in_patterns": built_in, "say_to_user": say}, indent=2
    )


def _why(body) -> dict:
    """A DRF validation body ({field: [messages]}) as one R11-shaped detail for refusal_text."""
    if isinstance(body, dict) and not (body.get("detail") or body.get("error")):
        parts = [f"{k}: {' '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in body.items()]
        return {"detail": "; ".join(parts)[:300]}
    return body if isinstance(body, dict) else {}


def _outside(table: dict, duration_min: int, aep_pct: float):
    """What Hydrata would CLAMP to the nearest edge of the table (it does not refuse), as a sentence, or None."""
    durations, aris = table.get("durations_min") or [], table.get("return_periods_yr") or []
    if not durations or not aris:
        return None
    ari = -1.0 / math.log(1.0 - aep_pct / 100.0) if 0 < aep_pct < 100 else None
    gaps = []
    if duration_min < min(durations) or duration_min > max(durations):
        gaps.append(f"a {duration_min} min duration (the table spans {min(durations)} to {max(durations)} min)")
    if ari is not None and (ari < min(aris) * 0.999 or ari > max(aris) * 1.001):
        lo, hi = _label(_aep_pct(min(aris))), _label(_aep_pct(max(aris)))
        gaps.append(f"a {_label(aep_pct)}% AEP (the table spans {hi}% to {lo}% AEP)")
    if not gaps:
        return None
    return (
        f"The table does not cover {' or '.join(gaps)}. Hydrata would not refuse: it would clamp to the nearest edge of the "
        "table, so the depth would be that of a different event."
    )


async def _storm_call(
    mode, project_id, idf_table_id, aep_pct, duration_min, timestep_min, pattern, peak_position, name
):
    payload = {
        "mode": mode,
        "idf_table_id": idf_table_id,
        "aep": aep_pct,
        "duration_min": duration_min,
        "timestep_min": timestep_min,
        "pattern": pattern,
        "peak_position": peak_position,
    }
    if name:
        payload["name"] = name
    path = f"/projects/{project_id}/time-series/derive-design-storm/"
    body, status = await client.post(path, json=payload, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {path}: {str(body)[:300]}")
    return body, status


def _hyetograph(rows: list) -> dict:
    rows = [r for r in rows if isinstance(r, dict)]
    peak = max((r.get("value") or 0 for r in rows), default=0)
    out = {
        "n_rows": len(rows),
        "peak_intensity_mm_per_hr": peak,
        "first_at": rows[0].get("timestamp") if rows else None,
        "last_at": rows[-1].get("timestamp") if rows else None,
    }
    if 0 < len(rows) <= MAX_ROWS_SHOWN:
        out["rows"] = [[r.get("timestamp"), r.get("value")] for r in rows]
    else:
        out["rows_note"] = f"{len(rows)} rows are too many to show: derive_design_storm stores them in the series."
    return out


@_tool("preview_design_storm")
async def preview_design_storm(
    project_id: Annotated[int, "The project ID"],
    idf_table_id: Annotated[int, "The rainfall (IDF) table's id (get_idf_table); use the one the person chose"],
    aep_pct: Annotated[float, "The AEP as a percentage, for example 1 for the 1% AEP"],
    duration_min: Annotated[int, "The duration in whole minutes"],
    timestep_min: Annotated[int, "The output timestep in whole minutes; the duration must be a multiple of it"],
    pattern: Annotated[
        Literal[
            "alternating_block",
            "SCS_TYPE_I",
            "SCS_TYPE_IA",
            "SCS_TYPE_II",
            "SCS_TYPE_III",
            "HUFF",
            "HUFF_Q1",
            "HUFF_Q2",
            "HUFF_Q3",
            "HUFF_Q4",
        ],
        "The pattern key (list_temporal_patterns); default alternating_block, exact to the table",
    ] = "alternating_block",
    peak_position: Annotated[float, "alternating_block only: where the peak falls, 0 to 1 of the duration"] = 0.5,
) -> str:
    """Preview a design storm: the table's depth for the AEP and duration spread over time by a pattern, as a rainfall
    hyetograph (mm/hr). Nothing is stored. Say the table (its name and source), the AEP, the duration, the total depth and
    the peak intensity. Use derive_design_storm to store it. A duration or AEP outside the table is refused here (Hydrata
    itself would clamp it to the table's edge). A design storm is gross rain (before losses) with one pattern shape: it is
    not an ARR ensemble (a hydrograph run uses ARR's ten patterns). Read-only.
    ARR 2019 covers Australia; its IFD is the Bureau of Meteorology 2016 IFD, which a person imports as a table (Hydrata
    does not fetch the IFD from the ARR Data Hub). Outside Australia a table is a person's import or derived from the GPEX
    global surface (3 h and longer).
    """
    table = await client.get(f"/projects/{project_id}/idf-tables/{idf_table_id}/")
    table = table if isinstance(table, dict) else {}
    gap = _outside(table, duration_min, aep_pct)
    if gap:
        return json.dumps(_outside_result(gap, table), indent=2)
    body, status = await _storm_call(
        "preview", project_id, idf_table_id, aep_pct, duration_min, timestep_min, pattern, peak_position, None
    )
    if status >= 400:
        return refusal_text(_why(body), status, "the design storm")
    previews = (body or {}).get("previews") if isinstance(body, dict) else None
    computed = previews[0] if previews and isinstance(previews[0], dict) else {}
    view = _table_view(table)
    result = {
        "outcome": "previewed",
        "persisted": False,
        "idf_table": {
            "id": view["id"],
            "name": view["name"],
            "source_key": view["source_key"],
            "where_from": view["where_from"],
        },
        "aep_pct": computed.get("aep", aep_pct),
        "ari_yr": computed.get("ari"),
        "duration_min": duration_min,
        "timestep_min": timestep_min,
        "pattern": computed.get("pattern", pattern),
        "total_depth_mm": computed.get("total_depth_mm"),
        "hyetograph": _hyetograph(computed.get("rowData") or []),
        "rule": STORM_RULE,
    }
    if _negative(computed.get("rowData")):
        result["warnings"] = [{"code": "negative_rain", "detail": NEGATIVE}]
    result["say_to_user"] = (
        f"Design storm preview: {_label(result['aep_pct'])}% AEP, {duration_min} min, {result['pattern']} pattern, from "
        f"table {view['id']} {_data(str(view['name']))} ({view['where_from']}): total depth {result['total_depth_mm']} mm, peak "
        f"{result['hyetograph']['peak_intensity_mm_per_hr']} mm/hr. Nothing is stored. "
        f"{NEGATIVE + ' ' if result.get('warnings') else ''}{STORM_RULE}"
    )
    return json.dumps(result, indent=2)


NEGATIVE = (
    "The table's depths fall as the duration grows at this AEP, so the pattern gives negative rain somewhere. A person "
    "fixes the table in Hydrata."
)


def _negative(rows) -> bool:
    return any(isinstance(r, dict) and isinstance(r.get("value"), (int, float)) and r["value"] < 0 for r in rows or [])


def _outside_result(gap: str, table: dict) -> dict:
    return {
        "outcome": "refused",
        "code": "outside_table",
        "persisted": False,
        "idf_table": {"id": table.get("id"), "durations_min": table.get("durations_min")},
        "detail": gap,
        "say_to_user": f"Refused the design storm: {gap} Nothing was stored. Choose a duration and AEP the table covers.",
    }


@_tool("derive_design_storm")
async def derive_design_storm(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    idf_table_id: Annotated[int, "The rainfall (IDF) table's id (get_idf_table); use the one the person chose"],
    aep_pct: Annotated[float, "The AEP as a percentage, for example 1 for the 1% AEP"],
    duration_min: Annotated[int, "The duration in whole minutes"],
    timestep_min: Annotated[int, "The output timestep in whole minutes; the duration must be a multiple of it"],
    pattern: Annotated[
        Literal[
            "alternating_block",
            "SCS_TYPE_I",
            "SCS_TYPE_IA",
            "SCS_TYPE_II",
            "SCS_TYPE_III",
            "HUFF",
            "HUFF_Q1",
            "HUFF_Q2",
            "HUFF_Q3",
            "HUFF_Q4",
        ],
        "The pattern key (list_temporal_patterns); default alternating_block, exact to the table",
    ] = "alternating_block",
    peak_position: Annotated[float, "alternating_block only: where the peak falls, 0 to 1 of the duration"] = 0.5,
    name: Annotated[
        str, "The series name; leave out for the generated one (the table, the return period, the duration)"
    ] = "",
) -> str:
    """Derive a design storm and store it as a rainfall time series (a hyetograph in mm/hr, gross rain, a design event)
    with its provenance: the table, the AEP, the duration, the pattern and the total depth are written into the series'
    source and description, and the series carries your agent key like any series an agent writes, so a person reviews it
    before a build. Preview first (preview_design_storm) and say the table, the depth and the peak to the person. It
    stores ONE new series each time and attaches it to nothing: attaching a series to a scenario's rainfall is a person's
    act. Find it again with list_time_series. A duration or AEP outside the table is refused (Hydrata itself would clamp
    it to the table's edge). A design storm is one table depth spread by one pattern shape: it is not an ARR ensemble.
    ARR 2019 covers Australia; its IFD is the Bureau of Meteorology 2016 IFD, which a person imports as a table (Hydrata
    does not fetch the IFD from the ARR Data Hub). Outside Australia a table is a person's import or derived from the GPEX
    global surface (3 h and longer).
    """
    table = await client.get(f"/projects/{project_id}/idf-tables/{idf_table_id}/")
    table = table if isinstance(table, dict) else {}
    gap = _outside(table, duration_min, aep_pct)
    if gap:
        return json.dumps(_outside_result(gap, table), indent=2)
    # preview first (a pure computation): a table whose depths fall with the duration would store negative rain
    checked, status = await _storm_call(
        "preview", project_id, idf_table_id, aep_pct, duration_min, timestep_min, pattern, peak_position, None
    )
    if status >= 400:
        return refusal_text(_why(checked), status, "the design storm")
    previews = checked.get("previews") if isinstance(checked, dict) else None
    if previews and isinstance(previews[0], dict) and _negative(previews[0].get("rowData")):
        refused = _outside_result(NEGATIVE, table)
        refused["code"] = "negative_rain"
        refused["say_to_user"] = f"Refused the design storm: {NEGATIVE} Nothing was stored."
        return json.dumps(refused, indent=2)
    body, status = await _storm_call(
        "derive",
        project_id,
        idf_table_id,
        aep_pct,
        duration_min,
        timestep_min,
        pattern,
        peak_position,
        name.strip() or None,
    )
    if status >= 400:
        return refusal_text(_why(body), status, "the design storm")
    series = body if isinstance(body, dict) else {}
    data = series.get("data") if isinstance(series.get("data"), dict) else {}
    view = _table_view(table)
    result = {
        "outcome": "derived",
        "persisted": True,
        "http_status": status,
        "series": {
            "id": series.get("id"),
            "name": series.get("name"),
            "series_type": series.get("series_type"),
            "units": series.get("units"),
            "rainfall_basis": series.get("rainfall_basis"),
            "event_kind": series.get("event_kind"),
            "pattern": series.get("pattern"),
            "derived_from_idf": series.get("derived_from_idf"),
            "source": series.get("source"),
            "description": series.get("description"),
            "authored_grant": series.get("authored_grant"),
            "authored_client": series.get("authored_client"),
            "authored_method": series.get("authored_method"),
            "summary": series.get("summary"),
            "n_rows": len(data.get("rowData") or []),
        },
        "idf_table": {
            "id": view["id"],
            "name": view["name"],
            "source_key": view["source_key"],
            "where_from": view["where_from"],
        },
        "rule": STORM_RULE,
    }
    result["say_to_user"] = (
        f"Stored design storm series {series.get('id')}: {_label(aep_pct)}% AEP, {duration_min} min, "
        f"{series.get('pattern') or pattern} pattern, from table {view['id']} {_data(str(view['name']))} ({view['where_from']}); its "
        f"source and description carry the table, AEP, duration and total depth. {STORM_RULE} Find it with list_time_series."
    )
    return json.dumps(result, indent=2)
