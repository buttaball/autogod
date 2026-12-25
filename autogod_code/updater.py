"""The version id and the update button.

This program's promise is that the seat addresses are the only network traffic it makes, so the app never opens a
connection for an update. It only runs the local commands the config names (update_command, update_check_command),
with no shell, on this machine. Those commands may use ssh or git; that is the owner's choice, not the program's.

The version id: `git rev-parse --short HEAD` when the folder is a git checkout (a local process, no network),
otherwise the first line of `.synced-from`, which a sync script writes next to the code.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent       # the folder holding autogod_code/
NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UPDATE_TIMEOUT = 600
CHECK_TIMEOUT = 20


def _split_windows(text: str) -> list[str]:
    """Windows command-line rules: double quotes group (also in the middle of an argument, --x="C:\\a b"), backslashes
    are only special in front of a double quote. As before, a single-quoted argument ('C:\\a b\\x.exe') is one
    argument too, when the quote opens it; a single quote anywhere else is just a character."""
    out: list[str] = []
    cur: list[str] = []
    started = in_dq = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            run = j - i
            if j < n and text[j] == '"':
                cur.append("\\" * (run // 2))
                if run % 2:
                    cur.append('"')
                    i = j + 1
                else:
                    i = j                       # the quote itself is handled next round
            else:
                cur.append("\\" * run)
                i = j
            started = True
        elif c == '"':
            in_dq = not in_dq
            started = True
            i += 1
        elif c == "'" and not started and not in_dq and text.find("'", i + 1) > 0:
            end = text.index("'", i + 1)
            cur.append(text[i + 1:end])
            started = True
            i = end + 1
        elif c.isspace() and not in_dq:
            if started:
                out.append("".join(cur))
                cur, started = [], False
            i += 1
        else:
            cur.append(c)
            started = True
            i += 1
    if started:
        out.append("".join(cur))
    return out


def split_command(value) -> list[str]:
    """A config value (one command line, or a YAML list) as an argument list. No shell is ever involved."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if str(x).strip()]
    text = str(value).strip()
    if not text:
        return []
    if os.name == "nt":                                 # posix mode would eat the backslashes in C:\paths
        return _split_windows(text)
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _kill_tree(proc: subprocess.Popen) -> str:
    """Stop a command and everything it started. Returns "" when that worked, else why it didn't."""
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, text=True,
                               timeout=10, stdin=subprocess.DEVNULL, creationflags=NOWINDOW, errors="replace")
            if r.returncode != 0:
                return (r.stderr or r.stdout).strip() or f"taskkill stopped with code {r.returncode}"
        else:
            os.killpg(proc.pid, 9)                      # its own session (start_new_session), so this is only its tree
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    return ""


def run(argv: list[str], cwd: Path | str | None = None, timeout: int = UPDATE_TIMEOUT) -> tuple[bool, str]:
    """Run one local command (never a shell). Returns (worked, its output or the reason it did not).
    A command that runs past the timeout is stopped with everything it started, so no child is left holding on."""
    if not argv:
        return False, "No command is set."
    try:
        p = subprocess.Popen(argv, cwd=str(cwd) if cwd else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, stdin=subprocess.DEVNULL, creationflags=NOWINDOW, encoding="utf-8",
                             errors="replace", start_new_session=os.name != "nt")
    except FileNotFoundError:
        return False, f"Couldn't run {argv[0]}: it isn't installed or isn't on the path."
    except OSError as e:
        return False, f"Couldn't run {argv[0]}: {e.strerror or e}"
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        msg = f"{argv[0]} took longer than {timeout} s, so it was stopped."
        problem = _kill_tree(p)
        if problem:
            msg += f" Stopping what it started failed ({problem}), so some of it may still be running."
        try:
            p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            msg += " Its output is still held open by a process that would not stop."
        return False, msg
    out, err = (out or "").strip(), (err or "").strip()
    if p.returncode == 0:
        return True, out
    return False, err or out or f"{argv[0]} stopped with code {p.returncode}."


def _git_id(root: Path) -> str:
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(root), capture_output=True, text=True,
                           timeout=5, stdin=subprocess.DEVNULL, creationflags=NOWINDOW, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.strip().splitlines()[0].strip() if p.returncode == 0 and p.stdout.strip() else ""


def local_version(root: Path | str | None = None) -> str:
    """The id of the code that is running: the git short hash, else the .synced-from line, else "" (unknown)."""
    root = Path(root) if root else ROOT
    if (root / ".git").exists():                    # a folder, or a file in a git worktree
        got = _git_id(root)
        if got:
            return got
    for f in (root / ".synced-from", root / "autogod_code" / ".synced-from"):
        try:
            line = f.read_text(encoding="utf-8").strip().splitlines()
        except OSError:
            continue
        if line and line[0].split():
            return line[0].split()[0]                # the id is the first word; a date or note after it is ignored
    return ""


