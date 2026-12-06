"""A lone surrogate (half an emoji from the model) used to empty the file: open(..., "w") cut it to nothing, then the
write failed on the character. And a non-UTF-8 file's bytes came back in the result as surrogates, which then broke
the session file and every later request."""
import json
import os
import stat
from unittest.mock import AsyncMock

import pytest

from autogod_code import sessions, tools, tools_edit
from autogod_code.policy import Policy

HALF = "\ud83d"          # the first half of an emoji, alone


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    return tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))


def test_edit_with_half_an_emoji_leaves_the_file_alone(tmp_path, runner, run_immediate):
    path = tmp_path / "a.py"
    path.write_text("x = 1\ny = 2\n", encoding="utf-8")

    result = run_immediate(runner.run("edit", json.dumps({"path": "a.py", "old_string": "x = 1", "new_string": "x = '" + HALF + "'"})))

    assert not result.ok
    assert "broken character" in result.text
    assert path.read_text(encoding="utf-8") == "x = 1\ny = 2\n"


def test_multi_edit_with_half_an_emoji_names_the_edit(tmp_path, runner, run_immediate):
    path = tmp_path / "a.py"
    path.write_text("x = 1\ny = 2\n", encoding="utf-8")
    edits = [{"old_string": "x = 1", "new_string": "x = 3"}, {"old_string": "y = 2", "new_string": "y = '" + HALF + "'"}]

    result = run_immediate(runner.t_edit("a.py", edits=edits))

    assert not result.ok and "edit 2 new_string" in result.text
    assert path.read_text(encoding="utf-8") == "x = 1\ny = 2\n"


def test_write_with_half_an_emoji_keeps_the_old_file(tmp_path, runner, run_immediate):
    path = tmp_path / "a.txt"
    path.write_text("keep me\n", encoding="utf-8")

    result = run_immediate(runner.run("write", json.dumps({"path": "a.txt", "content": "new " + HALF})))

    assert not result.ok and "broken character" in result.text
    assert path.read_text(encoding="utf-8") == "keep me\n"


def test_editing_a_latin1_file_gives_text_that_can_be_saved(tmp_path, runner, run_immediate, monkeypatch):
    monkeypatch.setattr(sessions.config, "SESSIONS", tmp_path / "sessions")
    (tmp_path / "sessions").mkdir()
    path = tmp_path / "old.txt"
    path.write_bytes(b"caf\xe9 one\nold\ncaf\xe9 two\n")

    result = run_immediate(runner.run("edit", json.dumps({"path": "old.txt", "old_string": "old", "new_string": "new"})))

    assert result.ok
    assert path.read_bytes() == b"caf\xe9 one\nnew\ncaf\xe9 two\n"          # the other bytes are untouched
    json.dumps([result.text, result.head, result.extra], ensure_ascii=False).encode("utf-8")      # must not raise
    assert "\ufffd" in result.text                                            # shown as the replacement mark


def test_session_add_never_raises_on_a_surrogate(tmp_path):
    s = sessions.Session(tmp_path / "chat.jsonl")
    s.meta = {"type": "meta", "created": 0, "cwd": str(tmp_path), "seat": "x"}

    s.add({"role": "tool", "tool_call_id": "c1", "content": "caf\udce9 " + HALF})
    s.add({"role": "user", "content": "still works"})

    json.dumps(s.messages, ensure_ascii=False).encode("utf-8")                # what a request would send
    back = sessions.Session.load(tmp_path / "chat.jsonl")
    assert [m["content"] for m in back.messages] == ["caf\ufffd \ufffd", "still works"]


def test_save_bytes_keeps_the_old_file_when_the_write_fails(tmp_path, monkeypatch):
    path = tmp_path / "a.txt"
    path.write_bytes(b"old content")

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tools_edit.os, "replace", boom)
    monkeypatch.setattr(tools_edit.Path, "write_bytes", boom)
    with pytest.raises(OSError):
        tools_edit.save_bytes(path, b"new content")

    assert path.read_bytes() == b"old content"
    assert [x.name for x in tmp_path.iterdir()] == ["a.txt"]                  # no temp file left behind


@pytest.mark.skipif(os.name == "nt", reason="no exec bit on Windows")
def test_an_edit_keeps_the_exec_bit(tmp_path, runner, run_immediate):
    path = tmp_path / "run.sh"
    path.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
    path.chmod(0o755)

    result = run_immediate(runner.t_edit("run.sh", "echo old", "echo new"))

    assert result.ok and path.read_text(encoding="utf-8") == "#!/bin/sh\necho new\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o755


@pytest.mark.skipif(os.name == "nt", reason="symlinks need rights on Windows")
def test_an_edit_through_a_symlink_changes_the_real_file(tmp_path, runner, run_immediate):
    real = tmp_path / "real.txt"
    real.write_text("old\n", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    result = run_immediate(runner.t_edit("link.txt", "old", "new"))

    assert result.ok and real.read_text(encoding="utf-8") == "new\n"
    assert link.is_symlink()
