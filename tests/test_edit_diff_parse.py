"""Edits show a real diff (changed lines only, numbered, true +N -M), and a write or edit that breaks a file's syntax
says so in the result (Jack, 2026-11-18)."""
import asyncio
from unittest.mock import AsyncMock

from autogod_code import tools
from autogod_code.policy import Policy


def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    return tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))


def test_file_diff_is_numbered_and_counts_only_changes():
    before = "\n".join(f"line {i}" for i in range(1, 21))
    after = before.replace("line 5", "line five").replace("line 15", "line 15\nline 15b")
    text, add, rem = tools.file_diff(before, after)
    assert (add, rem) == (2, 1)
    assert "-    5  line 5" in text and "+    5  line five" in text and "+   16  line 15b" in text
    assert "     3  line 3" in text and "line 10" not in text and "  ..." in text


def test_edit_result_carries_the_real_diff(tmp_path, monkeypatch, run_immediate):
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    r = run_immediate(runner(tmp_path, monkeypatch).t_edit("a.txt", "two", "TWO"))
    assert r.ok and r.extra["summary"] == "+1 -1"
    assert "-    2  two" in r.extra["diff"] and "+    2  TWO" in r.extra["diff"]


def test_an_edit_that_breaks_python_says_so(tmp_path, monkeypatch, run_immediate):
    (tmp_path / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    r = run_immediate(runner(tmp_path, monkeypatch).t_edit("m.py", "return 1", "return (1"))
    assert r.ok and "m.py no longer parses (line 2" in r.text
    r = run_immediate(runner(tmp_path, monkeypatch).t_edit("m.py", "return (1", "return (2"))
    assert "still does not parse" in r.text


def test_a_write_of_bad_json_says_so_and_good_json_is_quiet(tmp_path, monkeypatch, run_immediate):
    t = runner(tmp_path, monkeypatch)
    r = run_immediate(t.t_write("c.json", '{"a": 1,}'))
    assert r.ok and "c.json no longer parses" in r.text
    r = run_immediate(t.t_write("c.json", '{"a": 1}'))
    assert r.ok and "parse" not in r.text
    r = run_immediate(t.t_write("notes.txt", "{{{"))
    assert r.ok and "parse" not in r.text


def test_grep_has_a_size_budget(tmp_path, monkeypatch, run_immediate):
    for i in range(30):
        (tmp_path / f"f{i}.txt").write_text("\n".join(("hit " if j % 10 == 0 else "pad ") + "x" * 200 for j in range(300)),
                                            encoding="utf-8")
    r = asyncio.run(runner(tmp_path, monkeypatch).t_grep("hit", ".", context=20))
    assert r.ok and len(r.text) < tools.OUT_CHARS + 600
    assert "[cut at 30,000 characters" in r.text and "names: true" in r.text
    r = asyncio.run(runner(tmp_path, monkeypatch).t_grep("hit", "f0.txt"))
    assert "[cut at" not in r.text
