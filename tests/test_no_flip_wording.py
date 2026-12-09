"""TASK-4824 (epic 4814 W0b.8): no tool description or say-sentence says 'flip'; the glossary words are Side change / Change side.

The same assertion runs in the hydrata pytest apps/gn_anuga/tests/test_side_change_api_aliases.py.
"""

import pathlib
import re

FLIP = re.compile(r"\bflip(s|ped|ping)?\b", re.IGNORECASE)
PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "hydrata_mcp"


def test_no_hydrata_mcp_source_line_says_flip():
    found = [
        f"{path.name}:{number}: {line.strip()[:80]}"
        for path in sorted(PACKAGE.glob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if FLIP.search(line)
    ]
    assert found == []
