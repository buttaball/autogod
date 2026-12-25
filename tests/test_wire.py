"""ui/wire.py sends fewer bytes but must leave the screen exactly as Textual's own writers would: every cell the same
character, colours, attributes and link. Both writers' output is replayed through the same terminal model."""
import random
import re

from rich.cells import get_character_cell_size
from rich.console import Console
from rich.segment import Segment
from rich.style import Style
from textual._compositor import ChopsUpdate, LayoutUpdate
from textual.strip import Strip

from autogod_code.ui import wire

ATTR = {1: "bold", 2: "dim", 3: "italic", 4: "underline", 5: "blink", 7: "reverse", 8: "conceal", 9: "strike"}
TOKEN = re.compile(r"\x1b\[(\d+);(\d+)H|\x1b\[([0-9;]*)m|\x1b\]8;[^;]*;([^\x1b]*)\x1b\\|\n|.", re.S)
BROKEN = ("", None)      # what is left of a wide character after half of it is written over


class Term:
    """Just enough terminal: cursor moves, SGR colours and attributes, links, wide and combining characters."""

    def __init__(self, w: int = 90, h: int = 12) -> None:
        self.w, self.h = w, h
        self.cells: dict = {}
        self.x = self.y = 0
        self.fg = self.bg = self.link = None
        self.attrs: frozenset = frozenset()

    def sgr(self, body: str) -> None:
        p = [int(v) for v in body.split(";")] if body else [0]
        k = 0
        while k < len(p):
            c = p[k]
            if c == 0:
                self.fg = self.bg = None
                self.attrs = frozenset()
            elif c in ATTR:
                self.attrs = self.attrs | {ATTR[c]}
            elif c in (38, 48):
                v = tuple(p[k + 2:k + 5]) if p[k + 1] == 2 else ("i", p[k + 2])
                k += 4 if p[k + 1] == 2 else 2
                if c == 38:
                    self.fg = v
                else:
                    self.bg = v
            elif c == 39:
                self.fg = None
            elif c == 49:
                self.bg = None
            elif 30 <= c <= 37 or 90 <= c <= 97:
                self.fg = ("s", c)
            elif 40 <= c <= 47 or 100 <= c <= 107:
                self.bg = ("s", c)
            else:
                raise AssertionError(f"unexpected SGR {c}")
            k += 1

    def put(self, ch: str) -> None:
        w = get_character_cell_size(ch)
        c = self.cells
        if w == 0:
            prev = c.get((self.x - 1, self.y))
            if prev and prev != "tail" and prev != BROKEN:
                c[(self.x - 1, self.y)] = (prev[0] + ch,) + prev[1:]
            return
        x, y = self.x, self.y
        if c.get((x, y)) == "tail":
            c[(x - 1, y)] = BROKEN
        if w == 1 and c.get((x + 1, y)) == "tail":
            c[(x + 1, y)] = BROKEN
        if w == 2 and c.get((x + 1, y)) not in ("tail", None) and c.get((x + 2, y)) == "tail":
            c[(x + 2, y)] = BROKEN
        c[(x, y)] = (ch, self.fg, self.bg, self.attrs, self.link)
        if w == 2:
            c[(x + 1, y)] = "tail"
        self.x += w

    def feed(self, s: str) -> "Term":
        for m in TOKEN.finditer(s):
            t = m.group(0)
            if m.group(1):
                self.y, self.x = int(m.group(1)) - 1, int(m.group(2)) - 1
            elif m.group(3) is not None:
                self.sgr(m.group(3))
            elif t.startswith("\x1b]8;"):
                self.link = m.group(4) or None
            elif t == "\n":
                self.y += 1
                self.x = 0
            else:
                self.put(t)
        return self

    def state(self):
        return (self.fg, self.bg, self.attrs, self.link)


def _style(rnd: random.Random):
    if rnd.random() < 0.08:
        return None
    cols = [None, "#2e3136", "#2e3137", "#040506", "red", "bright_blue", "color(200)"]
    kw: dict = {"color": rnd.choice(cols), "bgcolor": rnd.choice(cols)}
    for a in ("bold", "dim", "italic", "reverse", "underline"):
        if rnd.random() < 0.15:
            kw[a] = rnd.choice([True, False])
    if rnd.random() < 0.03:
        kw["link"] = f"https://x.test/{rnd.randint(0, 3)}"
    return Style(**kw)


