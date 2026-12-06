"""Smoke: one generated piece of art around the edges of the middle column (the one column).

Dark gray smoke made of $ % & * + ~ : . that fills the left, right and top edges right into the corners,
curls inward in big swirls, and sits behind the AUTOGOD logo. Nothing repeats. Two layers:
- body: domain-warped noise (swirls inside swirls) hugging the edges, never quite solid so its billows show
- plumes: bundles of thin lines started near the edges that ride a slow swirling flow (up the sides, in
  along the top, turning the corner), widening and fading as they go, fraying apart at the ends
Lit from the top left (brighter where the smoke faces the light), so it reads as volume, not a flat fill.

Each side is built once (numpy, about a second, in a thread), pinned to its own edge; any window size
just slides the two halves in and blends them across the middle (milliseconds), so resizing is instant
and both sides stay exactly the same; only the join behind the logo changes.
The built canvases are saved to ~/.autogod/cache (one file per band width, named after a hash of this file),
so every launch after the first loads them in a few milliseconds and the smoke is there on the first paint.
Preview without the app: python design/smoke_png.py W H TOP_ROWS out.png [SEED]
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

_logged: set[str] = set()


def oops(what: str, e: BaseException) -> None:
    """The smoke is decoration: a failure never stops the screen, but it is logged, once per kind (not a missing file)."""
    if not isinstance(e, FileNotFoundError) and what not in _logged:
        _logged.add(what)
        logging.getLogger("autogod.smoke").warning("%s failed: %s: %s", what, type(e).__name__, e)

SEED = 7
RAMP = ".,:;~+=*%&$"                                      # thin wisp -> thick smoke
LEVELS = np.array([0.13, 0.18, 0.23, 0.29, 0.35, 0.42, 0.49, 0.57, 0.65, 0.74, 0.83])
SX, SY = 3, 6           # samples per cell; a cell is about twice as tall as wide, so samples are square
GRAY_MIN, GRAY_MAX = 26, 104
SQUASH = (1.8, 2.4)    # left, right: how hard each side is pressed to its edge (Jack: barely under the text)
TOP = 16.0             # depth of the top band in units (the tallest logo and its label line)
EMAX, YMAX = 130, 120  # each side's canvas: columns in from its edge, rows down from the top
REACH = 1.6            # side bands: the smoke shows out to this many band widths at most (the canvases hold smoke to about 1.75 left, 1.5 right)
GAIN = 1.0          # density one flow line adds


def _ss(a, b, x):
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _perlin(x, y, seed):
    xi, yi = np.floor(x), np.floor(y)
    xf, yf = x - xi, y - yi
    xi, yi = xi.astype(np.int64), yi.astype(np.int64)

    def grad(ix, iy, dx, dy):
        h = (ix * 374761393 + iy * 668265263 + seed * 1442695041) & 0xFFFFFFFF
        h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
        h ^= h >> 16
        a = (h & 0xFFFF) * (2 * np.pi / 65536.0)
        return np.cos(a) * dx + np.sin(a) * dy

    u = xf * xf * xf * (xf * (xf * 6 - 15) + 10)
    v = yf * yf * yf * (yf * (yf * 6 - 15) + 10)
    n00, n10 = grad(xi, yi, xf, yf), grad(xi + 1, yi, xf - 1, yf)
    n01, n11 = grad(xi, yi + 1, xf, yf - 1), grad(xi + 1, yi + 1, xf - 1, yf - 1)
    a = n00 + u * (n10 - n00)
    return a + v * (n01 + u * (n11 - n01) - a)


def _fbm(x, y, seed, octaves=4):
    s, amp, f, norm = 0.0, 0.5, 1.0, 0.0
    for i in range(octaves):
        s = s + amp * _perlin(x * f, y * f, seed + i * 101)
        norm += amp
        amp *= 0.5
        f *= 2.03
    return s / norm


def _haze(e, y, seed, sb, tb):
    """The smoke's body: domain-warped noise (swirls inside swirls) hugging the edges, stretched along the
    edge it climbs, never quite solid so its billows show. e = distance from that half's side edge,
    y = distance from the top, both in cell widths (a cell is 2 units tall)."""
    ns, nt = e / sb, y / tb
    n = np.minimum(ns, nt)
    ws = _ss(-0.25, 0.25, nt - ns)                 # 1 where the side edge is nearer than the top
    X = e * (0.04 + 0.06 * ws)
    Y = y * (0.10 - 0.06 * ws)
    qx, qy = _fbm(X, Y, seed), _fbm(X + 5.2, Y + 1.3, seed + 1)
    rx = _fbm(X + 3 * qx + 1.7, Y + 3 * qy + 9.2, seed + 2)
    ry = _fbm(X + 3 * qx + 8.3, Y + 3 * qy + 2.8, seed + 3)
    f = _fbm(X + 3 * rx, Y + 3 * ry, seed + 4)
    warp = 0.9 * _fbm(e * 0.05 + 11, y * 0.05 + 7, seed + 5, 3) + 0.7 * f
    body = 1 - _ss(0.05, 1.0, n + 2.0 * warp)
    tex = np.clip(0.7 + 2.6 * f, 0.1, 1.25)        # billows: lumps and dark gaps inside the body
    return np.clip(0.8 * body * (1 + (tex - 1) * _ss(0.0, 0.35, n)), 0, 1)


def _flow_dir(e, y, sb, tb):
    """Where the smoke drifts: up the sides, in along the top, turning the corner between them."""
    ws = _ss(-0.25, 0.25, y / tb - e / sb)           # 1 on the sides, 0 along the top
    return 0.45 * ws + 1.0 * (1 - ws), -1.0 * ws + 0.35 * (1 - ws)


# ---- cache: canvases built once per band width (in a thread), fields composed per size ------------
N_FRAMES = 36
WAVELENGTH = 24.0
SPEED = WAVELENGTH / N_FRAMES

RAMP_BYTES = np.frombuffer((" " + RAMP).encode("ascii"), dtype=np.uint8)

_frame: int = 0
_packs: dict[tuple, _Packed] = {}                  # (band width, SEED) -> both sides, every frame, ready to compose
_fields: dict[tuple, tuple[list[str], list[bytes]]] = {}
_pending: set[tuple] = set()                         # being loaded or built right now
_failed: set[tuple] = set()                          # a build raised; not retried, so a bug can't spin the CPU
_lock = threading.Lock()


def get_frame() -> int:
    return _frame


def set_frame(f: int) -> None:
    global _frame
    _frame = f % N_FRAMES


def advance_frame() -> int:
    global _frame
    _frame = (_frame + 1) % N_FRAMES
    return _frame


def _streams(seed, sb, tb, reach, hs):
    """Plumes for one half, in that half's coordinates: (e, y, radius, strength, step_idx, cluster_offset).
    Each plume is a bundle of thin lines started close together near an edge; they ride a slow
    swirling flow together, then fray apart into separate wisps, like real smoke."""
    rng = np.random.default_rng(seed)
    cs = [(rng.uniform(0.5, 3.0), y + rng.uniform(-3, 3)) for y in np.arange(4, hs + 10, 10)]      # sides
    cs += [(e + rng.uniform(-3, 3), rng.uniform(0.5, 3.0)) for e in np.arange(6, reach, 12)]       # top
    e0, y0, lengths, radii, clusters = [], [], [], [], []
    for c_idx, (ce, cy) in enumerate(cs):
        k, base = 10, rng.uniform(70, 135)
        e0 += list(ce + rng.normal(0, 0.5, k))
        y0 += list(cy + rng.normal(0, 0.7, k))
        lengths += list(base * rng.uniform(0.75, 1.15, k))
        radii += list(rng.uniform(0.35, 0.7, k))
        clusters += [c_idx] * k
    x, y, ln, r0 = (np.array(v, dtype=float) for v in (e0, y0, lengths, radii))
    cluster = np.array(clusters)

    c_rng = np.random.default_rng(seed + 42)
    cluster_offsets = c_rng.uniform(0, 2 * np.pi, len(cs))
    line_offsets = cluster_offsets[cluster]

    def nf(a, b):
        return _fbm(a * 0.042 + 20, b * 0.042 + 40, seed + 9, 2)

    xs, ys, rs, qs, step_idx, offsets = [], [], [], [], [], []
    for i in range(int(ln.max())):
        cx = (nf(x, y + 0.5) - nf(x, y - 0.5))       # curl of the noise: swirls without sources or sinks
        cy = -(nf(x + 0.5, y) - nf(x - 0.5, y))
        dx, dy = _flow_dir(x, y, sb, tb)
        vx, vy = dx * 0.5 + cx * 40, dy * 0.5 + cy * 40
        m = np.hypot(vx, vy) + 1e-9
        t = i / ln
        spread = 0.16 * np.clip(t, 0, 1)                # lines drift apart as the smoke spreads
        x = x + vx / m * 0.6 + rng.normal(0, 1, len(x)) * spread
        y = y + vy / m * 0.6 + rng.normal(0, 1, len(x)) * spread
        live = (t < 1) & (y > -2) & (x > -2)
        xs.append(x.copy())
        ys.append(y.copy())
        rs.append(np.where(live, r0 * (0.6 + 2.2 * np.clip(t, 0, 1)), 0.0))   # widens as it rises
        qs.append(np.where(live, np.clip(1 - t, 0, 1) ** 0.7 * 0.3 / r0, 0.0))   # and thins out
        step_idx.append(np.full(len(x), i))
        offsets.append(line_offsets)
    return (
        np.concatenate(xs),
        np.concatenate(ys),
        np.concatenate(rs),
        np.concatenate(qs),
        np.concatenate(step_idx),
        np.concatenate(offsets),
    )


def _build_side_all(side: int, sb: int, n_frames: int = N_FRAMES) -> tuple[np.ndarray, list[np.ndarray]]:
    """One side's smoke: builds both the static canvas and n_frames animated frames in one pass.
    Precomputes the geometry once so stamping all frames takes ~150 ms in background."""
    k, s = SQUASH[side], SEED + 1000 * side
    ne, ny = EMAX * SX, YMAX * SY
    es = (np.arange(ne) + 0.5) / SX
    ys = (np.arange(ny) + 0.5) * 2.0 / SY
    E, Y = np.meshgrid(es * k, ys)                     # pressed toward the edge by k
    side_w, top_h = 1.4 * sb + 2, TOP + 4               # only here can it show (compose fades the rest)
    vis = (side_w * k > E) | (top_h > Y)
    haze = np.zeros((ny, ne))
    haze[vis] = _haze(E[vis], Y[vis], s, sb * 0.5, TOP * 0.7)

    pe, py, pr, pq, pi, poff = _streams(s, sb, TOP, EMAX * k, YMAX * 2.0)
    near = (pe / k < side_w + 3) | (py < top_h + 3)
    px, py, pr, pq = pe[near] / k, py[near], pr[near], pq[near] * GAIN
    pi, poff = pi[near], poff[near]

    keep = (pr > 0.1) & (pq > 0.02)
    px, py, pr, pq, pi, poff = px[keep], py[keep], pr[keep], pq[keep], pi[keep], poff[keep]

    ci = np.round(py * SY / 2 - 0.5).astype(int)
    cj = np.round(px * SX - 0.5).astype(int)
    r = 8
    grids, parts, values = [], [], []
    for di in range(-r, r + 1):
        for dj in range(-r, r + 1):
            i, j = ci + di, cj + dj
            ok = (i >= 0) & (i < ny) & (j >= 0) & (j < ne)
            if not ok.any():
                continue
            d = np.hypot(((j[ok] + 0.5) / SX - px[ok]) * k, (i[ok] + 0.5) * 2 / SY - py[ok])
            v = np.clip(1 - d / pr[ok], 0, 1)
            hit = v > 0
            if hit.any():
                grids.append(i[ok][hit] * ne + j[ok][hit])
                parts.append(np.where(ok)[0][hit])
                values.append(v[hit])

    grid_idxs = np.concatenate(grids)
    part_idxs = np.concatenate(parts)
    weights = np.concatenate(values).astype(np.float32)

    # Only the cells a stamp touched change from frame to frame; everywhere else exp(-0) is exactly 1, so the value
    # is just the haze. That part is worked out once, and exp runs on the touched cells only. Same arithmetic,
    # same order of additions per cell, so every canvas is bit-for-bit what the all-cells version made.
    cells = np.flatnonzero(np.bincount(grid_idxs, minlength=ny * ne))         # touched cells, in grid order
    slot = np.zeros(ny * ne, np.intp)
    slot[cells] = np.arange(len(cells))
    slot = slot[grid_idxs]                                                    # each stamp entry's place in `cells`
    haze_c = haze.reshape(-1)[cells]
    untouched = (1 - (1 - haze)).astype(np.float32)

    def paint(w):
        acc = np.bincount(slot, weights=w, minlength=len(cells))
        canvas = untouched.copy()
        canvas.reshape(-1)[cells] = (1 - (1 - haze_c) * np.exp(-acc)).astype(np.float32)
        return canvas

    static_canvas = paint(weights * pq[part_idxs])             # the unmodulated art

    if n_frames <= 0:
        return static_canvas, []

    frames = []
    for f in range(n_frames):
        phase = 2 * np.pi * (pi - f * SPEED) / WAVELENGTH + poff
        mod = 1.0 + 0.40 * np.cos(phase) + 0.12 * np.cos(2 * phase + 0.7)
        frames.append(paint(weights * (pq * mod)[part_idxs]))

    return static_canvas, frames


def band_cols(w: int) -> int:
    """Columns of side smoke at this middle-column width; the chat is inset by a quarter of it (ui/app.py MiddleColumn)."""
    return 12 if w >= 100 else 8 if w >= 60 else 5


def bar_cols(w: int) -> int:
    """Columns the chat bar, its menu and the strip above it are inset by: half the band, so the bar sits over the
    smoke's inner edge; the chat is inset less and runs a little wider (never less than 2)."""
    return band_cols(w) // 2


