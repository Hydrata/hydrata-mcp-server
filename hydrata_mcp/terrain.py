"""Terrain tools: presign, finalize and read a terrain upload."""

import asyncio
import json
import math
import re
from typing import Annotated

from fastmcp.exceptions import ToolError
from pydantic import Field, WrapValidator

from ._common import DATA_CLOSE, DATA_OPEN, UNRESOLVED_NEXT_STEP, _data, _tool, client, unresolved_levels_words
from ._helpers import (
    POLL_DEFAULT_TIMEOUT_SECONDS,
    _alternate,
    _elide_presigned,
    _hand_back,
    _poll_until,
    _post_result,
    _status_of,
)
from .client import HydrataAPIError

# ---------------------------------------------------------------------------
# TASK-2469 (W1.1, epic 2467) — project + terrain import tools.
#
# Four thin wrappers over the existing V2 REST API so a cold agent can author a
# project from files it moves ITSELF (decision D7: no tool accepts file
# contents). The presign/finalize pair is the FE's direct-to-S3 path
# (api_v2.py upload_presign / upload_finalize): the bytes never touch uwsgi,
# and no Terrain row exists until finalize. finalize kicks the SAME Celery
# chain as a multipart upload — create_terrain_gn_layer → create_supporting_models —
# which also seeds the project's SIX default Boundary/Friction/Inflow/Rainfall/
# Building/MeshRegion rows that W1.2's attach_input_layer PATCHes.
# ---------------------------------------------------------------------------

# Terrain.status runs creating → styling → ready | error (gn_anuga tasks.py
# :1473/:1542/:1620); only the two terminal states end a poll.
TERRAIN_TERMINAL_STATUSES = frozenset({"ready", "error"})


# ---------------------------------------------------------------------------
# Tool 10: create_project
# ---------------------------------------------------------------------------
@_tool("create_project")
async def create_project(
    name: Annotated[str, "Project name"],
    projection: Annotated[
        str,
        "Working CRS as an EPSG string. Hydrata accepts three families only: WGS84 UTM (EPSG:32601-32660 north, "
        "EPSG:32701-32760 south), GDA94 MGA (EPSG:28348-28358) and GDA2020 MGA (EPSG:7846-7859); national grids "
        "(British National Grid, US State Plane) are not supported yet. If the person's own data (survey, DEM, "
        "drawings) is in an MGA zone, use that MGA code (e.g. 'EPSG:7856', GDA2020 / MGA zone 56); otherwise use "
        "the WGS84 UTM zone of the site (e.g. 'EPSG:32756', WGS 84 / UTM 56S). If they mention their own data "
        "but not its grid, ask them before you create the project.",
    ],
) -> str:
    """Create a new ANUGA project. Returns the project record including its id, base_map and ui_url.

    The caller's own account becomes the owner. `projection` is the projected
    CRS every scenario in the project is meshed and run in: a WGS84 UTM, GDA94
    MGA or GDA2020 MGA code (any other grid is refused). Use the person's MGA
    zone when their own survey, DEM or drawings are in it, otherwise the site's
    WGS84 UTM zone; ask when it is unclear. The project's map is created alongside it; `ui_url`
    opens it — give it to the user. A project you create is unpublished
    (`is_published: false`): only its owner and members can see it until the
    user presses Publish in its Sharing panel in the browser — you cannot
    publish it. Next step for a new project: presign_terrain_upload.
    """
    body, status_code = await client.post("/projects/", json={"name": name, "projection": projection})
    result = json.loads(_post_result(body, status_code))
    project_id = result.get("id")
    if project_id is not None and result.get("base_map") is None:
        # The map can be created a moment after the 201: re-read the detail once.
        try:
            detail = await client.get(f"/projects/{project_id}/")
            if isinstance(detail, dict):
                result["base_map"] = detail.get("base_map")
        except HydrataAPIError:
            pass
    await _hand_back(
        result,
        project_id,
        {
            "project_id": project_id,
            "name": result.get("name", name),
            "projection": result.get("projection", projection),
            "base_map": result.get("base_map"),
        },
        f"Project {_data(result.get('name', name))} (id {project_id}, {projection}) is created. "
        "Here is its map; next I will upload the terrain.",
    )
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# Tool 11: presign_terrain_upload
# ---------------------------------------------------------------------------
@_tool("presign_terrain_upload")
async def presign_terrain_upload(
    project_id: Annotated[int, "The project ID"],
    filename: Annotated[str, "Base name of the GeoTIFF, e.g. 'dem.tif' (a name only — never contents)"],
    content_type: Annotated[
        str,
        "MIME type the PUT will send (default 'image/tiff'). It is SIGNED into the "
        "URL, so the PUT must send exactly this Content-Type header.",
    ] = "image/tiff",
    size: Annotated[
        int | None,
        "File size in bytes (`stat -c %s <file>`). The API rejects > 5 GiB up front. Omit if unknown.",
    ] = None,
) -> str:
    """Step 1 of a terrain import: get a presigned S3 PUT URL for a GeoTIFF DEM.

    Only for a client that has a shell and an agent key AND a DEM no platform
    source covers. A connector agent with no shell (claude.ai) uses
    list_terrain_sources then create_terrain_from_source instead, or asks the
    user to upload their own DEM in the map.

    The import needs a launch-level agent key: a draft key can presign, but
    finalize_terrain_upload (and the multipart fallback below) answer a read or
    draft key 403 AGENT_LEVEL_INSUFFICIENT — check the key before moving bytes.

    The agent moves the bytes itself — no tool accepts file contents. After this
    call, PUT the file straight to `upload_url`, sending the SAME Content-Type
    you passed here (it is part of the signature; a mismatch is a 403
    SignatureDoesNotMatch before it is anything else):

        curl -sS -X PUT -H "Content-Type: image/tiff" --upload-file /path/dem.tif "$UPLOAD_URL"

    then call finalize_terrain_upload with the returned staging_key and
    process_id. Nothing exists in Hydrata until finalize; the URL expires after
    `expires_in` seconds (3600).

    Platform guidance: keep the terrain extent within 5° across and 40,000 km²
    (200 × 200 km). The API enforces that cap on its bbox-fetch path; an
    uploaded GeoTIFF is only rejected above 5 GiB, but a larger DEM will not
    mesh or run well. The GeoTIFF must carry a CRS; the import reprojects it to
    the site's UTM zone and builds a hillshade. Fallback when a presigned PUT is
    impossible: multipart-POST the file with the same agent key to
    /api/v2/anuga/projects/<id>/terrain/upload/ (form field `file`, optional
    `title`), which creates the terrain in one step — then get_terrain.
    """
    payload: dict = {"filename": filename, "content_type": content_type}
    if size is not None:
        payload["size"] = size
    body, status_code = await client.post(f"/projects/{project_id}/terrain/upload/presign/", json=payload)
    return _post_result(body, status_code)


# ---------------------------------------------------------------------------
# Tool 12: finalize_terrain_upload
# ---------------------------------------------------------------------------
@_tool("finalize_terrain_upload")
async def finalize_terrain_upload(
    project_id: Annotated[int, "The project ID"],
    staging_key: Annotated[str, "`staging_key` returned by presign_terrain_upload"],
    process_id: Annotated[
        str,
        "`process_id` returned by presign_terrain_upload (pass it so the upload's "
        "progress record is reused; the API tolerates its absence)",
    ] = "",
    title: Annotated[str, "Terrain title (default: the filename without .tif)"] = "",
    vertical_datum_declared: Annotated[
        str,
        "The datum the user SAYS the heights are on: `ahd` (Australian Height "
        "Datum), `orthometric_egm2008` or `ellipsoid`. Pass it only when the user told you; "
        "if they did not, ask them, do not guess. Stored as the terrain's declared datum, "
        "which beats Hydrata's own inference. Omit when unknown.",
    ] = "",
    levels_datum: Annotated[
        str,
        "The datum the PERSON'S levels (study, survey, tailwater) are on, e.g. `AHD`, "
        "`NAVD88`, `Ordnance Datum Newlyn` or an EPSG vertical code (`EPSG:5711`). A project fact, "
        "separate from the terrain's own datum. Pass it when the user told you; if they did not, "
        "ask them, do not guess. Sources disagree or unknown: pass `unknown` or `unresolved: <note>`, never a pick.",
    ] = "",
    convert_to_egm2008: Annotated[
        bool,
        "True to have Hydrata also make a copy of the terrain shifted from ellipsoid heights to EGM2008 "
        "(sea-level) heights once the import is done. Only with vertical_datum_declared `ellipsoid`, the "
        "datum the user told you; the original stays as it is. Default false.",
    ] = False,
) -> str:
    """Step 2 of a terrain import: register the PUT GeoTIFF as a Terrain and start the import.

    Needs a launch-level agent key (the import can start AWS Batch); a read or
    draft key gets 403 AGENT_LEVEL_INSUFFICIENT — the user creates a launch key
    on the site's Agents page (/agents/).

    Call this only after the presigned PUT returned 200. Creates the Terrain row
    (status `creating`) and queues the import chain — reproject to UTM, publish
    the layer + hillshade, style — which also seeds the project's six default
    boundary, friction, inflow, rainfall, building and mesh-region rows.
    Returns 202 with the terrain record; keep its `id` for get_terrain. A 400 UPLOAD_NOT_FOUND
    means no object is at `staging_key`: the PUT did not land (check its status
    code and Content-Type) — do not retry finalize until it has.

    Heights the user says are on the ellipsoid (raw GPS or satellite heights): pass
    convert_to_egm2008=True so a sea-level (EGM2008) copy is made after the import. For a
    terrain already in Hydrata, use convert_terrain_datum instead.
    """
    payload = {"staging_key": staging_key, "process_id": process_id, "title": title}
    declared = (vertical_datum_declared or "").strip().lower()
    if declared:
        if declared not in TERRAIN_DECLARED_DATUMS:
            raise ToolError(
                f"vertical_datum_declared must be one of {', '.join(TERRAIN_DECLARED_DATUMS)} "
                f"(got {vertical_datum_declared!r}). If the user has not said which datum the "
                "heights are on, ask them and leave this out."
            )
        payload["vertical_datum_declared"] = declared
    if convert_to_egm2008:
        if declared != "ellipsoid":
            # Hydrata honours the flag only for an ellipsoid declaration: anything else would be shifted twice.
            raise ToolError(
                "convert_to_egm2008 needs vertical_datum_declared='ellipsoid': only heights the user says are "
                "on the ellipsoid are shifted to EGM2008. Nothing was sent."
            )
        payload["convert_to_egm2008"] = True
    levels = (levels_datum or "").strip()
    if levels:
        payload["levels_datum"] = levels
    body, status_code = await client.post(
        f"/projects/{project_id}/terrain/upload/finalize/",
        json=payload,
    )
    result = json.loads(_post_result(body, status_code))
    say = (
        f"The terrain upload is registered (terrain {result.get('id')}, {result.get('status')}). "
        "The import takes minutes; I will tell you when it is ready to check on the map."
    )
    if convert_to_egm2008:
        say += (
            " Once it is in, Hydrata also makes a copy shifted from ellipsoid heights to EGM2008 (sea-level) heights,"
            " as a new terrain (it skips the copy if its own check finds the heights already on EGM2008)."
        )
    await _hand_back(
        result,
        project_id,
        {
            "terrain_id": result.get("id"),
            "title": result.get("title") or title,
            "status": result.get("status"),
            "convert_to_egm2008": bool(convert_to_egm2008),
        },
        say,
        panel="inputs",
    )
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# TASK-4336 (epic 4329 W1): the ellipsoid to EGM2008 shift of a terrain already in Hydrata.
# Wraps POST terrain/<id>/convert-datum/ (the map's Convert action): a new terrain, the source untouched.
# ---------------------------------------------------------------------------
@_tool("convert_terrain_datum")
async def convert_terrain_datum(
    project_id: Annotated[
        int, "The project ID (the key needs Contributor rights; a launch-level key since the shift can start AWS Batch)"
    ],
    terrain_id: Annotated[int, "The terrain whose heights are on the ellipsoid (get_terrain)"],
) -> str:
    """Make a copy of a terrain shifted from ellipsoid heights to EGM2008 (sea-level) heights.

    Use it only when the user says the terrain's heights are on the ellipsoid (raw GPS or satellite
    heights). The original terrain is kept unchanged; the copy is a new terrain the scenarios can use.
    For a GeoTIFF you are still uploading, pass convert_to_egm2008=True to finalize_terrain_upload instead.
    Hydrata refuses a terrain on AHD or already on EGM2008 (it would be shifted twice): that comes back
    as `outcome: refused` with Hydrata's words. A terrain converted before returns the existing copy
    (`outcome: already_converted`). The copy takes minutes: wait on it with get_terrain(project_id,
    terrain_id=<the new terrain_id>).
    """
    body, status_code = await client.post(
        f"/projects/{project_id}/terrain/{terrain_id}/convert-datum/", json={}, raise_for_status=False
    )
    body = body if isinstance(body, dict) else {"response": body}
    if status_code >= 400:
        if status_code >= 500:
            raise HydrataAPIError(f"POST convert-datum failed: {status_code} {body}", status=status_code)
        reason = body.get("detail") or body.get("error_code") or f"HTTP {status_code}"
        result = {
            "outcome": "refused",
            "http_status": status_code,
            "error_code": body.get("error_code"),
            "detail": _data(str(reason)),
            "source_terrain_id": terrain_id,
        }
        await _hand_back(
            result,
            project_id,
            {"source_terrain_id": terrain_id, "reason": result["detail"]},
            f"I did not convert the terrain: {_data(str(reason))} Nothing was created.",
            panel="inputs",
        )
        return json.dumps(result, indent=2)
    new_id = body.get("id")
    existing = status_code == 200
    result = {
        "outcome": "already_converted" if existing else "started",
        "http_status": status_code,
        "terrain_id": new_id,
        "source_terrain_id": terrain_id,
        "terrain": body,
        "next_step": f"Call get_terrain(project_id={project_id}, terrain_id={new_id}) to wait until it is ready.",
    }
    if existing:
        say = (
            f"Terrain {terrain_id} was already converted: its EGM2008 (sea-level) copy is terrain {new_id} "
            f"({body.get('status')}). Nothing new was made."
        )
    else:
        say = (
            f"Hydrata is making a copy of terrain {terrain_id} shifted from ellipsoid heights to EGM2008 "
            f"(sea-level) heights: terrain {new_id}. The original is unchanged. It takes minutes; I will tell you "
            "when it is ready to check on the map."
        )
    await _hand_back(
        result,
        project_id,
        {"terrain_id": new_id, "source_terrain_id": terrain_id, "status": body.get("status")},
        say,
        panel="inputs",
    )
    return json.dumps(_elide_presigned(result), indent=2)


# ---------------------------------------------------------------------------
# Tool 13: get_terrain
# ---------------------------------------------------------------------------
TERRAIN_DECLARED_DATUMS = ("ahd", "orthometric_egm2008", "ellipsoid")


