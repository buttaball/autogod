"""Fewer bytes to the terminal for the same picture.

Measured (200x50, effects full, idle): AUTOGOD sent ~1.4 MB a second. Two reasons, two fixes:

1. Every run of cells went out as reset + its full colours + text + reset, and the smoke gives nearly every cell its
   own gray, so one cell cost ~35 bytes. `_encode` says only what changed from the cell before it.
2. 86% of the cells Textual redrew each frame were already on the screen exactly like that (a smoke frame repaints
   whole widgets, most of which did not move). `Shadow` keeps what the terminal shows and sends only the cells that
   differ. Anything that could put the terminal out of step with it (a resize, a screen clear, the app suspended,
   an inline app, an error) drops it, and the next frame is drawn in full; every RESYNC seconds one is anyway.

Every cell ends up the same character, colours and attributes as before: tests/test_wire.py replays both writers
through a terminal model and compares the screens.

    wire.install()   once, before the app runs
"""
from __future__ import annotations

from rich.cells import get_character_cell_size

TAIL = object()          # the right half of a wide character
GAP = 0                  # unchanged cells between changes to resend instead of jumping over (measured: 0 beats 1
                         # and 3 on the smoke, whose cells each carry their own colour)
RESYNC = 2.0             # seconds between full redraws sent whole (self-heal)
CLEARS = ("\x1b[?1049h", "\x1b[?1049l", "\x1b[2J", "\x1bc")


def _encode(pairs, cs, strip_cls, state: list | None = None) -> str:
    """(text, style) runs as terminal output, each saying only what changed from the one before. Ends reset, or with
    `state` ([style, ansi] the terminal is in) starts from it and leaves it there: a frame's runs share colours across
    cursor jumps, and the frame resets once at its end (_end)."""
    out: list[str] = []
    put = out.append
    ansi_of = strip_cls.render_ansi
    cur, cur_ansi = state if state is not None else (None, "")     # what the terminal is in now (None: reset)
    for text, style in pairs:
        if not text:
            continue
        if style is None or style._link:
            if cur is not None:
                put("\x1b[0m")
                cur, cur_ansi = None, ""
            put(text if style is None else strip_cls.render_style(style, text, color_system=cs))
            continue
        if style is cur:
            put(text)
            continue
        ansi = style._ansi
        if ansi is None:
            ansi = ansi_of(style, cs)
        if ansi == cur_ansi:
            put(text)
        elif not ansi:
            put("\x1b[0m")
            put(text)
            cur, cur_ansi = None, ""
            continue
        elif (cur is not None and style._attributes & style._set_attributes == cur._attributes & cur._set_attributes
              and style._color is not None and style._bgcolor is not None):
            codes = []                                   # same attributes: send only the colour that changed
            if style._color != cur._color:
                codes.extend(style._color.downgrade(cs).get_ansi_codes())
            if style._bgcolor != cur._bgcolor:
                codes.extend(style._bgcolor.downgrade(cs).get_ansi_codes(False))
            put(f"\x1b[{';'.join(codes)}m{text}" if codes else text)
        elif cur is None:
            put(f"\x1b[{ansi}m{text}")
        else:
            put(f"\x1b[0m\x1b[{ansi}m{text}")
        cur, cur_ansi = style, ansi
    if state is not None:
        state[:] = [cur, cur_ansi]
    elif cur is not None:
        put("\x1b[0m")                                   # every run leaves the terminal reset, as before
    return "".join(out)


def _render(self, console) -> str:
    """Strip.render with _encode (used where a strip is written whole: full redraws)."""
    if self._render_cache is None:
        from rich.color import ColorSystem
        cs = console._color_system or ColorSystem.TRUECOLOR
        self._render_cache = _encode(((t, s) for t, s, _ in self._segments), cs, type(self))
    return self._render_cache


