"""TASK-4716 (epic 4674 W8.5): an agent reads the flow estimates of a set of sub-catchments.

get_flow_estimates - hydrata GET /api/v2/anuga/projects/<pid>/sub-catchments/<id>/flows/: per sub-catchment and per
                     node's total catchment the time of concentration by the formula the engineer chose in the Design
                     criteria (and by the other formulas while the sensitivity switch is on), the inputs used, and the
                     Minor and Major Rational peak (Q = C i A / 360) with its runoff coefficient and intensity; per
                     diversion the arriving peak ("peaks added, no routing"); what must be set first and the warnings.
                     Reads only. The agent shows the table; it never chooses a formula or a coefficient: only the
                     person sets them, in the browser (Design criteria, or a typed value in the Flows step).
"""

import json
from typing import Annotated

from ._common import _data, _tool, client
from ._helpers import _hand_back

FLOWS_RULE = (
    "Show the person the table as it is. Never choose a time of concentration formula, a runoff coefficient, a rainfall "
    "table or Snyder's Ct, and never type a value: only the person sets them, in the browser (the Design criteria "
    "panel, or a typed value in the Flows step). A peak at a receiving drainage point is the peaks added, no routing: "
    "an upper bound."
)


def round_half_up(x, decimals):
    """``x`` to ``decimals`` places, half up on its shortest decimal form (``repr``, what a person reads), never on the
    binary value: 80.005 -> 80.01, as the screen, the server and the download print it (TASK-4818)."""
    from decimal import ROUND_HALF_UP, Decimal

    exact = x if isinstance(x, Decimal) else Decimal(repr(float(x)))
    return exact.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


def _sig(value, digits=3):
    return None if value is None else float(f"{value:.{digits}g}")


def _peaks(row: dict) -> dict:
    """The peaks as the screen and the download print them (TASK-4818, one rounding rule): the server's Q is already
    worked from the shown C, intensity and area and rounded half up to 0.01 m3/s, so it passes through untouched."""
    out = {}
    for storm, p in (row.get("peaks") or {}).items():
        shown = p.get("shown") or {}
        out[storm] = {
            "q_m3s": p.get("q_m3s"),
            "c": shown.get("c", p.get("c")),
            "intensity_mm_h": shown.get("intensity_mm_h", _sig(p.get("intensity_mm_h"))),
            "rainfall_rows": p.get("rows") or [],
            "no_flow": _data(p["sentence"]) if p.get("sentence") else None,
        }
    return out


def _row(row: dict) -> dict:
    out = {
        "kind": row.get("kind"),
        "id": row.get("id"),
        "name": _data(row["name"]) if row.get("name") else None,
        "area_ha": None if row.get("area_ha") is None else float(round_half_up(row["area_ha"], 2)),
        "typed": row.get("typed"),
    }
    if "tc_min" in row:
        out.update(
            tc_min=_sig(row.get("tc_min")),
            duration_min=_sig(row.get("duration_min")),
            tc_by_formula={k: _sig((v or {}).get("tc_min")) for k, v in (row.get("tc") or {}).items()},
            inputs=row.get("inputs"),
            peaks=_peaks(row),
        )
        if row.get("tc_raised"):
            # TASK-4928: tc_min is already rounded up to the design criteria's minimum; say what was calculated
            out.update(tc_calc_min=_sig(row.get("tc_calc_min")), tc_raised=True)
        if row.get("out_of_range"):
            out["out_of_range"] = _data(row["out_of_range"])
    if row.get("arriving") is not None:
        out["arriving"] = [{"from_node": a.get("from_node"), "figure": a.get("figure")} for a in row["arriving"]]
        out["figure"] = row.get("figure")
        out["figure_note"] = row.get("figure_note")
    elif "figure" in row:
        out["figure"] = row.get("figure")
    return out


PAGE_LIMIT = 200  # rows of each of the two tables per read (the API gives at most 1,000)


