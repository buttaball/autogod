"""Auto mode and the desktop: while they are here, opening apps, clicking what the snapshot names and
typing in ordinary fields run. Send, buy, delete, passwords, terminals and what it can't name ask. Away: all refused.
AUTOGOD's own window: never."""
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autogod_code import danger, mcp_link, tools
from autogod_code.policy import Policy

PAGE = """GNOME on Wayland. Open windows: gnome-control-center: Settings; ptyxis: AUTOGOD
Focused: gnome-control-center: Settings
-- in that window --
    Some words
[1] list item 'About'
[2] push button 'Send'
[3] push button 'Delete account'
[4] push button ''
[5] password text 'Wi-Fi key'
[6] entry "Search = ''"
[7] push button 'Buy now' (focused)
[8] push button 'OK'
[8] push button 'Delete'
[9] entry 'Password'
-- GNOME (top bar, dock, open menus) --
[10] push button 'Files'
[11] menu item 'Power Off...'"""
OWN = PAGE.replace("Focused: gnome-control-center: Settings", "Focused: ptyxis: ⠋ AUTOGOD · thinking")
SETTINGS = {"app": "gnome-control-center", "title": "Settings", "role": "text", "name": "Search"}
TERM = {"app": "ptyxis", "title": "user@laptop", "role": "terminal", "name": "Terminal"}
MINE = {**TERM, "title": "⠋ AUTOGOD · thinking"}
FOX = {"app": "Firefox", "title": "Chat", "role": "entry", "name": "Message"}


def runs(tool, focus=None, page=PAGE, **args) -> bool:
    why = danger.mcp("desktop", tool, args, page, focus)
    assert why is not None
    assert why == "" or danger.auto_call(why) == "no"                    # nobody here: never
    return why == "" or danger.auto_call(why, here=True) == "yes"


@pytest.mark.parametrize("tool,focus,args", [
    ("app", None, {"name": "Settings"}), ("snapshot", None, {}), ("scroll", None, {"dy": -3}), ("move", None, {"x": 1, "y": 1}),
    ("click", None, {"id": 1}), ("click", None, {"id": 6}), ("click", None, {"id": 10}),
    ("type", None, {"id": 6, "text": "about"}), ("type", SETTINGS, {"text": "about"}), ("type", SETTINGS, {"text": "about\n"}),
    ("type", FOX, {"text": "hello"}), ("key", SETTINGS, {"keys": "Return"}), ("key", SETTINGS, {"keys": "ctrl+a Delete"}),
    ("key", SETTINGS, {"keys": "alt+Tab"}), ("key", TERM, {"keys": "super"}), ("key", None, {"keys": "Down"}),
    ("key", {**SETTINGS, "role": "push button", "name": "Close"}, {"keys": "space"})])
def test_ordinary_use_runs_while_he_is_here(tool, focus, args):
    assert runs(tool, focus, **args)


@pytest.mark.parametrize("tool,focus,args", [
    ("click", None, {"id": 2}), ("click", None, {"id": 3}), ("click", None, {"id": 4}), ("click", None, {"id": 7}),
    ("click", None, {"id": 8}), ("click", None, {"id": 11}), ("click", None, {"id": 99}), ("click", None, {"id": "x"}),
    ("click", None, {"x": 5, "y": 5}), ("drag", None, {"x1": 1, "y1": 1, "x2": 9, "y2": 9}),
    ("type", None, {"id": 5, "text": "x"}), ("type", None, {"id": 9, "text": "x"}), ("type", None, {"text": "x"}),
    ("type", TERM, {"text": "rm -rf ~"}), ("type", FOX, {"text": "hi\n"}), ("key", FOX, {"keys": "Return"}),
    ("key", FOX, {"keys": "ctrl+Return"}), ("key", TERM, {"keys": "ctrl+c"}), ("key", None, {"keys": "Return"}),
    ("key", SETTINGS, {"keys": "Tab Return"}), ("key", SETTINGS, {"keys": "alt+Tab y"}), ("key", SETTINGS, {"keys": "alt+F2"}),
    ("key", {**SETTINGS, "role": "push button", "name": "Delete"}, {"keys": "Return"}),
    ("key", {**SETTINGS, "role": "push button", "name": ""}, {"keys": "space"}),
    ("key", {**SETTINGS, "role": "list item", "name": "notes.txt"}, {"keys": "Delete"}),
    ("PowerShell", None, {"command": "x"}), ("some_new_tool", None, {})])
