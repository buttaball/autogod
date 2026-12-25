"""The slash commands' dispatch (ui/commands_mixin.py) on a stand-in app: which command does what, the busy guard.
No Textual app is started, nothing is drawn."""
import asyncio
from types import SimpleNamespace

import pytest

from autogod_code.ui.commands_mixin import CommandsMixin


class Job(SimpleNamespace):
    pass


class Jobs:
    def __init__(self):
        self.jobs = {1: Job(id=1, title="build", status="running"), 2: Job(id=2, title="tests", status="done")}
        self.stopped = []

    def get(self, n):
        return self.jobs.get(n)

    def all(self):
        return list(self.jobs.values())

    def line(self, job):
        return f"{job.id} {job.title} {job.status}"

    async def stop(self, job):
        self.stopped.append(job.id)


class Host(CommandsMixin):
    """Just enough of CodeApp for the commands to run against: every side effect lands in .log."""

    def __init__(self):
        self.log: list[tuple] = []
        self.busy = False
        self.page = ""
        self.steps: list = []
        self.mcp = None
        self.answer = "yes"
        self.cfg = SimpleNamespace(family=False, memory_dir="", cluster_hosts=[])
        snaps = SimpleNamespace(undo=lambda: self.undone, diff=lambda: self.diff_text)
        tools = SimpleNamespace(todos=["x"], ask=self._ask, policy=SimpleNamespace(blocked_file=lambda p: False))
        self.titles: list[str] = []
        session = SimpleNamespace(set_title=self.titles.append)
        self.agent = SimpleNamespace(jobs=Jobs(), snaps=snaps, tools=tools, session=session,
                                     agents=SimpleNamespace(describe=lambda: "no agents"))
        self.undone: list[str] = []
        self.diff_text = ""
        self.voice = SimpleNamespace(toggle=lambda: self.log.append(("voice",)))
        self.update = SimpleNamespace(start_update=lambda: self.log.append(("update",)))

    async def _ask(self, ask):
        self.log.append(("ask", ask.title, ask.detail))
        return self.answer

    def cancel_predict(self):
        self.log.append(("cancel_predict",))

    def chat_note(self, text, level="info"):
        self.log.append(("note", level, text))

    def exit(self):
        self.log.append(("exit",))

    def where_text(self):
        return "in /work"


    def open_memory(self, key):
        self.log.append(("memory", key))

    def open_rewind(self):
        self.log.append(("rewind",))

    def show_diff(self, text):
        self.log.append(("diff", text))

    def draw_brief(self):
        self.log.append(("draw_brief",))

    def pick_seat(self):
        self.log.append(("pick_seat",))

    async def new_conversation(self, incognito=False):
        self.log.append(("new", incognito))

    def run_worker(self, coro, **kw):
        self.log.append(("worker", coro.__name__))
        try:                                            # the real one schedules it; here it runs to its first wait
            coro.send(None)
        except StopIteration:
            pass
        finally:
            coro.close()
        return "worker"

    def notes(self):
        return [(lvl, text) for kind, lvl, text in (e for e in self.log if e[0] == "note")]


def run(host, line):
    asyncio.run(host.command(line))
    return host


def test_every_command_drops_the_grey_guess_first():
    assert run(Host(), "/status").log[0] == ("cancel_predict",)


def test_an_unknown_command_says_so_and_points_at_help():
    assert run(Host(), "/nope now").notes() == [("warn", "No command /nope. /help lists them.")]
    assert run(Host(), "/").notes() == [("warn", "No command /. /help lists them.")]


def test_simple_commands_route_to_their_one_action():
    assert ("exit",) in run(Host(), "/quit").log and ("exit",) in run(Host(), "/EXIT").log
    assert ("update",) in run(Host(), "/update").log
    assert ("note", "info", "in /work") in run(Host(), "/status").log
    assert ("pick_seat",) in run(Host(), "/model").log
    assert ("rewind",) in run(Host(), "/rewind").log
    assert ("note", "info", "no agents") in run(Host(), "/agents").log


@pytest.mark.parametrize("line", ["/new", "/incognito", "/resume", "/compact", "/undo"])
def test_commands_that_change_the_chat_refuse_while_a_turn_runs(line):
    h = Host()
    h.busy = True
    run(h, line)
    assert h.notes() == [("warn", "Busy. esc stops the turn first.")]
    assert not any(e[0] in ("new", "worker") for e in h.log)


