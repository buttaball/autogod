"""The welcome on the new-chat screen: a greeting, three loose ends from recent chats in this folder, and three
new projects the seat thinks you'd want to build next.

The greeting is instant. The loose ends come from ONE side call over a small digest of the last few
sessions that ran in this same folder. With a `fleet` seat (the pool on the core) it goes there as a side request, so
it lands on a free second-box card and never touches the main brain or the chat's own seat; the pool answers 503 at once when
nothing is free (the user: the loose ends and new projects go to the second brain). Without one it goes to
the chat's own seat, built like the title and predict calls in agent.py, only when that seat is already UP (never
probes, never wakes) AND free: that request is its own little conversation, so on the main brain (one live conversation) it
would push out whoever is working. agent.side_ready("welcome") asks for an idle seat that nobody has used for a
minute. Seat down or busy, no matching sessions, a timeout or any error: the greeting stays alone and nothing is
shown about it.

The answer is kept for an hour per folder, in memory and in ~/.autogod/cache/welcome.json (chmod 600, written in one
step), so every terminal on this machine shares one answer instead of each new window asking again.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from rich.cells import cell_len
from rich.segment import Segment
from rich.text import Text
from textual.css.scalar import ScalarOffset
from textual.strip import Strip
from textual.geometry import Offset, Region, Size
from textual.widget import Widget
from textual.widgets import Static

from .. import sessions, smoke, wallpaper
from .greetings import pick
from .motion import blend
from .widgets import DIM, INK, THINK
from ..theme import recolour as T

if TYPE_CHECKING:
    from textual._animator import Animatable

    from .app import CodeApp
    from .prompt import PromptInput

SESSIONS_USED = 5       # most recent sessions from this folder that feed the digest
DIGEST_MAX = 3000       # chars handed to the model, all sessions together
MSG_MAX = 220           # chars kept per message
LINE_MAX = 60           # chars kept per loose end
TIMEOUT = 20            # seconds (it thinks first now); the screen is waiting on nothing, so a slow seat just means no loose ends
FLEETS = ("pool", "fleet")   # the pool seat's names: "fleet" until, then the one "pool" seat for everything
FLEET_TIMEOUT = 90      # an older pool card is slower than the main brain; the answer fades in whenever it comes
CACHE_SECS = 3600      # one welcome answer per folder per hour, shared by every terminal (welcome.json)
FADE_FRAMES = 6         # motion ticks the loose ends take to appear
TYPE_FRAMES = 2         # motion ticks per greeting letter (0.1 s at 20 fps)
CURSOR = "▌"            # trails the greeting while it types
CLEAR = 2               # cells kept clear between the words and the side smoke
SMOKE_REACH = 1.6       # band widths the old side smoke reached (smoke.REACH until a65b87b made the smoke one full
                        # field); kept here so the welcome's place on screen is unchanged
RIGHT_MARGIN = 2        # columns kept free to the right of the longest line
MAX_SHARE = 0.6         # the words never reach past this share of the column
IDEAS_ROWS = 24         # the column needs this many rows before the NEW PROJECTS section shows
FROM = T("#040506")        # the colour the fade starts from (the app background)
SILVER = T("#a9b4bc")      # the greeting's resting colour; a white sheen slides across it every SHEEN_SECS
SHEEN = T("#ffffff")
SHEEN_SECS = 5.0        # one pass of the sheen, gap included
SHEEN_WIDTH = 3.0       # letters; how wide the bright band is
PROMPT = ("Below are my recent chats in this folder. Answer in exactly this shape, 8 words max per line, "
          "no numbering, nothing else:\n"
          "LOOSE ENDS\n<the 3 unfinished things most worth finishing, one per line>\n"
          "NEW PROJECTS\n<3 fresh project ideas I'd be excited to start, inspired by what I work on but not "
          "fixes or tasks from these chats, one per line>\n\n")
HEADS = ("loose ends", "new projects")

_cache: dict[str, tuple[float, tuple[list[str], list[str]]]] = {}      # folder -> (time.time(), (loose ends, new projects))


def cache_path() -> Path:
    from ..config import HOME
    return HOME / "cache" / "welcome.json"


def _disk() -> dict:
    try:
        d = json.loads(cache_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _from_disk(key: str) -> tuple[float, tuple[list[str], list[str]]] | None:
    e = _disk().get(key)
    if not isinstance(e, dict):
        return None
    try:
        ends, ideas = [str(x) for x in e.get("ends") or []][:3], [str(x) for x in e.get("ideas") or []][:3]
        return float(e["t"]), (ends, ideas)
    except (KeyError, TypeError, ValueError):
        return None


def _to_disk(key: str, when: float, got: tuple[list[str], list[str]]) -> None:
    """Merge this folder's answer into welcome.json: written to a temp file, made private, then swapped in, so another
    terminal reading at the same moment sees the old file or the new one, never half of one. Old folders drop out."""
    from ..config import make_private
    p = cache_path()
    try:
        d = {k: v for k, v in _disk().items() if isinstance(v, dict) and time.time() - float(v.get("t") or 0) < CACHE_SECS}
        d[key] = {"t": when, "ends": got[0], "ideas": got[1]}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        make_private(tmp, False)
        os.replace(tmp, p)
    except (OSError, TypeError, ValueError):
        pass


def cached(key: str) -> tuple[list[str], list[str]] | None:
    """A fresh answer for this folder: this terminal's own first, then the one another terminal saved."""
    for hit in (_cache.get(key), _from_disk(key)):
        if hit and time.time() - hit[0] < CACHE_SECS:
            _cache[key] = hit
            return hit[1]
    return None


