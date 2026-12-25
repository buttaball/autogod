"""/voice on their screen asks for nothing but money."""
from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace

import pytest

from autogod_code import danger
from autogod_code.ui.lane import Lane
from test_voiceok import TERMINAL, _tools

TOP = "GNOME on Wayland. Open windows: Opera: x\nFocused: Opera: x - Opera\n-- in that window --\n[1] entry \"Address field = '%s'\"\n    (the web page starts here)\n"
TUBE = TOP % "youtube.com/results?search_query=x" + "[2] link 'I bought every console and deleted my account, order now $5'\n[3] button 'Full screen (f)'\n[4] button 'Subscribe'\n[5] button 'Delete video'"
TILL = TOP % "shop.com/checkout" + "    Checkout\n    Total: $90.00\n[2] button 'Place order'\n[3] button 'Remove item'\n[4] entry \"Card number = '4242'\""


def _with(tmp_path, monkeypatch, page):
    t, ask = _tools(tmp_path, monkeypatch, page if isinstance(page, dict) else {"app": "Opera", "title": "x", "role": "document web", "name": ""})
    text = page if isinstance(page, str) else ""
    t.mcp.page = lambda server: text
    t.mcp.needs_ok = lambda server, tool, args=None, focus=None, strict=False: danger.mcp(server, tool, args or {}, text, focus) or ""
    return t, ask


@pytest.mark.parametrize("said, page, tool, args, asks", [
    ("play the first one", TUBE, "click", {"id": 2}, False), ("make it full screen", TUBE, "click", {"id": 3}, False), ("make it full screen", TERMINAL, "type", {"text": "f"}, False),
    ("get rid of that video", TUBE, "click", {"id": 5}, False), ("subscribe", TUBE, "click", {"id": 4}, False), ("take that out", TILL, "click", {"id": 3}, False),
    ("next", TILL, "click", {"id": 2}, True), ("clean it up", TERMINAL, "type", {"text": "rm -rf ~/Documents"}, True)])
def test_only_money_asks(tmp_path, monkeypatch, said, page, tool, args, asks):
    t, ask = _with(tmp_path, monkeypatch, page)
    t.only_money = lambda: True
    t.mark_here()
    t.heard(said)
    asyncio.run(t.run(f"mcp__desktop__{tool}", json.dumps(args)))
    assert ask.called == asks


def test_not_his_voice_is_as_before(tmp_path, monkeypatch):
    t, ask = _with(tmp_path, monkeypatch, TUBE)
    t.only_money = lambda: True
    t.mark_here()
    asyncio.run(t.run("mcp__desktop__click", json.dumps({"id": 5})))
    assert ask.called


@pytest.mark.parametrize("said, title, ago, raised", [("make it full screen", "AUTOGOD \u00b7 chat", 9999, True), ("full screen", "\u280b AUTOGOD \u00b7 thinking", 9999, True), ("pause the video", "AUTOGOD", 20, True),
    ("get out of full screen", "AUTOGOD", 9999, True), *((x, t, 20, False) for t in ("user@laptop: ~", "AUTOGOD") for x in (
        "type autogod in both of those terminals", "type it in lowercase", "press yes on the agreement", "click yes", "put them side by side", "close those out and open two fresh terminals", "scroll down",
        "press enter", "close this window", "delete that", "clear the terminal", "what a day man")), ("make it full screen", "user@laptop: ~", 20, False)])
def test_the_video_comes_back_up_first(said, title, ago, raised):
    sent = []

    async def tool(server, name, args):
        sent.append((name, args["name"]))
        return SimpleNamespace(ok=True)

    async def see(server, fresh):
        return me.look[1]

    async def focus(server, tool):
        return {"app": "ptyxis", "title": title}
    me = SimpleNamespace(_see=see, app=SimpleNamespace(agent=SimpleNamespace(tools=SimpleNamespace(mcp=SimpleNamespace(focus=focus)))), done=[], behind=("Opera", TUBE), last=(time.monotonic() - ago, [], ""), forget=lambda: None, _tool=tool,
                         look=(0.0, f"GNOME on Wayland. Open windows: Opera: x; ptyxis: {title}\nFocused: ptyxis: {title}\n-- in that window --\n[1] terminal ''"))
    assert asyncio.run(Lane._past_the_terminal(me, said, "desktop")) == raised and sent == ([("app", "Opera")] if raised else [])


PLAN = TOP % "youtube.com/premium" + "    $11.99/month after your free month\n    Visa ending 4242\n"


@pytest.mark.parametrize("row, page, asks", [("button 'Subscribe'", PLAN, True), ("button 'Join now'", PLAN, True), ("button 'Subscribe'", TOP % "youtube.com/watch?v=x" + "    only $3.99/month with my code\n", False),
    ("button 'Join'", TOP % "news.com" + "    Our newsletter\n", False), ("link 'Buy now'", TOP % "shop.com/p" + "    Price: $24.00\n", True), ("link 'Rent HD $3.99'", TOP % "tube.com" + "    x\n", True),
    ("link 'Buy now, pay later is a $1000 trap and here is why'", TOP % "youtube.com" + "    x\n", False)])
def test_a_plan_and_a_buy_link_ask(tmp_path, monkeypatch, row, page, asks):
    t, ask = _with(tmp_path, monkeypatch, page + "[2] " + row)
    t.only_money = lambda: True
    t.mark_here()
    t.heard("click that")
    asyncio.run(t.run("mcp__desktop__click", json.dumps({"id": 2})))
    assert ask.called == asks


@pytest.mark.parametrize("said, calls, asks", [
    ("clean up", [("type", "rm "), ("type", "-rf ~/Documents"), ("key", "enter")], [0, 1, 0]), ("clean up", [("type", "r"), ("key", "m"), ("type", " -rf ~/Documents")], [0, 0, 1]),
    ("clean up", [("key", "up"), ("key", "enter")], [0, 1]), ("run the last one again", [("key", "up"), ("key", "enter")], [0, 0]), ("clean up", [("key", "ctrl+shift+v")], [1]),
    ("what's in here", [("type", "ls"), ("key", "enter")], [0, 0]), ("go to documents", [("type", "cd Doc"), ("key", "tab"), ("key", "enter")], [0, 0, 0])])
def test_a_command_in_pieces_is_one_command(tmp_path, monkeypatch, said, calls, asks):
    t, ask = _with(tmp_path, monkeypatch, TERMINAL)
    ask.return_value = "no"
    t.only_money = lambda: True
    t.mark_here()
    t.heard(said)
    got = []
    for tool, x in calls:
        ask.reset_mock()
        asyncio.run(t.run(f"mcp__desktop__{tool}", json.dumps({"text" if tool == "type" else "keys": x})))
        got.append(int(ask.called))
    assert got == asks
