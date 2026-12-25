"""Auto mode in the real app: a blocked command puts the card up, their key answers it, and an unanswered card waits for them to come back."""
import asyncio

from test_chat_holds_still import _app

from autogod_code import tools
from autogod_code.ui import asks
from autogod_code.ui.okay import Approval, show, up


def test_a_block_shows_the_card_and_his_keys_answer_it(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "AUTO_LOG", tmp_path / "auto.jsonl")

    async def run():
        app = _app(tmp_path, monkeypatch, True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            t = app.agent.tools
            assert t.auto() and not t.bypass()               # as shipped: auto mode on

            def block(why="this force-pushes: it overwrites history"):
                return asyncio.create_task(t._approve("bash", "RUN git push -f", "in /x\n\ngit push -f", why, True))

            async def answer(key):
                task = block()
                await pilot.pause(Approval.SETTLE + 0.2)
                assert "always" in [r[0] for r in up(app).rows]
                await pilot.press(key)
                return await asyncio.wait_for(task, 3)

            assert await answer("y") == "yes"
            monkeypatch.setattr(asks, "ASK_TIMEOUT", 0.3)     # they walk away
            assert (await block()).startswith("auto:") and t.away
            assert (await asyncio.wait_for(block(), 0.2)).startswith("auto:")    # no card, no wait
            monkeypatch.setattr(asks, "ASK_TIMEOUT", 60)
            await pilot.press("x")                            # they are back
            assert not t.away
            assert await answer("a") == "yes"
            assert await asyncio.wait_for(block(), 0.2) == "yes"                 # allowed for the session

    asyncio.run(run())
