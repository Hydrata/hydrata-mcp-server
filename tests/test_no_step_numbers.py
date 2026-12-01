"""TASK-4825 (epic 4814 W0b fix round): the catchment tools name the screen's steps (Catchments, Sub-catchments, Apply) and
never number them: a number goes stale when a step is added (Flows came between Sub-catchments and Apply)."""

import ast
import json
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "hydrata_mcp"
NUMBERED = re.compile(r"\bsteps? \d", re.IGNORECASE)
CATCHMENT_TOOLS = ("catchment_network.py", "delineation.py")


def test_no_string_or_description_of_the_catchment_tools_numbers_a_step():
    found = []
    for name in CATCHMENT_TOOLS:
        for node in ast.walk(ast.parse((SRC / name).read_text())):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and NUMBERED.search(" ".join(node.value.split()))
            ):
                found.append(f"{name}:{node.lineno}")
    assert found == []


def test_the_tool_snapshot_of_the_catchment_tools_numbers_no_step():
    snapshot = json.loads((Path(__file__).parent / "snapshots" / "tools.json").read_text())
    said = [
        t["name"] for t in snapshot if re.search("catchment|diversion", t["name"]) and NUMBERED.search(json.dumps(t))
    ]
    assert said == []
