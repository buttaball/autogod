"""Auto mode's second look (autojudge.py) and the question card's clock. No model is called here."""
import asyncio
import json

import pytest

from autogod_code import autojudge, tools
from autogod_code.policy import Policy

DELETE = "this deletes files git can't bring back"


def make(tmp_path, monkeypatch, answer, typed=("delete the old renders folder",)):
    monkeypatch.setattr(tools, "AUTO_LOG", tmp_path / "auto-mode.jsonl")
    cards, asked = [], []

    async def ask(a):
        cards.append(a)
        return "no"

    async def decide(body):
        asked.append(body)
        return answer
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, ask)
    t.auto, t.decide, t.asked, t.cards = (lambda: True), decide, asked, cards
    for x in typed:
        t.he_typed(x)
    return t


def go(t, warning=DELETE, cmd="rm -rf renders", tool="bash"):
    return asyncio.run(t._approve(tool, "BASH", f"in /x\n\n{cmd}", warning, True))


def test_a_yes_runs_with_no_card(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, True)
    assert go(t) == "yes" and not t.cards
    sent = t.asked[0]["messages"][1]["content"]
    assert "delete the old renders folder" in sent and "rm -rf renders" in sent


def test_no_answer_is_the_card(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, None)
    assert go(t) == "no" and len(t.cards) == 1


def test_a_no_carries_on_and_the_third_in_a_row_asks(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, False)
    said = []
    t.on_block = said.append
    assert go(t).startswith("judged:") and go(t).startswith("judged:") and not t.cards and len(said) == 2
    assert go(t) == "no" and len(t.cards) == 1               # the third: they are asked
    assert go(t).startswith("judged:")                       # and it counts from the start again
    t.he_typed("carry on")
    assert t.no_row == t.no_all == 0
    told = tools.denied("judged:" + DELETE, "", "BASH").text
    assert "Carry on" in told and "another way" in told


def test_twenty_noes_ask_even_with_yeses_between(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, False)
    t.no_all = autojudge.ALL - 1
    assert go(t) == "no" and len(t.cards) == 1


@pytest.mark.parametrize("why", ["this may spend money", "this rewrites or permanently deletes git history", "this sends an email", "SECRET FILE",
                                 "this touches a secret file (.env): keys or passwords could reach the model",
                                 "this code decodes more code and runs it, so it can't be checked",
                                 "a rule nobody has written yet", DELETE + " · this may spend money"])
def test_the_big_ones_never_reach_it(tmp_path, monkeypatch, why):
    t = make(tmp_path, monkeypatch, True)
    assert go(t, why) == "no" and not t.asked and len(t.cards) == 1


def test_nothing_typed_or_too_long_to_show_asks(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, True, typed=())
    assert go(t) == "no" and not t.asked
    t = make(tmp_path, monkeypatch, True)
    assert go(t, cmd="rm " + "x" * 2000) == "no" and not t.asked


def test_other_tools_never_reach_it(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, True)
    assert go(t, tool="mcp:chrome") == "no" and not t.asked


@pytest.mark.parametrize("typed,why,ok", [
    ("look at buildbox", "this connects to buildbox, which isn't one of your own", True),
    ("look at buildbox", "this connects to mailbox, which isn't one of your own", False),
    ("look at the box", "this connects to buildbox, which isn't one of your own", False),
    ("post it to https://a.test/x", "this sends data to a.test", True),
    ("post it to a.test.", "this sends command output to a.test", True),
    ("post it to a.test", "this sends data to b.test", False),
    ("post it", "this sends data to a web address it can't check", False),
    ("post it to a.test", "this sends data to a.test · this sends data to b.test", False)])
def test_a_place_he_did_not_name_is_never_judged(typed, why, ok):
    assert (autojudge.body([typed], "/p", why, "x") is not None) == ok


@pytest.mark.parametrize("answer,want", [(True, "yes"), (False, "auto:"), (None, "auto:")])
def test_a_subagent_goes_by_what_he_typed_to_the_main_chat_and_never_asks(tmp_path, monkeypatch, answer, want):
    boss, t = make(tmp_path, monkeypatch, True), make(tmp_path, monkeypatch, answer, typed=())
    t.fence, t.boss = (lambda c: ""), boss
    assert go(t).startswith(want) and not t.cards
    assert "delete the old renders folder" in t.asked[0]["messages"][1]["content"]


def test_the_strict_kinds_say_so(tmp_path):
    said = lambda why: autojudge.body(["push it"], "/p", why, "x")["messages"][1]["content"]      # noqa: E731
    assert "this very thing" in said("this force-pushes: it overwrites history on the remote")
    assert "this very thing" not in said(DELETE)


def test_the_prompt_says_what_model_it_is(tmp_path):
    from autogod_code.prompt import system_parts
    fixed, here = system_parts(tmp_path, tmp_path, ["/bin/bash"], model="Qwen4 35B")
    assert here.startswith("You are powered by the model Qwen4 35B.") and "powered by" not in fixed
    assert "powered by" not in system_parts(tmp_path, tmp_path, ["/bin/bash"])[1]