def _same(a: str, b: str) -> bool:
    norm = lambda p: str(p).replace("\\", "/").rstrip("/").lower()
    return bool(a) and norm(a) == norm(b)


def _text(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, list):
        c = " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
    return " ".join(str(c or "").split())


def digest(cwd: Path, current: Path, skip: list[str] = ()) -> str:
    """Title plus the last few user/assistant messages of the newest sessions from this folder, trimmed hard.
    skip: config.welcome_skip patterns; a chat whose title, folder or first message holds one never enters."""
    pats = [str(p).lower() for p in skip if str(p).strip()]
    out: list[str] = []
    used = 0
    for s in sessions.recent(40):
        if len(out) >= SESSIONS_USED or used >= DIGEST_MAX:
            break
        if s.path == current or not _same(s.cwd, str(cwd)):
            continue
        if any(p in f"{s.title} {s.cwd}".lower() for p in pats):
            continue
        try:
            msgs = [m for m in sessions.Session.load(s.path).messages if m.get("role") in ("user", "assistant")]
        except (OSError, ValueError, KeyError):
            continue
        first = next((_text(m) for m in msgs if m.get("role") == "user"), "")
        if any(p in first.lower() for p in pats):
            continue
        lines = [f"Chat: {s.title}"]
        for m in [m for m in msgs if _text(m)][-4:]:
            lines.append(f"{m['role']}: {_text(m)[:MSG_MAX]}")
        block = "\n".join(lines)[: DIGEST_MAX - used]
        out.append(block)
        used += len(block)
    return "\n\n".join(out)


def parse(text: str) -> list[str]:
    """Strip bullets and numbers, keep the first 3 non-empty lines, cap their length."""
    got = []
    for ln in (text or "").splitlines():
        ln = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s*", "", ln).strip().strip("\"'`")
        if len(ln) < 3 or ln.startswith("<") or _head(ln):
            continue
        got.append(ln if len(ln) <= LINE_MAX else ln[: LINE_MAX - 1].rstrip() + "…")
        if len(got) == 3:
            break
    return got


def _head(line: str) -> str:
    """"loose ends" / "new projects" when the line is one of the two headings (any case, any #, * or colon), else ""."""
    h = re.sub(r"[^a-z ]", "", line.lower()).strip()
    return h if h in HEADS else ""


def split(text: str) -> tuple[list[str], list[str]]:
    """The answer cut at its NEW PROJECTS heading: (loose ends, new projects). No heading: it is all loose ends."""
    lines = (text or "").splitlines()
    at = next((i for i, ln in enumerate(lines) if _head(ln) == "new projects"), len(lines))
    return parse("\n".join(lines[:at])), parse("\n".join(lines[at + 1:]))


_failed: list[str] = []          # why the last model call failed ("" list = it didn't); read once by take_error()


def take_error() -> str:
    """The reason the last suggestions request failed, once (empty when it didn't)."""
    out = _failed[-1] if _failed else ""
    _failed.clear()
    return out


