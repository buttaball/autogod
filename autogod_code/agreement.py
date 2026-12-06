"""The launch agreement (Jack, 2026-11-15): the first thing on screen, every launch, before the app.

  "like how Claude Code says accessing workspace, check the safety check before you open it ... it loads the full thing
  in the background so that you get the illusion that it's super fast ... do you agree not to cause malicious harm."

Plain text and the standard library only, so it is up ~0.1 s after Python starts; `preload` imports the app on a thread
while it shows. One centred column: the chat's own chrome AUTOGOD wordmark (banner_art.py, the widest set that fits;
dropped on a window too short for it), the rules under it, the choice under them (Jack, 2026-11-15: the cross went,
"make the opening screen look better itself"). NO is picked when it opens: down arrow to YES, then enter (not an instant bypass). The first launch,
and any launch after the rules change, asks for a full name first; the name, the time and the rules' hash are kept in
~/.autogod/launch_agreement.json. NO, esc or ctrl+c quits. A restart from /update (AUTOGOD_AGREED in its environment)
does not ask again.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from . import timeline
from .banner_art import SETS         # pixel data only (~1 ms); banner.py itself pulls in Textual

RULES = """\
\x1b[1;3mThis is an extremely powerful tool.\x1b[0m
It runs commands, changes and deletes files, and writes and runs
programs on this computer. A bad request can do real damage.

\x1b[1mBY USING IT YOU AGREE:\x1b[0m
  · No malware, or anything built to break into, spy on, or mess
    with someone else's computer, account or network.
  · Don't hack anything you don't own.
  · Nothing illegal, and nothing meant to hurt anyone.
  · What you do with it is on you."""
RULES_HASH = hashlib.sha256(RULES.encode("utf-8")).hexdigest()[:12]    # new words: everyone types their name again
AGREED_ENV = "AUTOGOD_AGREED"
W = 66                                                                  # the rule lines' width
CHROME = {                           # banner.py's COLOURS: the chrome face, its depth, the speed lines
    "a": (255, 255, 255), "b": (230, 243, 251), "c": (195, 222, 239), "d": (95, 129, 153),
    "e": (143, 182, 207), "f": (192, 220, 238), "g": (226, 241, 250), "h": (156, 192, 216),
    "w": (255, 255, 255), "1": (43, 65, 82), "2": (24, 36, 46),
    "s": (156, 196, 222), "t": (95, 134, 160), "u": (52, 80, 95),
}
DIM, BOLD, OFF = "\x1b[2m", "\x1b[1m", "\x1b[0m"
UP, DOWN, ENTER, QUIT = "up", "down", "enter", "quit"


def _record_path() -> Path:
    """config.HOME without importing config (it pulls in more than this screen wants)."""
    return Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod")) / "launch_agreement.json"


def _signed() -> dict | None:
    try:
        rec = json.loads(_record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("name") and rec.get("rules") == RULES_HASH else None


def _sign(name: str) -> dict:
    rec = {"name": name, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rules": RULES_HASH}
    p = _record_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, indent=2), encoding="utf-8", newline="")
    except OSError:
        pass                              # can't keep it: they type the name again next time, nothing worse
    return rec


def _when(rec: dict) -> str:
    """'Nov 15, 2026 · 5:30 PM' from the record's time."""
    try:
        t = time.strptime(rec["at"][:19], "%Y-%m-%dT%H:%M:%S")
    except (KeyError, ValueError):
        return ""
    return f"{time.strftime('%b', t)} {t.tm_mday}, {t.tm_year} · {(t.tm_hour % 12) or 12}:{t.tm_min:02d} " \
           f"{'AM' if t.tm_hour < 12 else 'PM'}"


def _vt_on() -> None:
    """Windows consoles draw the escape codes only with virtual terminal processing on."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, mode.value | 0x0004)
    except Exception:
        pass


def _key() -> str:
    """One key as UP, DOWN, ENTER, QUIT or '' (anything else)."""
    if os.name == "nt":
        import msvcrt
        c = msvcrt.getwch()
        if c in ("\x00", "\xe0"):        # arrows come as a prefix and a letter
            return {"H": UP, "P": DOWN}.get(msvcrt.getwch(), "")
        return {"\r": ENTER, "\n": ENTER, "\x03": QUIT, "\x1b": QUIT}.get(c, "")
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        c = os.read(fd, 3).decode("utf-8", "replace")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return {"\x1b[A": UP, "\x1b[B": DOWN, "\r": ENTER, "\n": ENTER, "\x03": QUIT, "\x1b": QUIT}.get(c, "")


def _choices(on_yes: bool, col: int) -> str:
    """The two rows from the cursor's line down, each starting at column `col`."""
    def row(label: str, on: bool) -> str:
        lit = f"{BOLD}\x1b[7m ▶ {label:<4} {OFF}" if on else f"{DIM}   {label:<4} {OFF}"
        return f"\x1b[{col}G  {lit}\x1b[K\n"
    return row("NO", not on_yes) + row("YES", on_yes)


def _choose(col: int) -> bool:
    """NO / YES, NO picked, from the cursor's line. Returns True only for enter on YES."""
    out = sys.stdout
    hint = f"\n\x1b[{col}G{DIM}↓ moves · enter picks · ctrl+c quits{OFF}"
    out.write("\x1b[?25l" + _choices(False, col) + hint)   # cursor hidden; it rests at the end of the hint
    out.flush()
    yes = False
    try:
        while True:
            k = _key()
            if k == QUIT:
                return False
            if k == ENTER:
                return yes
            if k in (UP, DOWN):
                yes = k == DOWN
                out.write("\r\x1b[3A" + _choices(yes, col) + hint)   # up to the NO row (a scroll can't move it)
                out.flush()
    finally:
        out.write("\x1b[?25h\n")
        out.flush()


def preload(target) -> threading.Thread:
    """Import the app (and whatever `target` warms) while the agreement shows."""
    def run() -> None:
        try:
            target()
        except Exception:
            pass                          # the real import after the agreement raises it where it can be seen
    t = threading.Thread(target=run, name="autogod-preload", daemon=True)
    t.start()
    return t


def _size() -> os.terminal_size:
    """The window, asked of the console itself (not the COLUMNS/LINES variables), and noted in
    ~/.autogod/agreement-size.txt so a cut-off screen can be traced to what was seen."""
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
    except (OSError, ValueError):
        size = shutil.get_terminal_size((0, 0))
    try:
        _record_path().with_name("agreement-size.txt").write_text(f"{size.columns} x {size.lines}\n", encoding="utf-8")
    except OSError:
        pass
    return size


def _wordmark(columns: int) -> tuple[list[str], int]:
    """The widest wordmark set that fits, as text lines of half blocks in 24-bit colour, and its width."""
    art = next((s for s in SETS if s["cols"] <= columns - 2), None)
    if art is None:
        return [], 0
    cols = art["cols"]
    pix = [str(r).ljust(cols) for r in art["pixels"]] + [""] * (art["rows"] * 2)

    def rgb(c: tuple, layer: int) -> str:
        return f"\x1b[{layer};2;{c[0]};{c[1]};{c[2]}m"
    lines = []
    for r in range(art["rows"]):
        top, bot, line = pix[r * 2].ljust(cols), pix[r * 2 + 1].ljust(cols), []
        for x in range(cols):
            t, b = CHROME.get(top[x]), CHROME.get(bot[x])
            if t and b:
                line.append(rgb(t, 38) + rgb(b, 48) + "▀")
            elif t or b:
                line.append("\x1b[49m" + rgb(t or b, 38) + ("▀" if t else "▄"))
            else:
                line.append("\x1b[0m ")
        lines.append("".join(line) + OFF)
    return lines, cols


def gate(version: str) -> bool:
    """Show the agreement. True when they agreed, False to quit. Skipped (True) without a terminal or after /update.
    Drawn by cursor position on a cleared screen that it fits: the whole column is centred both ways."""
    if os.environ.get(AGREED_ENV) or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return True
    _vt_on()
    out = sys.stdout
    rec = _signed()
    size = _size()
    ver = f" v{version} "
    words = [f"{DIM}{'─' * (W - len(ver) - 2)}{ver}──{OFF}", "", *RULES.splitlines(), ""]
    name_at = len(words)                  # the name prompt, or who agreed
    words += ["" if rec is None else f"{DIM}Agreed by {rec['name']} · {_when(rec)}{OFF}", "", f"{BOLD}Do you agree?{OFF}"]
    choice_at = len(words)                # then NO, YES, a blank and the hint
    mark, mark_w = _wordmark(size.columns)
    if size.lines < len(mark) + 1 + len(words) + 4 + 2:
        mark, mark_w = [], 0              # too short for the wordmark: the words alone
    lead = len(mark) + 1 if mark else 0   # the wordmark and a blank row above the words
    height = lead + len(words) + 4
    top = max(1, (size.lines - height) // 2 + 1)
    col = max(3, (size.columns - W) // 2 + 1)

    def at(i: int) -> str:                # the cursor to row i of the words
        return f"\x1b[{top + lead + i};{col}H"
    out.write("\x1b[2J\x1b[H")
    mark_col = max(1, (size.columns - mark_w) // 2 + 1)
    out.write("".join(f"\x1b[{top + n};{mark_col}H{line}" for n, line in enumerate(mark)))
    out.write("".join(at(n) + line for n, line in enumerate(words)))
    out.flush()
    timeline.mark("launch", "agreement shown")
    try:
        if rec is None:
            name = ""
            while not name:
                out.write(at(name_at) + f"{BOLD}Type your full name to agree ›{OFF}  \x1b[K")
                out.flush()
                name = " ".join(input().split())
            rec = _sign(name)
        out.write(at(choice_at))
        ok = _choose(col)
    except (KeyboardInterrupt, EOFError):
        ok = False
    if not ok:
        out.write(f"\n\x1b[{col}GNot agreed. AUTOGOD stays closed.\n")
        out.flush()
        return False
    os.environ[AGREED_ENV] = "1"          # a restart from /update inherits it
    timeline.mark("launch", "agreed")
    out.write("\x1b[2J\x1b[H")
    out.flush()
    return True