class Shadow:
    """What the terminal shows, cell by cell: (text, style), TAIL, or None (not known: always resend)."""

    def __init__(self) -> None:
        self.rows: dict[int, list] = {}
        self.size = None
        self.synced = 0.0
        self.sgr: list = [None, ""]  # colours the terminal is in mid-frame
        self.on = True

    def reset(self) -> None:
        self.rows.clear()

    def row(self, y: int, need: int) -> list:
        r = self.rows.get(y)
        if r is None:
            r = self.rows[y] = [None] * max(need, 1)
        elif len(r) < need:
            r.extend([None] * (need - len(r)))
        return r

    def piece(self, x: int, y: int, strip, cs, strip_cls, out: list) -> None:
        """Write strip at (x, y), only the cells that differ from what is there."""
        units = []                                      # [x, text, style, width]
        cx = x
        for text, style, control in strip._segments:
            if control:                                  # never in a compositor strip; if it is, send it whole
                self.rows.pop(y, None)
                if self.sgr[0] is not None:
                    out.append("\x1b[0m")
                out.append(f"\x1b[{y + 1};{x + 1}H")
                out.append(strip.render(_CONSOLE[0]))       # leaves the terminal reset
                self.sgr = [None, ""]
                return
            if text.isascii() and text.isprintable():
                for ch in text:
                    units.append([cx, ch, style, 1])
                    cx += 1
                continue
            for ch in text:
                w = get_character_cell_size(ch)
                if w == 0 and units:
                    units[-1][1] += ch                   # combining mark: rides with the cell before it
                    continue
                w = w or 1
                units.append([cx, ch, style, w])
                cx += w
        if not units:
            return
        row = self.row(y, cx + 1)
        runs: list[list] = []                            # runs of units to send
        run: list | None = None
        gap: list = []
        for u in units:
            ux, text, style, w = u
            old = row[ux]
            same = old is not None and old is not TAIL and old[0] == text and (old[1] is style or old[1] == style) \
                and (w == 1 or row[ux + 1] is TAIL) and (w == 2 or ux + 1 >= len(row) or row[ux + 1] is not TAIL)
            if same:
                if run is not None:
                    gap.append(u)
                    if len(gap) > GAP:
                        runs.append(run)
                        run, gap = None, []
                continue
            if run is None:
                run = [u]
            else:
                run.extend(gap)
                run.append(u)
            gap = []
        if run is not None:
            runs.append(run)
        for run in runs:
            out.append(f"\x1b[{y + 1};{run[0][0] + 1}H")
            out.append(_encode(((u[1], u[2]) for u in run), cs, strip_cls, self.sgr))
            for ux, text, style, w in run:
                if row[ux] is TAIL and ux > 0:
                    row[ux - 1] = None                   # wrote over the right half of a wide char: it is gone
                if w == 1 and ux + 1 < len(row) and row[ux + 1] is TAIL:
                    row[ux + 1] = None                   # a narrow char over a wide one: its right half is gone
                row[ux] = (text, style)
                if w == 2:
                    if ux + 2 < len(row) and row[ux + 1] is not TAIL and row[ux + 2] is TAIL:
                        row[ux + 2] = None               # covered the left half of the next wide char
                    row[ux + 1] = TAIL


SHADOW = Shadow()
_CONSOLE: list = [None]


def _end(out: list) -> str:
    """The frame's output, the terminal reset at the end of it (as Textual leaves it)."""
    if SHADOW.sgr[0] is not None:
        out.append("\x1b[0m")
    SHADOW.sgr = [None, ""]
    return "".join(out)


def _chops_segments(self, console) -> str:
    """ChopsUpdate.render_segments, sending only changed cells. Same walk as Textual's (8.2.8)."""
    if not SHADOW.on:
        return _ORIG["chops"](self, console)
    from rich.color import ColorSystem
    from textual.strip import Strip
    cs = console._color_system or ColorSystem.TRUECOLOR
    _CONSOLE[0] = console
    out: list[str] = []
    SHADOW.sgr = [None, ""]
    try:
        chops, chop_ends = self.chops, self.chop_ends
        for y, x1, x2 in self.spans:
            for end, (x, strip) in zip(chop_ends[y], chops[y].items()):
                if strip is None or x > x2 or end <= x1:
                    continue
                if not (x2 > x >= x1 and end <= x2):
                    strip = strip.crop(0, min(end, x2) - x)
                SHADOW.piece(x, y, strip, cs, Strip, out)
    except Exception:
        SHADOW.reset()                                   # out of step: draw this one the old way, in full
        return "\x1b[0m" + _ORIG["chops"](self, console)
    return _end(out)


