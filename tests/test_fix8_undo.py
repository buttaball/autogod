import os
import subprocess
import sys

import pytest

from autogod_code import undo


def _git(repo, *a):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c", "core.symlinks=true", *a],
                   check=True, capture_output=True)


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for name, body in files.items():
        (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "x")     # --allow-empty: a test may start from a repo with no files
    return repo


def _snaps(tmp_path, monkeypatch):
    monkeypatch.setattr(undo, "make_private", lambda *_: None)
    return undo.Snapshots(tmp_path / "snaps")


def test_command_then_edit_undoes_to_the_start_of_the_turn(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"f.txt": "A\n"})
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    f = repo / "f.txt"
    f.write_text("B\n", encoding="utf-8")        # a command changed it
    s.save(f)                                    # then the edit tool saves its "before"
    f.write_text("C\n", encoding="utf-8")
    s.save_after(f)
    s.end_turn()
    s.undo()
    assert f.read_text(encoding="utf-8") == "A\n"


def test_outside_project_file_is_backed_up_not_the_repo_file_of_the_same_name(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"config.py": "REPO\n"})
    outside = tmp_path / "other"
    outside.mkdir()
    o = outside / "config.py"
    o.write_text("OUTSIDE\n", encoding="utf-8")
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    s.save(o)
    o.write_text("CHANGED\n", encoding="utf-8")
    s.save_after(o)
    s.end_turn()
    s.undo()
    assert o.read_text(encoding="utf-8") == "OUTSIDE\n"


def test_undo_of_a_command_change_writes_in_place(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"run.sh": "one\n"})
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    f = repo / "run.sh"
    f.write_text("two\n", encoding="utf-8")
    alias = tmp_path / "alias"
    os.link(f, alias)                            # a hard link survives only if the file is rewritten, not replaced
    s.end_turn()
    s.undo()
    assert f.read_text(encoding="utf-8") == "one\n"
    assert alias.read_text(encoding="utf-8") == "one\n"


@pytest.mark.skipif(sys.platform == "win32", reason="needs a real exec bit")
def test_undo_recreating_a_deleted_command_file_restores_the_exec_bit(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {})
    f = repo / "run.sh"
    f.write_text("echo\n", encoding="utf-8")
    f.chmod(0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "exec")
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    f.unlink()
    f.write_text("changed\n", encoding="utf-8")
    f.unlink()
    s.end_turn()
    s.undo()
    assert f.read_text(encoding="utf-8") == "echo\n"
    assert os.access(f, os.X_OK)


def test_undo_restores_a_symlink_without_writing_through_it(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"a": "A\n", "b": "B\n"})
    try:
        os.symlink("a", repo / "link")
    except OSError:
        pytest.skip("symlinks not allowed")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "link")
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    (repo / "link").unlink()
    os.symlink("b", repo / "link")
    s.end_turn()
    s.undo()
    assert (repo / "b").read_text(encoding="utf-8") == "B\n"
    assert (repo / "a").read_text(encoding="utf-8") == "A\n"
    assert os.readlink(repo / "link") == "a"