def test_what_matters_or_has_no_name_asks_even_while_he_is_here(tool, focus, args):
    assert not runs(tool, focus, **args)


def test_its_own_window_is_never_touched():
    own = danger.own_window
    assert own("type", {"text": "y"}, PAGE, MINE) and own("key", {"keys": "y"}, PAGE, MINE)
    assert own("click", {"id": 1}, OWN) and not own("click", {"id": 10}, OWN)       # GNOME's own dock is not that window
    assert not own("type", {"text": "y"}, PAGE, SETTINGS) and not own("key", {"keys": "alt+Tab"}, PAGE, MINE)
    assert not own("type", {"text": "y"}, PAGE, {**FOX, "title": "how AUTOGOD works"})


class Desk:
    """mcp_link.MCP with a desktop server whose focus is whatever the test says."""
    def __init__(self, *focus):
        self.f, self.sent = list(focus), []

    def unavailable(self, name): return ""
    def many(self, server): return False

    async def focus(self, server, tool):
        return (self.f.pop(0) if len(self.f) > 1 else self.f[0]) if tool in ("type", "key") else None

    def own_window(self, server, tool, args, focus=None): return danger.own_window(tool, args, PAGE, focus)
    def needs_ok(self, server, tool, args, focus=None): return danger.mcp(server, tool, args, PAGE, focus)

    async def call(self, name, args, see):
        self.sent.append(name)
        return "done", True, []


def _tools(tmp_path, monkeypatch, *focus):
    monkeypatch.setattr(tools, "AUTO_LOG", tmp_path / "auto.jsonl")
    ask = AsyncMock(return_value="yes")
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, ask)
    t.auto, t.mcp = (lambda: True), Desk(*(focus or (SETTINGS,)))
    return t, ask


def _call(t, tool, **args):
    return asyncio.run(t.run(f"mcp__desktop__{tool}", json.dumps(args)))


