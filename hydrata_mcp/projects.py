"""Project tools: list, read and create projects."""

import json
from typing import Annotated

from ._common import UNRESOLVED_NEXT_STEP, _data, _tool, client, unresolved_levels_words
from ._helpers import _elide_presigned, _ui_url


# ---------------------------------------------------------------------------
# Tool 1: list_projects
# ---------------------------------------------------------------------------
@_tool("list_projects")
async def list_projects(
    page: Annotated[int, "Page number (default 1)"] = 1,
    page_size: Annotated[int, "Results per page, max 100 (default 100)"] = 100,
) -> str:
    """List ANUGA simulation projects accessible to the authenticated user.

    Returns a paginated list of projects with their names, projections,
    and base map references.
    """
    data = await client.get("/projects/", params={"page": page, "page_size": page_size})
    return json.dumps(_elide_presigned(data), indent=2)


# ---------------------------------------------------------------------------
# Tool 2: get_project
# ---------------------------------------------------------------------------
@_tool("get_project")
async def get_project(
    project_id: Annotated[int, "The project ID"],
) -> str:
    """Get one ANUGA project: id, name, projection, visibility, your role, its base map — and the link to it.

    Returns the project record (`id`, `name`, `projection` (EPSG code),
    `simple_view_config`, `visibility`, `owner_username`, `my_role`,
    `base_map`) plus `ui_url`: the link that opens the project's map, for the
    user (`<site>/catalogue/#/map/<base_map>`; null while a new project's map
    is still being created). Scenarios are NOT listed here — use get_scenario
    with a scenario id.
    """
    data = await client.get(f"/projects/{project_id}/")
    if isinstance(data, dict):
        data = dict(data, ui_url=_ui_url(data.get("base_map")))
        data["levels_datum"] = levels = data.get("levels_datum") if isinstance(data.get("levels_datum"), dict) else None
        separation = data.get("geoid_separation") if isinstance(data.get("geoid_separation"), dict) else None
        newest = await _newest_terrain(project_id)
        say = _levels_sentence(levels, has_terrain=newest is not None, separation=separation)
        mismatch = (newest or {}).get("levels_datum_mismatch")
        if isinstance(mismatch, str) and mismatch:
            say += f" WARNING: {_data(mismatch)} Do not mix the two sets of heights."
            data["next_step"] = "Tell the person about the datum warning."
        elif levels and levels.get("resolved") is False:
            data["next_step"] = UNRESOLVED_NEXT_STEP
        elif not levels:
            data["next_step"] = "Ask the person which datum their levels are in" + (
                ", and record their answer with set_levels_datum." if newest is not None else "."
            )
        data["say_to_user"] = say
    return json.dumps(_elide_presigned(data), indent=2)


def _levels_sentence(levels, has_terrain: bool = False, separation: dict | None = None) -> str:
    """TASK-4118: the project's levels datum in one sentence for the user.

    TASK-4376: once the project has its terrain the answer is recorded with set_levels_datum (get_terrain says
    the same), so the agent does not reach for create_terrain_from_source again; that instruction is the ``next_step``
    of get_project, not part of this sentence (the sentence is for the person).
    """
    if not levels:
        return "No levels datum is recorded for this project."
    if levels.get("resolved") is False:  # TASK-4872
        return unresolved_levels_words(levels, separation)
    who = f", declared by {_data(str(levels['declared_by']))}" if levels.get("declared_by") else ""
    return f"The user's levels are on {_data(str(levels.get('label') or levels.get('datum')))}{who}."


async def _newest_terrain(project_id: int) -> dict | None:
    """The project's newest terrain record, or None (none yet; best effort: a failed read says nothing)."""
    try:
        rows = await client.get(f"/projects/{project_id}/terrain/")
        rows = rows if isinstance(rows, list) else (rows or {}).get("results", [])
        rows = [row for row in rows if isinstance(row, dict)]
        return max(rows, key=lambda row: row.get("id", 0)) if rows else None
    except Exception:
        return None
