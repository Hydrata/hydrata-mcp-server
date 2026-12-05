"""TASK-4849 (epic 4814 W5.5, D16, H6): an agent works the Hydrographs step of a set of sub-catchments.

get_hydrograph_settings   - GET  sub-catchments/<id>/hydrograph-settings/: every value with its unit, source (typed or default),
                            accepted state and open proposals.
propose_hydrograph_value  - POST sub-catchments/<id>/hydrograph-proposals/: {key, value, basis}. Changes nothing until a person
                            accepts it in Hydrata. There is NO accept, revert or reject tool for an agent (D16); accepting
                            several proposals at once (bulk accept) is a person's act on the Hydrographs step.
list_hydrograph_runs      - GET  hms-runs/?network=<id>: the run history, newest first.
get_hydrograph_run        - GET  hms-runs/<id>/: status, Draft and unaccepted values, the results or the ensemble summary, the
                            engine line.
preview_hydrograph_run    - POST hms-runs/preview/: the run count and formula, no cost, nothing stored.
request_hydrograph_run    - POST hms-runs/ (after a preview): an agent may ask for a run (H6, no ceiling); Project History
                            credits it to the owner of the key.
set_hydrograph_statistic  - PATCH hms-runs/<id>/ {"statistic"}: Mean or Median of an ensemble, without running again.

Design rainfall is the run request's own `rain` {kind: 'design', aep_pcts, durations_min}: the project's rainfall table and, in
Australia, the ten ARR temporal patterns of its ARR Data Hub record; no separate derive tool is needed (TASK-4031 is met by it).
The engine is named only in the engine line the API gives (`engine.line`).
"""

import json
from typing import Annotated, Any, Literal

from fastmcp.exceptions import ToolError

from ._common import _data, _tool, client
from .catchment_network import _refused
from .flow_estimates import round_half_up

ACCEPT_RULE = (
    "An agent proposes a value and a person must accept it in Hydrata (the Hydrographs step, Accept). You cannot accept, "
    "revert, reject or edit a value, and no tool does: say it is waiting and ask the person to accept it."
)
NO_SCENARIOS = (
    "No flood scenarios use these hydrographs yet (events and scenarios are not built), so there is no count of 2D runs "
    "to give."
)
TIMES_RULE = "Times are UTC with their offset: show the person local time with the offset."
EXPORT_NOTE = (
    "The full series stay in Hydrata: the run's exports (hydrograph-csv, network-csv, settings-csv, network-gpkg, "
    "model-zip) are a person's download."
)
MAX_STORMS_SHOWN = 200
LOCATIONS_SAID = 5


def _path(project_id, sub_catchments_id, tail):
    return f"/projects/{project_id}/sub-catchments/{sub_catchments_id}/{tail}"


def _runs(project_id, tail=""):
    return f"/projects/{project_id}/hms-runs/{tail}"


def _m3s(value):
    return None if value is None else float(round_half_up(value, 2))


def _plural(count, word, many=None):
    return f"{count} {word if count == 1 else many or word + 's'}"


