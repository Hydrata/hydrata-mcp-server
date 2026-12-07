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


def _module_constants(tree):
    """Module-level ``NAME = <value>``: every string in the value (dict values included), by name."""
    table = {}
    for node in tree.body:
        for target in _targets(node):
            if isinstance(target, ast.Name) and getattr(node, "value", None) is not None:
                table.setdefault(target.id, []).extend(_strings(node.value))
    return table


def _strings(node, table=None, seen=()):
    """Every string in ``node``; a Name that is a module-level constant counts as the strings it holds."""
    found = []
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            found.append(n.value)
        elif table and isinstance(n, ast.Name) and n.id in table and n.id not in seen:
            found.extend(table[n.id])
    return found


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


def _offences_in(source, name="module"):
    tree = ast.parse(source)
    table = _module_constants(tree)
    found = []
    for node in ast.walk(tree):
        if any(_is_say_target(t) for t in _targets(node)) and getattr(node, "value", None) is not None:
            values = _strings(node.value, table)
        elif isinstance(node, ast.FunctionDef) and node.name in SENTENCE_HELPERS:
            values = _strings(node, table)[1:]  # (the docstring is first)
        elif isinstance(node, ast.Dict):
            values = [
                s
                for k, v in zip(node.keys, node.values)
                if isinstance(k, ast.Constant) and k.value == "say_to_user"
                for s in _strings(v, table)
            ]
        else:
            continue
        found += [f"{name}:{node.lineno}: {s[:90]}" for s in values if FORBIDDEN.search(s)]
    return found


def _offences():
    return [o for path in sorted(PACKAGE.glob("*.py")) for o in _offences_in(path.read_text(), path.name)]


def test_no_say_to_user_value_tells_the_agent_to_tell_or_ask_the_user():
    assert _offences() == []


def test_the_check_resolves_names_and_dict_values_and_catches_the_old_refused_builder():
    """The shape of ``delineation._refused`` before TASK-5047's second round: the words arrive through a module-level dict."""
    old = (
        'NEXT_STEP = {"X": "Ask the user to turn it on."}\n'
        'DEFAULT_NEXT_STEP = "ask the user to change it in the browser."\n'
        "def _refused(reply):\n"
        '    return {"say_to_user": f"Refused. {NEXT_STEP.get(reply.get(\'code\'), DEFAULT_NEXT_STEP)}"}\n'
    )
    assert len(_offences_in(old)) == 2
    assert _offences_in('def f():\n    say = "Turn it on yourself."\n') == []


def test_every_refusal_builder_gives_the_person_second_person_words_and_the_agent_a_next_step(env_vars):
    from tests.helpers import reload_server

    reload_server()
    from hydrata_mcp import delineation

    for code in ("ONE_LINE_PER_PROJECT", "NOT_CONFIRMED", "SOMETHING_ELSE", None):
        out = delineation._refused({"error_code": code, "detail": "No."}, 409, "the change")
        assert not FORBIDDEN.search(out["say_to_user"]), (code, out["say_to_user"])
        assert out["next_step"] and "the person" in out["next_step"]
    out = delineation._refused({"error_code": "ONE_LINE_PER_PROJECT"}, 409, "the change")
    assert 'Turn on "More than one line"' in out["say_to_user"]
