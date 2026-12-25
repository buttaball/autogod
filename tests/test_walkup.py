"""walkup (a screen anyone can walk up to): tools stay, every chat is private, slash commands and ! lines are off,
and the privacy rule rides at the end of the system prompt."""
import asyncio


def _home(tmp_path, monkeypatch, extra="walkup: true\n"):
    from autogod_code import config
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "Brain"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        'recap_after: 0\n' + extra)
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")


def _app():
    from autogod_code.ui.app import CodeApp
    return CodeApp(shot=True)


def test_tools_stay_and_the_privacy_rule_is_in_the_prompt(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)

    async def run():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            from autogod_code.walkup import PRIVACY, WalkupAgent
            assert isinstance(app.agent, WalkupAgent)
            body = app.agent.payload([{"role": "user", "content": "hi"}], "m")
            names = {t["function"]["name"] for t in body["tools"]}
            assert names and any("shell" in n or n == "bash" for n in names)
            assert body["messages"][0]["content"].endswith(PRIVACY)     # the end of the system prompt (one part: not the pool)
    asyncio.run(run())


def test_chats_are_never_saved_or_reopened(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)

    async def run():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            assert app.agent.session.incognito
            app.agent.new_session(False)
            assert app.agent.session.incognito
            app.agent.resume(tmp_path / "old.jsonl")
            assert app.agent.session.incognito and not app.agent.session.messages
    asyncio.run(run())


def test_slash_commands_and_shell_lines_are_off(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)

    async def run():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            ran, notes = [], []
            monkeypatch.setattr(app, "shell_run", lambda cmd: ran.append(cmd))
            monkeypatch.setattr(app, "exit", lambda *a, **k: ran.append("exit"))
            monkeypatch.setattr(app, "chat_note", lambda text, *a, **k: notes.append(text))
            for line in ("/resume", "/memory", "/new", "/quit", "/model"):
                await app.command(line)
            box = app.query_one("#prompt")
            box.value = "!cat ~/.ssh/id_ed25519"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert ran == []
            assert sum("off on this screen" in n for n in notes) == 6
    asyncio.run(run())


def test_off_by_default(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, extra="")

    async def run():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            from autogod_code.walkup import WalkupAgent
            assert not app.cfg.walkup and not isinstance(app.agent, WalkupAgent)
            assert not app.agent.session.incognito
    asyncio.run(run())
