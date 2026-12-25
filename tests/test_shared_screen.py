"""The shared-screen settings (a screen several people share, like one on a server rack): fresh_after clears a used chat after a quiet spell, and
talk back (speak_url) reads a finished answer aloud, then stops on esc, a new turn, or a fresh chat."""
import asyncio
import json


def _home(tmp_path, monkeypatch, extra=""):
    from autogod_code import config   # imported BEFORE the env points here: CONFIG is fixed at import, and a later test
                                      # file that does not patch it would otherwise inherit this temp config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\n' + extra)
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")   # worked out once at import


class _FakeSpeaker:
    def __init__(self, url, voice="", device="", on_word=None, on_done=None):
        self.url, self.voice, self.device, self.said, self.stops = url, voice, device, [], 0
        self.steps = []

    def step(self, text):
        self.steps.append(text)
        return True

    def say(self, text):
        self.said.append(text)
        return True

    def stop(self):
        self.stops += 1


def _answering(app, reply):
    async def turn(text, files):
        app.agent.session.add({"role": "user", "content": text})
        app.agent.session.add({"role": "assistant", "content": reply})
    return turn


def test_fresh_after_clears_a_used_chat(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "fresh_after: 60\n")
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            assert app.cfg.fresh_after == 60
            now = [1000.0]
            app.recap.clock = lambda: now[0]
            app.recap.last_input = now[0]
            monkeypatch.setattr(app.agent, "turn", _answering(app, "The switch is fine."))
            app.start_turn("is the switch ok")
            await pilot.pause(0.3)
            first = app.agent.session
            assert any(m.get("role") == "user" for m in first.messages)
            app.query_one("#prompt").value = "half typed by the last person"
            now[0] += 30
            assert not app.recap.check() and app.recap.freshed == 0         # not quiet long enough
            now[0] += 31
            app.recap.check()
            await pilot.pause(0.3)
            assert app.recap.freshed == 1
            assert app.agent.session is not first
            assert not any(m.get("role") == "user" for m in app.agent.session.messages)
            assert app.query_one("#prompt").value == ""
            now[0] += 120                                                     # an empty chat stays as it is
            app.recap.check()
            await pilot.pause(0.1)
            assert app.recap.freshed == 1
    asyncio.run(run())


def test_fresh_after_off_by_default(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            assert app.cfg.fresh_after == 0
            app.agent.session.add({"role": "user", "content": "hi"})
            now = [5000.0]
            app.recap.clock = lambda: now[0]
            now[0] += 10 ** 6
            app.recap.check()
            await pilot.pause(0.1)
            assert app.recap.freshed == 0
    asyncio.run(run())


def test_talk_back_reads_answer_and_stops(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, 'speak_url: "http://127.0.0.1:9/v1/audio/speech"\nspeak_voice: af_heart\n'
                                 'speaker_device: rack_speaker\n')
    from autogod_code import speak
    from autogod_code.ui.app import CodeApp
    monkeypatch.setattr(speak, "Speaker", _FakeSpeaker)

    async def run():
        app = CodeApp(shot=True)
        monkeypatch.setattr(type(app), "is_headless", property(lambda self: False))   # the real app speaks, tests skip
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            monkeypatch.setattr(app.agent, "turn", _answering(app, "The server is up. It answers."))
            app.start_turn("is the server up")
            await pilot.pause(0.4)
            sp = app.speaker
            assert isinstance(sp, _FakeSpeaker) and sp.voice == "af_heart" and sp.device == "rack_speaker"
            assert sp.said == ["The server is up. It answers."]
            stops = sp.stops
            app.action_interrupt()                       # esc
            assert sp.stops == stops + 1
            app.start_turn("and the other one")                  # a new turn
            await pilot.pause(0.3)
            assert sp.stops >= stops + 2 and len(sp.said) == 2
    asyncio.run(run())


def test_talk_back_off_without_url(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp(shot=True)
        monkeypatch.setattr(type(app), "is_headless", property(lambda self: False))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            monkeypatch.setattr(app.agent, "turn", _answering(app, "hello"))
            app.start_turn("hi")
            await pilot.pause(0.3)
            assert app.speaker is None
    asyncio.run(run())



def test_steps_are_spoken_as_they_start(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, 'speak_url: "http://127.0.0.1:9/v1/audio/speech"\n')
    from autogod_code import speak
    from autogod_code.ui.app import CodeApp
    monkeypatch.setattr(speak, "Speaker", _FakeSpeaker)

    async def run():
        app = CodeApp(shot=True)
        monkeypatch.setattr(type(app), "is_headless", property(lambda self: False))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            app.tool_start("bash", json.dumps({"command": "nvidia-smi", "why": "checking the cards"}))
            app.tool_start("read", json.dumps({"path": "x"}))          # no why: nothing said
            assert app.speaker.steps == ["checking the cards"]
            app.caption_word("Check the brain now.", 1)
            cap = app.query_one("#caption")
            assert cap.display and "brain" in str(cap.render())
            app.caption_word("", -1)
            assert not cap.display
    asyncio.run(run())
