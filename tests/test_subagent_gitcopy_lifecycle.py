"""E2E: the git_copy lifecycle on REAL git, not mocked: worktree add from the repo, the agent's
commit landing on agent/N, a real merge bringing it into the main tree, and the cleanup sweep removing the
worktree and the merged branch. The unit tests fake git; this one runs it (prove the whole path)."""
import asyncio
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from autogod_code import config
from autogod_code.config import Seat
from autogod_code.jobs import Jobs
from autogod_code.subagents import Agents

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs real git")


def _g(repo, *args):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_git_copy_lifecycle_on_real_git(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    repo = tmp_path / "repo"
    repo.mkdir()
    _g(repo, "init", "-q")
    _g(repo, "config", "user.name", "Test")
    _g(repo, "config", "user.email", "test@localhost")
    (repo / "seed.txt").write_text("seed", encoding="utf-8")
    _g(repo, "add", ".")
    _g(repo, "commit", "-qm", "seed")

    parent = Mock()
    parent.cwd = repo
    seat = Seat(config.FREE, "Pool", "http://test.invalid/v1")   # no /card/ in it: the up-check stays out
    parent.cfg = config.Config(seats={config.FREE: seat}, subagents=config.Subagents(seat=config.FREE, max=2))
    parent.seat_id = config.FREE
    parent.session = Mock(path=tmp_path / "sess.jsonl")
    parent.jobs = Jobs(tmp_path / "jobs", lambda j: None)
    parent.client = Mock(working_secs=Mock(return_value=2.0), card_of=Mock(return_value=""))
    agents = Agents(parent)

    gate = asyncio.Event()

    async def fake_run(sub):                     # stand-in for the model: its work happens in its own copy
        await gate.wait()
        (sub.cwd / "probe.txt").write_text("probe ok", encoding="utf-8")
        sub.state = "done"

    agents._run = fake_run

    async def go():
        r = await agents.start("write probe.txt", "probe", git_copy=True)
        assert r.ok, r.text
        n = r.extra["n"]
        assert f"branch agent/{n}" in r.text and f"git merge agent/{n}" in r.text
        sub = agents.subs[n]
        tree = config.HOME / "worktrees" / f"{repo.name}-agent-{n}"
        assert sub.tree == tree and tree.is_dir()               # the real worktree is on disk
        assert (tree / "seed.txt").is_file() and not (tree / "probe.txt").exists()
        assert _g(repo, "branch", "--list", f"agent/{n}").strip()
        gate.set()
        await asyncio.wait_for(sub.job._task, 10)
        return n, sub, await agents._finish(None, sub)

    n, sub, result = asyncio.run(go())
    assert result.ok and f"Branch agent/{n}" in result.text and "1 file" in result.text

    # its commit is really on the branch, and a real merge really brings it into the main tree
    assert _g(repo, "log", f"agent/{n}", "--format=%s", "-1").strip() == f"agent {n}: probe"
    assert _g(repo, "show", f"agent/{n}:probe.txt").strip() == "probe ok"
    assert not (repo / "probe.txt").exists()
    _g(repo, "merge", "-q", f"agent/{n}")
    assert (repo / "probe.txt").read_text(encoding="utf-8") == "probe ok"

    # the sweep notices the merged branch and removes the worktree and the branch with it
    assert asyncio.run(agents.sweep()) == [n] and sub.state == "merged"
    assert not sub.tree.exists()
    assert not _g(repo, "branch", "--list", f"agent/{n}").strip()