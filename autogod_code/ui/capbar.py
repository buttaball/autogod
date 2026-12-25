"""Starts and feeds the caption bar over the desktop (captionbar.py) while /voice is on. Linux with a screen only;
anything missing or broken means no bar, never a problem for the voice."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

PYTHON = "/usr/bin/python3"          # the system's: it has Xlib, cairo and Pango, AUTOGOD's own venv doesn't
SCRIPT = Path(__file__).resolve().parents[1] / "captionbar.py"


def possible() -> bool:
    return (sys.platform.startswith("linux") and bool(os.environ.get("DISPLAY")) and not os.environ.get("SSH_CONNECTION")
            and os.path.exists(PYTHON))


def logical_width() -> str:
    """The main screen's width in GNOME's own pixels: X11 windows get a bigger grid on a scaled screen."""
    try:
        out = subprocess.run([PYTHON, "-c", (
            "from gi.repository import Gio;b=Gio.bus_get_sync(Gio.BusType.SESSION,None);"
            "g=b.call_sync('org.gnome.Mutter.DisplayConfig','/org/gnome/Mutter/DisplayConfig','org.gnome.Mutter.DisplayConfig',"
            "'GetCurrentState',None,None,0,2000,None).unpack();L=g[2];"
            "w={m[0][0]:next(x[1] for x in m[1] if x[6].get('is-current')) for m in g[1] if any(x[6].get('is-current') for x in m[1])};"
            "print(max(l[0]+w[l[5][0][0]]/l[2] for l in L))")], capture_output=True, text=True, timeout=3)
        return str(float(out.stdout.strip()))
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


class CapBar:
    def __init__(self):
        self.p: subprocess.Popen | None = None
        self.on = False
        self.lock = threading.Lock()

    def show(self) -> None:
        """Start it in the background: asking GNOME for the screen's size takes a moment the app shouldn't wait for."""
        self.on = True
        threading.Thread(target=self.start, daemon=True, name="caption-bar").start()

    def start(self) -> None:
        if not possible():
            return
        env = {**os.environ, "AUTOGOD_BAR_LOGICAL_W": logical_width()}
        with self.lock:                                        # /voice may be off again by now
            if self.on and self.p is None:
                self._open(env)

    def _open(self, env: dict) -> None:
        try:
            self.p = subprocess.Popen([PYTHON, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, env=env, start_new_session=True)
            os.set_blocking(self.p.stdin.fileno(), False)      # a stuck bar must never hold up the app
        except (OSError, AttributeError):
            self.p = None

    def _send(self, m: dict) -> None:
        p = self.p
        if p is None:
            return
        try:
            os.write(p.stdin.fileno(), (json.dumps(m) + "\n").encode())
        except BlockingIOError:
            pass
        except (OSError, ValueError):                           # it ended: voice goes on without it
            self.close()

    def you(self, text: str) -> None:
        self._send({"you": text})

    def said(self, sentence: str, k: int) -> None:
        self._send({"said": sentence, "k": k})

    def doing(self, text: str) -> None:
        """What the hands are at: a word for how it goes, then what."""
        self._send({"doing": text})

    def marks(self, boxes: list, secs: float = 0.7, ring: bool = True) -> None:
        """[x, y, width, height, label] each, in GNOME's own pixels. None of them takes the marks away."""
        self._send({"marks": boxes, "secs": secs, "ring": ring})

    def close(self) -> None:
        with self.lock:
            self.on = False
            p, self.p = self.p, None
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(0.5)
        except subprocess.TimeoutExpired:
            p.kill()