def _canvas(side: int, sb: int) -> np.ndarray:
    """One side's static smoke canvas, pinned to its own edge."""
    return _build_side_all(side, sb, 0)[0]


def compose(w: int, h: int, top_rows: int, left: np.ndarray, right: np.ndarray, sb: int, turn: float = 0.0):
    """The smoke for a w x h middle column whose logo takes top_rows rows: (chars per row, gray per cell).
    Fast vectorized composition: the two halves are slid in from their edges and blended across the middle.
    turn (0..1, the frame's place in the loop) drifts the logo band's wisps round a small circle."""
    nx, ny = w * SX, h * SY
    W = float(w)

    def part(c, mirror):
        out = np.zeros((ny, nx), np.float32)
        hh, ww = min(ny, c.shape[0]), min(nx, c.shape[1])
        if mirror:
            out[:hh, nx - ww:] = c[:hh, :ww][:, ::-1]
        else:
            out[:hh, :ww] = c[:hh, :ww]
        return out

    xs = (np.arange(nx) + 0.5) / SX
    ys = ((np.arange(ny) + 0.5) * 2.0 / SY)[:, None]
    wl = 1 - _ss(W / 2 - 6, W / 2 + 6, xs)            # how much of each column is the left half
    d = part(left, False) * wl + part(right, True) * (1 - wl)
    # gone just past the chat's edge, and right under the logo. Beyond 1.35 bands, where the canvases still hold smoke,
    # it comes back and fades out for good at REACH bands (a plain reveal of what is already there: everything inside
    # 1.35 bands is exactly what it always was, because `show` is exactly 0 there)
    rr = np.minimum(xs, W - xs) / sb
    under = _ss(top_rows * 2.0 - 2.0, top_rows * 2.0 + 0.5, ys)
    far = _ss(1.0, 1.35, rr) * under
    show = _ss(1.35, 1.45, rr) * (1 - _ss(1.45, REACH, rr)) * under
    d = d * (1 - far + show)
    # wisps through the logo band, so no pocket of it sits empty (Jack, 2026-11-18: one under the right wings, where
    # the right canvas happens to thin out); thick smoke stays as it is, and they fade out where the chat starts
    nt = min(ny, int(top_rows * SY))
    if nt:
        a = 2 * np.pi * turn
        p = _fbm((xs + 3 * np.cos(a)) / 7, (ys[:nt] + 1.5 * np.sin(a)) / 3, SEED + 77, octaves=2)
        d[:nt] = np.maximum(d[:nt], np.clip(0.2 + 0.6 * p, 0, 0.5) * (1 - under[:nt]))
    gy, gx = np.gradient(d)
    shade = np.clip(1 + 0.9 * 3 * (0.6 * gx + 0.8 * gy), 0.55, 1.45)   # lit from the top left
    v = d.reshape(h, SY, w, SX).mean(axis=(1, 3))
    sh = shade.reshape(h, SY, w, SX).mean(axis=(1, 3))
    gray = np.clip(GRAY_MIN + 80 * v ** 0.85 * sh, GRAY_MIN, GRAY_MAX).astype(np.uint8)
    idx = np.searchsorted(LEVELS, v, side="right")
    char_bytes = RAMP_BYTES[idx]
    chars = [row.tobytes().decode("ascii") for row in char_bytes]
    return chars, [row.tobytes() for row in gray]


