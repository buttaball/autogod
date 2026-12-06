"""The grep tool's search (grep_tool.py), below Tools.t_grep: the Python walk, the context lines, the result text and
its limits. The ripgrep path runs the same cases when rg is installed, so the two can never drift apart."""
import os
import re
import shutil
from pathlib import Path

import pytest

from autogod_code import grep_tool as g
from autogod_code.policy import Policy

RG = g._rg_exe()
ENGINES = ["walk", pytest.param("rg", marks=pytest.mark.skipif(RG is None, reason="ripgrep is not installed"))]


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "node_modules" / "dep").mkdir(parents=True)
    (root / "private").mkdir()
    (root / "src" / "a.py").write_text("one\nneedle here\nthree\nfour\nfive\nneedle again\nseven\n", encoding="utf-8")
    (root / "src" / "b.txt").write_text("nothing\nNEEDLE loud\n", encoding="utf-8")
    (root / "node_modules" / "dep" / "x.js").write_text("needle in a dependency\n", encoding="utf-8")
    (root / "private" / "diary.txt").write_text("needle in a blocked folder\n", encoding="utf-8")
    (root / ".env").write_text("KEY=needle\n", encoding="utf-8")
    (root / "blob.bin").write_bytes(b"needle\0\0binary")
    (root / "photo.png").write_bytes(b"needle")
    return root


def run(engine, root, pattern, *, p=None, glob="", names=False, ctx=(0, 0), cap=30_000, flags=0, blocked=True):
    policy = Policy([root / "private"] if blocked else [], [], root)
    rx = re.compile(pattern, flags)
    target = p or root
    if engine == "rg":
        out = g.grep_rg(policy, root, RG, rx, target, glob, names, ctx, cap)
        assert out is not None
        return out
    return g.grep_walk(policy, root, rx, target, glob, names, ctx, cap)


def lines(text):
    return sorted(x.replace("\\", "/") for x in text.splitlines())


@pytest.mark.parametrize("engine", ENGINES)
def test_matches_are_path_line_text_and_skip_what_must_not_be_read(tree, engine):
    text, n = run(engine, tree, "needle")
    assert n == 2
    assert [x for x in lines(text) if x.startswith("src/")] == ["src/a.py:2: needle here", "src/a.py:6: needle again"]
    for hidden in ("node_modules", "private", ".env", "blob.bin", "photo.png"):
        assert hidden not in text


def test_the_walk_says_how_many_secret_files_it_left_alone(tree):
    text, _ = run("walk", tree, "needle")
    assert "[1 secret-looking files not searched; read one directly to ask the user]" in text


@pytest.mark.parametrize("engine", ENGINES)
def test_ignore_case_and_glob(tree, engine):
    text, n = run(engine, tree, "needle", flags=re.IGNORECASE)
    assert n == 3 and "src/b.txt:2: NEEDLE loud" in text.replace("\\", "/")
    text, n = run(engine, tree, "needle", flags=re.IGNORECASE, glob="*.txt")
    assert n == 1 and "a.py" not in text


@pytest.mark.parametrize("engine", ENGINES)
def test_names_lists_files_by_name_not_by_content(tree, engine):
    text, n = run(engine, tree, r"\.py$", names=True)
    assert n == 1 and lines(text) == ["src/a.py"]
    text, n = run(engine, tree, "diary", names=True)
    assert (text, n) == ("No matches.", 0)          # the blocked folder is not even listed


@pytest.mark.parametrize("engine", ENGINES)
def test_context_lines_use_a_dash_and_groups_are_split(tree, engine):
    text, n = run(engine, tree, "needle", ctx=(1, 1), glob="*.py")
    assert n == 2
    assert text.replace("\\", "/").splitlines() == [
        "src/a.py-1- one", "src/a.py:2: needle here", "src/a.py-3- three", "--",
        "src/a.py-5- five", "src/a.py:6: needle again", "src/a.py-7- seven"]


def test_context_windows_that_touch_are_one_group():
    hits: list[str] = []
    rows = ["a", "hit 1", "b", "hit 2", "c"]
    n = g.grep_context(Path("/r"), re.compile("hit"), Path("/r/f.txt"), rows, (1, 1), hits, 10)
    assert n == 2 and "--" not in hits and len(hits) == 5      # no line printed twice, no separator
    assert hits[1].endswith(":2: hit 1") and hits[2].endswith("-3- b")


def test_context_respects_the_room_left():
    hits: list[str] = []
    n = g.grep_context(Path("/r"), re.compile("x"), Path("/r/f"), ["x"] * 10, (0, 0), hits, 3)
    assert n == 3 and len(hits) == 3


