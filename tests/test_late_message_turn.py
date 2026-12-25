"""A message sent mid-turn that the model never picked up becomes a turn of its own when the first one ends. A stop
during that turn must not hand it back as unsent: it is in the conversation already, and they sent it a second time
A message the model has not been given yet still goes back to the box, as before."""
import asyncio


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    app = CodeApp()
    gate = asyncio.Event()

    async def turn(text, attach=None):     # like the real one: their message is in the chat before anything streams
        app.agent.session.messages.append({"role": "user", "content": text})
        await gate.wait()
        gate.clear()
        app.agent.session.messages.append({"role": "assistant", "content": "ok"})

    app.agent.turn = turn
    return app, gate


async def _send(app, pilot, text: str) -> None:
    app.query_one("#prompt").value = text
    await pilot.pause(0.05)
    await pilot.press("enter")
    await pilot.pause(0.3)


def _bubbles(app) -> list[str]:
    from autogod_code.ui.widgets import UserMsg
    return [getattr(m, "raw", "") for m in app.query(UserMsg)]


def test_a_late_message_that_became_its_own_turn_is_not_handed_back_on_a_stop(tmp_path, monkeypatch):
    async def run():
        app, gate = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            await _send(app, pilot, "first")
            await _send(app, pilot, "second, sent mid-turn")
            assert app.agent.inbox == ["second, sent mid-turn"]
            gate.set()                              # the first turn ends; the model never read the inbox
            await pilot.pause(0.6)
            assert app.busy                         # the second message is a turn of its own now
            await pilot.press("escape")
            await pilot.pause(0.6)
            users = [m["content"] for m in app.agent.session.messages if m["role"] == "user"]
            return app.query_one("#prompt").value, users, _bubbles(app)

    box, users, bubbles = asyncio.run(run())
    assert users == ["first", "second, sent mid-turn"]
    assert box == ""                                # not back in the box: it was sent
    assert "second, sent mid-turn" in bubbles       # and its bubble stays in the chat


def test_a_message_the_model_never_got_still_goes_back_to_the_box(tmp_path, monkeypatch):
    async def run():
        app, _gate = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            await _send(app, pilot, "first")
            await _send(app, pilot, "second, sent mid-turn")
            await pilot.press("escape")             # stopped while the first turn still runs
            await pilot.pause(0.6)
            users = [m["content"] for m in app.agent.session.messages if m["role"] == "user"]
            return app.query_one("#prompt").value, users, _bubbles(app)

    box, users, bubbles = asyncio.run(run())
    assert users == ["first"]
    assert box == "second, sent mid-turn"
    assert "second, sent mid-turn" not in bubbles