def build(w: int, h: int, top_rows: int, frame: int = 0) -> tuple[list[str], list[bytes]]:
    """Everything in one go (previews): both canvases, then compose."""
    sb = band_cols(w)
    s0_static, s0_frames = _build_side_all(0, sb, N_FRAMES if frame > 0 else 0)
    s1_static, s1_frames = _build_side_all(1, sb, N_FRAMES if frame > 0 else 0)
    c0 = s0_frames[frame % N_FRAMES] if frame > 0 else s0_static
    c1 = s1_frames[frame % N_FRAMES] if frame > 0 else s1_static
    return compose(w, h, top_rows, c0, c1, sb, (frame % N_FRAMES) / N_FRAMES)


# ---- a band width's canvases, kept losslessly small, and saved to disk ------------------------------------------
NE, NY = EMAX * SX, YMAX * SY       # one canvas: columns in from its edge, rows down from the top
_CACHE_VERSION = 1
_HEADER = 8                         # float32s in front of the data: version, R, C, NY, NE, canvases, band width, 0


class _Packed:
    """Both sides' still canvas and animated frames for one band width. A canvas is only ever non-zero in the top
    band and along its own edge, so canvas c of a side is kept as top[side, c] (rows 0..R, full width) over
    side[side, c] (rows R.., first C columns); every sample outside those two blocks is exactly 0. Nothing is
    rounded: canvas() puts back the very same float32s the builder made (about 0.2 ms), so compose() sees
    exactly what it always did. Index 0 is the still art, index 1 + n is animated frame n."""

    __slots__ = ("C", "R", "flat", "n", "side", "top")

    def __init__(self, flat: np.ndarray, R: int, C: int, n: int):
        self.flat, self.R, self.C, self.n = flat, R, C, n
        cut = _HEADER + 2 * n * R * NE
        self.top = flat[_HEADER:cut].reshape(2, n, R, NE)
        self.side = flat[cut:].reshape(2, n, NY - R, C)

    @classmethod
    def from_canvases(cls, sides, sb: int) -> _Packed:
        """sides: [(still, frames), (still, frames)] as _build_side_all returns them for side 0 and side 1."""
        canv = [[st] + list(fr) for st, fr in sides]
        n = len(canv[0])
        used = np.zeros((NY, NE), bool)
        for cs in canv:
            for c in cs:
                used |= c.view(np.uint32) != 0                    # bit-exact: even a -0.0 counts as used
        last = np.where(used.any(axis=1), NE - used[:, ::-1].argmax(axis=1), 0)       # 1 + last used column
        reach = np.append(np.maximum.accumulate(last[::-1])[::-1], 0)                 # widest row from R down
        rows = np.arange(NY + 1)
        R = int((rows * NE + (NY - rows) * reach).argmin())
        C = int(reach[R])
        flat = np.empty(_HEADER + 2 * n * (R * NE + (NY - R) * C), np.float32)
        flat[:_HEADER] = (_CACHE_VERSION, R, C, NY, NE, n, sb, 0)
        pk = cls(flat, R, C, n)
        for s in (0, 1):
            for i, c in enumerate(canv[s]):
                pk.top[s, i] = c[:R]
                pk.side[s, i] = c[R:, :C]
        return pk

    @classmethod
    def from_flat(cls, flat: np.ndarray, sb: int) -> _Packed:
        """A loaded cache file; raises ValueError for anything that is not exactly what from_canvases wrote."""
        if flat.dtype != np.float32 or flat.ndim != 1 or flat.size < _HEADER:
            raise ValueError("not a smoke cache")
        ver, R, C, ny, ne, n, band = (int(v) for v in flat[:7])
        if (ver, ny, ne, n, band) != (_CACHE_VERSION, NY, NE, N_FRAMES + 1, sb) or not (0 <= R <= NY and 0 <= C <= NE):
            raise ValueError("smoke cache from a different layout")
        if flat.size != _HEADER + 2 * n * (R * NE + (NY - R) * C):
            raise ValueError("smoke cache is cut short")
        return cls(flat, R, C, n)

    def canvas(self, side: int, i: int) -> np.ndarray:
        out = np.zeros((NY, NE), np.float32)
        out[:self.R] = self.top[side, i]
        out[self.R:, :self.C] = self.side[side, i]
        return out


