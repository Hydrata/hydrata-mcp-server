"""TASK-4752 (epic 4674 W7.6): an agent reads a project's Design criteria.

get_design_criteria - the engineer's design basis (hydrata GET /api/v2/anuga/projects/<pid>/design-criteria/): the minor
                      and major storms (AEP), the time of concentration formula (or 'not set'), the runoff coefficients,
                      the rainfall (IDF) table, the minimum time of concentration, whether the sensitivity is shown, the
                      notes, the levels datum, the soil moisture (AMC I / II / III, TASK-5081), the ARR Data Hub record (`design_data`,
                      TASK-5107: present, its date, its storm losses, acknowledged or not; `ifd`, TASK-5147: the IFD datasets and the engineer's choice) and the warnings, each with what dismiss_warning needs. It reads only:
                      only a person changes the criteria (Hydrata refuses an agent key that tries, AGENT_KEY_SCOPE), in
                      the browser. A warning is advice: an agent may dismiss one it has checked (dismiss_warning, subject
                      'design_criteria', the project's id), under the person's grant.
fetch_design_data   - TASK-5107 (epic 5142, D2): ask Hydrata to fetch the ARR Data Hub record (hydrata POST
                      /api/v2/anuga/projects/<pid>/design-data/fetch/). The fetch runs in the background and is written to Project History;
                      the engineer acknowledges the record on the Design rainfall panel (an agent key cannot: 403).
"""

import json
from typing import Annotated

from fastmcp.exceptions import ToolError

from ._common import _data, _tool, client
from ._helpers import _hand_back
from .catchment_network import _refused

NOT_SET = "not set"
CRITERIA_RULE = (
    "Only a person changes the design criteria, in the browser: no tool writes them and Hydrata refuses an agent key "
    "that tries. A warning is advice and never holds anything; an agent may dismiss one it has checked "
    "(dismiss_warning with the warning's subject_type, subject_id and fingerprint), under the person's grant."
)


def _formula(doc: dict):
    value = doc.get("tc_formula")
    names = {f.get("value"): f.get("name") for f in doc.get("tc_formulas") or [] if isinstance(f, dict)}
    return {"value": value, "name": names.get(value, value)} if value else NOT_SET


def _table(doc: dict):
    table_id = doc.get("rainfall_table")
    if table_id is None:
        return NOT_SET
    found = next((t for t in doc.get("rainfall_tables") or [] if isinstance(t, dict) and t.get("id") == table_id), None)
    return {
        "id": table_id,
        "name": _data(str(found.get("name"))) if found else None,
        "derived": bool(found and found.get("derived")),
    }


# TASK-5081: soil moisture before the storm (antecedent moisture condition); a Hydrata older than it is Average (II)
SOIL_WORDS = {"I": "Dry (AMC I)", "II": "Average (AMC II)", "III": "Wet (AMC III)"}


def _soil(doc: dict) -> dict:
    value = doc.get("antecedent_moisture") or "II"
    names = {c.get("value"): c.get("name") for c in doc.get("antecedent_moisture_choices") or [] if isinstance(c, dict)}
    return {"value": value, "name": names.get(value) or SOIL_WORDS.get(value, value)}


def _warning(project_id, w: dict) -> dict:
    return {
        "code": w.get("code"),
        "sentence": _data(str(w.get("sentence") or "")),
        "dismissed": w.get("dismissed"),
        "subject_type": "design_criteria",
        "subject_id": project_id,
        "fingerprint": w.get("fingerprint"),
    }


ACKNOWLEDGE_RULE = (
    "Only the engineer acknowledges the fetched record, with the button on the Design rainfall panel; no tool does and Hydrata "
    "refuses an agent key (403)."
)


def _fetch_entry(entry):
    if not isinstance(entry, dict):
        return None
    error = entry.get("error") if isinstance(entry.get("error"), dict) else None
    asked = entry.get("asked_by") if isinstance(entry.get("asked_by"), dict) else {}
    return {
        "when": entry.get("when"),
        "ok": bool(entry.get("ok")),
        "asked_by": asked.get("kind"),
        "error": {"code": error.get("code"), "detail": _data(str(error.get("detail") or ""))} if error else None,
    }


IFD_RULE = (
    "Only the engineer chooses the IFD dataset, on the Design rainfall panel: there is no default, nothing is preselected and "
    "Hydrata refuses an agent key (403). Explain each dataset to the engineer from its `description` (the Data Hub's own words, by id in `descriptions`) and "
    "its depths; do not choose for them. With no dataset chosen there is no design run. Give the user the link to the panel."
)