def test_rows_same_cells_fewer_bytes():
    wire.uninstall()
    original = Strip.render
    assert wire.install()
    try:
        rnd = random.Random(1)
        for system in ("truecolor", "256", "standard"):
            con = Console(color_system=system, force_terminal=True)
            pool = [_style(rnd) for _ in range(40)]      # fresh styles: Rich caches codes on the style per system
            old_bytes = new_bytes = 0
            for _ in range(1500):
                segs = [Segment(rnd.choice("ab $:+ ~") * rnd.randint(0, 3), rnd.choice(pool))
                        for _ in range(rnd.randint(1, 40))]
                a, b = original(Strip(segs), con), Strip.render(Strip(segs), con)
                ta, tb = Term().feed(a), Term().feed(b)
                assert ta.cells == tb.cells, (system, a, b)
                assert tb.state() == (None, None, frozenset(), None), (system, b)
                old_bytes += len(a)
                new_bytes += len(b)
            assert new_bytes < old_bytes * 0.8, system
    finally:
        wire.uninstall()


def _strip(rnd: random.Random, pool, width: int) -> Strip:
    segs, n = [], 0
    while n < width:
        r = rnd.random()
        text = "漢" if r < 0.04 else "🙂" if r < 0.06 else "e\u0301" if r < 0.08 else rnd.choice("ab :+~")
        w = sum(get_character_cell_size(c) for c in text)
        if n + w > width:
            text, w = " ", 1
        segs.append(Segment(text, rnd.choice(pool)))
        n += w
    return Strip(segs, n)


_SEEN: list = []


def _chops(rnd: random.Random, pool, W: int, H: int) -> ChopsUpdate:
    chops, ends, spans = [{} for _ in range(H)], [[] for _ in range(H)], []
    for y in sorted(rnd.sample(range(H), rnd.randint(1, H))):
        x = 0
        while x < W - 1 and rnd.random() < 0.9:
            x0 = x + rnd.randint(0, 6)
            reuse = [st for st in _SEEN if x0 + st.cell_length <= W] if rnd.random() < 0.6 else []
            if reuse:                                    # the same Strip object again (at the same spot or not):
                chops[y][x0] = rnd.choice(reuse)         # what Textual and the smoke do frame after frame
            else:
                width = rnd.randint(1, 30)
                if x0 + width > W:
                    break
                chops[y][x0] = _strip(rnd, pool, width)
                _SEEN.append(chops[y][x0])
                del _SEEN[:-40]
            x = x0 + chops[y][x0].cell_length
            ends[y].append(x)
        if chops[y]:
            spans.append((y, rnd.randint(0, 5), W - rnd.randint(0, 5)))
    if not spans:
        chops[0][0] = _strip(rnd, pool, 10)
        ends[0].append(10)
        spans.append((0, 0, W))
    return ChopsUpdate(chops, spans, ends)


def test_updates_same_screen_fewer_bytes():
    """A long run of partial and full redraws: after every one, the screen the shadow writer leaves is the screen
    Textual's writer leaves. Palettes are small so most cells repeat frame to frame, as the smoke does."""
    from textual.geometry import Region
    wire.uninstall()
    old_chops, old_layout = ChopsUpdate.render_segments, LayoutUpdate.render_segments
    con = Console(color_system="truecolor", force_terminal=True)
    rnd = random.Random(7)
    W, H = 90, 12
    pool = [_style(rnd) for _ in range(6)]
    updates = []
    for i in range(1200):
        if i % 150 == 0:
            updates.append(LayoutUpdate([[_strip(rnd, pool, W)] for _ in range(H)], Region(0, 0, W, H)))
        else:
            updates.append(_chops(rnd, pool, W, H))
    want, old_bytes = Term(W, H), 0
    screens = []
    for u in updates:
        out = (old_layout if isinstance(u, LayoutUpdate) else old_chops)(u, con)
        old_bytes += len(out)
        screens.append(dict(want.feed(out).cells))
    assert wire.install()
    try:
        wire.SHADOW.reset()
        got, new_bytes = Term(W, H), 0
        for i, u in enumerate(updates):
            out = u.render_segments(con)
            new_bytes += len(out)
            assert got.feed(out).cells == screens[i], f"screen differs after update {i}"
            assert got.state() == (None, None, frozenset(), None), f"frame {i} left colours on"
        assert new_bytes < old_bytes      # random cells rarely repeat; the live smoke saves far more
    finally:
        wire.uninstall()