async def _send(method, path, payload=None):
    """The API's answer and status; a 4xx is returned (to be told by name), a 5xx is an error."""
    if method == "PATCH":
        body, status = await client.patch(path, json=payload, raise_for_status=False)
    else:
        body, status = await client.post(path, json=payload, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for {method} {path}: {str(body)[:300]}")
    return body, status


async def _refusal(body, status, what):
    result = _refused(body, status, what)
    say = result.pop("say_to_user")
    result.update(say_to_user=say, rule=ACCEPT_RULE)
    return json.dumps(result, indent=2)


def _rain(aep_pcts, durations_min, arf):
    rain: dict[str, Any] = {"kind": "design", "aep_pcts": list(aep_pcts), "durations_min": list(durations_min)}
    if arf:
        rain["arf"] = dict(arf)
    return rain


# ---------------------------------------------------------------------------
# Settings and proposals
# ---------------------------------------------------------------------------
@_tool("get_hydrograph_settings")
async def get_hydrograph_settings(
    project_id: Annotated[int, "The project ID"],
    sub_catchments_id: Annotated[int, "The set of sub-catchments: its `sub_catchments_id`"],
    version: Annotated[int | None, "Read this version number (default: the draft, else the latest confirmed)"] = None,
) -> str:
    """Read the hydrograph settings of a set of sub-catchments: every value with its unit, its source (typed, or the
    default and where the default comes from), whether a person accepted it (values start Not accepted) and any open
    proposal. Methods (transform, loss method, flood wave speed), Snyder's Ct and Cp, each reach (Lag by default: length,
    speed and the derived read-only lag; Muskingum-Cunge: slope, n, width, side slope, index flow) and each diversion.
    `unaccepted` lists the keys a person has not accepted; a run made from them is a Draft. To change a value, use
    propose_hydrograph_value; only a person accepts, in Hydrata. Read-only.
    """
    doc = await client.get(
        _path(project_id, sub_catchments_id, "hydrograph-settings/"),
        params={"version": version} if version is not None else None,
    )
    doc = doc if isinstance(doc, dict) else {}
    reaches, diversions = doc.get("reaches") or [], doc.get("diversions") or []
    accepted, unaccepted = doc.get("accepted") or [], doc.get("unaccepted") or []
    open_proposals = doc.get("proposals") or []
    say = (
        f"Hydrograph settings of sub-catchments {sub_catchments_id} (version {doc.get('version')}): "
        f"{_plural(len(reaches), 'reach', 'reaches')} and {_plural(len(diversions), 'diversion')}; {len(accepted)} accepted, "
        f"{len(unaccepted)} not accepted, {_plural(len(open_proposals), 'open proposal')}. Show each value with its unit "
        "and source. Values start Not accepted and only a person accepts them, in Hydrata; a run made from values not "
        "accepted is a Draft."
    )
    return json.dumps(
        {
            "project_id": project_id,
            "sub_catchments_id": sub_catchments_id,
            "version": doc.get("version"),
            "you": doc.get("you"),
            "methods": doc.get("methods"),
            "snyder": doc.get("snyder"),
            "reaches": reaches,
            "diversions": diversions,
            "accepted": accepted,
            "unaccepted": unaccepted,
            "open_proposals": open_proposals,
            "used_by_a_run": doc.get("used_by_a_run"),
            "land_use": doc.get("land_use"),
            "rule": ACCEPT_RULE,
            "say_to_user": say,
        },
        indent=2,
    )


@_tool("propose_hydrograph_value")
async def propose_hydrograph_value(
    project_id: Annotated[int, "The project ID (Contributor rights or above, on an agent key)"],
    sub_catchments_id: Annotated[int, "The set of sub-catchments: its `sub_catchments_id`"],
    key: Annotated[
        str,
        "What to change, as get_hydrograph_settings names it: `transform`, `loss_method`, `reach_speed_m_s`, `snyder`, "
        "`reach:R<node>` (a reach) or `diversion:D<node>` (a diversion)",
    ],
    value: Annotated[
        str | float | dict[str, str | float | None],
        "The value: a method name for `transform` and `loss_method`, a number for `reach_speed_m_s` (m/s), and an object of "
        'the fields to set for the others, for example {"speed": 2.0} or {"method": "muskingum_cunge", "width": 8}. '
        "A reach's lag_min is worked out from its length and speed: propose those.",
    ],
    basis: Annotated[
        str, "REQUIRED: why, in 1 to 300 characters: the measurement, the source or the reasoning a person can check"
    ],
    version: Annotated[
        int | None, "The version to propose against (default: the draft, else the latest confirmed)"
    ] = None,
) -> str:
    """Propose a value for the hydrograph settings of a set of sub-catchments, with its basis. A proposal changes nothing:
    a person must accept it in Hydrata (the Hydrographs step), and you cannot accept, revert, reject or edit a value; no
    tool does. A newer proposal for the same key replaces your open one. Tell the person it is waiting and what it would
    change (the reply gives the value before and the proposed one). Give a real basis: the person reads it when they
    decide.
    """
    reason = basis.strip() if isinstance(basis, str) else ""
    if not reason or len(reason) > 300:
        raise ToolError(
            "basis is required: say why in 1 to 300 characters (the measurement, source or reasoning). Nothing was sent."
        )
    payload: dict[str, Any] = {"key": key, "value": value, "basis": reason}
    path = _path(project_id, sub_catchments_id, "hydrograph-proposals/")
    if version is not None:
        path += f"?version={int(version)}"
    body, status = await _send("POST", path, payload)
    if status >= 400:
        return await _refusal(body, status, "the proposal")
    proposal = body if isinstance(body, dict) else {}
    result = {
        "outcome": "proposed",
        "status": "waiting",
        "http_status": status,
        "proposal": proposal,
        "rule": ACCEPT_RULE,
        "say_to_user": (
            f"Proposed {_data(str(key))} = {json.dumps(proposal.get('value', value))} (it was "
            f"{json.dumps(proposal.get('from'))}). It is waiting: A person must accept it in Hydrata, on the Hydrographs step. "
            "Nothing has changed yet."
        ),
    }
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# Runs: reading
# ---------------------------------------------------------------------------
def _engine_line(engine: dict) -> str:
    return f"{engine.get('name') or ''} {engine.get('model_version') or ''}".strip()


def _asked_by(doc: dict) -> dict:
    return {"kind": doc.get("kind"), "agent": doc.get("agent"), "user": doc.get("user")}


def _asked_sentence(asked: dict) -> str:
    owner = _data(str((asked.get("user") or {}).get("name") or "its owner"))
    if asked.get("kind") == "agent":
        return f"{_data(str(asked.get('agent') or 'an agent'))} on the key of {owner}"
    return owner if asked.get("user") else "a person"


def _row(run: dict) -> dict:
    return {
        "id": run.get("id"),
        "status": run.get("status"),
        "what": (run.get("what") or {}).get("sentence"),
        "asked_by": _asked_by(run.get("asked_by") or {}),
        "created_at": run.get("created_at"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "engine": _engine_line(run.get("engine") or {}),
        "draft": bool(run.get("draft")),
        "unaccepted_count": len(run.get("unaccepted") or []),
        "statistic": run.get("statistic"),
        "out_of_date": run.get("out_of_date"),
        "out_of_date_reason": run.get("out_of_date_reason"),
        "retry_of": run.get("retry_of"),
        "error": run.get("error"),
    }


@_tool("list_hydrograph_runs")
async def list_hydrograph_runs(
    project_id: Annotated[int, "The project ID"],
    sub_catchments_id: Annotated[
        int | None, "Only the runs of this set of sub-catchments (default: every set of the project)"
    ] = None,
) -> str:
    """List the hydrograph runs of a project (newest first): what each was (AEP, durations, patterns), who asked (a person,
    or an agent on whose key), its status, its engine line, whether it is a Draft (made from values not accepted), the
    Mean or Median shown and whether it is out of date (the settings changed since). Times are UTC with their offset.
    Read one with get_hydrograph_run. Read-only.
    """
    doc = await client.get(
        _runs(project_id), params={"network": sub_catchments_id} if sub_catchments_id is not None else None
    )
    doc = doc if isinstance(doc, dict) else {}
    rows = [_row(r) for r in doc.get("runs") or [] if isinstance(r, dict)]
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[str(row["status"])] = by_status.get(str(row["status"]), 0) + 1
    tally = ", ".join(f"{n} {s}" for s, n in sorted(by_status.items()))
    say = (
        f"{_plural(len(rows), 'run')}, newest first{f' ({tally})' if tally else ''}. {TIMES_RULE} "
        "A Draft run used values a person has not accepted."
    )
    return json.dumps({"project_id": project_id, "runs": rows, "say_to_user": say}, indent=2)


def _points(points: dict) -> dict:
    out = {}
    for loc, p in (points or {}).items():
        shown = {k: v for k, v in (p or {}).items() if k != "values"}
        shown["n_values"] = len((p or {}).get("values") or [])
        out[loc] = shown
    return out


def _results(results: dict | None) -> dict | None:
    if not results:
        return None
    out = {k: results.get(k) for k in ("reference_utc", "methods", "warnings", "provenance")}
    out["points"] = _points(results.get("points") or {})
    ens = results.get("ensemble")
    if ens:
        out["ensemble"] = {
            "statistic": ens.get("statistic"),
            "critical": ens.get("critical"),
            "summary": ens.get("summary"),
            "edge_critical": ens.get("edge_critical"),
            "excluded_durations": ens.get("excluded_durations"),
            "excluded_locations": ens.get("excluded_locations"),
            "patterns_needed": ens.get("patterns_needed"),
            "failed_storms": ens.get("failed_storms"),
            "storm_count": len(ens.get("storms") or []),
            "design": {
                loc: {
                    "peak": (d.get("series") or {}).get("peak"),
                    "units": (d.get("series") or {}).get("units"),
                    "n_values": len((d.get("series") or {}).get("values") or []),
                    "statistic": d.get("statistic"),
                    "duration_min": d.get("duration_min"),
                    "design_pattern": d.get("design_pattern"),
                }
                for loc, d in (ens.get("design") or {}).items()
            },
        }
    return out


def _say_results(run: dict, view: dict) -> str:
    results = view.get("results") or {}
    ens = results.get("ensemble")
    if ens:
        critical = ens.get("critical") or {}
        shown = [
            f"{loc} {c.get('duration_min')} min {_m3s(c.get('statistic'))} m3/s (design pattern {c.get('design_pattern')})"
            for loc, c in list(critical.items())[:LOCATIONS_SAID]
        ]
        more = len(critical) - LOCATIONS_SAID
        text = (
            f"{(ens.get('statistic') or '').capitalize()} of the patterns, critical duration per location: "
            f"{'; '.join(shown)}{f'; and {more} more' if more > 0 else ''}."
        )
        if ens.get("edge_critical"):
            text += f" Edge-critical (the critical duration is the shortest or longest asked, so a wider range may find a worse one): {', '.join(ens['edge_critical'])}."
        if ens.get("excluded_durations"):
            text += (
                f" Left out for want of {ens.get('patterns_needed')} patterns: durations {ens['excluded_durations']}."
            )
        return text
    points = results.get("points") or {}
    if not points:
        return ""
    shown = [
        f"{loc} {_data(str(p.get('name'))) + ' ' if p.get('name') else ''}{_m3s(p.get('peak'))} m3/s at {p.get('time_of_peak')}"
        for loc, p in list(points.items())[:LOCATIONS_SAID]
    ]
    return f"Peaks: {'; '.join(shown)}."


def _run_view(run: dict) -> dict:
    asked = _asked_by(run.get("asked_by") or {})
    engine = run.get("engine") or {}
    unaccepted = run.get("unaccepted") or []
    view = {
        "id": run.get("id"),
        "status": run.get("status"),
        "what": (run.get("what") or {}).get("sentence"),
        "rain": run.get("what"),
        "asked_by": asked,
        "created_at": run.get("created_at"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "engine": {
            "line": _engine_line(engine),
            "image_digest": engine.get("image_digest"),
            "backend": engine.get("backend"),
        },
        "draft": bool(run.get("draft")),
        "unaccepted": unaccepted,
        "statistic": run.get("statistic"),
        "statistic_choices": run.get("statistic_choices") or [],
        "out_of_date": run.get("out_of_date"),
        "out_of_date_reason": run.get("out_of_date_reason"),
        "retry_of": run.get("retry_of"),
        "error": run.get("error"),
        "results": _results(run.get("results")),
    }
    say = f"Run {run.get('id')} {run.get('status')}: {view['what']}, asked by {_asked_sentence(asked)}."
    if run.get("status") == "failed":
        detail = (run.get("error") or {}).get("detail") or "no reason given"
        say += f" {_data(str(detail))} Ask the person to try it again on the Hydrographs step, or ask for a new one with request_hydrograph_run."
    say += f" {_say_results(run, view)}".rstrip()
    if view["draft"]:
        say += f" Draft: {_plural(len(unaccepted), 'value')} not accepted by a person (see `unaccepted`)."
    if view["out_of_date"]:
        say += " Out of date: the settings changed since this run."
    say += f" Engine: {view['engine']['line']}. {TIMES_RULE}"
    view["say_to_user"] = say
    view["export_note"] = EXPORT_NOTE
    return view


@_tool("get_hydrograph_run")
async def get_hydrograph_run(
    project_id: Annotated[int, "The project ID"],
    run_id: Annotated[int, "The run's `id` (list_hydrograph_runs)"],
) -> str:
    """Read one hydrograph run: its status, who asked, the engine line, whether it is a Draft and the values not
    accepted (each with its value and method), and the results. A single storm gives each location's peak (m3/s) and its
    time. An ensemble gives, per duration and location, the number of patterns, the Min, Max and the statistic (Mean or
    Median), the design pattern behind it, and per location the critical duration (the one with the highest statistic),
    the edge-critical locations, and the durations left out for want of ten patterns. The series stay in Hydrata's
    exports. Quote numbers with their location, duration and statistic. Read-only.
    """
    doc = await client.get(_runs(project_id, f"{run_id}/"))
    return json.dumps(_run_view(doc if isinstance(doc, dict) else {}), indent=2)


# ---------------------------------------------------------------------------
# Runs: preview, request, statistic
# ---------------------------------------------------------------------------
def _preview_view(doc: dict) -> dict:
    storms = doc.get("storms") or []
    return {
        "run_count": doc.get("run_count"),
        "formula": doc.get("formula"),
        "aep_pcts": doc.get("aep_pcts"),
        "durations_min": doc.get("durations_min"),
        "patterns_per_duration": doc.get("patterns_per_duration"),
        "australia": doc.get("australia"),
        "runs_to_create": doc.get("runs_to_create"),
        "cost": doc.get("cost"),
        "flood_scenario_runs": None,
        "flood_scenario_note": NO_SCENARIOS,
        "storms": storms[:MAX_STORMS_SHOWN],
        "storms_total": len(storms),
    }


def _say_preview(view: dict) -> str:
    return (
        f"{view['run_count']} storms ({view['formula']}), at no cost: nothing is stored or started. {NO_SCENARIOS} "
        "Say the count to the person before asking for the run."
    )


@_tool("preview_hydrograph_run")
async def preview_hydrograph_run(
    project_id: Annotated[int, "The project ID"],
    aep_pcts: Annotated[list[float], "The AEPs as percentages, for example [1] for the 1 % AEP, or [10, 1]"],
    durations_min: Annotated[list[int], "The storm durations in whole minutes, for example [60, 120]"],
    arf: Annotated[
        dict[str, float] | None,
        "Opt-in areal reduction factors {duration_min: factor, above 0 and at most 1}. Leave out for none; pass only with "
        "the person's say-so and state the factors",
    ] = None,
) -> str:
    """Preview a design-rainfall hydrograph run: how many storms it would run (AEPs x durations x patterns) and the
    storms, at no cost: nothing is stored and nothing starts. Say the count and the formula to the person before
    request_hydrograph_run. Read-only.
    The rain is the project's design rainfall: its rainfall (IDF) table, which only a person chooses in Design
    criteria, spread by the ten ARR temporal patterns of the project's ARR Data Hub record in Australia (an ensemble:
    the Mean or Median of the patterns), or by one pattern elsewhere. ARF (areal reduction) is opt-in: none unless you
    pass `arf` with the person's say-so. Losses are initial and constant loss (IL/CL) in Australia, curve number
    elsewhere. There is no pre-burst and no baseflow.
    No flood scenarios use these hydrographs yet, so the reply gives no count of 2D runs.
    """
    body, status = await _send("POST", _runs(project_id, "preview/"), {"rain": _rain(aep_pcts, durations_min, arf)})
    if status >= 400:
        return await _refusal(body, status, "the preview")
    view = _preview_view(body if isinstance(body, dict) else {})
    view["say_to_user"] = _say_preview(view)
    return json.dumps(view, indent=2)


@_tool("request_hydrograph_run")
async def request_hydrograph_run(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    sub_catchments_id: Annotated[int, "The set of sub-catchments to run: its `sub_catchments_id`"],
    aep_pct: Annotated[
        float, "The AEP as a percentage, for example 1 for the 1 % AEP. One AEP per run: ask for each by itself"
    ],
    durations_min: Annotated[list[int], "The storm durations in whole minutes, for example [60, 120]"],
    statistic: Annotated[
        Literal["mean", "median"] | None, "The ensemble statistic to show (default Mean; Median can be switched later)"
    ] = None,
    arf: Annotated[
        dict[str, float] | None,
        "Opt-in areal reduction factors {duration_min: factor}. Leave out for none; pass only with the person's say-so",
    ] = None,
    version: Annotated[int | None, "The version to run (default: the draft, else the latest confirmed)"] = None,
) -> str:
    """Ask for a hydrograph run of a set of sub-catchments on the design rainfall. It previews first and returns the run
    count and formula (at no cost), then asks. An agent may ask for runs (no ceiling), so say the count to the person
    first. The run is credited in Project History to the owner of the key (the agent's key name is shown beside it), and
    it is a Draft while it uses values a person has not accepted. The same inputs as a live run return that run and
    ask nothing new. Poll with get_hydrograph_run.
    The rain is the project's design rainfall: its rainfall (IDF) table, which only a person chooses in Design
    criteria, spread by the ten ARR temporal patterns of the project's ARR Data Hub record in Australia (an ensemble:
    the Mean or Median of the patterns), or by one pattern elsewhere. ARF (areal reduction) is opt-in: none unless you
    pass `arf` with the person's say-so. Losses are initial and constant loss (IL/CL) in Australia, curve number
    elsewhere. There is no pre-burst and no baseflow.
    No flood scenarios use these hydrographs yet, so the reply gives no count of 2D runs.
    """
    rain = _rain([aep_pct], durations_min, arf)
    shown, status = await _send("POST", _runs(project_id, "preview/"), {"rain": rain})
    if status >= 400:
        return await _refusal(shown, status, "the run")
    preview = _preview_view(shown if isinstance(shown, dict) else {})
    payload: dict[str, Any] = {"network": sub_catchments_id, "rain": rain}
    if version is not None:
        payload["version"] = version
    if statistic:
        payload["statistic"] = statistic
    body, status = await _send("POST", _runs(project_id), payload)
    if status >= 400:
        return await _refusal(body, status, "the run")
    run = body if isinstance(body, dict) else {}
    created = status == 201
    view = _row(run)
    asked = _asked_sentence(view["asked_by"])
    result = {
        "outcome": "asked" if created else "already_asked",
        "created": created,
        "http_status": status,
        "run": view,
        "run_count": preview["run_count"],
        "formula": preview["formula"],
        "cost": preview["cost"],
        "flood_scenario_runs": None,
        "flood_scenario_note": NO_SCENARIOS,
    }
    if created:
        result["say_to_user"] = (
            f"Asked for run {run.get('id')}: {preview['run_count']} storms ({preview['formula']}), at no cost. Project History "
            f"records it as asked by {asked}: it is credited to the owner of the key. {NO_SCENARIOS} "
            "Follow it with get_hydrograph_run."
        )
    else:
        result["say_to_user"] = (
            f"A run of the same inputs is already live (run {run.get('id')}, {run.get('status')}). Nothing new was asked and "
            "Project History has no new row."
        )
    return json.dumps(result, indent=2)


@_tool("set_hydrograph_statistic")
async def set_hydrograph_statistic(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    run_id: Annotated[int, "The ensemble run's `id`"],
    statistic: Annotated[
        Literal["mean", "median"], "Which statistic of the patterns to show: Mean (the default) or Median"
    ],
) -> str:
    """Switch an ensemble run between the Mean and the Median of its patterns. It runs nothing and costs nothing: the
    same storms are summarised again, and Project History records who switched it. A single storm has no statistic
    (refused); fewer than ten patterns give none either. Say which you chose and why, and read the new critical values
    in the reply. Read the run again with get_hydrograph_run.
    """
    body, status = await _send("PATCH", _runs(project_id, f"{run_id}/"), {"statistic": statistic})
    if status >= 400:
        return await _refusal(body, status, "the switch")
    view = _run_view(body if isinstance(body, dict) else {})
    view["say_to_user"] = (
        f"Switched run {run_id} to the {statistic.capitalize()}. It runs nothing and costs nothing; Project History records "
        f"who switched it. {view['say_to_user']}"
    )
    return json.dumps(view, indent=2)
