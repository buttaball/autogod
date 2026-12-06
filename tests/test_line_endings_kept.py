"""An edit to a file with CRLF and LF lines mixed used to rewrite every line as CRLF, and a write over a CRLF file
turned it all into LF: noisy diffs on lines nobody meant to touch."""
from unittest.mock import AsyncMock

import pytest

from autogod_code import tools, tools_edit
from autogod_code.policy import Policy


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    return tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))


def test_edit_of_a_mixed_file_only_changes_its_own_line(tmp_path, runner, run_immediate):
    path = tmp_path / "mixed.txt"
    path.write_bytes(b"one\r\ntwo\nthree\r\nfour\n")

    result = run_immediate(runner.t_edit("mixed.txt", "three", "THREE"))

    assert result.ok
    assert path.read_bytes() == b"one\r\ntwo\nTHREE\r\nfour\n"


def test_edit_that_adds_lines_to_a_mixed_file_uses_the_neighbour_ending(tmp_path, runner, run_immediate):
    path = tmp_path / "mixed.txt"
    path.write_bytes(b"one\r\ntwo\nthree\r\n")

    result = run_immediate(runner.t_edit("mixed.txt", "two", "two\ntwo and a half"))

    assert result.ok
    assert path.read_bytes() == b"one\r\ntwo\ntwo and a half\nthree\r\n"


def test_pure_crlf_and_pure_lf_files_stay_as_they_were(tmp_path, runner, run_immediate):
    crlf, lf = tmp_path / "c.txt", tmp_path / "l.txt"
    crlf.write_bytes(b"a\r\nb\r\n")
    lf.write_bytes(b"a\nb\n")

    assert run_immediate(runner.t_edit("c.txt", "b", "B\nC")).ok
    assert run_immediate(runner.t_edit("l.txt", "b", "B\nC")).ok

    assert crlf.read_bytes() == b"a\r\nB\r\nC\r\n"
    assert lf.read_bytes() == b"a\nB\nC\n"


def test_write_over_a_crlf_file_keeps_crlf(tmp_path, runner, run_immediate):
    path = tmp_path / "win.txt"
    path.write_bytes(b"a\r\nb\r\n")

    assert run_immediate(runner.t_write("win.txt", "x\ny\n")).ok

    assert path.read_bytes() == b"x\r\ny\r\n"


def test_write_over_an_lf_file_or_a_new_file_stays_lf(tmp_path, runner, run_immediate):
    (tmp_path / "unix.txt").write_bytes(b"a\nb\n")

    assert run_immediate(runner.t_write("unix.txt", "x\ny\n")).ok
    assert run_immediate(runner.t_write("new.txt", "x\ny\n")).ok

    assert (tmp_path / "unix.txt").read_bytes() == b"x\ny\n"
    assert (tmp_path / "new.txt").read_bytes() == b"x\ny\n"


def test_keep_endings_last_line_without_a_newline():
    assert tools_edit.keep_endings("a\r\nb\nc", "a\nB\nc") == "a\r\nB\nc"
    assert tools_edit.keep_endings("a\r\nb\n", "a\nb\nz\n") == "a\r\nb\nz\n"
