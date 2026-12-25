"""n on the approval card opens a why box: their words go to the model with the no; empty or esc is a plain no; the
clock holds while they type; [a] says what it really allows."""
import asyncio

from autogod_code import tools
from autogod_code.policy import Policy
from autogod_code.tools import Ask
from autogod_code.ui import asks as asks_mod
from autogod_code.ui.okay import Approval, show, up

from test_ask_timeout import Bare


def ask_and(keys, monkeypatch, timeout=5):
    monkeypatch.setattr(asks_mod, "ASK_TIMEOUT", timeout)

    async def go():
        a = Bare()
        async with a.run_test() as pilot:
            task = asyncio.create_task(a.ask(Ask("bash", "RUN x", "x", "why")))
            await pilot.pause(0.1)
            assert up(a) is not None
            assert "don't ask about this again" in " ".join(r[1] for r in up(a).rows)
            await pilot.pause(Approval.SETTLE)            # a key the moment it opens is typing, not an answer
            for k in keys:
                if isinstance(k, float):
                    await pilot.pause(k)
                else:
                    await pilot.press(k)
            return await task

    return asyncio.run(go())


def test_n_then_words_then_enter_is_a_no_with_the_reason(monkeypatch):
    assert ask_and(["n", *"use the venv", "enter"], monkeypatch) == "no:use the venv"


def test_n_then_enter_or_esc_is_a_plain_no(monkeypatch):
    assert ask_and(["n", "enter"], monkeypatch) == "no"
    assert ask_and(["n", "escape"], monkeypatch) == "no"


def test_the_clock_waits_while_he_types(monkeypatch):
    # the box opens, they take longer than the whole answer window, and their words still land
    assert ask_and(["n", 0.8, "h", "i", "enter"], monkeypatch, timeout=Approval.SETTLE + 0.4) == "no:hi"


def test_the_model_gets_his_words(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])

    async def says_why(req):
        return "no:run the tests first"

    r = run_immediate(tools.Tools(Policy([], [], tmp_path), tmp_path, says_why).t_bash("git push --force origin main"))
    assert r.status == "DENIED" and 'They said why: "run the tests first"' in r.text
