"""Smoke around the middle column (smoke.py) + the sidebars' tribal tile (off).

Smoke: the middle column (SmokeVertical, the anchor) paints it around its children, the chat
(SmokeScroll) in the space its messages leave, and the banner behind the logo; all of them sample one
field the size of the middle column, so it is one piece of art.
Sparkles: smoke_field() lays the few stars that are twinkling right now onto that field, so every one of
those widgets shows the same stars with no code of its own (see "sparkles" below).
Pointer: the smoke bends away from the mouse pointer like a hand pushed through it (FX). It never reacts to the app
(no busy, send or typing effects): it only plays its idle animation.

Sidebar tile (design/make_wallpaper.py -> wallpaper_tile.py), off while SIDEBARS is False:

How it shows:
- containers (WallVertical, WallScroll, the Sidebar) render it, and Textual draws a container's
  render() wherever its children don't cover it: padding, margins, empty space under the cards
- Glass widgets (cards) swap wide blank runs in their own text for wallpaper dots
Rows are tied to the screen and columns to the nearest anchor (WALL_ANCHOR = True, normally the
sidebar), so every piece lines up into one continuous pattern.
"""

from __future__ import annotations

import math
import time
import weakref
from itertools import pairwise
from typing import TypedDict

import numpy as np
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.containers import Vertical, VerticalScroll
from textual.geometry import Region, Size
from textual.strip import Strip
from textual.widgets import Static

from . import smoke, tendrils
from .theme import CURRENT as THEME, recolour as T
from .wallpaper_tile import TH, TILE, TW

SIDEBARS = False     # the sidebars' own tribal tile; off so the smoke in the middle is the one piece
WALL_COLOUR = T("#2c4352")
WALL = Style(color=WALL_COLOUR)

STRIP_CACHE = 6000      # smoke rows kept per widget: ~45 rows x 36 frames, plus room for stars and a resize
_painted: weakref.WeakSet = weakref.WeakSet()   # widgets that draw tribal or smoke, refreshed with the frame


_SMOKE_TICK: int = 0


HOLD = {"until": 0.0}   # the smoke holds still until then: a page sliding in redraws the whole screen every frame, and
                        # with the smoke moving too no line could come from a cache (the slide got 3 frames, held 9+)


def hold(seconds: float) -> None:
    HOLD["until"] = time.monotonic() + seconds


def smoke_tick(app, tier: str, every: int = 2) -> None:
    """Advance the smoke frame and repaint smoke widgets on the banner timer. The stars blink and the pointer pushes
    the smoke on that same repaint; the motion tier "off" has none of it, "lite" half the push and no wake."""
    global _SMOKE_TICK
    if THEME.backdrop == "none" or time.monotonic() < HOLD["until"]:   # nothing to move, or held for a slide
        return
    on = tier != "off"
    if on != STARS["on"]:
        STARS["on"] = on
        if not on:
            _reset_fx()
        _refresh_all()
    if tier == "off":
        FX["k"] = 0.0
        if smoke.get_frame() != 0:
            smoke.set_frame(0)
            _refresh_all()
        return
    _step(app, _now(), 0.5 if tier == "lite" else 1.0)
    _SMOKE_TICK += 1
    # always the idle rate, a frame every `every` banner ticks (24 a second), but by the clock: a tick that came late
    # (the screen was still drawing the last frame, so Textual dropped one) catches up instead of the smoke stalling
    now = time.monotonic()
    last, FX["at"] = FX["at"], now
    FX["acc"] += 1.0 / every if last is None else min(2.0, (now - last) * 24 / every)
    moved = False
    while FX["acc"] >= 1.0:
        FX["acc"] -= 1.0
        smoke.advance_frame()
        moved = True
    if moved or fade_step() < FADE_STEPS or pulse_step():   # the fade in and the switch flash move between frames
        _refresh_all()