def same_version(a: str, b: str) -> bool:
    """Ids match when one starts with the other (a short and a long hash of the same commit)."""
    a, b = a.strip().lower(), b.strip().lower()
    if not a or not b:
        return False
    n = min(len(a), len(b))
    return (n >= 4 and a[:n] == b[:n]) or a == b


def check_newest(check_value, root: Path | str | None = None) -> str:
    """The newest version id update_check_command prints, or "" when there is no command or it failed (silently)."""
    argv = split_command(check_value)
    if not argv:
        return ""
    ok, out = run(argv, cwd=root or ROOT, timeout=CHECK_TIMEOUT)
    if not ok:
        return ""
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return lines[0][:64] if lines else ""


def run_update(update_value, root: Path | str | None = None) -> tuple[bool, str]:
    return run(split_command(update_value), cwd=root or ROOT, timeout=UPDATE_TIMEOUT)


def version_line(version: str, vid: str) -> str:
    return f"v{version} · {vid}" if vid else f"v{version}"


@dataclass
class UpdateState:
    status: str = "idle"        # idle / ready / updating / done / failed
    local: str = ""
    newest: str = ""
    message: str = ""           # the error text when it failed

    @property
    def ready(self) -> bool:
        return self.status == "ready"


SUPERVISED_ENV = "AUTOGOD_SUPERVISED"    # set in a copy that a waiting first copy started (Windows)
HANDOFF_ENV = "AUTOGOD_RESTART_ENV"      # ...with the file that copy leaves its AUTOGOD_* settings in for the next one
RESTART_CODE = 75                         # a supervised copy exits with this to be started again


def reexec() -> None:
    """Run the same Python with the same arguments again, in the same folder, and never return. Call it only after
    the screen has shut down. Tests replace this function.

    Windows has no real exec: os.execv starts a new process and ends this one, so the shell that launched AUTOGOD
    wakes up and reads the console beside the new copy, and every mouse move lands in the shell as typed junk
So there the first copy stays as a quiet
    parent that waits (supervise), and a later restart is asked of it with RESTART_CODE."""
    argv = list(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])
    argv[0] = sys.executable
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except (OSError, ValueError, AttributeError):
            pass
    if os.name != "nt":
        os.execv(sys.executable, argv)
    if os.environ.get(SUPERVISED_ENV):
        _leave_env()
        sys.exit(RESTART_CODE)                          # the waiting parent starts the new copy
    sys.exit(supervise(argv))


def should_supervise() -> bool:
    """Start as the thin waiting parent? Windows, the app in a terminal, not already a copy a parent started. The
    parent used to be whatever copy ran first, kept after its first /update with the whole old app still loaded
    (a 483 MB parent beside a 249 MB app). Now
    the first process starts the app as its child before importing anything big, so it stays a few MB."""
    if os.name != "nt" or os.environ.get(SUPERVISED_ENV):
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def supervise_self() -> int:
    """Run this same command as the child copy and wait (see should_supervise)."""
    argv = list(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])
    argv[0] = sys.executable
    return supervise(argv)


def supervise(argv: list[str]) -> int:
    """Run argv in this console and wait, again each time it exits with RESTART_CODE; its last exit code. Ctrl+C
    belongs to the copy on screen, so this one ignores it while it waits."""
    import signal
    import tempfile
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    fd, handoff = tempfile.mkstemp(prefix="autogod-restart-", suffix=".json")
    os.close(fd)
    env = {**os.environ, SUPERVISED_ENV: "1", HANDOFF_ENV: handoff}
    try:
        while True:
            rc = subprocess.call(argv, env=env)
            if rc != RESTART_CODE:
                return rc
            env = _inherit(env, handoff)
    finally:
        signal.signal(signal.SIGINT, old)
        try:
            os.unlink(handoff)
        except OSError:
            pass


def _leave_env() -> None:
    """What a real exec hands on by itself: this copy's AUTOGOD_* settings, left for the next one. The waiting parent
    starts every copy with the environment it had at the very start, so what the app set before a restart was lost
    on Windows: AUTOGOD_AGREED (the launch agreement came up again after every /update), AUTOGOD_RESUME (the chat
    was not reopened), a family copy's "already updated" mark."""
    path = os.environ.get(HANDOFF_ENV)
    if not path:
        return
    try:
        import json
        with open(path, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in os.environ.items() if k.upper().startswith("AUTOGOD_")}, f)
    except OSError:
        pass                                            # the restart still happens, as before


def _inherit(env: dict, handoff: str) -> dict:
    """The next copy's environment: the parent's, with every AUTOGOD_* setting as the copy that just ended left it
    (set, changed or removed). Nothing left behind = unchanged."""
    try:
        import json
        with open(handoff, encoding="utf-8") as f:
            left = json.load(f)
        open(handoff, "w").close()                      # read once: the next restart leaves its own
    except (OSError, ValueError):
        return env
    if not isinstance(left, dict):
        return env
    out = {k: v for k, v in env.items() if not k.upper().startswith("AUTOGOD_")}
    out.update({str(k): str(v) for k, v in left.items()})
    out[SUPERVISED_ENV], out[HANDOFF_ENV] = "1", handoff
    return out
