#!/usr/bin/python3
"""The /voice caption bar over the whole desktop.

Its own small process, run with the system python (python3-xlib, cairo, Pango): ui/capbar.py starts it with /voice and
writes one JSON line per word to its stdin; it ends when that pipe closes. Nothing is saved.
GNOME has no way for a Wayland program to float over the others, but an X11 window that no window manager handles
(override-redirect) is always drawn on top, full screen too. Its input shape is empty: every click goes through it."""
from __future__ import annotations

import json
import os
import select
import sys
import time

HOLD = 4.0            # seconds the last words stay before they fade
FADE = 0.35
LINES = 2             # rows of the answer; a longer sentence scrolls up
WIDTH = 0.46          # of the screen
GAP = 36              # logical px between the bar and the bottom edge
FRAME = 1 / 30


class Words:
    """What is on the bar: their last words, and the sentence being said up to the word being said. No drawing here."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.you, self.said, self.at, self.live = clock, "", "", None, False
        self.doing = ""                 # what the hands are at, in words: "Working: opened Settings"

    def take(self, m: dict) -> None:
        if m.get("hide"):
            self.at, self.live = None, False
            return
        if "you" in m:
            text = " ".join(str(m["you"]).split())
            if not text:
                return
            if text != self.you:
                self.you, self.said, self.doing = text, "", ""
        elif "doing" in m:
            self.doing = " ".join(str(m["doing"]).split())[:120]
            if not self.doing:
                return
        elif "said" in m:
            words, k = str(m["said"]).split(), int(m.get("k", -1))
            if not words or k < 0:
                return
            self.said = " ".join(words[:k + 1])
        else:
            return
        self.at = self.clock()

    def alpha(self) -> float:
        """How visible the bar is right now, 0 to 1."""
        if self.at is None:
            return 0.0
        left = self.at + HOLD + FADE - self.clock()
        return max(0.0, min(1.0, left / FADE))


class Marks:
    """What is marked on the screen: a ring round the thing being pressed, or a number on everything that can be."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.boxes, self.until, self.ring, self.new = clock, [], 0.0, True, False

    def take(self, m: dict) -> None:
        got = m.get("marks")
        if not isinstance(got, list):
            return
        self.boxes = [([int(v) for v in b[:4]], str(b[4])[:6] if len(b) > 4 else "") for b in got[:300] if len(b) >= 4]
        self.ring, self.new = bool(m.get("ring", True)), True
        self.until = self.clock() + min(60.0, float(m.get("secs", 0.7))) if self.boxes else 0.0

    def on(self) -> bool:
        return bool(self.boxes) and self.clock() < self.until


