"""With the "why not" box open the letters type into it, but a mouse click on a button is still an answer. Approve
clicked there used to do nothing at all."""
import asyncio

from textual.app import App

from autogod_code.tools import Ask
from autogod_code.ui.screens import ApproveScreen


def _answer(clicks, typed=""):
    got = []

    class Host(App):
        def on_mount(self):
            self.push_screen(ApproveScreen(Ask(tool="bash", title="RUN ls", detail="in project\n\nls")), got.append)

    async def run():
        app = Host()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            await pilot.press("n")                       # opens the why box
            await pilot.pause(0.1)
            assert app.screen.typing
            if typed:
                await pilot.press(*typed)
            await pilot.click(clicks)
            await pilot.pause(0.2)
    asyncio.run(run())
    return got


def test_click_approve_with_the_why_box_open():
    assert _answer("#yes") == ["yes"]


def test_click_deny_with_the_why_box_open_keeps_the_reason():
    assert _answer("#no", "bad") == ["no:bad"]
