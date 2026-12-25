"""During a turn the lines already on screen never move down and never flicker up and back. The chat is pinned to the bottom, so a widget
that appears, vanishes or changes height shoves everything above it. The only move allowed is up, for real new content."""
import asyncio


def _app(tmp_path, monkeypatch, quick: bool):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui import working
    monkeypatch.setattr(working, "TIP_AFTER", 0.4)      # the tip row shows inside the test's few seconds
    from autogod_code.ui.app import CodeApp
    from autogod_code.tools import Result
    app = CodeApp()
    pause = asyncio.sleep

    async def turn(text, attach=None):
        app.agent.session.messages.append({"role": "user", "content": text})
        if quick:                          # one short thought, one short answer: the working line goes away at the end
            app.step_start()
            app.reasoning("hm")
            await pause(0.5)
            app.text("Sure.")
            await pause(0.3)
            app.step_end({"content": "Sure."})
            await pause(0.3)
            app.agent.session.messages.append({"role": "assistant", "content": "Sure."})
            return
        for i in range(5):                 # several tool steps, the first with a thinking block before it
            app.step_start()
            if i in (0, 1, 3):
                app.reasoning("let me think about what to look at first, and why")
                await pause(0.3)
            if i in (1, 3):                    # an update on the way to the tool call, after thinking: its own folded line
                app.text("Checking step %d." % i)
            app.calling()
            card = app.tool_start("bash", '{"command": "echo %d", "why": "checking step %d"}' % (i, i))
            await pause(0.4)
            app.tool_end(card, Result("out %d" % i, True, "OK", ""))
            app.step_end({"content": "Checking step %d." % i if i in (1, 3) else "", "tool_calls": [{"function": {"name": "bash", "arguments": "{}"}}]})
            await pause(0.2)
        app.step_start()
        app.reasoning("now put it together")           # a thinking-only stretch: its folded line shows, then settles
        await pause(0.3)
        app.text("All done, here is the answer.\n\nIt took five steps.")
        app.step_end({"content": "All done."})
        app.agent.session.messages.append({"role": "assistant", "content": "done"})

    app.agent.turn = turn
    return app


def _moves(rows: list[int]) -> tuple[int, int]:
    """(rows it moved down, times it moved up and then back down) over a run of screen rows."""
    down = sum(1 for a, b in zip(rows, rows[1:]) if b > a)
    flicker = 0
    for i in range(1, len(rows) - 1):
        if rows[i] < rows[i - 1] and rows[i + 1] > rows[i]:
            flicker += 1
    return down, flicker


def _run(tmp_path, monkeypatch, quick: bool) -> list[int]:
    from autogod_code.ui.widgets import UserMsg

    async def run():
        app = _app(tmp_path, monkeypatch, quick)
        rows: list[int] = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            app.query_one("#prompt").value = "do the thing"
            await pilot.pause(0.05)
            await pilot.press("enter")
            seen_busy = False
            for _ in range(400):                 # sample every 25 ms until the turn ends
                await pilot.pause(0.025)
                seen_busy = seen_busy or app.busy
                msgs = list(app.query(UserMsg))
                if seen_busy and msgs and msgs[-1].region.height:
                    rows.append(msgs[-1].region.y)
                if seen_busy and not app.busy:
                    break
            if quick:
                return rows[:-1]       # a quick reply's working line is removed as the turn ends: that one last drop is not tested here
            await pilot.pause(0.4)
            msgs = list(app.query(UserMsg))
            rows.append(msgs[-1].region.y)       # and once more after the turn is wrapped up
        return rows

    return asyncio.run(run())


def test_a_long_turn_never_pushes_earlier_lines_down(tmp_path, monkeypatch):
    rows = _run(tmp_path, monkeypatch, quick=False)
    down, flicker = _moves(rows)
    print("long turn rows:", rows, "down:", down, "flicker:", flicker)
    assert (down, flicker) == (0, 0), rows


def test_a_quick_reply_does_not_flash_a_row_in_and_out(tmp_path, monkeypatch):
    rows = _run(tmp_path, monkeypatch, quick=True)
    down, flicker = _moves(rows)
    print("quick turn rows:", rows, "down:", down, "flicker:", flicker)
    assert (down, flicker) == (0, 0), rows