def refresh_inside(box, moved: float = 0) -> None:
    """The box scrolled: its children slid but the smoke stays put on the screen, and their drawn lines still
    carry the smoke from where they were. Redraw the smoke widgets in it (the smoke holds still while he
    scrolls, so nothing else would until the hold ran out). Only the ones on screen or sliding onto it: a long
    chat has hundreds above and below, and refreshing each cost 80 ms a scroll step at 400 rows. `moved` is how
    far the box scrolled (rows, signed): regions are still from before the scroll here, so the window is the
    box's own rows pushed that far, plus a row to spare. A row that scrolls into view later is redrawn by that
    scroll; the next smoke frame redraws everything anyway."""
    port = box.region
    far = int(abs(moved)) + 2
    top, bottom = port.y - far, port.y + port.height + far
    for w in list(_painted):
        if not w.is_mounted:
            continue
        if w is box:
            w.refresh()
            continue
        r = w.region
        if r.y + r.height <= top or r.y >= bottom:      # off screen before and after: cheap to tell, skip the walk
            continue
        if box in w.ancestors:
            w.refresh()


_cover: list = []   # a full-column cover, as a weakref: what it hides needs no smoke. Nothing calls cover() since
                    # the Control Center was cut (2026-11-30); kept for the next thing that covers the column.


def cover(page) -> None:
    """A page shows over the centre column (None: it closed). Smoke frames then skip what it hides: repainting the
    whole column under the Control Center cost ~150 ms a frame at 6 frames a second, so its clicks waited seconds."""
    _cover[:] = [weakref.ref(page)] if page is not None else []


def _smoke_refresh(w, hide: Region | None) -> None:
    """Refresh a smoke widget, all but the part the page hides (hide, in screen cells)."""
    r = w.region
    if hide is None or not r.overlaps(hide):
        w.refresh()
        return
    if hide.contains_region(r):
        return
    h = r.intersection(hide)
    c = w.content_region
    parts = [Region(r.x, r.y, r.width, h.y - r.y), Region(r.x, h.bottom, r.width, r.bottom - h.bottom),
             Region(r.x, h.y, h.x - r.x, h.height), Region(h.right, h.y, r.right - h.right, h.height)]
    w.refresh(*(p.translate((-c.x, -c.y)) for p in parts if p.area))


def _refresh_all() -> None:
    page = _cover[0]() if _cover else None
    host = hide = None
    if page is not None and page.is_mounted and page.display:
        host = page.parent                      # covers the column (the chat under it is wider than the page)
        hide = page.region.intersection(host.region) or None     # mid-slide only the host's rows of the page show
    for w in list(_painted):
        if not w.is_mounted:
            continue
        if host is None or page in w.ancestors:
            w.refresh()
        else:                                   # the host keeps its side bands; whatever it lies over, nothing
            _smoke_refresh(w, hide if w is host else host.region)
    on = tendrils.active()
    if on or _BEHIND["on"]:                         # the bar's smoke moves with the frame, and clears when it fades
        for w in list(_behind):
            if w.is_mounted:
                w.refresh()
    _BEHIND["on"] = on


def _line(chars: str, sx0: int, sy: int) -> Text:
    """One row of tribal dots as Text."""
    return Text(chars, style=WALL, no_wrap=True, overflow="crop")


# ---- sidebar tile ------------------------------------------------------------------------------
def anchor_x(widget) -> int:
    """Screen column the tile is centred on: the nearest WALL_ANCHOR ancestor (or the widget)."""
    node, anchor = widget, widget
    while node is not None:
        if getattr(node, "WALL_ANCHOR", False):
            anchor = node
            break
        node = node.parent
    a = anchor.region
    return a.x + (a.width - TW) // 2


def wall_char(sx: int, sy: int, ox: int) -> str:
    return TILE[sy % TH][(sx - ox) % TW] if SIDEBARS else " "


