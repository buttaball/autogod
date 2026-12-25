"""Enter in the browser's find bar stopped a job with a card. The loosening beside the ways a page could try
to use it. And a link called Pay asks, wherever a page says it goes. All fakes: no screen, no keys."""
import json

import pytest
from test_desktop_holes import server  # noqa: F401 (a fixture)

from autogod_code import danger


def asks(why: str) -> bool:
    return bool(why) and danger.auto_call(why, here=True) == "no"


def screen(*lines):
    return "\n".join(["GNOME on Wayland. Open windows: Opera: Jobs - Opera", "Focused: Opera: Jobs - Opera",
                      "-- in that window --", *lines])


def click(page, n=1):
    return danger.mcp("desktop", "click", {"id": n}, page)


CONTENTS = ["[2] link 'What They Do' (in this page)", "[3] link 'Job Outlook' (in this page)"]


@pytest.mark.parametrize("line", ["[1] link 'Pay' (in this page)", "[1] further link 'Pay' (in this page)",
                                  "[1] link 'Pay' (focused, in this page)"])
def test_pay_asks_in_a_contents_list_too(line):
    assert asks(click(screen(line, *CONTENTS)))


class Doc:
    def __init__(self, uri, role="document web", parent=None):
        self.uri, self.role, self.parent = uri, role, parent

    def get_role_name(self):
        return self.role

    def get_parent(self):
        return self.parent

    def get_document_attributes(self):
        return {"URI": self.uri}


class Link:
    def __init__(self, to, doc):
        self.to, self.doc = to, doc

    def get_parent(self):
        return self.doc

    def get_hyperlink(self):
        return self

    def get_uri(self, i):
        return self.to


BAR = {"app": "Opera", "title": "Jobs - Opera", "role": "entry", "name": "Find", "bar": "", "findbar": "1"}


def key(focus, keys="Return"):
    return danger.mcp("desktop", "key", {"keys": keys}, screen(), focus)


@pytest.mark.parametrize("keys", ["Return", "enter", "shift+Return"])
def test_enter_in_the_find_bar_runs(keys):
    assert not asks(key(BAR, keys))


@pytest.mark.parametrize("change,keys", [
    ({"findbar": ""}, "Return"),                       # a website's box called Find
    ({"app": "Discord"}, "Return"),
    ({"role": "button", "name": "Buy now"}, "Return"),
    ({"role": "password text"}, "Return"),
    ({"name": "Password"}, "Return"),
    ({}, "ctrl+Return"),
    ({}, "Tab Return"),
    ({}, "Return Return")])
def test_enter_anywhere_else_still_asks(change, keys):
    assert asks(key({**BAR, **change}, keys))


def test_the_server_says_findbar_only_for_a_box_of_the_browsers_own(server):  # noqa: F811
    win, link = object(), Doc("", "link")
    own, site = Doc("", "entry"), Doc("", "entry", Doc("https://a.test/"))
    server._active = lambda: win
    server._focus_now = lambda: {"app": "Opera", "title": "Jobs", "role": "entry", "name": "", "bar": ""}
    found = lambda: json.loads(server.focus()).get("findbar")          # noqa: E731
    server._focused = lambda w: own
    assert not found()                                  # no ctrl+f
    server._find_in = win, link, server.time.monotonic()
    assert found()
    server._focused = lambda w: site                    # the page took ctrl+f and focused its message box
    assert not found()
    server._focused = lambda w: own
    server._find_in = win, own, server.time.monotonic()                # ctrl+f moved nothing
    assert not found()
    server._find_in = win, None, server.time.monotonic()               # nobody knows where it was
    assert not found()
    server._find_in = win, link, server.time.monotonic() - 60
    assert not found()
