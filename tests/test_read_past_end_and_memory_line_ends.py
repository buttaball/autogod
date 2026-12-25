"""Two small truths.

read: an offset past the end of a file answered "(empty file)", telling the model a file with content had none.
append_memory: text mode on Windows wrote CRLF, into a brain synced to Linux and into LF files (mixed line ends)."""
import asyncio
import json
from unittest.mock import AsyncMock

from autogod_code import sessions, tools
from autogod_code.policy import Policy


def _read(tmp_path, **args):
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    return asyncio.run(t.run("read", json.dumps({"why": "test", **args})))


def test_reading_past_the_end_says_how_long_the_file_is(tmp_path):
    (tmp_path / "ten.txt").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
    r = _read(tmp_path, path="ten.txt", offset=50)
    assert r.ok and "empty file" not in r.text
    assert "line 50" in r.text and "10 lines" in r.text


def test_an_empty_file_still_says_empty(tmp_path):
    (tmp_path / "none.txt").write_text("", encoding="utf-8")
    assert _read(tmp_path, path="none.txt").text == "(empty file)"


def test_a_normal_read_is_unchanged(tmp_path):
    (tmp_path / "two.txt").write_text("a\nb\n", encoding="utf-8")
    assert _read(tmp_path, path="two.txt").text == "     1\ta\n     2\tb"


def test_a_new_memory_file_gets_lf_on_every_machine(tmp_path):
    p = tmp_path / "MEMORY.md"
    sessions.append_memory(p, "first")
    sessions.append_memory(p, "second")
    assert p.read_bytes() == b"- first\n- second\n"


def test_an_lf_memory_file_stays_lf(tmp_path):
    p = tmp_path / "MEMORY.md"
    p.write_bytes(b"# Memory\n- old")
    sessions.append_memory(p, "new")
    assert p.read_bytes() == b"# Memory\n- old\n- new\n"


def test_a_crlf_memory_file_stays_crlf(tmp_path):
    p = tmp_path / "MEMORY.md"
    p.write_bytes(b"# Memory\r\n- old\r\n")
    sessions.append_memory(p, "new")
    assert p.read_bytes() == b"# Memory\r\n- old\r\n- new\r\n"
