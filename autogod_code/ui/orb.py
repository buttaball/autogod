"""The voice stage: /voice's whole screen under the banner is this one widget:
the orb up top, the word that says its state, and live captions under it (captions.py). It draws everything itself
in one fixed box, so nothing is ever mounted, unmounted or resized while you talk, and nothing can move. The smoke
runs through all of it; the orb fades in and out with the screen, and words fade in as they come. The orb is a plain lit sphere in the banner's blues
with a soft glow that breathes with the state
(no ring; a plain sphere with no glow was worse), drawn in the smoke's own characters (smoke.RAMP) so it is the
same ASCII as the banner's smoke. It rides the real mic level while you talk and the real audio being played
while it speaks (speak.Speaker.level_now), with the Pi case lights' envelope: fast attack, ~250 ms release.
The word under it (listening / thinking / speaking / just talk) says the state, so nothing rides on colour.

It runs on the thread that has to hear them, so a frame is cheap: the orb's cells are worked out all at once with numpy
on a grid measured once per size, each row's Strip is kept and reused while the row looks the same, only rows that
changed are redrawn, and while the smoke moves the orb draws on the smoke's own frames (one repaint, not two)."""
from __future__ import annotations

import math
import time

import numpy as np
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget

from .. import wallpaper
from ..smoke import RAMP
from ..theme import recolour as T
from ..wallpaper import smoke_row, smoke_style
from .captions import AI, Captions
from .widgets import BG, INK, MUTED

FPS = 12.5                # the Pi's rate; 20 held other threads (the mic) up to 30 ms
RELEASE = 0.72            # per frame at 12.5 Hz, the Pi case lights' ~250 ms tail
GAMMA = 0.75
MIC_WINDOW = (0.35, 0.85)     # meter.level of the mic: a quiet room sits under 0.35, so silence stays still
SPEAK_WINDOW = (0.45, 0.95)   # meter.level of the voice being played
MAX_ROWS = 7.5            # the orb's reach in rows, ticks included: it filled the screen at full height (too big)
ORB_ROWS = 17             # rows the orb's part of the stage takes (its reach both ways and a row of air)
CAP_MIN = 4               # captions always get at least this many rows; a short window shrinks the orb instead
CAP_WIDTH = 84            # the caption box at most this wide, centred
SHOW = 0.6                # seconds the stage takes to fade in or out
# The orb in the banner's blues, not white: the body tops out at a soft steel blue, thinner characters, the ring a shade
# brighter.
ORB_BLUE = T("#7fa3bd")     # the body's brightest cell: the banner's mid blue
HEART_BLUE = T("#a9c8dc")   # the heart: the banner's light blue, still under white
DENSITY = 0.72            # how far up RAMP the body reaches: thinner characters, less of a solid ball
ROW_CACHE = 1500          # finished rows kept (the smoke loops, so the rows without the orb come round again)
SMOKE_PACE = 0.1          # smoke frames this close together carry the orb's drawing too (effects full: ~0.083 s)
_STYLED, _SMOKE = 1 << 32, 2 << 32      # a cell's look: _STYLED | BOLD | ITALIC | rgb, _SMOKE | gray, or 0 = plain
_BOLD, _ITALIC = 1 << 24, 2 << 24
_SPACE = 32
_RAMP = np.array([ord(c) for c in RAMP], np.uint32)
WORDS = {"idle": "just talk", "listening": "listening", "thinking": "thinking", "speaking": "speaking"}

# -- the Pi orb's maths (orbfield.py), one copy here ----------------------------------------------------------------
TICK_R = 1.31             # the old ticks' reach: still sets the orb's size
DARK_R = 1.67


def _params(t, state, level, R):
    if state == "idle":
        return R * (0.90 + 0.03 * math.sin(t * 0.9)), 0.74 + 0.10 * math.sin(t * 0.9)
    if state == "listening":
        return R * (0.90 + 0.12 * level), 0.54 + 0.46 * level
    if state == "thinking":
        return R * 0.92, 0.62 + 0.09 * math.sin(t * 2.1)
    return R * (0.88 + 0.16 * level), 0.48 + 0.62 * level


