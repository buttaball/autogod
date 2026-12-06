"""Less work for the same pixels (2026-11-21): the chat bar, the fold line and the thinking strip."""
import asyncio
import json

from autogod_code.ui import widgets as W

CFG = 'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: lite\n'


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(CFG)
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    return CodeApp(shot=True)


class _Result:
    status, text, ok = "OK", "ok", True

    def __init__(self):
        self.extra = {"summary": ""}


def test_the_context_guess_is_counted_once_until_the_chat_changes(tmp_path, monkeypatch):
    from autogod_code import agent as agent_mod

    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            a = app.agent
            calls = []
            real = agent_mod.tok
            monkeypatch.setattr(agent_mod, "tok", lambda x: calls.append(1) or real(x))
            a.session.messages = [{"role": "user", "content": "x" * 300}]
            first = a.ctx_guess()
            assert a.ctx_guess() == first and len(calls) == 1        # asked again: not counted again
            a.session.add({"role": "assistant", "content": "y" * 600})
            second = a.ctx_guess()
            assert second > first and len(calls) == 2                 # a new message: counted
            a.session.messages = [{"role": "user", "content": "z"}]   # a compact or a rewind swaps the list
            assert a.ctx_guess() < first and len(calls) == 3
            a.session.messages[-1] = {"role": "user", "content": "z" * 900}   # same length, another last message
            assert a.ctx_guess() > first and len(calls) == 4

    asyncio.run(run())


def test_a_keystroke_draws_the_bar_once(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            n = []
            real = app._bar_info
            monkeypatch.setattr(app, "_bar_info", lambda: n.append(1) or real())
            app.input_label()
            assert len(n) == 1

    asyncio.run(run())


def test_the_fold_line_reads_each_cards_arguments_once(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            f = W.Fold()
            await app.chat.mount(f)
            cards = []
            for i in range(3):
                raw = json.dumps({"path": f"src/file{i}.py", "content": "a\nb\nc", "why": "write it"})
                c = W.ToolCard("write", raw)
                await app.chat.mount(c)
                f.adopt(c)
                c.finish(_Result())
                cards.append(c)
            before = f.summary()
            assert before[0] == "wrote file0.py +3, file1.py +3, file2.py +3"
            parsed = []
            real = W._args
            monkeypatch.setattr(W, "_args", lambda raw: parsed.append(1) or real(raw))
            for _ in range(5):
                assert f.summary() == before
            assert not parsed                                         # nothing parsed again
            cards[0].raw = json.dumps({"path": "src/other.py", "content": "a"})   # new arguments: read again
            assert f.summary()[0].startswith("wrote other.py +1")

    asyncio.run(run())


def test_a_thinking_strip_hidden_in_a_closed_fold_skips_its_ticks_and_is_right_when_opened(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            was = W.Fold.reveal
            W.Fold.reveal = False
            try:
                f = W.Fold()
                await app.chat.mount(f)
                th = W.Thinking()
                await app.chat.mount(th)
                f.adopt(th)
                assert not th.display
                drawn = []
                real = th.update
                th.update = lambda *a, **k: drawn.append(1) or real(*a, **k)
                th.add("first the config, then the tests")
                for i in range(10):
                    assert th.tick(i) is True                         # still live, so the timer keeps it
                assert not drawn                                      # but nothing is drawn while nobody can see it
                f.toggle()                                            # he opens the fold
                assert th.display and drawn
                assert "thinking" in str(th.render())
                th.tick(11)
                assert len(drawn) >= 2                                # shown: it ticks again
                th.toggle()                                           # and opened it shows the whole reasoning
                assert "first the config, then the tests" in str(th.render())
            finally:
                W.Fold.reveal = was

    asyncio.run(run())


MD = ("## What changed\n\nThe **scroll** path now skips rows that are off screen:\n\n"
      "- first point with `code` in it and enough words to wrap around when the window is narrow\n"
      "- second point, also long enough that it needs more than one line at most widths\n\n"
      + "A closing paragraph of plain words that runs on for a while. " * 6)


def test_dragging_the_window_redraws_the_answers_on_screen_now_and_the_rest_once_it_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(W.Answer, "MD_SETTLE", 2.0)      # longer than the slow test steps, as a real drag's are short

    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.2)
            answers = []
            for _ in range(30):
                a = W.Answer()
                await app.chat.mount(a)
                a.add(MD)
                a.done()
                answers.append(a)
            app.chat.scroll_end(animate=False)
            await pilot.pause(0.6)
            start = {a.md_w for a in answers}
            assert len(start) == 1
            for w in (146, 142, 138):                     # three steps of a drag
                await pilot.resize_terminal(w, 44)
                await pilot.pause(0.05)
            seen = [a for a in answers if a.region.overlaps(app.chat.region)]
            waiting = [a for a in answers if a.md_later is not None]
            assert seen and waiting
            now = {a.md_w for a in seen}
            assert len(now) == 1 and max(now) < min(start)   # what he can see is already redrawn at the new width
            assert not set(seen) & set(waiting)
            assert min(a.md_w for a in waiting) > max(now)   # the far ends of the chat have not been yet
            first, last = waiting[0], seen[-1]
            await pilot.pause(2.6)                        # the window has stopped moving
            for _ in range(50):                           # the late redraws run a few per frame: slower on Windows
                if {a.md_w for a in answers} == {last.md_w}:
                    break
                await pilot.pause(0.1)
            assert {a.md_w for a in answers} == {last.md_w}    # every answer at the final width
            assert first.md_later is None
            want = W.md_text(MD, first.md_w).plain
            assert all(a.bubble.render().plain == want for a in (first, last))   # same text as a fresh draw

    asyncio.run(run())
