"""CONTINUE: a turn that stopped short (esc, an error, a chat resumed mid-turn) gets a line that sends "continue" on a
click (Jack, 2026-11-30: "So I don't have to say go every time I accidentally hit escape or crash a session")."""
import asyncio

from autogod_code import sessions

TYPED = "[Mon Nov 30, 2026, 9:05 PM]\nfix the bar"


def _home(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))


def test_unfinished_is_a_chat_that_ends_mid_turn():
    assert sessions.unfinished([{"role": "user", "content": TYPED}])
    assert sessions.unfinished([{"role": "tool", "tool_call_id": "1", "content": "Interrupted by the user"}])
    assert sessions.unfinished([{"role": "assistant", "content": "half an answer\n[interrupted]"}])
    assert sessions.unfinished([{"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}])
    assert not sessions.unfinished([{"role": "assistant", "content": "All done."}])
    assert not sessions.unfinished([{"role": "user", "content": "Jack ran `ls` himself."}])     # a shell note, not his
    assert not sessions.unfinished([])


async def _click_go(app, pilot, n):
    dx, dy = n.content_region.x - n.region.x, n.content_region.y - n.region.y
    await pilot.click(n, offset=(dx + 1, dy + n.content_size.height - 1))
    await pilot.pause(0.2)


def test_esc_offers_continue_and_a_click_sends_continue(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp

    sent = []

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)

            async def forever(text, files):
                sent.append(text)
                await asyncio.sleep(60)
            monkeypatch.setattr(app.agent, "turn", forever)
            app.start_turn("first")
            await pilot.pause(0.2)
            app.action_interrupt()
            await pilot.pause(0.3)
            go = app._go_on
            assert go is not None and go.is_attached and "CONTINUE" in str(go.render())
            box = app.query_one("#prompt")
            box.value = "half typed"
            await _click_go(app, pilot, go)
            assert sent == ["first"] and box.value == "half typed"      # his text is never wiped
            box.value = ""
            await _click_go(app, pilot, go)
            assert sent == ["first", "continue"] and app.busy
            assert app._go_on is None and not go.is_attached           # the new turn took the line away
            app.action_interrupt()
            await pilot.pause(0.3)
    asyncio.run(run())


def test_a_resumed_chat_that_ended_mid_turn_offers_continue(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            cut = app.agent.session.path
            app.agent.session.add({"role": "user", "content": TYPED})
            app.agent.session.add({"role": "assistant", "content": "Looking at the bar\n[interrupted]"})
            app.agent.new_session()
            await app.load_session(cut)
            await pilot.pause(0.2)
            assert app._go_on is not None and "stopped in the middle" in str(app._go_on.render())

            done = app.agent.session.path
            app.agent.session.add({"role": "assistant", "content": "All done."})
            app.agent.new_session()
            await app.load_session(done)
            await pilot.pause(0.2)
            assert app._go_on is None                                  # finished chats get no CONTINUE
    asyncio.run(run())
