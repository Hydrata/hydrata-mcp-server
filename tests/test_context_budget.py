"""TASK-4923 (epic 4919 W1.4): a context-budget ratchet on what a client loads on connect.

`initialize` instructions plus the whole `tools/list` are paid for in every agent conversation. This test builds the
server in-process, serialises both the way the wire does (compact JSON, UTF-8) and asserts the byte count stays at or
under CAP. It only stops growth (epic 4919 D2: no trim this epic).

Lowering CAP is deliberate and welcome. Raising it needs a comment naming the task that raised it, below.

CAP history:
- TASK-4923 (05-12-26): recorded from epic 4919's branch (main e40071d + TASK-4921/4922), NOT from main after epic 4882
  merges. Epic 4882's MCP changes are not in this number: when they are folded in, re-measure, raise CAP with a
  comment naming TASK-4923, and say what was added.
"""

import json

import pytest

from tests.helpers import reload_server

CAP = 152623  # bytes: measured 05-12-26 on epic 4919 (see CAP history above)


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
