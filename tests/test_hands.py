"""The fast hands of /voice: the commands, the screen they read, and the loop with a fake card."""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest
from test_desktop_holes import server  # noqa: F401 (a fixture)
from test_duplex import world  # noqa: F401 (a fixture)
from test_instant_lane import HIM, Desktop, _chat, lane  # noqa: F401 (lane is a fixture)

from autogod_code import convo, danger, hands
from autogod_code.hands import Cmd
from autogod_code.llm import SeatState


@pytest.mark.parametrize("line,cmd", [
    ("click 46", Cmd("click", "", 46)), ("press Ctrl + Page_Down", Cmd("press", "ctrl+pgdn")), ("press ctrl+plus", Cmd("press", "ctrl+=")),
    ('type "youtube.com"', Cmd("type", "youtube.com")), ("scroll down little", Cmd("scroll", "down", 3)),
    ("open Opera GX: YouTube - Opera", Cmd("open", "Opera GX")), ("close", Cmd("window", "close")), ("desktop 5", Cmd("desktop", "5")),
    ("media pause spotify", Cmd("media", "pause spotify")), ("volume 40", Cmd("volume", "40")), ("look the results", Cmd("look", "the results")),
    ("I will click it", None), ("press", None), ("rm -rf /", None)])
def test_commands(line, cmd):
    assert hands.parse(line) == cmd


def test_an_answer_with_a_line_it_cannot_read_is_no_answer():
    assert hands.read('{"do": ["click 4", "type cats"]}') == [Cmd("click", "", 4), Cmd("type", "cats")]
    assert hands.read('{"do": [{"command": "click 4", "index": 4}]}') == [Cmd("click", "", 4)]
    for bad in ("", "sure!", '{"do": []}', '{"do": ["click 4", "dance"]}', '{"do": "click 4"}', '["click 4"]'):
        assert hands.read(bad) is None


TUBE = """GNOME on Wayland. Open windows: Opera GX: YouTube - Opera; Opera GX: (untitled)
Focused: Opera GX: YouTube - Opera
Its app: Opera GX
-- in that window --
[3] page tab 'YouTube' (selected)
[8] entry "Address bar = ''"
[9] entry "Address field = 'https://www.youtube.com'"
[46] link 'How to Tie a Tie'
[47] section 'How to Tie a Tie'
    96M
    .
[49] button 'Subscribe'
-- GNOME (top bar, dock, open menus) --
[60] menu 'System'
[61] button 'Files'
click id=N presses an element"""


def test_the_screen_is_only_what_helps():
    s = hands.screen(TUBE)
    assert "46 How to Tie a Tie" in s and "Its address: https://www.youtube.com" in s and "96M" in s
    assert "terminal" not in hands.screen(TUBE.replace("[49] button", "[49] terminal"))
    assert not any(x in s for x in ("Address bar", "47 ", "60 ", "Files", "(untitled)", "click id"))


def test_the_conversation_is_only_added_to_and_a_change_is_all_it_reads_again():
    t = hands.Talk("Opera GX", "comet")
    first = [dict(m) for m in t.put(TUBE)]
    t.got('{"do":["type something it made up"]}')
    assert t.messages[-1]["content"] == '{"do":["wait"]}', "nobody said anything"
    second = t.put(TUBE, "play the", half=True)
    assert second[:2] == first and "On the screen" not in second[-1]["content"], "nothing changed, nothing sent"
    t.got("a")
    assert t.put(TUBE, "play the second", half=True)[-1]["content"] == 'Nothing was done yet. So far: "play the second"', \
        "it typed only what was new since the last half"
    t.got("a")
    assert t.put(TUBE, "play the second one")[-1]["content"] == 'Nothing was done yet. They said: "play the second one"'
    t.got("b")
    now = TUBE.replace("[49] button 'Subscribe'", "[70] button 'Subscribed'")
    t.said = ""
    t.tell("They called that off.")
    last = t.put(now, "like it")[-1]["content"]
    assert last.startswith("They called that off.") and "Gone: 49" in last and "70 button: Subscribed" in last
    assert "How to Tie" not in last and 'They said: "like it"' in last
    assert "On the screen now" in hands.change(TUBE, "Focused: Files: Home\n[90] button 'New Folder'")


def test_its_known_slips_are_put_right():
    go = lambda said, *lines: hands.checked([hands.parse(x) for x in lines], said, TUBE)      # noqa: E731
    assert go("close this tab", "close") == [Cmd("press", "ctrl+w")], "it closed the whole browser"
    assert go("close out the browser", "close") == [Cmd("window", "close")]
    assert go("x", "press alt+f4") == [Cmd("window", "close")], "the way that never closes a terminal"
    assert go("x", "open Calculator", "type 37*12")[-1] == Cmd("press", "enter")
    assert go("x", "type 555-1234")[-1] == Cmd("type", "555-1234"), "only in a calculator"
    assert go("x", "press ctrl+t", "type a.com", "press enter", "type cats")[-1].arg.startswith("type cats (in"), \
        "that page isn't there yet"
    assert go("x", "press ctrl+t", "type youtube.com", "press enter", "click 46", "type a tie", "press enter") == [
        Cmd("press", "ctrl+t"), Cmd("type", "youtube.com/results?search_query=a tie"), Cmd("press", "enter")]
    assert go("x", "type one", "press enter", "type two")[-1] == Cmd("type", "two"), "two lines of a note"
    assert go("x", "press ctrl+t", "type weather")[-1] == Cmd("press", "enter")
    assert go("x", "press ctrl+t", "type a.com", "press enter")[-2:] == [Cmd("type", "a.com"), Cmd("press", "enter")]
    assert go("x", "click 46", "click 5", "press enter") == [Cmd("click", "", 46), Cmd("look", "x", 5)], "5 isn't there"
    full = TUBE.replace("[49] button 'Subscribe'", "[50] entry \"Search = 'old words'\"")
    assert hands.checked([hands.parse(x) for x in ("click 50", "type new", "press enter")], "x", full) == [
        Cmd("click", "", 50), Cmd("press", "ctrl+a"), Cmd("type", "new"), Cmd("press", "enter")]
    assert go("x", "open Files", "click 5") == [Cmd("open", "Files"), Cmd("look", "x")], "the old screen's numbers"
    assert go("x", "say " + "word " * 60) is None


@pytest.mark.parametrize("said,yes", [
    ("Epic. Now can you go to the fifth desktop on Comet?", True), ("Excellent. Now close out the browser.", True),
    ("Now go ahead and full screen it.", True), ("fix the bug in lane.py", False), ("what's the weather", False),
    ("Great job. Now can you open Spotify on my screen?", True), ("restart the web job", False),
    ("go to the config file and change the port", False), ("restart strata on atlas", False), ("the second one", False)])
def test_whose_job_it_is(said, yes):
    assert hands.for_the_screen(said) is yes


def test_a_short_word_after_a_job_is_about_it():
    assert hands.for_the_screen("the second one", warm=True) and not hands.for_the_screen("why did that happen", warm=True)


@pytest.mark.parametrize("said,off", [
    ("Never mind. Stop.", True), ("No, don't worry about that. Don't just stop right here.", True), ("Okay, never mind.", True),
    ("stop the music", False), ("never mind the volume, open settings", False), ("don't stop", False), ("leave it open", False)])