def _field(dist, ang, lit_x, lit_y, R, t, state, level, energy, corona, th):
    """Brightness of every cell at once: dist and ang are each cell's distance and angle from the centre, lit_x and
    lit_y its offsets (lit_x already halved: a cell is ~twice as tall as wide)."""
    d = dist / R
    v = corona * 0.55 * np.exp(-((d - 1.0) / 0.30) ** 2)     # a soft glow fading out, no ring
    if state == "thinking":
        v *= 0.60 + 0.8 * np.exp(2.2 * (np.cos(ang - th) - 1))
    v[d > DARK_R] = 0.0
    inside = d < 1.0
    d = d[inside]
    b = np.sqrt(1.0 - d * d)
    b *= 0.35 + 0.65 * np.maximum(0.0, 1.0 - np.hypot(lit_x[inside] / R + 0.35, lit_y[inside] / R + 0.45) / 1.6)  # upper-left light
    b *= energy
    b += 0.38 * energy * (1 - d) ** 2                     # a brighter heart
    if state == "listening":
        b *= 1.0 + 0.30 * level * np.sin(7 * d + t * 5.5)
    elif state == "thinking":
        rim = np.exp(-((d - 0.82) / 0.16) ** 2)
        b = b * 0.80 + 0.62 * rim * np.exp(2.6 * (np.cos(ang[inside] - th) - 1))
    elif state == "speaking":
        b += 0.22 * level * (1 - d) * np.maximum(0.0, np.sin(10 * d - t * 8))
    v[inside] = b
    return v


def _shade(a: str, b: str, f) -> np.ndarray:
    """_mix for an array of f, as 0xrrggbb."""
    f = np.clip(f, 0.0, 1.0)
    out = np.zeros(f.shape, np.int64)
    for x, y in zip(_rgb(a), _rgb(b)):
        out = out << 8 | np.rint(x + (y - x) * f).astype(np.int64)
    return out


def _corona(t, state, level):
    return {"idle": 0.52 + 0.09 * math.sin(t * 0.9), "listening": 0.44 + 0.56 * level,
            "thinking": 0.56 + 0.12 * math.sin(t * 2.1), "speaking": 0.46 + 0.70 * level}[state]


def _window(v: float, lo_hi: tuple[float, float]) -> float:
    lo, hi = lo_hi
    return max(0.0, min(1.0, (v - lo) / (hi - lo))) ** GAMMA


def _rgb(c: str) -> tuple:
    return Color.parse(c).get_truecolor()


def _mix(a: str, b: str, f: float) -> str:
    """Colour f of the way from a to b (a fade)."""
    f = max(0.0, min(1.0, f))
    (r1, g1, b1), (r2, g2, b2) = _rgb(a), _rgb(b)
    return f"#{round(r1 + (r2 - r1) * f):02x}{round(g1 + (g2 - g1) * f):02x}{round(b1 + (b2 - b1) * f):02x}"


def _ease(f: float) -> float:
    f = max(0.0, min(1.0, f))
    return f * f * (3 - 2 * f)


