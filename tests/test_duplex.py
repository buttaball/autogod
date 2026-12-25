"""The open-mic /voice in the real app (ui/duplex.py): sound process, speech server and brain are faked."""
from __future__ import annotations

import asyncio
import json

import pytest

from autogod_code.ui import duplex as duplex_mod


class IO:
    """The voice process: plays instantly, and the test says what the mic hears."""
    def __init__(self):
        self.on = self.on_dead = None
        self.n, self.cuts, self.closed = 0, 0, False

    def start(self): pass
    def new(self, n): self.n = n
    def play(self, b): pass
    def cut(self): self.cuts += 1
    def duck(self, on): pass
    def close(self): self.closed = True


def sound(amp: int, frames: int = 20) -> bytes:
    """A steady square wave of 20 ms frames, s16le: its level is 20*log10(amp/32768) dBFS."""
    return (amp.to_bytes(2, "little", signed=True) + (-amp).to_bytes(2, "little", signed=True)) * (160 * frames)


class Hear:
    says = ""

    def __init__(self, connect, on_text):
        self.on_text = on_text

    def audio(self, b): pass
    def finish(self): self.on_text(self, Hear.says, True)
    def cancel(self): pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    from autogod_code import config, convo, talkback, voice, voicebrain, voiceio
    from autogod_code.ui import duplex
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "A"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\nvoice_server: "127.0.0.1:9"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    io, said = IO(), []
    monkeypatch.setattr(voiceio, "VoiceIO", lambda *a, **k: io)
    monkeypatch.setattr(duplex, "missing", lambda: "")
    monkeypatch.setattr(voice, "ready", lambda s: "")
    monkeypatch.setattr(convo, "Hear", Hear)
    monkeypatch.setattr(convo.Convo.__init__, "__defaults__", (convo.Convo.__init__.__defaults__[0], Hear))
    monkeypatch.setattr(voicebrain, "quick_answer", lambda *a: "")
    monkeypatch.setattr(talkback.Talkback, "_fetch_loop", lambda self: None)
    real = talkback.Talkback.add

    def add(self, s):
        said.append(s)
        real(self, s)
    monkeypatch.setattr(talkback.Talkback, "add", add)

    from autogod_code import nearness
    monkeypatch.setattr(nearness, "HOME", tmp_path)

    def hear(text, amp=3000):                       # 3000 = about -21 dBFS: them, into the headset
        Hear.says = text
        io.on(b"S", b"")
        io.on(b"A", sound(amp))
        io.on(b"T", b'{"done": 0.9}')
    return io, said, hear


def _run(world, turn, script):
    from autogod_code.ui.app import CodeApp
    io, said, hear = world

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            app.agent.turn = lambda text, files: turn(app, text)
            assert app.eye.set_hands_free(True) == ""
            await script(app, pilot, io, said, hear)
            app.eye.set_hands_free(False)
            await pilot.pause(0.1)
            assert io.closed and app.eye.duplex is None and app.speaker is None
    asyncio.run(run())


def test_answer_is_said_while_written_and_a_cut_in_is_told_to_the_brain(world):
    sent = []

    async def turn(app, text):
        sent.append(text)
        app.step_start()
        app.text("Atlas has plenty of room. ")
        await asyncio.sleep(0.2)
        app.text("Saturn is fuller. ")
        app.step_end({"content": "x"})

    async def script(app, pilot, io, said, hear):
        hear("How much room is on atlas?")
        await pilot.pause(0.8)
        assert sent == ["How much room is on atlas?"] and said == ["Atlas has plenty of room.", "Saturn is fuller."]
        dup = app.eye.duplex
        for ln in dup.talk.lines:
            ln.size, ln.whole = 48000, True
        dup.talk.lines[1].start = 48000
        dup.talk.waiting = 0
        io.on(b"L", json.dumps({"mic": 0, "out": 0.4, "n": io.n, "played": 40000, "left": 56000}).encode())
        assert dup.talk.speaking
        cuts = io.cuts
        hear("No, I meant GAMEBOX.")
        await pilot.pause(0.9)
        assert io.cuts > cuts and sent[-1] == "No, I meant GAMEBOX."
        notes = [m["content"] for m in app.agent.session.messages if "He cut in" in str(m.get("content"))]
        assert len(notes) == 1 and "plenty of" in notes[0] and "fuller" not in notes[0].split("did not hear")[0]
    _run(world, turn, script)