async def suggestions(agent) -> tuple[list[str], list[str]]:
    """(loose ends, new projects); ([], []) on anything but a clean answer. Never wakes a seat: only a seat that is
    already UP is asked."""
    key = str(agent.cwd)
    hit = await asyncio.to_thread(cached, key)
    if hit is not None:
        return hit
    fleet = next((s for s in FLEETS if s in agent.cfg.seats), "")
    if fleet:           # the pool gates a side request itself (503 when no card is free), even on the chat's own seat
        return await _from_fleet(agent, key, fleet)
    st = await agent.side_ready("welcome")
    if not st or not st.up:
        return [], []
    dig = await asyncio.to_thread(digest, agent.cwd, agent.session.path, agent.cfg.welcome_skip)
    if not dig:
        _cache[key] = (time.time(), ([], []))       # nothing to digest here: this terminal stops asking for a while
        return [], []
    try:
        body = agent.payload([{"role": "user", "content": PROMPT + dig}], st.model)
        # thinking and the tool list stay as payload() built them: the system prompt and tools are then the very prefix
        # the new chat's first message needs, so this warms it. Thinking off changed the prompt's first line and the
        # card read all of it twice (agent.SIDE_THINK).
        from ..agent import SIDE_THINK
        body["max_tokens"] = 200 + SIDE_THINK
        text, _ = await asyncio.wait_for(agent.client.complete(agent.seat, agent.one_shot(body)), TIMEOUT)
    except Exception as e:
        _failed.append(f"{type(e).__name__}: {e}"[:120])
        return [], []
    got = split(text)
    if got[0] or got[1]:                            # a garbled answer is not kept: the next new chat asks again
        _cache[key] = (time.time(), got)
        await asyncio.to_thread(_to_disk, key, _cache[key][0], got)
    return got


async def _from_fleet(agent, key: str, fleet: str) -> tuple[list[str], list[str]]:
    """The same question on the fleet seat as a side request of its own ("welcome" session): the pool runs it on a
    free card or turns it down at once. No system prompt: with their memory in it the new projects came back as
    their own parked projects, which they never want brought up (never-nag-about-open-projects); the digest alone keeps
    them to this folder's chats."""
    dig = await asyncio.to_thread(digest, agent.cwd, agent.session.path, agent.cfg.welcome_skip)
    if not dig:
        _cache[key] = (time.time(), ([], []))
        return [], []
    seat = agent.cfg.seats[fleet]
    body = {
        "model": fleet,
        "messages": [{"role": "user", "content": PROMPT + dig}],
        "stream": True, "max_tokens": 200, "chat_template_kwargs": {"enable_thinking": False},
        "strata_checkpoint": False,                  # the fleet is Strata: keep no session for a one-off
        "_gate": {"session": "welcome", "class": "side"},
    }
    try:
        text, _ = await asyncio.wait_for(agent.client.complete(seat, body), FLEET_TIMEOUT)
    except Exception as e:
        _failed.append(f"{type(e).__name__}: {e}"[:120])
        return [], []
    got = split(text)
    if got[0] or got[1]:                            # a garbled answer is not kept: the next new chat asks again
        _cache[key] = (time.time(), got)
        await asyncio.to_thread(_to_disk, key, _cache[key][0], got)
    return got


def sheen(n: int, i: int, moving: bool) -> str:
    """Colour of letter i of n: silver, with a soft white band sliding left to right once per SHEEN_SECS."""
    if not moving:
        return SILVER
    span = n + 4 * SHEEN_WIDTH                                   # the band starts and ends off the word: a quiet gap
    at = (time.monotonic() % SHEEN_SECS) / SHEEN_SECS * span - 2 * SHEEN_WIDTH
    return blend(SILVER, SHEEN, math.exp(-((i - at) / SHEEN_WIDTH) ** 2))


def cut(text: str, room: int) -> str:
    """text fitted to room cells with one trailing … (cell widths, so wide glyphs count right); never wraps."""
    if cell_len(text) <= room:
        return text
    if room < 1:
        return ""
    while text and cell_len(text) > room - 1:
        text = text[:-1]
    return text.rstrip() + "…"


