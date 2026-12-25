"""The new-chat tendrils: smoke that rises from the window floor up the right edge of the chat column,
behind the input bar while the conversation is empty. It makes a new chat look different from a running one.

How it draws: not a widget. apply() is a step of wallpaper.smoke_field(), so it lays the tendrils onto the very
(chars, grays) field the side smoke is made of: a tendril cell wins only where its density beats the normal smoke
character already in that cell. Everything after it in the pipeline (the reactions: heat, gust, typing; the
twinkling stars) therefore sees the tendrils as ordinary smoke, and a lit star is never painted over.

Pinned canvas: the layer is built ONCE as a fixed canvas (CANVAS_W x CANVAS_H cells) pinned to the BOTTOM RIGHT of
the chat column: the last canvas row is the window's bottom row, the last canvas column is the column's right
edge. Tendril paths, the flow field and the bar curls are all in canvas coordinates relative to that spot, so they
never depend on the window size. Any window size is just an offset into the canvas (instant, never a rebuild, never
a gap). The bar tendrils fade out over the first LEFT_FADE columns of the chat column (no hard cut where the window
ends). The smoke frame is the app's own (smoke.get_frame(), advanced by wallpaper.smoke_tick), so the tendrils and
the normal smoke move together; they show at every window size.

Build and cache: the paths take about a second to make, so the finished density frames are kept in
~/.autogod/cache (the way smoke.py does it, keyed on a hash of this file and smoke.py); a start with a cache file
loads them in a few ms. Either way it happens in a thread and nothing waits for it: until it is ready the tendrils are
simply not drawn, then they fade in.

Fade: STATE["fade"] runs 0..1 on a Motion job ("tendril-fade", about half a second). The first message fades them
out and a new chat brings them back the same way.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

import numpy as np

from . import smoke
from .smoke import LEVELS, RAMP

# ---- knobs (the mock's, same names) -----------------------------------------------------------------
SEED = 7
TENDRILS = 150               # how many smoke lines
LENGTH = (50, 170)           # steps per line (short, long)
DRIFT = (-0.25, -1.0)        # where the smoke goes: up, leaning left (x, y)
CURL = 2.4                   # how much the lines swirl
PUFF = 22                    # steps between puffs travelling up a line
PUFF_DEPTH = 0.6             # 0 = no puffs, 1 = lines fully break up between puffs
SWAY = 1.6                   # columns the top of a line swings over one loop
BAR_BUNDLES = 6              # tendril bundles that pour in from the right and run left along the chat bar
BAR_LINES = 7                # thin lines per bundle
BAR_SPEED = 0.8              # columns per step along the bar
BAR_SINK = 0.06              # how fast they settle onto the bar's top edge
BAR_WEIGHT = 0.042           # density of a bar line
BAR_CURLS = [(0.42, -8, 1.6), (0.80, -5, -1.2)]   # little vortices: (share of chat width, rows above bar, spin)
# where the plumes start, in canvas cells (tuned by eye; they stay exactly as they were so the smoke looks the same)
ORIGIN = (282, 78)           # left column, top row of the block the rising plumes start in
BAR_STARTS = [(5, 11), (4, 20), (2, 28), (5, 13), (6, 24), (1, 30)]   # where the bar bundles start, from ORIGIN
FADE_SECS = 0.5              # fade in or out
LEFT_FADE = 12               # columns over which the bar tendrils fade in from the chat column's left side
CANVAS_W, CANVAS_H = 330, 110    # columns, rows (the last row is the window floor, behind the chat bar)
REF_W = 220                  # the width the bar vortices' spacing was tuned at (they sit this far from the right edge)

LV = np.asarray(LEVELS, dtype=float)
BASE = np.r_[0.0, LV + 0.01]                         # density of a normal smoke character, by ramp index (0 = blank)
_RAMP_B = np.frombuffer((" " + RAMP).encode("ascii"), np.uint8)
_RAMP_AT = np.zeros(256, np.intp)
_RAMP_AT[_RAMP_B] = np.arange(len(_RAMP_B))

STATE: dict = {"fade": 0.0, "target": 0.0}
_LAYER: Layer | None = None        # the finished canvas
_BUILDING: list = []                 # the one build
_OUT: dict = {}                      # (id of the base chars, fade step, bar row) -> (base chars, field with the tendrils on)
INFO: dict = {"secs": None, "cached": None}      # how the layer was made last: seconds, and from the cache or not


def _ss(a, b, x):
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


class Layer:
    """All the tendrils on one fixed canvas: density per smoke frame, shape (frames, rows, columns)."""

    def __init__(self, dens: np.ndarray | None = None) -> None:
        self.lw, self.ch = CANVAS_W, CANVAS_H
        self.n = int(getattr(smoke, "N_FRAMES", 36))
        self.dens = self._make() if dens is None else dens
        self.peak = self.dens.max(axis=0)              # where a tendril ever shows, over all frames (before the fade)

    def _make(self) -> np.ndarray:
        lw, ch, ground = self.lw, self.ch, self.ch
        rng = np.random.default_rng(SEED)
        ax0, ay0 = ORIGIN
        # ---- tendril paths (fixed); each frame moves puffs along them and sways the tops ----
        yy, xx = np.mgrid[0:ch, 0:lw].astype(float)
        psi = smoke._fbm(xx * 0.035, yy * 0.07, SEED + 3, 5)
        gy, gx = np.gradient(psi)
        vx, vy = gy * 2 * CURL * 10, -gx * CURL * 10
        P = []                                             # x, y, weight, spread, step, line phase, share along
        for _ in range(TENDRILS):
            side = rng.random()
            if side < 0.45:
                x, y = rng.uniform(ax0 - 20, lw), rng.uniform(ch - 6, ch)
            elif side < 0.62:
                x, y = rng.uniform(lw - 10, lw), rng.uniform(ay0, ch)
            else:
                x, y = rng.uniform(ax0, lw), rng.uniform(ay0, ch)
            n, w0, ph = int(rng.uniform(*LENGTH)), rng.uniform(0.5, 1.0), rng.uniform(0, 2 * np.pi)
            for t in range(n):
                xi, yi = int(x), int(y)
                if not (0 <= xi < lw and 0 <= yi < ch):
                    break
                f = t / n
                P.append((x, y, w0 * min(1.0, t / 6) * (1 - f) ** 1.3 * 0.045, 0.35 + 1.3 * f, t, ph, f))
                jit = rng.normal(0, 0.15, 2)
                x += (DRIFT[0] * 2 + vx[yi, xi]) * 0.5 + jit[0]
                y += (DRIFT[1] + vy[yi, xi]) * 0.25 + jit[1]
        # along the chat bar: bundles come in from the right, sink onto the bar and run left with two curls
        for b in range(BAR_BUNDLES):
            sx0, sy0 = ax0 + BAR_STARTS[b % len(BAR_STARTS)][0], ay0 + BAR_STARTS[b % len(BAR_STARTS)][1]
            ph = rng.uniform(0, 2 * np.pi)
            for _ in range(BAR_LINES):
                x, y = sx0 + rng.normal(0, 1.0), sy0 + rng.normal(0, 0.6)
                n, w0 = int(rng.uniform(200, 280)), rng.uniform(0.6, 1.0)
                lph = ph + rng.normal(0, 0.4)
                for t in range(n):
                    xi, yi = int(x), int(y)
                    if not (0 <= xi < lw and 0 <= yi < ch):
                        break
                    f = t / n
                    P.append((x, y, w0 * min(1.0, t / 5) * (1 - f) ** 0.6 * BAR_WEIGHT, 0.3 + 1.1 * f, t, lph, f * 0.5))
                    ty = ground - 1.6 + 0.7 * np.sin(x * 0.07 + lph)      # the bar's top edge, a little uneven
                    ux, uy = -BAR_SPEED, float(np.clip(BAR_SINK * (ty - y), -0.35, 0.35))
                    for cxr, cyo, spin in BAR_CURLS:
                        ddx, ddy = (x - (lw - (1 - cxr) * REF_W)) / 2.0, y - (ground + cyo)
                        r2 = ddx * ddx + ddy * ddy + 1.0
                        pull = spin * np.exp(-r2 / 30.0) * 3.0 / np.sqrt(r2)
                        ux += -ddy * pull * 2.0
                        uy += ddx * pull
                    x += ux + 0.4 * vx[yi, xi] * 0.5 + rng.normal(0, 0.08)
                    y = min(ground - 1.0, y + uy + 0.4 * vy[yi, xi] * 0.25 + rng.normal(0, 0.05))
        if not P:
            return np.zeros((self.n, ch, lw), np.float32)
        points = np.array(P)
        return np.stack([self._density(points, f) for f in range(self.n)])

    def _density(self, P, frame) -> np.ndarray:
        """Tendril density at one smoke frame: puffs travel up each line and the tops sway."""
        ch, lw, n = self.ch, self.lw, self.n
        k = frame / n
        puff = 1 - PUFF_DEPTH * (0.5 - 0.5 * np.sin(2 * np.pi * (P[:, 4] / PUFF - k) + P[:, 5]))
        x = P[:, 0] + SWAY * P[:, 6] * np.sin(2 * np.pi * k + P[:, 5] + P[:, 4] * 0.04)
        X0, Y0 = x.astype(int), P[:, 1].astype(int)
        w, sp = P[:, 2] * puff, P[:, 3]
        dens = np.zeros((ch, lw))
        for oy in (-1, 0, 1):
            for ox in range(-2, 3):
                X, Y = X0 + ox, Y0 + oy
                m = (X >= 0) & (lw > X) & (Y >= 0) & (ch > Y)
                np.add.at(dens, (Y[m], X[m]), (w * np.exp(-((ox / 2) ** 2 + oy ** 2) / sp ** 2))[m])
        return ((1 - np.exp(-dens * 1.3)) * LEVELS[-1] * 1.15).astype(np.float32)


# ---- disk cache (the way smoke.py does it) ------------------------------------------------------------
_TAG: str | None = None


def _src_tag() -> str:
    """Short hash of this file's text (line endings ignored), smoke.py's tag (its _fbm makes the flow field) and the
    numpy version: edit either file and the old cache files stop matching. "" when there is no disk cache."""
    global _TAG
    if _TAG is None:
        try:
            h = hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
            h.update(getattr(smoke, "_src_tag", lambda: "")().encode())
            h.update(np.__version__.encode())
            _TAG = h.hexdigest()[:12]
        except OSError:
            _TAG = ""
    return _TAG


def _cache_file() -> Path | None:
    """~/.autogod/cache/tendrils-<hash>.npy (AUTOGOD_HOME moves ~/.autogod)."""
    try:
        home = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod"))
    except RuntimeError:
        return None
    tag = _src_tag()
    return home / "cache" / f"tendrils-{tag}.npy" if tag else None


def _load() -> np.ndarray | None:
    """The density frames from the disk cache (a few ms), or None: no file, an old layout, a damaged file."""
    path = _cache_file()
    if path is None:
        return None
    try:
        d = np.load(path, allow_pickle=False)
        if d.dtype != np.float32 or d.shape != (int(getattr(smoke, "N_FRAMES", 36)), CANVAS_H, CANVAS_W):
            return None
        return d
    except Exception as e:
        smoke.oops("tendrils cache load", e)
        return None


def _save(dens: np.ndarray) -> None:
    """Write the cache file atomically (temp file, then rename), so two app windows can't corrupt it; best effort."""
    path = _cache_file()
    if path is None:
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        os.makedirs(path.parent, mode=0o700, exist_ok=True)
        with open(tmp, "wb") as fh:
            np.save(fh, dens, allow_pickle=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:                                        # read-only home, full disk, a window holding the file
        try:
            tmp.unlink()
        except OSError:
            pass
        return
    try:                                                     # other versions' files are dead weight now
        for p in path.parent.glob("tendrils-*.npy"):        # other versions' files, once a week old (see smoke.py)
            if p.name != path.name and time.time() - p.stat().st_mtime > smoke.STALE_SECS:
                p.unlink()
        for p in path.parent.glob(".tendrils-*.tmp"):
            if time.time() - p.stat().st_mtime > 3600:       # left by a window that died mid-write
                p.unlink()
    except OSError:
        pass


# ---- compositing -----------------------------------------------------------------------------------------
def active() -> bool:
    """True while the tendrils are built and not faded out: smoke_field then calls apply()."""
    return _LAYER is not None and STATE["fade"] > 0.004


def _geo(w: int, h: int, bar: int):
    """Where the field sits on the canvas: (field rows, field columns, canvas row offset, canvas column offset), or
    None when they do not overlap. canvas row = field row + roff, canvas col = field col + coff."""
    roff, coff = CANVAS_H - bar, CANVAS_W - w
    y0, y1 = max(0, -roff), min(h, CANVAS_H - roff)
    x0, x1 = max(0, -coff), min(w, CANVAS_W - coff)
    if y0 >= y1 or x0 >= x1:
        return None
    return y0, y1, x0, x1, roff, coff


def _left(x0: int, x1: int, sb: int) -> np.ndarray:
    """1 well inside the chat bar, 0 at its left end (half a band in: smoke.bar_cols): the bar tendrils die out softly."""
    return _ss(0.0, 1.0, np.clip((np.arange(x0, x1) - sb // 2) / LEFT_FADE, 0.0, 1.0))


def apply(field, w: int, h: int, bar: int, sb: int):
    """The field (chars, grays) with the tendrils laid on it, or the field itself while they are faded out or not
    built yet. w x h is the field's size, bar the row of the chat bar's top edge, sb the side band's width."""
    lay = _LAYER
    if lay is None or STATE["fade"] <= 0.004:
        return field
    fq = max(0, min(10, round(STATE["fade"] * 10)))
    chars, grays = field
    hit = _OUT.get((id(chars), fq, bar))
    if hit is not None and hit[0] is chars:
        return hit[1]
    out = field
    g = _geo(w, h, bar)
    if g is not None:
        y0, y1, x0, x1, roff, coff = g
        t = lay.dens[smoke.get_frame() % lay.n, y0 + roff:y1 + roff, x0 + coff:x1 + coff] * (fq / 10.0) * _left(x0, x1, sb)
        C = np.frombuffer("".join(chars).encode("ascii", "replace"), np.uint8).reshape(h, w)
        b = BASE[_RAMP_AT[C[y0:y1, x0:x1]]]                    # the density of what is there now
        v = np.maximum(b, t)
        ys, xs = np.nonzero((t > b) & (v >= LV[0]))            # a tendril cell wins only where it beats the smoke
        if ys.size:
            C, G = C.copy(), np.frombuffer(b"".join(grays), np.uint8).reshape(h, w).copy()
            vv = v[ys, xs]
            G[y0 + ys, x0 + xs] = (26 + (104 - 26) * np.minimum(1.0, vv / LV[-1])).astype(np.uint8)
            C[y0 + ys, x0 + xs] = _RAMP_B[np.maximum(0, np.searchsorted(LV, vv) - 1) + 1]
            out = ([r.tobytes().decode("ascii") for r in C], [r.tobytes() for r in G])
    if len(_OUT) > 6:
        _OUT.clear()
    _OUT[(id(chars), fq, bar)] = (chars, out)
    return out


_BLANK: dict = {}                    # (w, h) -> an empty field, kept so apply() can cache on it


def behind(w: int, h: int, sb: int):
    """The tendrils alone on an empty w x h field (chars, grays), for what draws smoke behind the chat bar; None while
    they are faded out or not built. The canvas floor is the window floor, so this runs down to the last row."""
    if not active():
        return None
    f = _BLANK.get((w, h))
    if f is None:
        if len(_BLANK) > 4:
            _BLANK.clear()
        f = _BLANK[(w, h)] = ([" " * w] * h, [bytes(w)] * h)
    return apply(f, w, h, h, sb)


def cells(w: int, h: int, bar: int, sb: int, x0: int, y0: int, x1: int, y1: int) -> bool | None:
    """Does a tendril ever show inside this rectangle of the field (columns x0..x1-1, rows y0..y1-1), at any smoke
    frame? None while the tendrils are not built (nothing is known yet)."""
    lay = _LAYER
    if lay is None:
        return None
    g = _geo(w, h, bar)
    if g is None:
        return False
    gy0, gy1, gx0, gx1, roff, coff = g
    ya, yb, xa, xb = max(y0, gy0), min(y1, gy1), max(x0, gx0), min(x1, gx1)
    if ya >= yb or xa >= xb:
        return False
    t = lay.peak[ya + roff:yb + roff, xa + coff:xb + coff] * _left(xa, xb, sb)
    return bool((t >= LV[0]).any())


def top_row(w: int, h: int, bar: int, sb: int, x0: int, x1: int, from_row: int = 0) -> int | None:
    """The highest field row (not above from_row) a tendril ever reaches within columns x0..x1-1: None when there is
    none there, or they are not built yet."""
    lay = _LAYER
    if lay is None:
        return None
    g = _geo(w, h, bar)
    if g is None:
        return None
    gy0, gy1, gx0, gx1, roff, coff = g
    gy0, xa, xb = max(gy0, from_row), max(x0, gx0), min(x1, gx1)
    if xa >= xb or gy0 >= gy1:
        return None
    rows = np.flatnonzero(((lay.peak[gy0 + roff:gy1 + roff, xa + coff:xb + coff] * _left(xa, xb, sb)) >= LV[0]).any(axis=1))
    return int(gy0 + rows[0]) if rows.size else None


# ---- the app's side ----------------------------------------------------------------------------------------
def ready() -> bool:
    return _LAYER is not None


def _refresh() -> None:
    from . import wallpaper
    wallpaper._refresh_all()


def start(app) -> None:
    """Make the canvas once, in a thread: from the disk cache when there is one, else built (and then cached). A
    failure just leaves the normal smoke. Nothing waits for it."""
    if _LAYER is not None or _BUILDING:
        return
    _BUILDING.append(1)

    def work():
        t0 = time.perf_counter()
        lay, cached = None, False
        try:
            dens = _load()
            cached = dens is not None
            lay = Layer(dens)                          # builds them when there was no cache file
        except Exception as e:
            smoke.oops("tendrils build", e)
            lay = None
        INFO["secs"] = time.perf_counter() - t0
        _publish(app, lay, cached)
        if lay is not None and not cached:
            _save(lay.dens)

    threading.Thread(target=work, daemon=True, name="tendrils-build").start()


def _publish(app, lay: Layer | None, cached: bool) -> None:
    def done():
        global _LAYER
        _BUILDING.clear()
        if lay is not None:
            _LAYER = lay
            INFO["cached"] = cached
        _refresh()
        try:
            welcome = app.query_one("#welcome")        # the welcome checks the room around the tendrils
            if welcome.display:
                welcome.fit()
        except Exception:
            pass
    if not app.is_running:      # they quit while the build ran: nothing to draw on, and call_from_thread on a closed
        _BUILDING.clear()       # loop leaves a coroutine nobody awaits (a warning at exit)
        return
    try:
        app.call_from_thread(done)
    except Exception as e:
        smoke.oops("tendrils publish", e)
        _BUILDING.clear()


def _fader(app):
    from .ui.motion import FPS
    step_by = 1.0 / (FADE_SECS * FPS)

    def step(_frame):
        want = STATE["target"]
        if want > STATE["fade"] and not ready():
            return True                                            # wait for the build, then fade in
        if app.motion.tier == "off":
            STATE["fade"] = want
        else:
            d = want - STATE["fade"]
            STATE["fade"] += max(-step_by, min(step_by, d))
        _refresh()
        return abs(STATE["fade"] - want) > 1e-3
    return step


def sync(app, fresh: bool) -> None:
    """Called by the app whenever the new-chat state may have changed: fresh = the conversation has no messages.
    Starts the canvas build (once) and fades the tendrils toward on (fresh) or off."""
    STATE["target"] = 1.0 if fresh else 0.0
    start(app)
    if abs(STATE["fade"] - STATE["target"]) > 1e-3:
        app.motion.add("tendril-fade", _fader(app))
