"""Scrolling up while a reply streams, and highlighting text in the chat (Jack, 2026-12-05: "i cant scroll while hes
printing", "it doesnt let me just drag my cursor and copy"). Mouse events go through App.on_event, the way the terminal
driver sends them (Pilot's mouse helpers skip it)."""
import asyncio

from textual import events


def _ev(cls, x, y, button):
    return cls(None, x, y, 0, 0, button, False, False, False, screen_x=x, screen_y=y)


def test_wheel_lets_go_while_streaming_and_a_drag_copies_without_clicking(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: lite\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    import autogod_code.ui.app as appmod
    from autogod_code.tools import Result
    from autogod_code.ui.widgets import Answer, ToolCard

    copied: list[str] = []
    monkeypatch.setattr(appmod, "copy_text", lambda app, t: copied.append(t))
    out: dict = {}

    async def drag(app, pilot, x0, x1, y):
        app.post_message(_ev(events.MouseDown, x0, y, 1))
        await pilot.pause(0.05)
        for x in range(x0 + 1, x1 + 1):
            app.post_message(_ev(events.MouseMove, x, y, 1))
        await pilot.pause(0.1)
        app.post_message(_ev(events.MouseUp, x1, y, 1))
        await pilot.pause(0.2)

    async def run():
        app = appmod.CodeApp(shot=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            for i in range(30):
                a = Answer()
                a.buf = [f"old answer number {i} with some words in it"]
                app._mount(a)
                a.done()
            card = app._mount(ToolCard("bash", '{"command": "echo hi"}', "a card"))
            card.finish(Result("line one\nline two", True, "OK", "", {}))
            live = app._mount(Answer())
            await pilot.pause(0.3)
            streaming = True

            async def pump():
                n = 0
                while streaming:
                    live.add(f"word{n} " + ("\n" if n % 8 == 7 else ""))
                    n += 1
                    app._follow()
                    await asyncio.sleep(0.03)
            task = asyncio.create_task(pump())
            await pilot.pause(0.3)
            c = app.chat
            out["following"] = c.scroll_y >= c.max_scroll_y - 2
            app.post_message(_ev(events.MouseScrollUp, 40, 20, 0))      # one wheel click: 2 rows
            await pilot.pause(0.6)
            out["after_wheel"] = (app.stick, c.max_scroll_y - c.scroll_y)
            app.jump_down()
            await pilot.pause(0.3)
            r = live.bubble.region
            y_before = c.scroll_y
            app.post_message(_ev(events.MouseDown, r.x + 2, r.y + 1, 1))
            await pilot.pause(0.4)                                      # held: the stream must not move the chat
            out["held_still"] = c.scroll_y == y_before
            app.post_message(_ev(events.MouseMove, r.x + 20, r.y + 1, 1))
            await pilot.pause(0.05)
            app.post_message(_ev(events.MouseUp, r.x + 20, r.y + 1, 1))
            await pilot.pause(0.3)
            out["copied_live"] = copied[-1] if copied else ""
            out["follows_after"] = c.scroll_y >= c.max_scroll_y - 2
            streaming = False
            await task
            c.scroll_to_widget(card, animate=False)
            await pilot.pause(0.3)
            r = card.region
            await drag(app, pilot, r.x + 2, r.x + 12, r.y)
            out["card_after_drag"] = card.open
            out["copied_card"] = copied[-1]
            out["focus_after_drag"] = app.focused.id if app.focused else None
            app.post_message(_ev(events.MouseDown, r.x + 2, r.y, 1))
            await pilot.pause(0.05)
            app.post_message(_ev(events.MouseUp, r.x + 2, r.y, 1))
            await pilot.pause(0.3)
            out["card_after_click"] = card.open

    asyncio.run(run())
    assert out["following"]
    stick, rows_up = out["after_wheel"]
    assert not stick and rows_up >= 2                 # let go, and the stream did not pull him back down
    assert out["held_still"]
    assert out["copied_live"].startswith("word0")    # letting go of a drag copies it
    assert out["follows_after"]                      # at the bottom when he let go: it follows again
    assert out["card_after_drag"] is False           # a drag over a card is not a click on it
    assert out["copied_card"].strip()
    assert out["focus_after_drag"] == "prompt"
    assert out["card_after_click"] is True           # a real click still opens it