def test_talking_while_it_works(world):
    go = {}

    async def turn(app, text):
        go["on"] = asyncio.Event()
        app.step_start()
        app.say_step("reading the config")
        await go["on"].wait()

    async def script(app, pilot, io, said, hear):
        hear("Fix the farm.")
        await pilot.pause(0.7)
        assert app.busy
        quiet = lambda: setattr(app.eye.duplex.talk, "waiting", 0)    # noqa: E731 what was being said is over
        quiet()
        hear("How's it going?")
        await pilot.pause(0.8)
        assert said[-1] == "Reading the config." and app.agent.inbox == []
        quiet()
        hear("Also check saturn.")
        await pilot.pause(0.8)
        assert app.agent.inbox == ["Also check saturn."] and app.busy
        quiet()
        hear("Never mind.")
        await pilot.pause(0.8)
        assert not app.busy and said[-1] == "Okay, stopped."
        assert app.query_one("#prompt").value == "", "words called off don't land in the box"
        assert app.eye.hands_free, "only the task stops, not /voice"
    _run(world, turn, script)


@pytest.mark.parametrize("facts, want", [
    ([], []), (["pressing Add to cart", "typing it", "thinking it through"], []),                                  # still at it: that is no news
    (["opening Steam", "opening Steam"], ["Steam is still opening."]),                                              # and each thing once
    (["looking for the billing section", "comparing the two plans"], ["Looking for the billing section.", "Comparing the two plans."])])
def test_while_it_works_only_what_is_news(world, monkeypatch, facts, want):
    from autogod_code import quips
    assert quips.FIRST == 5.0                            # the real answer beats a filler
    monkeypatch.setattr(quips, "FIRST", 0.3)
    monkeypatch.setattr(quips, "QUIET", 0.3)
    monkeypatch.setattr(quips, "OPENS", 0.1)

    async def turn(app, text):
        app.step_start()
        for x in facts:
            app._duplex().doing(x)
            await asyncio.sleep(0.8)
            app._duplex().talk.waiting = 0               # what was being said is over
        await asyncio.sleep(0.5)

    async def script(app, pilot, io, said, hear):
        hear("Look into the server.")
        await pilot.pause(2.6)
        assert said == want
    _run(world, turn, script)


def test_a_slow_card_is_told_once(world, monkeypatch):
    from autogod_code import quips
    for k, v in (("FIRST", 0.2), ("QUIET", 0.2), ("SLOW", 0.5)):
        monkeypatch.setattr(quips, k, v)

    async def turn(app, text):
        app.step_start()
        app._duplex().doing("thinking it through")
        for _ in range(12):
            await asyncio.sleep(0.15)
            app._duplex().talk.waiting = 0

    async def script(app, pilot, io, said, hear):
        hear("Look into the server.")
        await pilot.pause(2.4)
        assert said == ["Still on it."]
    _run(world, turn, script)


def test_a_question_is_read_out_and_answered_by_voice(world):
    got = []

    async def turn(app, text):
        app.step_start()
        got.extend(await app.ask_card([{"tag": "disk", "question": "Which disk?", "multi": False, "options": [
            {"label": "Atlas", "why": ""}, {"label": "Saturn", "why": ""}]}]))

    async def script(app, pilot, io, said, hear):
        hear("Clean a disk up.")
        await pilot.pause(0.8)
        assert said[-2:] == ["Which disk?", "Atlas, or Saturn?"]
        app.eye.duplex.talk.waiting = 0
        hear("The second one.")
        await pilot.pause(0.8)
        assert got == [{"picked": ["Saturn"]}]
    _run(world, turn, script)


def test_the_voice_process_dying_goes_back_to_taking_turns(world, monkeypatch):
    from autogod_code import voice
    opened = []

    class T:
        def __init__(self, *a, **k): self.dead, self.on_level = False, None
        def open(self): opened.append(1)
        def go(self): pass
        def cancel(self): self.dead = True
        release = cancel
    monkeypatch.setattr(voice, "Talk", T)

    async def turn(app, text): pass

    async def script(app, pilot, io, said, hear):
        import threading
        threading.Thread(target=io.on_dead, args=("no mic",), daemon=True).start()
        await pilot.pause(0.9)
        assert app.eye.duplex is None and app.eye.hands_free and opened
    _run(world, turn, script)


def test_pick_option():
    from autogod_code.ui.duplex import pick_option
    ops = [{"label": "Restart now"}, {"label": "Later"}]
    assert pick_option("restart now please", ops) == 0
    assert pick_option("the second one", ops) == 1
    assert pick_option("later", ops) == 1
    assert pick_option("do it tomorrow morning instead", ops) is None


def test_the_next_thing_he_says_replaces_a_screen_job_the_big_model_is_stuck_in(world, monkeypatch):
    ran = []

    async def turn(app, text):
        ran.append(text)
        app.step_start()
        if len(ran) == 1:
            await asyncio.sleep(30)

    async def script(app, pilot, io, said, hear):
        hear("Open the email from my professor.")
        await pilot.pause(0.7)
        assert app.busy
        dup = app.eye.duplex
        dup.talk.waiting = 0
        dup.lane.gave = True
        monkeypatch.setattr(duplex_mod.hands, "maybe", lambda *a: True)
        hear("Go back to the inbox.")
        await pilot.pause(1.2)
        assert ran == ["Open the email from my professor.", "Go back to the inbox."] and app.agent.inbox == []
        assert app.query_one("#prompt").value == ""
    _run(world, turn, script)