_TAG: str | None = None


STALE_SECS = 7 * 86400   # another version's cache file is only deleted once it is this old


def _src_tag() -> str:
    """Short hash of this file's text (line endings ignored) and the numpy version: edit smoke.py and the old
    cache files stop matching. "" when the source can't be read; then there is no disk cache."""
    global _TAG
    if _TAG is None:
        try:
            h = hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
            h.update(np.__version__.encode())
            _TAG = h.hexdigest()[:12]
        except OSError:
            _TAG = ""
    return _TAG


def _cache_file(ck: tuple) -> Path | None:
    """~/.autogod/cache/smoke-b<band width>-s<SEED>-<hash of smoke.py>.npy (AUTOGOD_HOME moves ~/.autogod)."""
    try:
        home = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod"))
    except RuntimeError:
        return None
    tag = _src_tag()
    return home / "cache" / f"smoke-b{ck[0]}-s{ck[1]}-{tag}.npy" if tag else None


def _load(ck: tuple) -> _Packed | None:
    """This band width from the disk cache (a few ms), or None: no file, an old layout, a damaged file."""
    path = _cache_file(ck)
    if path is None:
        return None
    try:
        return _Packed.from_flat(np.load(path, allow_pickle=False), ck[0])
    except Exception as e:
        oops("smoke cache load", e)
        return None


