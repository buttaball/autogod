"""A yes/no argument sent as the word is read as the word.

"false" is a non-empty string, so it counted as true: an edit with `"replace_all": "false"` whose old_string appears
several times replaced every one instead of answering "appears N times", and a grep with `"names": "false"` gave
names only. (The agent tool already read git_copy this way.)"""
import asyncio
import json
from unittest.mock import AsyncMock

from autogod_code import tools
from autogod_code.policy import Policy


def _tools(tmp_path):
    return tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))


def _run(t, name, **args):
    return asyncio.run(t.run(name, json.dumps({"why": "test", **args})))


def test_replace_all_false_as_a_word_does_not_replace_all(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x = 1\nx = 1\n", encoding="utf-8", newline="")
    r = _run(_tools(tmp_path), "edit", path="a.txt", old_string="x = 1", new_string="x = 2", replace_all="false")
    assert not r.ok and "2" in r.text                        # the "appears 2 times" answer, as with a real false
    assert f.read_text(encoding="utf-8") == "x = 1\nx = 1\n"


def test_replace_all_true_as_a_word_still_replaces_all(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x = 1\nx = 1\n", encoding="utf-8", newline="")
    r = _run(_tools(tmp_path), "edit", path="a.txt", old_string="x = 1", new_string="x = 2", replace_all="True")
    assert r.ok and f.read_text(encoding="utf-8") == "x = 2\nx = 2\n"


def test_the_word_inside_an_edits_list_is_read_the_same(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x = 1\nx = 1\n", encoding="utf-8", newline="")
    r = _run(_tools(tmp_path), "edit", path="a.txt",
             edits=[{"old_string": "x = 1", "new_string": "x = 2", "replace_all": "false"}])
    assert not r.ok and f.read_text(encoding="utf-8") == "x = 1\nx = 1\n"


def test_grep_names_false_as_a_word_still_shows_the_lines(tmp_path):
    (tmp_path / "a.txt").write_text("needle here\n", encoding="utf-8")
    r = _run(_tools(tmp_path), "grep", pattern="needle", names="false")
    assert r.ok and "needle here" in r.text


def test_yes_as_a_word_is_yes(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x = 1\nx = 1\n", encoding="utf-8", newline="")
    r = _run(_tools(tmp_path), "edit", path="a.txt", old_string="x = 1", new_string="x = 2", replace_all="yes")
    assert r.ok and f.read_text(encoding="utf-8") == "x = 2\nx = 2\n"


def test_real_json_flags_are_untouched(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x = 1\nx = 1\n", encoding="utf-8", newline="")
    assert not _run(_tools(tmp_path), "edit", path="a.txt", old_string="x = 1", new_string="x = 2", replace_all=False).ok
    assert _run(_tools(tmp_path), "edit", path="a.txt", old_string="x = 1", new_string="x = 2", replace_all=True).ok
    assert f.read_text(encoding="utf-8") == "x = 2\nx = 2\n"
