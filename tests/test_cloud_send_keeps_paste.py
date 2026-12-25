"""The "Send this chat to <company>?" prompt must not cost a paste.

On a cloud seat the first send of a chat asks first, and puts the message back in the box while it asks. The pasted
block behind a [paste N] mark (or the screenshot behind [image N]) had already been used up by then, so a yes sent the
bare mark to the model, and a no left a dead mark in the box. Either way the paste was gone."""
import asyncio

PASTED = "Traceback (most recent call last):\n  File \"app.py\", line 3\n    boom()\nNameError: boom"


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "OPUS"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    app = CodeApp()
    app.agent.seat.provider = "claude"          # a cloud seat: the first send of a chat asks before anything goes
    got: list[str] = []

    async def turn(text, attach=None):
        got.append(text)

    app.agent.turn = turn
    return app, got


async def _paste_and_send(app, pilot) -> None:
    box = app.query_one("#prompt")
    box.pastes.append(PASTED)
    box.value = "what broke? [paste 1: 4 lines]"
    await pilot.pause(0.05)
    await pilot.press("enter")
    await pilot.pause(0.4)


def test_a_yes_sends_the_pasted_text_not_the_mark(tmp_path, monkeypatch):
    async def run():
        app, got = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            await _paste_and_send(app, pilot)
            assert app._okay is not None and got == []       # asked first, nothing sent
            await pilot.pause(0.7)
            await pilot.press("y")
            await pilot.pause(0.6)
            return got

    got = asyncio.run(run())
    assert len(got) == 1
    assert "NameError: boom" in got[0] and "[paste 1" not in got[0]


def test_a_no_leaves_the_message_and_its_paste_in_the_box(tmp_path, monkeypatch):
    async def run():
        app, got = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            await _paste_and_send(app, pilot)
            await pilot.pause(0.7)
            await pilot.press("n")
            await pilot.pause(0.4)
            box = app.query_one("#prompt")
            return got, box.value, list(box.pastes)

    got, value, pastes = asyncio.run(run())
    assert got == []
    assert "[paste 1: 4 lines]" in value and pastes == [PASTED]      # the mark still stands for the text
