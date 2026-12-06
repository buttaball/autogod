import pytest

from autogod_code import updater

CASES = [
    ('tool.exe --target="C:\\Program Files\\App"', ["tool.exe", "--target=C:\\Program Files\\App"]),
    ('"C:\\Program Files\\App\\tool.exe" --x', ["C:\\Program Files\\App\\tool.exe", "--x"]),
    ("'C:\\Program Files\\App\\tool.exe' --x", ["C:\\Program Files\\App\\tool.exe", "--x"]),
    ("git -C 'C:\\my repo' pull", ["git", "-C", "C:\\my repo", "pull"]),
    ("ssh host echo it's", ["ssh", "host", "echo", "it's"]),
    ('a "b c" d', ["a", "b c", "d"]),
    ("C:\\tools\\up.exe --flag", ["C:\\tools\\up.exe", "--flag"]),
    ('say "a \\"quoted\\" word"', ["say", 'a "quoted" word']),
    ('copy "C:\\dir\\\\" x', ["copy", "C:\\dir\\", "x"]),
]


@pytest.mark.parametrize("text,want", CASES)
def test_windows_split(text, want):
    assert updater._split_windows(text) == want


def test_split_command_uses_it_on_windows(monkeypatch):
    monkeypatch.setattr(updater.os, "name", "nt")
    assert updater.split_command('tool.exe --target="C:\\Program Files\\App"') == \
        ["tool.exe", "--target=C:\\Program Files\\App"]


def test_windows_restart_keeps_one_waiting_parent(tmp_path, monkeypatch):
    """Windows: the first copy waits and starts the next one each time it exits with RESTART_CODE (os.execv there
    woke the shell beside the new copy, and mouse moves became typed junk). A supervised copy asks, never spawns."""
    import sys
    count, child = tmp_path / "n", tmp_path / "child.py"
    child.write_text("import os, sys\n"
                     f"p = {str(count)!r}\n"
                     "n = int(open(p).read()) if os.path.exists(p) else 0\n"
                     "open(p, 'w').write(str(n + 1))\n"
                     f"sys.exit({updater.RESTART_CODE} if n < 2 and os.environ.get({updater.SUPERVISED_ENV!r}) else 3)\n")
    assert updater.supervise([sys.executable, str(child)]) == 3
    assert count.read_text() == "3"
    if sys.platform == "win32":
        monkeypatch.setenv(updater.SUPERVISED_ENV, "1")
        with pytest.raises(SystemExit) as e:
            updater.reexec()
        assert e.value.code == updater.RESTART_CODE


def test_the_first_windows_copy_is_a_thin_parent(monkeypatch):
    """Windows in a terminal: the launcher becomes the waiting parent before the app loads; a copy it started, a pipe
    or another OS never does."""
    import io
    import sys

    class Tty(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr(updater.os, "name", "nt")
    monkeypatch.delenv(updater.SUPERVISED_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(sys, "stdout", Tty())
    assert updater.should_supervise()
    monkeypatch.setenv(updater.SUPERVISED_ENV, "1")
    assert not updater.should_supervise()
    monkeypatch.delenv(updater.SUPERVISED_ENV)
    monkeypatch.setattr(sys, "stdout", io.StringIO())       # piped: no
    assert not updater.should_supervise()
    monkeypatch.setattr(sys, "stdout", Tty())
    monkeypatch.setattr(updater.os, "name", "posix")
    assert not updater.should_supervise()