def _ifd_description(about) -> str:
    about = about if isinstance(about, dict) else {}
    return _data(" | ".join(f"{k}: {v}" for k, v in about.items() if v))


def ifd_view(ifd) -> dict | None:
    """The IFD datasets the Data Hub gave for the point and the engineer's choice (``design_data.ifd``), small (no depth grids).
    A dataset names its ``grid`` (durations and AEP columns) and its ``description`` (the Data Hub's printed words) by id, so text
    the sets share is sent once."""
    if not isinstance(ifd, dict):
        return None
    chosen = ifd.get("chosen") if isinstance(ifd.get("chosen"), dict) else None
    return {
        "record": ifd.get("record"),
        "fetched": ifd.get("fetched"),
        "unit": ifd.get("unit"),
        "label_format": ifd.get("label_format"),
        "accessed_time_zone": ifd.get("accessed_time_zone"),
        "groups": ifd.get("groups") or {},
        "grids": ifd.get("grids") or {},
        "descriptions": {k: _ifd_description(v) for k, v in (ifd.get("descriptions") or {}).items()},
        "chosen": (
            {
                "dataset": chosen.get("dataset"),
                "label": _data(str(chosen.get("label") or "")),
                "chosen_by": chosen.get("chosen_by"),
                "chosen_at": chosen.get("chosen_at"),
                "from_newest_record": chosen.get("from_newest_record"),
            }
            if chosen
            else None
        ),
        "datasets": [
            {
                "key": d.get("key"),
                "group": d.get("group"),
                "name": _data(str(d.get("name") or "")),
                "version": d.get("version"),
                "accessed": d.get("accessed"),
                "grid": d.get("grid"),
                "description": d.get("description"),
                "depth_mm_at_1pct_aep": d.get("depth_mm_at_1pct_aep"),
            }
            for d in ifd.get("datasets") or []
            if isinstance(d, dict)
        ],
        "skipped": [
            {"key": s.get("key"), "code": s.get("code")} for s in ifd.get("skipped") or [] if isinstance(s, dict)
        ],
        "rule": IFD_RULE,
    }


def design_data_view(doc: dict) -> dict:
    """The ARR Data Hub record as the design-criteria doc gives it (``design_data``), small: the patterns are not here."""
    data = doc.get("design_data")
    data = data if isinstance(data, dict) else {}
    record = data.get("record") if isinstance(data.get("record"), dict) else None
    out = {
        "present": bool(data.get("present")),
        "fetching": bool(data.get("fetching")),
        "fetch_point": data.get("fetch_point"),
        "last_fetch": _fetch_entry(data.get("last_fetch")),
        "ifd": ifd_view(data.get("ifd")),
    }
    if record:
        losses = record.get("losses") if isinstance(record.get("losses"), dict) else {}
        region = record.get("region") if isinstance(record.get("region"), dict) else {}
        patterns = record.get("temporal_patterns") if isinstance(record.get("temporal_patterns"), dict) else {}
        out["record"] = {
            "id": record.get("id"),
            "fetched_at": record.get("fetched_at"),
            "point": record.get("point"),
            "datahub_version": _data(str(record.get("datahub_version") or "")),
            "region": {k: _data(str(v)) for k, v in region.items() if v is not None},
            "storm_losses": {
                "basis": losses.get("basis"),
                "rows": losses.get("rows") or [],
                "not_for_direct_use_in_urban_areas": bool(losses.get("not_for_direct_use_in_urban_areas")),
            },
            "temporal_pattern_region": _data(str(patterns.get("code") or "")),
            "ifd_datasets": record.get("ifd_datasets"),
            "acknowledged": bool(record.get("acknowledged")),
            "acknowledged_at": record.get("acknowledged_at"),
            "acknowledged_by": record.get("acknowledged_by"),
        }
    return out


def criteria_view(project_id, doc: dict) -> dict:
    """What the tool answers from the API's doc."""
    warnings = [_warning(project_id, w) for w in doc.get("warnings") or [] if isinstance(w, dict)]
    return {
        "project_id": project_id,
        "storms": {"minor_aep_pct": doc.get("minor_aep_pct"), "major_aep_pct": doc.get("major_aep_pct")},
        "tc_formula": _formula(doc),
        "peak_flow_method": doc.get("peak_flow_method"),
        "runoff_c": {"minor": doc.get("runoff_c_minor"), "major": doc.get("runoff_c_major")},
        "rainfall_table": _table(doc),
        "min_tc_min": doc.get("min_tc_min"),
        "show_sensitivity": doc.get("show_sensitivity"),
        "notes": _data(str(doc.get("notes") or "")),
        "soil_moisture": _soil(doc),
        "levels_datum": doc.get("levels_datum") or NOT_SET,
        "starting_values_accepted": doc.get("starting_values_accepted"),
        "updated_at": doc.get("updated_at"),
        "design_data": design_data_view(doc),
        "warnings": warnings,
        "open_warning_count": len([w for w in warnings if not w["dismissed"]]),
        "rule": CRITERIA_RULE,
    }


