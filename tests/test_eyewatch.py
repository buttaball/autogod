"""The rack camera in the chat (ui/eyewatch.py, config eye_events): rackeye's walk-in greeting shows as AUTOGOD's
words, the mic opens hands-free, words that stop get sent like Enter, the answer is followed by another window,
silence closes it, a cough doesn't send, and a used quiet chat is cleared before a new visitor's greeting."""
import asyncio
import json


def _home(tmp_path, monkeypatch, events):
    from autogod_code import config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        f'recap_after: 0\nvoice_server: "127.0.0.1:9"\neye_events: {json.dumps(str(events))}\n')   # JSON quoting: a Windows path's backslashes stay literal
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")


class FakeTalk:
    made: list = []

    def __init__(self, server="", on_text=None, on_status=None, device=""):
        self.on_text, self.dead, self.released, self.before, self.on_level = on_text, False, False, "", None
        FakeTalk.made.append(self)

    def open(self):
        pass

    def go(self):
        pass

    def release(self):
        self.released = True

    def cancel(self):
        self.dead = True

    def hear(self, text, final=False):        # what the speech server would send, from its thread
        import threading
        for _ in range(10):                   # the mic meter: a voice in the headset
            if self.on_level:
                self.on_level(0.7)
        threading.Thread(target=self.on_text, args=(text, final), daemon=True).start()   # call_from_thread needs the loop free


def _greet(events, text):
    with open(events, "a") as f:
        f.write(json.dumps({"t": 1, "kind": "greeted", "text": text}) + "\n")


def test_greeting_then_hands_free_conversation(tmp_path, monkeypatch):
    events = tmp_path / "events.jsonl"
    events.write_text(json.dumps({"kind": "arrive"}) + "\n")        # old lines are never replayed
    _home(tmp_path, monkeypatch, events)
    from autogod_code import voice
    from autogod_code.ui import eyewatch
    from autogod_code.ui.app import CodeApp
    FakeTalk.made = []
    monkeypatch.setattr(voice, "Talk", FakeTalk)
    monkeypatch.setattr(voice, "ready", lambda server: "")
    monkeypatch.setattr(eyewatch, "END_QUIET", 0.3)

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            assert app.cfg.eye_events == str(events)
            assert not FakeTalk.made and not app.agent.session.messages

            sent = []

            async def turn(text, files):
                sent.append(text)
                app.agent.session.add({"role": "user", "content": text})
                app.agent.session.add({"role": "assistant", "content": "Loud and clear."})
            monkeypatch.setattr(app.agent, "turn", turn)

            _greet(events, "Late night visitor. What brings you to my rack?")
            await pilot.pause(0.8)
            msgs = app.agent.session.messages
            assert msgs[-1] == {"role": "assistant", "content": "Late night visitor. What brings you to my rack?"}
            assert len(FakeTalk.made) == 1, "the mic opens after the greeting"
            t = FakeTalk.made[0]
            assert app.voice.listening.startswith("● listening")

            t.hear("can you")
            await pilot.pause(0.1)
            assert app.query_one("#prompt").value == "can you"
            t.hear("can you hear me")
            await pilot.pause(0.6)
            assert t.released, "quiet after words ends it"
            t.hear("can you hear me", final=True)
            await pilot.pause(1.0)
            assert sent == ["can you hear me"]
            assert app.query_one("#prompt").value == ""

            await pilot.pause(5.5)                 # the answer is done (nothing speaking): listen again
            assert len(FakeTalk.made) == 2, "a new window after the answer"
            t2 = FakeTalk.made[1]
            t2.hear("uh", final=True)              # a cough: not sent, the window carries on
            await pilot.pause(0.6)
            assert sent == ["can you hear me"]
            assert len(FakeTalk.made) == 3
            eyewatch.LISTEN = 30.0
            ew = app.eye
            ew.until = ew.window = 0.0             # the window runs out with nobody talking
            await pilot.pause(0.6)
            assert FakeTalk.made[2].dead and ew.talk is None
            assert not app.voice.listening.startswith("● listening")

            ew.last_use -= 120                     # long quiet, then somebody new walks in: clean chat
            _greet(events, "Hey there. Keep your hands off the rack.")
            await pilot.pause(0.8)
            assert app.agent.session.messages == [{"role": "assistant",
                                                   "content": "Hey there. Keep your hands off the rack."}]

    asyncio.run(run())


def test_off_without_eye_events(tmp_path, monkeypatch):
    from autogod_code import config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            assert app.cfg.eye_events == "" and app.eye.path == ""

    asyncio.run(run())


