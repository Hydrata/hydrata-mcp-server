"""TASK-4752 (epic 4674 W7.6): an agent reads a project's Design criteria.

get_design_criteria - the engineer's design basis (hydrata GET /api/v2/anuga/projects/<pid>/design-criteria/): the minor
                      and major storms (AEP), the time of concentration formula (or 'not set'), the runoff coefficients,
                      the rainfall (IDF) table, the minimum time of concentration, whether the sensitivity is shown, the
                      notes, the levels datum, the soil moisture (AMC I / II / III, TASK-5081) and the warnings, each with what dismiss_warning needs. It reads only:
                      only a person changes the criteria (Hydrata refuses an agent key that tries, AGENT_KEY_SCOPE), in
                      the browser. A warning is advice: an agent may dismiss one it has checked (dismiss_warning, subject
                      'design_criteria', the project's id), under the person's grant.
"""

import json
from typing import Annotated

from ._common import _data, _tool, client
from ._helpers import _hand_back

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
    sensitivity, notes, the levels datum, and `soil_moisture`: the soil wetness before the storm, Dry (AMC I), Average
    (AMC II, the curve numbers as given) or Wet (AMC III); HEC-HMS hydrograph runs convert every sub-catchment curve
    number to it) and its warnings. Read them before
    explaining or working out flows. Reads only: only a person changes the criteria, in the browser; relay the link.
    Each warning carries its subject_type ('design_criteria'), subject_id (the project) and fingerprint: dismiss one you
    have checked with dismiss_warning, under the person's grant.
    """
    doc = await client.get(f"/projects/{project_id}/design-criteria/")
    view = criteria_view(project_id, doc if isinstance(doc, dict) else {})
    await _hand_back(view, project_id, {"open_warning_count": view["open_warning_count"]}, _say(view))
    return json.dumps(view, indent=2)
