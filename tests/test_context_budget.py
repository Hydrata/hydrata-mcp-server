"""TASK-4923 (epic 4919 W1.4): a context-budget ratchet on what a client loads on connect.

`initialize` instructions plus the whole `tools/list` are paid for in every agent conversation. This test builds the
server in-process, serialises both the way the wire does (compact JSON, UTF-8) and asserts the byte count stays at or
under CAP. It only stops growth (epic 4919 D2: no trim this epic).

Lowering CAP is deliberate and welcome. Raising it needs a comment naming the task that raised it, below.

CAP history:
- TASK-4923 (05-12-26): recorded from epic 4919's branch (main e40071d + TASK-4921/4922), NOT from main after epic 4882
  merges. Epic 4882's MCP changes are not in this number: when they are folded in, re-measure, raise CAP with a
  comment naming TASK-4923, and say what was added.
- TASK-4923 (09-12-26): raised 152623 -> 164506 (+11883) after folding main 9518b1e (epic 4882, PR #59) into epic 4919.
  Added by 4882: four new tools (extend_terrain_to_catchment +2440, propose_external_catchment +1958,
  get_terrain_extension +1639, cancel_terrain_extension +1034), longer list_terrain_sources (+1960),
  create_terrain_from_source (+831), build_scenario (+642), list_open_items (+221), and instructions
  11130 -> 12284 chars (all after the four safety rules, which still sit at 263-1385).
- TASK-5076 (10-12-26): raised 164506 -> 164659 (+153) on folding main into epic 5069. Added: one instructions sentence
  (a line across a big river includes the whole upstream catchment by default; relay upstream_included). No tool
  description grew.
- TASK-4872 (10-12-26): raised 164659 -> 165107 (+448, on top of 5076): the instructions' unknown-datum sentence (+199) and
  "pass `unknown` or `unresolved: <note>`" on the three levels_datum arguments.
- TASK-4814 (09-12-26): raised 164506 -> 184021 (+19515) after folding main 5cc8c4fc (epic 4919, v0.6.0) into epic 4814
  (design flows: hydrograph, IDF, flow-estimate, inflow and design-criteria tools incl. TASK-5081 soil_moisture).
  Trimming 4814's descriptions back is a filed follow-up.
- merge of main into 4814 (11-12-26): raised 184021 -> 184622 (+601): main's TASK-5076 (+153) and TASK-4872 (+448).
- TASK-5089 (11-12-26): lowered 184622 -> 179226 (-5396): the ten 4814 tool descriptions and argument help (~9.6k ->
  6.2k), the instructions' hydrograph and rainfall paragraph (680 -> 210 chars) and get_design_criteria's soil moisture
  line. Kept above main's 165107 (+14119):
  the ten new tools' names, titles, annotations and schemas (7595, incl. the pattern enums; nothing to cut short of
  dropping a tool), their texts (6210: refusals, units, and who alone accepts, chooses, switches or attaches), the
  soil_moisture field (+109) and the instructions sentence below (+210).
- TASK-5156 (12-12-26): raised 179226 -> 186900 (+7674; measured 186656, +244 margin) ONCE, after the last tool change of
  epic TASK-5142. Added since the 5089 trim: sample_result (4871), the hydrograph-run, Data Hub fetch/acknowledge, IFD and
  readiness tools (5107, W1), propose_inflow_link and get_hydrograph_series (5149), edge-flow and processing-state text
  (5152, 5154), readable element names (5148), write_input_layer stored extent (5104), the instructions' crossings and
  engineer-chooses sentences (+275), and "1 to 200 characters" on three reason arguments.
- TASK-5227 (13-12-26): raised 186900 -> 189500 (+2600; measured 189477, +23 margin) for epic 5223: one new tool,
  start_project_from_line (name, schema, description and annotations, +2440), and one instructions sentence (+137).
"""

import json

import pytest

from tests.helpers import reload_server

CAP = 189500  # bytes: raised 13-12-26 by TASK-5227 for epic 5223 (measured 189477; see CAP history above)


async def _connect_payload_bytes(server) -> int:
    tools = [tool.to_mcp_tool().model_dump(mode="json", exclude_none=True) for tool in await server.mcp.list_tools()]
    payload = {"instructions": server.mcp.instructions, "tools": tools}
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


@pytest.mark.asyncio
async def test_context_budget_initialize_plus_tools_list_within_cap(env_vars):
    size = await _connect_payload_bytes(reload_server())
    assert size <= CAP, (
        f"initialize instructions + tools/list is {size} bytes, over the cap of {CAP} "
        f"(+{size - CAP}). Trim a description, or raise CAP with a comment naming the task (tests/test_context_budget.py)."
    )