def test_voice_command_hands_free_loop(tmp_path, monkeypatch):
    """/voice: no camera, the mic opens at once, one word is enough, it answers through the Kokoro beside the
    speech server, listens again after, and /voice again closes it."""
    from autogod_code import config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\nvoice_server: "10.0.0.7:11470"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code import voice
    from autogod_code.ui import eyewatch
    from autogod_code.ui.app import CodeApp
    FakeTalk.made = []
    monkeypatch.setattr(voice, "Talk", FakeTalk)
    monkeypatch.setattr(voice, "ready", lambda server: "")
    monkeypatch.setattr(eyewatch, "END_QUIET", 0.3)

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            assert app.speak_url() == ""                       # off: no talk back
            said = []
            monkeypatch.setattr(app, "say_answer", lambda: said.append(app.speak_url()))
            sent = []

            async def turn(text, files):
                sent.append(text)
                app.agent.session.add({"role": "user", "content": text})
                app.agent.session.add({"role": "assistant", "content": "Yep."})
            monkeypatch.setattr(app.agent, "turn", turn)

            await app.command("/voice")
            await pilot.pause(0.6)
            assert app.eye.hands_free and len(FakeTalk.made) == 1, "the mic opens with no greeting"
            assert app.eye.bar.on, "/voice opens the caption bar over the desktop"
            fed = []
            monkeypatch.setattr(app.eye.bar, "_send", fed.append)
            app.eye.caption_you("open the door")
            app.caption_word("It is open.", 1)
            assert fed == [{"you": "open the door"}, {"said": "It is open.", "k": 1}]
            assert app.query_one("#left").has_class("voicing") and app.query_one("#orb").display, "the orb screen"
            assert app.speak_url() == "http://10.0.0.7:11474/v1/audio/speech"
            assert app.agent.session.messages[-1] == {"role": "user", "content": eyewatch.VOICE_ON_NOTE}
            steps = []
            monkeypatch.setattr(app, "_speaker", lambda: steps.append(1))
            said = []
            monkeypatch.setattr(app, "_speaker", lambda: type("S", (), {"step": lambda self, w: said.append(w)})())
            monkeypatch.setattr(type(app), "is_headless", property(lambda self: False))   # say_step skips headless apps
            from autogod_code import speak
            app._voice_filled = False
            app.say_step("reading the file")
            app.say_step("reading another file")
            assert len(said) == 1 and said[0] in speak.FILLERS, "one word that it is on it, never the steps"
            monkeypatch.setattr(type(app), "is_headless", property(lambda self: True))
            t = FakeTalk.made[0]
            t.hear("hello")
            await pilot.pause(0.6)
            assert t.released
            t.hear("hello", final=True)                        # one word is enough in /voice
            await pilot.pause(1.0)
            assert sent == ["hello"]
            assert app.agent.tools.here(), "his words count as him being here (auto mode)"

            await pilot.pause(5.5)
            assert len(FakeTalk.made) == 2, "listens again after the answer"
            assert not app.chat.display, "the stage draws the captions; the chat and its cards stay hidden"
            orb = app.query_one("#orb")
            orb.captions.said("Yep, all good.", 1)
            await pilot.pause(0.6)
            shown = [" ".join(w for w, _, _ in ln) for ln in orb.captions.frame()]
            assert shown == ["hello", "", "Yep, all"], shown
            await pilot.press("escape")                       # esc leaves voice mode: the stage fades out first
            await pilot.pause(0.2)
            assert app.query_one("#left").has_class("voicing") and orb.leaving_at is not None
            await pilot.pause(0.8)
            assert app.agent.session.messages[-1] == {"role": "user", "content": eyewatch.VOICE_OFF_NOTE}
            assert not app.eye.hands_free and FakeTalk.made[1].dead and app.eye.talk is None
            assert not app.eye.bar.on and app.eye.bar.p is None
            assert not app.query_one("#left").has_class("voicing") and not app.query_one("#orb").display
            assert app.speak_url() == ""
            await pilot.pause(1.0)
            assert len(FakeTalk.made) == 2, "off stays off"

    asyncio.run(run())


def test_kokoro_beside():
    from autogod_code.speak import beside
    assert beside("100.64.0.0:11470") == "http://100.64.0.0:11474/v1/audio/speech"
    assert beside("") == "" and beside("/run/user/1000/stt-kyutai.sock") == ""


def test_split_mouse_report_never_stays_in_the_box(tmp_path, monkeypatch):
    """A mouse report whose ESC timed out types '[<35;40;12M' into the box; it is taken straight back out, and
    /voice waits longer for the rest of an escape sequence while it is on."""
    from autogod_code import config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\nvoice_server: "10.0.0.7:11470"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from textual import constants
    from autogod_code import voice
    from autogod_code.ui.app import CodeApp
    monkeypatch.setattr(voice, "Talk", FakeTalk)
    monkeypatch.setattr(voice, "ready", lambda server: "")
    before = constants.ESCAPE_DELAY

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            box = app.query_one("#prompt")
            box.focus()
            await pilot.press(*"hey [<35;40;12Mthere")
            await pilot.pause(0.2)
            assert box.value == "hey there"
            await app.command("/voice")
            assert constants.ESCAPE_DELAY == 0.35
            await app.command("/voice")
            assert constants.ESCAPE_DELAY == before

    asyncio.run(run())


def test_voice_gist():
    from autogod_code.speak import gist
    assert gist("Sure. Class is at ten. Then the study group at two.") == "Sure. Class is at ten."
    assert gist("Yep.") == "Yep."
    assert "x = 1" not in gist("```py\nx = 1\n```")       # code is never read out