def test_new_clear_and_incognito():
    assert ("new", False) in run(Host(), "/new").log
    h = run(Host(), "/incognito")
    assert ("new", True) in h.log
    assert h.notes() == [("info", "INCOGNITO: new chat, nothing saved; gone when it closes")]


def test_rename_needs_a_name_and_caps_it_at_80():
    h = run(Host(), "/rename")
    assert h.titles == [] and h.notes()[0][0] == "warn"
    h = run(Host(), "/rename   botw emulation  ")
    assert h.titles == ["botw emulation"] and h.notes() == [("info", "Renamed this conversation: botw emulation")]
    assert run(Host(), "/rename " + "x" * 200).titles == ["x" * 80]


def test_mcp_and_guide_say_when_there_is_nothing_to_show():
    assert "No MCP servers are set up" in run(Host(), "/mcp").notes()[0][1]
    h = Host()
    h.mcp = SimpleNamespace(status=lambda: "chrome: up")
    assert run(h, "/mcp").notes() == [("info", "chrome: up")]
    assert run(Host(), "/guide").notes() == [("warn", "/guide is for family copies of AUTOGOD.")]


def test_jobs_lists_and_stops():
    h = run(Host(), "/jobs")
    assert h.notes() == [("info", "1 build running\n2 tests done")]
    for bad in ("stop", "stop x", "stop 9"):
        assert Host().jobs_command(bad) == "Usage: /jobs stop N (N is a job number from /jobs)."
    assert Host().jobs_command("stop 2") == "job 2 is not running (done)."
    h = Host()
    assert h.jobs_command("stop 1") == "Stopping job 1 · build."
    assert h.agent.jobs.stopped == [1] and h.notes() == [("info", "■ job 1 · build · stopped")]
    h.agent.jobs.jobs.clear()
    assert h.jobs_command("") == "No background jobs."


def test_undo_reports_and_clears_the_checklist_of_the_undone_turn():
    h = run(Host(), "/undo")
    assert h.notes() == [("info", "Nothing to undo.")] and ("draw_brief",) not in h.log
    h = Host()
    h.undone, h.steps = ["a.py restored", "b.py removed"], ["step"]
    run(h, "/undo")
    assert h.notes() == [("info", "Undid the last turn's file changes:\na.py restored\nb.py removed")]
    assert h.steps == [] and h.agent.tools.todos == [] and ("draw_brief",) in h.log


def test_diff_shows_the_last_turns_changes():
    h = Host()
    h.diff_text = "--- a.py"
    assert ("diff", "--- a.py") in run(h, "/diff").log


def test_pool_runs_the_card_command_with_the_word(monkeypatch):
    from autogod_code import updater
    seen = []
    monkeypatch.setattr(updater, "run", lambda argv, cwd, timeout: (seen.append(argv), (True, "x\nstarting"))[1])
    h = Host()
    h.cfg.pool_card_command = ["switch.sh"]
    h.run_worker = lambda coro, **kw: h.later.append(coro)
    h.later = []
    run(h, "/pool ON")
    asyncio.run(h.later.pop())
    assert seen == [["switch.sh", "on"]]
    assert h.notes()[-1][1].startswith("pool card: starting")
    seen.clear()
    run(h, "/pool")
    asyncio.run(h.later.pop())
    assert seen == [["switch.sh", "status"]]


def test_pool_says_when_the_answer_is_not_a_state(monkeypatch):
    from autogod_code import updater
    monkeypatch.setattr(updater, "run", lambda argv, cwd, timeout: (False, "ssh: no route to host"))
    h = Host()
    h.cfg.pool_card_command = ["switch.sh"]
    h.later = []
    h.run_worker = lambda coro, **kw: h.later.append(coro)
    run(h, "/pool off")
    asyncio.run(h.later.pop())
    assert h.notes()[-1] == ("warn", "pool card: no clear answer. ssh: no route to host")


def test_pool_refuses_bad_words_and_a_box_with_no_card():
    h = Host()
    h.cfg.pool_card_command = ["switch.sh"]
    assert run(h, "/pool maybe").notes()[-1][0] == "warn"
    h = Host()
    h.cfg.pool_card_command = ""
    assert "pool_card_command" in run(h, "/pool on").notes()[-1][1]