def _save(ck: tuple, pk: _Packed) -> None:
    """Write the cache file atomically (temp file, then rename), so two app windows can't corrupt it; best effort."""
    path = _cache_file(ck)
    if path is None:
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        os.makedirs(path.parent, mode=0o700, exist_ok=True)
        with open(tmp, "wb") as fh:
            np.save(fh, pk.flat, allow_pickle=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:                                        # read-only home, full disk, a window holding the file
        try:
            tmp.unlink()
        except OSError:
            pass
        return
    try:                                                     # other smoke.py versions' files, once a week old (a window
        for p in path.parent.glob("smoke-*.npy"):            # or worktree still on another version keeps using its own)
            if not p.stem.endswith("-" + _src_tag()) and time.time() - p.stat().st_mtime > STALE_SECS:
                p.unlink()
        for p in path.parent.glob(".smoke-*.tmp"):
            if time.time() - p.stat().st_mtime > 3600:       # left by a window that died mid-write
                p.unlink()
    except OSError:
        pass


def _claim(ck: tuple) -> bool:
    """True if the caller now owns getting this band width ready (not ready, not being done, not failed)."""
    with _lock:
        if ck in _packs or ck in _pending or ck in _failed:
            return False
        _pending.add(ck)
        return True


def _publish(ck: tuple, pk: _Packed) -> None:
    with _lock:
        _packs[ck] = pk
        _pending.discard(ck)


def _build_band(sb: int) -> _Packed:
    return _Packed.from_canvases([_build_side_all(side, sb) for side in (0, 1)], sb)


def _worker(first: int | None, on_ready) -> None:
    """Background thread. first = a band width already claimed whose disk cache just missed: build it. Then every
    other width, widest first: disk cache, else build (so crossing one while resizing never stalls). Whatever
    this thread makes ready first calls on_ready; each fresh build is saved to disk after it is on screen."""
    called = False
    for sb in ((first,) if first is not None else ()) + (12, 8, 5):
        ck = (sb, SEED)
        owned = sb == first and not called and ck in _pending
        if not owned and not _claim(ck):
            continue
        saved = True
        try:
            pk = None if owned else _load(ck)
            if pk is None:
                pk, saved = _build_band(sb), False
        except BaseException:
            with _lock:
                _pending.discard(ck)
                _failed.add(ck)
            raise
        _publish(ck, pk)
        if not called:
            called = True
            if on_ready is not None:
                try:
                    on_ready()
                except Exception as e:
                    oops("smoke on_ready", e)
        if not saved:
            _save(ck, pk)


def warm(on_ready=None) -> None:
    """Get every band width ready in the background: from the disk cache if there is one, else built. Optional:
    the first field() call does this by itself; calling it earlier just starts a cold build a little sooner."""
    threading.Thread(target=_worker, args=(None, on_ready), daemon=True).start()


def field(w: int, h: int, top_rows: int, on_ready=None, frame=None):
    """The field for this size: (chars per row, gray per cell). From memory when it has been made; the first use
    of a band width loads it from the disk cache (a few ms) so the smoke is there on the first paint. None only
    while a band width is being built from scratch (a background thread; on_ready is called when it is done)."""
    sb = band_cols(w)
    ck = (sb, SEED)
    f_idx = (_frame if frame is None else frame) % N_FRAMES
    key = (w, h, top_rows, sb, SEED, f_idx)
    cached = _fields.get(key)
    if cached is not None:
        return cached

    pk = _packs.get(ck)
    if pk is None:
        if not _claim(ck):
            return None                                      # someone is on it (or it failed)
        pk = _load(ck)
        if pk is None:
            threading.Thread(target=_worker, args=(sb, on_ready), daemon=True).start()
            return None
        _publish(ck, pk)
        threading.Thread(target=_worker, args=(None, None), daemon=True).start()      # the other widths

    i = 0 if f_idx == 0 else 1 + f_idx                       # frame 0 is the still art
    f = compose(w, h, top_rows, pk.canvas(0, i), pk.canvas(1, i), sb, f_idx / N_FRAMES)
    if len(_fields) > 256:
        _fields.pop(next(iter(_fields)))
    _fields[key] = f
    return f
