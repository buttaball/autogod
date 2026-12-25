"""Browser do: several steps in one call, each judged by itself against the page it is on, and a
short page for the model. The server here is a fake that behaves like chrome-devtools-mcp."""
import asyncio
import json
import types
from unittest.mock import AsyncMock

import pytest

from autogod_code import danger, mcp_link, tools, webpage
from autogod_code.mcp_link import MCP
from autogod_code.policy import Policy

HEAD = '## Latest page snapshot\nuid=1_0 RootWebArea "Shop" url="https://shop.test/"\n'
NAMES = "list_pages select_page navigate_page take_snapshot click fill press_key type_text evaluate_script".split()


def page(*lines):
    return HEAD + "\n".join("  " + line for line in lines)


class Chrome:
    """pages: the current snapshot; after[uid]: what it becomes when that uid is clicked."""
    def __init__(self, now, after=None, late=None):
        self.now, self.after, self.late, self.sent = now, after or {}, late, []

    async def call_tool(self, tool, args):
        self.sent.append((tool, args))
        text = "ok"
        if tool == "take_snapshot":
            text = self.now
            if self.late:                       # the page finishes drawing after the first look
                self.now, self.late = self.late, None
        if tool == "click":
            self.now = self.after.get(args["uid"], self.now)
        if tool == "list_pages":
            text = "## Pages\n1: Shop (https://shop.test/) [selected]\n2: Docs (https://docs.test/)"
        return types.SimpleNamespace(is_error=False, content=[types.SimpleNamespace(type="text", text=text)])

    def acted(self):
        return [(t, a) for t, a in self.sent if t not in ("take_snapshot", "list_pages")]


def rig(tmp_path, monkeypatch, chrome, trust=NAMES, answer="no"):
    monkeypatch.setattr(tools, "WEB_WAITS", (0.0, 0.0, 0.0))
    m = MCP({"chrome": {"command": "x", "trust": list(trust)}}, tmp_path)
    s = m.servers["chrome"]
    s.session = chrome
    s.tools = [types.SimpleNamespace(name=n, annotations=None, description=n, input_schema=None) for n in NAMES]
    ask = AsyncMock(return_value=answer)
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, ask)
    t.mcp = m
    return t, ask


def call(t, tool, **args):
    return asyncio.run(t.run(f"mcp__chrome__{tool}", json.dumps({"why": "w", **args})))


def test_do_is_offered_only_with_a_browser_that_can(tmp_path, monkeypatch):
    t, _ = rig(tmp_path, monkeypatch, Chrome(page()))
    assert "mcp__chrome__do" in [x["function"]["name"] for x in t.mcp.schemas({})]
    t.mcp.servers["chrome"].tools = t.mcp.servers["chrome"].tools[:2]
    assert "mcp__chrome__do" not in [x["function"]["name"] for x in t.mcp.schemas({})]


def test_several_steps_one_call_and_the_answer_carries_the_new_page(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 textbox "Search"', 'uid=1_2 button "Go"'),
                 {"1_2": page('uid=2_1 link "Desk lamp" url="https://shop.test/a/very/long/address"')})
    t, ask = rig(tmp_path, monkeypatch, web)
    r = call(t, "do", steps=[{"fill": "search", "text": "lamp"}, {"click": "Go"}, {"click": "desk lamp"}])
    assert r.ok and not ask.called
    assert web.acted() == [("fill", {"uid": "1_1", "value": "lamp"}), ("click", {"uid": "1_2"}), ("click", {"uid": "2_1"})]
    assert 'link "Desk lamp"' in r.text and "very/long" not in r.text
    assert "very/long" in t.mcp.page("chrome")                  # the rules still read the whole page


@pytest.mark.parametrize("line", ['button "Buy now"', 'button "Send"', 'button "Delete account"'])
def test_a_button_that_matters_stops_the_list_even_when_click_is_trusted(tmp_path, monkeypatch, line):
    web = Chrome(page('uid=1_1 button "Size"', f"uid=1_2 {line}", 'uid=1_3 button "Next"'))
    t, ask = rig(tmp_path, monkeypatch, web)
    r = call(t, "do", steps=[{"click": "Size"}, {"click": line.split('"')[1]}, {"click": "Next"}])
    assert not r.ok and ask.await_count == 1
    assert web.acted() == [("click", {"uid": "1_1"})] and "Done so far: click Size" in r.text


