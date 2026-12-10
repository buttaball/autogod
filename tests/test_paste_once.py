"""A terminal paste goes in once (2026-12-09 first-run test: every one-line paste was typed twice, because
PromptInput._on_paste called super() and Textual calls TextArea._on_paste down the MRO as well)."""
import asyncio

from textual import events

from autogod_code.ui.prompt import PromptInput
from test_autocomplete import DummyApp


class PasteApp(DummyApp):
    def dropped_files(self, text):
        return []


def _paste(text: str) -> tuple[str, list[str]]:
    async def run():
        app = PasteApp()
        async with app.run_test() as pilot:
            box = app.query_one("#prompt", PromptInput)
            box.focus()
            await pilot.pause()
            app.post_message(events.Paste(text))     # the road a terminal's bracketed paste takes
            await pilot.pause()
            await pilot.pause()
            return box.text, list(box.pastes)
    return asyncio.run(run())


def test_one_line_paste_types_once():
    assert _paste("the tests are failing now, fix it") == ("the tests are failing now, fix it", [])


def test_many_line_paste_is_one_label():
    text, pastes = _paste("line one\nline two\n")
    assert text == "[paste 1: 2 lines]"
    assert pastes == ["line one\nline two\n"]
