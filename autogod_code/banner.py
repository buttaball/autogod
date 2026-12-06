"""AUTOGOD logo at the top of the chat: wide, sharp, 3D chrome letters over the smoke.

No bar of its own: the smoke (smoke.py, sampled through wallpaper.py) runs behind the letters, kept one
cell clear of them and of the words on the label line so they read clean.
Art from design/make_banner_wide.py -> banner_art.py (half-block pixels, 16 sizes from 200 columns
down to 30; the biggest that fits the chat width is used, so it is never cropped). Skinnier than the
tiniest art, on a short window, or after a click on it (config `banner: false`), it folds to one line of plain
"AUTOGOD"; a click on that line brings the logo back. Version at the left edge,
the user's name at the right; whichever does not fit is dropped.
A shimmer sweeps across: slow and occasional when idle, continuous while AUTOGOD is thinking
(the real app's busy flag is followed).
Welcome-screen only (v1.118.0): it shows on a new chat and leaves with the first message, the letters fading
into the background and then the empty rows sliding shut so the chat rises instead of jumping; a new chat brings
it back the same way in reverse (Jack, 2026-11-20: "it should just automatically disappear whenever you type your
first message. But I don't want it to just like zap away. I need it to fade out."). Effects off = instant.
"""

from __future__ import annotations

import math
from collections.abc import Set
from typing import cast

from rich.segment import Segment
from rich.style import Style
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from .banner_art import SETS
from .theme import recolour as T
from .wallpaper import _painted, smoke_row, smoke_style, smoke_tick

def banner_name(cfg) -> str:
    """The name line at the right of the banner: full_name when set, else name, lower case."""
    return (getattr(cfg, "full_name", "") or getattr(cfg, "name", "")).lower()

COLOURS = {
    # chrome face, top to bottom: bright, dark band through the middle, bright again
    "a": (255, 255, 255), "b": (230, 243, 251), "c": (195, 222, 239), "d": (95, 129, 153),
    "e": (143, 182, 207), "f": (192, 220, 238), "g": (226, 241, 250), "h": (156, 192, 216),
    "w": (255, 255, 255),
    "1": (43, 65, 82), "2": (24, 36, 46),                       # depth
    "s": (156, 196, 222), "t": (95, 134, 160), "u": (52, 80, 95),  # speed lines
}
COLOURS = {k: T(v) for k, v in COLOURS.items()}   # into the picked theme (theme.py)
SHINE = T((255, 255, 255))
VER_COL, NAME_COL = T("#ffffff"), T("#9cc4de")
BAND = 10           # shimmer width in columns
FPS = 24
MAX_ROWS = max(cast(int, s["rows"]) for s in SETS) + 1     # + the label row
FOLD_H = 22         # a screen shorter than this folds the logo to one line: the chat keeps the room
BG_RGB = T((4, 5, 6))   # ui/widgets.py BG: what the letters fade into
FADE_S = 0.7        # first message: the whole exit, letters first, then the rows close
SHUT = 0.3          # the last 30% of it is the rows closing (the letters are gone by then)


def _hex(c: tuple[int, int, int]) -> str:
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}"


def _mix(a, b, t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=False))


def _pick(width: int) -> dict | None:
    for s in SETS:                          # widest first
        if cast(int, s["cols"]) <= width:
            return s
    return None                             # skinnier than the tiniest art: plain text


_CLEAR: dict[int, set] = {}


LINE_PIX = "stu"    # the speed lines' own colour keys (COLOURS): everything else is letter or depth


def _clear(art: dict) -> set:
    """(row, col) cells kept free of smoke: within one cell of the letters, and the speed lines' own cells only.
    The lines used to get the same one-cell halo, and since the bars sit one or two cells apart that halo closed
    over every gap between them: at 130 columns the art is 130 wide, so the whole band around the logo went black
    and the smoke only showed in the last dozen columns each side (Jack: fill it in up there). The letters keep
    their halo, so the words still read clean against the smoke."""
    got = _CLEAR.get(id(art))
    if got is None:
        cols = art["cols"]
        pix = [r.ljust(cols) for r in art["pixels"]]
        letters, lines = [], []
        for r in range(art["rows"]):
            for c in range(cols):
                two = (pix[r * 2][c], pix[r * 2 + 1][c])
                if any(ch != " " and ch not in LINE_PIX for ch in two):
                    letters.append((r, c))
                elif any(ch != " " for ch in two):
                    lines.append((r, c))
        lo = (cols - art["word_w"]) // 2       # the whole word too: the gaps beside the straight O are wide enough
        word = {(r, c) for r in range(art["rows"]) for c in range(lo, lo + art["word_w"])}   # to let specks in
        got = _CLEAR[id(art)] = ({(r + dr, c + dc) for r, c in letters for dr in (-1, 0, 1) for dc in (-1, 0, 1)}
                                 | set(lines) | word)
    return got