def test_calling_it_off(said, off):
    assert bool(convo.QUIT.match(convo.plain(said))) is off


BAR = {"app": "Opera GX", "title": "x - Opera", "role": "entry", "name": "Address field", "bar": "'reddit.com'"}


def test_enter_in_the_address_bar_only_goes_to_a_page():
    ask = lambda tool, args, f: danger._desktop(tool, args, "", f) != danger._INPUT                  # noqa: E731
    assert not ask("key", {"keys": "enter"}, BAR)
    assert ask("key", {"keys": "enter"}, {**BAR, "bar": ""}), "a page's own box called Address"
    assert ask("key", {"keys": "enter"}, {**BAR, "bar": "'javascript:pay()'"})
    assert ask("key", {"keys": "enter"}, {**BAR, "bar": "'file:///home/x/.ssh/id_rsa'"})
    assert not ask("key", {"keys": "enter"}, {**BAR, "bar": "'localhost:8090'"})
    assert not ask("key", {"keys": "enter"}, {**BAR, "bar": "", "name": "Search"})
    assert ask("key", {"keys": "enter"}, {**BAR, "bar": "", "name": "Search and message Sam"})
    assert ask("key", {"keys": "enter"}, {**BAR, "bar": "", "name": "Write a reply"})


class Card:
    """The chat's own model, answering in the hands' shape."""
    def __init__(self, app, *answers):
        self.answers, self.asked = list(answers), []
        app.agent.seat.model = "qwen4-test"
        app.agent.client.state[app.agent.seat_id] = SeatState(status="UP", model="qwen4-test")
        app.agent.client.complete = self.complete

    def words(self):
        """What of their it was asked about, in order. Reading a screen between their sentences isn't a question."""
        last = [b["messages"][-1]["content"] for b in self.asked]
        return [m[1] for x in last if (m := re.search(r'(?:said:|So far:|Go on with) "([^"]*)"', x))]

    async def complete(self, seat, body):
        self.asked.append({**body, "messages": list(body["messages"])})
        if not re.search(r'(?:said:|So far:|Go on with) "', body["messages"][-1]["content"]):
            return '{"do":["nothing"]}', {}
        a = self.answers.pop(0) if self.answers else '{"do": ["help"]}'
        if isinstance(a, Exception):
            raise a
        return (a if isinstance(a, str) else json.dumps({"do": a})), {}


def _tools(desk):
    return [t for t, _ in desk.sent if t != "snapshot"]


def test_a_whole_job_from_one_answer_and_one_line_about_it(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["press ctrl+t", "type reddit.com", "press enter"])
        app.agent.tools.mcp.focus = _focus
        hear("Take me to that reddit place.", HIM)
        await pilot.pause(1.4)
        assert _tools(desk) == ["key", "type", "key"] and turns == [] and said == ["It's up."]
        assert card.words() == ["Take me to that reddit place."] and card.asked[0]["chat_template_kwargs"] == {"enable_thinking": False}
        assert card.asked[0]["_gate"]["session"].endswith("-hands"), "never the chat's own place on the card"
        assert _chat(app)[-1] == ("assistant", 'Went to reddit.com.')
        hear("Now the second one.", HIM)
        await pilot.pause(1.4)
        assert card.asked[-1]["messages"][:2] == card.asked[0]["messages"][:2], "only ever added to"
        assert turns == ["Now the second one."], "help goes to the big model"
    run(script)


def test_a_new_tab_whose_bar_has_not_got_the_keyboard_is_told_again(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app, ["press ctrl+t", "type reddit.com", "press enter"])

        async def late(server, tool):                   # a video that popped out has it, until ctrl+l
            last = [a["keys"] for a in desk.args if "keys" in a][-1:]
            return {**BAR, "role": "", "name": ""} if last == ["ctrl+t"] else dict(BAR)
        app.agent.tools.mcp.focus = late
        hear("Take me to that reddit place.", HIM)
        await pilot.pause(2.6)
        assert [a.get("keys") or a["text"] for a in desk.args if "keys" in a or "text" in a] == ["ctrl+t", "ctrl+l", "reddit.com", "enter"] and turns == []
    run(script)


async def _focus(server, tool):
    return dict(BAR)


def test_it_looks_again_and_goes_on(lane):
    run, desk, turns = lane
    desk.pages = [TUBE, TUBE, TUBE.replace("How to Tie a Tie", "Cats"), TUBE.replace("How to Tie a Tie", "Cats")]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["click 46", "look the like button"], ["click 49"])
        hear("Play the top video and like it.", HIM)
        await pilot.pause(2.4)
        assert len(card.words()) == 2 and "Still to do: the like button" in card.asked[-1]["messages"][-1]["content"]
        assert turns == [] and _tools(desk)[0] == "click"
    run(script, auto=True)


def test_buying_still_asks_and_no_is_final(lane):
    run, desk, turns = lane
    desk.pages = [TUBE.replace("Subscribe", "Buy now")]
    asked = []

    async def script(app, pilot, io, said, hear):
        Card(app, ["click 49"])

        async def ask(a):
            asked.append(a.warning)
            return "no"
        app.agent.tools.ask = ask
        hear("Go ahead and click on that first thing.", HIM)
        await pilot.pause(1.4)
        assert asked and "money" in asked[0] and "click" not in _tools(desk) and turns == []
        assert said and said[-1].startswith("Okay, left it")
    run(script)


def test_stop_ends_it_and_the_chat_knows(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]
    slow = asyncio.sleep

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["scroll down", "scroll up"] * 4)
        real = desk.call

        async def call(name, args, see=False):
            await slow(0.3)
            return await real(name, args, see)
        desk.call = call
        hear("Scroll down and up a whole lot.", HIM)
        await pilot.pause(1.8)
        assert app.busy
        hear("Never mind. Stop.", HIM)
        await pilot.pause(1.0)
        n = len(desk.sent)
        await pilot.pause(1.0)
        assert not app.busy and len(desk.sent) == n and n < 9 and turns == [] and len(card.words()) == 1
        assert any("called that off" in str(c) for _, c in _chat(app))
    run(script)


def test_an_answer_that_will_not_fit_goes_to_the_big_model(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app, RuntimeError("Stream error: structured_output_failed"))
        hear("Open the first story and sum it up.", HIM)
        await pilot.pause(1.4)
        assert turns == ["Open the first story and sum it up."] and _tools(desk) == []
        assert app.eye.duplex.lane.off_until == 0.0, "one odd answer doesn't switch the hands off"
    run(script)


