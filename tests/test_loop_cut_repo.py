"""Three harness habits from Anthropic's agent posts (Jack, 2026-11-18: "do 3, 4, and 7"): a [loop] note when the
model goes in circles, a cut command output that says how to get the rest and argument errors that show the call's
shape, and the folder's git state in front of a chat's first message."""
import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

from autogod_code import gitrec, sessions
from autogod_code.agent import LOOP_REPEATS, Agent
from autogod_code.tools import CUT_HINT, Result, Tools, _clip, _shape


def agent():
    a = Agent.__new__(Agent)
    a.session = SimpleNamespace(incognito=True)      # gripes.log writes nothing
    a.repeats, a.edit_fails = {}, {}
    return a


def test_same_call_same_result_gets_a_loop_note_every_third_time():
    a = agent()
    notes = [a._loop_note("grep", '{"pattern": "x"}', Result("no matches")) for _ in range(LOOP_REPEATS * 2)]
    assert [bool(n) for n in notes] == ([False] * (LOOP_REPEATS - 1) + [True]) * 2
    assert "[loop]" in notes[LOOP_REPEATS - 1]


def test_a_changing_result_or_a_job_check_is_not_a_loop():
    a = agent()
    assert not any(a._loop_note("bash", '{"command": "ls"}', Result(f"run {i}")) for i in range(6))
    assert not any(a._loop_note("job", '{"id": 1}', Result("still running")) for _ in range(6))


def test_failed_edits_of_one_file_get_a_note_and_a_good_edit_resets():
    a = agent()
    bad = Result("Error: old_string not found", False, "FAILED")
    notes = [a._loop_note("edit", f'{{"path": "a.py", "old_string": "v{i}"}}', bad) for i in range(LOOP_REPEATS)]
    assert notes[-1] and "a.py" in notes[-1] and not any(notes[:-1])
    a._loop_note("edit", '{"path": "a.py", "old_string": "ok"}', Result("Edited a.py"))
    assert a.edit_fails == {}


def test_cut_says_how_to_get_the_rest_and_clipping_twice_changes_nothing():
    c = _clip("x" * 50_000, 30_000, CUT_HINT)
    assert len(c) <= 30_000 and CUT_HINT in c
    assert _clip(c, 30_000, CUT_HINT) == c
    assert CUT_HINT not in _clip("y" * 9000, 4000)          # a write preview is not a command: no hint


def test_argument_errors_show_the_shape():
    assert _shape(Tools.t_write) == '{"path": <path>, "content": <content>}'
    t = Tools.__new__(Tools)
    t.off, t.lead_why = set(), ""
    r = asyncio.run(t.run("write", '{"pth": "a.py"}'))
    assert not r.ok and '"path": <path>' in r.text


def test_repo_block_on_a_repo_and_nothing_outside(tmp_path: Path):
    assert gitrec.orient(tmp_path) == ""
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / "a.txt").write_text("a")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "first one"], check=True)
    (tmp_path / "b.txt").write_text("b")
    blk = gitrec.orient(tmp_path)
    assert blk.startswith("[repo:") and "on main" in blk and "b.txt" in blk and "first one" in blk
    assert "\n\n" not in blk
    # hidden on screen and out of the title
    stored = "[Tue 18 Nov 11:40 PM]\n" + blk + "\n\n[effort: high]\n\nfix the login bug"
    assert sessions._title(stored) == "fix the login bug"
    assert sessions.strip_blocks(blk + "\n\nfix it") == "fix it"
