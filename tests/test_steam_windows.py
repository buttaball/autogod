"""Steam's nameless windows, rows with a button in them, dropdowns, and closing only what they named. All fakes."""
from types import SimpleNamespace

import pytest
from test_desktop_holes import Node, server  # noqa: F401 (a fixture)

from autogod_code import danger, hands

C = hands.Cmd


class Doc(Node):
    def __init__(self, name, uri, w, h, *kids):
        super().__init__("document web", name, kids)
        self.uri, self.size = uri, (w, h)

    def get_document_attributes(self): return {"URI": self.uri}
    def get_extents(self, how): return SimpleNamespace(x=0, y=0, width=self.size[0], height=self.size[1])


def frame(doc, w, h):
    f = Node("frame", "", [doc], ("showing",))
    f.get_extents = lambda how: SimpleNamespace(x=0, y=0, width=w, height=h)
    return f


@pytest.fixture
def steam(server):  # noqa: F811
    own, shop = "https://steamloopback.host/index.html", "https://store.steampowered.com/"
    main = frame(Doc("Steam", own, 3900, 2300, Node("push button", "LIBRARY")), 1920, 1156)
    page = frame(Doc("Welcome", shop, 3900, 2000, Node("push button", "Browse")), 1920, 1014)
    offers = frame(Doc("Special Offers", own, 700, 800, Node("push button", "Close")), 706, 830)
    empty = frame(Doc("", "", 200, 200), 238, 233)
    server._atspi = SimpleNamespace(CoordType=SimpleNamespace(WINDOW=1, SCREEN=0), get_desktop=lambda i: Node(
        "desktop", kids=[Node("application", "Steam", [main, page, offers, empty])]))
    server.main, server.page, server.offers = main, page, offers
    return server


def test_steams_pages_are_in_its_window_and_x_says_which_is_in_front(steam):
    steam._x_front = lambda: ("steam", "Steam")
    assert [(w[1], w[3]) for w in steam._windows()] == [("Steam", True), ("Special Offers", False)]
    got = steam.snapshot()
    assert "'LIBRARY'" in got and "'Browse'" in got and "'Close'" not in got
    steam._x_front = lambda: ("steam", "Special Offers")
    assert "'Close'" in steam.snapshot()


def test_steam_behind_another_app_is_not_in_front(steam):
    steam._x_front = lambda: ("", "")
    assert not any(w[3] for w in steam._windows())


def test_a_row_that_does_nothing_shows_the_button_in_it(server):  # noqa: F811
    row = Node("list item", "", [Node("label", "00 ∶ 05 ∶ 00"), Node("push button", "Pause")])
    server.show("org.gnome.clocks", "Clocks", row)
    assert "button 'Pause'" in server._page and "list item" not in server._page


def test_a_running_time_is_the_same_thing(server):  # noqa: F811
    same = lambda a, b: server._CLOCK.sub("0:0", a) == server._CLOCK.sub("0:0", b)      # noqa: E731
    assert same("00 ∶ 05 ∶ 01 · Pause", "00 ∶ 04 ∶ 59 · Pause") and same("1:02 of 3:40", "1:03 of 3:40")
    assert not same("Pay $5", "Pay $500") and not same("7", "8")


@pytest.mark.parametrize("said,app,kept", [
    ("close this popup", "gnome-control-center", False), ("close it", "Spotify", False), ("close spotify", "Spotify", True),
    ("close settings", "gnome-control-center", True), ("close the calculator", "Calculator", True)])
def test_only_an_app_he_named_is_closed(said, app, kept):
    got = hands.checked([C("window", f"close {app}")], said, "Focused: nothing (the desktop or a GNOME menu)")
    assert (got[0].kind == "window") is kept


def test_enter_in_steams_search_runs_and_in_its_chat_asks():
    page = "Focused: Steam: Steam"
    key = lambda name: danger.mcp("desktop", "key", {"keys": "enter"}, page, {"app": "Steam", "title": "Steam", "role": "entry",      # noqa: E731
                                                                              "name": name, "bar": ""})
    assert danger.auto_call(key("Search the store"), here=True) == "yes" or not key("Search the store")
    assert danger.auto_call(key("Write a message"), here=True) == "no"


def test_windows_go_where_he_says():
    page = "Focused: org.gnome.clocks: Clocks"
    assert hands.at_once("move this window to desktop three", page, "Opera") == [C("desktop", "window 3")]
    assert hands.at_once("snap this window to the left", page, "Opera") == [C("press", "super+left")]
    assert hands.at_once("take a screenshot", page, "Opera") == [C("press", "shift+printscreen")]
    assert hands.at_once("go to the left", page, "Opera") is None
    assert hands.for_the_screen("take a screenshot") and hands.for_the_screen("screenshot this")
    assert not hands.for_the_screen("what is a screenshot")


def test_what_is_about_this_screen_and_what_is_not():
    page = "Focused: Opera: x - Opera\n-- in that window --\n[1] link 'Star (1.1k)'\n[2] list item 'Trash'\n[3] button 'Feedback'"
    for said in ("star this repo", "what's in the trash", "no thanks on that feedback thing", "what's the answer on there",
                 "for first name put Sam", "it's too big, shrink it a bit"):
        assert hands.for_the_screen(said, page=page), said
    for said in ("what's in the config", "what's going on in the world", "fix the bug in the login code", "no thanks",
                 "what's the best way to learn rust", "push the repo", "what is a star", "commit this"):
        assert not hands.for_the_screen(said, page=page), said


def test_an_app_already_in_front_is_not_opened_again():
    page = "Focused: Opera GX: YouTube - Opera\n[1] link 'x'"
    got = hands.checked([C("open", "Opera GX"), C("press", "ctrl+t"), C("type", "reddit.com"), C("press", "enter")], "go to reddit dot com", page)
    assert [c.kind for c in got] == ["press", "type", "press"]
    assert hands.called_off("scroll down, nah, I can see it already") and not hands.called_off("no i have it on the other tab, go there")