def main() -> int:
    import cairo
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
    from Xlib import X, display
    from Xlib.ext import randr, shape
    try:                                   # their words sit in this process: a crash report must not carry them
        with open("/proc/self/coredump_filter", "w") as f:
            f.write("0")
    except OSError:
        pass
    d = display.Display()
    scr = d.screen()
    k = scr.width_in_pixels / float(os.environ.get("AUTOGOD_BAR_LOGICAL_W") or scr.width_in_pixels)   # HiDPI: X px per logical px
    mon = (0, 0, scr.width_in_pixels, scr.height_in_pixels)
    try:
        out = randr.get_output_primary(scr.root).output
        info = randr.get_output_info(scr.root, out, X.CurrentTime)
        c = randr.get_crtc_info(scr.root, info.crtc, X.CurrentTime)
        mon = (c.x, c.y, c.width, c.height)
    except Exception:
        pass
    visual = next((v.visual_id for dep in scr.allowed_depths if dep.depth == 32 for v in dep.visuals
                   if v.visual_class == X.TrueColor), None)
    if visual is None:
        print("no see-through windows on this screen", file=sys.stderr)
        return 1
    w, h = int(mon[2] * WIDTH), int(128 * k)
    x, y = mon[0] + (mon[2] - w) // 2, mon[1] + mon[3] - h - int(GAP * k)
    win = scr.root.create_window(x, y, w, h, 0, 32, X.InputOutput, visual, override_redirect=True, background_pixel=0,
                                 border_pixel=0, colormap=scr.root.create_colormap(visual, X.AllocNone), event_mask=0)
    win.set_wm_name("AUTOGOD captions")
    win.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])       # clicks go through
    gc = win.create_gc()
    rows = max(1, (d.display.info.max_request_length * 4 - 64) // (w * 4))          # a picture is sent in slices

    def layout(cr, text: str, size: float, weight, lines: int):
        lay = PangoCairo.create_layout(cr)
        f = Pango.FontDescription("Inter Display, Inter, Adwaita Sans, Sans Italic")
        f.set_weight(weight)
        f.set_absolute_size(size * k * Pango.SCALE)
        lay.set_font_description(f)
        lay.set_width(int((w - 48 * k) * Pango.SCALE))
        lay.set_alignment(Pango.Alignment.CENTER)
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        lay.set_text(text, -1)
        while lay.get_line_count() > lines and " " in text:             # the newest words are the ones that matter
            line = lay.get_line_readonly(lay.get_line_count() - lines)
            text = text.encode()[line.start_index:].decode(errors="ignore")
            lay.set_text(text, -1)
        return lay

    def draw(words: Words, alpha: float) -> None:
        img = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(img)
        parts = []
        if words.you:
            parts.append((layout(cr, words.you, 15, Pango.Weight.NORMAL, 1), 0.66))
        if words.said:
            parts.append((layout(cr, words.said, 23, Pango.Weight.SEMIBOLD, LINES), 1.0))
        if words.doing:
            parts.append((layout(cr, words.doing, 16, Pango.Weight.SEMIBOLD, 1), 1.0))
        tall = sum(p.get_pixel_size()[1] for p, _ in parts) + 6 * k * (len(parts) - 1)
        wide = max(p.get_pixel_size()[0] for p, _ in parts) + 48 * k
        top = h - tall - 24 * k
        left = (w - wide) / 2
        cut = 12 * k                                                     # sharp cut corners, no curves
        for a, b in ((left + cut, top), (left + wide, top), (left + wide, h - cut), (left + wide - cut, h), (left, h), (left, top + cut)):
            cr.line_to(a, b)
        cr.close_path()
        cr.set_source_rgba(0.02, 0.02, 0.02, 0.93 * alpha)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.55 * alpha)
        cr.set_line_width(max(1.0, k))
        cr.stroke()
        at = top + 12 * k
        for lay, bright in parts:
            cr.set_source_rgba(1, 1, 1, bright * alpha)
            cr.move_to(24 * k, at)
            PangoCairo.show_layout(cr, lay)
            at += lay.get_pixel_size()[1] + 6 * k
        img.flush()
        data = bytes(img.get_data())
        for r in range(0, h, rows):
            n = min(rows, h - r)
            win.put_image(gc, 0, r, w, n, X.ZPixmap, 32, 0, data[r * w * 4:(r + n) * w * 4])
        d.flush()

    def mark(m: Marks):
        """The marks, on a window of their own just as big as they need. White on black, so no colour has to be told apart."""
        pad = int(26 * k)
        x0 = max(0, int(min(b[0] for b, _ in m.boxes) * k) - pad)
        y0 = max(0, int(min(b[1] for b, _ in m.boxes) * k) - pad)
        x1 = min(mon[2], int(max(b[0] + b[2] for b, _ in m.boxes) * k) + pad)
        y1 = min(mon[3], int(max(b[1] + b[3] for b, _ in m.boxes) * k) + pad)
        mw, mh = max(1, x1 - x0), max(1, y1 - y0)
        top = scr.root.create_window(mon[0] + x0, mon[1] + y0, mw, mh, 0, 32, X.InputOutput, visual, override_redirect=True,
                                     background_pixel=0, border_pixel=0, colormap=win.get_attributes().colormap, event_mask=0)
        top.set_wm_name("AUTOGOD marks")
        top.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
        img = cairo.ImageSurface(cairo.FORMAT_ARGB32, mw, mh)
        cr = cairo.Context(img)
        for (bx, by, bw, bh), label in m.boxes:
            left, high, wide, tall = bx * k - x0, by * k - y0, bw * k, bh * k
            if m.ring:
                g = 5 * k
                for size, shade in ((6 * k, 0), (2.5 * k, 1)):
                    cr.set_line_width(size)
                    cr.set_source_rgba(shade, shade, shade, 0.95)
                    cr.rectangle(left - g, high - g, wide + 2 * g, tall + 2 * g)
                    cr.stroke()
            if label:
                lay = PangoCairo.create_layout(cr)
                f = Pango.FontDescription("Inter Display, Inter, Adwaita Sans, Sans Bold Italic")
                f.set_absolute_size(12 * k * Pango.SCALE)
                lay.set_font_description(f)
                lay.set_text(label, -1)
                tw, th = lay.get_pixel_size()
                cr.rectangle(left, high, tw + 8 * k, th + 2 * k)
                cr.set_source_rgba(0, 0, 0, 0.95)
                cr.fill_preserve()
                cr.set_source_rgba(1, 1, 1, 0.95)
                cr.set_line_width(max(1.0, k))
                cr.stroke()
                cr.move_to(left + 4 * k, high + k)
                PangoCairo.show_layout(cr, lay)
        img.flush()
        data, gc2 = bytes(img.get_data()), top.create_gc()
        step = max(1, (d.display.info.max_request_length * 4 - 64) // (mw * 4))
        top.map()
        top.configure(stack_mode=X.Above)
        for r in range(0, mh, step):
            n = min(step, mh - r)
            top.put_image(gc2, 0, r, mw, n, X.ZPixmap, 32, 0, data[r * mw * 4:(r + n) * mw * 4])
        d.sync()
        return top

    marks, marked = Marks(), None
    words, shown, drawn, buf = Words(), False, None, b""
    fd = sys.stdin.fileno()
    while True:
        fading = shown and words.at is not None
        ready, _, _ = select.select([fd], [], [], FRAME if fading or marked is not None else None)
        if ready:
            got = os.read(fd, 65536)
            if not got:
                return 0
            buf += got
            *lines, buf = buf.split(b"\n")
            for ln in lines:
                try:
                    got = json.loads(ln)
                    words.take(got)
                    marks.take(got)
                except (ValueError, TypeError, AttributeError):
                    continue
        if marked is not None and (marks.new or not marks.on()):
            marked.destroy()
            d.flush()
            marked = None
        if marks.new and marks.on():
            marked = mark(marks)
        marks.new = False
        alpha = words.alpha()
        now = (words.you, words.said, words.doing, round(alpha, 2))
        if alpha <= 0 or not (words.you or words.said or words.doing):
            if shown:
                win.unmap()
                d.flush()
                shown, drawn = False, None
                words.you = words.said = words.doing = ""
                words.at = None
            continue
        if not shown:
            win.map()
            win.configure(stack_mode=X.Above)
            d.sync()
            shown = True
        if now != drawn:
            draw(words, alpha)
            drawn = now


if __name__ == "__main__":
    sys.exit(main())
