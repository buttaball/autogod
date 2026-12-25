import asyncio

from textual.widget import Widget

from autogod_code import smoke, tendrils, wallpaper


class Row(wallpaper.SmokeLines, Widget):
    DEFAULT_CSS = "Row { height: 3; }"

    def __init__(self, log):
        super().__init__()
        self.log_lines = log

    def render_line(self, y):
        self.log_lines.append(self)
        return super().render_line(y)


def test_scrolling_the_chat_redraws_the_smoke_in_its_messages(tmp_path, monkeypatch):
    """The smoke stays put on the screen and holds still while they scroll, so the messages that slid under it must
    redraw right away, or they carry the smoke from where they were until the next smoke frame."""
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: lite\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    drawn: list = []

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(150, 44)) as pilot:
            rows = [Row(drawn) for _ in range(40)]
            await app.chat.mount_all(rows)
            for _ in range(150):                      # the new-chat tendrils fade in first and redraw everything
                await pilot.pause(0.1)
                if tendrils.ready() and tendrils.STATE["fade"] > 0.99:
                    break
            for _ in range(150):                      # every band width is built in a thread, and each one that
                await pilot.pause(0.1)                # lands redraws everything: wait them out, or one finishes
                if not smoke._pending:                # inside the measurement below and reads as an idle redraw
                    break
            await pilot.pause(1.0)
            app.motion.hold(30)                       # the smoke holds still, as it does while they scroll
            await pilot.pause(0.3)
            drawn.clear()
            await pilot.pause(0.3)
            idle = len(drawn)
            drawn.clear()
            app.chat.scroll_to(y=3, animate=False)    # one row: the rest stay on screen, one row higher
            await pilot.pause(0.2)
            return idle, len(drawn), app.chat.region.height

    idle, after, height = asyncio.run(run())
    assert idle == 0                                  # held: nothing redraws by itself
    assert after >= height - 4                        # not just the row that came into view: all of it


def test_scrolling_leaves_the_rows_far_off_screen_alone(tmp_path, monkeypatch):
    """A long chat has hundreds of smoke rows above and below the window. A scroll step redraws the ones on screen
    (and the ones sliding onto it), not all of them: refreshing every row was wasted work on each wheel click."""
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: lite\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    class Counted(Row):
        def refresh(self, *a, **k):
            self.log_lines.append(self)
            return super().refresh(*a, **k)

        def render_line(self, y):
            return wallpaper.SmokeLines.render_line(self, y)

    asked: list = []

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(150, 44)) as pilot:
            rows = [Counted(asked) for _ in range(120)]
            await app.chat.mount_all(rows)
            await pilot.pause(0.5)
            for y in range(0, 360, 20):               # read the whole chat once: every row has drawn its smoke
                app.chat.scroll_to(y=y, animate=False)
                await pilot.pause(0.05)
            app.chat.scroll_to(y=150, animate=False)
            await pilot.pause(0.5)
            app.motion.hold(30)
            await pilot.pause(0.3)
            asked.clear()
            app.chat.scroll_to(y=153, animate=False)  # one row down
            await pilot.pause(0.2)
            height = app.chat.region.height
            on_screen = {r for r in rows if r.region.overlaps(app.chat.region)}
            return set(asked), on_screen, height, rows

    asked_rows, on_screen, height, rows = asyncio.run(run())
    assert on_screen <= asked_rows                    # everything they can see was redrawn
    assert len(asked_rows) <= height // 3 + 6         # and little else: not the 120 rows of the chat
    assert rows[0] not in asked_rows and rows[-1] not in asked_rows
