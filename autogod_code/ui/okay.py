"""Their okay in a sharp frame where the chat bar is, in the chat like Claude Code's: no pop-up, nothing goes dark, and the chat
above still scrolls.
Approval is a tool waiting for them, YesNo a plain question. One shows at a time (lock); app._okay is the one that is up.
Keys: up/down and enter, 1-3, y / n / a, esc. A click picks. The picked row is a solid bar with a ▸, never colour alone."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from rich.cells import chop_cells
from rich.text import Text
from textual import events
from textual.widget import Widget

from .widgets import ACCENT, BG, DIM, FIELD, INK, MUTED, WHITE


def up(app) -> Okay | None:
    """The card waiting for them right now."""
    return getattr(app, "_okay", None)


def lock(app) -> asyncio.Lock:
    """Held while a card is up, question cards too: two tools asking at once take turns."""
    if getattr(app, "_okay_lock", None) is None:
        app._okay_lock = asyncio.Lock()
    return app._okay_lock


def show(app, card: Okay, then: Callable[[str], None]) -> Okay:
    """Put the card in the chat bar's place; `then` gets their answer. card.close() takes it down without one."""
    card.then = then
    app._okay = card
    home = app.screen_stack[0]
    row = home.query("#inrow")
    if row:
        row.first().display = False
        home.query_one("#left").mount(card, before=row.first())
    else:
        home.mount(card)
    if hasattr(app, "_place_version"):
        app._place_version()
    card.call_after_refresh(card.focus)
    return card


def keep_newest(app) -> None:
    """The card takes rows from the chat: what was just said stays on screen above it, unless they have scrolled up."""
    if getattr(app, "stick", False) and hasattr(app, "_to_end"):
        app.call_after_refresh(app._to_end)


# the file tools' short reasons, as a sentence
_SAID = {"OUTSIDE PROJECT": "this is outside the project", "SECRET FILE": "this file may hold keys or passwords",
         "HARD-LINKED FILE": "this file has other names, and they change too"}