def _say(view: dict) -> str:
    storms = view["storms"]
    formula = view["tc_formula"]
    formula_words = formula["name"] if isinstance(formula, dict) else NOT_SET
    text = (
        f"Design criteria: minor storm {storms['minor_aep_pct']}% AEP, major {storms['major_aep_pct']}% AEP; time of "
        f"concentration formula {formula_words}; soil moisture {view['soil_moisture']['name']}."
    )
    data = view["design_data"]
    if data["present"]:
        state = "acknowledged" if data["record"]["acknowledged"] else "waiting for the engineer to acknowledge it"
        text += f" ARR Data Hub record fetched {data['record']['fetched_at']}, {state}."
        ifd = data.get("ifd")
        if ifd and ifd["datasets"]:
            text += (
                f" The engineer has chosen the IFD dataset {ifd['chosen']['label']}."
                if ifd["chosen"]
                else f" {len(ifd['datasets'])} IFD datasets came back and the engineer has not chosen one: no design run until they do."
            )
    else:
        text += " No ARR Data Hub record yet (fetch_design_data)."
    n = view["open_warning_count"]
    if n:
        text += f" {n} warning{'s' if n != 1 else ''} open."
    return text + " Only the person changes them, in the browser."


@_tool("get_design_criteria")
async def get_design_criteria(
    project_id: Annotated[int, "The project ID"],
) -> str:
    """Read the project's Design criteria: the engineer's design basis for working out flows (the minor and major
    storms as AEP %, the time of concentration formula or 'not set', the runoff coefficients C, the rainfall (IDF)
    table, the Minimum time of concentration `min_tc_min`: a shorter time is rounded up to it, usually 5 or 10 min,
    sensitivity, notes, the levels datum, `soil_moisture`: AMC I dry, II average or III wet, which hydrograph runs
    apply to every curve number, `design_data`: the ARR Data Hub record, its losses, acknowledged or not) and its warnings. Read them before
    explaining or working out flows. Reads only: only a person changes the criteria, in the browser; relay the link.
    Each warning carries its subject_type ('design_criteria'), subject_id (the project) and fingerprint: dismiss one you
    have checked with dismiss_warning, under the person's grant.
    """
    doc = await client.get(f"/projects/{project_id}/design-criteria/")
    view = criteria_view(project_id, doc if isinstance(doc, dict) else {})
    await _hand_back(view, project_id, {"open_warning_count": view["open_warning_count"]}, _say(view))
    return json.dumps(view, indent=2)


@_tool("fetch_design_data")
async def fetch_design_data(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
) -> str:
    """Fetch the ARR Data Hub record (the IFD datasets for the point, temporal patterns, storm losses, ARF) for an Australian project, at the centre of its
    confirmed sub-catchments. Runs in the background: read `design_data` in get_design_criteria soon after. Each call is a
    Project History entry and a new record. Only the engineer acknowledges it and chooses an IFD dataset, on the Design rainfall panel.
    """
    path = f"/projects/{project_id}/design-data/fetch/"
    body, status = await client.post(path, json={}, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {path}: {str(body)[:300]}")
    reply = body if isinstance(body, dict) else {}
    if status >= 400:
        out = _refused(reply, status, "the fetch")
        if isinstance(reply.get("code"), str):
            out["code"] = reply["code"]
        return json.dumps(out, indent=2)
    point = reply.get("point") if isinstance(reply.get("point"), dict) else None
    running = reply.get("state") == "running"
    where = f" at {point.get('lat')}, {point.get('lon')}" if point else ""
    view = {
        "outcome": "already_running" if running else "started",
        "http_status": status,
        "point": point,
        "rule": ACKNOWLEDGE_RULE,
    }
    view["say_to_user"] = (
        f"{'A fetch of' if running else 'Started fetching'} the ARR Data Hub record{where} (the centre of the confirmed "
        "sub-catchments). It runs in the background and is in Project History as asked by this agent key. Read "
        "design_data with get_design_criteria in a minute. The engineer acknowledges the record on the Design rainfall panel."
    )
    return json.dumps(view, indent=2)
