"""Rewinding to the first message empties the chat, but the welcome stayed hidden until the window was resized."""
import asyncio


def test_welcome_returns_when_rewound_to_the_first_message(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.welcome import Welcome

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            sess = app.agent.session
            sess.add({"role": "user", "content": "first thing"})
            sess.add({"role": "assistant", "content": "ok"})
            app._sent = True
            app.sync_newchat()
            await pilot.pause(0.1)
            w = app.query_one(Welcome)
            assert not w.display
            await app.rewind_to({"i": 0, "text": "first thing", "ts": 0.0, "old": False})
            await pilot.pause(0.2)
            assert sess.messages == [] and w.display
            assert app.query_one("#prompt").value == "first thing"
    asyncio.run(run())
