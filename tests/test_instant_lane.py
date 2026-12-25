"""The instant lane and the room check in /voice. Mic, speech server, brain and desktop are fakes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_auto_desktop import SETTINGS, Pad
from test_duplex import Hear, _run, sound, world  # noqa: F401 (world is a fixture)

from autogod_code import instant, nearness, tools, voicebrain

HIM, TV = 3000, 300          # about -21 and -41 dBFS


def _desktop_files(d):
    d.mkdir(exist_ok=True)
    for stem, name, extra in (("org.gnome.Settings", "Settings", ""), ("org.gnome.Nautilus", "Files", ""),
                              ("org.gnome.TextEditor", "Text Editor", ""), ("code", "Code", ""),
                              ("codeblocks", "Code Blocks", ""), ("firefox", "Firefox", ""),
                              ("google-chrome", "Google Chrome", ""), ("org.gnome.Console", "GNOME Console", ""),
                              ("org.kde.Console", "KDE Console", ""), ("hidden", "Ghost", "NoDisplay=true\n")):
        (d / f"{stem}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\n{extra}"
                                           "[Desktop Action new]\nName=New Window\n")
    return [d]


@pytest.fixture
def known(tmp_path):
    return instant.apps(_desktop_files(tmp_path / "apps"))


@pytest.mark.parametrize("said,steps", [
    ("Open settings.", [("app", "Settings")]),
    ("Hey, can you switch to Firefox please?", [("app", "Firefox")]),
    ("open chrome", [("app", "Google Chrome")]),
    ("open nautilus", [("app", "Files")]),
    ("Open settings and go to about.", [("app", "Settings"), ("press", "about")]),
    ("go to the about page in settings", [("app", "Settings"), ("press", "about")]),
    ("go to date and time", [("press", "date and time")]),
    ("click the save button", [("press", "save")]),
    ("open files then click downloads", [("app", "Files"), ("press", "downloads")]),
])
def test_what_the_lane_takes(known, said, steps):
    assert instant.parse(said, known) == steps


@pytest.mark.parametrize("said", [
    "don't open settings", "open settings, no wait", "open settings but not the wifi part",
    "open firefox and find me flights to Boston", "open the config file in the project", "open ghost",
    "open console",                                    # two apps go by it
    "click it", "press enter", "hit escape", "did you open settings", "what's open", "click delete if it's there",
    "go to about and tell me the version", "open new window", "close firefox", "type hello in text editor",
    "settings", "", "open a pull request on the branch",
])
def test_what_goes_to_the_big_model(known, said):
    assert instant.parse(said, known) is None


@pytest.mark.parametrize("half,app", [
    ("open settings", "Settings"), ("open settings and", "Settings"), ("open settings and go to", "Settings"),
    ("open code", ""),                                 # may still be "code blocks"
    ("open code and", "Code"), ("open text", ""), ("open", ""), ("open sett", ""), ("don't open settings", ""),
    ("open settings no", ""), ("show me files", ""), ("tell me about settings", ""),
])
def test_opening_from_half_a_sentence(known, half, app):
    assert instant.opener(half, known) == app


def test_nearness(tmp_path):
    n = nearness.Nearness("m", tmp_path / "v.json")
    assert nearness.level(b"") is None and n.verdict(None) == "unsure"
    assert n.hear(sound(TV)) == "unsure" and n.usual is None          # nothing known yet: the TV doesn't set it
    assert n.hear(sound(HIM)) == "him"
    assert n.hear(sound(TV)) == "room" and n.verdict(nearness.level(sound(800))) == "unsure"
    was = n.usual
    for _ in range(20):
        n.hear(sound(TV))
    assert n.usual == was                                             # the room can't talk their level down
    assert n.hear(sound(20000)) == "him" and n.usual <= was + nearness.RISE + 0.1
    assert nearness.Nearness("m", tmp_path / "v.json").usual == pytest.approx(n.usual, abs=0.1)
    # mostly pause around the words doesn't drag the level down
    assert nearness.level(sound(HIM, 10) + sound(1, 60)) == pytest.approx(nearness.level(sound(HIM)), abs=0.1)


PAGE = """GNOME on Wayland. Open windows: gnome-control-center: Settings
Focused: gnome-control-center: Settings
-- in that window --
[1] list item 'About'
[2] push button 'Delete account'
[3] toggle button 'Wi-Fi'"""


class Desktop(Pad):
    """Pad with what the lane looks at: a connected server, and an app call that answers like desktop_linux.py."""
    def __init__(self, *pages):
        super().__init__(*(pages or (PAGE,)))
        self.servers = {"desktop": SimpleNamespace(session=object(), page=self.pages[0])}

    async def call(self, name, args, see=False):
        tool = name.rsplit("__", 1)[1]
        out = await super().call(name, args, see)
        self.servers["desktop"].page = self.page
        if tool == "app":
            return f"opened {args['name']}: its window is up as {args['name']!r}.\n{self.page}", True, []
        return out

    def said(self):
        return [(t, a.get("name", a.get("id"))) for (t, _), a in zip(self.sent, self.args)]


@pytest.fixture
def lane(world, tmp_path, monkeypatch):
    known = instant.apps(_desktop_files(tmp_path / "apps"))
    monkeypatch.setattr(instant, "apps", lambda *a: known)
    monkeypatch.setattr(tools, "AUTO_LOG", tmp_path / "auto.jsonl")
    monkeypatch.setattr(voicebrain, "quick_answer", lambda *a: "")
    desk, turns = Desktop(), []

    async def turn(app, text):
        turns.append(text)

    def run(script, auto=True):
        async def go(app, pilot, io, said, hear):
            t = app.agent.tools
            t.mcp, t.auto, t.bypass = desk, (lambda: auto), (lambda: False)
            await script(app, pilot, io, said, hear)
        _run(world, turn, go)
    return run, desk, turns


def _chat(app):
    return [(m["role"], m.get("content")) for m in app.agent.session.messages]


def test_a_command_of_his_never_reaches_the_big_model(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        hear("Open settings and go to about.", HIM)
        import time
        start = time.monotonic()
        while len(desk.sent) < 2 and time.monotonic() - start < 5:
            await pilot.pause(0.02)
        assert time.monotonic() - start < 1.2, "a last word like 'about' doesn't make it wait for more"
        await pilot.pause(0.3)
        assert turns == [] and desk.said() == [("app", "Settings"), ("click", 1)]
        assert _chat(app)[-2:] == [("user", "Open settings and go to about."),
                                   ("assistant", "Opened Settings, pressed About.")]
        assert len(said) == 1 and len(said[0].split()) < 4 and not app.busy, "one short line, and not his own click read back to him (2026-12-25)"
        hear("click wifi", HIM)                      # spoken without the hyphen, on the screen as it is
        await pilot.pause(1.0)
        assert desk.said()[-1] == ("click", 3) and turns == []
    run(script)


def test_the_app_opens_while_he_is_still_talking(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        import threading
        app.agent.tools.mark_here()
        io.on(b"S", b"")
        io.on(b"A", sound(HIM))
        await pilot.pause(0.2)
        partial = app.eye.duplex.convo.said.hear
        threading.Thread(target=partial.on_text, args=(partial, "open settings", False), daemon=True).start()
        await pilot.pause(0.4)
        assert desk.said() == [("app", "Settings")], "open before the sentence ends"
        Hear.says = "Open settings and then find me the kernel version."
        io.on(b"T", b'{"done": 0.9}')
        await pilot.pause(1.2)
        assert turns == ["Open settings and then find me the kernel version."] and desk.said() == [("app", "Settings")]
        assert any("Already done from his words: opened Settings" in str(c) for _, c in _chat(app))
    run(script)


def test_the_tv_is_not_him(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        hear("Open settings.", HIM)                  # sets their level
        await pilot.pause(1.0)
        n, t = len(desk.sent), app.agent.tools
        t.here_at = float("-inf")
        hear("Open files.", TV)
        await pilot.pause(1.0)
        assert len(desk.sent) == n and turns == ["Open files."] and not t.here()
        assert any("television" in str(c) for _, c in _chat(app))
        t.here_at = __import__("time").monotonic()   # they typed a minute ago: the TV's turn still isn't them
        assert not t.here()
        t.hands = 0
        t.mark_here()                                # their key
        assert t.here()
    run(script)


def test_the_tv_cannot_steer_or_stop_a_task(lane, world):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        go = asyncio.Event()

        async def turn(text, files):
            await go.wait()
        app.agent.turn = turn
        hear("Look into the server.", HIM)
        await pilot.pause(0.9)
        assert app.busy
        hear("Delete everything.", TV)
        await pilot.pause(0.9)
        hear("Never mind.", TV)
        await pilot.pause(0.9)
        assert app.busy and app.agent.inbox == []
        go.set()
        await pilot.pause(0.3)
    run(script)


def test_a_dangerous_label_asks_and_his_no_is_final(lane):
    run, desk, turns = lane
    asked = []

    async def script(app, pilot, io, said, hear):
        async def ask(a):
            asked.append(a.warning)
            return "no"
        app.agent.tools.ask, app.agent.tools.only_money = ask, lambda: False       # config voice_asks: all
        hear("click delete account", HIM)
        await pilot.pause(1.0)
        assert asked and "delete" in asked[0].lower() and ("click", 2) not in desk.said() and turns == []
        assert _chat(app)[-1][1].startswith("Didn't press")
    run(script)


def test_away_means_nothing_opens_from_half_a_sentence(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        app.agent.tools.fence = lambda c: ""         # never "here"
        app.eye.duplex.lane.partial("open settings")
        await pilot.pause(0.3)
        assert desk.sent == []
    run(script)


def test_no_desktop_server_no_lane(lane):
    run, desk, turns = lane
    desk.servers = {}

    async def script(app, pilot, io, said, hear):
        hear("Open settings.", HIM)
        await pilot.pause(1.0)
        assert turns == ["Open settings."] and desk.sent == []
    run(script)


def test_an_unknown_name_on_screen_presses_nothing(lane):
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        hear("go to bed", HIM)
        await pilot.pause(1.0)
        assert turns == ["go to bed"] and [t for t, _ in desk.sent] == ["snapshot"]
    run(script)


def test_about_on_screen_ends_the_sentence():
    from autogod_code import convo
    assert convo.patience("go to about", 0.9) == convo.PATIENT
    assert convo.patience("go to about", 0.9, whole=True) == convo.QUICK


def test_nothing_is_pressed_until_the_app_shows(lane):
    run, desk, turns = lane
    real = desk.call

    async def slow(name, args, see=False):
        out = await real(name, args, see)
        return (f"opened {args['name']} (x.desktop). It may take a second to show.", True, []) if name.endswith("app") else out
    desk.call = slow

    async def script(app, pilot, io, said, hear):
        hear("Open settings and go to about.", HIM)
        await pilot.pause(2.8)
        assert [t for t, _ in desk.sent] == ["app"] and turns == ["Open settings and go to about."]
    run(script)


def test_taking_turns_judges_the_voice_too(tmp_path, monkeypatch):
    from autogod_code.ui.eyewatch import EyeWatch
    monkeypatch.setattr(nearness, "HOME", tmp_path)
    eye = EyeWatch(SimpleNamespace(cfg=SimpleNamespace(), agent=SimpleNamespace(tools=SimpleNamespace(here=lambda: True))))
    eye.heard_levels.extend([0.0] * 400 + [0.7] * 8)     # a long quiet wait, then them
    assert eye._his_voice()
    eye.heard_levels.clear()
    eye.heard_levels.extend([0.0] * 400 + [0.2] * 8)     # the television: about -42 dBFS
    assert not eye._his_voice()


@pytest.mark.parametrize("text,app", [
    ("in files, go to my scratch folder and make a new folder", "Files"), ("ok in the calculator, do 3 times 4", "Calculator"),
    ("make a folder using the files app", "Files"), ("change it in files like a.py, then test", ""),
    ("fix the bug in files and commit", ""), ("in the parser, rename x to y", "")])
def test_the_app_a_job_is_asked_for_in(text, app):
    known = {"files": ("Files", set()), "calculator": ("Calculator", set())}
    assert instant.named(text, known) == app


def test_going_back_to_an_app_is_switching_to_it():
    known = {"calculator": ("Calculator", set())}
    assert instant.parse("go back to the calculator", known) == [("app", "Calculator")]
    assert instant.parse("go back to the last page", known) is None or "app" not in dict(instant.parse("go back to the last page", known))


@pytest.mark.parametrize("text,where", [
    ("turn on dark mode", "Appearance, Dark"), ("can you put it on do not disturb", "Do Not Disturb"),
    ("turn the night light off please", "Night Light"), ("alright shut the computer down", "Power Off"),
    ("turn off my laptop", "Power Off"), ("add dark mode to the site", ""), ("turn on dark mode in the app", ""),
    ("set up dark mode tests and run them all twice", ""), ("shut down the server", ""), ("turn it off", ""),
    ("why is dark mode broken", "")])
def test_a_switch_he_names_comes_with_where_it_is(text, where):
    got = instant.place(text)
    assert where in got if where else got == ""


def test_a_sentence_of_his_brings_the_browser_back_over_the_terminal(lane):
    """The check was only ever called by its own test: in a real turn the app is busy, and it was skipped."""
    run, desk, turns = lane

    async def script(app, pilot, io, said, hear):
        seen = []

        async def past(text, server):
            seen.append(text)
            return False
        app.eye.duplex.lane._past_the_terminal = past
        app.eye.duplex.lane._hands_seat = lambda: (object(), "")
        hear("make it full screen", HIM)
        await pilot.pause(0.8)
        assert seen and "full screen" in seen[0].lower()
    run(script)
