"""Chat pieces: your message, the folded thinking line, the answer, tool cards, notices."""
from __future__ import annotations

import io
import json
import re
import time
from typing import TYPE_CHECKING, cast

from rich.console import Console
from rich.markdown import Markdown
from rich.segment import Segment
from rich.text import Text
from textual.containers import Horizontal
from textual.widgets import Static

from .. import site
from ..theme import recolour as T
from ..wallpaper import SmokeLines
from .motion import dots

if TYPE_CHECKING:
    from .prompt import PromptInput

# Every colour is written in the original ice look; T() moves it into the picked theme (theme.py).
INK, MUTED, DIM, ACCENT = T("#e8e8e8"), T("#9fa7ad"), T("#62686e"), T("#b9d9ec")
BG, PANEL, CARD = T("#040506"), T("#08090b"), T("#0d1013")
# bubbles, same look as the harness chat: yours on the right with the lit edge, AUTOGOD's on the left, muted
JACK_EDGE, BOT_EDGE, BOT_HEAD = T("#b9d9ec"), T("#6b8799"), T("#b9d9ec")
BOX_EDGE, DIM_EDGE = T("#6b8799"), T("#3f4f5a")   # every box: normal edge, quiet edge (focus / current = ACCENT, heavy)
THINK = T("#c3ccd2")    # thinking + tl;dr text: bright enough to read over the smoke (DIM vanished into it, 10-25)
# frames lit like the banner's chrome (banner.COLOURS c, t, 1): bright face on top, steel sides, depth at the bottom.
# Focused = the whole frame a step brighter (a, s, d), heavy, so it reads by weight too, not only colour.
EDGE_HI, EDGE_MID, EDGE_LO = T("#c3deef"), T("#5f86a0"), T("#2b4152")
WHITE = T("#ffffff")   # the brightest thing on screen (white in the ice look, the theme's top colour otherwise)
# One colour per brain for the chat bar's word, so a shift+tab reads at a glance. Keyed by seat
# id, from site.SEAT_INK; any other seat keeps INK.
SEAT_INK = {sid: T(c) for sid, c in site.SEAT_INK.items()}
LIT_HI, LIT_MID, LIT_LO = WHITE, T("#9cc4de"), T("#5f8199")
TAG_TEXT, TAG_LINES = T("#e6f3fb"), T("#9cc4de")   # box names, with the banner's speed lines beside them
RAIL = EDGE_MID       # the container line down the left of an opened fold's rows (`│`, `└` under the last one)
# backgrounds the dialogs, fields and rows share
FIELD, BUTTON, HOVER, ROW_ON = T("#101317"), T("#1a1f24"), T("#1f272e"), T("#1a2026")
# a failed step's tag: a dim gray block, not a white one (the white highlight on failures was too loud)
FAIL_TAG = f"bold {INK} on {T('#3d4247')}"


def chrome(kind: str = "solid", lit: bool = False) -> str:
    """CSS for a lit frame: `border: heavy …; border-top: …; border-bottom: …`."""
    hi, mid, lo = (LIT_HI, LIT_MID, LIT_LO) if lit else (EDGE_HI, EDGE_MID, EDGE_LO)
    return f"border: {kind} {mid}; border-top: {kind} {hi}; border-bottom: {kind} {lo};"


def kept(w, change) -> None:
    """Open or close something without losing their place: the row they touched stays where it was on screen
    (app.keep_place); off the app (tests), just change it."""
    keep = getattr(w.app, "keep_place", None) if w.is_attached else None
    if keep is None:
        change()
    else:
        keep(w, change)


def put(w: Static, content) -> None:
    """Static.update for a line redrawn every second (one row, or no-wrap rows): the same text redraws nothing, and a
    layout pass only comes when its row count changes. A layout over the Control Center costs ~150 ms, and the
    second-by-second ones were what made its clicks lag."""
    if content == getattr(w, "_put", None):
        return
    rows = str(content).count("\n")
    w.update(content, layout=rows != getattr(w, "_put_rows", None))
    w._put, w._put_rows = content, rows


def tag(label: str, right: bool = False) -> Text:
    """A box name for its top edge: `≡ AUTOGOD` (or `the user ≡`, their name, on a right-aligned title)."""
    t = Text()
    if not right:
        t.append("≡ ", style=f"bold {TAG_LINES}")
    t.append(label, style=f"bold {TAG_TEXT}")
    if right:
        t.append(" ≡", style=f"bold {TAG_LINES}")
    return t
MD_HINTS = ("```", "\n#", "\n- ", "\n* ", "\n1. ", "|", "**", "`")


def md_text(src: str, width: int) -> Text:
    """Markdown drawn into plain styled Text, `width` wide. Textual can only highlight inside Text: a reply handed over
    as Rich's Markdown couldn't be selected at all, only copied whole. Trailing blanks are dropped so the bubble stays snug; a code block keeps its padded background."""
    con = Console(width=width, color_system="truecolor", force_terminal=True, legacy_windows=False, file=io.StringIO())
    md = Markdown(src, code_theme="github-dark", inline_code_lexer="text")
    out = Text(no_wrap=True)
    for i, line in enumerate(Segment.split_lines(con.render(md, con.options))):
        segs = [seg for seg in line if not seg.control]
        while segs and not (segs[-1].style and segs[-1].style.bgcolor) and not segs[-1].text.strip():
            segs.pop()
        if segs and not (segs[-1].style and segs[-1].style.bgcolor):
            segs[-1] = Segment(segs[-1].text.rstrip(), segs[-1].style)
        if i:
            out.append("\n")
        for seg in segs:
            out.append(seg.text, seg.style)
    return out
VERBS = {"read": "READ", "list": "LIST", "grep": "GREP", "write": "WRITE", "edit": "EDIT", "bash": "RUN", "web_search": "WEB", "web_fetch": "FETCH", "vault_search": "VAULT", "map": "MAP", "gripe": "GRIPE"}