class Okay(Widget, can_focus=True):
    DEFAULT_CSS = "Okay { height: auto; margin: 1 1 1 1; }"
    SETTLE = 0.6            # seconds with no key before a key on the card is an answer
    TAG = "NEEDS YOUR OK"
    typing = False          # they are typing why not: the app holds the answer clock

    def __init__(self, title: str, detail: str, rows: list[tuple[str, str]], warning: str = "", why: str = "", sel: int = 0):
        super().__init__()
        self.title_, self.detail, self.rows, self.warning, self.why, self.sel = title, detail, rows, warning, why, sel
        self.then: Callable[[str], None] | None = None
        self.top, self.over = 0, 0              # first detail line on show, and how many don't fit
        self.text = ""
        self.hit: dict[int, int] = {}           # drawn line -> row
        self._last_key = time.monotonic()

    # -- the answer ------------------------------------------------------------------------------
    def dismiss(self, v: str = "no") -> None:
        then, self.then = self.then, None
        self.close()
        if then is not None:
            then(v)

    def close(self) -> None:
        app = self.app
        self.then = None
        if up(app) is not self:
            return
        app._okay = None
        self.remove()
        home = app.screen_stack[0]
        if row := home.query("#inrow"):
            row.first().display = True
        if box := home.query("#prompt"):
            box.first().focus()
        if hasattr(app, "_place_version"):
            app._place_version()
        keep_newest(app)

    def on_resize(self) -> None:
        keep_newest(self.app)

    def pick(self, v: str) -> None:
        if v in [r[0] for r in self.rows]:
            self.dismiss(v)

    # -- keys and mouse --------------------------------------------------------------------------
    def on_key(self, e: events.Key) -> None:
        if e.key == "ctrl+c":
            return                              # the app's interrupt: a no, and the turn stops
        if not self.over and e.key in ("pageup", "pagedown"):
            return                              # nothing to scroll here: the chat takes it
        e.prevent_default()
        e.stop()
        # It can come up while they type or dictates, and must not take their letters as answers: "and" once allowed rm
        # -rf
        # for the session, Enter for a half-typed message approved it. Until a short quiet they go on into
        # the prompt box. A click always answers.
        now = time.monotonic()
        if not self.typing and now - self._last_key < self.SETTLE:
            self._last_key = now
            if e.is_printable and e.character and (box := self.app.screen_stack[0].query("#prompt")):
                b = box.first()
                (b.insert_text_at_cursor if hasattr(b, "insert_text_at_cursor") else b.insert)(e.character)
            return
        self._last_key = 0.0
        self.press(e.key, e.character if e.is_printable else None)

    def press(self, k: str, char: str | None) -> None:
        if k in ("up", "down"):
            self.sel = (self.sel + (1 if k == "down" else -1)) % len(self.rows)
        elif k in ("pageup", "pagedown"):
            self.roll(5 if k == "pagedown" else -5)
        elif k == "enter":
            self.pick(self.rows[self.sel][0])
        elif k in ("escape", "n"):
            self.pick("no")
        elif k == "y":
            self.pick("yes")
        elif k == "a":
            self.pick("always")
        elif k.isascii() and k.isdigit() and 1 <= int(k) <= len(self.rows):
            self.pick(self.rows[int(k) - 1][0])
        self.refresh(layout=True)

    def roll(self, by: int) -> None:
        self.top = max(0, min(self.over, self.top + by))
        self.refresh()

    def on_mouse_scroll_down(self, e: events.MouseScrollDown) -> None:
        if self.over:
            e.stop()
            self.roll(2)

    def on_mouse_scroll_up(self, e: events.MouseScrollUp) -> None:
        if self.over:
            e.stop()
            self.roll(-2)

    def on_mouse_move(self, e: events.MouseMove) -> None:
        i = self.hit.get(e.y)
        if i is not None and i != self.sel and not self.typing:
            self.sel = i
            self.refresh()

    def on_click(self, e: events.Click) -> None:
        if (i := self.hit.get(e.y)) is not None:
            self.sel = i
            self.pick(self.rows[i][0])

    # -- drawing ---------------------------------------------------------------------------------
    def lines(self, w: int, room: int) -> list[Text]:
        w = max(24, w)
        inner = w - 4

        def wrapped(s: str, style: str, pad: str = "", fill: bool = False) -> list[Text]:
            out = []
            for ln in s.expandtabs(4).splitlines() or [""]:
                for part in chop_cells(ln, max(8, inner - len(pad))) or [""]:
                    t = Text(pad + part, style=style)
                    if fill:                    # a strip the whole way across
                        t.append(" " * max(0, inner - t.cell_len))
                    out.append(t)
            return out

        out = wrapped(self.title_, f"bold {WHITE}")
        if self.why:
            out += wrapped(f"for: {self.why}", MUTED)
        if self.detail.strip():
            body = wrapped(self.detail.strip("\n"), f"{WHITE} on {FIELD}", " ", True)
            self.over = max(0, len(body) - room)
            self.top = min(self.top, self.over)
            out += [Text(""), *body[self.top:self.top + room]]
            if self.over:       # never a quiet cut: what they okay is all of it
                out += wrapped(f"lines {self.top + 1}-{self.top + room} of {len(body)}  ·  scroll or pgup/pgdn for the rest", f"bold {MUTED}")
        if self.warning:
            because = " · ".join(_SAID.get(p, p) for p in self.warning.split(" · "))
            out += [Text(""), *wrapped(f"Asking because {because}", f"bold {ACCENT}")]
        out.append(Text(""))
        self.hit = {}
        for i, (_, label) in enumerate(self.rows):
            on = i == self.sel
            for ln in wrapped(f"{'▸' if on else ' '} {i + 1}  {label}", f"bold {BG} on {WHITE}" if on else INK, "", True):
                self.hit[len(out) + 1] = i      # + 1: the frame's top line
                out.append(ln)
        if self.typing:
            out += [Text(""), *wrapped(f"why not? {self.text}▌", f"bold {WHITE}")]
            out += wrapped("enter sends it, empty is just a no  ·  esc no", DIM)

        def edge(left: str, right: str, tag: str = "") -> Text:
            t = Text(left + "─" * bool(tag), style=ACCENT)
            t.append(f" {tag} " if tag else "", style=f"bold {WHITE}")
            t.append("─" * (w - 1 - t.cell_len) + right, style=ACCENT)
            return t

        def side(t: Text) -> Text:
            r = Text("│ ", style=ACCENT)
            r.append_text(t)
            r.append(" " * max(0, inner - t.cell_len))
            r.append(" │", style=ACCENT)
            return r
        return [edge("┌", "┐", self.TAG), *(side(t) for t in out), edge("└", "┘")]

    def render(self) -> Text:
        ls = self.lines(self.size.width or 80, max(5, self.app.size.height // 3))
        if self.styles.height is None or self.styles.height.value != len(ls):
            self.styles.height = len(ls)
        return Text("\n").join(ls)


class Approval(Okay):
    """write / edit / bash, a secret read or a press on their screen waits here. No opens a line for why: enter sends it to
    the model with the no, empty is fine. The second row lets this same reason through for the rest of the chat."""

    def __init__(self, req):
        self.req = req
        title, detail = req.title, req.detail
        where, gap, cmd = detail.partition("\n\n")
        if req.tool == "bash" and gap:
            title, detail = f"Run this command {where}?" if where.startswith("in ") else "Run this command?", cmd
        rows = [("yes", "Yes"), ("no", "No, and say why")]
        if req.allow_session:                   # this same reason, not every call of the tool
            rows.insert(1, ("always", "Yes, and don't ask about this again in this chat"))
        super().__init__(title, detail, rows, req.warning, req.why)

    def said_no(self) -> None:
        why = " ".join(self.text.split())[:300]
        self.dismiss(f"no:{why}" if why else "no")

    def pick(self, v: str) -> None:
        if v != "no":
            super().pick(v)
        elif self.typing:                       # a click on No with the line open keeps what they typed
            self.said_no()
        else:
            self.sel, self.typing = len(self.rows) - 1, True
            self.refresh(layout=True)

    def press(self, k: str, char: str | None) -> None:
        if not self.typing:
            super().press(k, char)
            return
        if k == "enter":
            self.said_no()
            return
        if k == "escape":
            self.dismiss("no")
            return
        self.text = self.text[:-1] if k == "backspace" else self.text + (char or "")
        self.refresh(layout=True)

    def on_paste(self, e: events.Paste) -> None:
        if self.typing:
            e.stop()
            self.text += " ".join(e.text.split())
            self.refresh(layout=True)


class YesNo(Okay):
    """A plain question. No is the row it starts on: an Enter by habit does nothing."""
    TAG = "YES OR NO"

    def __init__(self, title: str, detail: str = ""):
        super().__init__(title, detail, [("yes", "Yes"), ("no", "No")], sel=1)


def yes_no(app, title: str, detail: str, then: Callable[[bool], None]) -> None:
    show(app, YesNo(title, detail), lambda v: then(v == "yes"))