def _datum_name(value) -> str | None:
    """A datum as a short string: a plain string, a `describe()` dict, or an inference dict."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("value", "label", "name", "datum_guess"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key].strip()
    return None


def _terrain_datum(record: dict) -> dict:
    """TASK-4061 (D9): `{declared, recorded, inferred, effective, effective_source}` for a terrain.

    Precedence recorded > declared > inferred. `recorded` is what a person recorded on the
    terrain (an Editor's entry); `declared` what was said at upload or by the terrain source;
    `inferred` is Hydrata's own guess from the raster, which is NOT a fact.
    """
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    recorded_row = record.get("recorded_vertical_datum")
    recorded = _datum_name(metadata.get("vertical_datum_recorded")) or (
        _datum_name(recorded_row) if isinstance(recorded_row, dict) and recorded_row.get("source") == "editor" else None
    )
    declared = _datum_name(metadata.get("vertical_datum_declared"))
    if declared is None and isinstance(recorded_row, dict) and recorded_row.get("source") != "editor":
        declared = _datum_name(recorded_row)  # a source stamp or embedded tag counts as declared
    inferred_raw = record.get("vertical_datum")
    inferred = None
    if isinstance(inferred_raw, dict):
        guess = _datum_name(inferred_raw.get("datum_guess"))
        if guess and guess != "unknown":  # 'unknown' = Hydrata could not tell, not a guess
            inferred = {
                "datum": guess,
                "confidence": inferred_raw.get("confidence"),
                "basis": inferred_raw.get("basis"),
            }
    elif _datum_name(inferred_raw):
        inferred = {"datum": _datum_name(inferred_raw), "confidence": None, "basis": None}
    if recorded:
        effective, source = recorded, "recorded"
    elif declared:
        effective, source = declared, "declared"
    elif inferred:
        effective, source = inferred["datum"], "inferred"
    else:
        effective, source = None, None
    return {
        "declared": declared,
        "recorded": recorded,
        "inferred": inferred,
        "effective": effective,
        "effective_source": source,
    }


def _basis_declared(record: dict) -> bool:
    raw = record.get("vertical_datum")
    return isinstance(raw, dict) and raw.get("basis") == "declared"


def _without_inferred_guess(record: dict) -> dict:
    """The terrain record without `inferred_datum_guess` / `inferred_confidence` (TASK-4118), top level and
    inside `vertical_datum`/`metadata.vertical_datum`."""
    drop = ("inferred_datum_guess", "inferred_confidence")
    cleaned = {k: v for k, v in record.items() if k not in drop}
    if isinstance(cleaned.get("vertical_datum"), dict):
        cleaned["vertical_datum"] = {k: v for k, v in cleaned["vertical_datum"].items() if k not in drop}
    metadata = cleaned.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("vertical_datum"), dict):
        cleaned["metadata"] = {
            **metadata,
            "vertical_datum": {k: v for k, v in metadata["vertical_datum"].items() if k not in drop},
        }
    return cleaned


# TASK-4459 (D16): the agent's own words, not the API's: leaving ground out overrules the terrain, so a person does it.
EXTRAPOLATED_PERSON_ONLY = "Only you can leave this ground out, in Catchments."
EXTRAPOLATED_NEXT_STEP = (
    "Tell the person that only they can leave this ground out, in Catchments; do not do it yourself."
)
DATUM_MIX_WORDS = "Do not mix the two sets of heights."


def _without_marked_ground(record):
    """``record`` with its `extrapolated_ground` cut to what an agent reads: the marked ground's geometry is for the
    person's map (and can be tens of kB), and the API's note to agents is not relayed as data (TASK-4459)."""
    extrapolated = record.get("extrapolated_ground") if isinstance(record, dict) else None
    if not isinstance(extrapolated, dict):
        return record
    return {
        **record,
        "extrapolated_ground": {k: v for k, v in extrapolated.items() if k not in ("geometry", "agent_note")},
    }


@_tool("get_terrain")
async def get_terrain(
    project_id: Annotated[int, "The project ID"],
    terrain_id: Annotated[
        int | None,
        "The terrain ID from finalize_terrain_upload. Omit to follow the project's newest terrain.",
    ] = None,
    timeout_seconds: Annotated[
        int,
        "How long this call keeps polling before it returns `timed_out` "
        "(default 110, ceiling 110: hydrata.com's edge cuts a longer silent call). "
        "0 = one status read, no waiting.",
    ] = POLL_DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: Annotated[float, "Seconds between polls (default 5)"] = 5.0,
) -> str:
    """Poll a terrain's import until it is `ready` (or `error`), bounded by timeout_seconds.

    Returns `outcome` — exactly one of `ready`, `error`, `timed_out`, `not_found`
    (the project has no terrain yet; an unknown terrain_id is an API 404 error
    instead) — plus the last `status` seen (creating → styling → ready | error)
    and `phase` (that status, or `not_found`; never empty),
    `polls`, `elapsed_seconds` and the full `terrain` record (its `gn_layer` is
    the published elevation dataset pk once ready). An import takes minutes to
    tens of minutes (the SAME 32 MB 1 m DEM measured 4.5 min once and 26 min
    once — the worker's S3 download speed dominates), so `timed_out` is normal
    and NOT a failure: keep calling with the same arguments while `status` is
    still `creating`/`styling`; several calls in a row is expected. `error` is
    terminal — the import failed and no default input rows were seeded; upload
    a corrected GeoTIFF as a new terrain.

    A ready terrain whose import check found extrapolated ground (flat-sided triangles padding it out to its
    edge, not surveyed ground) carries `extrapolated_ground` (`state` `flagged` or `left_out`) and a WARNING in
    `say_to_user`: relay it. Only the person can leave that ground out of the drainage analysis, on the map.

    `ready` is written by the import task; the project's default input rows
    (Boundary 01, Friction 01, Inflow 01, Rainfall 01, Building 01,
    MeshRegion 01, one GeoNode layer each) are seeded by the NEXT task in the
    chain and appear over the following ~30 s. Poll the input-layer list until
    it is non-empty before attaching your own layer to a default row.
    """
    if terrain_id is not None:
        path = f"/projects/{project_id}/terrain/{terrain_id}/"
    else:
        path = f"/projects/{project_id}/terrain/"

    async def fetch():
        data = await client.get(path)
        if terrain_id is not None:
            return data, None
        # GET /terrain/ answers a BARE JSON array (no count/results); follow
        # the newest row, which is the one the caller just finalized.
        rows = data if isinstance(data, list) else data.get("results", [])
        newest = max(rows, key=lambda row: row.get("id", 0)) if rows else None
        return newest, len(rows)

    def is_terminal(value):
        terrain, _ = value
        # No terrain at all is `not_found` — terminal, nothing to wait for.
        return terrain is None or _status_of(terrain) in TERRAIN_TERMINAL_STATUSES

    (terrain, terrain_count), polls, elapsed, timed_out = await _poll_until(
        fetch, is_terminal, timeout_seconds, poll_interval_seconds
    )
    status = _status_of(terrain)
    if terrain is None:
        outcome = "not_found"
    elif timed_out:
        outcome = "timed_out"
    else:
        outcome = status
    result: dict = {
        "outcome": outcome,
        "status": status,
        # TASK-3204 — never empty: the import stage, or `not_found`.
        "phase": status or ("not_found" if terrain is None else "unknown"),
        "polls": polls,
        "elapsed_seconds": elapsed,
        "terrain": terrain,
    }
    if terrain_id is None:
        result["terrain_count"] = terrain_count
    record = terrain if isinstance(terrain, dict) else {}
    datum = _terrain_datum(record)
    if record and (datum["effective_source"] in ("declared", "recorded") or _basis_declared(record)):
        # TASK-4118: the datum is a fact someone declared; Hydrata's own measured guess beside it is noise.
        record = _without_inferred_guess(record)
        result["terrain"] = record
    summary = {
        key: record.get(key)
        for key in (
            "id",
            "bbox_wgs84",
            "dem_elev_min",
            "dem_elev_max",
            "nodata_fraction",
            "native_crs",
            "native_resolution_m",
        )
    }
    result["vertical_datum"] = datum
    summary["vertical_datum"] = datum
    levels = record.get("levels_datum") if isinstance(record.get("levels_datum"), dict) else None
    mismatch = record.get("levels_datum_mismatch") if isinstance(record.get("levels_datum_mismatch"), str) else None
    result["levels_datum"] = levels
    summary["levels_datum"] = levels
    if mismatch:
        summary["levels_datum_mismatch"] = mismatch
    separation = record.get("geoid_separation") if isinstance(record.get("geoid_separation"), dict) else None
    summary["geoid_separation"] = separation
    # TASK-4459 (epic 4445 W3.3, D11, D16): the import check's extrapolated ground. The agent reads the warning; the
    # marked ground's geometry is for the map, so it is not relayed. Leaving it out is a person's act on the map.
    record = _without_marked_ground(record)
    extrapolated = record.get("extrapolated_ground") if isinstance(record.get("extrapolated_ground"), dict) else None
    if extrapolated:
        result["terrain"] = record
        summary["extrapolated_ground"] = {
            k: extrapolated.get(k) for k in ("state", "fraction", "cells", "excluded_ground_id")
        }
    steps: list[str] = []
    if outcome == "ready":
        nodata = record.get("nodata_fraction")
        nodata = f"{nodata:.1%}" if isinstance(nodata, (int, float)) else "an unknown share"
        say = (
            f"The terrain is ready: elevation {record.get('dem_elev_min')} to "
            f"{record.get('dem_elev_max')} m, {nodata} of cells without data, native CRS "
            f"{record.get('native_crs')}. Open the link and check it covers the whole site."
        )
        if datum["effective_source"] == "inferred":
            say += (
                f" Hydrata's own check guesses the heights are on {datum['effective']}, but that is "
                "a guess, not a fact."
            )
            steps.append(
                "Ask the person which vertical datum their levels are in (for example AHD, EGM2008 or ellipsoidal) before "
                "you rely on it, and do not tell them it is confirmed."
            )
        elif datum["effective"]:
            say += f" Heights are on {datum['effective']} ({datum['effective_source']})."
        else:
            say += " No vertical datum is recorded."
            steps.append("Ask the person which datum their levels are in.")
        if mismatch:
            say += f" WARNING: {_data(mismatch)} {DATUM_MIX_WORDS}"
            steps.append("Tell the person about the datum warning.")
        elif levels is not None and levels.get("resolved") is False:
            say += f" {unresolved_levels_words(levels, separation)}"
            steps.append(UNRESOLVED_NEXT_STEP)
        elif levels is None:
            say += " The project has no levels datum yet."
            steps.append(
                "Find out from the person which datum their levels are on, and record their answer with set_levels_datum."
            )
        if extrapolated and extrapolated.get("state") == "flagged":
            fix = extrapolated.get("fix_sentence")
            say += (
                f" WARNING: {_data(extrapolated.get('sentence'))} {f'{fix} ' if fix else ''}{EXTRAPOLATED_PERSON_ONLY}"
            )
            steps.append(EXTRAPOLATED_NEXT_STEP)
        elif extrapolated and extrapolated.get("state") == "left_out":
            say += f" {_data(extrapolated.get('sentence'))}"
    elif outcome == "error":
        say = "The terrain import failed; the GeoTIFF needs fixing and uploading again."
    elif outcome == "not_found":
        say = "This project has no terrain yet."
    else:
        say = f"The terrain is still importing ({status}); I am still waiting on it."
    if steps:
        result["next_step"] = " ".join(steps)
    await _hand_back(
        result,
        project_id,
        summary,
        say,
        panel="inputs",
        layer=_alternate(record.get("gn_layer_name")) if outcome == "ready" else None,
    )
    # TASK-3187 — this tool composes its own envelope, so elide the COMPOSED
    # result; the terrain record carries no signed key today (future-proofing).
    return json.dumps(_elide_presigned(result), indent=2)


# ---------------------------------------------------------------------------
# TASK-4337 (epic 4329 W1, D7): record the person's levels datum on a project that already has a terrain.
# PATCH projects/<id>/levels-datum/ (Editor+). The terrain's OWN datum is a separate fact (vertical-datum route).
# ---------------------------------------------------------------------------
@_tool("set_levels_datum")
async def set_levels_datum(
    project_id: Annotated[int, "The project ID (the key's person needs Editor rights on it)"],
    levels_datum: Annotated[
        str,
        "The datum the PERSON'S levels (study, survey, tailwater) are on, in their words: `AHD`, `NAVD88`, "
        "`Ordnance Datum Newlyn`, or an EPSG vertical code such as `EPSG:5711`. Ask the user; never guess. Sources disagree or unknown: pass `unknown` or `unresolved: <note>`, never a pick.",
    ],
) -> str:
    """Record which height datum the user's own levels are on, for a project that already has its terrain.

    Use it when get_terrain or get_project says the project has no levels datum, or the user corrects it.
    For a new terrain, pass levels_datum to create_terrain_from_source instead. This is a fact about the
    person's numbers, not about the terrain: it never changes the terrain's own datum. Hydrata compares the
    two and returns `levels_datum_mismatch` when they differ: relay it.
    """
    levels = levels_datum.strip() if isinstance(levels_datum, str) else ""
    if not levels:
        raise ToolError(
            "levels_datum is required: the datum the user's levels are on (for example AHD, NAVD88, "
            "Ordnance Datum Newlyn or EPSG:5711). If the user has not said, ask them, do not guess. Nothing was sent."
        )
    body, status_code = await client.patch(f"/projects/{project_id}/levels-datum/", json={"levels_datum": levels})
    result = {**(body if isinstance(body, dict) else {"response": body}), "http_status": status_code}
    recorded = result.get("levels_datum") if isinstance(result.get("levels_datum"), dict) else None
    mismatch = result.get("levels_datum_mismatch") if isinstance(result.get("levels_datum_mismatch"), str) else None
    name = (recorded or {}).get("label") or (recorded or {}).get("datum") or levels
    if (recorded or {}).get("resolved") is False:
        separation = result.get("geoid_separation") if isinstance(result.get("geoid_separation"), dict) else None
        say = f"Recorded (project {project_id}): {unresolved_levels_words(recorded, separation)}"
        result["next_step"] = UNRESOLVED_NEXT_STEP
    else:
        say = f"Recorded: your levels are on {_data(str(name))} (project {project_id})."
    if mismatch:
        say += f" WARNING: {_data(mismatch)} {DATUM_MIX_WORDS}"
        result["next_step"] = "Tell the person about the datum warning."
    summary = {"project_id": project_id, "levels_datum": recorded, "terrain_id": result.get("terrain")}
    if mismatch:
        summary["levels_datum_mismatch"] = mismatch
    await _hand_back(result, project_id, summary, say, panel="inputs")
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# TASK-4059 (W3.1, epic 4051) — Hydrata's own terrain sources.
#
# Wraps two EXISTING routes (no hydrata change): GET terrain/sources/?bbox= and
# POST terrain/create-from-bbox/. An agent that needs a DEM for a site asks
# Hydrata what it can fetch (GA 5 m LiDAR where it has data, Copernicus 30 m
# elsewhere) instead of pulling its own from a bucket with operator credentials.
# ---------------------------------------------------------------------------
def _bbox_args(bbox) -> list[float] | None:
    """`[min_lon, min_lat, max_lon, max_lat]` as four finite numbers, west < east, south < north, else None."""
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
        return None
    if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        return None
    return [float(v) for v in bbox]


def _interest_args(interest, box: list[float]) -> list[float] | None:
    """The area of interest (the box the user first drew) as four numbers inside ``box``; None when not given. Raises when it is
    not a good box or not inside ``box`` (nothing is sent)."""
    if interest is None or interest == []:
        return None
    area = _bbox_args(interest)
    slack = 1e-9
    if area is None or not (
        area[0] >= box[0] - slack
        and area[1] >= box[1] - slack
        and area[2] <= box[2] + slack
        and area[3] <= box[3] + slack
    ):
        raise HydrataAPIError(_INTEREST_REFUSAL)
    return area


def _q(values: list[float]) -> str:
    """A box as a query value: every digit kept (a rounded box could fall inside the one asked for)."""
    return ",".join(format(v, ".10g") for v in values)


_INTEREST_REFUSAL = (
    "interest must be [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees (4 numbers, west < east, south < north), "
    "and lie inside bbox. Nothing was sent."
)
# The catchment finding is fetched apart from the list, with the server's own longer limit (10 s) plus a little.
FINDING_TIMEOUT_SECONDS = 12.0

_BBOX_REFUSAL = (
    "bbox must be [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees (4 numbers, "
    "west < east, south < north). Nothing was sent."
)


def _source_line(row: dict) -> str:
    cap = row.get("cap") or {}
    line = (
        f"{row.get('name')} ({row.get('resolution_m'):g} m, covers {row.get('coverage_pct'):.0f}% of the box, "
        f"heights on {row.get('vertical_datum')}, licence {row.get('licence')})"
        if isinstance(row.get("resolution_m"), (int, float)) and isinstance(row.get("coverage_pct"), (int, float))
        else f"{row.get('name')}"
    )
    if cap.get("state") != "ok":
        line += f" - too large: {cap.get('message')}"
    return line


def _join_and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _limit_numbers(limits: dict) -> str:
    """The two numbers behind "over the terrain limit" (the box's size and the maximum), as `: A against a maximum of B`."""
    area, max_area, max_span = limits.get("area_km2"), limits.get("max_area_km2"), limits.get("max_span_deg")
    if isinstance(area, (int, float)) and isinstance(max_area, (int, float)) and area > max_area:
        return f" ({area:,.0f} km² against a maximum of {max_area:,.0f} km²)"
    if isinstance(max_span, (int, float)):
        return f" (its span is over the maximum of {max_span:g}° on each side)"
    return ""


_COVERAGE_CAVEAT = " The check may be incomplete near a coast or the edge of the published data."
_COVERAGE_CAVEAT_INTEREST = (
    " The check of the terrain box may be incomplete near a coast or the edge of the published data."
)
_LIMIT = 1300  # no words (with the offer) are longer than this many characters: long lists are summarised, never a caveat dropped
# A plain sentence for every `reason` code the server (or this client) can give; the code never shows in the words.
_REASON_WORDS = {
    "region_not_available": "No river data is published for this part of the world yet, so the box could not be checked.",
    "source_not_available": "The river data is not available right now, so the box could not be checked.",
    "timeout": "The check took too long, so the box was not checked.",
    "busy": "The check is busy, so the box was not checked; try again in a moment.",
    "read_error": "The river data could not be read, so the box was not checked.",
    "disabled": "The check is switched off.",
    "too_large": "The box is too large to check.",
    "bad_bbox": "The box is not valid (it needs a west, south, east and north with west below east and south below north).",
    "bad_interest": "The area drawn is not valid (it must be a box inside the box to fetch).",
    "unavailable": "The check could not be reached, so the box was not checked.",
}


def _reason_words(reason) -> str:
    return (
        _REASON_WORDS.get(reason)
        if isinstance(reason, str) and reason in _REASON_WORDS
        else "The box could not be checked."
    )


_EXTERNAL = "an external catchment from HydroSHEDS with a hydrograph (your own series or a constant flow)"


def _num(value, default=None):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _km2_words(value: float) -> str:
    return f"{value:,.0f}" if value >= 100 else f"{value:,.1f}"


def _km2_text(value: float) -> str:
    """``value`` km² as a person reads it: "under 0.1 km²" below 0.05 (it would print as "0.0 km²"), else the number and unit."""
    return "under 0.1 km²" if value < 0.05 else f"{_km2_words(value)} km²"


def _share_words(share: float) -> str:
    """A share as a person reads it, from the payload's own value (the server's ``box_share_words`` when it sends it): never
    0.0% for a share above 0, never 100% unless it is exactly 100."""
    if share >= 100.0:
        return "100%"
    if share < 0.1:
        return "under 0.1%" if share > 0 else "0%"
    if share > 99.9:
        return "over 99.9%"
    return f"{share:.1f}%"


def _plural_words(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _pl(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _floor5(v: float) -> float:
    r = round(v, 5)
    return round(r - 1e-5, 5) if r > v else r


def _ceil5(v: float) -> float:
    r = round(v, 5)
    return round(r + 1e-5, 5) if r < v else r


def _counted_rivers(finding: dict) -> list[dict]:
    """The mapped rivers that count toward what drains into the box (an inflow counts; tiny, margin and re-entering ones do not: a re-entry counts only when ground joined it outside the box)."""
    rivers = finding.get("entering_rivers")
    return [
        r
        for r in (rivers if isinstance(rivers, list) else [])
        if isinstance(r, dict)
        and r.get("origin") == "hydrorivers"
        and r.get("role") in ("drives", "inflow", "unlocated")
    ]


def _offer_words(finding: dict, fetched: bool, level: int = 0) -> str:
    box = finding.get("suggested_box")
    if not box:
        fixes = finding.get("fixes") or []
        external = any(f.get("fix") == "propose_external_catchment" and f.get("available") for f in fixes)
        if finding.get("flagged_inflows") or external:
            return f" Do you have terrain for the upstream area? If not, I can propose {_EXTERNAL}."
        return ""
    area_sb = _num(finding.get("suggested_box_area_km2"))
    limits = finding.get("suggested_box_limits") or {}
    # 5 decimal places, rounded outward: never a box smaller than the one the server offered
    sb = f"longitude {_floor5(box[0]):.5f} to {_ceil5(box[2]):.5f}, latitude {_floor5(box[1]):.5f} to {_ceil5(box[3]):.5f}"
    if area_sb is not None:
        sb += f", about {area_sb:,.0f} km²"
    if limits.get("state") not in (None, "ok"):
        return (
            f" The suggested box ({sb}) is over the terrain limit{_limit_numbers(limits)}. Do you have terrain for the "
            f"upstream area? If not, I can propose {_EXTERNAL}."
        )
    drew = ""
    if finding.get("flagged_inflows") and level < 2:
        # plain words: the offer is for the ground the box can hold; the flagged inflow(s) still need an inflow at the crossing
        n_flag = len(finding["flagged_inflows"]) if isinstance(finding["flagged_inflows"], list) else 1
        drew = (
            f"The suggested box does not hold the {_pl(n_flag, 'river', 'rivers')} flagged above: "
            f"{_pl(n_flag, 'it still needs', 'they still need')} an inflow at the crossing."
        )
    reason = _offer_reason(finding) if level < 2 else ""
    if reason:
        drew = f"{reason} {drew}".strip()
    if fetched:
        return (
            f" The fetch for the box you gave has started. Do you have terrain for the upstream area? If not, the suggested "
            f"box is {sb}. {drew}"
        ).rstrip()
    if level == 2:
        return f" Do you have upstream terrain? If not, I can fetch the suggested box: {sb}. {drew}".rstrip()
    return f" Do you have terrain for the upstream area? If not, I can fetch the suggested box instead: {sb}. {drew}".rstrip()


def _offer_reason(finding: dict) -> str:
    """Why an answer with an area of interest still makes a larger offer (the server's words, mirrored)."""
    if not finding.get("interest"):
        return ""
    added = finding.get("suggested_box_added_by_offer")
    n = len(added) if isinstance(added, list) else 0
    if n:
        return (
            f"The suggested box was widened to hold {n} more mapped {_pl(n, 'river', 'rivers')} upstream of the listed "
            f"crossings ({_pl(n, 'it flows', 'they flow')} to the area you drew)."
        )
    return "The suggested box holds the ground upstream of the crossings that flow to the area you drew."


def _name_of(river: dict) -> str | None:
    name = river.get("name")
    return _data(name) if name else None


def _new_and_size(x: dict) -> tuple[float | None, float | None, bool]:
    """``(new ground, the river's full size, they differ materially)`` of a flagged inflow (TASK-4892, D3): the flag is judged on the
    new ground the crossing brings into the box; the river's size is said beside it when it differs by more than 1 % and 1 km²."""
    gain = _num(x.get("new_ground_km2"))
    size = _num(x.get("river_area_km2"))
    if gain is None:
        gain = _num(x.get("upstream_area_km2"))
    if gain is None or size is None:
        return gain, size, False
    return gain, size, abs(size - gain) > max(0.01 * size, 1.0)


def _margin_largest_words(finding: dict) -> str:
    """`` (the largest drains about M km²)`` from the margin rivers the server lists: only when more than one is listed (empty when it lists none or no area)."""
    rivers = finding.get("margin_rivers")
    sizes = [
        _num(r.get("upstream_area_km2")) for r in (rivers if isinstance(rivers, list) else []) if isinstance(r, dict)
    ]
    sizes = [v for v in sizes if v is not None]
    return f" (the largest drains about {_km2_text(max(sizes))})" if len(sizes) > 1 else ""


def _inflow_words(x: dict, interest: bool, box_label: str) -> str:
    """One flagged inflow in words (empty when it has no crossing): the new ground it brings into the box, and the river's full size
    beside it when they differ."""
    lon, lat = _num(x.get("lon")), _num(x.get("lat"))
    if lon is None or lat is None:
        return ""
    km2, size, differs = _new_and_size(x)
    name = _name_of(x)
    edge = "the terrain box edge " if interest else ""
    if differs:
        subject = f"{name}" if name else "The river"
        return (
            f"{subject} brings about {_km2_text(km2)} of new ground into {box_label} where it crosses {edge}at longitude "
            f"{lon:.4f}, latitude {lat:.4f} (the river drains about {_km2_text(size)} here): too much to extend the "
            "terrain to, so model part of the catchment, with an inflow at that crossing."
        )
    drains = (
        f"drains about {_km2_text(km2)}, too much to extend the terrain to:"
        if km2 is not None
        else "is too big to extend the terrain to:"
    )
    subject = (
        f"{name} crosses {edge}at longitude {lon:.4f}, latitude {lat:.4f} and "
        if name
        else f"The river crossing {edge}at longitude {lon:.4f}, latitude {lat:.4f} "
    )
    return f"{subject}{drains} model part of the catchment, with an inflow at that crossing."


def _inflow_short(
    x: dict, box_label: str = "the box", coords: bool = True, name: bool = True, compact: bool = False
) -> str:
    """A flagged inflow in a few words (used when the message is long: the 3 largest are named, the rest counted)."""
    lon, lat = _num(x.get("lon")), _num(x.get("lat"))
    if lon is None or lat is None:
        return ""
    km2, size, differs = _new_and_size(x)
    name = (_name_of(x) if name else None) or "A river"
    where = f" at longitude {lon:.4f}, latitude {lat:.4f}" if coords else ""
    if differs and compact:  # the shortest level: the figure, the crossing, then the river's size
        return f"{name} brings about {_km2_text(km2)} of new ground{where} (river size {_km2_text(size)})."
    if differs:
        return (
            f"{name} brings about {_km2_text(km2)} of new ground into {box_label}{where} (the river drains about "
            f"{_km2_text(size)} here)."
        )
    return f"{name} drains about {_km2_text(km2) if km2 is not None else 'a large area'}{where}."


def _inflow_tiny(x: dict) -> str:
    """The shortest form of a flagged inflow after the first: its figure and its crossing, built from the fields (never by
    cutting the longer sentence)."""
    lon, lat = _num(x.get("lon")), _num(x.get("lat"))
    if lon is None or lat is None:
        return ""
    km2, _size, differs = _new_and_size(x)
    what = _km2_text(km2) if km2 is not None else "a large area"
    return f"Another: about {what}{' of new ground' if differs else ''} at longitude {lon:.4f}, latitude {lat:.4f}."


def _reentry_words(counted: list[dict], box_label: str) -> str:
    """The counted rivers whose water had already been in the box: only the ground that joined it outside is new."""
    again = [r for r in counted if r.get("reentry")]
    k = len(again)
    if not k:
        return ""
    new = sum(_num(r.get("upstream_area_km2"), 0) or 0 for r in again)
    names = [_data(r["name"]) for r in again if r.get("name")][:3]
    who = f" ({_join_and(names)}{' and others' if names and k > len(names) else ''})" if names else ""
    return (
        f" At {k} of these crossings{who} the river had already been inside {box_label}: only the ground that joined it "
        f"while outside, about {_km2_text(new)}{' in all' if k > 1 else ''}, is new."
    )


def _shorten_names(value, cap: int):
    """A copy of ``value`` with every ``name`` string cut to ``cap`` characters (and "…"): the words keep their caveats and coordinates."""
    if isinstance(value, dict):
        return {
            k: (
                v[: cap - 1].rstrip() + "…"
                if k == "name" and isinstance(v, str) and len(v) > cap
                else _shorten_names(v, cap)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_shorten_names(v, cap) for v in value]
    return value


def _catchment_words(finding, fetched: bool = False) -> str:
    """The catchment finding as words, with the data-coverage caveat added HERE, once, for every status that has a message
    (a partial-coverage answer never goes without it, whatever the path of the words). Never raises: a payload that cannot
    be read (a wrong type anywhere in it) is worded as an unavailable check, so the fetch and the list go on. The words with the
    offer are at most :data:`_LIMIT` characters: a longer answer is worded again with its lists summarised harder (levels 1 and 2)."""
    try:
        interest = isinstance(finding, dict) and bool(finding.get("interest"))
        note = _COVERAGE_CAVEAT_INTEREST if interest else _COVERAGE_CAVEAT
        text = ""
        for level in (0, 1, 2):
            body, offer = _catchment_parts(finding, fetched, level)
            if (
                isinstance(finding, dict)
                and finding.get("status") in ("ok", "no_reference")
                and finding.get("coverage") not in (None, "full")
                and _COVERAGE_CAVEAT.strip() not in body
                and _COVERAGE_CAVEAT_INTEREST.strip() not in body
            ):
                body += note
            text = body + offer
            if len(text) <= _LIMIT:
                break
        for cap, lvl in (
            (80, 2),
            (24, 2),
            (24, 3),
        ):  # still long: shorten the river NAMES (never a caveat or the offer), then word it again at level 2
            if len(text) <= _LIMIT:
                break
            short = _shorten_names(finding, cap)
            body, offer = _catchment_parts(short, fetched, lvl)
            if (
                isinstance(short, dict)
                and short.get("status") in ("ok", "no_reference")
                and short.get("coverage") not in (None, "full")
                and _COVERAGE_CAVEAT.strip() not in body
                and _COVERAGE_CAVEAT_INTEREST.strip() not in body
            ):
                body += note
            text = body + offer
        if (
            len(text) > _LIMIT
        ):  # the very last resort: the body is cut at a word, never inside a <untrusted-data> envelope
            room = max(200, _LIMIT - len(offer) - 1)
            cut = body[:room].rsplit(" ", 1)[0].rstrip(",;:")
            if cut.rfind(DATA_OPEN) > cut.rfind(DATA_CLOSE):
                cut = cut[: cut.rfind(DATA_OPEN)].rstrip(" ,;:")
            text = (cut + "…" + offer)[:_LIMIT]
        return text
    except Exception:  # noqa: BLE001 - words must never sink the tool
        return (
            "Catchment check unavailable: the answer could not be read, so this box has not been compared with the "
            "HydroSHEDS catchment. The fetch can still go ahead."
        )


def _catchment_parts(finding, fetched: bool = False, level: int = 0) -> tuple[str, str]:
    """``(words, offer words)`` of the catchment finding (TASK-4892) for the agent to say: data first, fixes in order, never an acknowledgement.

    The finding follows the mapped rivers that ENTER the box: each has its own upstream catchment, the inflow total counts a
    shared catchment once, and the share is the box over the box plus that inflow. With an area of interest (`interest`) the
    finding is judged for "the area you drew" inside "the terrain box", and every sentence says which it means. Every sentence
    is keyed off the payload's counts and flags. ``fetched``: create_terrain_from_source has already started the fetch for the
    box it was given (the finding never blocks it). River names are OpenStreetMap text, so they are data. Empty when the
    server sent no finding. ``level`` 1 and 2 word the lists shorter (one sentence for what is listed and not counted; the 3 largest
    flagged inflows in a clause, at level 2 without coordinates, the offer's reason left out): no caveat is dropped.
    """
    if not isinstance(finding, dict):
        return "", ""
    if finding.get("status") == "unavailable" and finding.get("reason") == "too_large":
        said = str(finding.get("message") or "").strip() or "the box is over the terrain limit."
        head = "" if said.startswith("Catchment check unavailable") else "Catchment check unavailable: "
        return (
            f"{head}{said} The box was not compared with the HydroSHEDS catchment. Draw a smaller box to check it.",
            "",
        )
    if finding.get("status") == "unavailable":
        plain = _reason_words(finding.get("reason"))
        return (
            f"Catchment check unavailable: {plain[:1].lower()}{plain[1:]} This box has not been compared with the "
            "HydroSHEDS catchment. The fetch can still go ahead."
        ), ""
    if finding.get("status") != "ok":
        return str(finding.get("message") or ""), ""
    compact = (
        level >= 3
    )  # level 3: the shortest wording, with the optional detail (the not-counted breakdown) folded into one total
    level = min(level, 2)
    basis = finding.get("catchment_basis") or {}
    cite = f"{basis.get('source', 'HydroSHEDS')} {basis.get('version', 'v1')}, {basis.get('grade', 'screening')} grade"
    counted = _counted_rivers(finding)
    n_counted = int(_num(finding.get("inflow_river_count"), len(counted)))
    n_tiny = int(_num(finding.get("tiny_river_count"), 0))
    n_margin = int(_num(finding.get("margin_river_count"), 0))
    n_assumed = int(_num(finding.get("direction_assumed_count"), 0))
    n_partial = int(_num(finding.get("upstream_partial_coverage_count"), 0))
    n_unresolved = int(_num(finding.get("interest_unresolved_count"), 0))
    n_unlocated = int(_num(finding.get("unlocated_river_count"), 0))
    n_down = int(_num(finding.get("downstream_river_count"), 0))
    raw_inflows = finding.get("flagged_inflows")
    inflows = sorted(
        [x for x in (raw_inflows if isinstance(raw_inflows, list) else []) if isinstance(x, dict)],
        key=lambda x: -(_new_and_size(x)[0] or 0),
    )
    interest = bool(finding.get("interest"))
    box_label = "the terrain box" if interest else "this box"
    drew = "the area you drew"
    # the count of rivers that enter but do not flow to the area drawn is said on every path (never left out)
    margin = ""
    if n_margin:
        margin = (
            f" {_plural_words(n_margin, 'other mapped river enters', 'other mapped rivers enter')} {box_label} but "
            f"{_pl(n_margin, 'does', 'do')} not flow to {drew}: {_pl(n_margin, 'it is', 'they are')} not counted"
            f"{_margin_largest_words(finding)}."
        )
    # crossings listed but not counted again (water that left the box and came back) are said on every path
    contained = ""
    if n_down:
        contained += (
            f" {_plural_words(n_down, 'mapped crossing', 'mapped crossings')} of {box_label} {_pl(n_down, 'brings', 'bring')} back "
            f"water that was already in {box_label} (it left and came back) and {_pl(n_down, 'is', 'are')} not counted "
            f"as {_pl(n_down, 'a river', 'rivers')} entering."
        )
    # the direction of a crossing that is only assumed is said on every path
    assumed = ""
    if n_assumed:
        assumed = (
            f" The flow direction of {n_assumed} {_pl(n_assumed, 'crossing', 'crossings')} of {box_label} {_pl(n_assumed, 'is', 'are')} assumed from "
            "how the line is drawn."
        )
    overcount = ""
    if finding.get("inflow_area_may_overcount"):
        overcount = (
            f" The total for {box_label} may count some ground twice: the check for rivers that leave and re-enter it "
            "could not be finished."
        )

    if n_counted == 0 and n_unresolved:
        # rivers that could not be followed are the main statement: nothing is said about rivers that "flow to" the area
        words = (
            f"{_plural_words(n_unresolved, 'mapped river enters', 'mapped rivers enter')} {box_label} but could not be "
            f"followed to {drew}, so it is not known whether {_pl(n_unresolved, 'it flows', 'they flow')} to it: "
            f"{_pl(n_unresolved, 'it is', 'they are')} not counted."
        )
        if n_tiny:
            words += (
                f" {_plural_words(n_tiny, 'stream entering', 'streams entering')} {box_label} {_pl(n_tiny, 'is', 'are')} "
                f"too small to count and {_pl(n_tiny, 'is', 'are')} listed only."
            )
        return words + margin + contained + assumed, ""
    if n_counted == 0:
        reason_code = finding.get("not_covered_reason")
        if finding.get("box_covers_catchment") and not finding.get("entering_river_count") and not n_tiny:
            if interest:
                words = (
                    f"No mapped river enters {box_label} and flows to {drew} (HydroRIVERS v10, screening grade), and "
                    f"{box_label} holds all the ground that drains to {drew}."
                )
            else:
                words = f"No mapped river enters {box_label} (HydroRIVERS v10, screening grade)."
            return f"{words}{margin}{assumed}", ""
        enters = f"No mapped river that counts enters {box_label}" if n_tiny else f"No mapped river enters {box_label}"
        if interest:
            enters += f" and flows to {drew}"
        words = enters + " (HydroRIVERS v10, screening grade)"
        if finding.get("outline_beyond_box") and not n_tiny:
            # every MAPPED river that drains to the area is inside the box; only the coarse outline passes it: a caution
            edges = [e for e in finding.get("outline_beyond_edges") or [] if isinstance(e, str)]
            where = f" on the {_join_and(edges)} {'edge' if len(edges) == 1 else 'edges'}" if edges else ""
            holds = (
                f"{box_label[:1].upper() + box_label[1:]} holds every mapped river that drains to {drew}"
                if interest
                else f"{box_label[:1].upper() + box_label[1:]} holds every mapped river that drains to its streams"
            )
            words += (
                f". {holds}; the coarse catchment outline (HydroBASINS, screening grade) extends a little beyond {box_label if interest else 'the box'}"
                f"{where}, so small unmapped ground may drain in. "
                + (
                    f"This is normally fine to proceed with {box_label}."
                    if interest
                    else "This is normally fine to proceed."
                )
            )
            return words + margin + contained + assumed, ""
        if n_tiny:
            words += f"; {_plural_words(n_tiny, 'small stream enters', 'small streams enter')} and {_pl(n_tiny, 'is', 'are')} not counted"
        holds = (
            f"{box_label} is not shown to hold all the ground that drains to {drew}"
            if interest
            else "this box is not shown to hold all the ground that drains to the streams in it"
        )
        message = str(finding.get("message") or "")
        found = re.search(r"drains to (?:the streams in it|it|the area you drew): (.+?)\.(?: |$)", message)
        reason = _not_covered_reason(reason_code, interest, box_label, drew) or (found.group(1) if found else "")
        words += f", but {holds}{': ' + reason if reason else ''}."
        if (
            reason_code == "upstream_outside"
            and not finding.get("suggested_box")
            and "No larger box is offered" in message
        ):
            words += f" No larger box is offered: no mapped river is known to carry that ground into {box_label}."
        elif reason_code != "inland_sink":
            words += f" Water can still enter {box_label} from a smaller stream than the map shows."
        return words + margin + contained + assumed, ""

    total = _num(finding.get("inflow_area_km2"))
    edges = finding.get("entering_edges")
    sides = (
        [e for e in edges if isinstance(e, str)]
        if isinstance(edges, list)
        else sorted({r.get("side") for r in counted if r.get("side")})
    )
    where = f" on its {_join_and(sides)} {'edge' if len(sides) == 1 else 'edges'}" if sides else ""
    flows = f" and {_pl(n_counted, 'flows', 'flow')} to {drew}" if interest else ""
    words = f"{_plural_words(n_counted, 'mapped river enters', 'mapped rivers enter')} {box_label}{where}{flows}"
    if total is not None:
        words += f", draining about {_km2_text(total)} upstream in total"
    words += f" ({cite})."
    share = _num(finding.get("box_share_of_total_pct"))
    share_text = finding.get("box_share_words")
    if not isinstance(share_text, str) and share is not None:
        share_text = _share_words(share)
    own = _num(finding.get("interest_area_km2")) if interest else _num(finding.get("box_area_km2"))
    if share is not None and own is not None:
        words += (
            f" {'The area you drew' if interest else 'This box'} is {_km2_text(own)}: {share_text} of it and "
            f"{_pl(n_counted, 'what that river drains', 'what those rivers drain together')}."
        )
        words += _reentry_words(counted, box_label)
    names = [_data(r["name"]) for r in counted if r.get("name")]
    if names and len(names) == len(counted):
        shown = names if len(names) <= 3 else names[:3] + [f"{len(names) - 3} more"]
        if level == 2:
            pass  # said once, with the other data caveats
        else:
            words += f" Named on OpenStreetMap: {_join_and(shown)} (direction not yet verified)."
    named = inflows[
        :3
    ]  # TASK-4965 (P9): the three largest are named WITH their crossing at every level, the shortest included
    rest = len(inflows) - len(named)
    if level == 0:
        inflow_words = [_inflow_words(x, interest, box_label) for x in named]
    else:
        # the shortest level keeps the coordinates of all three; only the first keeps its river name (the others are "A river")
        inflow_words = [
            _inflow_short(x, box_label, coords=True, name=(level < 2 or i == 0), compact=level == 2)
            for i, x in enumerate(named)
        ]
        if (
            level == 2
        ):  # the shortest: after the first, "Another: about N km² ... at longitude .., latitude .." built from the fields
            inflow_words = [w if i == 0 else _inflow_tiny(x) for i, (w, x) in enumerate(zip(inflow_words, named))]
    inflow_words = [w for w in inflow_words if w]
    words += "".join(f" {w}" for w in inflow_words)
    if inflow_words and level == 2:
        if compact:
            lead, verb = (
                (f"These and {rest} more", "are")
                if rest
                else (("These", "are") if len(inflow_words) > 1 else ("It", "is"))
            )
            words += f" {lead} {verb} too large to extend to: put an inflow at each."
        else:
            words += (
                f" {('These and ' + str(rest) + ' ' + _pl(rest, 'other', 'others') + ' are') if rest and len(inflow_words) > 1 else ('It and ' + str(rest) + ' ' + _pl(rest, 'other is', 'others are') if rest else ('These are' if len(inflow_words) > 1 else 'It is'))} too large to "
                f"extend to: put an inflow at "
                f"{'each crossing' if rest or len(inflow_words) > 1 else 'its crossing'}."
            )
    elif inflow_words and (level or rest):
        words += (
            f" {'These are' if len(inflow_words) > 1 else 'This is'} too large to extend the terrain to: model part of the "
            f"catchment, with an inflow at {'each' if len(inflow_words) > 1 else 'its'} crossing"
        )
        words += (
            f", and at the {rest} other {_pl(rest, 'river', 'rivers')} too large to extend to (not named here, to keep this short)."
            if rest
            else "."
        )
    elif rest:
        words += (
            f" {rest} more {_pl(rest, 'river is', 'rivers are')} also too large to extend the terrain to (not named here, to "
            f"keep this short): model part of the catchment, with an inflow at each crossing."
        )
    n_roll = sum(1 for n in (n_tiny, n_down, n_margin, n_unresolved) if n)
    if level and (n_tiny + n_down + n_margin + n_unresolved) > 1 and n_roll > 1:
        # one sentence for everything that is listed and not counted
        bits = []
        if n_tiny:
            bits.append(f"{_plural_words(n_tiny, 'small stream', 'small streams')}")
        if n_down:
            bits.append(
                f"{_plural_words(n_down, 'crossing', 'crossings')} that bring back water already in {box_label}"
            )
        if n_margin:
            bits.append(
                f"{_plural_words(n_margin, 'river', 'rivers')} that {_pl(n_margin, 'does', 'do')} not flow to {drew}"
            )
        if n_unresolved:
            bits.append(
                f"{n_unresolved if level == 2 else _plural_words(n_unresolved, 'river', 'rivers')} "
                f"{'' if level == 2 else 'that '}could not be followed to {drew}"
                + ("" if level == 2 else f" (not known whether {_pl(n_unresolved, 'it flows', 'they flow')} to it)")
            )
        if compact:
            words += f" {n_tiny + n_down + n_margin + n_unresolved} other crossings were not counted."
        else:
            words += f" Entering {box_label} and not counted: {_join_and(bits)}."
    else:
        if n_tiny:
            words += (
                f" {_plural_words(n_tiny, 'stream entering', 'streams entering')} {box_label} {_pl(n_tiny, 'is', 'are')} "
                f"too small to count and {_pl(n_tiny, 'is', 'are')} listed only."
            )
        words += contained + margin
        if n_unresolved:
            words += (
                f" {_plural_words(n_unresolved, 'other mapped river enters', 'other mapped rivers enter')} {box_label} but could "
                f"not be followed to {drew}, so it is not known whether {_pl(n_unresolved, 'it flows', 'they flow')} to it: "
                f"{_pl(n_unresolved, 'it is', 'they are')} not counted."
            )
    if level == 2:
        # one sentence for the three data caveats; the coverage caveat is added once after it
        bits = []
        if n_unlocated:
            bits.append(
                f"{_plural_words(n_unlocated, 'counted river is', 'counted rivers are')} not placed on the HydroBASINS "
                "pieces (counted by their own area)"
            )
        if names and len(names) == len(counted):
            bits.append("the direction of the OpenStreetMap-named rivers is not yet verified")
        if n_assumed:
            bits.append(f"the flow direction of {_plural_words(n_assumed, 'crossing is', 'crossings is')} assumed")
        if n_partial:
            bits.append(f"the ground upstream of {_plural_words(n_partial, 'river', 'rivers')} may be incomplete")
        if bits:
            words += f" Also: {_join_and(bits)}."
    else:
        if n_unlocated:
            words += (
                f" {_plural_words(n_unlocated, 'of the counted rivers is', 'of the counted rivers are')} not placed on the "
                f"HydroBASINS pieces, so the ground that drains to {_pl(n_unlocated, 'it', 'them')} is counted by the river's "
                "own upstream area only."
            )
        words += assumed
        if n_partial:
            words += (
                f" The ground upstream of {_plural_words(n_partial, 'river', 'rivers')} entering {box_label} may be incomplete "
                "(near a coast or the edge of the published data)."
            )
    words += overcount
    return words, _offer_words(finding, fetched, level)


def _not_covered_reason(code, interest: bool, box_label: str, drew: str) -> str:
    """Why a box with no mapped river entering is not shown to hold all the ground that drains to it, from the payload's
    ``not_covered_reason`` (the server's own words); empty when the code is absent or unknown."""
    return {
        "coverage": f"{box_label} is not fully inside the published data",
        "direction": (
            f"the flow direction of a river at the edge of {box_label} that may flow to {drew} is only assumed"
            if interest
            else "the flow direction of a river at the box edge is only assumed"
        ),
        "upstream_outside": (
            f"the ground draining to {drew} reaches outside {box_label}"
            if interest
            else "the ground draining to the streams in it reaches outside it"
        ),
        "upstream_unknown": (
            f"the ground draining to {drew} is not known"
            if interest
            else "the ground draining to the streams in it is not known"
        ),
        "inland_sink": (
            f"a river ends inside {box_label} at an inland sink; water from it may spread across the lake bed to "
            + (drew if interest else "the ground you drew")
        ),
    }.get(code, "")


async def _fetch_finding(project_id: int, box: list[float], interest: list[float] | None) -> dict:
    """The catchment finding of ``box`` from its own endpoint (it can take seconds, so it is not part of the list). Never
    raises: a failure or a timeout is an `unavailable` finding, so the caller says "Catchment check unavailable" once."""
    params = {"bbox": _q(box)}
    if interest:
        params["interest"] = _q(interest)
    try:
        data = await client.get(
            f"/projects/{project_id}/terrain/catchment-finding/", params=params, timeout=FINDING_TIMEOUT_SECONDS
        )
    except HydrataAPIError as exc:
        reason = "timeout" if getattr(exc, "code", None) == "UPSTREAM_TIMEOUT" else "unavailable"
        return {
            "status": "unavailable",
            "reason": reason,
            "message": f"Catchment check unavailable: {_reason_words(reason)[:1].lower()}{_reason_words(reason)[1:]}",
        }
    except Exception:  # never let the check sink the list or the fetch
        return {
            "status": "unavailable",
            "reason": "unavailable",
            "message": f"Catchment check unavailable: {_reason_words('unavailable')[:1].lower()}{_reason_words('unavailable')[1:]}",
        }
    if not isinstance(data, dict) or "status" not in data:
        return {
            "status": "unavailable",
            "reason": "unavailable",
            "message": f"Catchment check unavailable: {_reason_words('unavailable')[:1].lower()}{_reason_words('unavailable')[1:]}",
        }
    return data


def _finding_next_step(finding, project_id: int) -> str:
    """What the agent does next after a catchment finding, in the operator's order (TASK-4908, Decision 834 deprecated): the
    person's own data first, then more terrain, then an external catchment past the limits. Never an acknowledgement: no tool
    records 'model part of the catchment'. Empty when the finding asks for nothing (no river enters, or it is unavailable)."""
    if not isinstance(finding, dict) or finding.get("status") != "ok":
        return ""
    if not (_num(finding.get("inflow_river_count"), 0) or finding.get("flagged_inflows")):
        return ""
    fixes = {f.get("fix"): f for f in (finding.get("fixes") or []) if isinstance(f, dict)}
    steps = ["Ask the person for their own terrain that covers the catchment first."]
    if finding.get("suggested_box") and (fixes.get("extend_terrain_to_catchment") or {}).get("available", True):
        steps.append(
            "If they have none, fetch the suggested box (pass it as `bbox` and the box you were first asked about as "
            "`interest`) only after they say yes."
        )
    if finding.get("flagged_inflows") or (fixes.get("propose_external_catchment") or {}).get("available"):
        steps.append(
            "A river too large to extend to needs an external catchment: once the terrain is ready, call "
            f"propose_external_catchment(project_id={project_id}, reach_id=<id from entering_rivers>, note=<why>); only a "
            "person accepts it and applies its flow."
        )
    steps.append(
        "Do not tell the person the model can leave the rest of the catchment out: no tool can record that, a person does, with a reason."
    )
    return " ".join(steps)


def _is_pending(finding) -> bool:
    return isinstance(finding, dict) and finding.get("status") == "pending"


@_tool("list_terrain_sources")
async def list_terrain_sources(
    project_id: Annotated[int, "The project ID (the key needs Contributor rights on it)"],
    bbox: Annotated[
        list[float],
        "The site as [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees, e.g. "
        "[149.105, -35.285, 149.135, -35.255] for Sullivans Creek, Canberra.",
    ],
    interest: Annotated[
        list[float] | None,
        "OPTIONAL. The box the user FIRST asked about, [min_lon, min_lat, max_lon, max_lat], inside `bbox`. Leave it out "
        "the first time. When you fetch a SUGGESTED (larger) box from a catchment finding, pass the suggested box as "
        "`bbox` and the box you were first asked about as `interest`: the check is then judged for that area, so rivers "
        "that enter the larger box but do not flow to it are not counted.",
    ] = None,
) -> str:
    """List the terrain Hydrata can fetch for a site, finest resolution first.

    Never fetch terrain from outside Hydrata (another DEM service or download)
    where a Hydrata source covers the site: call this first. Each source row has `key`,
    `name`, `resolution_m`, `coverage_pct` (share of your box it has data for),
    `cap` (`state` ok | too_large, the area and the maximum, and a plain `message`
    when too large), `vertical_datum`, `credit` and `licence`. Only sources with some
    coverage appear: Copernicus GLO-30 (30 m, worldwide) always, and finer regional
    LiDAR such as Geoscience Australia 5 m where it has data. Pick one whose `cap.state`
    is ok and pass its `key` to create_terrain_from_source. Tell the user which source
    you chose, its resolution, licence and datum (`say_to_user` says it for you).

    `catchment_finding` follows the mapped rivers that ENTER the box (HydroSHEDS v1, screening grade): `entering_rivers`
    (side, crossing, upstream area, role; OpenStreetMap names, direction unverified), `inflow_area_km2` (what they drain in
    total, a shared catchment counted once), `box_share_of_total_pct` (the box over the box plus that inflow),
    `flagged_inflows` (a river too big to extend to: model part of the catchment, with an inflow at its crossing),
    `suggested_box` with the terrain limits checked, and `fixes` in order (the user's own terrain; the suggested box; an
    external catchment). `box_covers_catchment` is true only when no mapped river enters and the box holds the ground upstream
    of every river in it. If its `status` is `unavailable` the check could not be read: the fetch can still go ahead.
    `say_to_user` leads with it: tell the user, and ask before fetching the suggested box.

    The finding is fetched in a second request, after the list (it can take several seconds); if that request fails
    or times out the list is still returned and `say_to_user` says once "Catchment check unavailable". When you fetch a
    suggested box, pass it as `bbox` and the box you were FIRST asked about as `interest` (here and in
    create_terrain_from_source): the finding is then judged for that area ("the area you drew") inside the terrain box,
    and a river that enters the larger box but does not flow to the area drawn is not counted.
    """
    box = _bbox_args(bbox)
    if box is None:
        raise HydrataAPIError(_BBOX_REFUSAL)
    area = _interest_args(interest, box)
    params = {"bbox": _q(box)}
    if area:
        params["interest"] = _q(area)
    data = await client.get(f"/projects/{project_id}/terrain/sources/", params=params)
    rows = (data.get("sources") if isinstance(data, dict) else None) or []
    result: dict = {
        "outcome": "listed" if rows else "no_coverage",
        "bbox": box,
        "count": len(rows),
        "sources": rows,
    }
    finding = data.get("catchment_finding") if isinstance(data, dict) else None
    if _is_pending(finding):
        finding = await _fetch_finding(project_id, box, area)
    if area:
        result["interest"] = area
    if finding is not None:
        result["catchment_finding"] = finding
    usable = [row for row in rows if (row.get("cap") or {}).get("state") == "ok"]
    if not rows:
        say = "No terrain source Hydrata offers covers that area. Check the box is in WGS84 degrees, or upload your own GeoTIFF."
    elif not usable:
        say = (
            "Hydrata has terrain for that area but the box is too large for every source: "
            + "; ".join(_source_line(row) for row in rows)
            + ". Draw a smaller box."
        )
    else:
        best = usable[0]
        say = (
            f"Hydrata can fetch terrain for that area. Finest available: {_source_line(best)}. "
            + (f"Others: {'; '.join(_source_line(r) for r in rows if r is not best)}. " if len(rows) > 1 else "")
            + "I would use the finest one unless you prefer another."
        )
        result["next_step"] = (
            "Tell the person which source you would use and why, then call create_terrain_from_source."
        )
    catchment = _catchment_words(finding)
    if catchment:
        say = f"{catchment} {say}"
    summary = {
        "bbox": box,
        "sources": [
            {key: row.get(key) for key in ("key", "name", "resolution_m", "coverage_pct", "vertical_datum", "licence")}
            | {"cap_state": (row.get("cap") or {}).get("state")}
            for row in rows
        ],
    }
    if isinstance(finding, dict):
        summary["catchment_finding"] = {
            k: finding.get(k)
            for k in ("status", "reason", "inflow_area_km2", "box_share_of_total_pct", "entering_river_count")
        }
    step = _finding_next_step(finding, project_id)
    if step:
        # the person's own terrain is offered first, then the source to fetch (TASK-4908 order)
        result["next_step"] = f"{step} {result['next_step']}" if result.get("next_step") else step
    await _hand_back(result, project_id, summary, say, panel="inputs")
    return json.dumps(result, indent=2)


@_tool("create_terrain_from_source")
async def create_terrain_from_source(
    project_id: Annotated[
        int,
        "The project ID (the key needs Contributor rights; a launch-level key since the import can start AWS Batch)",
    ],
    bbox: Annotated[list[float], "The site as [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees"],
    source: Annotated[str, "A source `key` from list_terrain_sources, e.g. `ga_lidar_5m` or `copernicus_glo30`"],
    levels_datum: Annotated[
        str,
        "REQUIRED. The datum the PERSON'S levels (study, survey, tailwater) are on: `AHD`, `NAVD88`, "
        "`Ordnance Datum Newlyn`, or an EPSG vertical code such as `EPSG:5711`. Ask the user; "
        "never guess. Recorded on the project, NOT as the terrain's own datum. Sources disagree or unknown: pass `unknown` or `unresolved: <note>`, never a pick.",
    ],
    title: Annotated[str, "Terrain title (default: the source name and box)"] = "",
    interest: Annotated[
        list[float] | None,
        "OPTIONAL. The box the user FIRST asked about, [min_lon, min_lat, max_lon, max_lat], inside `bbox`. Leave it out "
        "the first time. When you fetch a SUGGESTED (larger) box from a catchment finding, pass the suggested box as "
        "`bbox` and the box you were first asked about as `interest`: the check is then judged for that area, so rivers "
        "that enter the larger box but do not flow to it are not counted.",
    ] = None,
    timeout_seconds: Annotated[
        int,
        "How long this call keeps polling the import before it returns `timed_out` (default 110, "
        "ceiling 110). 0 = start it and return at once; then call get_terrain.",
    ] = POLL_DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: Annotated[float, "Seconds between polls (default 5)"] = 5.0,
) -> str:
    """Have Hydrata fetch a terrain from one of its own sources, then wait for the import (like get_terrain).

    Never fetch terrain from outside Hydrata where a Hydrata source covers the site;
    if none does, the person uploads their own DEM in the project map.

    Use a `key` from list_terrain_sources. Hydrata fetches, reprojects and publishes the
    DEM and seeds the project's default input rows; the DEM's datum is stamped by the source.
    The result is get_terrain's envelope (`outcome` ready | error | timed_out, `terrain`,
    `polls`) plus `terrain_source`: the source's `key`, `name`, `resolution_m`, `licence`,
    `credit` and `vertical_datum`. `timed_out` is normal for a large area: keep calling
    get_terrain(project_id, terrain_id). `catchment_finding` is the same finding as list_terrain_sources gives
    for the box (it never blocks the fetch; it is fetched from its own endpoint while the import runs). When the box is
    a SUGGESTED (larger) box from a finding, pass the box you were FIRST asked about as `interest`: the finding is
    judged for that area. A refusal (the box is over the source's size cap,
    the source has no data there, an unknown source) comes back as `outcome: refused`
    with the reason in `say_to_user` and nothing is created.
    """
    levels = (levels_datum or "").strip() if isinstance(levels_datum, str) else ""
    if not levels:
        raise ToolError(
            "levels_datum is required: the datum the user's levels are on (for example AHD, NAVD88, "
            "Ordnance Datum Newlyn or EPSG:5711). If the user has not said which datum their levels "
            "are in, ask them, do not guess."
        )
    box = _bbox_args(bbox)
    if box is None:
        raise HydrataAPIError(_BBOX_REFUSAL)
    area = _interest_args(interest, box)
    payload: dict = {"source": source, "bbox": box, "levels_datum": levels}
    if area:
        payload["interest"] = area
    if title:
        payload["title"] = title
    body, status_code = await client.post(
        f"/projects/{project_id}/terrain/create-from-bbox/", json=payload, raise_for_status=False
    )
    body = body if isinstance(body, dict) else {"response": body}
    if status_code >= 400:
        if status_code >= 500:
            raise HydrataAPIError(f"POST create-from-bbox failed: {status_code} {body}", status=status_code)
        reason = body.get("detail") or body.get("error_code") or f"HTTP {status_code}"
        result = {
            "outcome": "refused",
            "http_status": status_code,
            "error_code": body.get("error_code"),
            "detail": _data(str(reason)),
        }
        await _hand_back(
            result,
            project_id,
            {"source": source, "bbox": box, "reason": result["detail"]},
            f"I did not fetch terrain: {_data(str(reason))} Nothing was created.",
            panel="inputs",
        )
        return json.dumps(result, indent=2)
    terrain_id = body.get("id")
    finding = body.get("catchment_finding")
    # One poll helper: get_terrain IS it (module functions stay plain callables). The finding is fetched while it polls.
    if _is_pending(finding):
        finding_task = asyncio.ensure_future(_fetch_finding(project_id, box, area))
    else:
        finding_task = None
    try:
        polled = json.loads(await get_terrain(project_id, terrain_id, timeout_seconds, poll_interval_seconds))
    finally:
        if finding_task is not None:
            finding = await finding_task
    # The registry row for what was fetched: resolution, licence, credit, datum. Best effort.
    row: dict = {}
    try:
        listing = await client.get(f"/projects/{project_id}/terrain/sources/", params={"bbox": _q(box)})
        row = next((r for r in (listing.get("sources") or []) if r.get("key") == source), {})
    except Exception as exc:
        polled["terrain_source_error"] = f"could not read the source details: {exc}"
    record = polled.get("terrain") if isinstance(polled.get("terrain"), dict) else {}
    terrain_source = {
        "key": source,
        "name": row.get("name"),
        "resolution_m": row.get("resolution_m"),
        "licence": row.get("licence"),
        "credit": row.get("credit"),
        "vertical_datum": row.get("vertical_datum") or record.get("recorded_vertical_datum"),
    }
    polled["terrain_source"] = terrain_source
    polled["terrain_id"] = terrain_id
    summary = dict(polled.get("summary") or {})
    summary.update(terrain_source=terrain_source, terrain_id=terrain_id)
    outcome = polled.get("outcome")
    credit = (
        f"Source: {terrain_source['name'] or source}, {terrain_source['resolution_m']} m, heights on "
        f"{terrain_source['vertical_datum']}, licence {terrain_source['licence']}."
    )
    if outcome == "ready":
        say = f"The terrain is ready. {credit} {polled.get('say_to_user', '')}".strip()
    elif outcome == "error":
        say = f"The terrain fetch failed. {credit} Try another source or upload a GeoTIFF."
    else:
        say = f"The terrain fetch is under way ({polled.get('status')}). {credit} I am still waiting on it."
    if finding is not None:
        polled["catchment_finding"] = finding
        summary["catchment_finding"] = {
            k: finding.get(k)
            for k in ("status", "reason", "inflow_area_km2", "box_share_of_total_pct", "entering_river_count")
        }
        catchment = _catchment_words(finding, fetched=True)
        if catchment:
            say = f"{catchment} {say}"
    polled["summary"] = summary
    polled["say_to_user"] = say
    step = _finding_next_step(finding, project_id)
    if step:
        polled["next_step"] = f"{polled['next_step']} {step}" if polled.get("next_step") else step
    return json.dumps(_elide_presigned(polled), indent=2)


# ---------------------------------------------------------------------------
# TASK-4338 (epic 4329 W1): merge project terrains into one, over the EXISTING analysis-surfaces routes
# (the map's Terrain Workbench): POST analysis-surfaces/ (the recipe), POST <pk>/inputs/ (the priority stack),
# POST <pk>/derive/ (launch level: the merge can run on AWS Batch). No route reports a void, so the reply
# says every time that gaps in a higher terrain are filled from the ones below.
# ---------------------------------------------------------------------------
_M_PER_DEG = 111_320.0  # Hydrata's own size guard (services_terrain_merge._LAT_M_PER_DEG / _LON_M_PER_DEG_EQUATOR)
MERGE_GAP_FILLING = (
    "Where a higher-priority terrain has gaps (cells with no data), they are filled from the terrains below "
    "it, in priority order."
)


def _cells_phrase(pixels: int) -> str:
    """'about 41,820 grid cells' below a million (never 'about 0.0 million'), else 'about 2.5 million grid cells'."""
    return f"about {pixels:,} grid cells" if pixels < 1_000_000 else f"about {pixels / 1e6:,.1f} million grid cells"


def _merge_pixel_estimate(rows: list[dict], resolution_m: float, extent) -> int | None:
    """The output grid's cell count: the inputs' union box (clipped to `extent`) at `resolution_m`.

    The same union-box, metres-per-degree estimate as Hydrata's own size guard (and the map's), so it is an
    estimate: Hydrata's check works in the project's grid and can differ slightly. None when a footprint is missing.
    """
    boxes = [_bbox_args(row.get("bbox_wgs84")) for row in rows]
    if not boxes or any(box is None for box in boxes):
        return None
    if extent:
        boxes = [b for b in boxes if b[0] < extent[2] and extent[0] < b[2] and b[1] < extent[3] and extent[1] < b[3]]
        if not boxes:
            return None
    west, south = min(b[0] for b in boxes), min(b[1] for b in boxes)
    east, north = max(b[2] for b in boxes), max(b[3] for b in boxes)
    if extent:
        west, south, east, north = (
            max(west, extent[0]),
            max(south, extent[1]),
            min(east, extent[2]),
            min(north, extent[3]),
        )
    width_m = (east - west) * _M_PER_DEG * math.cos(math.radians((south + north) / 2))
    height_m = (north - south) * _M_PER_DEG
    return math.ceil(width_m / resolution_m) * math.ceil(height_m / resolution_m)


@_tool("merge_terrains")
async def merge_terrains(
    project_id: Annotated[
        int,
        "The project ID (the key needs Contributor rights; a launch-level key, since the merge can run on AWS Batch)",
    ],
    terrain_ids: Annotated[
        list[int],
        "Two or more of the project's terrain IDs, highest priority FIRST (the one whose heights win where they "
        "overlap, usually the finest survey), then the ones that fill in around and under it",
    ],
    target_resolution_m: Annotated[float, "Cell size of the merged terrain in metres, e.g. 2"],
    title: Annotated[str, "Name of the merged terrain (default: 'Merged terrain')"] = "",
    merge_extent_wgs84: Annotated[
        list[float] | None,
        "Optional area to keep, [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees; omit for the whole of the "
        "terrains' combined area",
    ] = None,
    acknowledge_coarser_above_finer: Annotated[
        bool,
        "True only after the user agreed to put a coarser terrain above a finer one (a design surface over a "
        "survey); Hydrata refuses that order otherwise",
    ] = False,
) -> str:
    """Merge two or more of the project's terrains into one new terrain, in the priority order given.

    Use it when no single terrain covers the site well, e.g. a fine LiDAR survey over the channel and a
    coarser terrain around it. The first terrain's heights are kept as they are; the ones below can be
    shifted slightly so they meet it without a step at the seams (the same as the map's merge). Gaps in a
    higher terrain are filled from the ones below. The reply gives the size estimate (grid cells) and
    `analysis_surface_id`; the merge takes minutes, so follow it with get_terrain_merge until `ready`, then
    use the merged terrain like any other. A refusal (too large for the resolution, a coarser terrain above a
    finer one) comes back as `outcome: refused` with Hydrata's reply unchanged in `hydrata_reply`; nothing is kept.
    """
    ids = terrain_ids if isinstance(terrain_ids, list) else []
    if len(ids) < 2 or any(isinstance(i, bool) or not isinstance(i, int) for i in ids) or len(set(ids)) != len(ids):
        raise ToolError(
            "terrain_ids must list at least two different terrain IDs, highest priority first. Nothing was sent."
        )
    if (
        isinstance(target_resolution_m, bool)
        or not isinstance(target_resolution_m, (int, float))
        or not math.isfinite(target_resolution_m)
        or target_resolution_m <= 0
    ):
        raise ToolError("target_resolution_m must be a cell size in metres greater than 0. Nothing was sent.")
    extent = None
    if merge_extent_wgs84 is not None:
        extent = _bbox_args(merge_extent_wgs84)
        if extent is None:
            raise ToolError(_BBOX_REFUSAL.replace("bbox", "merge_extent_wgs84", 1))
    listing = await client.get(f"/projects/{project_id}/terrain/")
    rows = listing if isinstance(listing, list) else (listing.get("results") or [] if isinstance(listing, dict) else [])
    by_id = {row.get("id"): row for row in rows if isinstance(row, dict)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ToolError(
            f"Terrain(s) {', '.join(str(i) for i in missing)} are not in project {project_id}: use the IDs "
            "get_terrain reports. Nothing was sent."
        )
    stack = [by_id[i] for i in ids]
    # Hydrata's derive only checks that each terrain exists; one still importing (or failed) breaks the merge
    # where get_terrain_merge cannot see it, so it is refused here.
    unready = [row.get("id") for row in stack if _status_of(row) != "ready"]
    if unready:
        raise ToolError(
            f"Terrain(s) {', '.join(str(i) for i in unready)} are not ready: wait for get_terrain to report "
            "ready before merging. Nothing was sent."
        )
    pixels = _merge_pixel_estimate(stack, float(target_resolution_m), extent)
    names = ", ".join(f"{_data(str(row.get('title') or row.get('id')))} ({row.get('id')})" for row in stack)
    summary: dict = {
        "terrain_ids": ids,
        "target_resolution_m": target_resolution_m,
        "merge_extent_wgs84": extent,
        "estimated_pixels": pixels,
    }
    size = (
        f"{_cells_phrase(pixels)} at {target_resolution_m:g} m (an estimate)"
        if pixels is not None
        else f"a size Hydrata will check at {target_resolution_m:g} m (I could not estimate it)"
    )
    recipe: dict = {"title": title or "Merged terrain", "target_resolution_m": target_resolution_m}
    params: dict = {"target_resolution_m": target_resolution_m}
    if extent is not None:
        recipe["merge_extent_wgs84"] = params["merge_extent_wgs84"] = extent
    if acknowledge_coarser_above_finer:
        params["acknowledge_coarser_above_finer"] = True

    async def refused(step: str, body, status_code: int, surface_id=None) -> str:
        if status_code >= 500:
            raise HydrataAPIError(f"POST {step} failed: {status_code} {body}", status=status_code)
        if surface_id is not None:
            try:  # the recipe made for this call is not left behind in the person's workbench
                await client.delete(f"/projects/{project_id}/analysis-surfaces/{surface_id}/")
            except HydrataAPIError:
                pass
        reply = body if isinstance(body, dict) else {"response": body}
        reason = reply.get("error") or reply.get("detail") or reply.get("error_code") or f"HTTP {status_code}"
        result = {
            "outcome": "refused",
            "http_status": status_code,
            "hydrata_reply": reply,
            "gap_filling": MERGE_GAP_FILLING,
        }
        await _hand_back(
            result,
            project_id,
            {**summary, "reason": _data(str(reason))},
            f"Hydrata did not start the merge of {names}: {_data(str(reason))} Nothing was kept. "
            f"(When it runs: {MERGE_GAP_FILLING})",
            panel="inputs",
        )
        return json.dumps(result, indent=2)

    base = f"/projects/{project_id}/analysis-surfaces/"
    body, status_code = await client.post(base, json=recipe, raise_for_status=False)
    if status_code >= 400:
        return await refused("analysis-surfaces", body, status_code)
    surface_id = body.get("id") if isinstance(body, dict) else None
    inputs = [{"terrain_id": tid, "priority": pos, "unmodified": pos == 0} for pos, tid in enumerate(ids)]
    body, status_code = await client.post(
        f"{base}{surface_id}/inputs/", json={"inputs": inputs}, raise_for_status=False
    )
    if status_code >= 400:
        return await refused("inputs", body, status_code, surface_id)
    body, status_code = await client.post(f"{base}{surface_id}/derive/", json=params, raise_for_status=False)
    if status_code >= 400:
        return await refused("derive", body, status_code, surface_id)
    result = {
        "outcome": "started",
        "http_status": status_code,
        "analysis_surface_id": surface_id,
        "estimated_pixels": pixels,
        "gap_filling": MERGE_GAP_FILLING,
        "next_step": f"Call get_terrain_merge(project_id={project_id}, analysis_surface_id={surface_id}) until it is ready.",
    }
    summary["analysis_surface_id"] = surface_id
    await _hand_back(
        result,
        project_id,
        summary,
        f"Hydrata is merging {names} (top first) into one terrain: {size}. {MERGE_GAP_FILLING} "
        "The merge takes minutes; I will tell you when it is ready to check on the map.",
        panel="inputs",
    )
    return json.dumps(result, indent=2)


@_tool("get_terrain_merge")
async def get_terrain_merge(
    project_id: Annotated[int, "The project ID"],
    analysis_surface_id: Annotated[int, "`analysis_surface_id` from merge_terrains"],
    timeout_seconds: Annotated[
        int,
        "How long this call keeps polling before it returns `timed_out` (default 110, ceiling 110). "
        "0 = one status read, no waiting.",
    ] = POLL_DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: Annotated[float, "Seconds between polls (default 5)"] = 5.0,
) -> str:
    """Wait for a terrain merge started by merge_terrains until the merged terrain is `ready` (or `error`).

    Returns `outcome` (ready | error | timed_out), `phase` (merging: the terrains are being merged;
    importing: the merged terrain is being published; then ready or error), `terrain_id` of the merged
    terrain once it exists, and its record. `timed_out` is normal: call again with the same arguments.
    If the merge itself failed, `outcome` is `error` at once with Hydrata's reason in `error`; tell the user.
    Once `ready`, use `terrain_id` like any other terrain (get_terrain, sample_terrain, a scenario's terrain).
    Read-only.
    """
    surface_path = f"/projects/{project_id}/analysis-surfaces/{analysis_surface_id}/"

    async def fetch():
        surface = await client.get(surface_path)
        output = surface.get("output_terrain") if isinstance(surface, dict) else None
        terrain = await client.get(f"/projects/{project_id}/terrain/{output}/") if output else None
        return surface, terrain

    def merge_failure(value):
        """TASK-4375: Hydrata's plain reason when the surface's newest derive failed, else None."""
        last = value[0].get("last_derive") if isinstance(value[0], dict) else None
        if not isinstance(last, dict) or last.get("status") not in ("failed", "cancelled"):
            return None
        return last.get("error") or f"The merge was {last['status']} before it finished."

    def is_terminal(value):
        return merge_failure(value) is not None or _status_of(value[1]) in TERRAIN_TERMINAL_STATUSES

    (surface, terrain), polls, elapsed, timed_out = await _poll_until(
        fetch, is_terminal, timeout_seconds, poll_interval_seconds
    )
    failure = merge_failure((surface, terrain))
    if failure is not None:
        # The merge itself failed: a merged terrain from an earlier derive of this recipe is not this result.
        terrain = None
    status = _status_of(terrain)
    phase = status if status in TERRAIN_TERMINAL_STATUSES else ("importing" if terrain else "merging")
    outcome = "error" if failure is not None else ("timed_out" if timed_out else status)
    record = terrain if isinstance(terrain, dict) else {}
    terrain_id = record.get("id")
    result: dict = {
        "outcome": outcome,
        "phase": phase,
        "polls": polls,
        "elapsed_seconds": elapsed,
        "analysis_surface_id": analysis_surface_id,
        "terrain_id": terrain_id,
        "terrain": _without_marked_ground(terrain),
    }
    if failure is not None:
        result["error"] = _data(str(failure))
    summary = {
        "analysis_surface_id": analysis_surface_id,
        "terrain_id": terrain_id,
        "phase": phase,
        "dem_elev_min": record.get("dem_elev_min"),
        "dem_elev_max": record.get("dem_elev_max"),
    }
    if outcome == "ready":
        say = (
            f"The merged terrain is ready (terrain {terrain_id}): elevation {record.get('dem_elev_min')} to "
            f"{record.get('dem_elev_max')} m. {MERGE_GAP_FILLING} Open the link and check the seams."
        )
    elif failure is not None:
        say = f"The terrain merge failed, so no merged terrain was made. Hydrata says: {result['error']}"
        result["next_step"] = (
            "Tell the person the merge failed and why; run it again with merge_terrains only if they ask."
        )
    elif outcome == "error":
        say = f"The merged terrain (terrain {terrain_id}) failed to import; the merge needs running again."
    else:
        result["next_step"] = (
            f"Call get_terrain_merge(project_id={project_id}, analysis_surface_id={analysis_surface_id}) again."
        )
        say = (
            "The terrains are still being merged; I am still waiting on it."
            if phase == "merging"
            else f"The merged terrain (terrain {terrain_id}) is being published; I am still waiting on it."
        )
    await _hand_back(
        result,
        project_id,
        summary,
        say,
        panel="inputs",
        layer=_alternate(record.get("gn_layer_name")) if outcome == "ready" else None,
    )
    return json.dumps(_elide_presigned(result), indent=2)


# ---------------------------------------------------------------------------
# TASK-4108 (W7e, epic 4117) - read the ground before placing anything on it.
#
# Two read-only wrappers over the SAME raster reads the Profile panel makes:
# GET terrain/<id>/profile/ (the panel's own route) and GET terrain/<id>/sample/. Hydrata answers `null`
# for nodata and for a point outside the raster; the tools keep that null (never 0).
# ---------------------------------------------------------------------------
SAMPLE_MAX_POINTS = 500
# W7e review F1: the sample route is a GET and nginx holds an 8 KB request line, which carries about 180
# full-precision points; the points go to Hydrata in chunks of this size, in order, so the 500 promise holds.
SAMPLE_CHUNK_POINTS = 100
# W7e review F8: a profile answer is one row per step; more than this in one reply floods the agent's context.
PROFILE_MAX_ROWS = 500
PROFILE_MAX_VERTICES = 150  # the line rides in a GET URL under nginx's 8 KB request line (MCP-6)
_EARTH_RADIUS_M = 6_371_000.0


def _line_length_m(pairs: list[list[float]]) -> float:
    """Great-circle length of a WGS84 polyline in metres (close enough to size the sample count)."""
    total = 0.0
    for (lon1, lat1), (lon2, lat2) in zip(pairs, pairs[1:]):
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
        a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
        total += 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))
    return total


def _lon_lat_pairs(value, label: str, minimum: int) -> list[list[float]]:
    """`value` as a list of [lon, lat] pairs (WGS84), or a ToolError before any request."""
    if not isinstance(value, list) or len(value) < minimum:
        raise ToolError(f"{label} must be a list of at least {minimum} [lon, lat] pairs. Nothing was sent.")
    pairs = []
    for position, pair in enumerate(value, start=1):
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) for n in pair)
        ):
            raise ToolError(f"{label}[{position}] must be [lon, lat] numbers. Nothing was sent.")
        lon, lat = float(pair[0]), float(pair[1])
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ToolError(
                f"{label}[{position}] is not WGS84: give [longitude, latitude] in degrees "
                "(longitude first). Nothing was sent."
            )
        pairs.append([lon, lat])
    return pairs


def _round_level(value):
    return round(value, 3) if isinstance(value, (int, float)) else None


@_tool("sample_terrain")
async def sample_terrain(
    project_id: Annotated[int, "The project ID"],
    terrain_id: Annotated[int, "The terrain ID (get_terrain, or the `terrain` on get_scenario)"],
    points: Annotated[
        list[list[float]],
        "Up to 500 [longitude, latitude] pairs in WGS84 degrees (longitude FIRST), e.g. [[149.1, -35.28]]",
    ],
) -> str:
    """Read the ground level of a terrain at points, to place a culvert, inflow or boundary on the ground.

    Returns `samples`: for each point you gave, in order, `lon`, `lat` and `level`
    (the terrain's own height in metres, on the terrain's vertical datum: see
    get_terrain `vertical_datum`). `level` is null where the terrain has no
    data or the point lies outside it: say so, never treat it as zero. These
    are the same values the browser's Profile panel reads. Read-only; changes nothing.
    """
    pairs = _lon_lat_pairs(points, "points", 1)
    if len(pairs) > SAMPLE_MAX_POINTS:
        raise ToolError(f"points holds at most {SAMPLE_MAX_POINTS} points (got {len(pairs)}). Nothing was sent.")
    rows = []
    for start in range(0, len(pairs), SAMPLE_CHUNK_POINTS):
        chunk = pairs[start : start + SAMPLE_CHUNK_POINTS]
        wkt = "MULTIPOINT(" + ", ".join(f"({lon!r} {lat!r})" for lon, lat in chunk) + ")"
        body = await client.get(f"/projects/{project_id}/terrain/{terrain_id}/sample/", params={"points": wkt})
        answered = body.get("samples", []) if isinstance(body, dict) else []
        if not isinstance(answered, list) or len(answered) != len(chunk):
            # Full review 03-11-26 (MCP-10): the 1:1 "for each point, in order" promise is checked, not assumed.
            raise HydrataAPIError(
                f"The terrain sampler answered {len(answered) if isinstance(answered, list) else 'no'} samples for "
                f"{len(chunk)} points; the result would not line up with your points, so nothing is returned."
            )
        rows.extend(answered)
    samples = [
        {"lon": row.get("lon"), "lat": row.get("lat"), "level": _round_level(row.get("terrain"))}
        for row in rows
        if isinstance(row, dict)
    ]
    levels = [row["level"] for row in samples if row["level"] is not None]
    missing = len(samples) - len(levels)
    summary = {
        "terrain_id": terrain_id,
        "points": len(samples),
        "with_level": len(levels),
        "without_level": missing,
        "level_min": min(levels) if levels else None,
        "level_max": max(levels) if levels else None,
    }
    say = f"Read the terrain at {len(samples)} point(s)."
    if levels:
        say += f" Ground levels run from {min(levels)} to {max(levels)} m."
    if missing:
        say += f" {missing} point(s) have no ground level (outside the terrain or no data): do not use them."
    return json.dumps({"samples": samples, "summary": summary, "say_to_user": say}, indent=2)


@_tool("terrain_profile")
async def terrain_profile(
    project_id: Annotated[int, "The project ID"],
    terrain_id: Annotated[int, "The terrain ID (get_terrain, or the `terrain` on get_scenario)"],
    line: Annotated[
        list[list[float]],
        "The line to read along: 2 to 150 [longitude, latitude] pairs in WGS84 degrees (longitude FIRST); "
        "simplify a longer line, it rides in the request URL",
    ],
    step_m: Annotated[
        float,
        "Metres between samples (default 5). One call returns at most 500 samples: use a larger step for a long line.",
    ] = 5.0,
) -> str:
    """Read the ground along a line (a cross-section) to find where a channel runs and snap a structure to it.

    Returns `profile`: samples ordered along the line, each with `distance_m`
    from the start, `lon`, `lat` and `level` (the terrain's height in metres,
    on its vertical datum: see get_terrain). `lowest` is the sample with the
    minimum level: across a channel it is the invert candidate, and its
    lon/lat is where the channel is. `level` is null where there is no data
    or the line leaves the terrain: those samples are never `lowest`. The same
    values the browser's Profile panel draws for the same line. Read-only.
    """
    pairs = _lon_lat_pairs(line, "line", 2)
    if len(pairs) > PROFILE_MAX_VERTICES:
        # Full review 03-11-26 (MCP-6): the line travels in the GET URL (nginx holds 8 KB, about 180 vertices).
        raise ToolError(
            f"line holds {len(pairs)} vertices; at most {PROFILE_MAX_VERTICES} per call. Simplify the line (keep "
            "its bends, drop the in-between vertices) or split it. Nothing was sent."
        )
    if isinstance(step_m, bool) or not isinstance(step_m, (int, float)) or not math.isfinite(step_m) or step_m <= 0:
        raise ToolError("step_m must be a number of metres greater than 0. Nothing was sent.")
    length_m = _line_length_m(pairs)
    expected = int(round(length_m / step_m)) + 1  # the backend rounds (MCP-9)
    if expected > PROFILE_MAX_ROWS:
        least = math.ceil(length_m / (PROFILE_MAX_ROWS - 1))
        raise ToolError(
            f"That line is about {round(length_m)} m long: at step_m {step_m} it would return {expected} samples, "
            f"more than the {PROFILE_MAX_ROWS} one call returns. Use step_m of at least {least} m, or a shorter "
            "line. Nothing was sent."
        )
    wkt = "LINESTRING(" + ", ".join(f"{lon!r} {lat!r}" for lon, lat in pairs) + ")"
    body = await client.get(
        f"/projects/{project_id}/terrain/{terrain_id}/profile/", params={"line": wkt, "spacing_m": step_m}
    )
    rows = body.get("samples", []) if isinstance(body, dict) else []
    profile = [
        {
            "distance_m": round(row["distance_m"], 2) if isinstance(row.get("distance_m"), (int, float)) else None,
            "lon": row.get("lon"),
            "lat": row.get("lat"),
            "level": _round_level(row.get("dem")),
        }
        for row in rows
        if isinstance(row, dict)
    ]
    with_level = [row for row in profile if row["level"] is not None]
    lowest = min(with_level, key=lambda row: row["level"]) if with_level else None
    highest = max(row["level"] for row in with_level) if with_level else None
    length = profile[-1]["distance_m"] if profile else None
    # The spacing Hydrata used (it fits whole steps to the line), not only the one asked for.
    used = profile[1]["distance_m"] - profile[0]["distance_m"] if len(profile) > 1 else None
    summary = {
        "terrain_id": terrain_id,
        "samples": len(profile),
        "length_m": length,
        "step_m": round(used, 2) if isinstance(used, (int, float)) else step_m,
        "step_m_requested": step_m,
        "without_level": len(profile) - len(with_level),
        "level_min": lowest["level"] if lowest else None,
        "level_max": highest,
    }
    if lowest:
        say = (
            f"Read {len(profile)} ground levels along {length} m. The lowest is {lowest['level']} m at "
            f"{lowest['distance_m']} m along the line (lon {lowest['lon']}, lat {lowest['lat']}): that is the "
            "channel invert candidate if the line crosses a channel. Check it with the person."
        )
    else:
        say = "The line has no ground level anywhere: it lies outside the terrain or on no-data cells."
    if profile and len(with_level) < len(profile):
        say += f" {len(profile) - len(with_level)} sample(s) have no ground level."
    return json.dumps({"profile": profile, "lowest": lowest, "summary": summary, "say_to_user": say}, indent=2)


# ---------------------------------------------------------------------------
# TASK-4898 (W3.2, epic 4882) - extend the terrain to the catchment.
#
# Three wrappers over /projects/<id>/terrain/extend-to-catchment/ (TASK-4897):
#   extend_terrain_to_catchment  estimate first (GET estimate/, fetches nothing); the job starts only with start=true
#   get_terrain_extension        waits for the job (bounded, resumable), then says the datum outcome and what was carried
#   cancel_terrain_extension     stops a job an agent started
# Every number in the words comes from the API's reply; the sentences the API wrote are relayed, never re-derived.
# Refusals and the agent ceiling are worded as what to do next: ask the person to start it in the map, or offer an external
# catchment. The words with the offer are at most _LIMIT characters, as the catchment words are.
# ---------------------------------------------------------------------------
EXTEND_PATH = "/projects/{project_id}/terrain/extend-to-catchment/"
EXTEND_LIVE_STATES = frozenset({"fetching", "merging", "handing_over", "running"})
EXTEND_TERMINAL_STATES = frozenset({"done", "failed", "cancelled"})
# Agent-facing: these go in next_step only, never in say_to_user (TASK-4908, operator Q4).
EXTERNAL_OFFER_WORDS = (
    "Instead, offer the person an external catchment: the HydroSHEDS catchment upstream of the terrain, with a hydrograph "
    "applied where its water enters (their own series, or a constant flow)."
)
ASK_PERSON_WORDS = (
    "Ask the person to start it in the map: open the project, choose the terrain, then Extend terrain to the catchment."
)
PARTIAL_WARNING = (
    "Until the terrain reaches the whole catchment, do not use the partial catchment as the model boundary without telling "
    "the person which ground is left out."
)
# Person-facing: second person, plain English, no tool or field names.
PERSON_START_WORDS = (
    "You can start it in the map: open the project, choose the terrain, then Extend terrain to the catchment."
)
PERSON_EXTERNAL_WORDS = (
    "Or I can offer an external catchment instead: the HydroSHEDS catchment upstream of your terrain, with a hydrograph "
    "applied where its water enters (your own series, or a constant flow)."
)
PERSON_PARTIAL_WORDS = "Until your terrain reaches the whole catchment, the catchment found is only part of it, and some ground is left out."


def _sentence(value) -> str:
    """A sentence from the API as one string ending in a full stop; '' when it is not text."""
    text = value.strip() if isinstance(value, str) else ""
    return text if not text or text[-1] in ".!?" else text + "."


def _fit(builder) -> str:
    """The words from ``builder(level)`` for the first level (0 full, 1 shorter, 2 shortest) within :data:`_LIMIT`."""
    text = ""
    for level in (0, 1, 2):
        text = builder(level)
        if len(text) <= _LIMIT:
            break
    return text


def _carry_words(carry, level: int) -> str:
    """What would be carried over, and what would not, from the estimate's ``carry`` (the API's own counts and sentences)."""
    if not isinstance(carry, dict):
        return ""
    fixes = carry.get("drainage_corrections") or {}
    kept = len(fixes.get("carried") or [])
    left = fixes.get("not_carried") or []
    out = [f"Carried over: {_plural_words(kept, 'drainage correction', 'drainage corrections')}."]
    if left:
        why = _sentence(left[0].get("reason")) if level == 0 and isinstance(left[0], dict) else ""
        out.append(
            f"Not carried: {_plural_words(len(left), 'correction', 'corrections')}{' (' + why.rstrip('.') + ')' if why else ''}."
        )
    if level < 2:
        levels = _sentence((carry.get("levels_datum") or {}).get("sentence"))
        if levels:
            out.append(levels)
    if level == 0:
        dismissed = _sentence((carry.get("dismissals") or {}).get("sentence"))
        if dismissed:
            out.append(dismissed)
    return " ".join(out)


def _estimate_extend_words(plan: dict) -> str:
    """The estimate as words to say before anything starts: size, source, time range, datum rule, what is carried, the ceiling."""
    ceiling = plan.get("agent_ceiling") or {}
    blocked = bool(ceiling) and ceiling.get("allowed_for_you") is False

    def build(level: int) -> str:
        parts = [_sentence(plan.get("sentence"))]
        rule = _sentence(plan.get("datum_rule"))
        if rule:
            parts.append(
                rule
                if level == 0
                else "Your terrain keeps its own datum and heights; the added ground is shifted to it by the difference "
                "measured where the two meet, and you are told if that cannot be measured."
            )
        parts.append(_carry_words(plan.get("carry"), level))
        if blocked:
            area, limit = _num(plan.get("area_km2")), _num(ceiling.get("max_km2"))
            size = (
                f"At {area:,.0f} km², this is more than the {limit:,.0f} km² I am allowed to start myself."
                if area is not None and limit is not None
                else "This is bigger than I am allowed to start myself."
            )
            parts.append(f"{size} Nothing was fetched. {PERSON_START_WORDS} {PERSON_EXTERNAL_WORDS}")
        else:
            parts.append("Nothing was fetched yet. Shall I go ahead?")
        return " ".join(p for p in parts if p)

    return _fit(build)


def _clamp(text: str) -> str:
    """``text`` shortened at a word to at most :data:`_LIMIT` characters (a last resort: the caveats are dropped first by ``_fit``)."""
    if len(text) <= _LIMIT:
        return text
    return text[: _LIMIT - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


# What to do next, per refusal code the server can send (extend_terrain.Refused in gn_anuga). A code not listed here gets the
# generic step, which names nothing the refusal did not.
# (the footprint code is spelt in two parts: tests/test_delineation_strings.py bans the word it contains from the source)
_FOOTPRINT_CODE = "TERRAIN_FOOTPRIN" + "T_UNKNOWN"
_OFFER_STEP = "Do not start it. Tell the person; offer their own terrain that covers the whole catchment, or an external catchment."
_REFUSAL_STEPS = {
    "NOTHING_TO_EXTEND": (
        "Do not start it. The terrain already covers the whole catchment the check found, so there is nothing to extend: "
        "carry on with the terrain and the line you have."
    ),
    "OWN_TERRAIN_COARSER": (
        "Do not start it. The person's terrain is coarser than the ground it would be merged with, so tell them to merge "
        "terrains themselves (merge_terrains, highest priority first) or to use a terrain that covers the whole catchment."
    ),
    _FOOTPRINT_CODE: (
        "Do not start it. Tell the person Hydrata cannot tell where this terrain is: ask them to add the terrain again, or "
        "to add one that covers the whole catchment."
    ),
    "TERRAIN_RESOLUTION_UNKNOWN": (
        "Do not start it. Tell the person Hydrata cannot tell how fine this terrain is: ask them to add the terrain again, "
        "or to use one that covers the whole catchment."
    ),
    "NO_LARGER_CATCHMENT": _OFFER_STEP,
    "EXTEND_TOO_LARGE": _OFFER_STEP,
    "SOURCE_NOT_COVERED": _OFFER_STEP,
}
_NO_PARTIAL_CODES = frozenset(
    {"NOTHING_TO_EXTEND", "OWN_TERRAIN_COARSER", _FOOTPRINT_CODE, "TERRAIN_RESOLUTION_UNKNOWN"}
)
_GENERIC_REFUSAL_STEP = "Do not start it. Tell the person what Hydrata said; it changed nothing."


def _refusal_next_step(refusal) -> str:
    refusal = refusal if isinstance(refusal, dict) else {}
    return _REFUSAL_STEPS.get(
        refusal.get("code"), _OFFER_STEP if isinstance(refusal.get("offer"), dict) else _GENERIC_REFUSAL_STEP
    )


def _refusal_words(refusal: dict, fallback: str = "") -> str:
    """A refusal as what to do next, for its own code. A refusal that carries the external-catchment offer says it once, after
    the reason; one that does not (the terrain already covers the catchment, the person's terrain is coarser) makes none up."""
    refusal = refusal if isinstance(refusal, dict) else {}
    code = refusal.get("code")
    reason = _sentence(refusal.get("sentence")) or _sentence(fallback) or "That extension could not be started."
    offer = refusal.get("offer")
    said = _sentence(offer.get("sentence")) if isinstance(offer, dict) else ""
    if said and said not in reason:
        reason = f"{reason} {said}"
    tails = {
        "NOTHING_TO_EXTEND": "Your terrain is already big enough for the catchment, so you can carry on with it.",
        "OWN_TERRAIN_COARSER": "You can merge the terrains yourself, or use a terrain that covers the whole catchment.",
        _FOOTPRINT_CODE: "You can add the terrain again, or add one that covers the whole catchment.",
        "TERRAIN_RESOLUTION_UNKNOWN": "You can add the terrain again, or use one that covers the whole catchment.",
    }
    if code in tails:
        tail = tails[code]
    elif isinstance(offer, dict) or code in _REFUSAL_STEPS:
        tail = (
            "Do you have your own terrain that covers the whole catchment? If not, I can offer an external catchment "
            "instead."
        )
    else:
        tail = ""
    partial = PERSON_PARTIAL_WORDS if (isinstance(offer, dict) or code in _REFUSAL_STEPS) and code not in tails else ""

    def build(level: int) -> str:
        head = reason if level < 2 else _clamp(reason)[: max(200, _LIMIT - 400)]
        parts = [head, "Nothing was fetched and nothing changed.", tail, partial if level == 0 else ""]
        return " ".join(p for p in parts if p)

    return _clamp(_fit(build))


def _refusal_step(refusal) -> str:
    """The agent's direction for a refusal: its own step, plus the partial-catchment warning where an offer is made."""
    refusal = refusal if isinstance(refusal, dict) else {}
    code = refusal.get("code")
    step = _refusal_next_step(refusal)
    if (isinstance(refusal.get("offer"), dict) or code in _REFUSAL_STEPS) and code not in _NO_PARTIAL_CODES:
        step = f"{step} {PARTIAL_WARNING}"
    return step


def _extend_summary(doc: dict) -> dict:
    return {
        k: doc.get(k)
        for k in ("id", "state", "mode", "terrain_id", "new_terrain_id", "result_terrain_id", "delineation_id")
    }


def _start_as_given(value, handler):
    """Keep ``start`` exactly as sent (the schema stays boolean): the tool starts only on the JSON boolean true."""
    return value


NOT_FOUND_WORDS = "That terrain extension was not found in this project."


def _extension_id(doc) -> int | None:
    value = doc.get("id") if isinstance(doc, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _extend_panel(delineation_id) -> dict:
    return {"panel": "catchments", "line": delineation_id} if delineation_id else {"panel": "inputs"}


@_tool("extend_terrain_to_catchment")
async def extend_terrain_to_catchment(
    project_id: Annotated[int, "The project ID (Contributor rights; a launch-level key to start)"],
    delineation_id: Annotated[
        int | None,
        "The line to run again on the larger terrain (default: the project's only line; several lines need a choice)",
    ] = None,
    terrain_id: Annotated[
        int | None, "The terrain to extend (default: the line's terrain, else the newest ready one)"
    ] = None,
    box: Annotated[
        list[float] | None,
        "Optional larger area, [min_lon, min_lat, max_lon, max_lat] in WGS84 degrees; omit to use the box the line's "
        "partial-catchment warning (or the catchment check) suggests. It always includes the terrain's own area.",
    ] = None,
    start: Annotated[
        bool,
        Field(
            description="False (default): only the estimate, nothing is fetched. True: start it. Set True only after you "
            "told the person the estimate and they said yes."
        ),
        WrapValidator(_start_as_given),
    ] = False,
) -> str:
    """Extend a terrain that covers only part of its catchment, then run the same line again on the larger ground.

    Use it when a line's result carries a partial-catchment warning (or the catchment check says the terrain stops short):
    extend the terrain BEFORE you use a partial catchment as the model boundary, or tell the person what ground is left out.
    The first call (start false) fetches nothing: it returns the estimate (area, source or merge, time as a range, the datum
    rule, what is carried over and the agent ceiling). Tell the person, and call again with start=true only after they say yes.
    It never waits on the job: it returns at once with the job; follow it with get_terrain_extension. A larger area than an
    agent may start (the ceiling), or one over the source's limits, is refused in words with what to do next: ask the person
    to start it in the map, or offer an external catchment. The old terrain is kept; scenarios already built on it are not changed.
    """
    if start is not True and start is not False:
        # pydantic would read "yes", "true", 1 and "on" as true: a job that fetches for hours starts on the JSON boolean only
        return json.dumps(
            {
                "outcome": "not_started",
                "say_to_user": "I haven't started anything: I need a clear yes from you before I extend your terrain.",
                "next_step": "start must be the JSON boolean true (not text or a number) to start it, and false to read the "
                "estimate. Tell the person the estimate first; call again with start=true only after they say yes.",
            },
            indent=2,
        )
    if box is not None and _bbox_args(box) is None:
        raise ToolError(_BBOX_REFUSAL.replace("bbox", "box", 1))
    base = EXTEND_PATH.format(project_id=project_id)
    ids = {"delineation_id": delineation_id, "terrain_id": terrain_id}
    ids = {k: v for k, v in ids.items() if v is not None}

    if not start:
        params = {**ids, **({"box": _q(box)} if box is not None else {})}
        # a 4xx (a malformed id or box, several lines and none named) raises with the API's own sentence, as every read does
        body = await client.get(f"{base}estimate/", params=params or None)
        reply, status = (body if isinstance(body, dict) else {"response": body}), 200
        if not reply.get("allowed"):
            result = {"outcome": "refused", "http_status": status, "estimate": reply, "refusal": reply.get("refusal")}
            say = _refusal_words(reply.get("refusal") or {})
            result["next_step"] = _refusal_step(reply.get("refusal"))
            await _hand_back(
                result,
                project_id,
                {"refusal": (reply.get("refusal") or {}).get("code")},
                say,
                **_extend_panel(delineation_id),
            )
            return json.dumps(result, indent=2)
        ceiling = reply.get("agent_ceiling") or {}
        result = {
            "outcome": "estimate",
            "estimate": reply,
            "agent_may_start": ceiling.get("allowed_for_you") is not False,
        }
        result["next_step"] = (
            "Tell the person the estimate and ask whether to go ahead; call again with start=true only after they say yes."
            if result["agent_may_start"]
            else f"An agent may not start this. {ASK_PERSON_WORDS} {EXTERNAL_OFFER_WORDS}"
        )
        summary = {
            k: reply.get(k) for k in ("area_km2", "old_area_km2", "mode", "terrain_id", "delineation_id", "box")
        } | {"time_seconds": (reply.get("time") or {}).get("seconds"), "over_agent_ceiling": ceiling.get("over")}
        await _hand_back(
            result, project_id, summary, _estimate_extend_words(reply), **_extend_panel(reply.get("delineation_id"))
        )
        return json.dumps(result, indent=2)

    payload = {**ids, **({"box": box} if box is not None else {})}
    body, status = await client.post(base, json=payload, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {base}: {str(body)[:300]}")
    reply = body if isinstance(body, dict) else {"response": body}
    code = reply.get("error_code")
    if status in (200, 202):
        job_id = _extension_id(reply)
        again = status == 200 or reply.get("already_running")
        est = reply.get("estimate") or {}
        time_words = _sentence((est.get("time") or {}).get("sentence"))
        say = (
            (
                "The same extension is already running; nothing more was fetched. "
                if again
                else f"Extending your terrain to the catchment has started: {reply.get('step') or 'fetching'}. "
            )
            + (f"{time_words} " if time_words else "")
            + "Your old terrain is kept. It can take a long time, so I will check back on it later."
        )
        result = {
            "outcome": "already_running" if again else "started",
            "http_status": status,
            "extension": reply,
            "next_step": f"Call get_terrain_extension(project_id={project_id}, extension_id={job_id}) until it is done; it "
            "can take a long time, so do not wait in a loop.",
        }
        await _hand_back(result, project_id, _extend_summary(reply), say, **_extend_panel(reply.get("delineation_id")))
        return json.dumps(result, indent=2)
    result: dict = {"outcome": "refused", "http_status": status, "error_code": code, "hydrata_reply": reply}
    if status == 422:
        say = _refusal_words(reply.get("refusal") or {})
        result["next_step"] = _refusal_step(reply.get("refusal"))
    elif status == 403 and code == "AGENT_CEILING":
        area = _num(reply.get("area_km2"))
        limit = _num((reply.get("ceiling") or {}).get("max_km2")) if isinstance(reply.get("ceiling"), dict) else None
        size = (
            f"At {area:,.0f} km², this is more than the {limit:,.0f} km² I am allowed to start myself."
            if area is not None and limit is not None
            else "This is bigger than I am allowed to start myself."
        )
        say = _clamp(f"{size} Nothing was fetched. {PERSON_START_WORDS} {PERSON_EXTERNAL_WORDS}")
        result["next_step"] = f"Do not try a smaller box to get round it. {ASK_PERSON_WORDS} {EXTERNAL_OFFER_WORDS}"
    elif status == 403:
        if code == "AGENT_KEY_SCOPE":
            said = "A person made or confirmed that line, so only a person can change it."
        else:
            said = "I am not allowed to start that."
        say = _clamp(f"{said} Nothing was fetched. {PERSON_START_WORDS}")
        result["next_step"] = ASK_PERSON_WORDS
    elif status == 409 and code == "EXTEND_ALREADY_RUNNING":
        live = reply.get("extension") or {}
        job_id = _extension_id(live)
        say = "A different extension of your terrain is already running, so I did not start this one."
        result["next_step"] = (
            f"Wait for it with get_terrain_extension(project_id={project_id}, extension_id={job_id}), or cancel it with "
            f"cancel_terrain_extension(project_id={project_id}, extension_id={job_id}) if you started it."
        )
    else:
        say = "I couldn't start that extension, so nothing was fetched and nothing changed."
        result["next_step"] = "Read hydrata_reply and tell the person what Hydrata said, in plain words."
    await _hand_back(
        result, project_id, {"http_status": status, "error_code": code}, say, **_extend_panel(delineation_id)
    )
    return json.dumps(result, indent=2)


def _progress_words(doc: dict) -> str:
    run = doc.get("run") if isinstance(doc.get("run"), dict) else {}
    progress = _num(run.get("progress"))
    return (
        f" The line's run is {progress:.0f}% processed."
        if progress is not None and doc.get("state") == "running"
        else ""
    )


def _done_words(doc: dict) -> str:
    """Done: the API's own summary (catchments, datum outcome), then what was carried and not, and what is still partial."""
    carried = doc.get("carried") if isinstance(doc.get("carried"), dict) else {}
    fixes = carried.get("drainage_corrections") or {}
    kept = len(fixes.get("carried") or [])
    left = fixes.get("not_carried") or []
    new_id = doc.get("result_terrain_id") or doc.get("new_terrain_id")
    if doc.get("mode") == "start":
        # a start from a line: there was no old terrain and nothing to carry over, so say only what was made
        made = f" The terrain is terrain {new_id}." if new_id else ""
        return _fit(lambda level: f"{_sentence(doc.get('summary'))}{made}")

    def build(level: int) -> str:
        parts = [_sentence(doc.get("summary"))]
        if new_id:
            parts.append(f"The new terrain is terrain {new_id}.")
        parts.append(f"Carried to it: {_plural_words(kept, 'drainage correction', 'drainage corrections')}.")
        if left:
            why = _sentence(left[0].get("reason")) if level == 0 and isinstance(left[0], dict) else ""
            parts.append(
                f"Not carried: {_plural_words(len(left), 'correction', 'corrections')}{' (' + why.rstrip('.') + ')' if why else ''}."
            )
        levels = carried.get("levels_datum") or {}
        if levels.get("carried") and levels.get("datum") and level < 2:
            parts.append(f"Your levels stay on {_data(str(levels['datum']))}.")
        dismissals = _sentence((carried.get("dismissals") or {}).get("sentence"))
        if dismissals and level < 2:
            parts.append(dismissals)
        still = carried.get("partial_catchment_warnings_left")
        if isinstance(still, int) and still > 0:
            parts.append(
                f"The line still has {_plural_words(still, 'partial-catchment warning', 'partial-catchment warnings')}, so some "
                f"ground is still left out. {PERSON_PARTIAL_WORDS}"
            )
        old = _sentence((carried.get("old_terrain") or {}).get("sentence"))
        if old and level == 0:
            parts.append(old)
        return " ".join(p for p in parts if p)

    return _fit(build)


@_tool("get_terrain_extension")
async def get_terrain_extension(
    project_id: Annotated[int, "The project ID"],
    extension_id: Annotated[
        int | None,
        "`extension_id` from extend_terrain_to_catchment; omit to read the project's live job, else its latest one",
    ] = None,
    timeout_seconds: Annotated[
        int,
        "How long this call keeps polling before it returns `timed_out` (default 110, ceiling 110). "
        "0 = one read, no waiting.",
    ] = POLL_DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: Annotated[float, "Seconds between polls (default 5)"] = 5.0,
) -> str:
    """Wait for an extension of the terrain to the catchment, the way get_terrain_merge waits for a merge.

    Returns `outcome` (done | failed | cancelled | timed_out | none), the job's `extension` (state, step, run, what was
    carried) and, once done, the height-datum outcome (measured, or not measured and so not shifted), what was carried to
    the new terrain and what was not, and whether the line still has partial-catchment warnings. `timed_out` is normal:
    the job can take many hours, so read again later; do not wait in a loop. It never starts a second job. Read-only for the
    caller (reading moves the job on only for a key that may start it). Relay `say_to_user`.
    """
    base = EXTEND_PATH.format(project_id=project_id)
    if extension_id is None:
        listing = await client.get(base)
        pick = (listing.get("live") or listing.get("latest")) if isinstance(listing, dict) else None
        extension_id = _extension_id(pick)
        if extension_id is None:
            result = {"outcome": "none", "extension": None}
            say = "This project has no extension of the terrain to the catchment, running or finished."
            await _hand_back(result, project_id, {"extension": None}, say, panel="inputs")
            return json.dumps(result, indent=2)

    async def fetch():
        return await client.get(f"{base}{extension_id}/")

    try:
        doc, polls, elapsed, timed_out = await _poll_until(
            fetch, lambda d: (d or {}).get("state") in EXTEND_TERMINAL_STATES, timeout_seconds, poll_interval_seconds
        )
    except HydrataAPIError as exc:
        if exc.status != 404:
            raise
        result = {"outcome": "not_found", "http_status": 404, "extension": None}
        await _hand_back(result, project_id, {"http_status": 404}, NOT_FOUND_WORDS, panel="inputs")
        return json.dumps(result, indent=2)
    doc = doc if isinstance(doc, dict) else {}
    state = doc.get("state")
    outcome = state if state in EXTEND_TERMINAL_STATES else "timed_out"
    result: dict = {"outcome": outcome, "state": state, "polls": polls, "elapsed_seconds": elapsed, "extension": doc}
    if outcome == "done":
        say = _done_words(doc)
        still = (
            (doc.get("carried") or {}).get("partial_catchment_warnings_left")
            if isinstance(doc.get("carried"), dict)
            else None
        )
        if doc.get("mode") == "start":
            count = ((doc.get("carried") or {}).get("catchments") or {}).get("count")
            line = doc.get("delineation_id")
            result["next_step"] = (
                f"Read the catchments with get_delineation(project_id={project_id}, delineation_id={line}) "
                f"({count} found), then give the person ui_url."
                if line
                else "Give the person ui_url: the terrain is ready and the line has run."
            )
        elif isinstance(still, int) and still > 0:
            result["next_step"] = (
                f"Read the line's warnings with get_delineation and tell the person which ground is left out. {PARTIAL_WARNING}"
            )
    elif outcome == "failed" and doc.get("mode") == "start":
        failure = doc.get("failure") if isinstance(doc.get("failure"), dict) else {}
        say = _sentence(failure.get("sentence") or doc.get("summary")) or "The start from the line failed."
        if failure.get("step") == "run":
            result["next_step"] = (
                "The terrain and the line are kept in the project, but the line did not run. Tell the person what failed and "
                "give them ui_url to run the line in the map; do not start again on this project."
            )
        else:
            result["next_step"] = (
                "Nothing was kept: the fetch failed, so this project is empty again. Tell the person what failed. Start again "
                "only if they ask: start_project_from_line makes a new project; this empty one can be left or deleted by the person."
            )
    elif outcome == "failed":
        failure = doc.get("failure") if isinstance(doc.get("failure"), dict) else {}
        say = f"{_sentence(failure.get('sentence') or doc.get('summary')) or 'The extension failed.'} Nothing more will happen unless you ask me to start it again."
        if failure.get("code") == "AGENT_KEY_SCOPE":
            # the larger terrain was made, but a person has since taken over the line: only a person may run it on that terrain
            result["next_step"] = (
                "The larger terrain is in the project but the line was not run on it. Ask the person to run the line on the new "
                "terrain in the map; do not run it yourself."
            )
        else:
            result["next_step"] = "Tell the person what failed; start again only if they ask."
    elif outcome == "cancelled":
        say = _sentence(doc.get("summary")) or "The extension was cancelled."
    else:
        step = _sentence(doc.get("step")).rstrip(".")
        say = (
            f"Still going: {step.lower() if step else state}.{_progress_words(doc)} It can take a long time, so I will check "
            "back later."
        )
        result["next_step"] = (
            f"Tell the person it is still going. Read again later with get_terrain_extension(project_id={project_id}, "
            f"extension_id={extension_id}); do not wait in a loop."
        )
    await _hand_back(result, project_id, _extend_summary(doc), say, **_extend_panel(doc.get("delineation_id")))
    return json.dumps(_elide_presigned(result), indent=2)


@_tool("cancel_terrain_extension")
async def cancel_terrain_extension(
    project_id: Annotated[int, "The project ID (Contributor rights)"],
    extension_id: Annotated[int, "`extension_id` from extend_terrain_to_catchment"],
) -> str:
    """Stop an extension of the terrain that is still running. Only a job an agent started: a person's is theirs to cancel.

    The old terrain, the line's earlier result and anything already carried stay as they are; a larger terrain still being
    fetched is removed (the reply says so), and one already fetched stays in the project as an ordinary terrain. A job that
    already finished cannot be cancelled: the reply says so.
    """
    path = f"{EXTEND_PATH.format(project_id=project_id)}{extension_id}/cancel/"
    body, status = await client.post(path, json={}, raise_for_status=False)
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {path}: {str(body)[:300]}")
    reply = body if isinstance(body, dict) else {"response": body}
    if status < 400:
        say = _sentence(reply.get("summary")) or "The extension was cancelled."
        result = {"outcome": "cancelled", "http_status": status, "extension": reply}
        await _hand_back(result, project_id, _extend_summary(reply), say, **_extend_panel(reply.get("delineation_id")))
        return json.dumps(result, indent=2)
    if status == 404:
        reply = {**reply, "detail": NOT_FOUND_WORDS}
    result = {
        "outcome": "refused",
        "http_status": status,
        "error_code": reply.get("error_code"),
        "hydrata_reply": reply,
    }
    code = reply.get("error_code")
    if status == 404:
        say = f"{NOT_FOUND_WORDS} Nothing changed."
        result["next_step"] = "Read hydrata_reply and tell the person."
    elif code == "AGENT_KEY_SCOPE":
        say = "A person started that extension, so only a person can cancel it. You can cancel it in the map. Nothing changed."
        result["next_step"] = "Ask the person to cancel it in the browser."
    elif code == "NOTHING_RUNNING":
        say = "That extension is already over, so there is nothing to cancel. Nothing changed."
        result["next_step"] = "Read hydrata_reply and tell the person."
    else:
        say = "I couldn't cancel that extension, and nothing changed."
        result["next_step"] = "Read hydrata_reply and tell the person what Hydrata said, in plain words."
    await _hand_back(result, project_id, {"http_status": status}, _clamp(say), panel="inputs")
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# TASK-5227 (epic 5223 W2): start a project from a line. One delineation line in; Hydrata plans the box, the source, the CRS
# (the WGS84 UTM zone of the LINE) and the time, then fetches terrain, imports it and runs the line. The tool plans first
# (POST /start-from-line/estimate/ writes nothing), makes the empty project in the plan's CRS only when it will start, and
# starts the job (POST /projects/<id>/start-from-line/). Polling and cancel are get_terrain_extension / cancel_terrain_extension.
# ---------------------------------------------------------------------------
START_FROM_LINE_ESTIMATE_PATH = "/start-from-line/estimate/"
START_FROM_LINE_PATH = "/projects/{project_id}/start-from-line/"
NO_PROJECT_WORDS = "no project was made"
START_CEILING_NEXT_STEP = (
    "Do not shorten the line yourself to get under the limit, and do not try again with another line: that changes the person's "
    "study. Ask the person whether to draw a shorter line, or to start it in the app."
)


def _plan_next_step(plan: dict) -> str:
    return (
        "Tell the person the plan and ask whether to go ahead; call again with estimate_only=false only after they say yes."
        if (plan.get("agent_ceiling") or {}).get("over") is not True
        else START_CEILING_NEXT_STEP
    )


def _plan_words(plan: dict) -> str:
    """The plan as words to say before anything is made: the server's own sentence, the catchment finding, what happens next."""

    def build(level: int) -> str:
        parts = [_sentence(plan.get("sentence"))]
        finding = plan.get("finding")
        if level == 0 and isinstance(finding, dict) and finding:
            parts.append(_catchment_words(finding))
        parts.append(f"Nothing was fetched yet and {NO_PROJECT_WORDS}. Shall I go ahead?")
        return " ".join(p for p in parts if p)

    return _clamp(_fit(build))


def _start_refusal(code, sentence, plan: dict | None = None) -> tuple[str, str]:
    """``(say_to_user, next_step)`` for a refusal of a start from a line, before or after the project was made."""
    plan = plan or {}
    if code == "AGENT_CEILING":
        area = _num(plan.get("area_km2"))
        limit = _num((plan.get("agent_ceiling") or {}).get("max_km2"))
        size = (
            f"At {area:,.0f} km\u00b2, this is more than the {limit:,.0f} km\u00b2 I am allowed to start myself."
            if area is not None and limit is not None
            else "This is bigger than I am allowed to start myself."
        )
        say = f"{size} Draw a shorter line, or start it in the app. Nothing was fetched and {NO_PROJECT_WORDS}."
        return _clamp(say), START_CEILING_NEXT_STEP
    reason = _sentence(sentence) or "That line could not be started."
    return (
        _clamp(f"{reason} Nothing was fetched and {NO_PROJECT_WORDS}."),
        "Do not start it. Tell the person what Hydrata said, in plain words; a different line or source may help.",
    )


@_tool("start_project_from_line")
async def start_project_from_line(
    name: Annotated[str, "Name of the new project"],
    line: Annotated[
        dict,
        "ONE delineation line: a GeoJSON LineString in WGS84 longitude/latitude, "
        '{"type": "LineString", "coordinates": [[lon, lat], [lon, lat], ...]}. It is the outlet the catchments are found for.',
    ],
    levels_datum: Annotated[
        str,
        "REQUIRED. The datum the PERSON'S levels (study, survey, tailwater) are on: `AHD`, `NAVD88`, "
        "`Ordnance Datum Newlyn`, or an EPSG vertical code such as `EPSG:5711`. Ask the user; "
        "never guess. Recorded on the project, NOT as the terrain's own datum. Unknown: pass `unknown` or `unresolved: <note>`, never a pick.",
    ],
    source: Annotated[
        str, "A terrain source `key` from list_terrain_sources, or `auto` (default): the finest with enough cover"
    ] = "auto",
    estimate_only: Annotated[
        bool,
        Field(
            description="True: only the plan, nothing is created or fetched. False (default): make the project and start. "
            "Call with true first, tell the person the plan, and call with false only after they say yes."
        ),
        WrapValidator(_start_as_given),
    ] = False,
) -> str:
    """Start a new project from ONE drawn line: Hydrata fetches the terrain, sets the project's CRS from the line and runs it.

    Use it when the person has no terrain: give a line, not a DEM. It never takes a project_id: it makes the empty project
    itself, in the WGS84 UTM zone of the line. Call it first with estimate_only=true: that returns the plan (the box, the
    terrain source, the area, the CRS, the time as a range and the catchment finding) and writes nothing. Tell the person, and
    call again with estimate_only=false only after they say yes. A larger plan than an agent may start (over 2,500 km² or 2 hours,
    AGENT_CEILING) is refused in words and nothing is made: ask the person to draw a shorter line or start it in the app.
    It never waits on the job: it returns at once with project_id, job_id, ui_url and the plan; follow it with
    get_terrain_extension (the job's `mode` is `start`). The terrain upload start stays the way for a person's own DEM.
    """
    if estimate_only is not True and estimate_only is not False:
        # pydantic would read "yes", "false", 1 and "on" as booleans: a project and a fetch start on the JSON boolean only
        return json.dumps(
            {
                "outcome": "not_started",
                "say_to_user": "I haven't started anything: I need a clear yes from you before I make the project and fetch terrain.",
                "next_step": "estimate_only must be the JSON boolean true (read the plan) or false (start it), not text or a number. "
                "Tell the person the plan first; start only after they say yes.",
            },
            indent=2,
        )
    levels = (levels_datum or "").strip() if isinstance(levels_datum, str) else ""
    if not levels:
        raise ToolError(
            "levels_datum is required: the datum the user's levels are on (for example AHD, NAVD88, "
            "Ordnance Datum Newlyn or EPSG:5711). If the user has not said which datum their levels "
            "are in, ask them, do not guess."
        )
    if not isinstance(line, dict):
        raise ToolError('line must be a GeoJSON LineString: {"type": "LineString", "coordinates": [[lon, lat], ...]}.')
    wanted = source or "auto"
    body, status = await client.post(
        # levels_datum rides on the plan: the server checks it with the start's own rule, so a bad one is a 400 here,
        # before the empty project is made (TASK-5231)
        START_FROM_LINE_ESTIMATE_PATH,
        json={"line": line, "source": wanted, "levels_datum": levels},
        raise_for_status=False,
    )
    if status >= 500:
        raise ToolError(f"Hydrata API returned {status} for POST {START_FROM_LINE_ESTIMATE_PATH}: {str(body)[:300]}")
    plan = body if isinstance(body, dict) else {"response": body}
    if status >= 400:
        reason = _data(str(plan.get("detail") or plan.get("error_code") or f"HTTP {status}"))
        return json.dumps(
            {
                "outcome": "refused",
                "http_status": status,
                "error_code": plan.get("error_code"),
                "hydrata_reply": plan,
                "say_to_user": _clamp(
                    f"I did not start anything: {reason} Nothing was fetched and {NO_PROJECT_WORDS}."
                ),
                "next_step": "Read hydrata_reply and tell the person what Hydrata said, in plain words.",
            },
            indent=2,
        )
    if not plan.get("allowed"):
        refusal = plan.get("refusal") if isinstance(plan.get("refusal"), dict) else {}
        say, step = _start_refusal(refusal.get("code"), refusal.get("sentence"), plan)
        return json.dumps(
            {
                "outcome": "refused",
                "http_status": 200,
                "error_code": refusal.get("code"),
                "plan": plan,
                "refusal": refusal,
                "say_to_user": say,
                "next_step": step,
            },
            indent=2,
        )
    if estimate_only:
        return json.dumps(
            {
                "outcome": "estimate",
                "plan": plan,
                "agent_may_start": (plan.get("agent_ceiling") or {}).get("over") is not True,
                "say_to_user": _plan_words(plan),
                "next_step": _plan_next_step(plan) + " estimate_only=false makes the project and starts the job.",
            },
            indent=2,
        )

    epsg = (plan.get("crs") or {}).get("epsg")
    if not isinstance(epsg, str) or not epsg:
        raise ToolError("Hydrata's plan named no CRS for the line, so no project was made. Tell the person.")
    made, made_status = await client.post("/projects/", json={"name": name, "projection": epsg})
    project = made if isinstance(made, dict) else {}
    project_id = project.get("id")
    if project_id is None:
        raise ToolError(f"Hydrata made no project (HTTP {made_status}): {str(made)[:300]}")
    path = START_FROM_LINE_PATH.format(project_id=project_id)
    reply_body, status = await client.post(
        path, json={"line": line, "source": wanted, "levels_datum": levels}, raise_for_status=False
    )
    if status >= 500:
        raise ToolError(
            f"Hydrata API returned {status} for POST {path}: {str(reply_body)[:300]}. "
            f"The empty project {project_id} was made; tell the person."
        )
    reply = reply_body if isinstance(reply_body, dict) else {"response": reply_body}
    if status in (200, 202):
        job_id = _extension_id(reply)
        time_words = (plan.get("time") or {}).get("words") or ""
        say = (
            f"Project {_data(name)} (id {project_id}) is made in {_data(str((plan.get('crs') or {}).get('label') or epsg))} and "
            f"the terrain fetch for your line has started: {reply.get('step') or 'fetching'}. "
            + (f"It may take {time_words.rstrip('.')} in all. " if time_words else "")
            + "It can take a long time, so I will check back on it later."
        )
        result = {
            "outcome": "started",
            "http_status": status,
            "project_id": project_id,
            "job_id": job_id,
            "plan": plan,
            "extension": reply,
            "next_step": f"Call get_terrain_extension(project_id={project_id}, extension_id={job_id}) until it is done; it "
            "can take a long time, so do not wait in a loop. Give the person ui_url.",
        }
        await _hand_back(result, project_id, {**_extend_summary(reply), "project_id": project_id}, say, panel="inputs")
        return json.dumps(result, indent=2)
    code = reply.get("error_code")
    sentence = reply.get("detail") or (reply.get("refusal") or {}).get("sentence")
    if code == "AGENT_CEILING":
        say, step = _start_refusal(code, sentence, {**plan, **{k: reply[k] for k in ("area_km2",) if k in reply}})
    elif status == 403:
        say, step = (
            "I am not allowed to start that.",
            "Ask the person to start it in the app from a line.",
        )
    else:
        say, step = _start_refusal(code, sentence or "Hydrata could not start the project from that line.", plan)
    say = _clamp(
        say.replace(f" Nothing was fetched and {NO_PROJECT_WORDS}.", "")
        + f" Nothing was fetched. The empty project {project_id} was made; it can be left or deleted by the person."
    )
    result = {
        "outcome": "refused",
        "http_status": status,
        "error_code": code,
        "project_id": project_id,
        "hydrata_reply": reply,
        "next_step": step,
    }
    await _hand_back(
        result, project_id, {"http_status": status, "error_code": code, "project_id": project_id}, say, panel="inputs"
    )
    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# TASK-4908 (epic 4882 W4.2): propose an external catchment for a river too large to extend the terrain to.
# A proposal changes nothing until a PERSON accepts it on the map; applying its flow is a person's act too. No tool does either.
# ---------------------------------------------------------------------------
EXTERNAL_CATCHMENTS_PATH = "/projects/{project_id}/external-catchments/"
HYDROGRAPH_PROPOSED_STEP = (
    "Give the person ui_url. Do not build yet: once they accept it, they apply 'From a hydrograph run' on its inflow; "
    "only a person applies a flow."
)
HYDROGRAPH_BASIS_CODES = {
    "draft_fetch_not_acknowledged",
    "draft_losses_not_chosen",
    "point_unknown",
    "NO_SUCH_NETWORK",
    "INVALID_HMS",
}
PROPOSED_STEP = (
    "Give the person ui_url. Do not build yet: once they accept it, its inflow still needs a flow, and only a person applies "
    "it (your own series or a constant flow)."
)


@_tool("propose_external_catchment")
async def propose_external_catchment(
    project_id: Annotated[int, "The project ID (Editor rights)"],
    reach_id: Annotated[
        int, "`id` of a river in the catchment finding's `entering_rivers` (list_terrain_sources, or a flagged inflow)"
    ],
    note: Annotated[str, "Why, in one or two sentences the person will read when they decide (1 to 500 characters)"],
    terrain_id: Annotated[
        int | None,
        "The terrain whose edge the river enters (default: the project's only line's terrain, else the newest ready)",
    ] = None,
    lon: Annotated[float | None, "Only to choose between two crossings of one river: the crossing's longitude"] = None,
    lat: Annotated[float | None, "Only to choose between two crossings of one river: the crossing's latitude"] = None,
    hydrograph_network_id: Annotated[
        int | None, "With hydrograph_point: the sub-catchments whose HEC-HMS run is proposed as the catchment's flow"
    ] = None,
    hydrograph_point: Annotated[
        str | None, "With hydrograph_network_id: the point of that run, by name (CH0+100-03A-J, Outlet)"
    ] = None,
) -> str:
    """Propose an external catchment: the HydroSHEDS catchment upstream of the terrain, for a river too large to extend to.

    Offer it after the person's own terrain and an extension have been ruled out (see the catchment finding's `fixes`).
    The server copies the river and its crossing from the catchment finding for the terrain's box: no number you type is
    stored. It changes nothing until a PERSON accepts it on the map; applying its flow (their own series or a constant flow)
    is a person's act too, and no tool accepts, applies or acknowledges anything. Give the person `ui_url`.
    With hydrograph_network_id and hydrograph_point it also proposes a hydrograph run as the flow; a Draft run is refused.
    """
    if (hydrograph_network_id is None) != (hydrograph_point is None):
        words = "A hydrograph run basis needs both hydrograph_network_id and hydrograph_point, so I proposed nothing."
        result = {"outcome": "refused", "error_code": "INVALID_HMS", "http_status": 400}
        result["next_step"] = "Give both (the point by its name), or neither; tell the person."
        await _hand_back(result, project_id, {"error_code": "INVALID_HMS"}, _clamp(words), panel="catchments")
        return json.dumps(result, indent=2)
    payload: dict = {"reach_id": reach_id, "note": note}
    if hydrograph_network_id is not None:
        payload["hydrograph"] = {"network": hydrograph_network_id, "point": hydrograph_point}
    if terrain_id is not None:
        payload["terrain_id"] = terrain_id
    if lon is not None and lat is not None:
        payload["lon"] = lon
        payload["lat"] = lat
    body, status = await client.post(
        EXTERNAL_CATCHMENTS_PATH.format(project_id=project_id),
        json=payload,
        raise_for_status=False,
        relay_statuses=(503,),  # CATCHMENT_CHECK_UNAVAILABLE is handed back with its body (below)
    )
    reply = body if isinstance(body, dict) else {"response": body}
    # a 503 CATCHMENT_CHECK_UNAVAILABLE is the documented refusal (handled below), not a server failure
    if status >= 500 and not (status == 503 and reply.get("error_code") == "CATCHMENT_CHECK_UNAVAILABLE"):
        raise ToolError(f"Hydrata API returned {status} for POST external-catchments: {str(body)[:300]}")
    if status < 400:
        river = reply.get("river") if isinstance(reply.get("river"), dict) else {}
        name = _data(river.get("name")) or "the river"
        area = _num(reply.get("area_km2"))
        source = reply.get("source") if isinstance(reply.get("source"), dict) else {}
        cite = f"{source.get('name', 'HydroSHEDS')} {source.get('version', 'v1')} ({source.get('grade', 'screening')} grade)"
        say = (
            f"I proposed an external catchment for {name}"
            + (f": {area:,.0f} km² from {cite}." if area is not None else f" from {cite}.")
            + " It changes nothing until you accept it on the map. After that, apply a flow to it there: a series of your "
            "own, or a constant flow."
        )
        result = {"outcome": "proposed", "http_status": status, **reply, "next_step": PROPOSED_STEP}
        basis = reply.get("hydrograph_basis") if isinstance(reply.get("hydrograph_basis"), dict) else None
        if basis:
            say += (
                f" Its flow is proposed as the hydrograph of {basis.get('point_name') or basis.get('point')} from HEC-HMS run "
                f"{basis.get('run')} of {basis.get('network_name')}; a person applies it on the map."
            )
            result["next_step"] = HYDROGRAPH_PROPOSED_STEP
        await _hand_back(
            result,
            project_id,
            {"external_catchment_id": reply.get("id"), "status": reply.get("status")},
            _clamp(say),
            panel="catchments",
        )
        return json.dumps(result, indent=2)
    code = reply.get("error_code")
    result = {"outcome": "refused", "http_status": status, "error_code": code, "hydrata_reply": reply}
    _pick = (
        "Read hydrata_reply and choose a river from its `entering_rivers`, or give the crossing's lon/lat, then try again; "
        "tell the person what happened."
    )
    if status == 403:
        words = "You need Editor rights on this project to add an external catchment, so I didn't propose anything."
        result["next_step"] = (
            "Tell the person they need Editor access to this project, which the project owner can give."
        )
    elif code in HYDROGRAPH_BASIS_CODES:
        # the hydrograph run basis was refused: nothing was proposed. The server's sentence names the run, the Draft reason or the points.
        words = f"I proposed nothing. {_sentence(reply.get('detail')) or 'Hydrata refused that hydrograph run.'}"
        if code == "draft_fetch_not_acknowledged":
            result["next_step"] = (
                "Tell the person: the run stands on a Data Hub fetch they have not acknowledged. They acknowledge it on the "
                "Design rainfall panel, then you propose again."
            )
        elif code == "draft_losses_not_chosen":
            result["next_step"] = (
                "Tell the person: the losses were not chosen when that run was made. They choose the losses on the Land use "
                "panel and run again, then you propose again."
            )
        elif code == "point_unknown":
            result["next_step"] = (
                "Choose a point by its name from the list in the reply and propose again; tell the person."
            )
        else:
            result["next_step"] = (
                "Read hydrata_reply, fix the set or point, and propose again; tell the person what happened."
            )
    elif code == "ALREADY_PROPOSED" or status == 409:
        words = "That river already has an external catchment on the map, waiting for you or already accepted."
        result["next_step"] = "Do not propose it again. Give the person ui_url: it is waiting for them on the map."
    elif code == "CATCHMENT_CHECK_UNAVAILABLE" or status == 503:
        words = "Hydrata couldn't check your terrain's catchment just now, so nothing was proposed."
        result["next_step"] = (
            "Tell the person the check could not be read; try again in a moment, or ask for their own terrain."
        )
    elif code == "NO_SUCH_ENTERING_RIVER":
        words = "That river doesn't flow into your terrain, so I didn't propose anything."
        result["next_step"] = _pick
    elif code == "NOT_AN_INFLOW":
        words = "That river doesn't need an external catchment, so I didn't propose anything."
        result["next_step"] = (
            "Read hydrata_reply (its `why`), then choose another river from its `entering_rivers`; tell the person."
        )
    elif code == "NO_SUCH_CROSSING":
        words = "I couldn't find a river crossing at that spot, so I didn't propose anything."
        result["next_step"] = _pick
    elif code == "AMBIGUOUS_CROSSING":
        words = (
            "That river crosses the edge of your terrain more than once, so I need to know which crossing you mean before "
            "proposing anything."
        )
        result["next_step"] = _pick
    elif code == "TERRAIN_BOX_UNKNOWN":
        words = "I can't tell where the edges of that terrain are, so nothing was proposed."
        result["next_step"] = (
            "Hydrata has no recorded outline for this terrain, and waiting will not add one. Read the terrain with get_terrain: "
            "if it is still importing, wait for it and try again; if it is ready, ask the person to upload the terrain again "
            "(or choose a different terrain), then propose again. Tell the person what happened."
        )
    elif code == "NO_NEW_GROUND":
        words = "That river doesn't add any ground beyond your terrain, so nothing was proposed."
        result["next_step"] = (
            "Read hydrata_reply and tell the person; choose another river from `entering_rivers` if one remains."
        )
    else:
        words = "Hydrata couldn't propose that external catchment, so nothing was proposed."
        result["next_step"] = "Read hydrata_reply and tell the person what Hydrata said, in plain words."
    await _hand_back(
        result,
        project_id,
        {"http_status": status, "error_code": code},
        _clamp(words),
        panel="catchments",
    )
    return json.dumps(result, indent=2)
