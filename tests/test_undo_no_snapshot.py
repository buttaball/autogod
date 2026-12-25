"""/undo never guesses a turn's starting point from HEAD.

When `git stash create` failed (a merge with conflicts open, another git command holding the index lock) the
snapshot quietly became HEAD. Against HEAD every file they had already changed counts as "changed by a
command", so /undo wrote the committed version over uncommitted work the turn never touched. Now a snapshot that could
not be taken means command changes can't be undone, and /undo says so. A staged rename also puts the old name back."""
import subprocess

from autogod_code import undo

MINE = "committed\nMY UNCOMMITTED WORK FROM BEFORE THE TURN\n"


def _git(repo, *a, check=True):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          check=check, capture_output=True, text=True)


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    for name, body in {"notes.txt": "committed\n", "g.txt": "g v1\n", "f.txt": "base\n"}.items():
        (repo / name).write_text(body, encoding="utf-8", newline="")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _snaps(tmp_path, monkeypatch):
    monkeypatch.setattr(undo, "make_private", lambda *_: None)
    return undo.Snapshots(tmp_path / "snaps")


def _a_command_changes_g(repo, s, after_snapshot=lambda: None) -> list[str]:
    """One turn: their own uncommitted work is in notes.txt, a command changes g.txt only, then /undo."""
    (repo / "notes.txt").write_text(MINE, encoding="utf-8", newline="")
    s.start_turn()
    s.before_command(repo)
    after_snapshot()
    (repo / "g.txt").write_text("g v2, by a command\n", encoding="utf-8", newline="")
    s.end_turn()
    return s.undo()


def test_a_turn_with_a_snapshot_undoes_only_what_its_command_changed(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    out = _a_command_changes_g(repo, _snaps(tmp_path, monkeypatch))
    assert (repo / "g.txt").read_text(encoding="utf-8") == "g v1\n"
    assert (repo / "notes.txt").read_text(encoding="utf-8") == MINE
    assert len(out) == 1 and out[0].startswith("restored")


def test_an_open_merge_conflict_never_costs_earlier_work(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "f.txt").write_text("side\n", encoding="utf-8", newline="")
    _git(repo, "commit", "-qam", "side")
    _git(repo, "checkout", "-q", "main")
    (repo / "f.txt").write_text("main\n", encoding="utf-8", newline="")
    _git(repo, "commit", "-qam", "main")
    assert _git(repo, "merge", "side", check=False).returncode != 0      # the conflict is open: no stash can be made
    half_resolved = (repo / "f.txt").read_text(encoding="utf-8")
    out = _a_command_changes_g(repo, _snaps(tmp_path, monkeypatch))
    assert (repo / "notes.txt").read_text(encoding="utf-8") == MINE
    assert (repo / "f.txt").read_text(encoding="utf-8") == half_resolved
    assert len(out) == 1 and "could not take its snapshot" in out[0] and "can't be undone" in out[0]


def test_another_git_command_holding_the_index_never_costs_earlier_work(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    lock = repo / ".git" / "index.lock"
    (repo / "notes.txt").write_text(MINE, encoding="utf-8", newline="")
    lock.write_text("")                                    # as while another session's git command runs
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    lock.unlink()
    (repo / "g.txt").write_text("g v2, by a command\n", encoding="utf-8", newline="")
    s.end_turn()
    out = s.undo()
    assert (repo / "notes.txt").read_text(encoding="utf-8") == MINE
    assert len(out) == 1 and "could not take its snapshot" in out[0]


def test_a_renamed_file_comes_back_under_its_old_name(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("print('a')\n" * 30, encoding="utf-8", newline="")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a")
    s = _snaps(tmp_path, monkeypatch)
    s.start_turn()
    s.before_command(repo)
    _git(repo, "mv", "a.py", "b.py")                       # what `git mv` or `mv` + `git add -A` leaves behind
    s.end_turn()
    out = s.undo()
    assert (repo / "a.py").read_text(encoding="utf-8") == "print('a')\n" * 30
    assert any(o.startswith("restored") and o.rstrip(")").endswith("a.py (a command changed it") for o in out)