class Welcome(Static):
    """Top left of the chat column, just under the banner and just clear of the side smoke, over the smoke; absolute
    so it takes no room from the splash. Plain text only. It is exactly as big as its words and every blank cell
    shows the smoke underneath."""
    if TYPE_CHECKING:
        app: CodeApp

    DEFAULT_CSS = """
    Welcome { layer: top; position: absolute; width: 20; height: 1; offset: 3 2; background: transparent; display: none; }
    """

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)
        self.ends: list[str] = []
        self.ideas: list[str] = []      # new projects
        self.fade = 0                    # 0..FADE_FRAMES; the loose ends' brightness
        self.shown: int | None = None    # intro: how many lines are written so far (None = all)
        self._asked = False
        self._rows: list[tuple[str, str, int]] = []     # what is on screen: (text, kind, loose end index or -1)
        self._seen: Size | None = None                               # the column size the rows were fitted to
        self.greet = ""                                 # picked fresh each time the welcome shows
        self.typed: int | None = None                   # greeting letters typed so far (None = all of it)

    def set_shown(self, on: bool) -> None:
        """The app calls this from sync_newchat: True while the chat is empty, False once a message is sent."""
        if on and not self.display:
            self.greet = pick(self.app.cfg.name)
            self.type_greeting()
        if on:
            self.fit()
        if on == self.display:
            return
        self.display = on
        if on and not self._asked and not getattr(self.app.cfg, "walkup", False):   # walkup: nothing from earlier chats
            self._asked = True
            self.run_worker(self._fetch(), group="welcome", exit_on_error=False)
        elif not on:
            self.workers.cancel_group(self, "welcome")
            self._asked = False
            self.ends, self.ideas, self.fade = [], [], 0

    def left(self) -> int:
        """Just clear of the side smoke at its widest (at full heat it reaches HEAT_REACH further), never past a third."""
        w = cast(Widget, self.parent).size.width
        sb = smoke.band_cols(w)
        return max(1, min(math.ceil(SMOKE_REACH * sb * (1 + wallpaper.HEAT_REACH)) + CLEAR, w // 3))

    def room(self) -> int:
        w = cast(Widget, self.parent).size.width
        return min(w - self.left() - RIGHT_MARGIN, int(w * MAX_SHARE))

    def free_rows(self) -> int:
        """The column's height: the Control Center stops above the chat bar, so nothing else covers the welcome."""
        return cast(Widget, self.parent).size.height

    def tier(self, room: int) -> str:
        """none / greeting / short (greeting + ends) / full (with the LOOSE ENDS label) for this much room."""
        rows = self.free_rows()
        if room < 12:
            return "none"
        if room < 24 or rows < 10:
            return "greeting"
        if room < 40 or rows < 16:
            return "short"
        return "full"

    def plan(self, whole: bool = False) -> list[tuple[str, str, int]]:
        """Every line the current tier allows, cut to the room: (text, kind, loose end index). Blank rows have kind "".
        whole: with the greeting complete (the block is centred by that, so typing never moves it)."""
        room, name = self.room(), self.app.cfg.name
        tier = self.tier(room)
        if tier == "none":
            return []
        greet = cut(self.greet or pick(name), room)
        if self.typing and not whole:
            greet = cut(greet[: self.typed] + CURSOR, room)
        out = [(greet, "greet", -1)]
        if tier == "greeting" or not self.ends or self.typing:
            return out
        if tier == "full":
            out += [("", "", -1), (cut("LOOSE ENDS", room), "label", -1)]
        out += [(cut("› " + e, room), "end", i) for i, e in enumerate(self.ends)]
        if tier == "full" and self.ideas and self.free_rows() >= IDEAS_ROWS:
            out += [("", "", -1), (cut("NEW PROJECTS", room), "label", -1)]
            out += [(cut("› " + e, room), "idea", i) for i, e in enumerate(self.ideas)]
        return out

    @property
    def typing(self) -> bool:
        return self.typed is not None

    def type_greeting(self) -> None:
        """Type the greeting out one letter per TYPE_FRAMES ticks; the loose ends wait until it is done."""
        if self.app.motion.tier == "off":
            self.typed = None
            return
        self.typed = 0

        def step(frame: int) -> bool:
            if self.typed is None:
                return False
            if frame % TYPE_FRAMES == 0:
                self.typed += 1
                if self.typed >= len(self.greet):
                    self.typed = None
                self.fit()
            return self.typed is not None
        self.app.motion.add("welcome-type", step)

    def lines(self) -> int:
        return sum(1 for r in self.plan() if r[1])

    def fit(self) -> None:
        """Size, offset and rows from the column's size right now; called on show, on resize and on every reveal step."""
        if self.parent is None:
            return
        banner = next(iter(self.parent.query("#banner")), None)         # start under the banner, never over it
        top = (banner.outer_size.height if banner is not None and banner.display else 0) + 2
        rows, left = [], self.shown
        for r in self.plan():
            if left is not None and r[1]:
                if left <= 0:
                    break
                left -= 1
            rows.append(r)
        self._rows = rows
        self._seen = cast(Widget, self.parent).size
        self.move(self.left(), top)
        self.styles.width = max([cell_len(r[0]) for r in rows] + [1])
        self.styles.height = len(rows)
        self.refresh()

    def move(self, x: int, y: int) -> None:
        """Put the block at (x, y). In the same window it glides there (the loose ends came in and made the block wider,
        the tendrils finished building), so the greeting doesn't jump; a resize puts it there at once."""
        size, was = cast(Widget, self.parent).size, getattr(self, "_at", None)
        if was is not None and was == (size, x, y):
            return                                                          # already there, or on its way
        self._at = (size, x, y)
        if self.app.animator.is_being_animated(self.styles, "offset"):
            self.app.animator.force_stop_animation(self.styles, "offset")
        if was is not None and was[0] == size and self.display and self.app.motion.tier != "off":
            target = cast("Animatable", ScalarOffset.from_offset(Offset(x, y)))
            self.styles.animate("offset", target, duration=0.35, easing="out_cubic")
        else:
            self.styles.offset = (x, y)

    async def _fetch(self) -> None:
        ends, ideas = await suggestions(self.app.agent)
        if (why := take_error()):
            self.app.notify_once("welcome", f"welcome suggestions failed: {why}")
        if not ends or not self.display:
            return
        self.ends, self.ideas, self.fade = ends, ideas, 0
        self.fit()
        if self.shown is not None:                   # arrived after the entrance: write them in line by line
            self.reveal()
        if self.app.motion.tier == "off":
            self.fade = FADE_FRAMES
            self.refresh()
            return
        self.app.motion.add("welcome-fade", self._step)

    def reveal(self, every: int = 3) -> None:
        """Write the lines in one per `every` ticks (the first at once) until all are there; self.shown counts them."""
        def step(frame: int) -> bool:
            if self.shown is not None and self.shown >= 1 and self.typing:
                return True                          # hold the loose ends until the greeting is typed
            if self.shown is None or self.shown >= self.lines():
                return False
            if frame % every == 0 or not self.shown:
                self.shown += 1
                self.fit()
            return self.shown < self.lines()
        self.app.motion.add("welcome-reveal", step)

    def _step(self, _frame: int) -> bool:
        if self.typing:
            return True
        self.fade += 1
        self.refresh()
        return self.fade < FADE_FRAMES

    def text_region(self):
        """Where the words are on screen: the widget itself, or None while hidden or empty."""
        if not self.display or not self._rows or not self.region.width:
            return None
        return Region(self.region.x, self.region.y, self.region.width, self.region.height)

    def render(self) -> Text:
        col = blend(FROM, THINK, self.fade / FADE_FRAMES)
        style = {"greet": INK, "label": DIM, "end": col, "idea": col, "": ""}
        out = Text(no_wrap=True, overflow="crop")
        moving = self.app.motion.tier != "off"
        for i, (t, kind, _) in enumerate(self._rows):
            if i:
                out.append("\n")
            if kind == "greet":
                for j, ch in enumerate(t):
                    out.append(ch, style=f"italic {sheen(len(t), j, moving)}")
            else:
                out.append(t, style=style[kind])
        return out

    def render_line(self, y: int) -> Strip:
        """The words as drawn; every blank cell (one cell clear of a word) shows the smoke under it."""
        parent = cast(Widget, self.parent)
        if self._seen != parent.size:                              # the column was resized: refit at once
            self._seen = parent.size
            self.call_later(self.fit)
        wallpaper._painted.add(self)                                    # repaint with the smoke, or blank cells freeze black
        strip = super().render_line(y)
        base = parent.rich_style
        cells = []
        for seg in strip:
            if not seg.control:
                cells += [(ch, seg.style) for ch in seg.text]
        cells += [(" ", None)] * max(0, self.size.width - len(cells))   # pad short lines, or past their end draws black
        row = wallpaper.smoke_row(self, y)
        out = []
        for x, (ch, st) in enumerate(cells):
            if ch != " ":
                out.append(Segment(ch, st))
                continue
            near = any(0 <= k < len(cells) and cells[k][0] != " " for k in (x - 1, x + 1))
            if row is not None and not near:
                chars, grays, ax0, sx0, sy = row
                ax = ax0 + x
                if 0 <= ax < len(chars) and chars[ax] != " ":
                    out.append(Segment(chars[ax], base + wallpaper.smoke_style(grays[ax], sx0 + x, sy)))
                    continue
            out.append(Segment(" ", base))
        return Strip(out, len(cells)).simplify()

    def on_click(self, event) -> None:
        got = self._rows[event.y] if 0 <= event.y < len(self._rows) else None
        if got and got[1] in ("end", "idea") and self.fade >= FADE_FRAMES:
            box = cast("PromptInput", self.app.query_one("#prompt"))
            box.value = (self.ends if got[1] == "end" else self.ideas)[got[2]]
            box.cursor_position = len(box.value)
            box.focus()
