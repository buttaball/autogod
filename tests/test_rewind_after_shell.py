"""esc esc (rewind) kept working only until the first "!" command: the finished worker was never cleared."""
import asyncio


def _home(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))


def test_double_esc_opens_rewind_after_a_shell_command_has_finished(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp

    class Finished:
        is_finished = True

    class Running:
        is_finished = False

        def cancel(self):
            pass

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            opened = []
            monkeypatch.setattr(app, "open_rewind", lambda: opened.append(1))
            app.query_one("#prompt").focus()
            app.shell_worker = Running()              # a "!" command still going: esc esc must not open the list
            await pilot.press("escape", "escape")
            await pilot.pause(0.05)
            assert opened == []
            app.shell_worker = Finished()             # it ended: the list opens again (it never did before)
            await pilot.press("escape", "escape")
            await pilot.pause(0.05)
            assert opened == [1]
    asyncio.run(run())