def _smoky(cells: list, sx: int) -> bool:
    """A smoke cell with smoke beside it (left or right); a lone one reads as a mangled speck."""
    return any(0 <= k < len(cells) and cells[k] is not None and cells[k][2] for k in (sx - 1, sx + 1))


def _smoke_cell(smk, sx: int):
    """(char, style) of the smoke at column sx of a banner row (from smoke_row)."""
    chars, grays, ax0, sx0, sy = smk
    ax = ax0 + sx
    if not 0 <= ax < len(chars) or chars[ax] == " ":
        return " ", None
    return chars[ax], smoke_style(grays[ax], sx0 + sx, sy)


class Banner(Widget):
    DEFAULT_CSS = f"""
    Banner {{
        dock: top;
        height: {MAX_ROWS};
        padding: 0;
        background: transparent;
    }}
    """

    busy: reactive[bool] = reactive(False)

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._x = -BAND          # shimmer position (column of the art)
        self._idle_wait = 0      # frames until the next idle sweep
        self._rows = MAX_ROWS
        self._show = 1.0         # 1 = the logo in full, 0 = gone (welcome-screen only: set_fresh)
        self._show_to = 1.0
        self._synced = False     # the first set_fresh (start-up, a resumed chat) snaps; later ones fade

    def on_mount(self) -> None:
        self.set_interval(1 / FPS, self._tick)

    def _art(self) -> dict | None:
        """The art that fits right now, or None for the one-line text version (skinny or short window)."""
        if self.is_mounted and (self.screen.size.height < FOLD_H or not getattr(getattr(self.app, "cfg", None), "banner", True)):
            return None
        return _pick(self.size.width or 150)

    def word_right(self) -> int | None:
        """The column just past the last letter of AUTOGOD (the D), in the widget's own columns. The art is
        `wings AUTOGOD wings` centred in the width, and art["word_w"] is the lettering alone, so the word sits
        centred inside the art and the speed lines are what grows on a wider set. None when the logo is folded
        to one line. Used to tuck the version under the D (ui/app.py _place_version)."""
        art = self._art()
        if art is None:
            return None
        width = self.size.width or 150
        lead = max(0, (width - cast(int, art["cols"])) // 2)
        return lead + (cast(int, art["cols"]) + cast(int, art["word_w"])) // 2

    def set_fresh(self, on: bool) -> None:
        """Shown on a new chat, gone once a message is out (ui/bar.py sync_newchat). Start-up, a resumed chat or
        effects off snap straight there; otherwise _tick fades it out (or back in) over FADE_S."""
        target = 1.0 if on else 0.0
        motion = getattr(self.app, "motion", None) if self.is_mounted else None
        snap = not self._synced or not self.is_mounted or getattr(motion, "tier", "full") == "off"
        self._synced = True
        if target == self._show_to and (not snap or target == self._show):
            return
        self._show_to = target
        if snap:
            self._show = target
            self._settle()
        elif on and not self.display:
            self.display = True                # back from gone: open the rows first, then the letters come in
            self._settle()

    def _alpha(self) -> float:
        """How much of the letters shows: all of it down to SHUT, nothing below it (the rows close after)."""
        return max(0.0, min(1.0, (self._show - SHUT) / (1 - SHUT)))

    def _settle(self) -> None:
        """Height and display for the current _show, and re-fit what sits under the banner when the rows change."""
        before = (self._rows, self.display)
        self.display = self._show > 0 or self._show_to > 0     # coming back: shown from the first frame
        self.fit()
        if (self._rows, self.display) != before and self.is_mounted and hasattr(self.app, "apply_layout"):
            self.app.call_after_refresh(self.app.apply_layout)
        self.refresh()

    def fit(self) -> None:
        art = self._art()
        full = art["rows"] + 1 if art else 1
        rows = full if self._show >= SHUT else max(1, math.ceil(full * self._show / SHUT))   # closing up after the fade
        if rows != self._rows:                     # a smaller set (or the text line) is shorter: shrink to fit
            self._rows = rows
            self.styles.height = rows

    def on_resize(self) -> None:
        self.fit()

    def on_click(self, event) -> None:
        """Fold the logo to one line, or unfold it; saved to config.yaml so the next launch keeps it."""
        cfg = getattr(self.app, "cfg", None)
        if cfg is None:
            return
        from . import config
        try:
            config.save_values({"banner": not cfg.banner})
        except config.SaveFailed as e:
            self.app.notify(str(e), timeout=6)
            return
        cfg.banner = not cfg.banner
        self.fit()
        self.refresh()
        if hasattr(self.app, "apply_layout"):     # the welcome and the strip sit under the banner: re-fit them
            self.app.call_after_refresh(self.app.apply_layout)

    def height_now(self) -> int:
        """Rows the banner takes at the current window size (the app lays the strip and menu out around it); 0 once
        the first message has sent it away."""
        if self._show <= 0:
            return 0
        self.fit()
        return self._rows

    def _tick(self) -> None:
        if hasattr(self.app, "busy"):            # the real app: follow its thinking flag
            self.busy = bool(self.app.busy)
        if self._show != self._show_to:          # fading out after the first message (or in on a new chat); runs
            step = 1 / (FADE_S * FPS)            # even while he types, it is a one-off and short
            self._show = min(self._show_to, self._show + step) if self._show_to > self._show else max(self._show_to, self._show - step)
            self._settle()
        motion = getattr(self.app, "motion", None)
        if getattr(motion, "held", False):       # he is typing: nothing behind the input moves (Motion.hold)
            return
        tier = getattr(motion, "tier", "full") if motion is not None else "full"
        if tier == "off":
            self.fit()
            return
        every = 4 if tier == "lite" else 2
        smoke_tick(self.app, tier, every)
        self.fit()                       # a taller or shorter window changes the fold without resizing us
        if not self.display:             # gone after the first message: the timer still runs, it drives the smoke
            return
        art = self._art()
        if art is None:                  # one plain line: nothing to sweep
            return
        cols = art["cols"]
        if self._x >= cols + BAND:
            if not self.busy and self._idle_wait > 0:
                self._idle_wait -= 1
                return
            self._x = -BAND
        self._x += 5 if self.busy else 4
        if self._x >= cols + BAND and not self.busy:
            self._idle_wait = FPS * 6          # idle: one sweep every ~6 s
        self.refresh()

    def _pixel(self, ch: str, c: int, y: int, tilt: float) -> tuple[int, int, int] | None:
        base = COLOURS.get(ch)
        if base is None:
            return None
        d = abs(c - (self._x - y * 1.2 * tilt))   # band leans with the letters under it (tilt, from _art_row)
        if d < BAND:
            base = _mix(base, SHINE, (1 - d / BAND) * (0.75 if self.busy else 0.55))
        a = self._alpha()
        if a >= 1:
            return base
        return _mix(BG_RGB, base, a) if a > 0 else None     # fading out: into the background, then gone

    def render_line(self, y: int) -> Strip:
        """Line y as segments, straight to the screen. Built as Rich Text this cost ~25 ms a frame (Textual turned a
        styled cell at a time into its own Content), a third of the app's time while the smoke ran."""
        width = self.size.width or 150
        _painted.add(self)
        art = self._art()
        if art is None:
            cells = self._over_smoke(self._label(width, brand=True), 0) if y == 0 and self._alpha() > 0 else []
        elif y < art["rows"]:
            cells = self._art_row(art, y, width)
        elif y == art["rows"]:
            cells = self._over_smoke(self._label(width), y, _clear(art), max(0, (width - art["cols"]) // 2))
        else:
            cells = []
        return _strip(cells, width, self.rich_style)

    def _art_row(self, art: dict, r: int, width: int) -> list:
        """(char, style) per column of art row r: the letters, the smoke one cell clear of them, lone specks dropped."""
        cols = art["cols"]
        pix = _pix(art)
        clear = _clear(art)
        lead = max(0, (width - cols) // 2)         # centre it; the set always fits, so nothing is cropped
        top_row, bot_row = pix[r * 2], pix[r * 2 + 1]
        mid, half = cols / 2, max(1, cast(int, art["word_w"]) / 2)
        smk = smoke_row(self, r)
        cells: list[tuple[str, Style, bool] | None] = []                                 # (char, style, is_smoke) or None for blank
        for sx in range(width):
            c = sx - lead
            tilt = max(-1.0, min(1.0, (mid - c) / half))   # / over AUT, upright at the O, \ over GOD: like the letters
            top = self._pixel(top_row[c], c, r * 2, tilt) if 0 <= c < cols else None
            bot = self._pixel(bot_row[c], c, r * 2 + 1, tilt) if 0 <= c < cols else None
            if top and bot:
                cells.append(("▀", _pix_style(top, bot), False))
            elif top:
                cells.append(("▀", _pix_style(top, None), False))
            elif bot:
                cells.append(("▄", _pix_style(bot, None), False))
            elif smk is None or (r, c) in clear:
                cells.append(None)
            else:
                ch, st = _smoke_cell(smk, sx)
                cells.append((ch, st, True) if ch != " " else None)
        return [(" ", None) if cell is None or (cell[2] and not _smoky(cells, sx)) else (cell[0], cell[1])   # lone specks left between the letters: drop them
                for sx, cell in enumerate(cells)]

    def _over_smoke(self, label: list, r: int, clear: Set[tuple[int, int]] = frozenset(), lead: int = 0) -> list:
        """The label line (row r) as (char, style) cells: clean from the first word to the last, smoke only past them."""
        width = self.size.width or 150
        plain = "".join(ch for ch, _ in label).ljust(width)
        words = [i for i, ch in enumerate(plain) if ch != " "]
        lo, hi = (words[0] - 1, words[-1] + 1) if words else (width, -1)
        smk = smoke_row(self, r)
        out = []
        for sx in range(width):
            if plain[sx] != " ":
                out.append(label[sx])
            elif smk is None or (r, sx - lead) in clear or lo <= sx <= hi:   # clean between the words
                out.append((" ", None))
            else:
                out.append(_smoke_cell(smk, sx))
        return out

    def _label(self, width: int, brand: bool = False) -> list:
        """The brand text when folded to a single line, as (char, style) cells; empty when the art is shown."""
        if not brand:
            return []
        st = Style(color=VER_COL, bold=True)
        return [(" ", None)] + [(ch, st) for ch in "AUTOGOD"]


_PIX: dict[int, list[str]] = {}
_PIX_STYLE: dict[tuple, Style] = {}


def _pix(art: dict) -> list[str]:
    """The art's pixel rows padded to its width, once per art."""
    got = _PIX.get(id(art))
    if got is None:
        got = _PIX[id(art)] = [r.ljust(art["cols"]) for r in art["pixels"]]
    return got


def _pix_style(fg: tuple, bg: tuple | None) -> Style:
    """One half-block's style, made once per colour pair (the shine only changes the few cells under it)."""
    st = _PIX_STYLE.get((fg, bg))
    if st is None:
        if len(_PIX_STYLE) > 8192:
            _PIX_STYLE.clear()
        st = _PIX_STYLE[(fg, bg)] = Style(color=_hex(fg), bgcolor=_hex(bg)) if bg else Style(color=_hex(fg))
    return st


def _strip(cells: list, width: int, base: Style) -> Strip:
    """(char, style or None) cells to a Strip of exactly width cells on the widget's base style, one segment per run
    of the same style."""
    segs: list[Segment] = []
    run: list[str] = []
    cur = None
    for ch, st in cells[:width]:
        if st is not cur and run:
            segs.append(Segment("".join(run), base + cur if cur else base))
            run = []
        cur = st
        run.append(ch)
    if run:
        segs.append(Segment("".join(run), base + cur if cur else base))
    n = min(len(cells), width)
    if n < width:
        segs.append(Segment(" " * (width - n), base))
    return Strip(segs, width)