def test_a_spoken_no_is_a_no_and_a_spoken_yes_is_a_yes(world):
    from autogod_code.tools import Ask
    from autogod_code.ui.okay import Approval, show

    async def turn(app, text): pass

    async def script(app, pilot, io, said, hear):
        got = []
        show(app, Approval(Ask(tool="desktop", title="DESKTOP click", detail="Checkout")), got.append)
        await pilot.pause(0.3)
        app.eye.duplex._was_asked = lambda: False
        hear("Yeah.")                                          # it came with the question: for what was said before it
        await pilot.pause(0.7)
        assert not got and "yes or a no" in " ".join(said), said
        app.eye.duplex._was_asked, app.eye.duplex.talk.waiting = (lambda: True), 0
        hear("Yeah, go ahead.")
        await pilot.pause(0.8)
        assert got.pop() == "yes", said
        show(app, Approval(Ask(tool="desktop", title="DESKTOP click", detail="Checkout")), got.append)
        await pilot.pause(0.3)
        app.eye.duplex.talk.waiting = 0
        hear("Nah, cancel that one, I don't want to buy it.")
        await pilot.pause(0.8)
        assert got == ["no"] and said[-1] == "Okay, I won't.", (got, said)
        for x in ("Forget it, don't send that.", "I'll cancel that, don't buy it.", "Never mind."):
            show(app, Approval(Ask(tool="desktop", title="DESKTOP click", detail="Checkout")), got.append)
            await pilot.pause(0.3)
            app.eye.duplex.talk.waiting = 0
            n = len(said)
            hear(x)
            await pilot.pause(1.8)
            assert got[-1] == "no" and said[n:] == ["Okay, I won't."], (x, got, said)
        assert len(got) == 4
    _run(world, turn, script)


def test_a_question_at_a_card_is_answered_and_the_card_goes():
    """It waited behind the card in silence: "how many unread I got"."""
    from types import SimpleNamespace as NS
    from autogod_code.ui import duplex
    from autogod_code.ui.okay import Approval, show

    def say(words):
        gone, sent, spoken = [], [], []

        class Card(Approval):
            def __init__(self): pass
            def dismiss(self, x): gone.append(x)                     # noqa: E704
        me = NS(app=NS(_okay=Card(), agent=NS(tools=NS(mark_here=lambda: None))), lane=NS(running=False), _speak=spoken.append, _was_asked=lambda: True,
                _send=lambda t, him=False: sent.append(t))
        duplex.Duplex._at_okay(me, words, True)
        return gone, sent, spoken
    assert say("How many unread I got?")[:2] == (["no"], ["How many unread I got?"])
    assert say("For it.")[0] == [] and "yes or a no" in say("For it.")[2][0]    # and it never goes unanswered
    assert say("Cancel.")[0] == ["no"]
    for x in ("yes", "Yeah, do it.", "uh okay", "Hell yeah, send it."):
        assert say(x) == (["yes"], [], []), x
    for x in ("yeah but change the subject first", "yes open the other tab", "okay what does it cost", "yeah no don't", "stop"):
        assert say(x)[0] != ["yes"], x


def test_never_mind_stops_the_job_before_it():
    from autogod_code.ui.duplex import _TAKES_BACK
    for x in ("nah never mind what's the first headline", "no wait go to hacker news", "scratch that open files"):
        assert _TAKES_BACK.match(x), x
    for x in ("no problem", "now open files", "nothing", "note down milk", "open files"):
        assert not _TAKES_BACK.match(x), x


def test_stop_it_is_for_the_stopwatch_when_nothing_is_said_or_done():
    from autogod_code import convo
    assert {"stop it", "pause"} <= convo.STOPS_IT and convo.QUIT.match("stop it") and "shut up" not in convo.STOPS_IT


def test_a_long_job_ends_with_a_word_and_an_old_click_does_not():
    import time
    from types import SimpleNamespace
    from autogod_code import quips
    from autogod_code.ui import duplex
    said = []

    def after(steps, ago=9.0, now=""):
        said.clear()
        d = SimpleNamespace(closed=False, muted=False, hears=False, asked="write my dad back", stepped_at=time.monotonic() - ago, _where=lambda: "",
                            quips=quips.Quips() if hasattr(quips, "Quips") else None, talk=SimpleNamespace(add=said.append))
        duplex.Duplex.did(d, "pressed Reply, pressed Send", now, steps)
        return list(said)
    assert after(1) == [] and len(after(6)) == 1 and after(1, now="Your reply is sent.") == ["Your reply is sent."]
