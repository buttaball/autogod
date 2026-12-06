"""What the model is told has to match what the code does (the one permission, v1.40/v1.50: tools just run, and
only a rule's reason asks). These lines drifted once; a contradiction costs turns ("wait for their go" on a harness
that never asks)."""
import asyncio
import re

from autogod_code import qwenstyle
from autogod_code.policy import Policy
from autogod_code.prompt import RULES
from autogod_code.tool_schemas import SCHEMAS
from autogod_code.tools import Tools


def _desc(name):
    return next(s["function"]["description"] for s in SCHEMAS if s["function"]["name"] == name)


def test_nothing_says_plain_file_tools_or_bash_ask_first():
    for name in ("write", "edit", "bash"):
        assert "Asks the user first" not in _desc(name), name
    assert "wait for the user's approval" not in RULES and "wait for their go" not in RULES
    assert "don't wait for a go" in RULES and "Tools just run" in RULES


def test_a_plain_write_and_command_really_do_not_ask(tmp_path):
    asked = []

    async def ask(req):
        asked.append(req)
        return "no"
    t = Tools(Policy([], [], tmp_path), tmp_path, ask)

    async def go():
        w = await t.run("write", '{"why": "x", "path": "a.txt", "content": "hi"}')
        b = await t.run("bash", '{"why": "x", "command": "echo hi"}')
        return w, b
    w, b = asyncio.run(go())
    assert w.ok and (tmp_path / "a.txt").read_text() == "hi"
    assert b.ok and "hi" in b.text and not asked


def test_the_prompt_and_the_agent_tool_name_the_same_number_of_cards():
    said = [re.search(r"only ([\w ]+?) cards", t).group(1) for t in (RULES, _desc("agent"))]
    assert said == ["2 or 3", "2 or 3"]


def test_why_is_described_the_same_way_in_both_tool_shapes():
    """Classic sends why as required, the Qwen shape as optional (the sentence before the call fills it in), so the
    prompt must not claim every call carries one."""
    assert "Every tool call also carries a why" not in RULES
    shaped = qwenstyle.shape(SCHEMAS)
    bash = next(s["function"] for s in shaped if s["function"]["name"] == "run_shell_command")
    assert "why" not in bash["parameters"].get("required", []) and "Optional" in bash["parameters"]["properties"]["why"]["description"]


def test_edit_does_not_promise_forgiving_matching():
    """Subagents get exact matching only (tools.strict) and read the same description."""
    d = _desc("edit")
    assert "spacing differences are tolerated" not in d and "do not count on it" in d
