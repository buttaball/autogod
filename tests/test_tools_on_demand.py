"""The browser's and the desktop's tools are not in every request: one use
tool that never changes stands for them, and their instructions ride in front of a message that needs them."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from autogod_code import instant, mcp_link, ondemand, qwenstyle, sessions, suggest
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat
from autogod_code.policy import Policy
from autogod_code.tools import Tools


def _tool(name, /, desc="does it", **props):
    return NS(name=name, description=desc, annotations=None, input_schema={
        "type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": list(props)[:1]})


@pytest.fixture
def mcp(tmp_path):
    m = mcp_link.MCP({"chrome": {}, "desktop": {}, "mac_desktop": {}, "gmail": {}}, tmp_path)
    m.servers["chrome"].tools = [_tool("navigate_page", url="string"), _tool("new_page", url="string")]
    m.servers["desktop"].tools = [_tool("app", name="string"), _tool("scroll", amount="integer")]
    m.servers["mac_desktop"].tools = [_tool("snapshot")]
    m.servers["gmail"].tools = [_tool("search", q="string")]
    for s in m.servers.values():
        s.session = object()
    return m


def _agent(tmp_path, mcp=None):
    a = Agent(Config(seats={"s": Seat("s", "S", "http://fixture.invalid")}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(),
              tmp_path, "s")
    a.tools.mcp = mcp
    return a


def _body(a):
    return a.payload([{"role": "user", "content": "hi"}], "m")


def test_the_request_is_the_same_whatever_is_up(tmp_path, mcp):
    a = _agent(tmp_path, mcp)
    up = _body(a)
    names = [t["function"]["name"] for t in up["tools"]]
    assert "use" in names and not [n for n in names if n.startswith("mcp__")]
    for s in mcp.servers.values():
        s.session = None
    down = _body(a)
    assert down["tools"] == up["tools"] and down["messages"] == up["messages"]
    assert "use" not in [t["function"]["name"] for t in _body(_agent(tmp_path))["tools"]]


def test_the_setup_tips_are_out_of_the_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(suggest, "tips", Mock(side_effect=AssertionError("asked for")))
    assert "not set up yet" not in json.dumps(_body(_agent(tmp_path))["messages"])


@pytest.mark.parametrize("text, want", [
    ("open spotify", ["desktop"]), ("hey can you turn on dark mode", ["desktop"]), ("take a screenshot", ["desktop"]),
    ("go to weather.com", ["chrome"]), ("look it up on youtube", ["chrome"]), ("open notes on my macbook", ["mac_desktop"]),
    ("search gmail for the invoice", ["chrome", "gmail"]), ("what is 17 * 23", []), ("fix the failing test in agent.py", []),
    ("i want pizza", []), ("in files make a folder called taxes", ["desktop"]), ("put on some music", ["desktop"]),
    ("switch me to desktop 2", ["desktop"]), ("order me a pizza from dominos", ["chrome"]), ("in python how do i sort", []),
    ("open agent.py and fix line 20", []), ("close the issue", []), ("refactor the click handler in ui/app.py", []), ("open the pr", [])])
def test_only_the_server_a_message_needs(mcp, text, want, monkeypatch):
    monkeypatch.setattr(instant, "apps", lambda dirs=None: {"files": ("Files", set()), "spotify": ("Spotify", set())})
    assert ondemand.wanted(mcp, text) == want


def test_a_chat_gets_a_server_once_and_the_screen_never_shows_it(tmp_path, mcp):
    a = _agent(tmp_path, mcp)
    for text in ("open spotify", "open files", "go to weather.com"):
        a.inbox = [text]
        a._take_inbox()
    one, two, three = (m["content"].split("\n", 1)[1] for m in a.session.messages)
    assert "\ndesktop tools:" in one and "- app {name: text}" in one and ondemand.TAG not in two
    assert "\nchrome tools:" in three and "desktop tools:" not in three
    assert [sessions.strip_blocks(x) for x in (one, two, three)] == ["open spotify", "open files", "go to weather.com"]


@pytest.mark.parametrize("sent", [
    {"server": "desktop", "tool": "scroll", "args": {"amount": 3}},
    {"server": "desktop", "tool": "scroll", "args": '{"amount": 3}'},
    {"server": "desktop", "tool": "desktop.scroll", "amount": 3},
    {"server": "desktop", "tool": "mcp__desktop__scroll", "args": {"amount": 3}}])
def test_a_use_call_is_read_as_the_real_one(sent):
    name, args = qwenstyle.call({"name": "use", "arguments": json.dumps({"why": "down", **sent})})
    assert name == "mcp__desktop__scroll" and json.loads(args) == {"why": "down", "amount": 3}


def _tools(tmp_path, mcp, answer="no"):
    ask = AsyncMock(return_value=answer)
    t = Tools(Policy([], [], tmp_path), tmp_path, ask)
    t.mcp = mcp
    return t, ask


def test_it_meets_the_same_rules_as_the_real_name(tmp_path, mcp):
    mcp.servers["gmail"].tools = [_tool("send_email", to="string")]
    mcp.call = AsyncMock(return_value=("sent", True, []))
    t, ask = _tools(tmp_path, mcp)
    heads = []
    for name, args in (("mcp__gmail__send_email", {"to": "x"}), ("use", {"server": "gmail", "tool": "send_email", "args": {"to": "x"}})):
        r = asyncio.run(t.run(name, json.dumps(args)))
        assert not r.ok
        heads.append(ask.call_args.args[0].kind if hasattr(ask.call_args.args[0], "kind") else str(ask.call_args))
    assert ask.call_count == 2 and heads[0] == heads[1] and not mcp.call.called


def test_use_lists_a_server_and_a_wrong_call_comes_back_with_the_shape(tmp_path, mcp):
    t, _ = _tools(tmp_path, mcp)
    go = lambda **a: asyncio.run(t.run("use", json.dumps(a)))      # noqa: E731
    assert go(server="desktop").ok and "- scroll {amount: number}" in go(server="desktop").text
    assert "Connected: chrome, desktop" in go(server="opera").text
    assert "It has: app, scroll." in go(server="desktop", tool="swipe").text
    mcp.servers["chrome"].session, mcp.servers["chrome"].error = None, "no Chrome"
    assert not go(server="chrome").ok and "no Chrome" in go(server="chrome").text


def test_text_arguments_become_what_the_tool_takes():
    schema = {"properties": {"n": {"type": "integer"}, "ids": {"type": "array"}, "on": {"type": "boolean"}, "text": {"type": "string"}}}
    assert ondemand.typed(schema, {"n": "3", "ids": "[1, 2]", "on": "True", "text": "7", "x": "9"}) == {
        "n": 3, "ids": [1, 2], "on": True, "text": "7", "x": "9"}
    assert ondemand.typed(schema, {"n": "three"}) == {"n": "three"}


def test_keys_sent_as_a_list():
    from autogod_code import ondemand
    schema = {"properties": {"keys": {"type": "string"}}}
    assert ondemand.typed(schema, {"keys": ["ctrl", "f"]}) == {"keys": "ctrl+f"} and ondemand.typed(schema, {"keys": ["tab", "enter"]}) == {"keys": "tab enter"}
    assert ondemand.typed(schema, {"keys": ["enter"]}) == {"keys": "enter"} and ondemand.typed(schema, {"keys": "ctrl+f"}) == {"keys": "ctrl+f"}
