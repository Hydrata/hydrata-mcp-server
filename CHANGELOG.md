# Changelog

## 0.9.1

- TASK-5158 (epic 5142, W5 fix round): the ARR coverage text and `fetch_design_data` now say the ARR Data Hub fetch brings the IFD
  datasets for the point, and the engineer chooses one on the Design rainfall panel (it no longer tells the agent to have the IFD
  imported by hand).
- TASK-5158: the `scenario_has_no_event` refusal and `propose_inflow_link` say a scenario needs an event, chosen by the engineer on
  the map's event switcher with "Use for this scenario"; the agent names the event it recommends and never sets it. No new write tool.

## 0.9.0

Epic 5142 design flows fix-it: sample_result, Data Hub fetch and acknowledge, draft runs, readable element names, propose_inflow_link,
edge flows, stored-extent bbox.
