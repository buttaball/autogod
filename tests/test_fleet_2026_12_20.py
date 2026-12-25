"""Subagent fleet fixes, each found by reading subagents.py and reproduced first.

- A git-copy agent's change to a TRACKED file under a folder named build, dist, target or venv was never committed
  (the finishing commit leaves those folders out as junk), the result said "no files changed", and removing the
  worktree then deleted the change.
- /agents clean in one window took a running agent of ANOTHER window for a leftover of an earlier run and removed
  the folder it was working in.
- After /agents clean, agent numbers started again at 1, and with the number came the old agent's pool session.
- A report file that was not UTF-8 raised out of the handback."""
import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

from autogod_code import config, subagents


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          check=True, capture_output=True, text=True).stdout


def _repo(tmp_path) -> Path:
    repo = tmp_path / "proj"
    (repo / "src" / "build").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    (repo / "src" / "build" / "mod.py").write_text("x = 1\n", encoding="utf-8")       # a source package named build
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _worktree(repo: Path, home: Path, n: int) -> Path:
    tree = home / "worktrees" / f"{repo.name}-agent-{n}"
    tree.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", str(tree), "-b", f"agent/{n}", "HEAD")
    return tree


def test_a_tracked_file_in_a_folder_named_build_is_committed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    repo = _repo(tmp_path)
    tree = _worktree(repo, tmp_path / "home", 1)
    (tree / "src" / "build" / "mod.py").write_text("x = 2  # the agent's work\n", encoding="utf-8")
    (tree / "build").mkdir()
    (tree / "build" / "out.o").write_text("junk")                    # new build output: still left out
    ok, out = asyncio.run(subagents._save(tree, "agent 1: x"))
    assert (ok, out) == (True, "committed")
    assert "the agent's work" in _git(repo, "show", "agent/1:src/build/mod.py")
    assert _git(tree, "status", "--porcelain", "--untracked-files=no") == ""       # nothing tracked left unsaved
    assert "out.o" not in _git(repo, "ls-tree", "-r", "--name-only", "agent/1")


def _agents(repo: Path):
    parent = SimpleNamespace(cwd=repo, hooks=SimpleNamespace(), session=SimpleNamespace(path=Path("chat-a.jsonl")))
    return subagents.Agents(parent)


def test_clean_leaves_another_windows_running_agent_alone(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(config, "HOME", home)
    repo = _repo(tmp_path)
    tree = _worktree(repo, home, 3)                      # window B's agent 3, at work in its worktree
    (tree / "app.py").write_text("print('half done')\n", encoding="utf-8")
    held = subagents._hold(tree)                         # what window B holds while agent 3 runs
    assert held is not None and subagents._in_use(tree)
    try:
        said = asyncio.run(_agents(repo).clean())        # /agents clean in window A
        assert tree.is_dir() and (tree / "app.py").read_text(encoding="utf-8") == "print('half done')\n"
        assert "another AUTOGOD window" in said and "agent 3" in said
    finally:
        held.close()
    # its run is over (or its window is gone): now it is a leftover, saved to its branch and removed
    assert not subagents._in_use(tree)
    said = asyncio.run(_agents(repo).clean())
    assert not tree.exists() and "half done" in _git(repo, "show", "agent/3:app.py")
    assert not subagents._live_file(tree).exists()


def test_the_lock_goes_when_the_agents_run_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    repo = _repo(tmp_path)
    tree = _worktree(repo, tmp_path / "home", 1)
    sub = subagents.Sub(1, "x", "t", repo, tree, "agent/1", "", "a")
    sub.live = subagents._hold(tree)
    assert subagents._in_use(tree)
    subagents._let_go(sub)
    assert sub.live is None and not subagents._in_use(tree) and not subagents._live_file(tree).exists()


def test_agent_numbers_are_not_reused_after_a_clean(tmp_path):
    a = _agents(tmp_path)

    async def run():
        first = await a._number(None)
        a.subs.clear()                                   # what /agents clean does to finished agents
        return first, await a._number(None), await a._number(None)

    assert asyncio.run(run()) == (1, 2, 3)


def test_a_report_that_is_not_utf8_does_not_lose_the_handback(tmp_path):
    sub = subagents.Sub(1, "x", "t", None, None, "", "", "a", home=tmp_path / "jobs")
    sub.report.parent.mkdir(parents=True)
    sub.report.write_bytes("found the bug in café.py".encode("cp1252"))        # written through a Windows shell
    child = SimpleNamespace(session=SimpleNamespace(messages=[{"role": "assistant", "content": "The final answer."}]))
    text = subagents._report(child, sub)
    assert "The final answer." in text
    assert "found the bug" in sub.report.read_text(encoding="utf-8")           # the earlier notes are kept too
