"""Fixes from the spoken exam's misses. The desktop, the card and the model are fakes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

from test_desktop_holes import Node, server  # noqa: F401 (server is a fixture)

from autogod_code import hands
from autogod_code.ui import lane

C = hands.Cmd


class NoBoss:
    """None of their other agents is meant."""
    async def take(self, text):
        return False


def typing(ran=(), done=(), fresh=False, focus=("push button", "text")):
    """A lane typing a word after those commands. focus: what has the keyboard, look by look."""
    seen, sent = [*focus], []

    async def where(server, tool):
        role = seen.pop(0) if len(seen) > 1 else seen[0]
        sent.append(f"focus {role}")
        return {"role": role}

    async def tool(server, name, args):
        sent.append(name)
        return NS(ok=True, text="", status="OK")

    async def held():
        pass
    me = lane.Lane.__new__(lane.Lane)
    me.app = NS(agent=NS(tools=NS(mcp=NS(focus=where))))
    me.ran, me.done, me.fresh, me.began, me._tool, me._held = list(ran), list(done), fresh, 0.0, tool, held
    asyncio.run(me._run("desktop", C("type", "game jam"), ""))
    return sent


@pytest.mark.parametrize("ran,done", [
    ([C("press", "ctrl+shift+n")], []), ([C("press", "ctrl+t")], []), ([C("press", "enter")], []), ([C("press", "f2")], []),
    ([C("open", "Text Editor")], []), ([], ["opened Text Editor"]), ([C("click", "", 3)], []),
])
def test_what_is_typed_waits_for_its_box(ran, done):
    assert typing(ran, done) == ["focus push button", "focus text", "type"]


def test_a_box_that_is_there_costs_one_look():
    assert typing([C("press", "ctrl+t")], focus=("entry",)) == ["focus entry", "type"]


@pytest.mark.parametrize("ran,done,fresh", [
    ([C("press", "tab")], [], False), ([C("type", "12"), C("press", "enter")], [], False), ([C("scroll", "down", 1)], [], False),
    ([C("open", "Opera GX")], [], True), ([], [], False), ([], ["pressed About"], False),
])
def test_no_wait_where_no_box_is_coming(ran, done, fresh):
    assert typing(ran, done, fresh) == ["type"]


@pytest.mark.parametrize("typed,value,flag", [
    ("3", None, " (value 3)"), ("", None, " (empty)"), (None, 5.0, " (value 5)"), ("4') [9] button 'x", None, " (value 4 9 button x)"),
    (None, None, ""),
])
def test_a_number_box_says_what_is_in_it(server, typed, value, flag):       # noqa: F811
    box = Node("spin button", "Quantity")
    box.get_value_iface = lambda: None if value is None else box
    if typed is not None:
        box.get_text_iface = lambda: box
    at = NS(Text=NS(get_character_count=lambda a: len(typed), get_text=lambda a, i, j: typed[i:j]),
            Value=NS(get_current_value=lambda a: value))
    server.show("gnome-clocks", "Clocks", box)
    server._atspi = NS(get_desktop=server._atspi.get_desktop, **vars(at))
    page = server.snapshot()
    assert f"spin button 'Quantity'{flag}\n" in page + "\n"
    n = next(iter(server._elems))
    assert hands.labels(page)[n] == "Quantity"                              # the name the rules and the hands read is as it was


TABS = """GNOME on Wayland. Open windows: Opera GX: Google Maps - Opera
Focused: Opera GX: Google Maps - Opera
-- in that window --
[4] page tab 'Google Maps' (selected)
[5] page tab 'Inbox (3) - Mail'
[6] page tab 'Account settings · Shop'
    (the web page starts here)
