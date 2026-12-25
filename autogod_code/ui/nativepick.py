"""The real OS file explorer behind the chat bar's cross (not the app's own FilePicker).

Windows: the native Open dialog through tkinter (a hidden, topmost root so it comes up in front of the terminal).
Linux: zenity, else kdialog. pick_files() blocks, so the app runs it in a worker thread; it returns the chosen paths
([] when they cancelled) or None when no native dialog is available here (the app then falls back to its FilePicker).
Nothing here checks the paths: the app filters blocked and private ones the same way for every way of attaching.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TITLE = "Attach files"


def _tk(start: Path) -> list[str] | None:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
    except Exception:                      # no tkinter, or no display
        return None
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        got = filedialog.askopenfilenames(parent=root, title=TITLE, initialdir=str(start))
    finally:
        root.destroy()
    return [str(Path(p)) for p in (got or ())]


def _run(cmd: list[str]) -> list[str] | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError):
        return None
    return [ln for ln in r.stdout.split("\n") if ln.strip()] if r.returncode == 0 else []      # nonzero = cancelled


def pick_files(start: Path) -> list[str] | None:
    """Show the OS file explorer (multiple files, starting in `start`). [] = cancelled, None = no native dialog
    (AUTOGOD_NO_NATIVE_PICKER=1 says there is none: test rigs set it so a real window can never open)."""
    if os.environ.get("AUTOGOD_NO_NATIVE_PICKER"):
        return None
    if sys.platform.startswith("win"):
        return _tk(start)
    if sys.platform.startswith("linux"):
        if shutil.which("zenity"):
            return _run(["zenity", "--file-selection", "--multiple", "--separator=\n", f"--title={TITLE}",
                         f"--filename={start}/"])
        if shutil.which("kdialog"):
            return _run(["kdialog", "--getopenfilename", f"{start}/", "--multiple", "--separate-output",
                         "--title", TITLE])
    return None


REAL = pick_files      # what the app compares against: a test that swaps pick_files for a fake replaces this one
