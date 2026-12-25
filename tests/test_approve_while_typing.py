"""An approval card that pops up while they are typing (or dictating) must not take their letters as answers: "and" once
allowed rm -rf for the session, Enter meant for a half-typed message approved it, "yes" approved it. The keys of that burst go on into the prompt box; a key after a short quiet is an answer again."""
import asyncio

from textual.app import App
from textual.widgets import TextArea

from autogod_code.tools import Ask
from autogod_code.ui.okay import Approval, show, up


def _run(keys, then=(), wait=0.0, click=None):
    got, typed = [], []

    class Host(App):
        def compose(self):
            yield TextArea(id="prompt")

        def on_mount(self):
            self.query_one("#prompt").focus()

    async def run():
        app = Host()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            show(app, Approval(Ask(tool="bash", title="RUN rm -rf build", detail="in project\n\nrm -rf build",
                                              allow_session=True)), got.append)
            await pilot.pause(0.05)
            await pilot.press(*keys)
            await pilot.pause(wait)
            if then:
                await pilot.press(*then)
            if click:
                await pilot.click(Approval, offset=(4, next(y for y, i in up(app).hit.items() if up(app).rows[i][0] == click)))
            await pilot.pause(0.2)
            typed.append(app.screen_stack[0].query_one("#prompt", TextArea).text)
    asyncio.run(run())
    return got, typed[0]


def test_letters_typed_as_it_opens_are_not_answers():
    for keys in (list("and"), list("yes"), ["enter"], list("no way")):
        got, _ = _run(keys)
        assert got == [], keys


def test_they_go_on_into_the_prompt_box():
    got, typed = _run(list("and then"))
    assert got == [] and typed == "and then"


def test_after_a_quiet_moment_a_key_answers():
    assert _run(list("and"), ["y"], wait=0.8)[0] == ["yes"]
    assert _run([], ["a"], wait=0.8)[0] == ["always"]


def test_a_click_always_answers():
    assert _run(list("and"), click="yes")[0] == ["yes"]
