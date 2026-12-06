"""The terminal tab title: Windows Terminal keeps saying PowerShell unless the app names itself.

One job on the shared motion tick reads the app's state (busy flag, approval screen, session title) and
writes the title only when the text changed, so nothing floods the terminal. Busy also turns on Windows
Terminal's own tab progress ring (OSC 9;4); it is cleared when the turn ends and on quit.

    TabTitle(app).start()    hook it on the motion tick
    TabTitle(app).stop()     clear the ring, give the title back (empty = default title)
"""
from __future__ import annotations

import atexit
import re
import sys

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
STEP = 2            # motion frames per spinner step (20 fps, so ~100 ms)
MAXLEN = 30
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _clean(s: str) -> str:
    return _CTRL.sub(" ", s or "").strip()


class TabTitle:
    def __init__(self, app):
        self.app = app
        self.text: str | None = None
        self.ring = "0"       # 0 off, 3 indeterminate, 4 paused

    def start(self) -> None:
        self.app.motion.add("tab-title", self.tick)
        atexit.register(self.stop)     # a crash path that skips on_unmount still hands the tab back

    def stop(self) -> None:
        self.app.motion.drop("tab-title")
        self._ring("0")
        self._title("")

    def tick(self, frame: int) -> None:
        app = self.app
        approving = bool(app.screen_stack) and type(app.screen).__name__ == "ApproveScreen"
        if approving:
            text, ring = "AUTOGOD · needs you", "4"
        elif app.busy:
            text, ring = f"{SPIN[(frame // STEP) % len(SPIN)]} AUTOGOD · thinking", "3"
        else:
            t = _clean(getattr(getattr(app.agent, "session", None), "title", ""))
            if len(t) > MAXLEN:
                t = t[:MAXLEN - 3].rstrip() + "..."
            text, ring = f"AUTOGOD · {t}" if t else "AUTOGOD", "0"
        self._ring(ring)
        self._title(text)

    def _title(self, text: str) -> None:
        if text != self.text:
            self.text = text
            self._write(f"\x1b]0;{text}\x07")

    def _ring(self, state: str) -> None:
        if state != self.ring:
            self.ring = state
            self._write(f"\x1b]9;4;{state};0\x07")

    def _write(self, data: str) -> None:
        try:
            drv = getattr(self.app, "_driver", None)
            if drv is not None:
                drv.write(data)
                return
        except Exception:
            pass
        stdout = sys.__stdout__
        if stdout is None:
            return
        try:
            stdout.write(data)
            stdout.flush()
        except Exception:
            pass
