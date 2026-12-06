"""The model writes a plan once and never ticks it (Jack, 2026-11-17). After PLAN_NUDGE_ROUNDS tool rounds without a
todo call, with steps still open, the newest tool result carries a [plan] reminder; a todo call resets the count."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from autogod_code.agent import PLAN_NUDGE_ROUNDS, Agent
from autogod_code.config import Seat


def call(name):
    return {"id": name, "function": {"name": name, "arguments": json.dumps({"why": "test"})}}


def make_agent(script, todos, recipe=None):
    """script: the tool names of each round, then a final text answer."""
    a = Agent.__new__(Agent)
    a.cfg = SimpleNamespace(tool_style="", seats={"s": Seat("s", "s", "http://x/v1")})
    a.seat_id = "s"
    a.tools = SimpleNamespace(todos=todos, recipe=recipe, lead_why="")
    a.gate_class = "turn"
    a.last_finish = "stop"
    a._take_inbox = Mock(return_value=False)
    a._auto_compact = AsyncMock()
    a.ready = AsyncMock()
    a._maybe_warn = Mock()
    replies = [{"tool_calls": [call(n) for n in names]} for names in script] + [{"content": "done"}]
    a._step = AsyncMock(side_effect=replies)
    a.tails = []

    async def run_tools(calls, tail=""):
        a.tails.append(tail)
    a._run_tools = run_tools
    return a


OPEN = [{"text": "read", "status": "done"}, {"text": "build", "status": "in_progress"}]


def test_nudge_after_quiet_rounds_then_resets():
    a = make_agent([["read"]] * (PLAN_NUDGE_ROUNDS * 2), OPEN)
    asyncio.run(a._loop())
    hits = [i for i, t in enumerate(a.tails) if "[plan]" in t]
    assert hits == [PLAN_NUDGE_ROUNDS - 1, PLAN_NUDGE_ROUNDS * 2 - 1]


def test_todo_call_resets_the_count():
    script = [["read"]] * (PLAN_NUDGE_ROUNDS - 1) + [["todo"]] + [["read"]] * (PLAN_NUDGE_ROUNDS - 1)
    a = make_agent(script, OPEN)
    asyncio.run(a._loop())
    assert not any(a.tails)


def test_no_nudge_when_plan_done_or_empty_or_recipe():
    for todos, recipe in (([{"text": "x", "status": "done"}], None), ([], None),
                          (OPEN, SimpleNamespace(approved=True))):
        a = make_agent([["read"]] * (PLAN_NUDGE_ROUNDS * 2), todos, recipe)
        asyncio.run(a._loop())
        assert not any(a.tails)
