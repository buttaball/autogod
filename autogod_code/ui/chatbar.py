"""The chat bar: a flat heavy box drawn with box-drawing LINES only. It grows a row at a time with the prompt
(Jack, 2026-11-03). No ✚ button: name a file or type @path and AUTOGOD finds it.

    ┏━ BUILD ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
    ┃ ▶ a prompt long enough to wrap onto                          ┃
    ┃   a second row                                               ┃
    ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ ctx 62% ▰▰▰▰▰▰▱▱▱▱ ━━┛

The label is the one word on the top line (bold, in the label's colour; the seat's name), so the
bold input is the loudest thing on screen. Nothing about the work in progress is written on the bar.
The bottom line carries the context meter. A seat that
is not UP shows as `○ DOWN` at the right end of the top line when there is room.

Effects ride the shared motion tick (CodeApp.draw_bar). A seat switch types the label word in and flashes the
box once; a send flashes it once.

A running background job shows as `⚙ 2 running` (`⚙ 2` when short) left of the seat warning. The conversation's
name sits in its own cutout left of that, like Claude Code (Jack, 2026-11-12).

Narrow: the conversation name goes first (cut with … down to a few letters, then gone), then the job count (`⚙ 2 running` shortens, then goes), then the meter cells (the percent stays),
the label word never goes.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.text import Text
from textual.widget import Widget

if TYPE_CHECKING:
    from .app import CodeApp

from .widgets import ACCENT, CARD, DIM, EDGE_HI, EDGE_LO, EDGE_MID, INK, LIT_HI, LIT_LO, LIT_MID, MUTED, WHITE

CELLS = 10           # width of the context meter
LETTER_S = 0.030     # the label word types in at 30 ms a letter
FLASH_S = 0.22       # one flash of the box
TITLE_MAX = 32       # the conversation name on the top line: cut to this, then shorter when the line is short
TITLE_MIN = 6        # fewer letters than this left: the name goes
ALERT_WORDS = ("DOWN", "ASLEEP", "REFUSED")


@dataclass(frozen=True)
class Info:
    """What the bar says right now (hashable, so an unchanged bar is never redrawn)."""
    label: str           # the seat's name
    color: str           # the label word's colour
    alert: str           # "" while the seat is fine, else DOWN / ASLEEP / REFUSED
    ctx: str             # 62%  ("?" = the next reply will tell, "-" = no window size yet)
    fill: int            # lit cells of the meter, 0..CELLS
    hot: bool            # the context is nearly full: the percent goes bold
    jobs: int = 0        # background jobs running (shown as `⚙ 2 running`)
    incognito: bool = False   # the chat is never saved: the word INCOGNITO sits at the right end
    title: str = ""      # the conversation's name (its own cutout left of the jobs; "" = not named yet)


@dataclass(frozen=True)
class Anim:
    base: str                    # resting box colour
    flash: bool = False
    typed: int | None = None     # letters of the label word shown (None = all)


@dataclass
class Bar:
    """The pieces of the bar, ready to put on their rows."""
    front: Text
    left: Text         # the side walls, one ┃ per prompt row
    right: Text
    bot: Text


class BarFx:
    """Time-based effect state (the ticks only decide when to look at the clock, so a slow frame never stretches
    a flash or the typing)."""

    def __init__(self):
        self.flash_until = 0.0
        self.type_t0: float | None = None

    def flash(self) -> None:
        self.flash_until = time.monotonic() + FLASH_S

    def type_in(self) -> None:
        self.type_t0 = time.monotonic()

    def flashing(self) -> bool:
        return time.monotonic() < self.flash_until

    def typed(self, n: int) -> int | None:
        """Letters of an n-letter label shown now; None once it has finished typing."""
        if self.type_t0 is None:
            return None
        k = int((time.monotonic() - self.type_t0) / LETTER_S) + 1
        if k > n:
            self.type_t0 = None
            return None
        return k

    def typing(self) -> bool:
        return self.type_t0 is not None


class BarLine(Widget):
    """One row (or a side piece) of the bar. Holds a ready-made Text and only repaints, no layout pass."""
    if TYPE_CHECKING:
        app: CodeApp

    DEFAULT_CSS = "BarLine { height: 1; width: 1fr; }"

    def __init__(self, *a, watching: bool = False, **kw):
        super().__init__(*a, **kw)
        self.line = Text("")
        self.watching = watching           # the box's top line tells the app when the bar changes width

    def render(self):
        return self.line

    def put(self, t: Text) -> None:
        self.line = t
        self.refresh()

    def on_resize(self, event) -> None:
        if self.watching:
            self.app.draw_bar()

    SEAT_TIP = "Brain: shift+tab switches it."

    def on_mouse_move(self, event) -> None:
        """The top line's word (the brain's name, like MAIN) tells how to change it when the mouse rests on it (Jack, 2026-11-12:
        a new user would never find shift+tab). Only over the word: the rest of the line stays quiet."""
        if not self.watching:
            return
        plain = self.line.plain
        start = 3 if plain.startswith("┏━ ") else -1          # `┏━ MAIN ━━…`: the word starts after the corner
        end = start
        while 0 <= end < len(plain) and plain[end] not in "━┓":
            end += 1
        on = start >= 0 and start <= event.x < end
        tip = self.SEAT_TIP if on else None
        if self.tooltip != tip:
            self.tooltip = tip

# -- colours -----------------------------------------------------------------------------------------------------
def _look(idx: int, P: int, a: Anim) -> str:
    """Colour of box loop cell idx of P (-1 = a cell off the loop): the flash wins, then the
    resting colour."""
    if a.flash:
        return WHITE
    hi, mid, lo = (LIT_HI, LIT_MID, LIT_LO) if a.base == ACCENT else (EDGE_HI, EDGE_MID, EDGE_LO)
    W = (P - 2) // 2                     # lit like the banner: bright top row, steel sides, dark bottom row
    return hi if 0 <= idx < W else lo if W < idx <= 2 * W else mid


# -- cells: (char, style) where style is a string, or an int = a box loop cell (its colour is worked out) ----
def _on(fg: str, bg: str = CARD, bold: bool = False) -> str:
    return f"{'bold ' if bold else ''}{fg} on {bg}"


def _alert(bg: str) -> str:
    return f"bold reverse {INK} on {bg}"


def _paint(cells: list, a: Anim, P: int) -> Text:
    runs: list[list] = []
    for ch, st in cells:
        if isinstance(st, int):
            st = _on(_look(st, P, a))
        if runs and runs[-1][1] == st:
            runs[-1][0] += ch
        else:
            runs.append([ch, st])
    t = Text(no_wrap=True, overflow="crop")
    for txt, st in runs:
        t.append(txt, style=st)
    return t


def _cells(segs) -> list:
    return [(c, st) for txt, st in segs for c in txt]


def _put(cells: list, label: list, lo: int, hi: int, right: bool = False) -> None:
    """Lay label (cells with their own styles) into cells[lo:hi], flush left or right, cut to fit."""
    label = label[:max(0, hi - lo)]
    if label:
        start = hi - len(label) if right else lo
        cells[start:start + len(label)] = label


def _front_line(W: int, top: bool) -> list:
    """┏━━━━━┓ or ┗━━━━━┛ as loop cells (clockwise from the top left: the top row is cells 0..W-1, the
    bottom row runs back from 2*W)."""
    lc, rc = ("┏", "┓") if top else ("┗", "┛")
    return [(lc if c == 0 else rc if c == W - 1 else "━", c if top else 2 * W - c) for c in range(W)]


# -- the box ----------------------------------------------------------------------------------------------
def _top(W: int, info: Info, a: Anim) -> list:
    """The heavy top line with the label word in it, 2 cells from the corner: ┏━ BUILD ━━━. The seat warning sits
    at the right end if it fits beside the label."""
    cells = _front_line(W, True)
    hi = W - 2                            # one ━ always stays before the corner
    word = info.label
    if a.typed is not None and a.typed < len(word):
        word = (word[:a.typed] + "_").ljust(len(word))
    head = [(" ", _on(DIM)), (word, _on(info.color, bold=True))] if word else []
    lab = _cells(head + [(" ", _on(DIM))] if head else [])
    right = []
    if info.alert:
        right = _cells([(" ", _on(INK)), ("○ ", _on(INK)), (info.alert, _alert(CARD)), (" ", _on(INK))])
        if len(lab) + 1 + len(right) > hi - 2:
            right = []
    if info.incognito:                    # a word, never colour alone; INCOG when the line is short
        for word in ("INCOGNITO", "INCOG"):
            g = _cells([(" ", _on(INK)), (word, _on(INK, bold=True)), (" ", _on(INK))])
            if len(lab) + 1 + len(g) + len(right) <= hi - 2:
                right = g + right
                break
    if info.jobs:                         # the first thing to go when the line is short
        for word in (f"⚙ {info.jobs} running", f"⚙ {info.jobs}"):
            j = _cells([(" ", _on(INK)), (word, _on(INK, bold=True)), (" ", _on(INK))])
            if len(lab) + 1 + len(j) + len(right) <= hi - 2:
                right = j + right
                break
    name = []
    if info.title:                        # its own cutout: one ━ between it and the rest; cut before it goes
        gap = 1 if right else 0
        room = hi - 2 - len(lab) - 1 - len(right) - gap - 2
        t, fit = " ".join(info.title.split()), min(room, TITLE_MAX)
        if room >= TITLE_MIN:
            t = t if len(t) <= fit else t[:fit - 1].rstrip() + "…"
            name = _cells([(" ", _on(INK)), (t, _on(INK)), (" ", _on(INK))])
    if right:
        _put(cells, right, 2, hi, right=True)
    if name:
        _put(cells, name, 2, hi - len(right) - (1 if right else 0), right=True)
    if lab:
        _put(cells, lab, 2, hi)
    return cells


def _ctx_labels(info: Info) -> list:
    word = _on(INK, CARD, info.hot)
    fills = _cells([("▰" * info.fill, _on(INK)), ("▱" * (CELLS - info.fill), _on(MUTED))])
    head = _cells([(" ", _on(MUTED)), ("ctx ", _on(DIM))]) + _cells([(info.ctx, word)])
    return [head + _cells([(" ", _on(INK))]) + fills + _cells([(" ", _on(INK))]), head + _cells([(" ", _on(INK))]),
            _cells([(" ", _on(INK)), (info.ctx, word), (" ", _on(INK))])]


def _bottom(W: int, info: Info, tray: bool = False) -> list:
    """The heavy bottom line with the context embedded, ending 2 cells before the corner. With the tray hanging under
    the bar, its two walls join the line as ┳ and the context sits inside them, one ━ clear of the right one."""
    cells = _front_line(W, False)
    lo, hi = (TRAY_INSET + 2, W - 2 - TRAY_INSET) if tray else (2, W - 2)
    labels = _ctx_labels(info)
    lab = next((x for x in labels if len(x) <= hi - lo), labels[-1])
    _put(cells, lab, lo, hi, right=True)
    if tray:
        for c in (TRAY_INSET, W - 1 - TRAY_INSET):
            cells[c] = ("┳", 2 * W - c)
    return cells


# -- the tray: a U hanging from the bar's bottom line (Jack, 2026-11-18) -----------------------------------------
# "a smaller ASCII box that only pops up when that stuff shows up... one bar that you can drop down and see the plan
# and how many agents"; "there shouldn't be a top bar on that secondary bar. It should just be like a U bracket that
# comes out of the chatbar".
#
#     ┗━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ ctx 12% ▰▰▱▱▱▱▱▱▱▱ ━┳━━━━┛
#          ┃ ▸ plan 2/5 · [>] wire the door   │   agents · 2 running ┃
#          ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
TRAY_INSET = 4       # columns between the bar's corner and the tray's wall, each side


def fits(W: int) -> bool:
    """The bar is wide enough for the tray: its walls, a little text between them."""
    return W >= 2 * TRAY_INSET + 14


def tray(W: int, rows: list[Text], a: Anim) -> Text:
    """The tray under a bar W columns wide: one walled row per Text in rows (cut with … to fit), then the bottom. The
    walls take the bar's steel side colour and the bottom its dark bottom colour, so the U reads as part of it."""
    if a.flash:
        mid = lo = WHITE
    else:
        _, mid, lo = (LIT_HI, LIT_MID, LIT_LO) if a.base == ACCENT else (EDGE_HI, EDGE_MID, EDGE_LO)
    inner = max(1, W - 2 * TRAY_INSET - 2)
    room = max(1, inner - 2)
    pad = Text(" " * TRAY_INSET)
    out = []
    for r in rows:
        c = r.copy()
        c.no_wrap = True
        c.truncate(room, overflow="ellipsis", pad=True)
        c.stylize(f"on {CARD}")
        out.append(Text.assemble(pad, ("┃", _on(mid)), (" ", _on(INK)), c, (" ", _on(INK)), ("┃", _on(mid))))
    out.append(Text.assemble(pad, ("┗" + "━" * inner + "┛", _on(lo))))
    return Text("\n").join(out)


# -- the whole bar ----------------------------------------------------------------------------------------------
def _wall(cell: tuple, rows: int, a: Anim, P: int) -> Text:
    t = _paint([cell], a, P)
    return Text(chr(10)).join([t] * rows)


def draw(W: int, info: Info, a: Anim, rows: int = 1, hang: bool = False) -> Bar:
    """Every piece of the bar for a bar W columns wide and a prompt `rows` rows tall, as ready-made Text. hang: the
    tray hangs under it, so the bottom line gets its joints."""
    P = 2 * W + 2
    return Bar(_paint(_top(W, info, a), a, P),
               _wall(("┃", 2 * W + 1), rows, a, P),
               _wall(("┃", W), rows, a, P),
               _paint(_bottom(W, info, hang and fits(W)), a, P))