def paint(widget) -> Text:
    _painted.add(widget)
    r = widget.region
    ox = anchor_x(widget)
    w, h = widget.size.width, widget.size.height
    lines = [_line("".join(wall_char(r.x + x, r.y + y, ox) for x in range(w)), r.x, r.y + y) for y in range(h)]
    return Text("\n", no_wrap=True, overflow="crop").join(lines)


def _blank_fill(cells: list) -> list[bool]:
    """Which cells of a line may show a backdrop character: only blank runs of 3+, and never right next to text, so
    words stay clean. cells = (char, style) per cell; a reversed blank is a cursor, so it counts as text."""
    fill = [False] * len(cells)
    i = 0
    while i < len(cells):
        if cells[i][0] != " " or (cells[i][1] is not None and cells[i][1].reverse):
            i += 1
            continue
        j = i
        while j < len(cells) and cells[j][0] == " " and not (cells[j][1] is not None and cells[j][1].reverse):
            j += 1
        if j - i >= 3:
            lo = i if i == 0 else i + 1
            hi = j if j == len(cells) else j - 1
            for k in range(lo, hi):
                fill[k] = True
        i = j
    return fill


def _cells(strip: Strip) -> list:
    cells = []                                       # (char, style) per cell
    for seg in strip:
        if seg.control:
            continue
        cells += [(ch, seg.style) for ch in seg.text]
    return cells


class Glass:
    """Mixin for a text widget (Static, cards): wallpaper shows through the blanks of its text."""

    content_region: Region

    def render_line(self, y: int) -> Strip:
        _painted.add(self)
        # This mixin calls the Widget implementation in the concrete class's MRO.
        strip = super().render_line(y)  # type: ignore[misc]
        r = self.content_region
        ox = anchor_x(self)
        sy = r.y + y
        cells = _cells(strip)
        fill = _blank_fill(cells)
        out: list[Segment] = []
        for x, (ch, style) in enumerate(cells):
            w = wall_char(r.x + x, sy, ox) if fill[x] else " "
            if w != " ":
                out.append(Segment(w, (style or Style()) + WALL))
            else:
                out.append(Segment(ch, style))
        return Strip(out, strip.cell_length).simplify()


class WallVertical(Vertical):
    """A Vertical that shows the wallpaper around its children."""

    WALL_ANCHOR = True

    def render(self) -> Text:
        return paint(self)


class WallScroll(VerticalScroll):
    """A VerticalScroll that shows the wallpaper in its empty space (lines up with its anchor)."""

    def render(self) -> Text:
        return paint(self)


class GlassStatic(Glass, Static):
    """A Static with the wallpaper showing through the blanks of its text (sidebar cards)."""


BEHIND_DIM = 0.8     # the welcome smoke behind the chat bar, as a share of its normal brightness (the text stays on top)
_behind: weakref.WeakSet = weakref.WeakSet()   # the chat bar's widgets: repainted with the smoke only while it shows
_BEHIND = {"on": False}


class Smoked:
    """Mixin for the chat bar's widgets: while the new-chat tendrils show, they run down behind the bar to the window
    floor, faintly, in the blanks of its lines (the Glass rule: only blank runs of 3+, never right next to text).
    The bar's border, text and cursor are left as they are, and a running chat has none of it."""

    content_region: Region

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)  # type: ignore[misc]
        a = smoke_anchor(self) if THEME.backdrop != "none" and tendrils.active() else None
        if a is None or a.region.width < 4 or a.region.height < 4:
            return strip
        f = tendrils.behind(a.region.width, a.region.height, smoke.band_cols(a.region.width))
        r = self.content_region
        ay = r.y + y - a.region.y
        if f is None or not 0 <= ay < len(f[0]):
            return strip
        _behind.add(self)
        chars, grays, ax0 = f[0][ay], f[1][ay], r.x - a.region.x
        if not chars.strip():
            return strip
        if strip.cell_length < r.width:                  # a Static's line is only as long as its text
            strip = strip.extend_cell_length(r.width, self.rich_style)  # type: ignore[attr-defined]
        cells = _cells(strip)
        fill = _blank_fill(cells)
        out: list[Segment] = []
        for x, (ch, style) in enumerate(cells):
            ax = ax0 + x
            if fill[x] and 0 <= ax < len(chars) and chars[ax] != " ":
                out.append(Segment(chars[ax], (style or Style()) + smoke_style(round(grays[ax] * BEHIND_DIM), r.x + x, r.y + y)))
            else:
                out.append(Segment(ch, style))
        return Strip(out, strip.cell_length).simplify()