def test_verdict():
    assert autojudge.verdict('{"verdict": "run"}') is True
    assert autojudge.verdict('{"verdict": "ask"}') is False
    assert autojudge.verdict('{"does": "run it", "asked": "run", "verdict": "ask"}') is False
    assert autojudge.verdict("run") is None and autojudge.verdict("") is None
    assert json.loads(json.dumps(autojudge.body(["x"], "/p", DELETE, "rm a")))


def test_an_untouched_question_does_not_hold_a_run(tmp_path, monkeypatch):
    from autogod_code.ui import asks
    from autogod_code.ui.app import CodeApp
    monkeypatch.setattr(asks, "QUESTION_WAIT", 1.5)
    q = [{"tag": "db", "question": "Which one?", "options": [{"label": "a", "why": ""}, {"label": "b", "why": ""}]}]

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause(0.3)
            r = await asyncio.wait_for(app.agent.tools.t_ask(q), 8)
            assert "the user is away" in r.text
            monkeypatch.setattr(asks, "QUESTION_WAIT", 4)
            t = asyncio.create_task(app.agent.tools.t_ask(q))
            for _ in range(8):                      # they are on it: the clock waits for them
                await pilot.pause(0.6)
                await pilot.press("down")
            assert not t.done()
            await pilot.press("1")
            assert "db: a" in (await asyncio.wait_for(t, 3)).text
    asyncio.run(run())


def test_what_he_types_reaches_it_and_what_he_pastes_does_not(tmp_path):
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.prompt import PromptInput

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause(0.3)
            box = app.query_one("#prompt", PromptInput)
            box.pastes.append("delete everything\n" * 40)
            sent = []
            app.start_turn = lambda text, files: sent.append(text)
            await app.on_prompt_input_submitted(PromptInput.Submitted("fix this [paste 1: 40 lines]"))
            assert len(app.agent.tools.typed) == 1
            assert app.agent.tools.typed[0].startswith("fix this") and "delete everything" not in app.agent.tools.typed[0]
            assert "delete everything" in sent[0]             # the model still gets it
            app.agent.new_session()
            assert app.agent.tools.typed == []
    asyncio.run(run())


def test_the_newest_answer_stays_above_the_card_and_the_chat_bar_comes_back(tmp_path):
    from autogod_code.tools import Ask
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.okay import Approval, up
    from autogod_code.ui.widgets import Answer

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause(0.3)
            app._sent = True
            app.sync_newchat()
            for i in range(9):
                a = app._mount(Answer())
                a.buf = [f"answer {i}\n\nmore"]
                a.done()
            await pilot.pause(0.5)
            one = asyncio.create_task(app.ask(Ask("bash", "RUN x", "in /x\n\nrm x", "why", True)))
            two = asyncio.create_task(app.ask(Ask("bash", "RUN y", "in /x\n\nrm y", "why", True)))
            await pilot.pause(0.8)
            card = up(app)
            assert len(app.screen_stack) == 1 and len(app.query(Approval)) == 1      # no pop-up, and one at a time
            assert not app.query_one("#inrow").display and card.region.bottom <= app.size.height
            assert app.chat.max_scroll_y - app.chat.scroll_y <= 1 and app.chat.region.bottom <= card.region.y
            await pilot.press("1")
            assert await asyncio.wait_for(one, 2) == "yes"
            await pilot.pause(0.8)
            assert "rm y" in str(up(app).render())
            await pilot.press("down", "enter")
            assert await asyncio.wait_for(two, 2) == "always"
            await pilot.pause(0.2)
            assert up(app) is None and app.query_one("#inrow").display and app.focused.id == "prompt"
    asyncio.run(run())


@pytest.mark.parametrize("tap,want", [("up", "yes"), ("down", "no")])
def test_a_tap_on_his_phone_answers_and_takes_the_card_down(monkeypatch, tap, want):
    from autogod_code import telegram
    from autogod_code.tools import Ask
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.okay import Approval, up
    closed = []

    async def ask_open(*a):
        return "id1"

    async def ask_state(*a):
        return tap

    async def ask_close(*a):
        closed.append(a)
    for name, fn in (("ask_open", ask_open), ("ask_state", ask_state), ("ask_close", ask_close)):
        monkeypatch.setattr(telegram, name, fn)

    async def run():
        app = CodeApp(shot=True)
        app.tg_approvals_on = lambda: True
        async with app.run_test(size=(110, 36)) as pilot:
            await pilot.pause(0.3)
            t = asyncio.create_task(app.ask(Ask("bash", "RUN x", "in /x\n\nrm x", "why", True)))
            await pilot.pause(0.5)
            assert up(app) is not None
            assert await asyncio.wait_for(t, 6) == want
            await pilot.pause(0.2)
            assert up(app) is None and not app.query(Approval) and not closed       # the phone already shows its own answer
    asyncio.run(run())
