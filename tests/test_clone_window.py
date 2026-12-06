"""v1.119.0: the [+] in the top right opens another AUTOGOD in a new terminal window, same folder, fresh chat."""
import asyncio
from pathlib import Path, PurePosixPath   # a Linux plan names a Linux folder, on any OS


def test_plan_uses_the_terminal_we_sit_in():
    from autogod_code import spawn
    have = {"ptyxis", "gnome-terminal", "kitty"}
    argv, extra = spawn.plan(PurePosixPath("/w"), platform="linux", which=lambda n: n if n in have else None,
                             parents=lambda: ["bash", "kitty", "systemd"])
    assert argv[:3] == ["kitty", "--directory", "/w"] and argv[-2:] == ["-m", "autogod_code"]
    assert extra == {"start_new_session": True}
    argv, _ = spawn.plan(PurePosixPath("/w"), platform="linux", which=lambda n: n if n in have else None,
                         parents=lambda: ["bash", "ptyxis-agent", "ptyxis"])
    assert argv[:4] == ["ptyxis", "--new-window", "-d", "/w"] and argv[4] == "--"


def test_plan_falls_back_to_an_installed_terminal_or_says_why():
    from autogod_code import spawn
    argv, _ = spawn.plan(PurePosixPath("/w"), platform="linux", which=lambda n: n if n == "konsole" else None, parents=lambda: ["tmux"])
    assert argv[0] == "konsole"
    try:
        spawn.plan(PurePosixPath("/w"), platform="linux", which=lambda n: None, parents=lambda: [])
    except RuntimeError as e:
        assert "terminal" in str(e)
    else:
        raise AssertionError("no terminal should raise")


def test_plan_windows_terminal_new_window():
    from autogod_code import spawn
    argv, extra = spawn.plan(Path("C:/w"), platform="win32", which=lambda n: "C:/wt.exe" if n.startswith("wt") else None)
    assert argv[:5] == ["C:/wt.exe", "-w", "new", "-d", str(Path("C:/w"))]
    assert argv[-2:] == ["-m", "autogod_code"] and extra["creationflags"]
    argv, extra = spawn.plan(Path("C:/w"), platform="win32", which=lambda n: None)
    assert argv[-2:] == ["-m", "autogod_code"] and extra["creationflags"] & 0x10   # its own console window


def test_button_sits_top_right_and_click_spawns(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: full\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code import spawn
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.clone import CloneButton
    calls = []
    monkeypatch.setattr(spawn, "new_window", lambda cwd: calls.append(cwd))

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            b = app.query_one(CloneButton)
            assert b.region.x == 147 and b.region.y == 0 and b.region.width == 3
            await pilot.click(CloneButton)
            await pilot.pause(0.05)
            assert calls == [app.cwd]
            await pilot.resize_terminal(100, 30)
            await pilot.pause(0.3)
            assert b.region.x == 97 and b.region.y == 0
    asyncio.run(run())