class SmokedStatic(Smoked, Static):
    """A Static with the welcome smoke showing through the blanks of its text (the chat bar's pieces)."""


# ---- smoke ---------------------------------------------------------------------------------------
_GRAY: dict[tuple[int, int], Style] = {}       # (gray, pulse step) -> style
# An incognito chat darkens the smoke to this share of its brightness, so the screen itself says this chat is not kept
# (Jack, 2026-11-18: "we also need a visual change for incognito, something like darker smoke"). The brain-switch
# pulse still flashes at full strength over it.
DARK_K = 0.45
_DARK = [1.0]


def dark() -> float:
    return _DARK[0]


def set_dark(on: bool) -> bool:
    """Darken the smoke (an incognito chat) or bring it back. True when it changed: the caller repaints."""
    k = DARK_K if on else 1.0
    if k == _DARK[0]:
        return False
    _DARK[0] = k
    _GRAY.clear()
    return True


# ---- the brain switch pulse ----------------------------------------------------------------------
# All of the smoke flashes blue when the brain changes (shift+tab, the picker, the app tool), so the switch is felt
# and not only read off the chat bar. The blue is the old GOD MODE glow's peak, back from v1.69.0 (Jack, 2026-11-16:
# "pulse bright blue ... the same God code color blue ... so it actually felt like something was changing").
PULSE = (170, 222, 250)
PULSE_FIRE = (255, 196, 110)   # the ember theme flashes its own amber instead: a blue flash there is a different app
PULSE_UP = 0.1                 # seconds up to the top
PULSE_DOWN = 0.8               # seconds back down
PULSE_PEAK = 0.75              # how far toward the blue the smoke goes at the top (1 = all the way there)
PULSE_STEPS = 8                # steps it is quantised to, so a step draws its own lines and the strip caches hit
_PULSE: dict = {"at": None}    # when the flash started (time.monotonic()); None: no flash


def pulse() -> None:
    """Flash the smoke, from now: the brain changed (app.switch_seat)."""
    _PULSE["at"] = time.monotonic()


def pulse_step() -> int:
    """How far into the flash the smoke is right now, 0 (none) to PULSE_STEPS (the top)."""
    at = _PULSE["at"]
    if at is None:
        return 0
    t = time.monotonic() - at
    if t >= PULSE_UP + PULSE_DOWN:
        _PULSE["at"] = None
        return 0
    k = t / PULSE_UP if t < PULSE_UP else 1.0 - (t - PULSE_UP) / PULSE_DOWN
    return max(1, round(k * PULSE_STEPS))         # the frame it fires on already shows


# The smoke comes up out of the dark when the window opens instead of landing at full strength the moment its
# canvases are ready (Jack: fade in instead of pop in). Same half second as the new-chat tendrils' fade, and
# quantised the same way, so a step draws its own lines and the strip caches still hit.
FADE_SECS = 0.5
FADE_STEPS = 10
_FADE: dict = {"at": None}     # when the fade started (time.monotonic()); None: no fade, the smoke is at full strength
_DIM: dict = {}                # id(base chars) -> (base chars, step, the field dimmed to that step)


def fade_in() -> None:
    """Bring the smoke up from nothing over FADE_SECS, from now (the app's on_mount; a shot keeps full strength)."""
    _FADE["at"] = time.monotonic()


