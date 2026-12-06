"""The family welcome: what AUTOGOD is, how to use it, the rules, and a signature (Jack, 2026-11-12: "a setup guide... make
them write their names... stress that it's an extremely powerful tool").

Four pages from autogod_code/family_welcome.md, split on its "## N. Title" lines; whatever is in that file is what shows.
Signing (sign=True) cannot be skipped: Esc does nothing, the last page asks for a full name and posts it to the pool
(family.agree). Read-only (/guide) shows pages 1 to 3 and Esc closes.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Input, Static

from .. import family
from .screens import BOX, BTN
from .widgets import ACCENT, BG, DIM, FIELD, INK, MUTED, WHITE

FILE = Path(__file__).resolve().parent.parent / "family_welcome.md"
HEAD_RE = re.compile(r"^## (?:\d+\.\s*)?(.+?)\s*$")
STRESS = re.compile(r"extremely powerful tool|use it responsibly", re.I)


def sections(text: str | None = None) -> list[tuple[str, str]]:
    """[(title, body)] from the markdown: a new page at each `## ` line."""
    if text is None:
        text = FILE.read_text(encoding="utf-8")
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        m = HEAD_RE.match(line)
        if m:
            out.append((m.group(1), []))
        elif out:
            out[-1][1].append(line)
    return [(t, "\n".join(b).strip()) for t, b in out]


def body_text(body: str) -> Text:
    """The page's words: bullets get a dot, and the stress phrases go bold white."""
    t = Text()
    for i, line in enumerate(body.splitlines()):
        if i:
            t.append("\n")
        if line.startswith("- "):
            line = "  • " + line[2:]
        t.append(line, style=INK)
    for m in STRESS.finditer(t.plain):
        t.stylize(f"bold {WHITE}", m.start(), m.end())
    return t


class FamilyWelcome(Screen[bool]):
    DEFAULT_CSS = f"""
    FamilyWelcome {{ align: center middle; background: {BG}; }}
    #wbox {{ width: 92; max-width: 95%; height: auto; max-height: 95%; {BOX} padding: 1 3; }}
    #wstep {{ color: {DIM}; }}
    #wtitle {{ color: {WHITE}; text-style: bold italic; margin: 1 0; }}
    #wbody {{ color: {INK}; height: auto; margin-bottom: 1; }}
    #wname {{ background: {FIELD}; color: {INK}; border: solid {ACCENT}; margin-bottom: 1; }}
    #werr {{ color: {WHITE}; text-style: bold; height: auto; }}
    #wbtns {{ height: 3; margin-top: 1; }}
    #wdots {{ color: {MUTED}; margin-top: 1; }}
    {BTN}
    """
    AUTO_FOCUS = ""     # focus is set by draw(): the name box on the last page, nothing before it
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "next", "next", show=False),
        Binding("right", "next", "next", show=False),
        Binding("left", "back", "back", show=False),
        Binding("escape", "esc", "close", show=False),
    ]

    def __init__(self, cfg, sign: bool = True):
        super().__init__()
        self.cfg, self.sign = cfg, sign
        self.pages = sections()
        if not sign:
            self.pages = [p for p in self.pages if not p[0].lower().startswith("sign")][:3]
        self.page = 0
        self.busy = False

    @property
    def on_sign(self) -> bool:
        return self.sign and self.page == len(self.pages) - 1

    def compose(self):
        with Vertical(id="wbox"):
            yield Static("", id="wstep")
            yield Static("", id="wtitle")
            yield Static("", id="wbody")
            yield Input(placeholder="your full name", id="wname")
            yield Static("", id="werr")
            with Horizontal(id="wbtns"):
                yield Button("back", id="wback")
                yield Button("next", id="wnext")
                yield Button("I agree", id="wagree")
            yield Static("", id="wdots")

    def on_mount(self):
        for b in ("wback", "wnext"):
            self.query_one("#" + b, Button).can_focus = False
        self.draw()

    def draw(self):
        n = len(self.pages)
        title, body = self.pages[self.page]
        self.query_one("#wstep", Static).update(Text(f"{self.page + 1} / {n}" + ("" if self.sign else "   esc closes")))
        self.query_one("#wtitle", Static).update(Text(title.upper(), style=f"bold italic {WHITE}"))
        self.query_one("#wbody", Static).update(body_text(body))
        self.query_one("#werr", Static).update("")
        sign = self.on_sign
        inp = self.query_one("#wname", Input)
        inp.display = sign
        self.query_one("#wagree", Button).display = sign
        self.query_one("#wnext", Button).display = not sign
        self.query_one("#wnext", Button).label = "done" if (not self.sign and self.page == n - 1) else "next"
        self.query_one("#wback", Button).display = self.page > 0
        dots = Text()
        for i in range(n):
            dots.append("● " if i == self.page else "○ ", style=f"bold {WHITE}" if i == self.page else MUTED)
        self.query_one("#wdots", Static).update(dots)
        if sign:
            inp.focus()
        else:
            self.set_focus(None)

    def action_next(self):
        if self.busy:
            return
        if self.on_sign:
            self.submit()
        elif self.page < len(self.pages) - 1:
            self.page += 1
            self.draw()
        else:
            self.dismiss(True)          # read-only: the last page closes it

    def action_back(self):
        if self.page > 0 and not self.busy and not isinstance(self.focused, Input):
            self.page -= 1
            self.draw()

    def action_esc(self):
        if not self.sign:
            self.dismiss(False)         # signing cannot be skipped

    def on_button_pressed(self, e: Button.Pressed):
        e.stop()
        if e.button.id == "wback":
            self.page = max(0, self.page - 1)
            self.draw()
        elif e.button.id == "wnext":
            self.action_next()
        elif e.button.id == "wagree":
            self.submit()

    def on_input_submitted(self, e: Input.Submitted):
        e.stop()
        self.submit()

    def say(self, words: str):
        self.query_one("#werr", Static).update(Text(words, style=f"bold {WHITE}"))

    def submit(self):
        if self.busy or not self.on_sign:
            return
        name = " ".join(self.query_one("#wname", Input).value.split())
        if not name:
            self.say("Type your full name to agree.")
            return
        self.busy = True
        self.say("Signing...")
        self.run_worker(self._agree(name), group="agree", exit_on_error=False)

    async def _agree(self, name: str):
        try:
            ok, words = await asyncio.to_thread(family.agree, self.cfg, name)
        except Exception:
            ok, words = False, "Something went wrong. Try again."
        self.busy = False
        if ok:
            self.dismiss(True)
            return
        if "rules just changed" in words:
            self.page = max(0, len(self.pages) - 2)     # back to the rules
            self.draw()
        self.say(words)
