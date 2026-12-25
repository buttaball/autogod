"""The cloud privacy gate sits on send, not on switch (shift+tab through a cloud model got them stuck
behind a yes/no). And the /model star is a button: a click on it toggles the favourite and stays. Headless app, a
throwaway home, no model calls: the turn itself is stubbed."""
import asyncio

import pytest

from autogod_code import config


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path / "home"))
    from autogod_code import catalog
    # the cloud seats are up whether or not this machine has the claude CLI (the seat probe would mark opus DOWN
    # in the middle of a test on a box without it)
    monkeypatch.setattr(catalog, "detect_cached", lambda provider, now=None: catalog.Detected("ready"))
    import importlib
    importlib.reload(config)
    from autogod_code.ui import app as ui_app
    importlib.reload(ui_app)
    a = ui_app.CodeApp(shot=True)
    a.sent = []
    a.start_turn = lambda text, files=None: a.sent.append(text)
    yield a
    monkeypatch.undo()
    importlib.reload(config)


def _local(app):
    """A seat on their own machines. The starter config a throwaway home gets names it `local`, not the name their own setup uses."""
    return next(sid for sid, s in app.cfg.seats.items() if s.provider == "local")


async def _on_cloud(app, pilot):
    from autogod_code.llm import SeatState
    for sid in ("opus", _local(app)):
        app.client.state[sid] = SeatState(status="UP", model="m")
    app.agent.seat_id = "opus"
    await pilot.pause(0.1)


async def _type_send(app, pilot, text):
    from autogod_code.ui.prompt import PromptInput
    box = app.query_one("#prompt", PromptInput)
    box.value = text
    box.focus()
    box.submit()
    await pilot.pause(0.3)
    return box


def test_switching_to_a_cloud_model_never_asks(app):
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await _on_cloud(app, pilot)
            app.agent.seat_id = _local(app)
            app.agent.session.add({"role": "user", "content": "local history"})
            msg = app.switch_seat("opus")
            await pilot.pause(0.2)
            from autogod_code.ui.okay import up
            assert up(app) is None and app.agent.seat_id == "opus", msg
    asyncio.run(go())


def test_send_with_history_asks_and_no_keeps_the_text(app):
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await _on_cloud(app, pilot)
            app.agent.session.add({"role": "user", "content": "local history"})
            box = await _type_send(app, pilot, "secret plans")
            from autogod_code.ui.okay import up
            assert up(app) is not None and "Anthropic" in up(app).title_
            await pilot.pause(0.7)            # a key the moment it opens is typing, not an answer
            await pilot.press("n")
            await pilot.pause(0.2)
            assert app.sent == [] and box.value == "secret plans"
            box = await _type_send(app, pilot, "secret plans")
            await pilot.pause(0.7)
            await pilot.press("y")
            await pilot.pause(0.3)
            assert app.sent == ["secret plans"]
            await _type_send(app, pilot, "second message")     # a yes holds for this chat
            assert up(app) is None and app.sent[-1] == "second message"
    asyncio.run(go())


def test_new_chat_on_cloud_asks_once(app):
    """A fresh chat asks too; a yes sends it."""
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await _on_cloud(app, pilot)
            await _type_send(app, pilot, "hello")
            from autogod_code.ui.okay import up
            assert up(app) is not None and app.sent == []
            await pilot.pause(0.7)
            await pilot.press("y")
            await pilot.pause(0.3)
            assert app.sent == ["hello"]
    asyncio.run(go())


def test_incognito_never_sends_to_the_cloud(app):
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await _on_cloud(app, pilot)
            app.agent.session.incognito = True
            box = await _type_send(app, pilot, "private")
            assert app.sent == [] and box.value == "private"
    asyncio.run(go())


def test_clicking_the_star_toggles_the_favourite_and_stays(app):
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause(0.3)
            from autogod_code.ui.screens import ModelPicker, StarList
            favs = []
            rows = app.model_rows() if hasattr(app, "model_rows") else None
            assert rows is not None, "the picker's row builder moved"
            app.push_screen(ModelPicker(app.model_rows, lambda sid: favs.append(sid)))
            await pilot.pause(0.3)
            ol = app.screen.query_one(StarList)
            row_y = next(i for i in range(ol.option_count) if not ol.get_option_at_index(i).id.startswith("h-"))
            first = ol.get_option_at_index(row_y).id
            await pilot.click(StarList, offset=(3, row_y))
            await pilot.pause(0.2)
            assert isinstance(app.screen, ModelPicker) and favs == [first]
    asyncio.run(go())


def test_a_provider_that_had_the_chat_asks_again_for_newer_local_messages(app):
    """Opus had this chat once; then they said more on a local seat. Sending to Opus again would hand those over: it asks.
    With nothing new since Opus's last turn it just sends."""
    async def go():
        async with app.run_test(size=(110, 40)) as pilot:
            await _on_cloud(app, pilot)
            s = app.agent.session
            s.add({"role": "user", "content": "asked opus"})
            s.add({"role": "assistant", "content": "opus answered"})
            s.set_engine("claude", "sess-1", 2)
            await _type_send(app, pilot, "nothing new in between")
            from autogod_code.ui.okay import up
            assert up(app) is None and app.sent == ["nothing new in between"]
            s.add({"role": "user", "content": "private thing said on main"})
            s.add({"role": "assistant", "content": "main answered"})
            box = await _type_send(app, pilot, "back to opus")
            assert up(app) is not None
            await pilot.pause(0.7)            # a key the moment it opens is typing, not an answer
            await pilot.press("n")
            await pilot.pause(0.2)
            assert app.sent == ["nothing new in between"] and box.value == "back to opus"
    asyncio.run(go())
