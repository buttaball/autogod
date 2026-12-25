"""Red team of the open-mic conversation logic and its wiring."""
from __future__ import annotations

import asyncio
import threading
import time

from test_convo import Hear, Talk
from test_duplex import Hear as AppHear
from test_duplex import _run, world  # noqa: F401 (fixture)

from autogod_code import talkback


class Asking(Talk):
    def __init__(self, **kw):
        super().__init__(busy=True, **kw)
        self.h.asking = lambda: True


def test_a_yes_to_a_question_card_is_not_swallowed_as_a_nod():
    for said in ("Yes.", "Sure.", "Okay."):
        assert Asking().whole(said) == [("send", said)], said
    assert Asking(talking=True, line="Delete them? Yes, or no?").whole("Yeah.") == [], "over the question: a nod"


def test_status_words_inside_a_real_request_reach_the_task():
    for said in ("How long is the saturn uptime?", "What are you doing to the config?",
                 "Are you done with atlas or saturn?"):
        assert Talk(busy=True).whole(said) == [("send", said)], said
    for said in ("How's it going?", "Are you done yet?", "How much longer is it gonna take?", "Hey, you still there?"):
        assert Talk(busy=True).whole(said) == [("status", said)], said


def test_one_word_of_its_own_voice_neither_stops_it_nor_is_sent():
    a = Talk(talking=True, line="Atlas has plenty of room.")
    assert a.whole("Atlas.") == []
    assert Talk(talking=True, line="Say stop when you want.").whole("Stop.")[0] == ("cut",)
    assert Talk(talking=True, line="Atlas has plenty of room.").whole("Saturn.")[-1] == ("send", "Saturn.")


def test_speech_that_starts_while_he_is_already_talking_makes_way():
    a = Talk(line="Atlas has plenty of room.")
    a.go("start", b"")
    a.h.talking = True                                    # the answer begins while they are mid-sentence
    a.go("audio", b"\2\2")
    assert ("duck", True) in a.h.log
    a.says("Actually check saturn")
    assert ("cut",) in a.h.log


def test_echo_of_the_sentence_just_finished_is_still_known():
    class IO:
        def new(self, n): pass
        def play(self, b): pass
        def cut(self): pass

    real = talkback.Talkback._fetch_loop
    talkback.Talkback._fetch_loop = lambda self: None
    try:
        t = talkback.Talkback("http://127.0.0.1:9/x", "v", IO())
        t.add("Atlas has plenty of room.")
        t.waiting = 0
        t._quiet()
        t.add("Saturn is fuller.")
        assert "plenty of room" in t.recent() and t.heard() == ""
    finally:
        talkback.Talkback._fetch_loop = real


def test_a_dead_voice_server_is_reported():
    class IO:
        def new(self, n): pass
        def play(self, b): pass
        def cut(self): pass

    bad = []
    t = talkback.Talkback("http://127.0.0.1:9/x", "v", IO(), timeout=1.0)
    t.on_fail = bad.append
    t.add("Atlas is fine.")
    end = time.monotonic() + 5
    while not bad and time.monotonic() < end:
        time.sleep(0.02)
    t.close()
    assert bad and not t.speaking


def test_hush_in_a_gap_keeps_the_rest_of_the_reply_quiet(world):
    async def turn(app, text):
        app.step_start()
        app.text("Atlas has plenty of room. ")
        await asyncio.sleep(1.5)
        app.text("Saturn is fuller. ")
        app.step_end({"content": "x"})

    async def script(app, pilot, io, said, hear):
        hear("How much room is on atlas?")
        await pilot.pause(0.4)
        app.eye.duplex.talk.waiting = 0                   # sentence one is over, two isn't written yet
        hear("Be quiet.")
        await pilot.pause(1.8)
        assert "Saturn is fuller." not in said, said
    _run(world, turn, script)


def test_never_mind_takes_the_approval_card_down_as_a_no(world):
    from autogod_code.tools import Ask
    from autogod_code.ui.okay import up
    got = []

    async def turn(app, text):
        app.step_start()
        got.append(await app.ask(Ask(tool="bash", title="RUN rm x", detail="rm x")))

    async def script(app, pilot, io, said, hear):
        hear("Clean a disk up.")
        await pilot.pause(0.8)
        assert up(app) is not None
        for word in ("Yes.", "Yes, approve it."):
            app.eye.duplex.talk.waiting = 0
            hear(word)
            await pilot.pause(0.7)
            assert up(app) is not None and not got, "a voice never approves"
        app.eye.duplex.talk.waiting = 0
        hear("Never mind.")
        await pilot.pause(0.9)
        assert not app.busy and up(app) is None and "yes" not in got
    _run(world, turn, script)


def test_yes_by_voice_answers_the_question_card(world):
    got = []

    async def turn(app, text):
        app.step_start()
        got.extend(await app.ask_card([{"tag": "disk", "question": "Clean it?", "multi": False, "options": [
            {"label": "Yes", "why": ""}, {"label": "No", "why": ""}]}]))

    async def script(app, pilot, io, said, hear):
        hear("Clean a disk up.")
        await pilot.pause(0.8)
        app.eye.duplex.talk.waiting = 0
        hear("Yes.")
        await pilot.pause(0.8)
        assert got == [{"picked": ["Yes"]}]
    _run(world, turn, script)