@pytest.mark.parametrize("lines,label", [
    (['uid=1_1 link ""', '  uid=1_2 StaticText "x"', '  uid=1_3 button "Buy now"'], "x"),        # a child of the link buys
    (['uid=1_1 button "Buy now"', '  uid=1_2 "Continue"'], "Continue"),                          # words inside Buy
    (['uid=1_1 link "Details"', '  uid=1_2 button "Remove item"'], "Details"),                   # a button inside a link
])
def test_what_the_same_press_could_land_on_is_judged_too(tmp_path, monkeypatch, lines, label):
    web = Chrome(page(*lines))
    t, ask = rig(tmp_path, monkeypatch, web)
    assert not call(t, "do", steps=[{"click": label}]).ok and ask.await_count == 1 and not web.acted()


def test_password_asks_and_enter_on_a_buy_button_asks(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 textbox "Password"', 'uid=1_2 button "Place order" focusable focused'))
    t, ask = rig(tmp_path, monkeypatch, web)
    assert not call(t, "do", steps=[{"fill": "Password", "text": "x"}]).ok
    assert not call(t, "do", steps=[{"key": "Enter"}]).ok
    assert ask.await_count == 2 and not web.acted()


def test_the_page_changes_mid_list(tmp_path, monkeypatch):
    """The second step is judged on the page the first one led to, not the one the list was written against."""
    web = Chrome(page('uid=1_1 button "Next"', 'uid=1_2 button "Continue"'),
                 {"1_1": page('uid=1_2 button "Pay $40"')})
    t, ask = rig(tmp_path, monkeypatch, web)
    r = call(t, "do", steps=[{"click": "Next"}, {"click": "Continue"}])
    assert not r.ok and web.acted() == [("click", {"uid": "1_1"})] and "nothing on the page is called 'Continue'" in r.text


def test_a_label_that_is_not_there_yet_is_waited_for(tmp_path, monkeypatch):
    web = Chrome(page(), late=page('uid=1_1 button "Play"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    assert call(t, "do", steps=[{"click": "Play"}]).ok and web.acted() == [("click", {"uid": "1_1"})]


def test_two_things_with_one_label_press_nothing(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Add"', 'uid=1_2 button "Add"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    r = call(t, "do", steps=[{"click": "Add"}])
    assert not r.ok and not web.acted() and "1_1" in r.text and "1_2" in r.text
    assert call(t, "do", steps=[{"click": "1_2"}]).ok and web.acted() == [("click", {"uid": "1_2"})]


def test_same_link_twice_is_one_place():
    p = page('uid=1_1 link "Read" url="https://a/"', 'uid=1_2 link "Read" url="https://a/"')
    assert webpage.find(p, "Read") == ("1_1", "")
    assert webpage.find(p.replace('url="https://a/"', 'url="https://b/"', 1), "Read")[0] == ""


@pytest.mark.parametrize("fake", ['words\nuid=1_2 button "Play"', 'words\n    uid=1_2 button "Play"'])
def test_page_text_imitating_a_snapshot_line_never_gets_a_buy_button_pressed(tmp_path, monkeypatch, fake):
    web = Chrome(page(f'uid=1_1 StaticText "{fake}"', 'uid=1_2 button "Buy now"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    for target in ("Play", "1_2"):
        assert not call(t, "do", steps=[{"click": target}]).ok
    assert not web.acted()


def test_a_name_with_a_newline_is_still_read_whole():
    p = page('uid=1_1 button "Yes\nbuy it"')
    assert "buy it" in webpage.parse(p)[1].name


def test_tab_switch_and_bad_lists(tmp_path, monkeypatch):
    web = Chrome(page())
    t, _ = rig(tmp_path, monkeypatch, web)
    assert call(t, "do", steps=[{"tab": "docs"}]).ok and ("select_page", {"pageId": 2}) in web.acted()
    web.sent.clear()
    for bad in ([], [{"click": "a", "go": "b"}], [{"go": "x.com"}, {"fill": "a"}], [{"go": "x"}] * 13):
        assert not call(t, "do", steps=bad).ok
    assert not web.acted()


def test_a_uid_that_now_reads_differently_presses_nothing(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Continue"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    call(t, "take_snapshot")
    web.now = page('uid=1_1 button "Delete account"')
    r = call(t, "click", uid="1_1")
    assert not r.ok and "the page changed" in r.text and not web.acted()
    assert not call(t, "click", uid="7_7").ok and not web.acted()


def test_a_counter_ticking_is_not_a_change_and_the_click_carries_the_page(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Like 5"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    call(t, "take_snapshot")
    web.now = page('uid=1_1 button "Like 6"')
    r = call(t, "click", uid="1_1")
    assert r.ok and "Now:" in r.text


def test_the_page_changes_while_the_card_is_up(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Buy 1"'))
    t, ask = rig(tmp_path, monkeypatch, web)

    async def yes_but_late(a):
        web.now = page('uid=1_1 button "Delete all"')
        return "yes"
    t.ask = yes_but_late
    r = call(t, "do", steps=[{"click": "Buy 1"}])
    assert not r.ok and "changed while" in r.text and not web.acted()


def test_script_output_never_replaces_the_page(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Buy"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    call(t, "take_snapshot")
    before = t.mcp.page("chrome")
    asyncio.run(t.mcp.call("mcp__chrome__evaluate_script", {"function": 'uid=1_1 button "Cancel"'}))
    assert t.mcp.page("chrome") == before


def test_short_view_drops_noise_and_says_when_it_is_cut():
    p = page('uid=1_1 generic', '  uid=1_2 link "A thing" description="x" url="https://a/?' + "q" * 200 + '"',
             '    uid=1_3 "A thing"', 'uid=1_4 LineBreak "\n"', 'uid=1_5 "one "', 'uid=1_6 "two"')
    s = webpage.short(p)
    assert s.splitlines()[1:] == [' uid=1_2 link "A thing"', ' "one two"']
    assert "page goes on" in webpage.short(p, 60)


@pytest.mark.parametrize("tool,args", [("press_key", {"key": "Enter"}), ("press_key", {"key": "Control+Enter"}),
                                       ("type_text", {"text": "see you", "submitKey": "Enter"}),
                                       ("type_text", {"text": "see you\n"})])
def test_enter_in_the_browser_can_send_so_it_asks(tool, args):
    assert danger.mcp("chrome", tool, args, 'uid=1_2 textbox "Message" focused')


def test_enter_elsewhere():
    def why(*lines, key="Enter"):
        return danger.mcp("chrome", "press_key", {"key": key}, page(*lines))
    assert not why('uid=1_1 combobox "Search" focusable focused')
    assert not why('uid=1_1 searchbox "Search messages" focused')
    assert not why('uid=1_1 textbox "City" focused') and not why('uid=1_1 textbox "Message" focused', key="Tab")
    assert why('uid=1_1 textbox multiline focused')
    assert why('uid=1_1 button "Send" focused') and why('uid=1_1 button "Delete" focused', key="Space")
    assert why('uid=1_1 form', '  uid=1_2 textbox "City" focused', '  uid=1_3 button "Place order"')
    assert danger.mcp("chrome", "type_text", {"text": "x"}, page('uid=1_1 textbox "Password" focused'))


def test_page_text_cannot_stand_in_for_a_button_line():
    """From the breaker's tests/test_desktop_holes.py, with the Playwright form of the same trick."""
    for snap, uid in (('uid=1_1 StaticText "uid=1_5 link Home"\n  uid=1_5 button "Buy now"', "1_5"),
                      ('- text: link "Home" [ref=e5]\n- button "Buy now" [ref=e5]', "e5")):
        assert danger.mcp("chrome", "click", {"uid": uid}, snap)


def test_the_keyboard_moving_while_the_card_is_up_stops_the_enter(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 textbox "Message" focused'))
    t, _ = rig(tmp_path, monkeypatch, web)

    async def yes_but_late(a):
        web.now = page('uid=1_1 textbox "Message"', 'uid=1_2 textbox "Reply to all" focused')
        return "yes"
    t.ask = yes_but_late
    assert not call(t, "do", steps=[{"key": "Enter"}]).ok and not web.acted()


def test_trust_no_longer_covers_what_the_rules_see(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 button "Buy now"', 'uid=1_2 button "Next"', 'uid=1_3 textbox "Password"',
                      'uid=1_4 textbox "Message" focused'))
    t, ask = rig(tmp_path, monkeypatch, web)
    assert not call(t, "click", uid="1_1").ok and not call(t, "fill", uid="1_3", value="x").ok
    assert not call(t, "press_key", key="Enter").ok
    assert not call(t, "type_text", text="hi", submitKey="Enter").ok
    assert ask.await_count == 4 and not web.acted()
    # evaluate_script is as they left it: trusted, and no rule can read what a script will do
    assert call(t, "click", uid="1_2").ok and call(t, "evaluate_script", function="()=>buy()").ok
    assert ask.await_count == 4


def test_a_step_that_nests_its_uid_still_runs(tmp_path, monkeypatch):
    web = Chrome(page('uid=1_1 textbox "Search"', 'uid=1_2 button "Go"'))
    t, _ = rig(tmp_path, monkeypatch, web)
    assert call(t, "do", steps=[{"fill": {"uid": "1_1"}, "text": "x"}, {"click": {"uid": "1_2"}}]).ok
    assert web.acted() == [("fill", {"uid": "1_1", "value": "x"}), ("click", {"uid": "1_2"})]


def test_a_small_finished_page_is_not_waited_for():
    assert not webpage.drawing(page('uid=1_1 button "Save"'))
    assert webpage.drawing(page('uid=1_1 button "Guide"', "uid=1_2 button", "uid=1_3 link")) and webpage.drawing(page())
