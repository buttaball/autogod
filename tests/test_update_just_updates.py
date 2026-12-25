"""/update updates and restarts with no question. It waits only for what a restart would lose."""
import asyncio
from types import SimpleNamespace

import pytest

from autogod_code import updater
from autogod_code.ui import updatectl


class App:
    def __init__(self, tmp_path):
        self.busy, self.queue, self.notes, self.jobs, self.draft, self.exited = False, [], [], [], "", False
        path = tmp_path / "chat.jsonl"
        path.write_text("{}")
        self.stopped = 0
        self.agent = SimpleNamespace(session=SimpleNamespace(path=path),
                                     jobs=SimpleNamespace(running=lambda: self.jobs, stop_all=self._stop))
        self.cfg = SimpleNamespace(update_command=["x"], family=False)

    def _stop(self):
        self.stopped += 1

    def chat_note(self, text, level="info"):
        self.notes.append(text)

    def notify(self, text):
        self.notes.append(text)

    def query_one(self, *a):
        return SimpleNamespace(value=self.draft)

    def push_screen(self, *a):
        raise AssertionError("/update must not open a pop-up")

    def exit(self):
        self.exited = True


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_RESUME", "")
    monkeypatch.setattr(updater, "run_update", lambda cmd: (True, "updated"))
    monkeypatch.setattr(updater, "local_version", lambda: "bbbbbbb")
    c = updatectl.UpdateCtl(App(tmp_path))
    c.running = "aaaaaaa"
    return c


def test_restarts_with_no_question_and_keeps_the_chat(ctl):
    asyncio.run(ctl._update_job())
    assert ctl.app.exited and ctl.app.restart_requested
    assert updatectl.os.environ["AUTOGOD_RESUME"] == str(ctl.app.agent.session.path)


def test_nothing_new_does_not_restart(ctl):
    ctl.running = "bbbbbbb"
    asyncio.run(ctl._update_job())
    assert not ctl.app.exited and "Already up to date" in ctl.app.notes[0]


def test_failed_update_does_not_restart(ctl, monkeypatch):
    monkeypatch.setattr(updater, "run_update", lambda cmd: (False, "no route"))
    asyncio.run(ctl._update_job())
    assert not ctl.app.exited and "no route" in ctl.app.notes[0]


@pytest.mark.parametrize("hold,clear", [("busy", False), ("queue", []), ("jobs", []), ("draft", "")])
def test_waits_for_what_a_restart_would_lose(ctl, hold, clear):
    async def go():
        setattr(ctl.app, hold, True if hold == "busy" else "half a line" if hold == "draft" else ["one"])
        t = asyncio.create_task(ctl._update_job())
        await asyncio.sleep(0.2)
        assert not ctl.app.exited and ctl.app.notes[0].startswith("Updated. Restarting ")
        setattr(ctl.app, hold, clear)
        await asyncio.wait_for(t, 2)
        assert ctl.app.exited
    asyncio.run(go())


def test_second_update_does_not_wait_for_jobs(ctl):
    ctl.app.jobs, ctl.state.status = ["one"], "waiting"
    ctl.start_update()
    assert ctl.app.exited and ctl.app.stopped == 1


@pytest.mark.parametrize("other_screen", [False, True])
def test_in_the_real_app(tmp_path, monkeypatch, other_screen):
    """The real app and its own command handler: a half-typed message holds the restart (also behind another screen), then it goes."""
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\n'
        'effects: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("AUTOGOD_RESUME", "")
    monkeypatch.setattr(updater, "run_update", lambda cmd: (True, "updated"))
    from textual.screen import ModalScreen

    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.prompt import PromptInput

    async def go():
        app = CodeApp(shot=True)
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause(0.5)
            monkeypatch.setattr(updater, "local_version", lambda: "bbbbbbb")
            app.update.running, app.cfg.update_command = "aaaaaaa", ["true"]
            box = app.query_one("#prompt", PromptInput)
            box.value = "half a line"
            await app.command("/update")
            if other_screen:
                app.push_screen(ModalScreen())
            await pilot.pause(1.2)
            assert app.update.state.status == "waiting" and not app.restart_requested
            assert other_screen or not isinstance(app.screen, ModalScreen)
            box.value = ""
            await pilot.pause(1.2)
            assert app.restart_requested
    asyncio.run(go())
