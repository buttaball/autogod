"""The FIX button (v1.124.0): the first message of a fix chat, and the hard block that keeps a fix chat's write and edit
tools out of AUTOGOD's own code. Jack, 2026-11-30: the fixer changes THAT machine's setup, never AUTOGOD's code."""
import asyncio
from pathlib import Path

from rich.text import Text
from textual.app import App

from autogod_code import prompts
from autogod_code.policy import Policy, code_root
from autogod_code.sessions import Session
from autogod_code.tools import Tools
from autogod_code.ui.widgets import Notice


async def _yes(req):
    return "yes"


def _tools(root: Path, doctor: bool) -> Tools:
    t = Tools(Policy([], [], root), root, _yes)
    t.doctor = lambda: doctor
    return t


def test_prompt_has_the_error_the_facts_and_the_rules():
    p = prompts.fix_prompt("Error: seat main refused the connection", "1.124.0", "MYPC", "Windows-11", "Main",
                           "local", "C:/h/.autogod", "C:/h/.autogod/config.yaml", "C:/code/autogod")
    for must in ("Error: seat main refused the connection", "1.124.0", "MYPC", "Windows-11", "Main", "local",
                 "C:/h/.autogod/config.yaml", "C:/code/autogod", "Back up any file", "gripe tool", "change nothing",
                 "No quiet workarounds", "how to undo"):
        assert must in p, must
    assert "Never change AUTOGOD's own code at C:/code/autogod" in p


def test_doctor_chat_refuses_a_write_and_an_edit_inside_autogod_code(tmp_path, run_immediate):
    target = code_root() / "zz_fix_button_probe.txt"          # never created: the block answers first
    t = _tools(tmp_path, doctor=True)
    w = run_immediate(t.t_write(str(target), "x"))
    e = run_immediate(t.t_edit(str(code_root() / "__init__.py"), "a", "b"))
    for r in (w, e):
        assert not r.ok and r.status == "BLOCKED" and "gripe" in r.text and "fix chat" in r.text
    assert not target.exists()


def test_doctor_chat_may_write_outside_autogod_code(tmp_path, run_immediate):
    assert not str(tmp_path).startswith(str(code_root()))
    t = _tools(tmp_path, doctor=True)
    r = run_immediate(t.t_write(str(tmp_path / "cfg.yaml"), "a: 1\n"))
    assert r.ok, r.text
    assert (tmp_path / "cfg.yaml").read_text() == "a: 1\n"


def test_a_normal_chat_is_not_blocked_by_the_rule(tmp_path):
    t = _tools(tmp_path, doctor=False)
    assert t._code_blocked("EDIT x", code_root() / "__init__.py") is None
    assert _tools(tmp_path, doctor=True)._code_blocked("EDIT x", code_root() / "__init__.py") is not None


def test_doctor_flag_survives_reopening_the_chat(tmp_path, monkeypatch):
    from autogod_code import config
    monkeypatch.setattr(config, "SESSIONS", tmp_path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    s = Session.new(tmp_path, "local", doctor=True)
    s.add({"role": "user", "content": "hi"})
    assert Session.load(s.path).doctor
    plain = Session.new(tmp_path, "local")
    plain.add({"role": "user", "content": "hi"})
    assert not Session.load(plain.path).doctor


def test_fix_line_is_on_a_fixable_notice_and_a_click_on_it_calls_fix_error():
    seen = []

    class Bare(App):
        def fix_error(self, text):
            seen.append(text)

        def compose(self):
            yield Notice(Text("Error: boom"), "Error: boom")
            yield Notice(Text("all fine"))

    async def go():
        a = Bare()
        async with a.run_test() as pilot:
            fixable, plain = a.query(Notice)
            assert fixable.has_class("fixable") and not plain.has_class("fixable")
            assert "FIX" in str(fixable.render()) and "FIX" not in str(plain.render())
            fixable.add_class("warn")                               # the real one has a heavy border: the click offset counts it
            await pilot.pause()
            dx, dy = fixable.content_region.x - fixable.region.x, fixable.content_region.y - fixable.region.y
            await pilot.click(Notice, offset=(dx + 1, dy))          # the error's own line: not the mark
            assert seen == []
            await pilot.click(Notice, offset=(dx + 1, dy + fixable.content_size.height - 1))   # the FIX line
            await pilot.pause()
    asyncio.run(go())
    assert seen == ["Error: boom"]


def test_engine_seat_prompt_asks_for_a_code_bug_line_not_the_gripe_tool():
    p = prompts.fix_prompt("boom", "1.124.0", "MYPC", "Windows-11", "Claude", "claude", "h", "c", "C:/code")
    assert "CODE BUG:" in p and "gripe tool" not in p


class _St:
    def __init__(self, up, status="down"):
        self.up, self.status = up, status


class _Seat:
    def __init__(self, sid, provider="local"):
        self.id, self.label, self.provider = sid, sid.title(), provider


class _FixHost:
    """Just what _fix_seat touches: the seat, the seats, a client whose probe says who is up, and the notes."""
    def __init__(self, cur, up_ids):
        from types import SimpleNamespace
        from autogod_code.ui.commands_mixin import CommandsMixin
        seats = {s: _Seat(s) for s in ("main", "second", "fast")} | {"claude": _Seat("claude", "claude")}
        self.cfg = SimpleNamespace(seats=seats)
        self.notes = []
        host = self

        class Client:
            state = {}

            async def probe(self, seat):
                st = _St(seat.id in up_ids)
                self.state[seat.id] = st
                return st
        self.client = Client()
        self.agent = SimpleNamespace(seat=seats[cur], set_seat=lambda sid: setattr(host.agent, "seat", seats[sid]))
        self._fix_seat = CommandsMixin._fix_seat.__get__(self)

    def chat_note(self, text, level="info", fixable=None):
        self.notes.append(text)


def test_fix_chat_stays_on_a_seat_that_is_up():
    h = _FixHost("main", {"main", "second"})
    assert asyncio.run(h._fix_seat()) == "" and h.agent.seat.id == "main"


def test_fix_chat_moves_off_a_down_seat_to_a_local_one_and_says_so():
    h = _FixHost("fast", {"second", "claude"})
    moved = asyncio.run(h._fix_seat())
    assert h.agent.seat.id == "second" and "Fast is down" in moved and "Second" in moved


def test_no_fix_chat_when_no_local_brain_is_up():
    h = _FixHost("fast", {"claude"})          # a paid engine is never the stand-in
    assert asyncio.run(h._fix_seat()) is None and h.agent.seat.id == "fast" and "No brain is up" in h.notes[0]
