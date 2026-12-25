"""A chrome call a navigation broke ("Execution context was destroyed") is retried once after the page settles;
the error itself is never retried, and it is still passed on when the retry fails the same way (75 of
these a day were the top pain)."""
import asyncio
import types

from autogod_code import mcp_link
from autogod_code.mcp_link import MCP

DESTROYED = "Error: Execution context was destroyed, most likely because of a navigation."


def _res(text, is_error):
    return types.SimpleNamespace(content=[types.SimpleNamespace(text=text, type="text")], is_error=is_error)


def _mcp(tmp_path, call_tool):
    m = MCP({"chrome": {"command": "x"}}, tmp_path)
    s = m.servers["chrome"]
    s.session = types.SimpleNamespace(call_tool=call_tool)
    s.tools = [types.SimpleNamespace(name="evaluate_script")]
    return m


def _run(coro, monkeypatch):
    monkeypatch.setattr(mcp_link, "NAV_RETRY_WAIT", 0.0)      # no real wait in a test
    return asyncio.run(coro)


def test_destroyed_context_is_retried_once_and_succeeds(tmp_path, monkeypatch):
    calls = []

    async def call_tool(tool, args):
        calls.append((tool, args))
        return _res(DESTROYED, True) if len(calls) == 1 else _res("done: 56", False)

    m = _mcp(tmp_path, call_tool)
    text, ok, pics = _run(m.call("mcp__chrome__evaluate_script", {"why": "test", "function": "() => 1"}), monkeypatch)
    assert ok and "56" in text and len(calls) == 2 and all(a.get("why") is None for _, a in calls)


def test_raised_destroyed_error_is_retried_once(tmp_path, monkeypatch):
    calls = []

    async def call_tool(tool, args):
        calls.append(tool)
        if len(calls) == 1:
            raise RuntimeError(DESTROYED)
        return _res("ok after nav", False)

    m = _mcp(tmp_path, call_tool)
    text, ok, pics = _run(m.call("mcp__chrome__evaluate_script", {"why": "test"}), monkeypatch)
    assert ok and "ok after nav" in text and len(calls) == 2


def test_other_errors_are_not_retried(tmp_path, monkeypatch):
    calls = []

    async def call_tool(tool, args):
        calls.append(tool)
        return _res("Element not found", True)

    m = _mcp(tmp_path, call_tool)
    text, ok, pics = _run(m.call("mcp__chrome__evaluate_script", {"why": "test"}), monkeypatch)
    assert not ok and "Element not found" in text and len(calls) == 1


def test_destroyed_twice_passes_the_error_on(tmp_path, monkeypatch):
    calls = []

    async def call_tool(tool, args):
        calls.append(tool)
        return _res(DESTROYED, True)

    m = _mcp(tmp_path, call_tool)
    text, ok, pics = _run(m.call("mcp__chrome__evaluate_script", {"why": "test"}), monkeypatch)
    assert not ok and "destroyed" in text and len(calls) == 2