def test_a_no_does_not_pick_the_option_it_names():
    from autogod_code.ui.duplex import pick_option
    ops = [{"label": "Restart now"}, {"label": "Later"}]
    assert pick_option("don't restart now", ops) is None
    assert pick_option("not the first one", ops) is None
    assert pick_option("no", [{"label": "Yes"}, {"label": "No"}]) == 1
    assert pick_option("restart now", ops) == 0


def _quick(world, monkeypatch, script):
    from autogod_code import voicebrain
    from autogod_code.config import Config
    gate = threading.Event()

    def quick(server, text, history=None):
        if text.startswith("What's"):
            gate.wait(3)
            return "Paris."
        return ""
    monkeypatch.setattr(voicebrain, "quick_answer", quick)
    monkeypatch.setattr(Config, "autocomplete_server", "http://127.0.0.1:9", raising=False)
    sent = []

    async def turn(app, text):
        sent.append(text)

    async def go(app, pilot, io, said, hear):
        app.cfg.autocomplete_server = "http://127.0.0.1:9"
        app.start_predict = app.start_learn = lambda: None
        hear("What's the capital of France?")
        await pilot.pause(0.8)
        assert app.busy
        await script(app, pilot, hear, gate, sent)
    _run(world, turn, go)


def test_words_said_while_the_quick_answer_is_thinking_are_not_stranded(world, monkeypatch):
    async def script(app, pilot, hear, gate, sent):
        hear("Also check saturn.")
        await pilot.pause(0.8)
        gate.set()
        await pilot.pause(0.8)
        assert sent == ["Also check saturn."] and app.agent.inbox == []
    _quick(world, monkeypatch, script)


def test_never_mind_during_the_quick_answer_does_not_leave_it_busy_for_good(world, monkeypatch):
    async def script(app, pilot, hear, gate, sent):
        hear("Never mind.")
        await pilot.pause(0.8)
        gate.set()
        await pilot.pause(0.5)
        assert not app.busy
    _quick(world, monkeypatch, script)


def test_short_phrases_are_nods_too():
    for said in ("Got it.", "Makes sense.", "I see.", "Okay, that makes sense.", "Yeah, got it."):
        assert Talk(talking=True, line="Atlas has plenty of room.").whole(said) == [], said
    assert Talk(talking=True, line="Atlas has room.").whole("I see two disks.")[-1][0] == "send"


def test_a_nod_turns_it_back_up_before_he_has_paused():
    a = Talk(talking=True, line="Atlas has plenty of room.")
    a.go("start", b"")
    a.says("Mm-hmm.")
    assert a.h.log == [("duck", True), ("duck", False)]


def test_an_answer_that_lands_while_he_is_talking_waits_for_him(world):
    async def turn(app, text):
        app.step_start()
        await asyncio.sleep(0.6)
        app.text("Atlas has plenty of room. ")
        app.step_end({"content": "x"})

    async def script(app, pilot, io, said, hear):
        hear("How much room is on atlas?")
        await pilot.pause(0.3)
        io.on(b"S", b"")                                  # they go on while the answer is written
        io.on(b"A", b"\0" * 320)
        await pilot.pause(1.2)
        assert said == [], "nothing is said over him"
        AppHear.says = "Mm-hmm."
        io.on(b"T", b'{"done": 0.9}')
        await pilot.pause(1.0)
        assert said == ["Atlas has plenty of room."]
        assert not [m for m in app.agent.session.messages if "He cut in" in str(m.get("content"))]
        assert [m["content"] for m in app.agent.session.messages if m.get("content") == "Mm-hmm."] == []
    _run(world, turn, script)


def test_the_cut_in_note_says_what_he_did_not_hear(world):
    import json

    async def turn(app, text):
        app.step_start()
        app.text("Atlas has plenty of room. Saturn is fuller. ")
        app.step_end({"content": "x"})

    async def script(app, pilot, io, said, hear):
        hear("How much room is on atlas?")
        await pilot.pause(0.8)
        dup = app.eye.duplex
        for ln in dup.talk.lines:
            ln.size, ln.whole = 48000, True
        dup.talk.lines[1].start = 48000
        dup.talk.waiting = 0
        io.on(b"L", json.dumps({"mic": 0, "out": 0.4, "n": io.n, "played": 40000, "left": 56000}).encode())
        await pilot.pause(0.1)
        hear("No, I meant GAMEBOX.")
        await pilot.pause(0.9)
        note = next(m["content"] for m in app.agent.session.messages if "He cut in" in str(m.get("content")))
        heard, missed = note.split("did not hear")
        assert "plenty of" in heard and "fuller" not in heard and "Saturn is fuller." in missed, note
    _run(world, turn, script)


def test_a_slow_quick_answer_does_not_chop_the_filler_off(world, monkeypatch):
    async def script(app, pilot, hear, gate, sent):
        dup = app.eye.duplex
        await pilot.pause(0.6)
        dup.talk.step("Looking for the billing section.")
        await pilot.pause(0.2)
        assert dup.talk.speaking
        cuts = world[0].cuts
        gate.set()
        await pilot.pause(0.6)
        assert world[1][-1] == "Paris." and world[0].cuts == cuts
    _quick(world, monkeypatch, script)