def flows_view(project_id, set_id, doc: dict) -> dict:
    """What the tool answers from the API's flows doc (a page of it: ``paging`` says where each table stands)."""
    warnings = [
        {
            "code": w.get("code"),
            "sentence": _data(str(w.get("sentence") or "")),
            "dismissed": w.get("dismissed"),
            "subject_type": "flow_estimates" if w.get("fingerprint") else None,
            "subject_id": set_id if w.get("fingerprint") else None,
            "fingerprint": w.get("fingerprint"),
        }
        for w in doc.get("warnings") or []
        if isinstance(w, dict)
    ]
    return {
        "project_id": project_id,
        "sub_catchments_id": set_id,
        "version": doc.get("version"),
        "ready": bool(doc.get("ready")),
        "to_set_first": [_data(str(b.get("sentence") or "")) for b in doc.get("blockers") or [] if isinstance(b, dict)],
        "criteria": doc.get("criteria"),
        "storms": doc.get("storms"),
        "formulas": doc.get("formulas"),
        "sub_catchments": [_row(r) for r in doc.get("sub_catchments") or [] if isinstance(r, dict)],
        "nodes": [_row(r) for r in doc.get("nodes") or [] if isinstance(r, dict)],
        "diversions": doc.get("diversions") or [],
        "paging": doc.get("paging_both"),
        "warnings": warnings,
        # TASK-4820: method-limit warnings as a code and parameters (never blocking; the agent words them for the person)
        "method_warnings": [
            {"code": w.get("code"), "piece": w.get("name"), "row": w.get("row"), "params": w.get("params")}
            for w in doc.get("method_warnings") or []
            if isinstance(w, dict)
        ],
        "rule": FLOWS_RULE,
    }


def _say(view: dict) -> str:
    if not view["ready"]:
        first = "; ".join(str(s) for s in view["to_set_first"]) or "the design criteria"
        return f"No flows yet: {first}. The person sets them in the Design criteria panel."
    name = (view.get("criteria") or {}).get("tc_formula_name")
    return (
        f"Flows of {len(view['sub_catchments'])} sub-catchments by the {name} time of concentration, Rational peaks for "
        "the Minor and Major storms. Show the table; the person chooses the formula and the coefficients."
    )


@_tool("get_flow_estimates")
async def get_flow_estimates(
    project_id: Annotated[int, "The project ID"],
    sub_catchments_id: Annotated[int, "The set of sub-catchments: its `sub_catchments_id`"],
    version: Annotated[int | None, "Read this version number (default: the draft, else the latest)"] = None,
    offset: Annotated[int, "Start at this row of each table (sub_catchments and nodes); see `paging`"] = 0,
    limit: Annotated[int, "At most this many rows of each table per read; see `paging`"] = PAGE_LIMIT,
) -> str:
    """Read the flow estimates of a set of sub-catchments: per sub-catchment and per node's total catchment the time of
    concentration by the formula the engineer chose in the Design criteria (and by the other formulas while the
    sensitivity switch is on), the inputs used, and the Minor and Major Rational peak (Q = C i A / 360, m3/s) with its
    runoff coefficient, intensity (mm/h) and the rainfall-table rows read. `tc_min` is the time of concentration
    rounded up to the design criteria's minimum (min_tc_min); `tc_calc_min` is the calculated time when it was rounded
    up (then `tc_raised` is true). Per diversion the arriving peak (peaks
    added, no routing). `to_set_first` lists what the person must set before any number shows. Show the person the
    table; never choose a formula, a coefficient or a rainfall table, and never type a value: only the person does, in
    the browser. Read-only. A big set is read a page at a time: `paging` gives, for `sub_catchments` and `nodes`, the
    `total` rows and the `next_offset` to read next (null on the last page); pass it as `offset` for the next page.
    """
    url = f"/projects/{project_id}/sub-catchments/{sub_catchments_id}/flows/"
    base = {"version": version} if version is not None else {}
    page = {"offset": max(0, offset), "limit": max(1, min(limit, 1000))}
    first = await client.get(url, params={**base, **page, "section": "sub_catchments"})
    first = first if isinstance(first, dict) else {}
    second = await client.get(url, params={**base, **page, "section": "nodes"})
    second = second if isinstance(second, dict) else {}
    doc = {
        **first,
        "nodes": second.get("nodes") or [],
        "paging_both": {"sub_catchments": first.get("paging"), "nodes": second.get("paging")},
    }
    view = flows_view(project_id, sub_catchments_id, doc)
    await _hand_back(
        view, project_id, {"ready": view["ready"], "sub_catchments": len(view["sub_catchments"])}, _say(view)
    )
    return json.dumps(view, indent=2)