class Bubble(Static):
    DEFAULT_CSS = f"""
    Bubble {{ width: auto; max-width: 100%; height: auto; padding: 0 1; color: {INK}; }}
    Bubble.mine {{ {chrome()} border-title-color: {JACK_EDGE}; border-title-align: right;
                  border-title-style: bold; }}
    Bubble.bot {{ {chrome()} border-title-color: {BOT_HEAD}; border-title-align: left;
                 border-title-style: bold; }}
    """


def ok_status(status: str) -> bool:
    """A tool card that is fine: OK, "OK (no match)" (an empty grep through the shell), or still running. Tested by
    the exact word OK, the fold line counted every empty search as a failure and ctrl+f jumped to it."""
    return status.startswith("OK") or status == "running"


def copy_text(app, text: str) -> None:
    """Put text on the clipboard: the terminal's OSC 52 first, then the desktop tools for terminals that ignore it."""
    import shutil
    import subprocess
    try:
        app.copy_to_clipboard(text)
    except Exception:
        pass
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["clip.exe"]):
        if shutil.which(cmd[0]):
            # clip.exe reads its input in the console's code page (437 on a US Windows) unless it is UTF-16 with a
            # byte order mark. Fed UTF-8, every character past ASCII (an arrow, a curly quote, a bullet) came out as
            # mojibake, written over the good copy the terminal had just made.
            data = ("\ufeff" + text).encode("utf-16-le") if cmd[0] == "clip.exe" else text.encode()
            try:
                subprocess.run(cmd, input=data, timeout=2, check=True)
                break
            except Exception:
                continue
    app.notify("copied", timeout=1.5)


class CopyBtn(Static):
    """A small click-to-copy label beside a message. Drag-selecting bubble text works too (ctrl+c copies it,
    app.copy_selection); this button is the one-click way to grab the whole message."""
    DEFAULT_CSS = f"""
    CopyBtn {{ width: auto; height: 1; padding: 0 1; margin: 1 0 0 0; color: {DIM}; visibility: hidden; }}
    BubbleRow.hot CopyBtn, CopyBtn.copied {{ visibility: visible; }}   /* only beside the message the mouse is on
                                                                         */
    CopyBtn:hover {{ color: {ACCENT}; text-style: bold; }}
    """

    def __init__(self, row: BubbleRow):
        super().__init__("copy")
        self.row = row

    def on_click(self, event) -> None:
        event.stop()
        copy_text(self.app, self.row.raw)
        self.update("copied")
        self.add_class("copied")          # stays up while it says copied, even if the mouse has moved on
        self.set_timer(1.5, lambda: (self.update("copy"), self.remove_class("copied")))


class BubbleRow(SmokeLines, Horizontal):
    """One message, pushed to its side: yours right, AUTOGOD's left (opposite sides, like a text thread). The row is
    as wide as the chat, which reaches into the side smoke: the space the bubble leaves shows the smoke, not black."""
    DEFAULT_CSS = """
    BubbleRow { height: auto; margin: 1 0 0 0; }
    BubbleRow.mine { align-horizontal: right; }
    """

    def __init__(self, content, mine: bool, label: str):
        super().__init__(classes="mine" if mine else "bot")
        self.bubble = Bubble(content, classes="mine" if mine else "bot")
        self.bubble.border_title = tag(label, right=mine)
        self.bubble.styles.min_width = len(label) + 10   # the name in the top edge never gets cut
        self.raw = content.plain if isinstance(content, Text) else str(content)
        self.mine = mine

    def compose(self):
        if self.mine:
            yield CopyBtn(self)
            yield self.bubble
        else:                                   # AUTOGOD's label on the right of the bubble, mirroring the user's
            yield self.bubble
            self.copy_btn = CopyBtn(self)
            self.copy_btn.display = getattr(self, "copy_shown", False)
            yield self.copy_btn

    def on_enter(self, event) -> None:
        self.add_class("hot")             # the mouse is on this message or its copy label: show the label

    def on_leave(self, event) -> None:
        self.set_class(self.is_mouse_over, "hot")    # a Leave from a child while still over the row keeps it

    def on_resize(self, event) -> None:
        """The bubble's 100% max-width ignores the copy label beside it, so a long message ran past the column and got
        clipped (right edge, last words, title). Leave room for the label: 'copied' (6) + its padding (2)."""
        self.bubble.styles.max_width = max(self.bubble.styles.min_width.value if self.bubble.styles.min_width else 12,
                                           event.size.width - 8)

    def show_copy(self) -> None:
        """Show the copy label once the message is final (AUTOGOD's, after it finishes streaming)."""
        self.copy_shown = True                  # done() can run before compose: compose reads this
        btn = getattr(self, "copy_btn", None)
        if btn is not None:
            btn.display = True


def user_label(name: str = "") -> str:
    """The word on their own bubbles: config.yaml's `name` in capitals, YOU when no name is set."""
    return (" ".join(str(name or "").split()) or "you").upper()


class UserMsg(BubbleRow):
    def __init__(self, text: str, queued: bool = False, who: str = ""):
        super().__init__(Text(text), True, user_label(who) + ("  (queued)" if queued else ""))


class TurnRule(SmokeLines, Horizontal):
    """A faint line across the chat before each of their messages after the first, with the time they sent it:
    `──── 8:42 PM ────` (`Nov 11, 8:42 PM` on another day), so one request never bleeds into the next. The row paints
    the smoke like a message row does; the line is drawn over it."""
    DEFAULT_CSS = """
    TurnRule { height: 1; margin: 2 0 0 0; }
    TurnRule Static { width: 1fr; height: 1; }
    """

    def __init__(self, ts: float = 0.0):
        super().__init__()
        self.when = ""
        if ts:
            import datetime as dt
            d = dt.datetime.fromtimestamp(ts)
            hm = d.strftime("%I:%M %p").lstrip("0")
            self.when = hm if d.date() == dt.date.today() else f"{d.strftime('%b')} {d.day}, {hm}"

    def compose(self):
        yield _Line(self.when)


