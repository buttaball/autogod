"""All motion in one place: one shared timer drives every effect, so animation never stacks up timers
and never blocks typing or streaming (each tick is a few small redraws).

    motion.add("name", fn)      fn(frame) runs every tick until it returns False or motion.drop("name")
    motion.fade_in(widget)      new widget fades in over ~150 ms (Textual's own animator)
    motion.glow(widget, a, b)   border colour steps from a to b over a few ticks, then CSS takes over again
"""
from __future__ import annotations

from collections.abc import Callable


FPS = 20            # hard cap for every effect
SPIN = "◐◓◑◒"
PULSE = "●◉○◉"
WAVE = "⣀⣤⣶⣿⣶⣤"     # the brain wave on the live line (Jack's pick, 2026-11-12: not Claude Code's star and shimmer)
DOTS = 3            # the live marker: one of three dots lit, stepping along, beside whatever row is live right now


def wave(frame: int, n: int = 6) -> str:
    """The brain wave n cells wide at this frame, scrolling left a step every 3 frames."""
    k = frame // 3
    return "".join(WAVE[(k + i) % len(WAVE)] for i in range(n))


def dots(frame: int, lit: str, dim: str):
    """`●••` -> `•●•` -> `••●`, a step every 5 frames: the row that is live now. Shape, not only colour, says which."""
    from rich.text import Text
    on = (frame // 5) % DOTS
    t = Text()
    for i in range(DOTS):
        t.append("●" if i == on else "•", style=f"bold {lit}" if i == on else dim)
    return t


def blend(a: str, b: str, t: float) -> str:
    """Hex colour a..b at t (0..1)."""
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


class Motion:
    def __init__(self, app):
        self.app = app
        self.frame = 0
        self.jobs: dict[str, Callable[[int], bool | None]] = {}
        self.decor: set[str] = set()     # decorative jobs: skipped when effects are off, thinned when lite
        self._timer = None
        self.setting = "lite"            # config effects: full | lite | off
        self.lite_until = 0.0            # auto-lite: a slow frame or fast streaming thins the decoration
        self.hold_until = 0.0            # typing: the smoke and the banner sweep stand still (banner._tick)

    @property
    def tier(self) -> str:
        import time
        if self.setting == "off" or getattr(self, "gaming", False):   # a game in front: nobody sees it, so none of it
            return "off"
        if self.setting == "lite" or time.monotonic() < self.lite_until:
            return "lite"
        return "full"

    def busy(self, secs: float = 0.4) -> None:
        """Text is streaming: typing and streaming always win, so decoration goes lite for a moment."""
        import time
        self.lite_until = max(self.lite_until, time.monotonic() + secs)

    def hold(self, secs: float = 0.5) -> None:
        """A key was typed: the backdrop holds still until secs after the last one, so the only repaint while he
        types is the input line (a smoke frame repaints most of the screen and keys waited behind it)."""
        import time
        self.hold_until = time.monotonic() + secs

    def release(self) -> None:
        """Drop a typing hold: something behind the input has to move now (the brain switch flash)."""
        self.hold_until = 0.0

    @property
    def held(self) -> bool:
        import time
        return time.monotonic() < self.hold_until

    def start(self) -> None:
        if self._timer is None:
            self._timer = self.app.set_interval(1 / FPS, self._tick)

    def add(self, name: str, fn: Callable[[int], bool | None], decor: bool = False) -> None:
        self.jobs[name] = fn
        if decor:
            self.decor.add(name)

    def drop(self, name: str) -> None:
        self.jobs.pop(name, None)
        self.decor.discard(name)

    def _tick(self) -> None:
        import time
        t0 = time.perf_counter()
        self.frame += 1
        tier = self.tier
        for name, fn in list(self.jobs.items()):
            if name in self.decor and (tier == "off" or (tier == "lite" and self.frame % 4)):
                continue
            try:
                if fn(self.frame) is False:
                    self.drop(name)
            except Exception:  # an effect must never take the app down
                self.drop(name)
        if time.perf_counter() - t0 > 0.025:   # a long frame: back off for a couple of seconds
            self.lite_until = time.monotonic() + 2.0

    # -- effects -------------------------------------------------------------------------------
    def fade_in(self, w, secs: float = 0.15) -> None:
        try:
            w.styles.opacity = 0.0
            w.styles.animate("opacity", 1.0, duration=secs)
        except Exception:
            w.styles.opacity = 1.0

    def glow(self, w, a: str, b: str, kind: str = "heavy", steps: int = 4) -> None:
        key = f"glow-{id(w)}"
        state = {"i": 0}

        def step(_):
            state["i"] += 1
            if state["i"] > steps:
                w.styles.border = None   # hand back to the stylesheet (:focus-within etc.)
                return False
            w.styles.border = (kind, blend(a, b, state["i"] / steps))
            return True

        self.add(key, step)
