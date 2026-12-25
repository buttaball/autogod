"""Click where you see: a 2560x1600 screenshot reaches the model shrunk to 1568x980, so the
model's x/y are picture pixels; AUTOGOD scales them back to the screen before the desktop server gets them."""
import asyncio
import base64
import io
import types

import pytest

from PIL import Image

from autogod_code import mcp_link
from autogod_code.mcp_link import MCP, to_screen


def _png(w, h):
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _mcp(tmp_path, w, h, sent):
    async def call_tool(tool, args):
        sent.append((tool, args))
        if tool == "screenshot":
            return types.SimpleNamespace(is_error=False, content=[
                types.SimpleNamespace(type="text", text="Coordinates are in full-resolution screen pixels."),
                types.SimpleNamespace(type="image", data=_png(w, h), mime_type="image/png")])
        return types.SimpleNamespace(is_error=False, content=[types.SimpleNamespace(type="text", text="ok")])

    m = MCP({"desktop": {"command": "x"}}, tmp_path)
    s = m.servers["desktop"]
    s.session = types.SimpleNamespace(call_tool=call_tool)
    s.tools = [types.SimpleNamespace(name="screenshot"), types.SimpleNamespace(name="click")]
    return m


def test_click_after_a_shrunk_screenshot_lands_on_the_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_link.danger, "mcp", lambda *a, **k: None)
    sent = []
    m = _mcp(tmp_path, 2560, 1600, sent)
    text, ok, pics = asyncio.run(m.call("mcp__desktop__screenshot", {}, see=True))
    assert ok and pics[0]["w"] == 1568 and pics[0]["ow"] == 2560
    assert "THIS picture's pixels" in text
    asyncio.run(m.call("mcp__desktop__click", {"x": 784, "y": 490, "why": "middle"}, see=True))
    assert sent[-1] == ("click", {"x": 1280, "y": 800})


def test_small_screen_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_link.danger, "mcp", lambda *a, **k: None)
    sent = []
    m = _mcp(tmp_path, 1280, 800, sent)
    text, _, _ = asyncio.run(m.call("mcp__desktop__screenshot", {}, see=True))
    assert "THIS picture" not in text
    asyncio.run(m.call("mcp__desktop__click", {"x": 10, "y": 20}, see=True))
    assert sent[-1] == ("click", {"x": 10, "y": 20})


def test_windows_mcp_locs_scale_and_labels_stay():
    k = (2.0, 2.0)
    assert to_screen({"loc": [5, 6], "from_loc": "OK", "locs": [[1, 2]], "x": True}, k) == \
        {"loc": [10, 12], "from_loc": "OK", "locs": [[2, 4]], "x": True}


def test_a_click_on_a_spot_is_a_click_on_what_is_there(tmp_path, monkeypatch):
    m = _mcp(tmp_path, 2560, 1600, [])
    m.servers["desktop"].scale = (2.0, 2.0)

    async def boxes(server, ids=None, pixels=False):
        return {3: [0, 0, 2000, 1500], 7: [100, 100, 300, 40], 8: [110, 105, 20, 20]}
    monkeypatch.setattr(m, "boxes", boxes)
    at = lambda **a: asyncio.run(m.at_the_spot("desktop", a))          # noqa: E731
    assert at(x=100, y=60, why="the row") == {"id": 7, "why": "the row"}
    assert at(x=58, y=56) == {"id": 8}, "the smallest thing there"
    assert at(x=700, y=700) == {"x": 700, "y": 700}, "a whole pane is nothing to press"
    assert at(id=4) == {"id": 4}


def _boxes(tmp_path, sent, scale):
    async def call_tool(tool, args):
        sent.append((tool, args))
        if tool == "screenshot":
            return types.SimpleNamespace(is_error=False, content=[types.SimpleNamespace(type="image", data=_png(1000, 500), mime_type="image/png")])
        k = scale if args.get("pixels") else 1
        return types.SimpleNamespace(is_error=False, content=[types.SimpleNamespace(type="text", text='{"7": [%d, %d, %d, %d]}' % (100 * k, 100 * k, 40 * k, 40 * k))])
    m = MCP({"desktop": {"command": "x"}}, tmp_path)
    m.servers["desktop"].session, m.servers["desktop"].can_focus = types.SimpleNamespace(call_tool=call_tool), True
    return m


def test_the_picture_of_a_button_is_cut_out_of_a_scaled_screen(tmp_path):
    sent = []
    m = _boxes(tmp_path, sent, 2)
    png = asyncio.run(m.picture("desktop", 7))
    assert Image.open(io.BytesIO(png)).size == (184, 184), "80 pixels and a rim of 6, twice as big"
    assert ("boxes", {"ids": [7], "pixels": True}) in sent


@pytest.mark.parametrize("name, asks", [("archive", False), ("reply", True), ("trash can", True), ("send", True), ("menu", False)])
def test_a_nameless_button_is_judged_by_what_its_picture_shows(name, asks):
    assert bool(mcp_link.danger.seen_as(name, "Focused: Opera: Inbox\n[7] button '(no name)'\n")) == asks
