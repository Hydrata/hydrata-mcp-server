# Changelog

## 0.10.0

- TASK-5227 (epic 5223 W2): new tool `start_project_from_line(name, line, levels_datum, source="auto", estimate_only=False)`: start a
  new project from ONE drawn line, with no terrain to upload. `estimate_only=true` returns the plan (box, source, area, CRS from the
  line, time) and writes nothing; otherwise it makes the empty project in the line's UTM zone, starts the job and returns
  `project_id`, `job_id`, `ui_url` and the plan. `levels_datum` is required. A plan over the agent ceiling (2,500 km2 or 2 hours) is
  refused as `AGENT_CEILING` and nothing is made. `get_terrain_extension` now reads a start job (`mode: start`) in its own words.
- TASK-5231 (epic 5223 W4): `start_project_from_line` sends `levels_datum` on the plan, so a datum the server refuses is refused
  before the empty project is made ("Nothing was fetched and no project was made").

## 0.9.1

- TASK-5158 (epic 5142, W5 fix round): the ARR coverage text and `fetch_design_data` now say the ARR Data Hub fetch brings the IFD
  datasets for the point, and the engineer chooses one on the Design rainfall panel (it no longer tells the agent to have the IFD
  imported by hand).
- TASK-5158: the `scenario_has_no_event` refusal and `propose_inflow_link` say a scenario needs an event, chosen by the engineer on
  the map's event switcher with "Use for this scenario"; the agent names the event it recommends and never sets it. No new write tool.

## 0.9.0

Epic 5142 design flows fix-it: sample_result, Data Hub fetch and acknowledge, draft runs, readable element names, propose_inflow_link,
edge flows, stored-extent bbox.