class _Line(Static):
    def __init__(self, when: str):
        super().__init__("")
        self.when = when

    def render(self) -> Text:
        w = self.size.width
        label = f"  {self.when}  " if self.when else ""
        left = max(0, (w - len(label)) // 2)
        t = Text("─" * left, style=DIM_EDGE, no_wrap=True)
        t.append(label, style=MUTED)
        t.append("─" * max(0, w - left - len(label)), style=DIM_EDGE)
        return t


class Notice(Static):
    """One boxed line in the chat. A warning that can be fixed ends in a FIX line; a click on it calls app.fix_error(text)
A turn that stopped short gets a CONTINUE line instead (go=). The mark is a word on reversed
    text, so it never leans on colour alone."""
    DEFAULT_CSS = f"""
    Notice {{ color: {MUTED}; padding: 0 1; margin: 1 0 0 0; {chrome()} width: auto; max-width: 100%; }}
    Notice.warn {{ color: {ACCENT}; text-style: bold; border: heavy {ACCENT}; }}
    Notice.fixable:hover {{ color: {INK}; }}
    """
    FIX_MARK = " FIX "
    GO_MARK = " CONTINUE "

    def __init__(self, text: Text, fix: str = "", go=None, mark: str = "", hint: str = ""):
        if fix or go:
            text = text.copy()
            if text.plain:
                text.append("\n")
            text.append(self.FIX_MARK if fix else mark or self.GO_MARK, style="bold reverse")
            text.append("  click: a new chat tries to fix this" if fix else f"  {hint or 'click: the model picks up where it stopped'}",
                        style=DIM)
        super().__init__(text)
        self.fix = fix                      # the text to fix; "" = no FIX line
        self.go = None if fix else go       # CONTINUE: called on a click (app.continue_turn); a FIX line wins
        self.set_class(bool(fix or go), "fixable")

    def on_click(self, event) -> None:
        if not (self.fix or self.go):
            return
        at = event.get_content_offset(self)              # inside the box only: the border and padding are not the mark
        if at is not None and at.y == self.content_size.height - 1:
            event.stop()
            if self.fix:
                self.app.fix_error(self.fix)
            else:
                self.go()


class MemCard(Static, can_focus=True):
    """Lines AUTOGOD offers for MEMORY.md, each with its own yes / no. y or enter keeps the marked line, n or
    delete drops it, up/down moves, esc drops what is left; a click on a line keeps it, a right click drops it.
    Nothing is saved here: the app is told per line through keep(line) and it does the writing."""
    DEFAULT_CSS = f"""
    MemCard {{ height: auto; width: auto; max-width: 100%; margin: 1 0 0 4; padding: 0 1; border-left: outer {BOX_EDGE};
              background: {CARD}; }}
    MemCard:focus {{ border-left: heavy {ACCENT}; background: {T('#12161a')}; }}
    """

    def __init__(self, lines: list[str], keep, done):
        super().__init__("")
        self.lines, self.keep, self.done = lines, keep, done
        self.state = ["" for _ in lines]          # "" waiting, "yes", "no"
        self.cur = 0
        self.refresh_text()

    def refresh_text(self) -> None:
        t = Text()
        t.append("remember?  ", style=f"bold {ACCENT}")
        t.append("y keep · n skip · esc skip all · click keeps\n" if self.waiting() else "done\n", style=DIM)
        for i, ln in enumerate(self.lines):
            st = self.state[i]
            mark = "[kept]" if st == "yes" else "[skip]" if st == "no" else "[y/n]"
            on = i == self.cur and not st
            t.append(("> " if on else "  ") + mark + " ", style=f"bold {ACCENT}" if on else DIM)
            t.append(ln + ("\n" if i < len(self.lines) - 1 else ""),
                     style=INK if on else DIM if st == "no" else MUTED)
        self.update(t)

    def waiting(self) -> list[int]:
        return [i for i, s in enumerate(self.state) if not s]

    def decide(self, i: int, yes: bool) -> None:
        if self.state[i]:
            return
        self.state[i] = "yes" if yes else "no"
        if yes:
            self.keep(self.lines[i])
        w = self.waiting()
        if w:
            self.cur = next((j for j in w if j > i), w[0])
        self.refresh_text()
        if not w:
            self.done()

    def on_key(self, event) -> None:
        k, w = event.key, self.waiting()
        if not w:
            return
        if k in ("y", "enter"):
            self.decide(self.cur, True)
        elif k in ("n", "delete", "backspace"):
            self.decide(self.cur, False)
        elif k in ("up", "down"):
            self.cur = w[(w.index(self.cur) + (1 if k == "down" else -1)) % len(w)] if self.cur in w else w[0]
            self.refresh_text()
        elif k == "escape":
            for i in w:
                self.decide(i, False)
        elif event.character and event.character.isprintable():
            box = cast("PromptInput", self.app.query_one("#prompt"))      # they are typing something else: hand the key to the box
            box.focus()
            box.insert_text_at_cursor(event.character)
        else:
            return
        event.stop()
        event.prevent_default()

    def line_at(self, y: int) -> int:
        """Which memory line is drawn on row y of the card, or -1. A long line wraps onto more rows, so row and line
        are not the same number: counted as one row each, a click below a wrapped line decided the line after the
        one they clicked (kept or skipped the wrong memory)."""
        width = max(1, self.content_size.width or self.size.width)
        row = 1                                   # row 0 is the "remember?" line
        for i, ln in enumerate(self.lines):
            rows = len(Text("> [y/n] " + ln).wrap(self.app.console, width)) or 1
            if row <= y < row + rows:
                return i
            row += rows
        return -1

    def on_click(self, event) -> None:
        i = self.line_at(event.y)
        if 0 <= i < len(self.lines) and not self.state[i]:
            self.cur = i
            self.decide(i, event.button != 3)    # click keeps, right click skips
            event.stop()


class Thinking(Static, can_focus=True):
    """A slim one-row strip: 'thinking 4.2 s'. Live it spins and counts (driven by the shared motion
    timer); done it settles. Click or enter unfolds the reasoning."""
    DEFAULT_CSS = f"""
    Thinking {{ color: {THINK}; height: auto; padding: 0 1; margin: 1 0 0 4; width: auto; max-width: 100%;
               border-left: outer {EDGE_LO}; background: {CARD}; }}
    Thinking:hover {{ border-left: outer {ACCENT}; color: {INK}; }}
    Thinking:focus {{ border-left: heavy {ACCENT}; color: {INK}; background: {T('#12161a')}; }}
    Thinking.infold {{ margin: 0 0 0 2; border-left: solid {RAIL}; background: transparent; }}
    Thinking.infold.under {{ margin: 0 0 0 4; }}
    Thinking.infold.last {{ border-bottom: solid {RAIL}; }}
    Thinking.infold:hover {{ border-left: solid {ACCENT}; }}
    Thinking.infold.opened, Thinking.infold:focus {{ border-left: heavy {ACCENT}; background: {PANEL}; }}
    """
    def __init__(self):
        super().__init__("")
        self.buf: list[str] = []
        self.t0 = time.perf_counter()
        self.t1 = 0.0
        self.spent = 0.0     # seconds from earlier back-to-back thinking steps folded into this strip
        self.open = False
        self.restored = False
        self.frame = 0
        self.peek = ""       # the calm preview: last few whole words, swapped at most once a second
        self.peek_at = 0.0

    PEEK_WORDS = 8
    PEEK_EVERY = 1.0     # seconds between preview swaps, so words don't fly by at token speed

    def preview(self) -> str:
        now = time.perf_counter()
        if now - self.peek_at >= self.PEEK_EVERY or not self.peek:
            text = "".join(self.buf)
            words = text.split()
            if words and text and not text[-1].isspace():
                words = words[:-1]        # the newest word is still arriving; leave it out
            words = words[-self.PEEK_WORDS:]
            if words:
                self.peek, self.peek_at = "… " + " ".join(words), now
        return self.peek

    def resume(self) -> None:
        """Another thinking step right after this one, with nothing visible between: keep counting here."""
        if self.t1:
            self.spent += self.t1 - self.t0
        self.t0, self.t1 = time.perf_counter(), 0.0
        if self.buf:
            self.buf.append("\n\n")

    @property
    def live(self) -> bool:
        return not self.t1

    def add(self, d: str) -> None:
        self.buf.append(d)   # the motion timer redraws; no work per token

    def tick(self, frame: int) -> bool:
        self.frame = frame
        if self.display:          # tucked in a closed fold nobody sees it: the fold's own line shows the preview
            self.redraw()
        return self.live

    def done(self) -> None:
        if not self.t1:
            self.t1 = time.perf_counter()
        self.redraw()

    def redraw(self) -> None:
        secs = self.spent + (self.t1 or time.perf_counter()) - self.t0
        took = "" if self.restored else f" {secs:.1f} s"
        if self.live:
            head = dots(self.frame, WHITE, DIM)
            head.append(f" thinking{took}", style=f"bold {INK}")
            if not self.open:
                head.append("   " + self.preview(), style=f"{THINK} italic")
        else:
            head = Text("▾ " if self.open else "▸ ", style=f"bold {ACCENT}")
            head.append(f"thinking{took}", style=THINK)
        if self.open:             # the whole reasoning is joined only when it is shown
            head.append("\n" + ("".join(self.buf).strip() or "(no reasoning text)"), style=f"{THINK} italic")
        self.update(head)

    def on_click(self) -> None:
        kept(self, self.toggle)

    def key_enter(self) -> None:
        kept(self, self.toggle)

    def toggle(self) -> None:
        self.open = not self.open
        self.set_class(self.open, "opened")
        self.redraw()


def is_update(text: str) -> bool:
    """Text written on the way to a tool call is an update ("checking the config"), not an answer: short, one paragraph,
    no code. A long plan or anything with a code block keeps its bubble."""
    t = (text or "").replace("\r\n", "\n").strip()
    return bool(t) and len(t) <= 300 and "```" not in t and "\n\n" not in t


class Answer(BubbleRow):
    """AUTOGOD's live bubble: the reply grows inside it while it streams. An update on the way to a tool call
    becomes a plain line with a dot instead (as_update)."""
    DEFAULT_CSS = """
    Answer.update { margin: 1 0 0 0; }
    Answer.update Bubble.bot, Answer.live Bubble.bot { border: none; padding: 0 1 0 0; }   /* the dot sits on the bubbles' left edge */
    Answer.live { margin: 1 0 0 0; }
    """
    md = ""                                     # a finished reply's markdown, and the width it was drawn at
    md_w = 0
    md_sized = False       # its first real size has been drawn (that one is never put off)
    md_later = None        # the timer for a redraw put off while the window is being dragged
    MD_SETTLE = 0.15       # seconds without a resize before the off-screen answers are redrawn

    def __init__(self, label: str = "AUTOGOD"):
        super().__init__(Text(""), False, label)
        self.buf: list[str] = []
        self._last = 0.0

    def add(self, d: str) -> None:
        self.buf.append(d)
        now = time.perf_counter()
        if now - self._last > 0.05:
            self._last = now
            said = "".join(self.buf).strip()
            if said and self.has_class("live") and not is_update(said):
                self.remove_class("live")   # too long to settle as an update line: it is an answer, so its frame goes on now
            self.bubble.update(self.live_text())

    def live_text(self) -> Text:
        t = Text()
        if self.has_class("live"):          # streams as the update line it may settle as: the dot, no frame
            t.append("● ", style=f"bold {ACCENT}")     # appended: as the Text's own style it turned the whole reply bold blue
        t.append("".join(self.buf).strip())
        return t

    def done(self) -> None:
        self.remove_class("live")
        if self.has_class("update"):      # already settled as a `● doing this` line (as_update). A stop mid-tool closed
            return                        # every open stream, this one too, and it came back as a bubble with a copy label
        t = "".join(self.buf).strip()
        self.raw = t
        if t:
            self.show_copy()
        if t and any(h in "\n" + t for h in MD_HINTS):  # markdown only when it has some; plain text keeps the bubble snug
            self.md = t
            self.draw_md()
        else:
            self.bubble.update(Text(t))

    def _md_width(self) -> int:
        return max(20, (self.size.width or self.app.size.width) - 12)

    def draw_md(self) -> None:
        """The finished markdown as Text the width the bubble has (the row less the copy label, frame and padding)."""
        w = self._md_width()
        if w != self.md_w:
            self.md_w = w
            self.bubble.update(md_text(self.md, w))

    def on_resize(self, event) -> None:
        super().on_resize(event)
        if not self.md or (self._md_width() == self.md_w and self.md_later is None):
            return                              # only its height changed: nothing to draw again
        # drawn at a fixed width: a wider or narrower chat draws it again. The ones they can see, at once. The rest of
        # a long chat waits until the window has stopped moving: dragging an edge sends a resize per column, and
        # redrawing every answer's markdown on each one (4 ms apiece) froze the app for seconds.
        if not self.md_sized or self._near_screen():
            self.md_sized = True
            if self.md_later is not None:
                self.md_later.stop()
                self.md_later = None
            self.draw_md()
            return
        if self.md_later is not None:
            self.md_later.stop()
        self.md_later = self.set_timer(self.MD_SETTLE, self._draw_md_later)

    def _near_screen(self) -> bool:
        r, scr = self.region, self.screen.size
        return r.y < 2 * scr.height and r.y + r.height > -scr.height    # on screen, or within a screen of it

    def _draw_md_later(self) -> None:
        self.md_later = None
        self.draw_md()

    def as_update(self) -> None:
        """Settle as one plain line, `● checking the config`: no frame, no name, no copy label."""
        t = " ".join("".join(self.buf).split())
        self.raw = t
        self.add_class("update")
        self.remove_class("live")
        self.bubble.styles.border = None
        self.bubble.border_title = None
        self.bubble.styles.min_width = None
        line = Text("● ", style=f"bold {ACCENT}")
        line.append(t, style=INK)
        self.bubble.update(line)


def _args(raw: str) -> dict:
    try:
        a = json.loads(raw or "{}")
        return a if isinstance(a, dict) else {}
    except json.JSONDecodeError:
        return {}


def _bad_args(raw: str) -> bool:
    """True when the call has arguments that are not a JSON object (shown as "(bad args)", not a blank title)."""
    if not (raw or "").strip():
        return False
    try:
        return not isinstance(json.loads(raw), dict)
    except json.JSONDecodeError:
        return True


def why_of(raw: str) -> str:
    """The plain words a call says it is for (its why), one line."""
    return " ".join(str(_args(raw).get("why") or "").split())[:120]


def card_title(name: str, raw: str) -> str:
    a = _args(raw)
    v = VERBS.get(name, name.upper() or "TOOL")
    if _bad_args(raw):
        return f"{v} (bad args)"
    if name == "bash":
        if why_of(raw):
            return f"RUN {why_of(raw)}"              # what it is for; the command itself shows when the card opens
        c = (a.get("command") or "").strip().splitlines()
        return f"RUN {c[0][:110] if c else ''}"
    if name == "grep":
        return f"GREP {a.get('pattern', '')}" + (f"  in {a['path']}" if a.get("path") else "")
    if name == "web_fetch":
        return f"FETCH {a.get('url', '')}"
    if name == "guide" and str(a.get("action") or "").lower() in ("save", "patch"):
        return f"GUIDE {str(a['action']).lower()} {a.get('name', '')}"   # writing one, not opening one
    if name.startswith("mcp__"):                         # mcp__chrome__click -> CHROME click
        server, _, tool = name[5:].partition("__")
        return f"{server.upper()} {tool}"
    return f"{v} {a.get('path', '.' if name == 'list' else '')}"


def arg_line(name: str, raw: str) -> str:
    """The call's own arguments in one plain line: which file, pattern or command."""
    a = _args(raw)
    if _bad_args(raw):
        return "(bad args)"
    if name == "bash":
        c = (a.get("command") or "").strip().splitlines()
        return "command: " + c[0][:100] if c else ""
    if name == "grep":
        return f"pattern: {a.get('pattern', '')}" + (f", in {a['path']}" if a.get("path") else "")
    if a.get("path"):
        return f"file: {a['path']}"
    return ", ".join(f"{k}: {str(v)[:40]}" for k, v in list(a.items())[:3])


def step_note(text: str) -> str:
    """Last sentence or two of the round's visible text, ~200 chars. The <plan> block is not the reason."""
    t = text or ""
    if "</plan>" in t:
        t = t.split("</plan>", 1)[1]
    t = " ".join(t.split())
    if len(t) <= 200:
        return t
    out = " ".join(re.split(r"(?<=[.!?:])\s+", t)[-2:])
    return out if len(out) <= 200 else "..." + out[-197:]


class ToolCard(Static, can_focus=True):
    """EDIT file / RUN command card. The result is folded; click or enter opens it."""
    DEFAULT_CSS = f"""
    ToolCard {{ background: {PANEL}; {chrome()} padding: 0 1; margin: 1 0 0 0; color: {MUTED};
               width: auto; max-width: 100%; }}
    ToolCard:hover {{ border: solid {ACCENT}; }}
    ToolCard:focus {{ {chrome("heavy", lit=True)} }}
    ToolCard.infold {{ border: none; border-left: solid {RAIL}; margin: 0 0 0 2; background: transparent; }}
    ToolCard.infold.under {{ margin: 0 0 0 4; }}
    ToolCard.infold.last {{ border-bottom: solid {RAIL}; }}
    ToolCard.infold:hover {{ border: none; border-left: solid {ACCENT}; color: {INK}; }}
    ToolCard.infold.last:hover {{ border-bottom: solid {RAIL}; }}
    ToolCard.infold.opened, ToolCard.infold:focus {{ border: none; border-left: heavy {ACCENT}; background: {PANEL};
                                                   color: {INK}; }}
    ToolCard.infold.last.opened, ToolCard.infold.last:focus {{ border-bottom: solid {RAIL}; }}
    """

    def __init__(self, name: str, raw_args: str, note: str = ""):
        super().__init__("")
        self.name_, self.raw, self.note = name, raw_args, note
        self.title = card_title(name, raw_args)
        self.status = "running"
        self.summary = ""
        self.body = ""
        self.live_tail = ""          # a running command's newest lines (filled by the app while the card is open)
        self.open = False
        self.frame = 0               # the live dots' step while it runs (set by its Fold's tick)
        self._bits = None            # fold_bits' answer for self.raw
        self.redraw()

    def fold_bits(self) -> tuple[str, int]:
        """(file name, lines of content) out of the arguments, for the fold line over this card. Read once: the
        fold redraws on every card it adopts and five times a second while it works, and parsing every card's JSON
        each time (whole file bodies, for writes) made a long chat slow to load."""
        if self._bits is None or self._bits[0] is not self.raw:
            a = _args(self.raw)
            base = str(a.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1] or "a file"
            self._bits = (self.raw, base, len(str(a.get("content") or "").split("\n")))
        return self._bits[1], self._bits[2]

    def finish(self, result) -> None:
        self.status = result.status
        self.summary = result.extra.get("summary", "")
        a = _args(self.raw)
        if self.name_ == "edit" and result.extra.get("diff"):
            self.body = result.extra["diff"]
        elif self.name_ == "write" and result.ok:
            c = str(a.get("content") or "")
            lines = c.split("\n")
            self.body = "\n".join(lines[:40]) + (f"\n[... {len(lines) - 40} more lines]" if len(lines) > 40 else "")
        else:
            self.body = result.text
        self.redraw()

    def redraw(self) -> None:
        t = Text(no_wrap=False)
        verb, _, rest = self.title.partition(" ")
        t.append(verb + " ", style=f"bold {ACCENT}")
        t.append(rest, style=INK)
        st = self.status
        if st == "BACKGROUND":          # not a failure: the command moved to the background and is still going
            t.append("   ⚙ background", style=f"bold {INK}")
        else:
            if st == "running":
                t.append("   running ", style=f"bold {INK}")
                t.append(dots(self.frame, WHITE, DIM))
            elif st.startswith("OK"):   # OK, or "OK (no match)": an empty search is not an alarm, so no tag
                t.append(f"   {st}", style=f"bold {INK}")
            else:                       # the tag's own padding, so it never runs into the title before it
                t.append("   ")
                t.append(f" {st} ", style=FAIL_TAG)
        if self.summary:
            t.append(f"  {self.summary}", style=DIM)
        if self.body or self.status == "running" and self.name_ == "bash":
            t.append("   v" if self.open else "   >", style=DIM)
        if self.open:
            why = " | ".join(x for x in (self.note, arg_line(self.name_, self.raw)) if x)
            if why:
                t.append("\nfor: " + why, style=DIM)
        if self.open and not self.body and self.live_tail:
            t.append("\n" + self.live_tail + "\n(still running)", style=MUTED)
        if self.open and self.body:
            lines = self.body.split("\n")
            shown = lines[:80]
            t.append("\n" + "\n".join(shown), style=MUTED)
            if len(lines) > 80:
                t.append(f"\n[... {len(lines) - 80} more lines]", style=DIM)
        self.update(t)

    def on_click(self) -> None:
        kept(self, self.toggle)

    def key_enter(self) -> None:
        kept(self, self.toggle)

    def toggle(self) -> None:
        self.open = not self.open
        self.set_class(self.open, "opened")
        self.redraw()


FOLD_COUNTS = {             # tool -> (verb, one, many): `ran 3 commands`
    "bash": ("ran", "command", "commands"), "read": ("read", "file", "files"), "list": ("listed", "folder", "folders"),
    "grep": ("ran", "code search", "code searches"), "web_search": ("ran", "web search", "web searches"),
    "web_fetch": ("read", "web page", "web pages"),
    "vault_search": ("ran", "vault search", "vault searches"), "guide": ("opened", "guide", "guides"),
    "map": ("read", "folder map", "folder maps"), "gripe": ("noted", "gripe", "gripes"), "job": ("checked", "job", "jobs")}
FOLD_NAMED = {"edit": "edited", "write": "wrote"}      # changes name their files: `edited app.py, widgets.py`


PATH_RE = re.compile(r"(?<![\w/@.-])((?:[A-Za-z]:[\\/]|~[\\/]|\.{0,2}[\\/])?[\w.-]+(?:[\\/][\w.-]+)*\.[A-Za-z0-9]{1,6})(?::(\d+))?")


def paths_in(text: str, cwd, ok=lambda p: True, most: int = 6) -> list[tuple[str, int]]:
    """Files named in a reply that really exist (relative to cwd, or absolute), with a line number when one follows
    (`app.py:120`). At most `most`, in the order they appear; ok() filters out blocked ones."""
    from pathlib import Path
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for m in PATH_RE.finditer(text or ""):
        raw, line = m.group(1), int(m.group(2) or 0)
        p = Path(raw).expanduser()
        p = p if p.is_absolute() else Path(cwd) / p
        try:
            if not p.is_file() or not ok(p):
                continue
            key = str(p.resolve())
        except OSError:
            continue
        if key not in seen:
            seen.add(key)
            out.append((key, line))
        if len(out) >= most:
            break
    return out


class FileChip(Static):
    """One file a reply named: click opens it (VS Code at the line when it is installed, else the file's own app)."""
    DEFAULT_CSS = f"""
    FileChip {{ width: auto; height: 1; padding: 0 1; margin: 0 1 0 0; color: {DIM}; }}
    FileChip:hover {{ color: {ACCENT}; text-style: bold underline; }}
    """

    def __init__(self, path: str, line: int = 0):
        from pathlib import Path
        super().__init__("↗ " + Path(path).name + (f":{line}" if line else ""))
        self.path, self.line = path, line

    def on_click(self, event) -> None:
        import os
        import shutil
        import subprocess
        import sys
        event.stop()
        code = shutil.which("code")
        try:
            if code:
                subprocess.Popen([code, "-g", f"{self.path}:{self.line or 1}"], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            elif hasattr(os, "startfile"):
                os.startfile(self.path)                       # type: ignore[attr-defined]
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.Popen([opener, self.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.app.notify(f"Couldn't open it: {e}", severity="warning")


CODE_RE = re.compile(r"```([\w+#.-]*)[^\n]*\n(.*?)```", re.S)


def code_blocks(text: str, most: int = 6) -> list[tuple[str, str]]:
    """(language, code) for each fenced block in a reply, at most `most`."""
    return [(m.group(1) or "", m.group(2).rstrip("\n")) for m in CODE_RE.finditer(text or "")][:most]


class CodeChip(Static):
    """Copy one code block of a reply: `⧉ copy python`."""
    DEFAULT_CSS = f"""
    CodeChip {{ width: auto; height: 1; padding: 0 1; margin: 0 1 0 0; color: {DIM}; }}
    CodeChip:hover {{ color: {ACCENT}; text-style: bold underline; }}
    """

    def __init__(self, lang: str, code: str, n: int, many: bool):
        super().__init__(f"⧉ copy {lang or 'code'}" + (f" {n}" if many else ""))
        self.code = code

    def on_click(self, event) -> None:
        event.stop()
        copy_text(self.app, self.code)


class FileChips(Horizontal):
    """The row under a finished reply: the files it named (click opens) and its code blocks (click copies)."""
    DEFAULT_CSS = "FileChips { height: 1; width: 100%; margin: 0 0 0 1; }"

    def __init__(self, found: list[tuple[str, int]], code: list[tuple[str, str]] | None = None):
        code = code or []
        super().__init__(*(FileChip(p, n) for p, n in found),
                         *(CodeChip(lang, body, i, len(code) > 1) for i, (lang, body) in enumerate(code, 1)))


class JumpHint(Static):
    """`↓ new below`: shown over the chat bar while they read further up and something new arrives. Click to jump."""

    def on_click(self) -> None:
        self.app.jump_down()


class Fold(Static, can_focus=True):
    """A stretch of work between two things AUTOGOD said, folded into one dim line: `ran 3 commands, read 2 files ·
    thought 12s`. The tool cards and thinking strips stay in the chat right after it, hidden; click or enter shows
    them (each still opens on its own) and folds them away again. A failure is spelled out (`· 1 failed`, on a gray block),
    never shown by colour alone."""
    DEFAULT_CSS = f"""
    Fold {{ color: {THINK}; height: 1; padding: 0 1; margin: 1 0 0 0; width: auto; max-width: 100%;
           text-wrap: nowrap; text-overflow: ellipsis; border-left: outer {EDGE_LO}; }}
    Fold.under {{ margin: 0 0 0 2; }}   /* the details of the update right above it: tucked under, no blank row */
    Fold:hover {{ border-left: outer {ACCENT}; color: {INK}; }}
    Fold:focus {{ border-left: heavy {ACCENT}; color: {INK}; background: {T('#12161a')}; }}
    Fold.opened {{ border-left: heavy {ACCENT}; color: {INK}; }}   /* what he opened stays marked, by weight too */
    """
    reveal = False       # ctrl+o: every fold open, thinking-only ones shown too (new ones open that way)

    def __init__(self):
        super().__init__("")
        self.items: list = []
        self.rounds: set[int] = set()     # which model rounds put something here (`· 5 steps` from 3 on)
        self.open = Fold.reveal
        self.frame = 0
        self.was_live = False             # it showed while thinking: it stays, so the lines above never drop a row
        self.set_class(self.open, "opened")

    def adopt(self, w, rnd: int | None = None):
        """A card or strip that belongs to this stretch: shown only while the fold is open. rnd = its model round."""
        self.items.append(w)
        if rnd is not None:
            self.rounds.add(rnd)
        w.fold = self
        w.display = self.open
        w.add_class("infold")           # its rows hang off this line, on the rail, one step in
        w.set_class(self.has_class("under"), "under")
        for x in self.items[:-1]:
            x.remove_class("last")
        w.add_class("last")             # the rail turns the corner under the newest one
        self.redraw()
        return w

    @property
    def live(self) -> bool:
        return any((isinstance(w, ToolCard) and w.status == "running") or (isinstance(w, Thinking) and w.live)
                   for w in self.items)

    def summary(self) -> tuple[str, str]:
        """(what was done, what went wrong) in plain words: `read app.py, edited widgets.py +12 -3, ran 2 commands ·
        thought 8s · 5 steps` and `1 failed: checking the dump size (exit 1)`."""
        counts: dict[str, int] = {}
        reads: list[str] = []
        named: dict[str, dict[str, list[int]]] = {}       # edit/write -> file -> [added, removed]
        bad: dict[str, int] = {}
        why_bad = ""
        bg = 0
        secs, thought = 0.0, False
        for w in self.items:
            if isinstance(w, Thinking):
                thought = True
                if not w.restored:
                    secs += w.spent + (w.t1 or time.perf_counter()) - w.t0
                continue
            n = w.name_
            base, wrote = w.fold_bits()
            counts[n] = counts.get(n, 0) + 1
            if n == "read" and base not in reads:
                reads.append(base)
            if n in FOLD_NAMED and w.status != "running":
                size = named.setdefault(n, {}).setdefault(base, [0, 0])
                m = re.fullmatch(r"\+(\d+) -(\d+)", w.summary or "")
                if m:                                         # an edit says +added -removed
                    size[0] += int(m.group(1))
                    size[1] += int(m.group(2))
                elif n == "write" and w.status == "OK":
                    size[0] += wrote
            if w.status == "BACKGROUND":
                bg += 1
            elif not ok_status(w.status):
                k = w.status.lower()
                bad[k] = bad.get(k, 0) + 1
                if not why_bad:
                    verb, _, rest = w.title.partition(" ")
                    what = why_of(w.raw) or f"{verb.lower()} {rest}".strip() or n
                    why_bad = what[:60] + (f" ({w.summary})" if w.summary else "")
        parts = []
        for n, k in counts.items():
            if n in FOLD_NAMED:
                continue
            if n == "read" and len(reads) <= 2:
                parts.append("read " + ", ".join(reads))
                continue
            if n == "read":
                k = len(reads)                     # files, not calls: three files read twice each is 3, not 6
            verb, one, many = FOLD_COUNTS.get(n, ("used", n or "tool", n or "tool"))
            if n.startswith("mcp__"):                   # ran 3 chrome actions
                srv = n[5:].partition("__")[0]
                verb, one, many = "ran", f"{srv} action", f"{srv} actions"
            parts.append(f"{verb} {k} {one if k == 1 else many}" if n in FOLD_COUNTS or k == 1 or n.startswith("mcp__")
                         else f"used {n} {k} times")
        for n, files in named.items():
            shown = [f + (f" +{p} -{q}" if n == "edit" and (p or q) else f" +{p}" if p else "") for f, (p, q) in
                     list(files.items())[:3]]
            parts.append(f"{FOLD_NAMED[n]} " + ", ".join(shown) + (f" +{len(files) - 3} more" if len(files) > 3 else ""))
        did = ", ".join(parts)
        # still thinking: the live line under the chat already says `thinking 4s`, so only the finished time goes here
        # (it said thinking twice, one line above the other)
        if thought and not any(isinstance(w, Thinking) and w.live for w in self.items):
            t = "thought" + (f" {secs:.0f}s" if secs >= 1 else "")
            did = f"{did} · {t}" if did else t
        if bg:
            did += f" · {bg} in background"
        if len(self.rounds) >= 3:
            did += f" · {len(self.rounds)} steps"
        worse = ", ".join(f"{k} {v}" for v, k in bad.items())
        return did, worse + (f": {why_bad}" if worse and why_bad else "")

    def tick(self, frame: int) -> bool:
        live = self.live
        if frame % 5 and live:           # the dots step every 5 frames; nothing else here moves faster
            return live
        self.frame = frame
        self.redraw()
        if self.open:
            for w in self.items:
                if isinstance(w, ToolCard) and w.status == "running":
                    w.frame = frame
                    w.redraw()
        return live

    def redraw(self) -> None:
        # finished thinking alone is not worth a line; live it shows, so the top says what the bottom line says
        live = self.live
        self.was_live = self.was_live or live
        tools = any(isinstance(w, ToolCard) for w in self.items) or (Fold.reveal and bool(self.items)) or self.was_live
        if self.display != tools:
            self.display = tools
        did, bad = self.summary()
        th = next((w for w in reversed(self.items) if isinstance(w, Thinking) and w.live), None) if live else None
        peek = th.preview() if th is not None and not self.open else ""
        if live:
            t = dots(self.frame, WHITE, DIM)
            if did or not peek:          # only thinking so far: the dots and its last few words say it
                t.append(" " + (did or "working"), style=f"bold {INK}")
        else:
            t = Text("▾ " if self.open else "▸ ", style=f"bold {ACCENT}")
            t.append(did or "worked", style=THINK)
        if bad:
            t.append("  ")
            t.append(f" {bad} ", style=FAIL_TAG)
        if peek:                               # thinking right now: its last few words, after anything that failed
            t.append(("   " if did or bad else " ") + peek, style=f"{THINK} italic")
        self.update(t)

    def on_click(self) -> None:
        kept(self, self.toggle)

    def key_enter(self) -> None:
        kept(self, self.toggle)

    def toggle(self) -> None:
        self.open = not self.open
        self.set_class(self.open, "opened")
        for w in self.items:
            w.display = self.open
            if self.open and isinstance(w, Thinking):   # a hidden strip skips its ticks: draw it as it is now
                w.redraw()
        self.redraw()


class StageCard(Static, can_focus=True):
    """PLAN (from the model's <plan>) or REVIEW (an old chat's self-review of a turn's diff): a boxed card
    on AUTOGOD's side with the word in its border. Click or enter folds a REVIEW's diff."""
    DEFAULT_CSS = f"""
    StageCard {{ width: auto; max-width: 100%; height: auto; padding: 0 1; margin: 1 0 0 0; color: {INK};
                {chrome("heavy")} border-title-color: {ACCENT}; border-title-style: bold; background: {PANEL}; }}
    StageCard:focus {{ {chrome("heavy", lit=True)} }}
    StageCard.slim {{ border: none; border-left: outer {DIM_EDGE}; background: {T('#0e1215')}; color: {MUTED}; max-width: 100%; }}
    StageCard.slim:focus {{ border-left: heavy {ACCENT}; }}
    """

    def __init__(self, kind: str, body: str = ""):
        super().__init__("")
        self.kind, self.body = kind, body
        self.open = False
        if kind == "PLAN":
            self.add_class("slim")
        else:
            self.border_title = tag(kind)
        self.redraw()

    def set(self, body: str) -> None:
        self.body = body
        self.redraw()

    def redraw(self) -> None:
        b = self.body.strip("\n")
        if self.kind == "REVIEW":
            n = b.count("\n") + 1 if b else 0
            t = Text("self-review of this turn's diff", style=f"bold {INK}")
            t.append(f"   {n} lines {'v' if self.open else '>'}", style=DIM)
            if self.open:
                t.append("\n" + b, style=MUTED)
            self.update(t)
        else:
            steps = [ln for ln in b.split("\n") if ln.strip()]
            t = Text(f"{'▾' if self.open else '▸'} PLAN · {len(steps)} steps", style=f"bold {MUTED}")
            if self.open:
                t.append("\n" + b, style=INK)
            self.update(t)

    def on_click(self) -> None:
        kept(self, self.toggle)

    def key_enter(self) -> None:
        self.on_click()

    def toggle(self) -> None:
        self.open = not self.open
        self.redraw()


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:max(1, n - 1)].rstrip() + "…"
