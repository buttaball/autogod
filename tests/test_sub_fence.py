"""A subagent's shell commands stay in its own folder (danger.fence, wired in by subagents._child). The main session
has no fence: the same commands there go to the normal checks, exactly as before."""
import asyncio
import subprocess
import sys

import pytest

from autogod_code import danger
from autogod_code.tools import Tools


@pytest.fixture
def trees(tmp_path, monkeypatch):
    # (the fence lets the temp folder through as scratch, except when the project itself lives in it, as here)
    main, tree, rep = tmp_path / "main", tmp_path / "wt" / "main-agent-1", tmp_path / "home" / "jobs" / "c" / "agent-1"
    for d in (main, tree / "sub", rep):
        d.mkdir(parents=True)
    return main, tree, rep


def test_fence_refuses_stepping_outside(trees):
    main, tree, rep = trees
    f = lambda cmd: danger.fence(cmd, tree, (rep,))
    assert "leaves your working folder" in f(f"cd {main} && git commit -am x")
    assert "leaves your working folder" in f("cd .. && ls")
    assert "leaves your working folder" in f(f'bash -c "cd {main} && make"')
    assert "points outside" in f(f"git -C {main} apply fix.patch")
    assert "points outside" in f(f"git --git-dir={main}/.git commit -m x")
    assert "points outside" in f(f"python gen.py --out {main}/a.py")
    assert "points outside" in f(f"python gen.py --output={main}/a.py")
    assert "points outside" in f(f"python gen.py -o {main}/a.py")
    assert "points outside" in f(f"make -C {main} install")
    assert "points outside" in f(f"tar xf x.tar -C{main}")
    assert "points outside" in f(f"patch -d {main} -p1")
    assert "git stash" in f("git stash")
    assert "git stash" in f("git stash pop")
    assert "git stash" in f("git -c core.x=1 stash push -m wip")
    assert "outside your working folder" in f(f"echo hi > {main}/a.txt")
    assert "outside your working folder" in f(f"cp a.txt {main}/a.txt")
    assert "outside your working folder" in f(f"cd sub && rm ../../x")


def test_fence_lets_normal_work_through(trees):
    main, tree, rep = trees
    f = lambda cmd: danger.fence(cmd, tree, (rep,))
    for cmd in ("git commit -am x", "git status && git diff", "cd sub && pytest -q && cd .. && ls",
                "python gen.py --out build/a.py", "python gen.py -o sub/a.py", "grep -o foo a.txt", "sort -o out.txt in.txt",
                "git stash list", "git stash show -p", f"cat {main}/README.md", f"ls {main}", f"diff {main}/a.py a.py",
                "make -C sub", f"git -C {tree} log -1", "echo hi > sub/a.txt", "cd -",
                f"echo done >> {rep}/report.md", f"cp notes.md {rep}/report.md", "pytest -q 2>&1 | tail -5",
                "echo x > /dev/null", "python -m pytest --tb=short -q"):
        assert f(cmd) == "", cmd


@pytest.mark.skipif(sys.platform.startswith("win"), reason="runs a real bash")
def test_bash_tool_refuses_only_with_a_fence(trees, tmp_path):
    main, tree, rep = trees
    for d in (main, tree):
        subprocess.run(["git", "-C", str(d), "init", "-q"], check=True)

    async def run():
        from autogod_code import policy as pol
        asked = []

        async def ask(req):
            asked.append(req.warning)
            return "no"
        sub = Tools(pol.Policy([], [], tree), tree, ask, shell="bash")
        sub.jobs.log_dir = tmp_path / "logs-sub"
        sub.bypass = lambda: True                      # approvals skipped: nothing would ask, the fence still holds
        sub.fence = lambda cmd: danger.fence(cmd, tree, (rep,))
        r = await sub.t_bash(f"cd {main} && touch escaped.txt")
        assert r.status == "BLOCKED" and "leaves your working folder" in r.text and not (main / "escaped.txt").exists()
        r = await sub.t_bash("git stash")
        assert r.status == "BLOCKED" and "git stash" in r.text
        r = await sub.t_bash("touch inside.txt && echo ok")
        assert r.ok and (tree / "inside.txt").exists()
        assert not asked
        # the main session: no fence, so the same command is not refused by it (with approvals skipped it just runs)
        mainT = Tools(pol.Policy([], [], tree), tree, ask, shell="bash")
        mainT.jobs.log_dir = tmp_path / "logs-main"
        mainT.bypass = lambda: True
        assert mainT.fence is None
        r = await mainT.t_bash(f"cd {main} && touch from-main.txt")
        assert r.ok and (main / "from-main.txt").exists()
        sub.jobs.stop_all()
        mainT.jobs.stop_all()
    asyncio.run(run())


def test_subagent_child_gets_the_fence():
    import inspect
    from autogod_code import subagents
    assert "child.tools.fence = " in inspect.getsource(subagents.Agents._child)