class VoiceOrb(Widget):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.level = 0.0
        self.state = "idle"
        self.captions = Captions()
        self.shown_at = time.monotonic()
        self.leaving_at: float | None = None
        self._strips: list = []                   # the frame on screen, a Strip per row
        self._drawn = None                         # the (w, h) it was drawn for
        self._grid: tuple = ()                    # ((w, h), dist, angle, x, y): measured once per size
        self._rows: dict = {}                     # row's cells -> its Strip
        self._looks: dict = {}                    # cell's look -> Style
        self._stamp = None                        # what those two were made with
        self._smoke_at, self._smoke_gap = 0.0, 1.0

    def on_mount(self) -> None:
        self.set_interval(1 / FPS, self._tick)

    def show(self) -> None:
        """The stage fades in (eyewatch._screen)."""
        self.shown_at, self.leaving_at = time.monotonic(), None
        self.captions = Captions()

    def leave(self) -> None:
        """The stage fades out; eyewatch takes the screen down after SHOW seconds."""
        self.leaving_at = time.monotonic()

    def presence(self, now: float) -> float:
        """0..1: how far the stage has faded in (or what's left of it fading out)."""
        if self.leaving_at is not None:
            return _ease(1.0 - (now - self.leaving_at) / SHOW)
        return _ease((now - self.shown_at) / SHOW)

    def _tick(self) -> None:
        if not self.display:
            return
        app = self.app
        eye = getattr(app, "eye", None)
        sp = getattr(app, "speaker", None)
        if eye is not None and eye.duplex is not None and eye.duplex.hears:     # they are talking, over it or not
            state, want = "listening", _window(eye.take_level(), MIC_WINDOW)
        elif sp is not None and sp.speaking:
            state, want = "speaking", _window(getattr(sp, "level_now", lambda: 0.0)(), SPEAK_WINDOW)
        elif getattr(app, "busy", False):
            state, want = "thinking", 0.0
        elif eye is not None and (eye.talk is not None or eye.duplex is not None):
            state, want = "listening", _window(eye.take_level(), MIC_WINDOW)
        else:
            state, want = "idle", 0.0
        self.state = state
        self.level = want if want > self.level else max(want, self.level * RELEASE)   # fast attack, slow release
        if self._smoke_gap > SMOKE_PACE or time.monotonic() - self._smoke_at > 2 * SMOKE_PACE:
            self._draw()                          # no quick smoke frames to ride on: draw on its own clock

    def smoke_moved(self) -> None:
        """wallpaper._refresh_all: the smoke has a new frame."""
        now = time.monotonic()
        self._smoke_gap, self._smoke_at = now - self._smoke_at, now
        if self.display and self._smoke_gap <= SMOKE_PACE:
            self._draw()

    def _draw(self) -> None:
        """Make the frame and redraw the rows that look different."""
        old, size = self._strips, self._drawn
        self._paint()
        if self._drawn != size:
            self.refresh()
            return
        w = self.size.width
        changed = [Region(0, j, w, 1) for j, (a, b) in enumerate(zip(old, self._strips)) if a is not b]
        if changed:
            self.refresh(*changed)

    def render_line(self, y: int) -> Strip:
        if self._drawn != (self.size.width, self.size.height):
            self._paint()
        wallpaper._painted.add(self)
        return self._strips[y] if y < len(self._strips) else Strip.blank(self.size.width, self.rich_style)

    def _smoke(self, chars: np.ndarray, looks: np.ndarray) -> None:
        """The side smoke as it would be drawn here (wallpaper.smoke_row), so the smoke runs on past the orb
        instead of stopping at a black block."""
        h, w = chars.shape
        for j in range(h):
            row = smoke_row(self, j)
            if row is None:
                continue
            text, grays, ax0 = row[:3]
            lo, hi = max(0, -ax0), min(w, len(text) - ax0)
            if lo >= hi:
                continue
            codes = np.frombuffer(text[ax0 + lo:ax0 + hi].encode("utf-32-le"), np.uint32)
            there = codes != _SPACE
            chars[j, lo:hi][there] = codes[there]
            looks[j, lo:hi][there] = _SMOKE | np.frombuffer(grays, np.uint8, hi - lo, ax0 + lo)[there].astype(np.int64)

    def layout(self, w: int, h: int) -> tuple:
        """(orb rows, word row, first caption row, caption rows, caption x, caption width) for a w x h stage."""
        oh = max(5, min(ORB_ROWS, h - CAP_MIN - 3))
        word = oh
        cap_y = oh + 2
        rows = max(1, h - cap_y - 1)
        cw = max(10, min(CAP_WIDTH, w - 8))
        return oh, word, cap_y, rows, (w - cw) // 2, cw

    def _paint(self) -> None:
        w, h = self.size.width, self.size.height
        self._drawn = (w, h)
        if w < 6 or h < 4:
            self._strips = []
            return
        chars = np.full((h, w), _SPACE, np.uint32)
        looks = np.zeros((h, w), np.int64)
        self._smoke(chars, looks)
        t = time.monotonic()
        seen = self.presence(t)
        oh, word_y, cap_y, cap_rows, cap_x, cap_w = self.layout(w, h)
        self.captions.width, self.captions.rows = cap_w, cap_rows
        self._orb(chars, looks, t, seen, oh)
        word = WORDS[self.state]
        if word_y < h:
            self._write(chars[word_y], looks[word_y], max(0, (w - len(word)) // 2), word,
                        _STYLED | _BOLD | _ITALIC, _mix(BG, INK, seen))
        lines = self.captions.frame()
        for j in range(cap_y, min(h, cap_y + cap_rows)):
            box = slice(max(0, cap_x - 2), min(w, cap_x + cap_w + 2))
            chars[j, box], looks[j, box] = _SPACE, 0          # the caption box: clear of smoke so the words read
            k = j - cap_y
            if k < len(lines) and lines[k]:
                self._caption(chars[j], looks[j], lines[k], cap_x, cap_w, seen)
        self._strips = self._lines(chars, looks)

    def _orb(self, chars: np.ndarray, looks: np.ndarray, t: float, seen: float, oh: int) -> None:
        h, w = chars.shape
        cx, cy = (w - 1) / 2, (oh - 1) / 2
        R0 = min(cx / 2.0, cy, MAX_ROWS) / (TICK_R + 0.06) * (0.55 + 0.45 * seen)   # a cell is ~twice as tall as wide
        R, energy = _params(t, self.state, self.level, R0)
        energy *= seen
        corona = _corona(t, self.state, self.level) * seen
        reach = DARK_R * R                               # past this every cell is dark: skip its maths
        x0, x1 = max(0, int(cx - 2 * reach) - 1), min(w, int(cx + 2 * reach) + 2)
        near = [j for j in range(min(h, oh)) if abs(j - cy) <= reach]
        if not near:
            return
        if not self._grid or self._grid[0] != (w, h):
            x = np.broadcast_to((np.arange(w) - cx) / 2.0, (h, w))
            y = np.broadcast_to((np.arange(h) - cy)[:, None], (h, w))
            self._grid = ((w, h), np.hypot(x, y), np.arctan2(y, x), x, y)
        box = (slice(near[0], near[-1] + 1), slice(x0, x1))
        dist, ang, x, y = (a[box] for a in self._grid[1:])
        v = _field(dist, ang, x, y, R, t, self.state, self.level, energy, corona, t * 2.2)
        ch, look = chars[box], looks[box]                 # views: writing them writes the frame
        lit = v > 0.04
        clear = ~lit & (ch != _SPACE) & (dist < R * (1.0 + 0.6 * corona))   # a soft clearing in the smoke around the glow
        ch[clear], look[clear] = _SPACE, 0
        v = v[lit]
        ch[lit] = _RAMP[np.minimum(len(RAMP) - 1, (v * len(RAMP) * DENSITY).astype(np.int64))]
        look[lit] = _STYLED | np.where(v < 0.8, _shade(BG, ORB_BLUE, 0.25 + 0.75 * np.minimum(1.0, v)),
                                       _shade(ORB_BLUE, HEART_BLUE, (v - 0.8) / 0.4))   # the heart: lighter blue

    def _write(self, chars, looks, i: int, text: str, look: int, colour: str) -> None:
        text = text[:max(0, len(chars) - i)]
        if text:
            chars[i:i + len(text)] = np.frombuffer(text.encode("utf-32-le", "replace"), np.uint32)
            looks[i:i + len(text)] = look | int(colour[1:], 16)

    def _caption(self, chars, looks, line: list, x: int, width: int, seen: float) -> None:
        """One caption line, centred: their words in italic grey, the answer in white, each word at its own fade."""
        text_len = sum(len(w) for w, _, _ in line) + len(line) - 1
        i = x + max(0, (width - text_len) // 2)
        for n, (word, bright, kind) in enumerate(line):
            if n:
                i += 1
            colour = _mix(BG, INK if kind == AI else MUTED, bright * seen)
            self._write(chars, looks, i, word, _STYLED | (_BOLD if kind == AI else _ITALIC), colour)
            i += len(word)

    def _lines(self, chars: np.ndarray, looks: np.ndarray) -> list:
        """A Strip per row, the same object as before for a row that looks the same."""
        base = self.rich_style
        stamp = (base, wallpaper.pulse_step(), smoke_style(100, 0, 0))     # a theme or a switch flash recolours it all
        if stamp != self._stamp:
            self._stamp = stamp
            self._rows.clear()
            self._looks.clear()
        out = []
        for row, look in zip(chars, looks):
            key = row.tobytes() + look.tobytes()
            strip = self._rows.get(key)
            if strip is None:
                if len(self._rows) >= ROW_CACHE:
                    self._rows.clear()
                strip = self._rows[key] = self._strip(base, row, look)
            out.append(strip)
        return out

    def _strip(self, base: Style, row: np.ndarray, look: np.ndarray) -> Strip:
        """One row as runs of one look each."""
        text = row.tobytes().decode("utf-32-le")
        starts = [0, *(np.flatnonzero(look[1:] != look[:-1]) + 1).tolist()]
        styles, segs = self._looks, []
        for a, b, k in zip(starts, [*starts[1:], len(text)], look[starts].tolist()):
            style = styles.get(k)
            if style is None:
                if not k:
                    style = base
                elif k & _SMOKE:
                    style = base + smoke_style(k & 0xFF, 0, 0)
                else:
                    style = base + Style(color=f"#{k & 0xFFFFFF:06x}", bold=bool(k & _BOLD) or None,
                                         italic=bool(k & _ITALIC) or None)
                if len(styles) > 4000:            # fades pass through many colours
                    styles.clear()
                styles[k] = style
            segs.append(Segment(text[a:b], style))
        strip = Strip(segs)
        return strip if strip.cell_length == len(text) else strip.adjust_cell_length(len(text), base)   # wide characters
