import asyncio
from textual.app import App, ComposeResult
from autogod_code import config
from autogod_code.ui.prompt import PromptInput


class DummyMotion:
    def hold(self):
        pass


class DummyApp(App):
    def __init__(self):
        super().__init__()
        self.ghost = ""
        self._ghost_taken = False
        self.motion = DummyMotion()

    def compose(self) -> ComposeResult:
        yield PromptInput(id="prompt")

    def draw_bar(self) -> None:
        pass

    def input_label(self) -> None:
        pass

    def shell_cue(self, on: bool) -> None:
        pass

    def typed(self, v: str) -> None:
        pass

    def take_ghost(self) -> bool:
        if self.ghost:
            self._ghost_taken = True
            return True
        return False

    def cancel_predict(self) -> None:
        self.ghost = ""


def test_config_autocomplete_server(monkeypatch, tmp_path):
    f = tmp_path / "config.yaml"
    f.write_text("autocomplete_server: 'http://1.2.3.4:9999'\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", f)
    cfg = config.load()
    assert cfg.autocomplete_server == "http://1.2.3.4:9999"


def test_prompt_input_suggestion():
    async def run():
        app = DummyApp()
        async with app.run_test() as pilot:
            box = app.query_one("#prompt", PromptInput)

            # 1. No ghost text -> no suggestion
            app.ghost = ""
            box.load_text("git")
            box.move_cursor(box.document.end)
            box.update_suggestion()
            assert box.suggestion == ""

            # 2. Ghost matches prefix and cursor at end -> suggestion shows remainder
            app.ghost = "git status"
            box.update_suggestion()
            assert box.suggestion == " status"

            # 3. Cursor moved to middle -> suggestion hidden
            box.move_cursor((0, 1))
            assert box.suggestion == ""

            # 4. Cursor back at end -> suggestion restored
            box.move_cursor(box.document.end)
            assert box.suggestion == " status"

            # 5. Text diverges from ghost -> suggestion empty
            box.load_text("git checkout")
            box.move_cursor(box.document.end)
            box.update_suggestion()
            assert box.suggestion == ""

    asyncio.run(run())


def test_tab_and_right_arrow_take_ghost():
    async def run():
        app = DummyApp()
        async with app.run_test() as pilot:
            box = app.query_one("#prompt", PromptInput)
            box.focus()
            await pilot.pause()

            app.ghost = "how do I configure"
            box.load_text("how do I")
            box.move_cursor(box.document.end)
            box.update_suggestion()
            assert box.suggestion == " configure"

            # Pressing 'right' at end of text takes ghost
            await pilot.press("right")
            assert app._ghost_taken is True

            # Reset flag
            app._ghost_taken = False
            app.ghost = "how do I configure"
            box.load_text("how do I")
            box.move_cursor(box.document.end)
            box.update_suggestion()
            await pilot.press("tab")
            assert app._ghost_taken is True

    asyncio.run(run())
