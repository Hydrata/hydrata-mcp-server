"""TASK-4849 (epic 4814 W5.5, D16, H6): an agent works the Hydrographs step of a set of sub-catchments.

get_hydrograph_settings   - GET  sub-catchments/<id>/hydrograph-settings/: every value with its unit, source (typed or default),
                            accepted state and open proposals.
propose_hydrograph_value  - POST sub-catchments/<id>/hydrograph-proposals/: {key, value, basis}. Changes nothing until a person
                            accepts it in Hydrata. There is NO accept, revert or reject tool for an agent (D16); accepting
                            several proposals at once (bulk accept) is a person's act on the Hydrographs step.
list_hydrograph_runs      - GET  hms-runs/?network=<id>: the run history, newest first.
propose_inflow_link       - POST inflow-links/ (TASK-5149): link a network point, by its name, to an Inflow location; returns the four
                            checks. A proposal only: a person accepts it on the map.
get_hydrograph_series     - GET  hms-runs/<id>/series/ (TASK-5149): one point's series of one event, values only, under 20 KB.
get_hydrograph_run        - GET  hms-runs/<id>/: status, Draft and unaccepted values, the results or the ensemble summary, the
                            engine line.
preview_hydrograph_run    - POST hms-runs/preview/: the event count and formula, no cost, nothing stored.
request_hydrograph_run    - POST hms-runs/ (after a preview): an agent may ask for a run (H6, no ceiling); Project History
                            credits it to the owner of the key. It starts a Batch job, so it is a SPENDS_COMPUTE tool.

There is NO tool that switches a run's Mean or Median: the statistic is the engineer's choice (glossary, Pattern), so a person
switches it in Hydrata. A run reply says which statistic is in use. An agent may pick the statistic of a run it requests itself.

The design rainfall of a run is the run request's own `rain` {kind: 'design', aep_pcts, durations_min}. Reading and deriving a
design storm (the TimeSeries a rain-on-grid input uses) is in design_rainfall.py (TASK-4031). Counts inside one hydrograph run are
EVENTS (glossary: Event, Hydrograph run): the tool text never calls them storms or runs. Machine keys keep the API's names
(`storms`, `storm_count`). The engine is named only in the engine line the API gives (`engine.line`).
"""

import json
from typing import Annotated, Any

from fastmcp.exceptions import ToolError

from ._common import _data, _envelope_text, _tool, client
from ._helpers import _project_base_map, _ui_url
from .catchment_network import _refused
from .flow_estimates import round_half_up