def test_voice_brain_answers_small_talk_itself(tmp_path, monkeypatch):
    """/voice with a voice brain (the autocomplete server): small talk is answered by it and lands in the chat;
    anything it passes on goes to the big brain as a normal turn."""
    from autogod_code import config, voicebrain
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\nvoice_server: "10.0.0.7:11470"\nautocomplete_server: "http://10.0.0.7:11473"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code import voice
    from autogod_code.ui.app import CodeApp
    FakeTalk.made = []
    monkeypatch.setattr(voice, "Talk", FakeTalk)
    monkeypatch.setattr(voice, "ready", lambda server: "")
    monkeypatch.setattr(voicebrain, "quick_answer", lambda server, said, history=None: "Yes, I'm here." if said == "you there" else "")

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            monkeypatch.setattr(app, "say_answer", lambda: None)
            monkeypatch.setattr(app, "start_predict", lambda: None)
            sent = []

            async def turn(text, files):
                sent.append(text)
                app.agent.session.add({"role": "user", "content": text})
                app.agent.session.add({"role": "assistant", "content": "On it."})
            monkeypatch.setattr(app.agent, "turn", turn)
            await app.command("/voice")
            await pilot.pause(0.4)
            app.start_turn("you there")
            await pilot.pause(0.5)
            assert sent == [] and app.agent.session.messages[-2:] == [
                {"role": "user", "content": "you there"}, {"role": "assistant", "content": "Yes, I'm here."}]
            assert not app.busy
            app.start_turn("restart strata")
            await pilot.pause(0.5)
            assert sent == ["restart strata"], "anything it passes on is a normal turn"
            await app.command("/voice")
    asyncio.run(run())


def test_quick_answer_never_takes_work():
    from autogod_code import voicebrain
    asked = []

    def brain(messages):
        asked.append(messages[-1]["content"])
        return "Sure thing! \U0001F60A"
    for said in ("check the disk on atlas", "what time is it", "push it", "restart strata", "look at @foo.py", "log in for me",
                 "can you sign in for me", "press the red button", "can you scroll for me", "can you fill out the form"):
        assert voicebrain.quick_answer(brain, said) == "", said          # "I can't log in for you"
    assert asked == [], "those never even reach the model"
    assert voicebrain.quick_answer(brain, "thanks man") == "Sure thing!"


def test_voice_brain_comments_on_long_turns(tmp_path, monkeypatch):
    """/voice: after COMMENT_EVERY quiet seconds a step gets one spoken line on how it's going; not before, never
    two at once, and not once the turn is over."""
    from autogod_code import config, voicebrain
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\nvoice_server: "10.0.0.7:11470"\nautocomplete_server: "http://10.0.0.7:11473"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code import voice
    from autogod_code.ui.app import CodeApp
    FakeTalk.made = []
    monkeypatch.setattr(voice, "Talk", FakeTalk)
    monkeypatch.setattr(voice, "ready", lambda server: "")
    asked = []
    monkeypatch.setattr(voicebrain, "comment", lambda whys: asked.append(list(whys)) or "Editing it now.")

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            await app.command("/voice")
            await pilot.pause(0.3)
            said = []
            monkeypatch.setattr(app, "_speaker", lambda: type("S", (), {"step": lambda self, w: said.append(w)})())
            monkeypatch.setattr(type(app), "is_headless", property(lambda self: False))
            app.busy, app._voice_filled, app._voice_whys = True, True, []
            app._voice_said_at = __import__("time").monotonic()
            app.say_step("reading the config")
            await pilot.pause(0.2)
            assert said == [] and asked == [], "too soon after the last line"
            app._voice_said_at -= voicebrain.COMMENT_EVERY
            app.say_step("editing speak.py")
            app.say_step("running the tests")             # one at a time: this one waits for the next window
            await pilot.pause(0.3)
            assert said == ["Editing it now."] and asked == [["reading the config", "editing speak.py"]]
            app._voice_said_at -= voicebrain.COMMENT_EVERY
            app.busy = False                               # the answer came first: a late line is dropped
            app.say_step("one more")
            await pilot.pause(0.3)
            assert said == ["Editing it now."]
            monkeypatch.setattr(type(app), "is_headless", property(lambda self: True))
            await app.command("/voice")
    asyncio.run(run())


def test_quick_answer_never_takes_follow_ups():
    """ after the web answer went to the small model, which said "what"."""
    from autogod_code import voicebrain
    asked = []

    def brain(messages):
        asked.append(messages)
        return "Sure."
    for said in ("tell me about that", "which accounts", "what do you mean", "and then what", "how do I fix them"):
        assert voicebrain.quick_answer(brain, said) == "", said
    assert asked == []
    history = [{"role": "user", "content": "how's the farm"}, {"role": "assistant", "content": "Two accounts need you."},
               {"role": "assistant", "content": "", "tool_calls": [{}]}]
    assert voicebrain.quick_answer(brain, "thanks man", history) == "Sure."
    assert asked[0][1:] == [{"role": "user", "content": "how's the farm"},
                            {"role": "assistant", "content": "Two accounts need you."},
                            {"role": "user", "content": "thanks man"}], "the small model sees the recent talk"