@pytest.mark.parametrize("engine", ENGINES)
def test_a_single_file_can_be_the_target(tree, engine):
    text, n = run(engine, tree, "NEEDLE", p=tree / "src" / "b.txt")
    assert n == 1 and text.replace("\\", "/") == "src/b.txt:2: NEEDLE loud"


@pytest.mark.parametrize("engine", ENGINES)
def test_stops_at_200_matches_and_says_so(tmp_path, engine):
    root = tmp_path / "big"
    root.mkdir()
    (root / "many.txt").write_text("hit\n" * 500, encoding="utf-8")
    text, n = run(engine, root, "hit", blocked=False)
    assert n == 200 and text.endswith("[stopped at 200 matches; narrow the search]")


def test_a_long_result_is_cut_at_a_line_and_says_how_to_narrow():
    hits = [f"f.py:{i}: " + "x" * 50 for i in range(100)]
    body, n = g.grep_result(hits, 200, 0, False, 100, cap=1000)
    head = body.split("\n[cut at")[0]
    assert n == 100 and all(row in hits for row in head.splitlines())      # never half a line
    assert "[cut at 1,000 characters:" in body and "of 100 lines shown" in body and "names: true" in body


def test_result_notes():
    assert g.grep_result([], 200, 0, False, 0, 1000) == ("No matches.", 0)
    assert "[stopped after 10 s" in g.grep_result(["a:1: x"], 200, 0, True, 1, 1000)[0]
    both = g.grep_result(["a:1: x"], 200, 2, False, 1, 1000)[0]
    assert "[2 secret-looking files not searched" in both and "stopped" not in both


def test_a_file_over_the_size_limit_is_not_searched(tmp_path, monkeypatch):
    root = tmp_path / "p"
    root.mkdir()
    (root / "huge.txt").write_text("needle\n" * 50, encoding="utf-8")
    monkeypatch.setattr(g, "GREP_FILE_MAX", 100)
    assert run("walk", root, "needle", blocked=False) == ("No matches.", 0)


def test_the_walk_gives_back_what_it_has_when_time_runs_out(tmp_path, monkeypatch):
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.txt").write_text("needle\n", encoding="utf-8")
    monkeypatch.setattr(g, "GREP_TIME_S", -1.0)             # already out of time
    text, n = run("walk", root, "needle", blocked=False)
    assert n == 0 and "so this is only part of the folder" in text


def test_grep_falls_back_to_the_walk_when_rg_cannot_start_or_a_blocked_folder_is_inside(tree):
    policy = Policy([tree / "private"], [], tree)
    rx = re.compile("needle")
    # a blocked folder under the target: rg is never started (a made-up path would raise if it were)
    assert g.grep(policy, tree, "/no/such/rg", rx, tree, "", False, (0, 0), 30_000)[1] == 2
    open_policy = Policy([], [], tree)
    text, n = g.grep(open_policy, tree, "/no/such/rg", rx, tree / "src", "", False, (0, 0), 30_000)
    assert n == 2 and "needle here" in text                 # rg would not start: the walk answered


@pytest.mark.skipif(RG is None, reason="ripgrep is not installed")
def test_rg_hands_a_lookaround_pattern_to_the_walk(tree):
    policy = Policy([], [], tree)
    rx = re.compile(r"needle(?= here)")
    assert g.grep_rg(policy, tree, RG, rx, tree / "src", "", False, (0, 0), 30_000) is None
    assert g.grep(policy, tree, RG, rx, tree / "src", "", False, (0, 0), 30_000)[1] == 1


def test_binary_check_and_relative_paths(tmp_path):
    b, t = tmp_path / "b", tmp_path / "t"
    b.write_bytes(b"ab\0cd")
    t.write_text("plain", encoding="utf-8")
    assert g._is_binary(b) and not g._is_binary(t) and not g._is_binary(tmp_path / "missing")
    assert g._rel(tmp_path / "x" / "y.py", tmp_path).replace("\\", "/") == "x/y.py"
    assert g._rel(tmp_path / "y.py", tmp_path / "other") == str(tmp_path / "y.py")     # outside the root: whole path
    assert g._fmt_hit("a.py", 3, "   " + "z" * 300) == "a.py:3: " + "z" * 240


def test_own_rg_copy_wins_over_path(tmp_path, monkeypatch):
    own = tmp_path / "bin" / ("rg.exe" if os.name == "nt" else "rg")
    own.parent.mkdir()
    own.write_text("", encoding="utf-8")
    monkeypatch.setattr(g, "HOME", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/rg")
    assert g._rg_exe() == str(own)
    own.unlink()
    assert g._rg_exe() == "/usr/bin/rg"
