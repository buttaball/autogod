"""An approval nobody answers: after ASK_TIMEOUT the card closes, nothing runs, and the model is told to work around it."""
import asyncio

from textual.app import App

from autogod_code import tools
from autogod_code.policy import Policy
from autogod_code.tools import Ask
from autogod_code.ui import app as app_mod
from autogod_code.ui import asks as asks_mod
from autogod_code.ui.okay import Approval, show, up


def test_unanswered_command_is_not_run_and_says_find_another_way(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    asked = []

    async def no_answer(req):
        asked.append(req.warning)
        return "timeout"

    t = tools.Tools(Policy([], [], tmp_path), tmp_path, no_answer)
    r = run_immediate(t.t_bash("git push --force origin main"))
    assert asked and not r.ok and r.status == "DENIED"
    assert "didn't answer" in r.text and "what was blocked" in r.text and "no terminal command" in r.text and "Don't ask for this again" in r.text


class Bare(App):
    """Just enough of CodeApp for its real ask(): the real card, pushed and closed by Textual."""
    ask, _ask_okay = app_mod.CodeApp.ask, app_mod.CodeApp._ask_okay

    def _duplex(self):                 # no open mic here
        return None
    phase, busy = "", False
    notes: list = []

    def tg_approvals_on(self):
        return False

    def set_phase(self, p):
        self.phase = p

    def chat_note(self, text, level="info"):
        self.notes.append(text)


def test_card_closes_itself_after_the_timeout(monkeypatch):
    monkeypatch.setattr(asks_mod, "ASK_TIMEOUT", 0.3)

    async def go():
        a = Bare()
        async with a.run_test() as pilot:
            task = asyncio.create_task(a.ask(Ask("bash", "RUN rm -rf x", "rm -rf x", "this deletes files")))
            await pilot.pause(0.1)
            assert up(a) is not None
            d = await task
            await pilot.pause(0.1)
            assert d == "timeout" and up(a) is None and not a.query(Approval)
            assert any("No answer" in n for n in a.notes)

    asyncio.run(go())


def test_an_answer_in_time_still_counts(monkeypatch):
    monkeypatch.setattr(asks_mod, "ASK_TIMEOUT", 5)

    async def go():
        a = Bare()
        async with a.run_test() as pilot:
            task = asyncio.create_task(a.ask(Ask("bash", "RUN x", "x", "why")))
            await pilot.pause(Approval.SETTLE + 0.1)    # a key the moment it opens is typing, not an answer
            await pilot.press("y")
            assert await task == "yes"

    asyncio.run(go())
