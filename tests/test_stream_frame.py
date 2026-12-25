"""A streaming reply looks like the finished one: only its dot is coloured, and the frame goes on once it can't be an update."""
import asyncio

from test_chat_holds_still import _app

from autogod_code.ui import widgets


def _stream(tmp_path, monkeypatch, *parts):
    """(is live, frame drawn, text, bold/coloured part of it) after each part has streamed in."""
    async def run():
        app = _app(tmp_path, monkeypatch, True)
        seen = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            app.step_start()
            for p in parts:
                app.text(p)
                await pilot.pause(0.1)
                a = app.cur_answer
                t = a.live_text()
                seen.append((a.has_class("live"), bool(a.bubble.styles.border_top[0]), t.plain, str(t.style),
                             [t.plain[s.start:s.end] for s in t.spans]))
        return seen

    return asyncio.run(run())


def test_only_the_dot_is_coloured_while_it_streams(tmp_path, monkeypatch):
    (live, framed, plain, base, coloured), = _stream(tmp_path, monkeypatch, "Checking the config")
    assert live and not framed and plain == "● Checking the config"
    assert base == "" and coloured == ["● "]


def test_the_frame_goes_on_as_soon_as_it_is_an_answer(tmp_path, monkeypatch):
    first, second = _stream(tmp_path, monkeypatch, "Here is what I found.", "\n\nThe port was wrong")
    assert first[:2] == (True, False)
    assert second[:2] == (False, True) and not second[2].startswith("●")
    assert widgets.is_update("Here is what I found.")