[9] page tab 'Calculator'"""


@pytest.mark.parametrize("app,said,found", [
    ("Maps", "open maps", [("tab", "4")]), ("Maps", "go to maps", [("tab", "4")]),
    ("Maps", "open the maps app", []), ("Maps", "open a new maps", []), ("Maps", "launch maps", []),
    ("Settings", "open settings", []),                 # "Account settings" is not the Settings app
    ("Calculator", "open calculator", []),             # a tab strip of the page's own is not their tabs
    ("Files", "open files", []),
])
def test_what_is_open_comes_before_a_new_one(monkeypatch, app, said, found):
    monkeypatch.setattr(lane.instant, "browser", lambda: "Opera GX")
    assert [x[:2] for x in lane.already_open(app, said, TABS)] == found


@pytest.mark.parametrize("windows,found", [
    ("Opera GX: Google Maps - Opera", [("window", "Opera GX")]),
    ("org.gnome.Maps: Maps; Opera GX: Google Maps - Opera", []),       # the app is up: opening it brings it forward
    ("gnome-text-editor: maps - Text Editor", [("window", "gnome-text-editor")]),
    ("Opera GX: Example Domain - Opera", []),
])
def test_a_window_behind_counts_too(monkeypatch, windows, found):
    monkeypatch.setattr(lane.instant, "browser", lambda: "Opera GX")
    page = f"GNOME on Wayland. Open windows: {windows}\nFocused: ptyxis: shell"
    assert [x[:2] for x in lane.already_open("Maps", "open maps", page)] == found


def test_the_tab_is_pressed_and_no_app_started(monkeypatch):
    monkeypatch.setattr(lane.instant, "browser", lambda: "Opera GX")
    monkeypatch.setattr(lane.instant, "apps", lambda *a: {"maps": ("Maps", set())})
    page, sent, said = TABS.replace("' (selected)", "'"), [], []
    me = lane.Lane.__new__(lane.Lane)

    async def tool(server, name, args):
        sent.append((name, args.get("id", args.get("name"))))
        return NS(ok=True, text="", status="OK")

    async def see(server, fresh=0.0):
        return page
    me.look, me.done, me.jobs, me.opened, me._tool, me._see = (0.0, page), [], [], set(), tool, see
    me._finish = lambda text, out, **k: said.append(out)
    assert asyncio.run(me._named("open maps", "desktop")) is True
    assert sent == [("click", 4)] and said == ["Pressed Google Maps."]


ERROR = """GNOME on Wayland. Open windows: Opera GX: Sign-in failed - Opera
Focused: Opera GX: Sign-in failed - Opera
-- in that window --
    (the web page starts here)
    Wrong email or password. Try again.
[27] button 'Log in' (focused)"""
BETWEEN = "GNOME on Wayland. Open windows: Opera GX: (untitled)\nFocused: nothing (the desktop or a GNOME menu)"


@pytest.mark.parametrize("said,old", [("What happened?", BETWEEN), ("what happened", ERROR.replace("Wrong", "Right"))])
def test_what_happened_is_judged_on_a_fresh_look(said, old):
    """The last look was taken between two pages: the question went to the big model, which searched their files."""
    seen = []

    async def see(server, fresh=99.0):
        seen.append(fresh)
        me.look = (0.0, ERROR)
        return ERROR

    async def at_once(text, server):
        return False

    async def hands_(text, server, sure, asked):
        seen.append(("asked", asked))
        return True
    me = lane.Lane.__new__(lane.Lane)
    me.pending, me.done, me.look, me.start, me.numbers, me.talk, me.jobs, me.warm = None, [], (0.0, old), (0.0, ""), {}, None, [], False
    me.app, me.server, me._see, me._at_once, me._hands = NS(busy=False), (lambda: "desktop"), see, at_once, hands_
    me._hands_seat = lambda: ("seat", "qwen")
    me.boss = NoBoss()
    assert asyncio.run(me._do(said)) is True
    assert seen == [0.0, ("asked", True)]


def test_why_a_sentence_left_the_hands_is_kept_for_the_exam():
    me = lane.Lane.__new__(lane.Lane)
    me.pending, me.done, me.look, me.start, me.talk, me.warm, me.jobs = None, [], (0.0, BETWEEN), (0.0, ""), None, False, []
    me.app, me.server, me.forget, me._named = NS(busy=True), (lambda: ""), (lambda: None), None
    me.boss = NoBoss()
    assert asyncio.run(me._do("write me a poem about autumn")) is False and me.why_passed == "no desktop server"
    me.off_until, me.ask_failed = float("inf"), "ReadTimeout"
    assert "failed request (ReadTimeout)" in me._no_seat()
