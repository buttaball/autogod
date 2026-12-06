"""Themes: one setting recolours the whole app (banner chrome, frames, dialogs) and picks what
moves behind it (the smoke, fire, or nothing).

Every colour in the code is written in the original ice-blue look (`ice`). A theme moves each one to its own
hue and keeps its brightness (OKLab lightness), so the light / dark structure of the screen, which is what you
read by, is the same in every theme; only the tint changes. A `mono` theme goes further: every colour becomes
one colour at its own brightness, like a one-colour terminal. `ice` returns every colour untouched.

Picked with `theme: <name>` in ~/.autogod/config.yaml (or /theme); AUTOGOD_THEME overrides it for one run.
Old names from before the rename still work (ALIASES), so a config written then needs no edit.
Read once at import, before any widget builds its CSS, so a switch takes a restart (/theme does that for you).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache

from . import problems


@dataclass(frozen=True)
class Theme:
    name: str
    words: str           # what it looks like, in words: the picker never relies on colour alone
    hue: float | None    # where the ice-blue accent moves to (OKLCH degrees); None = leave every hue alone
    chroma: float        # how much colour, against the original (0 = pure gray)
    backdrop: str        # what moves behind the app: smoke | fire | none
    mono: str = ""       # one-colour theme: black with this colour as the accent. The app's text (#e8e8e8) and
                         # anything brighter land exactly on it; everything darker sinks toward black (MONO_SINK)


THEMES = {t.name: t for t in (
    Theme("ice", "ice blue chrome with the smoke, the classic", None, 1.0, "smoke"),
    Theme("ember", "amber like a one-colour terminal, with fire", None, 1.0, "fire", mono="#fe9a24"),
    Theme("red", "deep red chrome, no smoke", 25, 2.2, "none"),
    Theme("pink", "pink chrome, no smoke", 350, 1.5, "none"),
)}
DEFAULT = "ice"
ALIASES = {"maximus": "ice", "nitro": "ember"}   # the names these two had before 1.0; old configs still say them
BASE_HUE = 234.0     # the hue of the original accent (#b9d9ec); every hue moves by the same step from here


def _from_config() -> str:
    """`theme:` from config.yaml, read with a regex: no YAML import on the startup path."""
    from .config import CONFIG
    try:
        m = re.search(r"^theme:\s*['\"]?([A-Za-z]+)", CONFIG.read_text(encoding="utf-8"), re.M)
    except FileNotFoundError:
        return DEFAULT
    except OSError as e:
        problems.warn(f"Can't read {CONFIG} for the theme ({e}); using the {DEFAULT} theme.", "theme config")
        return DEFAULT
    return m.group(1).lower() if m else DEFAULT


def resolve(name: str) -> str:
    """A theme name as typed or saved, with an old name turned into today's (an unknown one passes through)."""
    name = (name or "").lower()
    return ALIASES.get(name, name)


NAME = resolve((os.environ.get("AUTOGOD_THEME") or "").lower() or _from_config())
if NAME not in THEMES:
    problems.warn(f"There is no theme called {NAME!r}; using the {DEFAULT} theme. Themes: {', '.join(THEMES)}.", "theme name")
    NAME = DEFAULT
CURRENT = THEMES[NAME]


# ---- OKLab (Björn Ottosson's matrices) ------------------------------------------------------------------
def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _to_lab(rgb):
    r, g, b = (_lin(v / 255) for v in rgb)
    long = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * long + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * long - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * long + 0.7827717662 * m - 0.8086757660 * s)


def _from_lab(L: float, a: float, b: float):
    """Linear sRGB (may fall outside 0..1)."""
    long = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * long - 3.3077115913 * m + 0.2309699292 * s,
            -1.2684380046 * long + 2.6097574011 * m - 0.3413193965 * s,
            -0.0041960863 * long - 0.7034186147 * m + 1.7076956184 * s)


def hue_of(rgb) -> float:
    import math
    _, a, b = _to_lab(rgb)
    return math.degrees(math.atan2(b, a)) % 360


INK_L = 0.931        # OKLab lightness of the app's text colour #e8e8e8: a mono theme puts it on its colour
MONO_SINK = 2.2      # a mono theme's mid-tones (frames, muted text) sink this hard toward black: accents, not glare


@lru_cache(maxsize=4096)
def _move(rgb: tuple[int, int, int], hue: float | None, chroma: float, mono: str = "") -> tuple[int, int, int]:
    import math
    L, a, b = _to_lab(rgb)
    if mono:                            # one colour: lightness scaled so the text lands on it, colour grows with it
        mL, ma, mb = _to_lab((int(mono[1:3], 16), int(mono[3:5], 16), int(mono[5:7], 16)))
        L = mL * min(1.0, L / INK_L) ** MONO_SINK
        c = math.hypot(ma, mb) * L / mL
        h = math.atan2(mb, ma)
    else:
        c = math.hypot(a, b) * chroma
        h = math.atan2(b, a) + (math.radians(hue - BASE_HUE) if hue is not None else 0.0)
    for _ in range(24):                 # pull the colour in until it fits the screen's gamut (same lightness)
        lin = _from_lab(L, c * math.cos(h), c * math.sin(h))
        if all(-1e-4 <= v <= 1 + 1e-4 for v in lin):
            break
        c *= 0.9
    r, g, b = (max(0, min(255, round(_gam(max(0.0, min(1.0, v))) * 255))) for v in lin)
    return r, g, b


def recolour(c, theme: Theme | None = None):
    """A colour from the code ("#rrggbb" or an (r, g, b) tuple) in the given theme (default: the current one),
    returned in the same form. Anything else (a named colour, "#000000 55%") passes through."""
    t = theme or CURRENT
    if t.hue is None and t.chroma == 1.0 and not t.mono:
        return c
    if isinstance(c, tuple):
        return _move(c, t.hue, t.chroma, t.mono)
    if isinstance(c, str) and len(c) == 7 and c[0] == "#":
        r, g, b = _move((int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)), t.hue, t.chroma, t.mono)
        return f"#{r:02x}{g:02x}{b:02x}"
    return c
