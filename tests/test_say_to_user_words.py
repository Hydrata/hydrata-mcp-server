"""No say_to_user value tells the agent what to do with the person (TASK-5047, verifier round).

say_to_user is the words for the PERSON, relayed as they are, in the second person. What the agent should do (tell, ask) goes in
``next_step``. Static check over the package: every string built into a ``say`` variable or a ``say_to_user`` key, and the
sentence helpers that feed them, is free of "Tell the user" and "Ask the user".
"""

import ast
import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "hydrata_mcp"
FORBIDDEN = re.compile(r"\b(tell|ask) the user\b", re.I)
SENTENCE_HELPERS = {"_levels_sentence"}


def _strings(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _targets(node):
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    return []


def _is_say_target(target):
    if isinstance(target, ast.Name):
        return target.id in ("say", "say_to_user")
    if isinstance(target, ast.Subscript):
        key = target.slice
        return isinstance(key, ast.Constant) and key.value == "say_to_user"
    return False


def _offences():
    found = []
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if any(_is_say_target(t) for t in _targets(node)) and getattr(node, "value", None) is not None:
                values = _strings(node.value)
            elif isinstance(node, ast.FunctionDef) and node.name in SENTENCE_HELPERS:
                values = _strings(node)[1:]  # (the docstring is first)
            elif isinstance(node, ast.Dict):
                values = [
                    s
                    for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant) and k.value == "say_to_user"
                    for s in _strings(v)
                ]
            else:
                continue
            found += [f"{path.name}:{node.lineno}: {s[:90]}" for s in values if FORBIDDEN.search(s)]
    return found


def test_no_say_to_user_value_tells_the_agent_to_tell_or_ask_the_user():
    assert _offences() == []
