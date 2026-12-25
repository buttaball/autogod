"""The version label never sits on top of something drawn.

It was a fixed 8 cells in the window's bottom-right corner, where the chat bar's margin is 6: it ate the bar's corner
in every folder without a git line, and the question card's corner everywhere. After a first message it also hung
in mid-screen where the logo had been until the logo's rows closed. Now: under the logo while the logo is up, else at
the end of the git line, else not shown."""
import asyncio
import io

from rich.console import Console

from autogod_code import __version__

VER = f"v{__version__}"
QS = [{"tag": "test", "question": "Pick one?", "multi": False,
       "options": [{"label": "alpha", "why": "a"}, {"label": "beta", "why": "b"}]}]


def _rows(app) -> list[str]:
    """The screen as the terminal would show it, one string per row."""
    w, h = app.size
    con = Console(width=w, height=h, file=io.StringIO(), force_terminal=True, color_system="truecolor", record=True,
                  legacy_windows=False)
    con.print(app.screen._compositor.render_update(full=True))
    return con.export_text().splitlines()


def _seen(app) -> list[tuple[int, int]]:
    """(row, column) of every place the version shows on the screen."""
    return [(y, r.find(VER)) for y, r in enumerate(_rows(app)) if VER in r]


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    async def no_git(self):                # the folder pytest runs in is a repo: each test says what git shows
        return None

    monkeypatch.setattr(CodeApp, "refresh_git", no_git)
    return CodeApp()


async def _chat(app, pilot, git: str) -> None:
    """A conversation with a message in it (the logo goes), in a folder whose git line reads `git`."""
    app.chat_note("a first message, so the new-chat logo goes")
    app._sent = True
    app._crowded = True                    # v1.192.0: the logo goes once the chat reaches it, as a long chat has
    app.sync_newchat()
    app.git_info = git
    app.draw_perm()
    await pilot.pause(0.5)


def test_a_new_chat_tucks_it_under_the_logo(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.8)
            return _seen(app), app.query_one("#banner").region.bottom

    seen, under_logo = asyncio.run(run())
    assert [y for y, _ in seen] == [under_logo]


def test_without_a_git_line_it_is_not_drawn_over_the_chat_bar(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.8)
            await _chat(app, pilot, "")
            return _seen(app), _rows(app)[-1]

    seen, last = asyncio.run(run())
    assert seen == []
    assert "┛" in last                                       # the bar's bottom-right corner is whole again


def test_with_a_git_line_it_sits_at_the_end_of_that_line(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.8)
            await _chat(app, pilot, "master · 3 changed")
            return _seen(app), _rows(app)

    seen, rows = asyncio.run(run())
    assert seen == [(43, 140 - len(VER))]
    assert "git: master · 3 changed" in rows[43]
    assert "┛" in rows[42]                                   # the bar's corner, one row up, untouched


def test_a_git_line_that_reaches_the_corner_wins(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(60, 30)) as pilot:
            await pilot.pause(0.8)
            await _chat(app, pilot, "a-long-branch-name-that-runs-on · 12 changed")
            return _seen(app)

    assert asyncio.run(run()) == []


def test_a_question_card_keeps_its_corner(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.8)
            await _chat(app, pilot, "master · 3 changed")
            card = asyncio.ensure_future(app.ask_card(QS))
            await pilot.pause(0.5)
            during, last = _seen(app), _rows(app)[-1]
            await pilot.press("enter")
            await card
            await pilot.pause(0.3)
            return during, last, _seen(app)

    during, last, after = asyncio.run(run())
    assert during == []
    assert "┘" in last                                       # the card's bottom-right corner
    assert after == [(43, 140 - len(VER))]                   # back on the git line once the card is answered


def test_it_leaves_the_logo_row_the_moment_the_logo_starts_to_go(tmp_path, monkeypatch):
    """With effects on the logo fades for a moment after the first message; an approval card that came up right then
    left the version hanging in mid-screen. It moves at once, not when the fade ends."""
    async def run():
        app = _app(tmp_path, monkeypatch)
        app.cfg.effects = "full"
        app.motion.setting = "full"
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.8)
            under_logo = app.query_one("#banner").region.bottom
            app.chat_note("a first message")
            app._sent = True
            app._crowded = True            # v1.192.0: the chat reached the logo
            app.git_info = "master"
            app.draw_perm()
            app.sync_newchat()
            await pilot.pause(0.05)
            return under_logo, _seen(app)

    under_logo, seen = asyncio.run(run())
    assert under_logo not in [y for y, _ in seen]


def test_a_headless_run_never_flashes_or_plays_the_sound(tmp_path, monkeypatch):
    """The question card pings as if they had been waiting a long time. In a check that used to be the real taskbar
    flash and the real sound whenever the terminal it ran from was not the window in front."""
    from autogod_code import ping

    asked: list[dict] = []                # what the app hands the decision; the real one is never run here
    monkeypatch.setattr(ping, "done_ping", lambda cfg, elapsed, **kw: asked.append(kw) or False)

    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            card = asyncio.ensure_future(app.ask_card(QS))
            await pilot.pause(0.4)
            await pilot.press("enter")
            await card

    asyncio.run(run())
    assert asked                          # the decision is still asked for (asktool_check counts on it)
    for kw in asked:                      # ...with stand-ins for both actions, never the real flash or sound
        assert kw.get("do_flash") not in (None, ping.flash)
        assert kw.get("do_sound") not in (None, ping.sound)
