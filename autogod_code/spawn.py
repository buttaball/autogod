"""Another AUTOGOD in a new terminal window: the [+] in the top right corner (ui/clone.py).

Jack, 2026-11-20: "a little button ... really inconspicuously ... so you don't have to open a whole new terminal and
type autogod. It's just one button and it spawns another AUTOGOD terminal."

The new one runs what the launchers run (`python -m autogod_code`, the Windows shortcut is `wt -d <home> <py> -m
autogod_code`), in the folder this chat works in, as a fresh chat. The terminal is the one we are running in when
it can be told (Windows Terminal, Ptyxis, GNOME Terminal, Konsole, kitty, ...), else the first one found."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def app_command() -> list[str]:
    """How to start AUTOGOD again: this same Python, `-m autogod_code` (pythonw has no console: use python)."""
    py = Path(sys.executable)
    if py.name.lower() == "pythonw.exe" and (py.parent / "python.exe").exists():
        py = py.parent / "python.exe"
    return [str(py), "-m", "autogod_code"]


# terminal name -> argv builder (cwd, cmd). Order = the fallback order when the parent cannot be told.
LINUX = {
    "ptyxis": lambda d, c: ["ptyxis", "--new-window", "-d", d, "--", *c],
    "gnome-terminal": lambda d, c: ["gnome-terminal", "--window", f"--working-directory={d}", "--", *c],
    "kgx": lambda d, c: ["kgx", f"--working-directory={d}", "-e", " ".join(map(_q, c))],
    "konsole": lambda d, c: ["konsole", "--workdir", d, "-e", *c],
    "kitty": lambda d, c: ["kitty", "--directory", d, *c],
    "wezterm": lambda d, c: ["wezterm", "start", "--cwd", d, "--", *c],
    "alacritty": lambda d, c: ["alacritty", "--working-directory", d, "-e", *c],
    "foot": lambda d, c: ["foot", "-D", d, *c],
    "xfce4-terminal": lambda d, c: ["xfce4-terminal", f"--working-directory={d}", "-x", *c],
    "tilix": lambda d, c: ["tilix", "-w", d, "-e", " ".join(map(_q, c))],
    "xterm": lambda d, c: ["xterm", "-e", *c],
}


def _q(s: str) -> str:
    import shlex
    return shlex.quote(s)


def _parents() -> list[str]:
    """Process names above us, nearest first (Linux /proc; empty elsewhere or when unreadable)."""
    out: list[str] = []
    pid = os.getppid()
    for _ in range(12):
        try:
            name = Path(f"/proc/{pid}/comm").read_text().strip()
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            break
        out.append(name)
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            break
        if pid <= 1:
            break
    return out


def _linux_terminal(which=shutil.which, parents=_parents) -> str | None:
    """The terminal we sit in (a parent process by name, e.g. ptyxis-agent -> ptyxis), else the first installed."""
    names = parents()
    for n in names:
        for term in LINUX:
            if n == term or n.startswith(term + "-") or (term == "gnome-terminal" and n.startswith("gnome-terminal")):
                if which(term):
                    return term
    env = os.environ.get("TERMINAL", "")
    if env and Path(env).name in LINUX and which(env):
        return Path(env).name
    for term in LINUX:
        if which(term):
            return term
    return None


def plan(cwd: Path, platform: str = sys.platform, which=shutil.which, parents=_parents) -> tuple[list[str], dict]:
    """(argv, Popen extras) that open a new window running AUTOGOD in cwd. Raises RuntimeError when no terminal
    can be found."""
    cmd, d = app_command(), str(cwd)
    if platform.startswith("win"):
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        wt = which("wt.exe") or which("wt")
        if wt:
            return [wt, "-w", "new", "-d", d, *cmd], {"creationflags": flags}
        console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        return cmd, {"creationflags": console}                    # no Windows Terminal: a plain console window
    if platform == "darwin":
        script = f'tell application "Terminal" to do script "cd {_q(d)} && {" ".join(map(_q, cmd))}"'
        return ["osascript", "-e", script, "-e", 'tell application "Terminal" to activate'], {"start_new_session": True}
    term = _linux_terminal(which, parents)
    if term is None:
        raise RuntimeError("no terminal app found to open a new window in (set $TERMINAL)")
    return LINUX[term](d, cmd), {"start_new_session": True}


def new_window(cwd: Path) -> None:
    """Open the new window and return at once; it outlives this one. Raises RuntimeError / OSError on failure."""
    argv, extra = plan(cwd)
    subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, **extra)
