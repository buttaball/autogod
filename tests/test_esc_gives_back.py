"""esc mid-turn: messages the model had not read yet go back into the box, and their bubbles leave the chat."""
import asyncio


def _home(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))


def test_esc_gives_back_what_he_typed_mid_turn(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.widgets import UserMsg

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)

            async def forever(text, files):
                await asyncio.sleep(60)
            monkeypatch.setattr(app.agent, "turn", forever)
            app.start_turn("first")
            await pilot.pause(0.2)
            assert app.busy
            box = app.query_one("#prompt")
            box.focus()
            box.value = "also do this"
            await pilot.press("enter")
            await pilot.pause(0.1)
            box.value = "and this"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app.agent.inbox == ["also do this", "and this"] and len(app.unseen) == 2
            n = len(app.query(UserMsg))
            box.value = "half typed"
            app.action_interrupt()                    # esc: the model never read the two messages
            await pilot.pause(0.3)
            assert not app.busy
            assert app.agent.inbox == [] and app.unseen == []
            assert box.value == "also do this\n\nand this\n\nhalf typed"
            assert len(app.query(UserMsg)) == n - 2   # their bubbles left: nothing on screen looks sent
    asyncio.run(run())


def test_esc_gives_back_a_queued_message_and_its_attachment(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.widgets import UserMsg

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)

            async def forever(text, files):
                await asyncio.sleep(60)
            monkeypatch.setattr(app.agent, "turn", forever)
            app.start_turn("first")
            await pilot.pause(0.2)
            box = app.query_one("#prompt")
            box.focus()
            app.attach = ["/w/shot.png"]
            box.value = "look at this"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert app.queue == [("look at this", ["/w/shot.png"])] and app.attach == []
            n = len(app.query(UserMsg))
            app.action_interrupt()
            await pilot.pause(0.3)
            assert app.queue == [] and app.held == []
            assert box.value == "look at this" and app.attach == ["/w/shot.png"]
            assert len(app.query(UserMsg)) == n - 1
    asyncio.run(run())
