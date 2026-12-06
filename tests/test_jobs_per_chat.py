"""Job logs and agent reports live in a folder per chat (~/.autogod/jobs/<chat>/). Job and agent numbers start at 1
in every window, so with one shared folder two open windows wrote the same job-1.log, and two "agent 1" helpers
shared agent-1/report.md: one start blanked the other's report."""
import asyncio

from autogod_code import config, subagents
from autogod_code.agent import Agent
from autogod_code.llm import Client
from autogod_code.subagents import Sub, _report


class Hooks:
    async def ask(self, req):
        return "no"

    def stats(self, s):
        pass

    def notice(self, text, level="info"):
        pass


def _agent(tmp_path) -> Agent:
    seat = config.Seat("s", "S", "http://test.invalid/v1")
    cfg = config.Config(seats={"s": seat}, default_seat="s")
    return Agent(cfg, Client(), Hooks(), tmp_path)


def test_two_windows_do_not_share_a_jobs_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    monkeypatch.setattr("autogod_code.agent.HOME", tmp_path / "home")
    monkeypatch.setattr(config, "SESSIONS", tmp_path / "home" / "sessions")
    monkeypatch.setattr(config, "ensure_home", lambda: None)

    async def run():
        a, b = _agent(tmp_path), _agent(tmp_path)
        assert a.jobs.log_dir != b.jobs.log_dir
        assert a.jobs.log_dir == tmp_path / "home" / "jobs" / a.session.path.stem
        ja = await a.jobs.start_bash("echo from-a", tmp_path, ["bash", "-c"])
        jb = await b.jobs.start_bash("echo from-b", tmp_path, ["bash", "-c"])
        await a.jobs.wait(ja, 10)
        await b.jobs.wait(jb, 10)
        assert ja.id == jb.id == 1                      # the same number in both windows
        assert ja.log != jb.log
        assert ja.log.read_text().strip() == "from-a" and jb.log.read_text().strip() == "from-b"
        old = a.jobs.log_dir
        a.new_session()
        assert a.jobs.log_dir != old and a.jobs.log_dir.name == a.session.path.stem   # a new chat, a new folder
    asyncio.run(run())


def test_agent_one_of_two_chats_keeps_its_own_report(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    mk = lambda chat: Sub(1, "t", "task", None, None, "", "", "s", home=tmp_path / "home" / "jobs" / chat)
    one, two = mk("chat-a"), mk("chat-b")
    assert one.report != two.report and one.dir.name == two.dir.name == "agent-1"
    one.report.parent.mkdir(parents=True)
    one.report.write_text("what agent 1 of chat a found", encoding="utf-8")
    _report(None, two)                                  # the other window starts its own agent 1: blanks ITS report
    assert one.report.read_text(encoding="utf-8") == "what agent 1 of chat a found"
    assert two.report.read_text(encoding="utf-8") == ""
    # a Sub made without a home (an older caller) still has a folder
    assert Sub(3, "t", "", None, None, "", "", "s").report == tmp_path / "home" / "jobs" / "agent-3" / "report.md"
    assert subagents.Sub.dir.fget(one) == tmp_path / "home" / "jobs" / "chat-a" / "agent-1"