def test_here_runs_quiet_asks_away_refuses(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    t.mark_here()
    assert _call(t, "click", id=1).ok and not ask.called                # here: Settings > About just runs
    t.here_at = time.monotonic() - tools.HERE_FOR - 1                   # a quiet quarter of an hour: one card
    ask.return_value = "timeout"
    r = _call(t, "click", id=1)
    assert ask.call_count == 1 and r.status == "DENIED" and t.away
    assert "no terminal command" in r.text and "another way:" in r.text and "Find another way" not in r.text
    assert not _call(t, "app", name="Settings").ok and ask.call_count == 1   # away: refused, no more cards
    assert _call(t, "snapshot").ok                                      # looking is still free
    t.hands = time.monotonic() - 1                                      # past the first click's own echo
    t.mark_here()
    assert _call(t, "click", id=1).ok and ask.call_count == 1


def test_its_own_mouse_and_keyboard_do_not_count_as_him(tmp_path, monkeypatch):
    t, _ = _tools(tmp_path, monkeypatch)
    t.mark_here()
    before = t.here_at
    during = []

    async def call(name, args, see):
        t.mark_here()
        during.append(t.here_at)
        return "done", True, []
    t.mcp.call = call
    assert _call(t, "click", id=1).ok and during == [before]
    t.mark_here()                                                       # the click's own echo, right after
    assert t.here_at == before
    t.hands = time.monotonic() - 1
    t.mark_here()
    assert t.here_at > before


def test_a_subagent_never_drives_the_desktop(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    t.fence = lambda c: ""
    t.mark_here()
    assert not _call(t, "click", id=1).ok and not ask.called and not t.mcp.sent


def test_its_own_window_is_refused_even_with_approvals_skipped(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch, MINE)
    t.bypass = lambda: True
    r = _call(t, "type", text="y")
    assert r.status == "BLOCKED" and not t.mcp.sent and not ask.called


def test_an_allowed_enter_waits_for_the_focus_to_come_back(tmp_path, monkeypatch):
    # they press y in AUTOGOD's window, so the keyboard is there now: nothing is typed until the field has it again
    t, ask = _tools(tmp_path, monkeypatch, FOX, MINE, FOX)
    t.mark_here()
    r = _call(t, "key", keys="Return")
    assert not r.ok and "Click the field again" in r.text and not t.mcp.sent and ask.call_count == 1
    assert _call(t, "key", keys="Return").ok and ask.call_count == 1    # the same call runs once, unasked
    _call(t, "key", keys="Return")
    assert ask.call_count == 2


def test_the_log_names_no_button_or_app(tmp_path, monkeypatch):
    t, _ = _tools(tmp_path, monkeypatch, FOX)
    t.mark_here()
    _call(t, "click", id=3), _call(t, "key", keys="Return"), _call(t, "click", id=1)
    text = (tmp_path / "auto.jsonl").read_text()
    assert len(text.splitlines()) == 3
    for bit in ("account", "Firefox", "About", "Settings"):
        assert bit not in text


def test_the_model_never_sees_the_focus_tool():
    from autogod_code import mcp_link
    s = mcp_link.Server("desktop", {})
    assert not s.can_focus and "focus" in mcp_link.HIDDEN
    m = SimpleNamespace(servers={"desktop": s})
    assert asyncio.run(mcp_link.MCP.focus(m, "desktop", "type")) is None     # a server without it: danger asks


# -- several presses in one call -----------------------------------
class Pad(Desk):
    """A desktop server that shows one page after another: a press with look, or a snapshot, moves on to the next."""
    def __init__(self, *pages, fail=()):
        super().__init__(SETTINGS)
        self.pages, self.fail, self.args = list(pages), set(fail), []

    @property
    def page(self): return self.pages[0]

    def many(self, server): return True

    def in_front(self, server, app):
        from autogod_code import mcp_link
        return mcp_link.MCP.in_front(SimpleNamespace(servers={server: self}), server, app)

    def find(self, server, label):
        from autogod_code import mcp_link
        return mcp_link.MCP.find(SimpleNamespace(servers={server: self}), server, label)

    def own_window(self, server, tool, args, focus=None): return danger.own_window(tool, args, self.page, focus)
    def needs_ok(self, server, tool, args, focus=None): return danger.mcp(server, tool, args, self.page, focus)

    async def call(self, name, args, see=False):
        tool = name.rsplit("__", 1)[1]
        self.sent.append((tool, args.get("id")))
        self.args.append(args)
        if args.get("id") in self.fail:
            return "ERROR: element changed since the snapshot: take a new snapshot", False, []
        if (tool == "snapshot" or args.get("look", True)) and len(self.pages) > 1:
            self.pages.pop(0)
        return "ok\n" + self.page, True, []


def _pad(tmp_path, monkeypatch, *pages, **kw):
    t, ask = _tools(tmp_path, monkeypatch)
    monkeypatch.setattr(tools, "LABEL_WAITS", (0.0, 0.001, 0.001))
    t.mcp = Pad(*(pages or (PAGE,)), **kw)
    t.mark_here()
    return t, ask


CALC = "GNOME on Wayland. Open windows: x\nFocused: calc: Calculator\n-- in that window --\n" + "\n".join(
    f"[{i}] button {n!r}" for i, n in enumerate(("1", "2", "×", "="), 1))


def test_a_row_of_buttons_is_one_call_and_only_the_last_press_looks(tmp_path, monkeypatch):
    t, ask = _pad(tmp_path, monkeypatch, CALC)
    r = _call(t, "click", names=["1", "2", "*", "1", "2", "="])
    assert r.ok and not ask.called and "Pressed 6" in r.text
    assert t.mcp.sent == [("click", i) for i in (1, 2, 3, 1, 2, 4)]
    assert [a["look"] for a in t.mcp.args] == [False] * 5 + [True]
    assert _call(t, "click", ids=[1, 4]).ok and _call(t, "click", names='["1"]').ok


def test_every_press_in_a_list_meets_the_rules(tmp_path, monkeypatch):
    t, ask = _pad(tmp_path, monkeypatch)
    ask.return_value = "no"
    r = _call(t, "click", names=["About", "Delete account", "Files"])
    assert not r.ok and r.status == "DENIED" and ask.call_count == 1 and "Pressed so far: About" in r.text
    assert [s for s in t.mcp.sent if s[0] == "click"] == [("click", 1)]     # neither the delete nor what came after it
    ask.reset_mock()
    assert not _call(t, "click", ids=[1, 2]).ok and ask.call_count == 1     # by id: the same rules


def test_a_list_never_presses_in_its_own_window(tmp_path, monkeypatch):
    t, ask = _pad(tmp_path, monkeypatch, OWN)
    r = _call(t, "click", names=["About"])
    assert r.status == "BLOCKED" and not ask.called and ("click", 1) not in t.mcp.sent


def test_a_label_gets_a_moment_to_appear_then_it_stops(tmp_path, monkeypatch):
    later = PAGE.replace("'About'", "'Details'")
    t, _ = _pad(tmp_path, monkeypatch, PAGE, later)
    assert _call(t, "click", names=["Details"]).ok
    t, _ = _pad(tmp_path, monkeypatch)
    r = _call(t, "click", names=["About", "Nowhere", "Files"])
    assert not r.ok and "nothing on screen is called 'Nowhere'" in r.text and "Pressed so far: About" in r.text
    assert "[1] list item 'About'" in r.text and ("click", 10) not in t.mcp.sent    # it gets the screen, and no guess


def test_two_things_with_one_label_are_not_guessed_between(tmp_path, monkeypatch):
    t, _ = _pad(tmp_path, monkeypatch, CALC + "\n[5] button '1'")
    r = _call(t, "click", names=["1"])
    assert not r.ok and "use ids 1, 5" in r.text and not [s for s in t.mcp.sent if s[0] == "click"]


def test_a_click_brings_its_app_forward_first(tmp_path, monkeypatch):
    t, _ = _pad(tmp_path, monkeypatch, PAGE)
    assert _call(t, "click", app="settings", names=["About"]).ok and t.mcp.sent == [("click", 1)]
    t, _ = _pad(tmp_path, monkeypatch, PAGE, PAGE, CALC)
    t.mcp.pages = [PAGE, PAGE, CALC]
    assert _call(t, "click", app="Calculator", names=["1"]).ok
    assert t.mcp.sent == [("snapshot", None), ("app", None), ("click", 1)]


def test_a_number_that_is_gone_comes_back_with_the_screen(tmp_path, monkeypatch):
    t, _ = _pad(tmp_path, monkeypatch, fail={1})
    r = _call(t, "click", id=1)
    assert not r.ok and "changed since" in r.text and "[1] list item 'About'" in r.text


def test_opening_an_app_can_carry_the_presses(tmp_path, monkeypatch):
    t, ask = _pad(tmp_path, monkeypatch, PAGE, CALC)
    assert _call(t, "app", name="Calculator", press=["1", "="]).ok and not ask.called
    assert t.mcp.sent == [("app", None), ("click", 1), ("click", 4)] and "press" not in t.mcp.args[0]
    t.here_at, t.away = 0.0, True
    n = len(t.mcp.sent)
    assert not _call(t, "app", name="Calculator", press=["1"]).ok and len(t.mcp.sent) == n   # away: nothing at all


def test_bash_says_the_screen_is_not_its_job_only_beside_a_desktop():
    from types import SimpleNamespace as NS
    m = mcp_link.MCP({"desktop": {}}, Path("."))
    bash, read = ({"type": "function", "function": {"name": n, "description": "x"}} for n in ("bash", "read"))
    assert m.beside_bash([bash, read]) == [bash, read]
    m.servers["desktop"].session = object()
    m.servers["desktop"].tools = [NS(name="click", input_schema={"properties": {"names": {}}})]
    got = m.beside_bash([bash, read])
    assert got[0]["function"]["description"].startswith(mcp_link.NOT_ON_SCREEN) and got[1] == read
    assert bash["function"]["description"] == "x"


def test_a_button_that_is_only_a_picture_is_looked_at_first(tmp_path, monkeypatch):
    page = "Focused: Opera GX: Inbox - Opera\n-- in that window --\n[7] button '(no name)'\n"
    seen = {"shows": "archive"}

    async def sight(server, n):
        return seen["shows"]
    t, ask = _pad(tmp_path, monkeypatch, page)
    t.sight = sight
    monkeypatch.setattr(Pad, "page", property(lambda self: PagesOf(self.pages[0])), raising=True)
    press = lambda: asyncio.run(t.run("mcp__desktop__click", json.dumps({"why": "archive it", "id": 7})))      # noqa: E731
    assert press().ok and t.mcp.sent == [("click", 7)] and t.icons == {7: "archive"} and not ask.called
    ask.return_value = "no"
    seen["shows"] = "trash can"
    assert not press().ok and len(t.mcp.sent) == 1 and ask.called
    seen["shows"], asked, there = "", ask.call_count, {7: [0, 0, 20, 20], 8: [0, 30, 20, 20]}

    async def boxes(server, ids=None): return dict(there)
    t.mcp.boxes = boxes
    assert not press().ok and len(t.mcp.sent) == 1 and ask.call_count == asked + 1
    del there[7]                                                    # it left the screen: nothing to okay
    r = press()
    assert r.status == "FAILED" and "take a new snapshot" in r.text and ask.call_count == asked + 1


class PagesOf(str):
    """The page as a value, and as the call the tools make for it."""
    def __call__(self, server): return str(self)


def test_a_click_that_names_its_target_another_way():
    """{"target": "723"} ended their whole turn in voice mode, and they heard "the model cut out on me"."""
    assert tools._aimed({"target": "7"}) == {"id": 7} and tools._aimed({"target": "Buy now", "why": "x"}) == {"why": "x", "names": ["Buy now"]}
    assert tools._aimed({"target": "723", "target_y": "220"}) == {"x": 723, "y": 220} and tools._aimed({"element": 3}) == {"id": 3}
    assert tools._aimed({"id": 4, "name": "Send"}) == {"id": 4, "name": "Send"} and tools._aimed({"why": "x"}) == {"why": "x"}


@pytest.mark.parametrize("args, asks", [({"target": "7"}, True), ({"target": "Buy now"}, True), ({"target": "Delete account"}, True), ({"target": "About"}, False), ({"target": "1"}, False)])
def test_and_it_is_judged_as_what_it_presses(tmp_path, monkeypatch, args, asks):
    t, ask = _tools(tmp_path, monkeypatch)
    t.mark_here()
    t.glance, t.mcp.many = AsyncMock(return_value=""), lambda s: True
    seen = []
    t._presses = AsyncMock(side_effect=lambda name, server, a: seen.append(a) or tools.Result("done", True, "OK", "x"))
    asyncio.run(t.run("mcp__desktop__click", json.dumps(args)))          # taken apart: every press by itself, through the rules
    assert [a.get("names") or a.get("ids") for a in seen] == [[int(args["target"])] if args["target"].isdigit() else [args["target"]]]
    if args["target"].isdigit():
        t.mcp.many = lambda s: False
        r = _call(t, "click", **args)
        assert ask.called == asks and r.ok


def test_a_click_at_nothing_and_a_broken_tool_end_no_turn(tmp_path, monkeypatch):
    t, _ = _tools(tmp_path, monkeypatch)
    t.glance = AsyncMock(return_value="")
    r = _call(t, "click", why="x")
    assert r.status == "FAILED" and "names no target" in r.text
    t._mcp = AsyncMock(side_effect=KeyError("x"))
    r = _call(t, "click", id=1)
    assert r.status == "FAILED" and "broke inside AUTOGOD" in r.text


def test_a_remark_gets_two_lookups_and_no_more(tmp_path, monkeypatch):
    t = _tools(tmp_path, monkeypatch)
    t = t[0] if isinstance(t, tuple) else t
    t.heard("I dunno if that's the right file")
    t.few = 2
    said = [asyncio.run(t.run("list_directory", '{"path": "."}')) for _ in range(3)]
    assert "only made a remark" not in said[1].text and "only made a remark" in said[2].text and not said[2].ok
    t.heard("find it")
    assert t.few is None