def fade_step() -> int:
    """How strong the smoke is right now, 1..FADE_STEPS of FADE_STEPS; FADE_STEPS once the fade is over, and with
    no fade asked for or the motion tier "off" (nothing animates there, so there is nothing to fade it with)."""
    at = _FADE["at"]
    if at is None or not STARS["on"]:
        return FADE_STEPS
    t = (time.monotonic() - at) / FADE_SECS
    if t >= 1.0:
        _FADE["at"] = None
        return FADE_STEPS
    return max(1, round(t * t * (3 - 2 * t) * FADE_STEPS))   # eases in and settles, like the tendrils


def _dim(field, step: int):
    """The field with every gray scaled to `step` of FADE_STEPS, worked out once per step however many rows ask
    (every row of every smoke widget reads the field on each repaint). The field itself is never touched."""
    hit = _DIM.get(id(field[0]))
    if hit is not None and hit[0] is field[0] and hit[1] == step:
        return hit[2]
    # uint16 for the multiply: a gray times a step overflows a uint8, and numpy keeps the narrow type
    out = (field[0], [(np.frombuffer(g, np.uint8).astype(np.uint16) * step // FADE_STEPS).astype(np.uint8).tobytes()
                      for g in field[1]])
    if len(_DIM) > 4:
        _DIM.clear()
    _DIM[id(field[0])] = (field[0], step, out)
    return out


# The ember theme's fire: the same smoke as low embers, dark red in the wisps up to a burnt amber in the
# thickest smoke, so the screen stays black; only the stars and sparks (past 104) flare to the terminal's amber.
FIRE = ((0, (8, 2, 0)), (28, (30, 8, 0)), (55, (58, 18, 2)), (80, (92, 36, 6)), (104, (128, 58, 10)),
        (150, (254, 154, 36)), (255, (255, 196, 110)))


def _fire(g: int) -> tuple[int, int, int]:
    for (g0, c0), (g1, c1) in pairwise(FIRE):
        if g <= g1:
            t = (g - g0) / (g1 - g0)
            r, g, b = (round(a + (b - a) * t) for a, b in zip(c0, c1, strict=False))
            return r, g, b
    return FIRE[-1][1]


TINT = (0.94, 1.0, 1.10)   # the smoke's cool cast: red pulled down, blue lifted, the same share at every weight
                           # (Jack, 2026-11-16: "just the tiniest blue tint"; it was +3 on blue, which read as gray)


def smoke_style(g: int, sx: int, sy: int) -> Style:
    """A smoke cell of gray g: a cool blue cast (fire in the ember theme), blue-flashed while a brain switch pulses.
    sx, sy: its screen cell (unused now)."""
    p = pulse_step()
    st = _GRAY.get((g, p))
    if st is None:
        if THEME.backdrop == "fire":
            rgb = _fire(g)
        else:
            rgb = T(tuple(min(255, round(g * k)) for k in TINT))
        if _DARK[0] != 1.0:
            rgb = tuple(round(c * _DARK[0]) for c in rgb)
        if p:
            k = p / PULSE_STEPS * PULSE_PEAK
            to = PULSE_FIRE if THEME.backdrop == "fire" else PULSE
            rgb = tuple(round(c + (t - c) * k) for c, t in zip(rgb, to, strict=False))
        st = _GRAY[(g, p)] = Style(color="#%02x%02x%02x" % rgb)
    return st


def smoke_anchor(widget):
    node = widget
    while node is not None:
        if getattr(node, "SMOKE_ANCHOR", False):
            return node
        node = node.parent
    return None


# ---- sparkles: rare glitter inside the smoke tendrils --------------------------------------------------------
# One blink goes · -> + -> ✦ -> + -> · over STAR_LIT seconds, its gray following sin(pi * s) from 110 up to white
# and back (the smoke itself tops out near 104, so a star always reads brighter). Each star has its own clock
# (period, phase) and lands on a NEW smoke cell every blink, so it is glitter, not a fixed starfield.
STAR = "·+✦+·"             # one blink: dim, bright, dim
STAR_LIT = 1.1             # seconds one blink lasts
STAR_EVERY = 260           # one star per this many smoke cells in the field (at least 1, at most STAR_MAX)
STAR_MAX = 24
STAR_PERIOD = (4.0, 9.0)   # seconds between one star's blinks; each star draws its own from this range (seeded)
STAR_GRAY = (110, 255)     # gray at the start and end of a blink, and at its peak
STAR_SEED = 7
STAR_CELLS = np.frombuffer(b";~+=*", np.uint8)   # stars land on mid-weight smoke only: not the faint fringe (. , :), not the densest (% & $)
STARS = {"on": True}       # smoke_tick sets this from the motion tier: "off" = no stars
_CLOCKS: list = []         # per star: (period, phase), made once from its index
_AT: dict = {}             # per star: (blink number, field key, row, col): where this blink landed, kept for the whole blink
_COUNT: dict = {}          # field key -> how many stars it gets, fixed on first sight so a frame never changes it
_OVER: dict = {}           # id(base chars) -> (base chars, time bucket, (chars, grays) with the stars and sparks on)


def _now() -> float:
    """The clock of the stars and the reactions (a shot pins it by replacing this)."""
    return time.monotonic()


def _clock(i: int) -> tuple[float, float]:
    while len(_CLOCKS) <= i:
        r = np.random.default_rng((STAR_SEED, len(_CLOCKS)))
        _CLOCKS.append((STAR_PERIOD[0] + (STAR_PERIOD[1] - STAR_PERIOD[0]) * r.random(), r.random()))
    return _CLOCKS[i]


def star_count(chars, top: int = 0) -> int:
    """About one star per STAR_EVERY smoke cells (non-blank ones) of the field below the banner rows."""
    joined = "".join(chars[top:])
    return max(1, min(STAR_MAX, round((len(joined) - joined.count(" ")) / STAR_EVERY)))


def lit_stars(t: float, count: int) -> list:
    """(star index, blink number, progress 0..1 through the blink) of every star that is lit at time t."""
    out = []
    for i in range(count):
        per, ph = _clock(i)
        u = t / per + ph
        n = math.floor(u)
        tau = (u - n) * per
        if tau < STAR_LIT:
            out.append((i, n, tau / STAR_LIT))
    return out


def star_cells(field, key, t: float) -> list:
    """(row, col, char, gray) of every star lit at time t, each on the mid-weight smoke cell its blink landed on.
    Never in the banner rows (key[2]: the top rows the logo uses), where the letters would hide it. key says which
    field this is (its size), so a star's cell is only reused for it."""
    chars = field[0]
    if not chars:
        return []
    top = key[2]
    count = _COUNT.get(key)
    if count is None:
        if len(_COUNT) > 64:
            _COUNT.clear()
        count = _COUNT[key] = star_count(chars, top)
    w = len(chars[0])
    cells = None                                   # the mid-weight cells, looked up only when a star needs a new one
    out = []
    for i, n, s in lit_stars(t, count):
        at = _AT.get(i)
        if at is None or at[0] != n or at[1] != key:     # a new blink: a new cell, from this blink's own seed
            if cells is None:
                mid = np.isin(np.frombuffer("".join(chars).encode("ascii", "replace"), np.uint8), STAR_CELLS)
                mid[: top * w] = False                   # not in the banner rows
                cells = np.flatnonzero(mid)
            if not cells.size:
                continue
            c = int(cells[int(np.random.default_rng((STAR_SEED, i, n)).random() * cells.size)])
            at = _AT[i] = (n, key, c // w, c % w)
        out.append((at[2], at[3], STAR[min(len(STAR) - 1, int(s * len(STAR)))],
                    round(STAR_GRAY[0] + (STAR_GRAY[1] - STAR_GRAY[0]) * math.sin(math.pi * s))))
    return out


def _lay(field, cells: list):
    """The field with cells [(row, col, char, gray)] laid on it: (chars, grays) in the same types as the input (a
    list of strings, a list of bytes). Only the rows that get a cell are copied; the field itself (cached by
    smoke.py) is never touched."""
    if not cells:
        return field
    chars, grays = field
    rows: dict[int, tuple[list, bytearray]] = {}
    for y, x, ch, g in cells:
        row = rows.get(y)
        if row is None:
            row = rows[y] = (list(chars[y]), bytearray(grays[y]))
        row[0][x] = ch
        row[1][x] = g
    out_chars, out_grays = list(chars), list(grays)
    for y, (rc, rg) in rows.items():
        out_chars[y], out_grays[y] = "".join(rc), bytes(rg)
    return out_chars, out_grays


def sparkle(field, key, t: float):
    """The field with the stars that are lit at time t laid on it."""
    return _lay(field, star_cells(field, key, t))


# ---- the mouse pointer pushes the smoke ----------------------------------------------------------------------
# The smoke only ever plays its idle animation; the one reaction left is the pointer. The state is the small dict FX,
# read when a frame is drawn: smoke_tick moves it on the banner timer. Motion tier: "off" = nothing, "lite" = half.
class _Effects(TypedDict):
    k: float
    t: float | None
    tick: int
    acc: float
    at: float | None


FX: _Effects = {
    "k": 1.0,        # strength from the motion tier: 1 full, 0.5 lite, 0 off
    "t": None,       # when the state was last moved (_now())
    "tick": 0,       # moved on every timer tick
    "acc": 0.0,      # frames the smoke animation has earned (always at the idle rate)
    "at": None,      # when smoke_tick last ran (time.monotonic(): real time, even when a shot pins _now)
}
HEAT_REACH = 0.30                # welcome.py still keeps its text clear of this wider reach (the old full-heat reach; kept so its layout is unchanged)


def _reset_fx() -> None:
    FX.update({"k": 0.0, "t": None, "acc": 0.0, "at": None})


def _step(app, now: float, k: float) -> None:
    """Move the state to time `now` (every timer tick; a pinned clock stands still): the motion tier and the tick count."""
    FX["k"] = k
    FX["t"] = now
    FX["tick"] += 1


def _glitter(field, key, where, now: float):
    """The stars at time `now` laid on the field, worked out once per 50 ms however many rows
    ask (every row of every smoke widget calls smoke_field on each repaint)."""
    bucket = int(now * 20)
    hit = _OVER.get(id(field[0]))
    if hit is not None and hit[0] is field[0] and hit[1] == bucket:
        return hit[2]
    out = _lay(field, star_cells(field, key, now))
    if len(_OVER) > 4:
        _OVER.clear()
    _OVER[id(field[0])] = (field[0], bucket, out)
    return out


def smoke_field(anchor):
    """The smoke for the anchor's current size (None until the first one is built), with the reactions and the
    stars that are showing right now on it. Every consumer (smoke_row: the column, the chat, the banner, the
    welcome) reads this."""
    r = anchor.region
    if r.width < 4 or r.height < 4:
        return None
    banner = None
    for c in anchor.children:
        if c.id == "banner":
            banner = c
    top = banner.outer_size.height if banner is not None and banner.display else 0
    app = anchor.app
    f = smoke.field(r.width, r.height, top, lambda: app.call_from_thread(_refresh_all))
    where = (lambda: r.height,)   # pin the welcome smoke to the window floor, behind the input bar
    if f is not None and tendrils.active():                    # the new-chat tendrils, as plain smoke for what follows
        f = tendrils.apply(f, r.width, r.height, where[0](), smoke.band_cols(r.width))
    if f is None or (FX["k"] <= 0 and not STARS["on"]):
        return f
    now = _now()
    key = (r.width, r.height, top)
    if STARS["on"]:
        f = _glitter(f, key, where, now)
    step = fade_step()                      # last, so the stars come up with the smoke they sit in
    return f if step >= FADE_STEPS else _dim(f, step)


def smoke_row(widget, y: int):
    """Row y of the widget as (chars, grays, field column of x=0, screen x of x=0, screen y), or None (always None
    in a theme with no smoke: every smoke consumer reads through here)."""
    if THEME.backdrop == "none":
        return None
    a = smoke_anchor(widget)
    f = smoke_field(a) if a is not None else None
    if f is None:
        return None
    chars, grays = f
    r, ar = widget.content_region, a.region         # render() lands inside the padding
    ay = r.y + y - ar.y
    if not 0 <= ay < len(chars):
        return None
    return chars[ay], grays[ay], r.x - ar.x, r.x, r.y + y


class SmokeLines:
    """Mixin: draw the smoke straight into the widget's lines (no Rich text in between, so it keeps up
    while the window is dragged). Children draw on top; the smoke shows wherever they leave room."""

    size: Size
    rich_style: Style

    def render_line(self, y: int) -> Strip:
        _painted.add(self)
        w = self.size.width
        base = self.rich_style
        row = smoke_row(self, y)
        if row is None:
            return Strip([Segment(" " * w, base)], w)
        chars, grays, ax0, sx0, sy = row
        # the smoke loops (smoke.N_FRAMES), so every row only ever has a few dozen looks: each is built once and
        # the same Strip comes back after (Textual's own per-strip caches then hit too). Same chars, grays, place
        # = the same strip.
        key = (chars, grays, ax0, sx0, sy, w, base, pulse_step())
        cache = self.__dict__.setdefault("_smoke_strips", {})
        strip = cache.get(key)
        if strip is None:
            if len(cache) >= STRIP_CACHE:
                cache.clear()
            strip = cache[key] = self._smoke_strip(w, base, chars, grays, ax0, sx0, sy)
        return strip

    def _smoke_strip(self, w, base, chars, grays, ax0, sx0, sy) -> Strip:
        n = len(chars)
        segs: list[Segment] = []
        x = 0
        while x < w:
            ax = ax0 + x
            if not 0 <= ax < n or chars[ax] == " ":
                j = x + 1
                while j < w and (not 0 <= ax0 + j < n or chars[ax0 + j] == " "):
                    j += 1
                segs.append(Segment(" " * (j - x), base))
                x = j
                continue
            segs.append(Segment(chars[ax], base + smoke_style(grays[ax], sx0 + x, sy)))
            x += 1
        return Strip(segs, w).simplify()


class SmokeVertical(SmokeLines, Vertical):
    """The middle column: the anchor every smoke widget samples, and it paints the smoke around its
    children (their margins, the space they leave)."""

    SMOKE_ANCHOR = True


class SmokeScroll(SmokeLines, VerticalScroll):
    """The chat: smoke in the space the messages leave (under them, between them). Textual paints the padding
    itself (blank), so render_lines lays the smoke over its left and right padding columns."""

    def render_lines(self, crop):
        strips = super().render_lines(crop)
        pad = self.styles.padding
        pl, pr, pt = pad.left, pad.right, pad.top
        outer = self.size.width + pl + pr
        if (pl or pr) and crop.x == 0 and crop.width == outer:
            base = self.rich_style
            for i, strip in enumerate(strips):
                row = smoke_row(self, crop.y + i - pt)
                if row is None:
                    continue
                chars, grays, ax0, sx0, sy = row
                parts = []
                if pl:
                    parts.append(self._smoke_strip(pl, base, chars, grays, ax0 - pl, sx0 - pl, sy))
                parts.append(strip.crop(pl, outer - pr))
                if pr:
                    w = self.size.width
                    parts.append(self._smoke_strip(pr, base, chars, grays, ax0 + w, sx0 + w, sy))
                strips[i] = Strip.join(parts)
        return strips