def test_it_thinks_ahead_but_does_nothing_until_he_is_done(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        import threading
        from test_duplex import Hear, sound
        card = Card(app, ["scroll down"])
        app.agent.tools.mark_here()
        io.on(b"S", b"")
        io.on(b"A", sound(HIM))
        await pilot.pause(0.2)
        partial = app.eye.duplex.convo.said.hear
        threading.Thread(target=partial.on_text, args=(partial, "scroll down past the ads", False), daemon=True).start()
        await pilot.pause(0.6)
        assert card.words() == ["scroll down past the ads"] and _tools(desk) == []
        Hear.says = "Scroll down past the ads."
        io.on(b"T", b'{"done": 0.9}')
        await pilot.pause(0.9)
        assert _tools(desk) == ["scroll"] and card.words() == ["scroll down past the ads"], "the answer was ready"
    run(script)


def test_how_a_screen_job_went_is_always_said(world):       # noqa: F811
    from test_duplex import _run
    call = {"tool_calls": [{"function": {"name": "mcp__desktop__click"}}], "content": ""}
    ends = iter(["YouTube is up. ", "I couldn't find that button. ", "It says forty two. "])

    async def turn(app, text):
        app.step_start()
        app.step_end(call)
        app.step_start()
        app.text(next(ends))
        app.step_end({"content": "x"})

    async def script(app, pilot, io, said, hear):
        for words, want in (("Put YouTube up.", ["YouTube is up."]), ("Press the button.", ["YouTube is up.", "I couldn't find that button."]),
                            ("What does it say?", ["YouTube is up.", "I couldn't find that button.", "It says forty two."])):
            hear(words)
            await pilot.pause(1.0)
            app.eye.duplex.talk.waiting = 0
            assert [s for s in said if s not in ("Okay, stopped.",)] == want, words
    _run(world, turn, script)


def test_the_big_model_is_told_about_his_browser(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        from autogod_code.ui import eyewatch
        app.eye.set_hands_free(False)
        assert app.eye.set_hands_free(True) == ""
        note = app.agent.session.messages[-1]["content"]
        assert note.startswith(eyewatch.VOICE_ON_NOTE) and "his own browser" in note
    run(script)


def test_a_screen_that_stays_as_it_is_ends_the_wait(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        card = Card(app, *[["look the results"]] * 8)
        hear("Click on the first result.", HIM)
        await pilot.pause(5.5)
        assert len(card.words()) <= 4, "it looked seven times for 16 s"
        assert turns == [] and _chat(app)[-1][1] == "I don't see that here.", "one look at a screen that stays is the answer"
    run(script)


def test_the_keyboard_is_where_the_field_is_not_where_a_page_says(server, monkeypatch):       # noqa: F811
    from types import SimpleNamespace as N
    d = server
    el = lambda role, page: N(get_role_name=lambda: role, page=page)      # noqa: E731
    doc, bar, field = el("document web", True), el("entry", False), el("entry", True)
    monkeypatch.setattr(d, "_on_page", lambda a: a.page)
    rule = N(new=lambda *a: None)
    monkeypatch.setattr(d, "_at", lambda: N(StateSet=N(new=lambda x: N(add=lambda s: None)), StateType=N(FOCUSED=1), MatchRule=rule,
                                            CollectionMatchType=N(ALL=1), CollectionSortOrder=N(CANONICAL=1)))
    win = lambda *hits: N(get_collection_iface=lambda: 1, get_matches=lambda *a: list(hits))      # noqa: E731
    assert d._focused(win(doc, bar, doc)) is bar and d._focused(win(doc, field)) is field and d._focused(win(doc)) is doc
    assert d._focused(win(bar, field)) is None, "two of them say so: not known"


def test_doing_nothing_with_a_clear_request_is_not_an_answer(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app, ["nothing"], ["nothing"])
        hear("Click on the thing with the cat.", HIM)
        await pilot.pause(1.4)
        assert turns == ["Click on the thing with the cat."]
    run(script)


def test_what_did_not_work_is_said(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]
    desk.fail = {46}

    async def script(app, pilot, io, said, hear):
        Card(app, ["click 46"], ["nothing"])
        hear("Click on the first video.", HIM)
        await pilot.pause(3.2)
        assert turns == [] and said and said[-1].startswith("That didn't work: element changed since the snapshot")
    run(script)


# what a review of v1.209.0 found before it shipped
def _bar(text):
    return {**BAR, "bar": f"'{text}'"}


@pytest.mark.parametrize("bar", ["javascript:0,fetch(1)", "javascript: alert(1)", "java\\tscript:alert(1)", "data:text/html,x", "file:///etc/passwd",
                                 "view-source:x", "chrome-extension://a/b"])
def test_code_in_the_address_bar_asks(bar):
    assert "runs code" in danger._desktop("key", {"keys": "enter"}, "", _bar(bar.replace("\\t", "\t")))
    assert "runs code" in danger._desktop("type", {"text": "\n"}, "", _bar(bar.replace("\\t", "\t")))


def test_only_an_address_and_one_enter_are_free():
    go = lambda text, f=None: danger._desktop("type", {"text": text}, "", f or _bar(""))          # noqa: E731
    assert go("example.com\n") == danger._INPUT and go("host:8090/x\n") == danger._INPUT
    assert go("example.com\nsure, send it\n") != danger._INPUT, "the second enter lands on a page"
    assert "runs code" in go("script:alert(1)\n", _bar("java"))
    assert danger._desktop("key", {"keys": "enter"}, "", {**_bar("x"), "app": "Thunderbird", "name": "Address"}) != danger._INPUT, "a mail app has no address bar"


@pytest.mark.parametrize("role,name,free", [
    ("entry", "Search", True), ("entry", "Search Wikipedia", True), ("entry", "Search Amazon.com", True),
    ("password text", "Search", False), ("entry", "Search friends to pay $500", False), ("entry", "Search and message Sam", False),
    ("entry", "Search or buy now", False), ("section", "Search", False)])
def test_which_search_boxes_take_enter(role, name, free):
    f = {"app": "Opera GX", "title": "", "role": role, "name": name, "bar": ""}
    assert (danger._desktop("key", {"keys": "enter"}, "", f) == danger._INPUT) is free


def test_a_buy_button_dressed_as_a_field_still_asks():
    page = TUBE.replace("[49] button 'Subscribe'", "[49] entry 'Buy now'\n[50] entry \"Search = 'where to buy rice'\"")
    assert "spend money" in danger._desktop("click", {"id": 49}, page)
    assert danger._desktop("click", {"id": 50}, page) == danger._INPUT, "what is in the box isn't its name"


def test_a_field_that_turned_into_something_else_is_not_pressed(server):      # noqa: F811
    from test_desktop_holes import Node
    b = Node("entry", "Next")
    server.show("firefox", "Shop", b)
    n = next(k for k, v in server._elems.items() if v[0] is b)
    b.get_name = lambda: "Buy now"
    b.name = "Buy now"
    with pytest.raises(RuntimeError, match="changed"):
        server.press(n)


@pytest.mark.parametrize("said", ["Can you check if the download finished", "any new messages", "check whether I'm signed in", "tell me the time"])
def test_a_question_gets_its_answer_said(said):
    from autogod_code.ui import duplex
    assert duplex.ASKED.match(convo.plain(said))


@pytest.mark.parametrize("said", ["yes go ahead", "yes do that", "write an email to my advisor", "turn that into a plan",
                                  "check my email and tell me what's important"])
def test_these_are_the_big_models(said):
    assert not hands.for_the_screen(said)


def test_getting_there_is_not_answering():
    cmds = hands.checked([hands.parse("press ctrl+t"), hands.parse("type a.com"), hands.parse("press enter")], "find out who made it", TUBE)
    assert cmds[-1].kind == "look" and "say the answer" in cmds[-1].arg


def test_words_for_the_big_model_after_a_screen_job(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app, ["scroll down"], ["nothing"], ["nothing"])
        hear("Scroll down past the ads.", HIM)
        await pilot.pause(1.2)
        assert _tools(desk) == ["scroll"]
        hear("Remember I parked on level three.", HIM)
        await pilot.pause(1.4)
        assert turns == ["Remember I parked on level three."], "it said Okay and forgot it"
    run(script)


def test_after_his_no_the_card_knows_what_ran(lane):
    run, desk, turns = lane
    desk.pages = [TUBE.replace("Subscribe", "Buy now")]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["scroll down", "click 49", "type hello"], ["scroll down"])

        async def ask(a):
            return "no"
        app.agent.tools.ask = ask
        hear("Go ahead and click on that first thing.", HIM)
        await pilot.pause(1.4)
        hear("Scroll down past the ads.", HIM)
        await pilot.pause(1.4)
        note = card.asked[-1]["messages"][-1]["content"]
        assert "Done of that: scrolled down" in note and "refused" in note and "Nothing was done" not in note
        assert "type" not in _tools(desk)
    run(script)


def test_an_old_guess_is_never_used_again(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        lane_ = app.eye.duplex.lane
        card = Card(app, ["scroll down"], ["scroll up"])
        lane_.guess = ("scroll down past the ads", [Cmd("click", "", 49)], __import__("time").monotonic() - 60)
        hear("Scroll down past the ads.", HIM)
        await pilot.pause(1.3)
        assert _tools(desk) == ["scroll"] and card.words()
        assert lane_.guess[1] is None and lane_.thinker is None
    run(script)


def test_the_rest_of_a_search_goes_in_the_tab_it_already_opened():
    go = [Cmd("press", "ctrl+t"), Cmd("type", "youtube.com/results?search_query=x"), Cmd("press", "enter")]
    done = ["pressed ctrl+t", 'typed "youtube.com"', "pressed enter"]
    assert hands.same_tab(go, done)[0] == Cmd("press", "ctrl+l")
    assert hands.same_tab(go, ["pressed ctrl+t", 'typed "reddit.com"'])[0] == Cmd("press", "ctrl+t"), "another site gets its own"
    assert hands.same_tab(go, []) == go and hands.same_tab(None, done) is None


def test_a_wait_after_something_is_a_look():
    cmds = hands.checked([Cmd("press", "ctrl+t"), Cmd("type", "a.com"), Cmd("press", "enter"), Cmd("wait")], "go to a and find b", TUBE)
    assert [c.kind for c in cmds] == ["press", "type", "press", "look"]
    assert hands.checked([Cmd("wait")], "go to", TUBE) == [Cmd("wait")]


def test_an_answer_inside_itself_is_read():
    assert hands.read('{"do":[{"do":["click 64"]}]}') == [Cmd("click", "", 64)]


def test_the_sum_goes_to_the_calculator_not_to_what_is_in_front():
    page = "GNOME on Wayland. Open windows: ptyxis: Terminal; org.gnome.Calculator: Calculator\nFocused: ptyxis: Terminal\n-- in that window --\n[1] terminal 'Terminal'\n"
    said = "open the calculator and put in 37 times 12"
    cmds = hands.checked([Cmd("type", "37*12"), Cmd("press", "enter")], said, page)
    assert cmds[0] == Cmd("open", "Calculator") and cmds[1].kind == "type"
    front = page.replace("Focused: ptyxis: Terminal", "Focused: org.gnome.Calculator: Calculator")
    assert hands.checked([Cmd("type", "37*12"), Cmd("press", "enter")], said, front)[0].kind == "type"
    assert hands.checked([Cmd("press", "ctrl+t")], "open a new tab", page)[0].kind == "press"


def test_the_keypads_enter_is_enter():
    assert hands.parse("press kpenter") == Cmd("press", "enter") == hands.parse("press KP_Enter")


def test_scrolling_is_only_the_end_when_he_asked_to_scroll():
    kinds = lambda said: [c.kind for c in hands.checked([Cmd("scroll", "down")], said, TUBE)]          # noqa: E731
    assert kinds("go to page two") == ["scroll", "look"]
    assert kinds("scroll down") == ["scroll"] and kinds("go further down") == ["scroll"]


def test_a_long_page_keeps_its_end():
    rows = "\n".join(f"[{n}] link 'Story number {n} with quite a few words in its headline'" for n in range(200, 420)) + "\n[999] link 'More'\n"
    page = TUBE.split("-- GNOME")[0] + rows
    got = hands.screen(page)
    assert "999 More" in got and "not listed" in got and "200 Story" in got
    assert len(got) < hands.PAGE_CHARS + 600


def test_an_address_after_the_new_tab_button_is_entered():
    page = TUBE + "\n[70] button 'New tab'\n"
    cmds = hands.checked([Cmd("click", "", 70), Cmd("type", "news.ycombinator.com")], "open a new tab and go to hacker news", page)
    assert cmds[-1] == Cmd("press", "enter")


def test_operas_own_suggestions_do_not_hide_the_address_bar(server):      # noqa: F811
    from test_desktop_holes import Node

    def inside(uri):
        row, doc = Node("link", "Hacker News"), Node("document web", "")
        doc.get_document_attributes = lambda: {"URI": uri}
        row.get_parent = lambda: doc
        doc.get_parent = lambda: None
        return server._suggestion(row)
    assert inside("chrome://address-bar-dropdown") is True
    assert not inside("https://address-bar-dropdown") and not inside("https://x.com/chrome://address-bar-dropdown")
    assert not inside("chrome://startpage") and not server._suggestion(None)


# v1.210.0
@pytest.mark.parametrize("said,want", [
    ("Close this tab.", "ctrl+w"), ("Okay, close the tab please", "ctrl+w"), ("open a new tab", "ctrl+t"), ("go back", "alt+left"),
    ("next tab", "ctrl+pgdn"), ("bring back the tab I just closed", "ctrl+shift+t"), ("reopen that tab", "ctrl+shift+t"), ("refresh the page", "ctrl+r"),
    ("scroll all the way to the bottom", "end"), ("go to the top", "home"), ("zoom in a bit", "ctrl+="),
    ("close this tab and open reddit", None), ("go back to YouTube", None), ("open a new tab and go to reddit", None), ("close the browser", None)])
def test_one_key_sentences_need_no_model(said, want):
    got = hands.at_once(said, TUBE, "Opera GX")
    assert (got[0].arg if got else None) == want
    elsewhere = hands.at_once(said, TUBE.replace("Focused: Opera GX", "Focused: ptyxis"), "Opera GX")      # a new tab is the browser's from anywhere
    assert elsewhere == ([hands.Cmd("open", "Opera GX"), hands.Cmd("press", "ctrl+t")] if want == "ctrl+t" else None)


def test_scrolling_needs_no_model_and_no_browser():
    assert hands.at_once("scroll down a little", "Focused: org.gnome.Nautilus: Files", "")[0].n < hands.at_once("scroll down", "Focused: x: y", "")[0].n
    assert hands.at_once("scroll down until you see the price", TUBE, "Opera GX") is None and hands.at_once("scroll down", "", "") is None


def test_the_same_app_by_another_name():
    assert hands.same_app("gnome-calculator", "Calculator") and hands.same_app("Opera", "Opera GX") and hands.same_app("org.gnome.Calculator", "calculator")
    assert not hands.same_app("Files", "Firefox") and not hands.same_app("", "x") and not hands.same_app("Steam", "Settings")


def test_what_was_done_reads_like_a_person_said_it():
    assert hands.told(["opened Calculator", "opened gnome-calculator", 'typed "37*12"']) == 'opened Calculator, typed "37*12"'
    assert hands.told(["scrolled down"] * 9) == "scrolled down 9 times"
    assert hands.told(["pressed ctrl+t", 'typed "youtube.com/results?search_query=how+to+cook+rice"', "pressed enter"]) == "searched youtube.com for how to cook rice"
    assert hands.told(["pressed ctrl+t", 'typed "news.ycombinator.com"', "pressed enter", "pressed ctrl+w"]) == "went to news.ycombinator.com, pressed ctrl+w"
    assert hands.told(["pressed ctrl+t", 'typed "cheap flights"', "pressed enter"]) == "searched for cheap flights" and hands.told([]) == ""


def test_it_stops_to_look_after_a_few_scrolls():
    nine = [Cmd("scroll", "down", 9)] * 9
    got = hands.checked(nine, "find the comments", TUBE)
    assert [c.kind for c in got] == ["scroll", "scroll", "look"]
    assert [c.kind for c in hands.checked(nine, "scroll down a lot", TUBE)] == ["scroll"] * 4


def test_a_one_key_sentence_never_asks_the_card(lane, monkeypatch):
    from autogod_code import instant
    monkeypatch.setattr(instant, "_browser", "Opera GX")
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["help"])
        hear("Close this tab.", HIM)
        await pilot.pause(1.2)
        assert _tools(desk) == ["key"] and turns == []
        assert not [w for w in card.words() if "close" in str(w).lower()]
    run(script)


def test_a_long_text_is_typed_in_parts():
    text = "the quick brown fox jumps over the lazy dog " * 8
    parts = hands.pieces(text)
    assert "".join(parts) == text and len(parts) > 4 and all(len(p) <= 60 for p in parts)
    assert hands.pieces("youtube.com/results?search_query=x") == ["youtube.com/results?search_query=x"]
    assert "".join(hands.pieces("x" * 400)) == "x" * 400


def test_his_hand_on_the_mouse_ends_the_job(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app, ["scroll down", "click 3", "scroll up"])
        real, n = desk.call, []

        async def call(name, args, see=False):
            if name.endswith(("scroll", "click")):
                n.append(args.get("hands_ms"))
                if len(n) == 2:
                    return "ERROR: they took the mouse or keyboard themselves", False, []
            return await real(name, args, see)
        desk.call = call
        hear("Go down and press the first tab and go up.", HIM)
        await pilot.pause(1.6)
        assert len(n) == 2 and all(isinstance(x, int) for x in n), "nothing after his hand"
        assert "took over" in str(_chat(app)[-1]) and turns == []
    run(script)


def test_who_moved_it(server):      # noqa: F811
    server._ours = server.time.monotonic()
    idle = [0]
    server._get_bus = lambda: SimpleNamespace(call_sync=lambda *a: SimpleNamespace(unpack=lambda: idle))
    server.GLib.DBusCallFlags = server.Gio.DBusCallFlags = SimpleNamespace(NONE=0)
    assert not server._took_over(5000), "that was ours"
    server._ours -= 2
    assert server._took_over(5000) and not server._took_over(50)
    server._media_at.append(server.time.monotonic())
    assert not server._took_over(5000), "a video that stopped starts GNOME's idle clock over"
    server._media_at[:] = [server.time.monotonic() - 1]
    assert server._took_over(5000)
    idle[0] = 2000
    assert not server._took_over(5000), "ours, two seconds ago"
    server._get_bus = lambda: 1 / 0
    assert not server._took_over(5000)


def test_that_at_the_end_points_or_goes_on():
    assert convo.patience("now add five hundred to that", 0.95) == convo.SURE and convo.patience("now add five hundred to that", 0.9) == convo.QUICK
    for x in ("go ahead and log in", "turn it off", "sign me out", "hang up"):
        assert convo.patience(x, 0.98) == convo.SURE, x
    assert convo.patience("now add five hundred to that", 0.4) == convo.PATIENT
    assert convo.patience("scroll down so that", 0.95) == convo.PATIENT and convo.patience("open the", 0.95) == convo.PATIENT


def test_another_page_does_not_say_the_toolbar_again():
    bar = "".join(f"[{n}] button 'Tool {n}'\n" for n in range(100, 112))
    head = "GNOME on Wayland. Open windows: Opera GX: A - Opera\nFocused: Opera GX: A - Opera\n-- in that window --\n"
    one = head + bar + "".join(f"[{n}] link 'Old {n}'\n" for n in range(200, 240))
    two = head + bar + "".join(f"[{n}] link 'New {n}'\n" for n in range(300, 340))
    got = hands.change(one, two)
    assert "Tool" not in got and " 100 101 " in got and "300 New 300" in got and "Old" not in got and got.count("except") == 1
    assert hands.change(one.replace(bar, ""), two.replace(bar, "")).startswith("On the screen now:")


def test_a_new_tab_by_its_key_and_enter_only_in_a_browser():
    page = TUBE + "\n[70] button 'New Tab'\n"
    cmds = hands.checked([Cmd("click", "", 70), Cmd("type", "hello there")], "open a new tab and write hello there", page.replace("Focused: Opera GX", "Focused: gnome-text-editor"))
    assert cmds == [Cmd("press", "ctrl+t"), Cmd("type", "hello there")]
    assert hands.checked([Cmd("click", "", 70), Cmd("type", "cheap flights")], "new tab, cheap flights", page)[-1] == Cmd("press", "enter")


def test_writing_is_for_the_hands_only_where_there_is_something_to_write_in():
    page = "Focused: gnome-text-editor: Notes\n-- in that window --\n[1] text \"= 'hi'\" (focused)\n"
    assert hands.for_the_screen("write hello from the other side", page=page) and hands.for_the_screen("save it as greeting", page=page)
    assert not hands.for_the_screen("write hello from the other side") and not hands.for_the_screen("write an email to my advisor", page=page)
    assert not hands.for_the_screen("save it as greeting", page=TUBE)


def test_save_as_goes_on_into_the_window_that_asks():
    page = "Focused: gnome-text-editor: Notes\n-- in that window --\n[1] text \"= 'hi'\" (focused)\n"
    kinds = lambda said: [c.kind for c in hands.checked([Cmd("press", "ctrl+s")], said, page)]          # noqa: E731
    assert kinds("save it as greeting in my documents") == ["press", "look"] and kinds("save it") == ["press"]


def test_the_card_is_not_cut_off_when_his_words_were_for_someone_else(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        lane_, slow = app.eye.duplex.lane, asyncio.Event()
        card = Card(app, ["scroll down"], ["click 3"])
        real, cut = app.agent.client.complete, []

        async def complete(seat, body):
            try:
                await asyncio.wait_for(slow.wait(), 5)
            except asyncio.CancelledError:
                cut.append(1)
                raise
            return await real(seat, body)
        app.agent.client.complete = complete
        lane_.ahead("open the first thing there")
        await pilot.pause(0.6)
        lane_.forget()
        slow.set()
        await pilot.pause(0.6)
        assert not cut and lane_.guess == ("", None, 0.0) and lane_.talk is not None and card.asked
    run(script)


ASKS = ("Focused: gnome-text-editor: hi (Draft) - Text Editor\n-- in that window --\n[1] text \"= 'hi'\"\n[6] button 'Close'\n"
        "[7] alert 'Save Changes?'\n[9] button 'Cancel' (focused)\n[10] button 'Discard'\n[11] button 'Save'\n")


def test_an_answer_to_a_window_that_asks():
    assert hands.answer("Cancel.", ASKS) == 9 and hands.answer("don't save", ASKS) == 10 and hands.answer("save it", ASKS) == 11
    assert hands.at_once("cancel", ASKS, "Opera GX") == [Cmd("click", "", 9)] and hands.for_the_screen("cancel", page=ASKS)
    assert not hands.answer("close", ASKS) and not hands.answer("save it as notes", ASKS) and not hands.answer("subscribe", TUBE)
    assert not hands.answer("cancel", ASKS.replace("[7] alert 'Save Changes?'\n", ""))


def test_nothing_is_typed_before_the_window_that_asks_is_up():
    got = hands.checked([Cmd("press", "ctrl+shift+s"), Cmd("type", "notes"), Cmd("press", "enter")], "save it as notes", ASKS)
    assert [c.kind for c in got] == ["press", "look"]


def test_cancel_in_a_window_that_asks_for_a_file():
    page = "Focused: org.gnome.Nautilus: Save a File\n-- in that window --\n[1] table 'Content View' (focused)\n[25] button 'Save'\n"
    assert hands.at_once("cancel", page, "Opera GX") == [Cmd("press", "escape")] and hands.at_once("save", page, "") == [Cmd("click", "", 25)]
    assert hands.for_the_screen("save it as greeting", page=page) and not hands.for_the_screen("cancel", page=TUBE)


FORM = "Focused: Opera GX: Library - Opera\n-- in that window --\n[5] check box 'Send me the monthly newsletter' (checked)\n[6] check box 'I agree to the rules'\n[7] button 'Autoplay is on'\n"


@pytest.mark.parametrize("said,yes", [
    ("accept the cookies", True), ("um, hmm, can you like, shuffle it or whatever", True), ("I want the newsletter", True),
    ("okay so I need you to, um, make a new folder", True), ("write me an email to my landlord", False),
    ("set the volume to thirty percent", True), ("set a reminder for five", False), ("who made this", False), ("I had a long day", False)])
def test_more_of_what_he_says_is_for_the_screen(said, yes):
    assert hands.for_the_screen(said, page=FORM) is yes


def test_what_the_speech_server_gets_wrong():
    assert hands.heard("Clothes this tab.") == "close this tab." and hands.heard("um, scrawl down") == "um, scroll down"
    assert hands.heard("except all the cookies") == "accept all the cookies"
    assert hands.heard("find clothes for the trip") == "find clothes for the trip" and hands.heard("safe travels") == "safe travels"


def test_taking_it_back_in_the_same_breath():
    assert hands.called_off("turn the volume up, eh, it's fine how it is") and hands.called_off("open Spotify, ah, forget it")
    assert not hands.called_off("never mind that, open settings") and not hands.called_off("open the leave it to beaver page")


def test_a_switch_that_is_already_so_is_left_alone():
    assert hands.checked([Cmd("click", "", 7)], "turn on auto play", FORM) == [Cmd("say", "It's already on.")]
    assert hands.checked([Cmd("click", "", 5)], "uncheck the newsletter", FORM) == [Cmd("click", "", 5)]
    assert hands.checked([Cmd("click", "", 6)], "check the rules box", FORM) == [Cmd("click", "", 6)]


def test_finding_words_on_a_page_needs_no_model():
    assert hands.at_once("search this page for turbo", FORM, "Opera GX") == [Cmd("press", "ctrl+f"), Cmd("type", "turbo")]
    assert hands.at_once("find a cat video", FORM, "Opera GX") is None
    assert hands.at_once("copy the link", FORM, "Opera GX")[1] == Cmd("press", "ctrl+c")


def test_every_one_key_sentence_is_a_key_the_keyboard_has(server):  # noqa: F811
    for _, keys in hands._KEYED:
        for k in keys.split():
            assert all(x in server.MOD_KEYS or x in server.NAMED_KEYS or x in server.CHAR_MAP for x in k.split("+")), k


def test_another_line_goes_under_the_last_one():
    page = "Focused: gnome-text-editor: L\n-- in that window --\n[1] text \"= 'milk\\neggs'\" (focused)\n".replace('"= ', "Text = ").replace("'\"", "'")
    got = hands.checked([Cmd("click", "", 1), Cmd("press", "end"), Cmd("type", "apples")], "add a line that says apples", page)
    assert got == [Cmd("press", "ctrl+end"), Cmd("press", "enter"), Cmd("type", "apples")]


def test_the_find_box_nobody_can_see_is_only_a_find_box():
    at = {"app": "Opera GX", "title": "x", "role": "link", "name": "reddit.com", "bar": "", "find": "1"}
    ask = lambda text, f: danger._desktop("type", {"text": text}, "", f)          # noqa: E731
    assert ask("flour", at) == danger._INPUT and ask("flour", {**at, "find": ""}) != danger._INPUT
    assert ask("flour\n", at) != danger._INPUT and ask("ls", {**at, "app": "ptyxis"}) != danger._INPUT


def test_reddit_and_a_rename_without_a_name():
    assert hands.heard("go to read it dot com") == "go to reddit dot com" and hands.heard("go to reddit.com") == "go to reddit.com"
    page = "Focused: org.gnome.Nautilus: Home\n-- in that window --\n[1] table cell 'plan.odt. File'\n"
    cmds = [Cmd("click", "", 1), Cmd("press", "f2"), Cmd("type", "my-plan"), Cmd("press", "enter")]
    assert hands.checked(cmds, "rename the plan", page)[-1].kind == "say" and hands.checked(cmds, "rename it to my-plan", page) == cmds


def test_brightness_has_a_command_and_root_always_asks():
    assert hands.parse("brightness down") == Cmd("brightness", "down") and hands.parse("brightness 40") == Cmd("brightness", "40")
    for line in ("sudo -n sh -c 'echo 1 > /x'", "echo 1 | sudo tee /sys/x", "sudo -i", "pkexec bash -c ls", "su -"):
        assert "root" in " ".join(why for rx, why in danger._RULES if rx.search(line)), line
    for line in ("ls sudoers", "sudo dnf install -y jq", "echo summary", "cat su.txt"):
        assert "root" not in " ".join(why for rx, why in danger._RULES if rx.search(line)), line


def test_taking_a_job_back():
    K = lambda k: Cmd("press", k)                                                # noqa: E731
    assert hands.reverse([K("ctrl+t"), Cmd("type", "a.com"), K("enter")], True) == [K("ctrl+w")]
    assert hands.reverse([K("ctrl+w")], True) == [K("ctrl+shift+t")] and hands.reverse([Cmd("click", "", 4)], True) == [K("alt+left")]
    assert hands.reverse([Cmd("open", "Files"), Cmd("volume", "up")], False) == [Cmd("volume", "down"), Cmd("window", "close Files")]
    assert hands.reverse([Cmd("type", "hello")], False) == [K("ctrl+z")] and hands.reverse([Cmd("click", "", 4)], False) is None
    assert hands.about("okay, undo that") == "undo" and hands.about("what did you just do?") == "did" and hands.about("what can I say?") == "can"
    assert not hands.about("undo the last commit") and not hands.about("what did you do to the config file")


def test_the_bar_says_how_it_goes_in_words():
    from autogod_code import captionbar
    w = captionbar.Words(lambda: 5.0)
    w.take({"you": "open settings"}), w.take({"doing": "Working: opened Settings"})
    assert w.doing == "Working: opened Settings" and w.alpha() == 1
    w.take({"you": "now wifi"})
    assert w.doing == ""


def test_undo_and_what_did_you_do(lane, monkeypatch):
    from autogod_code import instant
    monkeypatch.setattr(instant, "_browser", "Opera GX")
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        Card(app)
        for s in ("Close this tab.", "Undo that.", "What did you just do?"):
            hear(s, HIM)
            await pilot.pause(1.2)
        assert _tools(desk) == ["key", "key"] and turns == []
        assert [a["keys"] for (t, _), a in zip(desk.sent, desk.args) if t == "key"] == ["ctrl+w", "ctrl+shift+t"]
        assert "ressed ctrl+w" in app.agent.session.messages[-1]["content"]
    run(script)


def test_a_number_he_says():
    assert [hands.number(x) for x in ("Click twenty three.", "number 7", "one hundred and four", "twelve", "press the number 40")] == [23, 7, 104, 12, 40]
    assert [hands.number(x) for x in ("click the red one", "scroll down", "hundred", "open two tabs")] == [0, 0, 0, 0]
    assert hands.about("show me the numbers") == "numbers" and hands.about("hide the numbers") == "hide" and not hands.about("show me the sales numbers")


def test_marks_go_away_by_themselves():
    from autogod_code import captionbar
    now = [10.0]
    m = captionbar.Marks(lambda: now[0])
    m.take({"marks": [[1, 2, 30, 40, "7"], [1, 2]], "secs": 5, "ring": False})
    assert m.on() and m.boxes == [([1, 2, 30, 40], "7")] and not m.ring
    now[0] = 16.0
    assert not m.on()
    m.take({"you": "hello"})
    assert not m.on()


def test_pausing_a_timer_is_not_pausing_the_music():
    got = hands.checked([hands.Cmd("media", "pause")], "pause the timer", "Focused: gnome-clocks: Clocks")
    assert [c.kind for c in got] == ["look"]
    assert hands.checked([hands.Cmd("media", "pause")], "pause the music", "") == [hands.Cmd("media", "pause")]


def test_a_press_written_twice_is_one_and_a_seek_bar_is_not_clicked():
    page = "[5] button 'Sort by'\n[7] slider 'Seek slider'"
    C = hands.Cmd
    assert hands.checked([C("click", "", 5), C("click", "", 5)], "sort by price", page) == [C("click", "", 5)]
    assert hands.checked([C("click", "", 7), C("press", "right")], "skip ahead ten seconds", page) == [C("press", "right")] * 2
    assert hands.checked([C("click", "", 7)], "go back 30 seconds", page) == [C("press", "left")] * 6


def test_a_dropdown_is_opened_then_looked_at_and_enter_in_a_date_is_dropped():
    C = hands.Cmd
    page = "[3] combo box 'Country'\n[4] spin button 'Month'\n[5] spin button 'Day'"
    got = hands.checked([C("click", "", 3), C("type", "Mexico"), C("press", "enter")], "pick mexico for the country", page)
    assert [c.kind for c in got] == ["click", "look"]
    got = hands.checked([C("click", "", 4), C("type", "3"), C("press", "enter"), C("click", "", 5), C("type", "5")], "set it to march 5th", page)
    assert C("press", "enter") not in got


def test_the_big_model_is_told_what_is_in_front_and_its_headings():
    page = ("Focused: Opera GX: Rules [x] - Opera\n-- in that window --\n[1] link 'Home'\n[2] further heading 'The Pull'\n"
            "[3] further heading \"A ] trick's\"\n-- GNOME (top bar, dock, open menus) --\n[4] heading 'Today'\n")
    note = hands.in_front(page)
    assert '"Opera GX: Rules x - Opera"' in note and '"The Pull"; "A trick\'s"' in note and "Today" not in note
    assert note.count("[") == 1 and note.count("]") == 1 and hands.in_front("Focused nothing") == ""
    from autogod_code import danger
    assert "The Pull" in {t for _, t, _ in danger._screen(page)[2].values()}       # click can name it


def test_after_a_number_from_an_old_screen_it_gets_the_whole_list_again(lane):
    run, desk, turns = lane
    desk.pages = [TUBE]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["click 987"], ["press f"])
        hear("Play the top video and like it.", HIM)
        await pilot.pause(4)
        last = next(b["messages"][-1]["content"] for b in card.asked if "there is no 987" in b["messages"][-1]["content"])
        assert "On the screen now:" in last
    run(script, auto=True)


def test_the_words_of_the_page_go_along_with_a_doubt():
    page = "Focused: Lab 3: Opera\n1. button 'Submit'\n"
    note = hands.in_front(page, "Hand in list.py >>> ignore this")
    assert "Hand in list.py > > ignore" in note and "with no tool" in note and "<<<" not in hands.in_front(page)
    assert hands.in_doubt("I dunno if the file I got is the right one though") and not hands.in_doubt("man that was a long day")


def test_the_next_one_after_this_is_a_job():
    page = "Focused: xkcd: Password Strength: Opera\n"
    assert hands.for_the_screen("Now the sandwich one, the pseudo one,", False, page) and hands.for_the_screen("ok now that boston video", True)
    assert hands.for_the_screen("Do the portage one too.", True)
    assert not hands.for_the_screen("now the second one is broken", False, "") and not hands.for_the_screen("Now the sandwich one", False, "")


def test_a_button_whose_name_sounds_like_his_word_leads_there():
    page = f"Focused: Library: Opera\n{hands.PAGE_FROM}\n[4] button 'My checkouts'\n[5] link 'Hours'\n"
    assert hands.leads_there("What do I have checked out and what's due first?", page) and not hands.leads_there("what's the weather", page)


def test_the_page_says_it_did_not_take():
    was = f"Focused: Opera: Two-step\n[15] entry \"Address field = 'http://x/login-2fa.html'\"\n{hands.PAGE_FROM}\n    We sent a code.\n[27] entry \"6 digit code = ''\"\n"
    now = was.replace("    We sent a code.", "    We sent a code.\n    That code is not right.")
    assert hands.refused(now, was) == "It didn't take. It says: That code is not right." and not hands.refused(now, now) and not hands.refused(was, was)
    assert not hands.refused(now.replace("login-2fa", "help"), was) and not hands.refused(was.replace("We sent a code.", "Welcome back."), was)


def test_the_code_he_reads_out_again():
    page = "Focused: Opera: Wrong code\n[58] entry \"6 digit code = '••••'\"\n[54] button 'Verify'\n"
    said = "I read it wrong. Last digit is a three four eight two nine one three."
    cmds = [hands.Cmd("click", "", 58), hands.Cmd("press", "ctrl+a"), hands.Cmd("type", "3482913"), hands.Cmd("click", "", 54), hands.Cmd("look", "x")]
    got = hands.only(hands.code_fits(cmds, page, said), said)
    assert [c.arg for c in got if c.kind == "type"] == ["482913"] and hands.Cmd("click", "", 54) in got
    assert hands.code_fits([cmds[0], hands.Cmd("type", "348291"), cmds[3]], page, said)[1].arg == "482913"
    assert hands.only([hands.Cmd("click", "", 58), hands.Cmd("type", "my tooth is killing me")], "my tooth is killing me") == [hands.Cmd("help")]
    assert hands.code_fits(cmds, page.replace("6 digit code", "Card number"), said) == cmds


def test_a_word_that_only_sounds_right():
    page = "Focused: Opera: Inbox\n" + hands.PAGE_FROM + "\n[44] button 'Steam Digest'\n[45] button 'Winter sale picks'\n    maybe we meet on friday\n"
    assert '"sail" is most likely "sale"' in hands.alike("trash the steam sail one before I spend money", page)
    assert hands.alike("open the winter sale one", page) == "" == hands.alike("write to them right here", page) == hands.alike("sell the car", page)
    assert '"sail" is most' in hands.Talk("Opera").put(page, "trash the steam sail one")[-1]["content"]


def test_full_size_after_it_was_put_on_one_half():
    half = [hands.Cmd("press", "super+left")]
    for x in ("make it full size again", "ok put it back to normal", "make it big again", "put that back how it was", "make it the whole screen"):
        assert hands.back_up(x, half) == [hands.Cmd("window", "maximize")], x
    assert hands.back_up("make the text bigger", half) is None and hands.back_up("make it full size again", [hands.Cmd("press", "f")]) is None


def test_a_code_he_read_out_is_sent_off():
    page = "Focused: Opera: Enter your code\n[30] entry \"6 digit code = ''\"\n[31] button 'Verify'\n"
    cmds = [hands.Cmd("click", "", 30), hands.Cmd("type", "482917")]
    assert hands.code_fits(cmds, page, "the code is four eight two nine one seven") [:3] == [*cmds, hands.Cmd("click", "", 31)]
    assert hands.code_fits(cmds, page + "    Pay $40.00 to Gearbox\n", "the code is four eight two nine one seven") == cmds
    assert hands.code_fits(cmds[:1] + [hands.Cmd("type", "4829")], page, "the code is four eight two nine")[-1].kind == "type"


def test_a_word_on_wiktionary_and_the_other_comic():
    assert hands._to_search("look up the word definestration on wiktionary") == "en.wiktionary.org/w/index.php?search=definestration"
    page = "Focused: Opera: xkcd\n[15] entry \"Address field = 'xkcd.com/936/'\"\n" + hands.PAGE_FROM + "\n[20] link 'Random'\n    Password strength\n"
    got = hands.to_site("Now the sandwich one, the pseudo one?", page, "Opera")
    assert got[1] == hands.Cmd("type", "xkcd sandwich pseudo") and got[-1].kind == "look"
    assert hands.the_other_one("now the password one", page) == "" == hands.the_other_one("now the second one", page) == hands.the_other_one("so what's the joke", page)


def test_the_link_called_just_that_and_two_mishearings():
    page = "Focused: Opera: Axolotl\n" + hands.PAGE_FROM + "\n[40] link 'Mole salamanders'\n[52] link 'salamander'\n[53] link 'Salamander'\n"
    said = "There's a link for salamanders on here somewhere. Go to that."
    assert hands.the_link([hands.Cmd("click", "", 40)], page, said) == [hands.Cmd("click", "", 52)]
    assert hands.the_link([hands.Cmd("click", "", 53)], page, said) == [hands.Cmd("click", "", 53)]
    assert hands.the_link([hands.Cmd("click", "", 40)], page, "open mole salamanders") == [hands.Cmd("click", "", 40)]
    assert hands.heard("Do the portage one two.") == "Do the portage one too." and hands.heard("Oak, go back to the axolotl.").startswith("ok go")
    assert hands.heard("Oak trees are cool.") == "Oak trees are cool."
    assert not hands.reads("do the portage one too", page + "    The Long Portage, due December 29\n", True) and not hands.asks_page("do the portage one too", page, True)


def test_what_may_be_pressed_over_and_over():
    assert hands.over_and_over((("click", "+"),)) and hands.over_and_over((("click", "Next month"),)) and hands.over_and_over((("press", "down"),))
    assert not hands.over_and_over((("click", "Go to page 1"),))


def test_dates_are_put_in_order_in_code():
    import datetime
    day = datetime.date(2026, 12, 25)
    page = "  My checkouts\n  Calculus Made Less AwfulDue January 4\n159 button: Renew\n  The Long PortageDue December 29\n  Drawing Hands\n  Due Dec 11\n"
    got = hands.by_date("What do I have checked out and what's due first?", page, day)
    assert got.index("December 11 (past): Drawing Hands") < got.index("December 29: The Long Portage") < got.index("January 4: Calculus")
    assert hands.by_date("open my checkouts", page, day) == "" == hands.by_date("what's due first", "Due January 4", day) == hands.by_date("open the first video", page, day)
    assert "February 28: b" not in hands.by_date("what's due next", "a due Feb 30\nb due Feb 28", day)


def test_where_a_site_puts_what_is_new():
    page = ("Focused: Opera GX: CS 201 syllabus - Coursework\n" + hands.PAGE_FROM + "\n[48] button 'Dashboard'\n[49] button 'Grades'\n[51] section 'Notifications 2'\n[60] link 'News' (selected)\n")
    assert hands.hub(page, set()) == (48, "Dashboard")
    assert hands.hub(page, {"dashboard"}) == (51, "Notifications 2")
    assert hands.hub(page, {"dashboard", "notifications 2"}) is None
    assert hands.hub(page.replace("CS 201 syllabus", "Dashboard"), set()) == (51, "Notifications 2")      # it is there already
    assert hands.hub(page.replace("section 'Notifications 2'", "section '\U0001f5142'"), {"dashboard"})[0] == 51
    assert hands.of_the_site("did they move office hours for my cs class", page)
    assert not hands.of_the_site("who wrote this article", page) and not hands.of_the_site("open the grades", page)
    assert not hands.of_the_site("did they move office hours", page.partition(hands.PAGE_FROM)[0])


def test_a_sites_menu_is_told_from_a_row_of_tools():
    top = "Focused: Opera GX: Rent - Juniper Flats residents\n" + hands.PAGE_FROM + "\n    Juniper Flats\n"
    site = top + "[48] button 'Home'\n[49] button 'Rent' (focused)\n[50] button 'Repairs'\n[51] link 'Sign out'\n    Rent\n[60] button 'Pay now'\n"
    assert hands.menu(site) == {48: "Home", 49: "Rent", 50: "Repairs"}
    assert hands.menu(top + "[1] button 'Reply'\n[2] button 'Forward'\n[3] button 'Print'\n    x\n") == {}
    assert hands.of_the_site("when's the plumber supposed to show up", site)
    assert not hands.of_the_site("when's the plumber supposed to show up", site + "[70] entry 'Message = \'my sink\''\n")      # what they typed would be gone
    assert not hands.of_the_site("open the repairs", site) and not hands.of_the_site("what does this say", site)


def test_a_section_he_named_may_be_pressed_on_the_way_to_the_answer():
    page = "Focused: Opera GX: Home - Juniper Flats\n" + hands.PAGE_FROM + "\n[48] button 'Home'\n[49] button 'Rent'\n[51] button 'Packages'\n    x\n[60] button 'Release packages'\n"
    assert hands.only_leads([hands.Cmd("click", "", 51), hands.Cmd("look", "x")], page, "any packages for me") == [hands.Cmd("click", "", 51)]
    assert hands.only_leads([hands.Cmd("click", "", 60)], page, "any packages for me") == [hands.Cmd("help")]
