"""Round 6, the core half: tools, undo, sessions, engine turns. Each test fails on v1.203.1."""
import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from autogod_code import config
from autogod_code.agent import Agent
from autogod_code.engines import turn as engine
from autogod_code.jobs import Jobs
from autogod_code.policy import Policy
from autogod_code.sessions import Session
from autogod_code.subagents import Agents
from autogod_code.tools import Tools, _no_match
from autogod_code.undo import Snapshots


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                   capture_output=True)


@pytest.mark.parametrize("command,output,quiet", [
    ("pytest -q | grep -i error", "E   Error: boom", False),       # pipefail: the 1 is pytest's
    ("python build.py && diff a b", "Traceback", False),
    ("cd /nope && grep x f", "/bin/bash: line 1: cd: /nope: No such file or directory", False),
    ('grep -E "a|b" f', "", True),                                 # a | inside quotes is not a pipe
    ("cd src && grep x f", "", True),
    ("cd src && diff a b", "1c1\n< a", True),
    ("cat f | grep -c zz", "0\n", True),
])
def test_a_failed_step_is_not_read_as_nothing_matched(command, output, quiet):
    assert _no_match(command, 1, output) is quiet


@pytest.mark.skipif(sys.platform.startswith("win"), reason="posix shell command")
def test_a_long_output_starts_at_its_start(tmp_path):
    async def go():
        t = Tools(Policy([], [], tmp_path), tmp_path, None)
        t.jobs = Jobs(tmp_path / "jobs", lambda j: None)
        t.bypass = lambda: True
        return await t.t_bash("echo FIRST-LINE; seq 1 60000; echo LAST-LINE")
    r = asyncio.run(go())
    assert r.text.startswith("FIRST-LINE") and "LAST-LINE" in r.text and "job-1.log" in r.text


def test_undo_keeps_crlf_line_endings_with_autocrlf(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "core.autocrlf", "true")
    f = tmp_path / "a.txt"
    f.write_bytes(b"one\r\ntwo\r\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "x")
    f.write_bytes(b"one\r\ntwo\r\nhis\r\n")
    s = Snapshots(tmp_path.parent / (tmp_path.name + "-snaps"))
    s.start_turn()
    s.before_command(tmp_path)
    f.write_bytes(b"broken\r\n")
    s.end_turn()
    s.undo()
    assert f.read_bytes() == b"one\r\ntwo\r\nhis\r\n"


def test_compact_makes_a_cloud_seat_start_again(tmp_path):
    s = Session(tmp_path / "s.jsonl")
    for i in range(6):
        s.add({"role": "user", "content": str(i)})
    s.set_engine("claude", "abc", 6)
    s.replace([{"role": "user", "content": "summary"}, {"role": "user", "content": "local turn"}])
    for i in range(8):
        s.add({"role": "user", "content": f"later {i}"})
    assert len(engine.unseen(s, "claude")) == 10
    assert len(engine.unseen(Session.load(s.path), "claude")) == 10


class Hooks:
    def __getattr__(self, name):
        return lambda *a, **k: name


def cloud_agent(cwd, monkeypatch, script):
    cfg = config.Config(seats={"local": config.Seat("local", "Local", "http://127.0.0.1:9/v1"),
                               "opus": config.Seat("opus", "Opus", "", provider="claude", model="m")},
                        default_seat="opus", memory_dir=cwd)
    a = Agent(cfg, None, Hooks(), cwd, "opus")

    def fake(prompt, cwd_, hooks, *x, **k):
        async def run():
            script(hooks)
            return SimpleNamespace(text="done", session_id="sid", cost_usd=0, cost_total=False, input_tokens=0,
                                   cached_tokens=0, output_tokens=0)
        return SimpleNamespace(run=run)
    monkeypatch.setitem(engine.RUNNERS, "claude", fake)

    async def link():
        return "http://127.0.0.1:1/x"
    a.fleet_link = link
    return a


def test_undo_after_a_cloud_turn_reverts_that_turn_not_the_one_before(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q")
    old, mine = tmp_path / "old.txt", tmp_path / "new.txt"
    old.write_text("v1")
    mine.write_text("before")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "x")

    def script(hooks):
        h = hooks.tool_start("Bash", "{}")
        mine.write_text("claude wrote this")
        hooks.tool_end(h, None)
    a = cloud_agent(tmp_path, monkeypatch, script)
    a.snaps.start_turn()                     # an earlier local turn edited old.txt
    a.snaps.save(old)
    old.write_text("v2")
    a.snaps.save_after(old)
    asyncio.run(a.turn("go"))
    a.snaps.undo()
    assert (mine.read_text(), old.read_text()) == ("before", "v2")


def test_a_cut_off_cloud_turn_stays_in_the_chat(tmp_path, monkeypatch):
    def script(hooks):
        hooks.step_start()
        hooks.text("I changed the parser and")
        hooks.tool_start("Edit", "{}")
        raise asyncio.CancelledError
    a = cloud_agent(tmp_path, monkeypatch, script)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(a.turn("go"))
    last = a.session.messages[-1]
    assert last["role"] == "assistant" and "changed the parser" in last["content"]
    assert "Edit" in last["content"] and last["content"].endswith("[interrupted]")


def test_sweep_leaves_an_agent_that_is_still_committing(tmp_path):
    sub = SimpleNamespace(n=1, state="done", git_copy=True, job=SimpleNamespace(status="running"))
    a = Agents.__new__(Agents)
    a.subs = {1: sub}

    async def merged(s):
        return True

    async def drop(s, m):
        raise AssertionError("removed a worktree that was still being committed")
    a._merged, a._drop = merged, drop
    assert asyncio.run(a.sweep()) == []
