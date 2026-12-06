"""Haze: the smoke runs on into a page instead of stopping at a black box (Jack, 2026-11-12: "smoothly join at the
edges ... fade and get darker so the text pops out").

A Haze widget shows the smoke in the blank runs of its own lines (the Glass rule: runs of 3+, never right next to text),
dimmed by how far inside the page the cell is: full at the page's side edges, fading over EDGE columns down to the
widget's HAZE share, and half that again within NEAR cells of text. Every container and text widget of the page mixes
it in, so the pieces line up into one picture, the same field the chat and the bands sample."""
from __future__ import annotations

from rich.segment import Segment
from rich.style import Style
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.strip import Strip
from textual.widgets import Static

from ..wallpaper import _blank_fill, _cells, dark, pulse_step, smoke_row, smoke_style

EDGE = 10          # columns over which the smoke fades from full (the page's side edge) to the inside share
NEAR = 3           # cells next to text get half the share again, so words sit on darker smoke
FLOOR = 7          # grays darker than this draw nothing (the smoke's own black)
CACHE = 4000       # lines kept per widget
TICK_S = 1 / 6     # how often the page redraws its haze while the smoke moves


def shown(widget) -> bool:
    """False while the widget or a box it sits in is hidden: a Control Center tab kept built but not showing. Its
    once-a-second polls skip then, so a hidden tab costs nothing."""
    return all(getattr(n, "display", True) for n in widget.ancestors_with_self)


def _page(widget):
    node = widget
    while node is not None:
        if getattr(node, "HAZE_PAGE", False):
            return node
        node = node.parent
    return None


def _page_region(widget):
    page = _page(widget)
    return page.region if page is not None else None


class Haze:
    """Mixin, first in the bases. HAZE = how much of the smoke is left deep inside the page (0 none, 1 all)."""

    HAZE = 0.3

    def haze_state(self):
        """What else the widget's own line depends on (a widget that draws from its own state adds it here)."""
        return None

    def render_line(self, y: int) -> Strip:
        host = _page(self)
        if host is not None and getattr(host, "_sliding", False):
            # mid-slide: the plain line. Working out where the smoke goes for every row the slide reveals made its
            # frames slow; what is under the smoke redraws with it once it has stopped
            return super().render_line(y)  # type: ignore[misc]
        row = smoke_row(self, y)
        page = host.region if host is not None else None
        # The widget's own line and where the smoke may go in it only change with its content, size, look or place;
        # every haze tick refreshes the widget, so both come from here and only the smoke is stamped each tick.
        key = (y, self.size, id(getattr(self, "content", None)), self.mouse_hover, self.has_focus,  # type: ignore[attr-defined]
               " ".join(self.classes), self.haze_state(), row and row[2], row and row[3],  # type: ignore[attr-defined]
               page and (page.x, page.width))
        plans = self.__dict__.setdefault("_haze_plans", {})
        plan = plans.get(key)
        if plan is None:
            if len(plans) >= CACHE:
                plans.clear()
            strip = super().render_line(y)  # type: ignore[misc]
            w = self.content_region.width  # type: ignore[attr-defined]
            if row is not None and page is not None and strip.cell_length < w:   # a Static's line is only its text
                strip = strip.extend_cell_length(w, self.rich_style)  # type: ignore[attr-defined]
            plan = plans[key] = (strip, self._plan(strip, row[3], page) if row is not None and page is not None else ())
        strip, spots = plan
        if not spots:
            return strip
        return self._stamp(strip, spots, row[0], row[1], row[2], row[3])

    def _plan(self, strip: Strip, sx0: int, page) -> tuple:
        """The cells that may show smoke: (x, share of the smoke's gray, the cell's own style)."""
        cells = _cells(strip)
        fill = _blank_fill(cells)
        n = len(cells)
        near = [False] * n                 # within NEAR of a cell that is not a backdrop blank
        last = -10**6
        for x in range(n):
            if not fill[x]:
                last = x
            near[x] = x - last <= NEAR
        last = 10**6
        for x in range(n - 1, -1, -1):
            if not fill[x]:
                last = x
            near[x] = near[x] or last - x <= NEAR
        right = page.x + page.width - 1
        # The line as pieces: a run of the widget's own segments (text, cut once here), or one cell that may show
        # smoke: (x, share of the smoke's gray, its style, the blank it is without smoke).
        pieces: list = []
        done = 0
        for x in range(n):
            if fill[x]:
                if x > done:
                    pieces.append(tuple(strip.crop(done, x)))
                sx = sx0 + x
                k = 1.0 - min(1.0, max(0, min(sx - page.x, right - sx)) / EDGE) * (1.0 - self.HAZE)
                style = cells[x][1] or Style()
                pieces.append((x, k * 0.5 if near[x] else k, style, Segment(" ", style)))
                done = x + 1
        if done < n:
            pieces.append(tuple(strip.crop(done, n)))
        return tuple(pieces) if done else ()

    def _stamp(self, strip: Strip, pieces: tuple, chars: str, grays, ax0: int, sx0: int) -> Strip:
        n = len(chars)
        out: list[Segment] = []
        mixed = self.__dict__.setdefault("_haze_styles", {})
        p = pulse_step()                      # the brain switch flash: part of the key, or a line keeps its flash
        for piece in pieces:                  # not `p`: that name is the flash step, and the loop used to overwrite it
            if len(piece) != 4 or not isinstance(piece[0], int):     # a run of the widget's own segments
                out.extend(piece)
                continue
            x, k, style, blank = piece
            ax = ax0 + x
            g = round(grays[ax] * k) if 0 <= ax < n and chars[ax] != " " else 0
            if g < FLOOR:
                out.append(blank)
                continue
            key = (style, g, p, dark())             # dark: an incognito chat's smoke (wallpaper.set_dark)
            st = mixed.get(key)
            if st is None:
                if len(mixed) >= CACHE:
                    mixed.clear()
                st = mixed[key] = style + smoke_style(g, sx0 + x, 0)
            out.append(Segment(chars[ax], st))
        return Strip(out, strip.cell_length)


def tick(root) -> None:
    """Redraw every Haze widget under root. The page calls this on its own clock (TICK_S), not on every smoke frame:
    a hundred widgets repainted at the smoke's rate cost most of a core, the haze at this rate a fraction."""
    for w in root.walk_children(with_self=True):
        if isinstance(w, Haze):
            w.refresh()


class HazeStatic(Haze, Static):
    pass


class HazeVertical(Haze, Vertical):
    pass


class HazeHorizontal(Haze, Horizontal):
    pass


class HazeScroll(Haze, VerticalScroll):
    """Scrolling slides the children but the smoke stays put on the screen: redraw them (wallpaper.refresh_inside)."""

    _settle = None

    def watch_scroll_y(self, old: float, new: float) -> None:
        """Mid-scroll the lines move as drawn (redrawing the haze of every row on every step made scrolling lag);
        once the scrolling has stopped for a moment, the smoke is redrawn where it now is."""
        super().watch_scroll_y(old, new)
        import time
        self.scrolled_at = time.monotonic()
        if self._settle is not None:
            self._settle.stop()
        self._settle = self.set_timer(0.12, lambda: tick(self))