def _layout_segments(self, console) -> str:
    """A full redraw. Textual does one whenever a widget the size of the screen is dirty (the smoke backdrop: ~10 a
    second), not because the terminal is out of step, so it is diffed like any other update. Every RESYNC seconds
    one is sent whole: anything that ever wrote to the terminal behind Textual's back is painted over by then."""
    import time
    now = time.monotonic()
    if now - SHADOW.synced >= RESYNC:
        SHADOW.reset()
        SHADOW.synced = now
    if not SHADOW.on:
        return _ORIG["layout"](self, console)
    from rich.color import ColorSystem
    from textual.strip import Strip
    cs = console._color_system or ColorSystem.TRUECOLOR
    _CONSOLE[0] = console
    out: list[str] = []
    SHADOW.sgr = [None, ""]
    try:
        for y, line in enumerate(self.strips, self.region.y):
            x = self.region.x
            for strip in line:
                SHADOW.piece(x, y, strip, cs, Strip, out)
                x += strip.cell_length
    except Exception:
        SHADOW.reset()
        return "\x1b[0m" + _ORIG["layout"](self, console)
    return _end(out)


def _display(self, screen, renderable) -> None:
    from textual._compositor import ChopsUpdate, LayoutUpdate
    driver = getattr(self, "_driver", None)
    SHADOW.on = driver is not None and not getattr(driver, "is_inline", False)
    size = tuple(self.size)
    if size != SHADOW.size or not isinstance(renderable, (ChopsUpdate, LayoutUpdate)):
        SHADOW.size = size                               # resized, or something drawn outside the compositor
        SHADOW.reset()
    return _ORIG["display"](self, screen, renderable)


def _divide(self, cuts):
    """Strip.divide, minus one cache entry: a cut at the strip's own end gives [self], and Textual caches that list
    on the strip itself, so the strip points at itself and only Python's full garbage pass can free it. The
    compositor does that to most strips every frame; with the smoke moving, the full passes came about once a
    second and froze the app for 40-220 ms each. Same answer, nothing cached."""
    cuts = list(cuts)
    n = self.cell_length
    if [c for c in cuts if c <= n] == [n]:                # the same test Textual makes before it caches [self]
        return [self]
    return _ORIG["divide"](self, cuts)


def _wrap_write(cls) -> None:
    orig = cls.write

    def write(self, data: str) -> None:
        if any(c in data for c in CLEARS):                # alt screen in or out, a clear: the shadow is stale
            SHADOW.reset()
        return orig(self, data)

    cls.write = write


_ORIG: dict = {}


def install() -> bool:
    """Swap in the cheaper writers. False (and nothing changed) if Textual's insides are not what this expects."""
    if _ORIG:
        return True
    try:
        from rich.style import Style
        from textual.app import App
        from textual.strip import Strip
        from textual._compositor import ChopsUpdate, LayoutUpdate
        s = Style(color="#010203", bgcolor="#040506", bold=True)
        for name in ("_attributes", "_set_attributes", "_color", "_bgcolor", "_link", "_ansi"):
            getattr(s, name)
        if not (hasattr(Strip, "render_ansi") and hasattr(Strip, "render_style") and hasattr(App, "_display")
                and hasattr(ChopsUpdate, "render_segments") and hasattr(LayoutUpdate, "render_segments")):
            return False
    except Exception:
        return False
    _ORIG.update(chops=ChopsUpdate.render_segments, layout=LayoutUpdate.render_segments, display=App._display,
                 strip=Strip.render, divide=Strip.divide)
    Strip.render = _render
    Strip.divide = _divide
    ChopsUpdate.render_segments = _chops_segments
    LayoutUpdate.render_segments = _layout_segments
    App._display = _display
    for mod, name in (("textual.drivers.linux_driver", "LinuxDriver"), ("textual.drivers.windows_driver", "WindowsDriver")):
        try:
            import importlib
            _wrap_write(getattr(importlib.import_module(mod), name))
        except Exception:
            pass
    return True


def uninstall() -> None:
    """Put Textual's own writers back (tests)."""
    if not _ORIG:
        return
    from textual.app import App
    from textual.strip import Strip
    from textual._compositor import ChopsUpdate, LayoutUpdate
    Strip.render = _ORIG["strip"]
    Strip.divide = _ORIG["divide"]
    ChopsUpdate.render_segments = _ORIG["chops"]
    LayoutUpdate.render_segments = _ORIG["layout"]
    App._display = _ORIG["display"]
    _ORIG.clear()
    SHADOW.reset()
