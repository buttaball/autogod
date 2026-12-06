"""ctrl+v off Windows arrives as a key, and Textual's own paste only knows what was copied inside the app. With no
picture copied, the box now takes the system clipboard's text down the same road a terminal paste takes."""
import asyncio


def test_ctrl_v_pastes_the_system_clipboard_text(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.chdir(tmp_path)
    from autogod_code.ui import prompt
    from autogod_code.ui.app import CodeApp
    clip = ["hello there"]
    monkeypatch.setattr(prompt, "grab_clipboard_image", lambda folder: None)
    monkeypatch.setattr(prompt, "grab_clipboard_text", lambda: clip[0])

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            box = app.query_one("#prompt")
            box.focus()
            await pilot.press("ctrl+v")
            await pilot.pause(0.2)
            assert box.value == "hello there"
            box.value = ""
            clip[0] = "one\ntwo\nthree"               # several lines ride behind the paste marker, like any paste
            await pilot.press("ctrl+v")
            await pilot.pause(0.2)
            assert "[paste 1: 3 lines]" in box.value and box.pastes == ["one\ntwo\nthree"]
    asyncio.run(run())