ACCEPT_RULE = (
    "An agent proposes a value and a person must accept it in Hydrata (the Hydrographs step, Accept). You cannot accept, "
    "revert, reject or edit a value, and no tool does: say it is waiting and ask the person to accept it."
)
STATISTIC_RULE = (
    "The statistic (Mean or Median of the patterns) is the engineer's choice: no tool switches it. A person switches it in "
    "Hydrata, on the Hydrographs step; a run starts on the Mean."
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
SERIES_MAX_BYTES = 20_000  # TASK-5149: one reply of get_hydrograph_series stays under 20 KB
MAP_ROUTE = (
    "On the map: Hydrology, the line's Apply step, Use as ANUGA inflow. Add inflow pairs a point of the network with an "
    "Inflow location; a person accepts it there."
)
INFLOW_RULE = (
    "An agent proposes an inflow link and a person accepts it on the map (Hydrology, the line's Apply step, Use as ANUGA "
    "inflow). You cannot accept, change or remove one. Never copy a series by hand: the platform writes it from the run."
)
EVENT_RULE = (
    "A scenario needs an event before a link can carry a hydrograph. The engineer chooses it on the map's event switcher "
    '(Hydrology, Events): click the event, then "Use for this scenario". You cannot set it. Name the event you recommend '
    "(its critical duration and pattern) and say the engineer chooses."
)
MAX_EVENTS_SHOWN = 200
LOCATIONS_SAID = 5
OUTLET = "Outlet"


def _path(project_id, sub_catchments_id, tail):
    return f"/projects/{project_id}/sub-catchments/{sub_catchments_id}/{tail}"


def _runs(project_id, tail=""):
    return f"/projects/{project_id}/hms-runs/{tail}"


def _m3s(value):
    return None if value is None else float(round_half_up(value, 2))


def _plural(count, word, many=None):
    return f"{count} {word if count == 1 else many or word + 's'}"


def _pct(value):
    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def _what_sentence(what: dict) -> str:
    """What a run was, in the glossary's words (Event, Pattern): the counts inside one hydrograph run are events. Built from the
    API's machine keys, never from its own sentence."""
    kind = what.get("kind")
    if kind == "ensemble":
        durations = what.get("durations_min") or []
        patterns, events = what.get("patterns_per_duration"), what.get("storms")
        return (
            f"{_pct(what.get('aep_pct'))}% AEP, {_plural(len(durations), 'duration')} x "
            f"{_plural(patterns if isinstance(patterns, int) else 0, 'pattern')} = "
            f"{_plural(events if isinstance(events, int) else 0, 'event')}"
        )
    if kind == "storm":
        return "one event"
    return "one typed rainfall series"


def _what(run: dict) -> dict:
    what = run.get("what") or {}
    return {**what, "sentence": _what_sentence(what)}


def _outlet_first(keys, kinds=None):
    """The Outlet leads: it is the headline number of a run. `kinds` maps a location to its kind where the API gives one."""
    kinds = kinds or {}
    keys = list(keys)
    return sorted(
        keys, key=lambda k: 0 if k == OUTLET or kinds.get(k) == "outlet" else 1
    )  # sorted is stable: the rest keep order


async def _send(path, payload=None):
    """The API's answer to a POST and its status; a 4xx is returned (to be told by name), a 5xx is an error."""
    body, status = await client.post(path, json=payload, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {path}: {str(body)[:300]}")
    return body, status


def refusal_text(body, status, what, *, accept_rule=False):
    """A refusal (R11 {code, params, detail}) told by name, with its params. The accept rule only where a value is proposed."""
    result = _refused(body, status, what)
    reply = body if isinstance(body, dict) else {}
    say = result.pop("say_to_user")
    if isinstance(reply.get("code"), str):
        result["code"] = reply["code"]
    if isinstance(reply.get("params"), dict) and reply["params"]:
        result["params"] = reply["params"]
    result["say_to_user"] = say
    if reply.get("code") == "temporal_patterns_missing":  # TASK-5107: the way out exists now
        result["next_step"] = (
            "fetch_design_data, then read design_data in get_design_criteria. The engineer acknowledges the record."
        )
    if reply.get("code") == "scenario_has_no_event":  # TASK-5158: the engineer chooses the event; no tool sets it
        result["say_to_user"] = f"{say} {EVENT_RULE}"
        result["next_step"] = (
            'Name the event you recommend (critical duration and pattern); the engineer picks it on the event switcher with "Use for this scenario".'
        )
    if accept_rule:
        result["rule"] = ACCEPT_RULE
    return json.dumps(result, indent=2)


def _rain(aep_pcts, durations_min, arf):
    rain: dict[str, Any] = {"kind": "design", "aep_pcts": list(aep_pcts), "durations_min": list(durations_min)}
    if arf:
        rain["arf"] = dict(arf)
    return rain


# ---------------------------------------------------------------------------
# Settings and proposals
# ---------------------------------------------------------------------------
def _choices_say(choices) -> str:
    """The three engineer's choices (land cover, Tc formula, losses): which no one has made, and the rule (TASK-5146, D5)."""
    open_ = [k for k, c in (choices or {}).items() if isinstance(c, dict) and not c.get("chosen")]
    if not open_:
        return "Land cover, Tc formula and losses are chosen."
    return (
        f"Not chosen by the engineer: {', '.join(open_)}. Never pick one for them: propose with a basis "
        "(propose_hydrograph_value) from `choices`; the engineer chooses in Hydrata."
    )


@_tool("get_hydrograph_settings")
async def get_hydrograph_settings(
    project_id: Annotated[int, "The project ID"],
    sub_catchments_id: Annotated[int, "The set's `sub_catchments_id`"],
    version: Annotated[int | None, "Version number (default: the draft, else the latest confirmed)"] = None,
) -> str:
    """Read a set of sub-catchments' hydrograph settings: each value with its unit, its source (typed, or a default and
    where it comes from), whether a person accepted it, and any open proposal; the methods, Snyder's Ct and Cp, each reach
    and each diversion. `unaccepted` lists the keys not accepted: a run made from them is a Draft. To change a value, use
    propose_hydrograph_value; only a person accepts. Read-only.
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
        "accepted is a Draft. " + _choices_say(doc.get("choices"))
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
            "choices": doc.get("choices"),
            "rule": ACCEPT_RULE,
            "say_to_user": say,
        },
        indent=2,
    )


@_tool("propose_hydrograph_value")
async def propose_hydrograph_value(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    sub_catchments_id: Annotated[int, "The set's `sub_catchments_id`"],
    key: Annotated[
        str,
        "As get_hydrograph_settings names it: `transform`, `loss_method`, `reach_speed_m_s`, `snyder`, `reach:R<node>`, "
        "`diversion:D<node>`, or an engineer's choice: `land_cover_source`, `tc_formula`, `losses`",
    ],
    value: Annotated[
        str | float | dict[str, str | float | list[list[float]] | None],
        "A method name for `transform` or `loss_method`; m/s for `reach_speed_m_s`; else an object of the fields to set, "
        'e.g. {"speed": 2.0}. A diversion table is [inflow, diverted] pairs in m3/s: {"kind": "table", "table": '
        "[[0, 0], [10, 5]]}. A reach's lag_min comes from its length and speed: propose those. `land_cover_source` takes a "
        'source key, `tc_formula` a formula, `losses` {"initial_loss_mm", "continuing_loss_mm_h"}; options are in `choices`.',
    ],
    basis: Annotated[str, "REQUIRED, 1 to 300 characters: the measurement, source or reasoning a person can check"],
    version: Annotated[int | None, "Default: the draft, else the latest confirmed"] = None,
) -> str:
    """Propose one hydrograph setting with its basis. It changes nothing: a person must accept it in Hydrata;
    you cannot accept, revert, reject or edit a value, and no tool does. A newer proposal for the same key replaces your open one.
    Tell the person it is waiting and what it would change (the reply gives before and after). The land-cover source, Tc
    formula and losses are the engineer's choice: propose one only from `choices`, with a basis; never assume one.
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
    body, status = await _send(path, payload)
    if status >= 400:
        return refusal_text(body, status, "the proposal", accept_rule=True)
    proposal = body if isinstance(body, dict) else {}
    name = proposal.get("element_name")  # a reach or diversion by its name; the key (reach:R12) stays hidden (D15)
    target = f"{str(key).partition(':')[0]} {_data(str(name))}" if name and ":" in str(key) else _data(str(key))
    result = {
        "outcome": "proposed",
        "status": "waiting",
        "http_status": status,
        "proposal": proposal,
        "rule": ACCEPT_RULE,
        "say_to_user": (
            f"Proposed {target} = {json.dumps(proposal.get('value', value))} (it was "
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
        "what": _what_sentence(run.get("what") or {}),
        "network": run.get("network"),
        "network_version": run.get("network_version"),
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
        "can_try_again": bool(run.get("can_try_again")),
        "error": run.get("error"),
    }


@_tool("list_hydrograph_runs")
async def list_hydrograph_runs(
    project_id: Annotated[int, "The project ID"],
    sub_catchments_id: Annotated[int | None, "Only this set's runs (default: every set)"] = None,
) -> str:
    """List a project's hydrograph runs, newest first: AEP, durations, patterns, events, who asked (a person, or an agent
    on whose key), status, engine line, whether it is a Draft or out of date, and the Mean or Median shown. Times are UTC.
    Read-only.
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
        f"{_plural(len(rows), 'hydrograph run')}, newest first{f' ({tally})' if tally else ''}. {TIMES_RULE} "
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
            "failed_storms": ens.get("failed_storms"),  # machine key: the events that failed ({duration_min, pattern})
            "storm_count": len(ens.get("storms") or []),  # machine key: the number of events in the run
            "design": {
                loc: {
                    "name": d.get("name"),
                    "peak": (d.get("series") or {}).get("peak"),
                    "units": (d.get("series") or {}).get("units"),
                    "time_of_peak": (d.get("series") or {}).get("time_of_peak"),
                    "n_values": len((d.get("series") or {}).get("values") or []),
                    "statistic": d.get("statistic"),
                    "duration_min": d.get("duration_min"),
                    "design_pattern": d.get("design_pattern"),
                }
                for loc, d in (ens.get("design") or {}).items()
            },
        }
    return out


def _named(loc: str, ens: dict) -> str:
    """The name of a location for a person (the key `J12` stays the machine key); the key where the run holds no name."""
    return str(((ens.get("design") or {}).get(loc) or {}).get("name") or loc)


def _edge_sentence(edge: dict, ens: dict) -> str:
    """'J1 at 60 min (the shortest of the durations run: 60, 120 min)': from the real {location, duration_min, edge, durations_run}."""
    side = "shortest" if edge.get("edge") == "first" else "longest"
    run = ", ".join(str(d) for d in edge.get("durations_run") or [])
    return f"{_named(edge.get('location'), ens)} at {edge.get('duration_min')} min (the {side} of the durations run: {run} min)"


def _say_results(run: dict, view: dict) -> str:
    results = view.get("results") or {}
    ens = results.get("ensemble")
    if ens:
        critical = ens.get("critical") or {}
        names = _outlet_first(critical)
        shown = [
            f"{_named(loc, ens)} {critical[loc].get('duration_min')} min {_m3s(critical[loc].get('statistic'))} m3/s "
            f"(design pattern {critical[loc].get('design_pattern')})"
            for loc in names[:LOCATIONS_SAID]
        ]
        more = len(critical) - LOCATIONS_SAID
        text = (
            f"{(ens.get('statistic') or '').capitalize()} of the patterns, critical duration per location: "
            f"{'; '.join(shown)}{f'; and {more} more' if more > 0 else ''}."
        )
        edges = [e for e in ens.get("edge_critical") or [] if isinstance(e, dict)]
        if edges:
            text += (
                " Edge-critical (the critical duration is the shortest or longest run, so a wider range may find a worse "
                f"one): {'; '.join(_edge_sentence(e, ens) for e in edges)}."
            )
        if ens.get("excluded_durations"):
            text += (
                f" Left out for want of {ens.get('patterns_needed')} patterns: durations {ens['excluded_durations']}."
            )
        return text
    points = results.get("points") or {}
    if not points:
        return ""
    kinds = {loc: p.get("kind") for loc, p in points.items() if isinstance(p, dict)}
    shown = [
        f"{_data(str(points[loc].get('name'))) if points[loc].get('name') else loc} "
        f"{_m3s(points[loc].get('peak'))} m3/s at {points[loc].get('time_of_peak')}"
        for loc in _outlet_first(points, kinds)[:LOCATIONS_SAID]
    ]
    return f"Peaks: {'; '.join(shown)}."


def _run_view(run: dict) -> dict:
    asked = _asked_by(run.get("asked_by") or {})
    engine = run.get("engine") or {}
    unaccepted = run.get("unaccepted") or []
    what = _what(run)
    view = {
        "id": run.get("id"),
        "status": run.get("status"),
        "what": what["sentence"],
        "rain": what,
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
        "can_try_again": bool(run.get("can_try_again")),
        "error": run.get("error"),
        "results": _results(run.get("results")),
    }
    say = f"Run {run.get('id')} {run.get('status')}: {view['what']}, asked by {_asked_sentence(asked)}."
    if run.get("status") == "failed":
        detail = (run.get("error") or {}).get("detail") or "no reason given"
        say += f" {_data(str(detail))} Ask the person to try it again on the Hydrographs step, or ask for a new one with request_hydrograph_run."
    say += f" {_say_results(run, view)}".rstrip()
    if view["statistic"]:
        say += f" Showing the {str(view['statistic']).capitalize()}: {STATISTIC_RULE}"
    if view["draft"]:
        say += f" Draft: {_plural(len(unaccepted), 'value')} not accepted by a person (see `unaccepted`)."
    if view["out_of_date"]:
        say += " Out of date: the settings changed since this run."
    say += f" Engine: {view['engine']['line']}. {TIMES_RULE}"
    if view["status"] == "succeeded":
        view["map_route"] = MAP_ROUTE
        say += (
            " To feed a flood model: propose_inflow_link (a person accepts it on the map); a Draft run cannot feed one."
        )
    view["say_to_user"] = say
    view["export_note"] = EXPORT_NOTE
    return view


@_tool("get_hydrograph_run")
async def get_hydrograph_run(
    project_id: Annotated[int, "The project ID"],
    run_id: Annotated[int, "The run's `id` (list_hydrograph_runs)"],
) -> str:
    """Read one hydrograph run: status, who asked, the engine line, whether it is a Draft (and the values not accepted),
    and the results: one event gives each location's peak (m3/s) and time; an ensemble gives, per duration and location,
    the Min, Max and Mean or Median of the patterns, and each location's critical duration. Quote numbers with their
    location, duration and statistic. Only a person switches Mean or Median, in Hydrata. Read-only.
    """
    doc = await client.get(_runs(project_id, f"{run_id}/"))
    view = _run_view(doc if isinstance(doc, dict) else {})
    if view.get("map_route"):
        try:
            view["ui_url"] = _ui_url(await _project_base_map(project_id), panel="hydrology")
        except Exception:  # a link is a courtesy: the run is read
            view["ui_url"] = None
    return json.dumps(view, indent=2)


# ---------------------------------------------------------------------------
# Runs to a flood model: propose an inflow, read one series (TASK-5149)
# ---------------------------------------------------------------------------
def _check_view(check: dict) -> dict:
    return {k: check.get(k) for k in ("id", "status", "state", "reason", "code", "detail") if check.get(k) is not None}


def _closing_zero_sentence(found) -> str:
    """The API's own sentence about the closing 0 row (D5, D18: a fact, said to the person), or ''."""
    sentence = (found or {}).get("sentence") if isinstance(found, dict) else None
    return f" {_data(str(sentence))}" if sentence else ""


@_tool("propose_inflow_link")
async def propose_inflow_link(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    sub_catchments_id: Annotated[int, "The set's `sub_catchments_id`"],
    point: Annotated[
        str, "The network point by its name as the run names it (e.g. CH0+100-03A-J), from get_hydrograph_run"
    ],
    inflow_id: Annotated[int | None, "The Inflow layer id; omit with feature_id to list the Inflow locations"] = None,
    feature_id: Annotated[str | None, "The Inflow location's feature id"] = None,
    scenario_id: Annotated[int | None, "The scenario whose event the four checks are read for"] = None,
) -> str:
    """Propose that a network point feeds an Inflow location of the flood model: it returns the four checks (time base, run
    length, counted twice, draft). It changes nothing: a person accepts it on the map. A Draft run is refused. Without
    inflow_id and feature_id it lists the Inflow locations. Nothing is copied by hand.
    """
    if inflow_id is None or not feature_id:
        doc = await client.get(f"/projects/{project_id}/inflow-locations/")
        places = (doc if isinstance(doc, dict) else {}).get("locations") or []
        return json.dumps(
            {
                "outcome": "choose_a_location",
                "locations": places,
                "say_to_user": (
                    f"{_plural(len(places), 'Inflow location')}. Say which one the point feeds: send inflow_id and feature_id. "
                    "Nothing has been proposed."
                ),
            },
            indent=2,
        )
    payload: dict[str, Any] = {
        "network": sub_catchments_id,
        "point": point,
        "inflow": inflow_id,
        "feature_id": feature_id,
    }
    if scenario_id is not None:
        payload["scenario"] = scenario_id
    body, status = await _send(f"/projects/{project_id}/inflow-links/", payload)
    if status >= 400:
        return refusal_text(body, status, "the inflow link")
    doc = body if isinstance(body, dict) else {}
    checks = [_check_view(c) for c in doc.get("checks") or [] if isinstance(c, dict)]
    flagged = [c for c in checks if c.get("status") in ("warn", "refused")]
    name = _data(str(doc.get("point_name") or point))
    say = (
        f"Proposed: {name} feeds {_data(str(doc.get('location_name') or feature_id))}. It is waiting: a person must accept it on the map "
        f"(Hydrology, the line's Apply step, Use as ANUGA inflow). Nothing feeds the model yet. "
        f"{'Say these to the person: ' + ' '.join(_data(str(c.get('detail'))) for c in flagged) if flagged else 'The checks found nothing to say.'}"
    )
    if scenario_id is None:
        say += " A link carries the event its scenario uses: " + EVENT_RULE
    if (doc.get("series") or {}).get("unavailable"):
        say += " No checks of a series yet: " + _data(str(doc["series"]["unavailable"].get("detail")))
    say += _closing_zero_sentence((doc.get("series") or {}).get("closing_zero"))
    result = {
        "outcome": "proposed",
        "status": "waiting",
        "http_status": status,
        "link": {
            k: doc.get(k)
            for k in ("id", "point", "point_name", "point_kind", "inflow", "feature_id", "location_name", "accepted")
        },
        "scenario": doc.get("scenario"),
        "series": doc.get("series"),
        "checks": checks,
        "map_route": MAP_ROUTE,
        "rule": INFLOW_RULE,
    }
    try:
        result["ui_url"] = _ui_url(await _project_base_map(project_id), panel="hydrology")
    except Exception:
        result["ui_url"] = None
    result["say_to_user"] = say
    return json.dumps(result, indent=2)


def _series_reply(head: dict, values: list, start: int, count: int, say: str) -> tuple[str, int | None]:
    """The reply with ``count`` values from ``start``, as the wire carries it (enveloped and indented), and the offset the next call starts at."""
    end = start + count
    next_offset = end if end < len(values) else None
    tail = (
        f" Showing {count} of {len(values)}: call again with offset={next_offset}." if next_offset is not None else ""
    )
    reply = {
        **head,
        "offset": start,
        "returned": count,
        "next_offset": next_offset,
        "values": values[start:end],
        "say_to_user": say + tail,
    }
    return _envelope_text(json.dumps(reply, separators=(",", ":"))), next_offset


def _fit_series(head: dict, values: list, start: int, say: str) -> str:
    """The most values from ``start`` whose whole reply stays under SERIES_MAX_BYTES (binary search on the rendered size)."""
    low, high = 1 if start < len(values) else 0, len(values) - start
    best = low
    while low <= high:
        mid = (low + high) // 2
        if len(_series_reply(head, values, start, mid, say)[0].encode()) <= SERIES_MAX_BYTES:
            best, low = mid, mid + 1
        else:
            high = mid - 1
    return _series_reply(head, values, start, best, say)[0]


@_tool("get_hydrograph_series")
async def get_hydrograph_series(
    project_id: Annotated[int, "The project ID"],
    run_id: Annotated[int, "The run's `id`"],
    point: Annotated[str, "The point's name as the run names it (e.g. CH0+100-03A-J)"],
    duration_min: Annotated[int, "The event's duration in minutes"],
    pattern: Annotated[int | None, "The event's pattern number; default the design pattern"] = None,
    offset: Annotated[int, "First value to return, when a series needs more than one reply"] = 0,
) -> str:
    """Read one point's hydrograph series of one event: m3/s values from start_utc every step_s seconds, under 20 KB. Read-only.
    To feed a flood model use propose_inflow_link; never retype the values.
    """
    params: dict[str, Any] = {"point": point, "duration": duration_min}
    if pattern is not None:
        params["pattern"] = pattern
    doc = await client.get(_runs(project_id, f"{run_id}/series/"), params=params)
    doc = doc if isinstance(doc, dict) else {}
    values = [v for v in doc.get("values") or []]
    start = max(0, int(offset))
    head = {k: v for k, v in doc.items() if k != "values"}
    say = (
        f"{_data(str(doc.get('point_name') or point))}, {doc.get('duration_min')} min, pattern {doc.get('pattern')}"
        f"{' (the design pattern)' if doc.get('is_design') else ''}: {len(values)} values every {doc.get('step_s')} s from "
        f"{doc.get('start_utc')}, peak {doc.get('peak')} m3/s. {TIMES_RULE}"
    )
    say += _closing_zero_sentence(doc.get("closing_zero"))
    if doc.get("draft"):
        say += " Draft run: it cannot feed an inflow until what makes it Draft is cleared (draft_reasons)."
    return _fit_series(head, values, start, say)


# ---------------------------------------------------------------------------
# Runs: preview, request
# ---------------------------------------------------------------------------
def _formula(doc: dict) -> str | None:
    """'1 AEP x 2 durations x 10 patterns = 20 events', from the machine keys (not the API's own sentence)."""
    aeps, durations = doc.get("aep_pcts") or [], doc.get("durations_min") or []
    patterns, count = doc.get("patterns_per_duration"), doc.get("run_count")
    if not durations or not isinstance(patterns, int) or not isinstance(count, int):
        return None
    return (
        f"{_plural(len(aeps) or 1, 'AEP')} x {_plural(len(durations), 'duration')} x {_plural(patterns, 'pattern')} = "
        f"{_plural(count, 'event')}"
    )


READINESS_KEEP = (
    "order",
    "key",
    "state",
    "blocks_run",
    "who",
    "where",
    "say",
    "unaccepted_count",
    "acknowledged",
    "missing",
)


def _readiness_view(doc: dict) -> dict:
    """The preview's list of what is missing, in the order a person clears it (the API's own order), trimmed to what is said."""
    found = doc.get("readiness") or {}
    items = [{k: i[k] for k in READINESS_KEEP if k in i} for i in found.get("items") or [] if isinstance(i, dict)]
    return {"ready": found.get("ready"), "draft_if_run": found.get("draft_if_run"), "readiness": items}


def _preview_view(doc: dict) -> dict:
    events = doc.get("storms") or []
    return {
        **_readiness_view(doc),
        "counted": doc.get("counted", True),
        "why_not_counted": doc.get("why_not_counted"),
        "event_count": doc.get("run_count"),
        "run_count": doc.get("run_count"),  # machine key of the API: the number of events
        "formula": _formula(doc),
        "aep_pcts": doc.get("aep_pcts"),
        "durations_min": doc.get("durations_min"),
        "patterns_per_duration": doc.get("patterns_per_duration"),
        "australia": doc.get("australia"),
        "runs_to_create": doc.get("runs_to_create"),
        "cost": doc.get("cost"),
        "flood_scenario_runs": None,
        "flood_scenario_note": NO_SCENARIOS,
        "storms": events[:MAX_EVENTS_SHOWN],  # machine key: the events, one per duration and pattern
        "storms_total": len(events),
    }


def _say_preview(view: dict) -> str:
    items = view.get("readiness") or []
    open_items = [i for i in items if i.get("state") == "open"]
    first = next((i for i in open_items if i.get("blocks_run")), None) or (open_items[0] if open_items else None)
    todo = ""
    if first:
        order = "; ".join("{}. {} ({}, {})".format(i["order"], i["key"], i["who"], i["where"]) for i in open_items)
        todo = f" Still open, in the order to clear them: {order}. First: {first['say']}"
    draft = " A run made now would be a Draft until the open items are cleared." if view.get("draft_if_run") else ""
    if view.get("counted") is False:
        why = (view.get("why_not_counted") or {}).get("detail") or "The rain cannot be worked out yet."
        return f"No events counted: {why}{todo} A request is refused only for the items marked blocks_run.{draft}"
    return (
        f"{_plural(view['event_count'] or 0, 'event')} ({view['formula'] or 'one event'}), at no cost: nothing is stored or "
        f"started. {NO_SCENARIOS} Say the count to the person before asking for the run.{todo}{draft}"
    )


@_tool("preview_hydrograph_run")
async def preview_hydrograph_run(
    project_id: Annotated[int, "The project ID"],
    aep_pcts: Annotated[list[float], "AEPs in percent, e.g. [10, 1]"],
    durations_min: Annotated[list[int], "Durations in whole minutes, e.g. [60, 120]"],
    arf: Annotated[
        dict[str, float] | None,
        "Opt-in areal reduction factors {duration_min: factor, above 0 and at most 1}; leave out for none. Pass only with "
        "the person's say-so and state the factors",
    ] = None,
    sub_catchments_id: Annotated[int | None, "The set to check (default: the newest)"] = None,
    version: Annotated[int | None, "Version (default: draft, else latest confirmed)"] = None,
) -> str:
    """Preview a hydrograph run: how many events it would run (AEPs x durations x patterns), at no cost; nothing is
    stored or started. Say the count to the person before request_hydrograph_run. Also lists what is still missing
    (`readiness`, in order); a run is refused only for items that block. Read-only.
    The rain is the project's design rainfall: the IDF table a person chose, spread in Australia by the ten ARR 2019
    patterns (an ensemble), elsewhere by one pattern. ARF is opt-in (`arf`). Losses: IL/CL in Australia, curve number
    elsewhere; no pre-burst, no baseflow. No flood scenarios use these hydrographs yet.
    """

    payload: dict[str, Any] = {"rain": _rain(aep_pcts, durations_min, arf)}
    if sub_catchments_id is not None:
        payload["network"] = sub_catchments_id
    if version is not None:
        payload["version"] = version
    body, status = await _send(_runs(project_id, "preview/"), payload)
    if status >= 400:
        return refusal_text(body, status, "the preview")
    view = _preview_view(body if isinstance(body, dict) else {})
    view["say_to_user"] = _say_preview(view)
    return json.dumps(view, indent=2)


@_tool("request_hydrograph_run")
async def request_hydrograph_run(
    project_id: Annotated[int, "The project ID (Contributor rights or above)"],
    sub_catchments_id: Annotated[int, "The set's `sub_catchments_id`"],
    aep_pct: Annotated[float, "AEP in percent, e.g. 1. One AEP per run: ask for each by itself"],
    durations_min: Annotated[list[int], "Durations in whole minutes, e.g. [60, 120]"],
    arf: Annotated[
        dict[str, float] | None,
        "Opt-in areal reduction factors {duration_min: factor}; leave out for none. Pass only with the person's say-so",
    ] = None,
    version: Annotated[int | None, "Default: the draft, else the latest confirmed"] = None,
) -> str:
    """Ask for a hydrograph run of a set of sub-catchments on the design rainfall (as preview_hydrograph_run describes).
    It starts a model job at no cost to the project; say the event count to the person first. It is credited in Project
    History to the key's owner, and is a Draft while it uses values not accepted. The same inputs as a live run return
    that run. It starts on the Mean; only a person switches it to the Median. Poll with get_hydrograph_run.
    """

    rain = _rain([aep_pct], durations_min, arf)
    shown, status = await _send(_runs(project_id, "preview/"), {"rain": rain, "network": sub_catchments_id})
    if status >= 400:
        return refusal_text(shown, status, "the run")
    preview = _preview_view(shown if isinstance(shown, dict) else {})
    payload: dict[str, Any] = {"network": sub_catchments_id, "rain": rain}
    if version is not None:
        payload["version"] = version
    body, status = await _send(_runs(project_id), payload)
    if status >= 400:
        return refusal_text(body, status, "the run")
    run = body if isinstance(body, dict) else {}
    created = status == 201
    view = _row(run)
    asked = _asked_sentence(view["asked_by"])
    result = {
        "outcome": "asked" if created else "already_asked",
        "created": created,
        "http_status": status,
        "run": view,
        "event_count": preview["event_count"],
        "run_count": preview["run_count"],
        "formula": preview["formula"],
        "cost": preview["cost"],
        "flood_scenario_runs": None,
        "flood_scenario_note": NO_SCENARIOS,
    }
    if created:
        result["say_to_user"] = (
            f"Asked for run {run.get('id')}: {_plural(preview['event_count'] or 0, 'event')} ({preview['formula']}), at no "
            f"cost. Project History records it as asked by {asked}: it is credited to the owner of the key. "
            f"{NO_SCENARIOS} {STATISTIC_RULE} Follow it with get_hydrograph_run."
        )
    else:
        result["say_to_user"] = (
            f"A run of the same inputs is already live (run {run.get('id')}, {run.get('status')}). Nothing new was asked and "
            "Project History has no new row."
        )
    return json.dumps(result, indent=2)
