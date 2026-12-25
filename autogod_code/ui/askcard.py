"""The ask card (spec: vault Infrastructure/AUTOGOD Ask Card - Spec .md): the model's `ask` tool shows a
question in the chat bar's place. Sharp thin frame, tag on the frame, n/N when stepping through several questions,
2-4 options (label + one-line why), the recommended one first, "other..." always last.
Keys: up/down move, enter pick, 1-4 jump, esc skip, space toggles on a multi-select. The mouse: hover moves the
marker, a click picks (or toggles, on a multi-select). Never colour alone: the picked row
is marked with a ▸ and is the bright one; a multi-select shows [x] / [ ]."""
from __future__ import annotations

import asyncio
import textwrap
import time

from rich.text import Text
from textual import events
from textual.widget import Widget
from textual.widgets import Static

from .widgets import ACCENT, DIM, MUTED, WHITE

OTHER = "other..."


class AskLine(Static):
    """What a finished card leaves in the chat: one line, `▸ seat: v100`."""
    DEFAULT_CSS = f"AskLine {{ height: auto; padding: 0 2; margin: 1 0 0 0; color: {MUTED}; }}"

    def __init__(self, text: Text, **kw):
        super().__init__(text, **kw)
        self.line = text.plain


class AskCard(Widget, can_focus=True):
    DEFAULT_CSS = "AskCard { height: auto; margin: 0 1; }"

    def __init__(self, questions: list[dict], **kw):
        super().__init__(**kw)
        self.qs = questions
        self.qi = 0
        self.sel = 0
        self.checked: set[int] = set()
        self.other = False            # the type-it-yourself box is open
        self.text = ""
        self.answers: list[dict] = []
        self.hit: list[int | None] = []      # drawn line -> the option it belongs to (label or its why line)
        self.done: asyncio.Future = asyncio.get_running_loop().create_future()
        self.touched = time.monotonic()      # their last key, click or mouse move on it

    # -- state ---------------------------------------------------------------------------------
    @property
    def q(self) -> dict:
        return self.qs[min(self.qi, len(self.qs) - 1)] if self.qs else {}

    @property
    def n_rows(self) -> int:
        return len(self.q["options"]) + 1 if self.qs else 0

    def _answer(self, a: dict) -> None:
        self.answers.append(a)
        self.qi += 1
        self.sel, self.checked, self.other, self.text = 0, set(), False, ""
        if self.qi >= len(self.qs) and not self.done.done():
            self.done.set_result(self.answers)
        self.refresh(layout=True)

    def cancel(self) -> None:
        """ctrl+c: every question left is answered `interrupted` and the tool gives up."""
        if not self.done.done():
            rest = [{"interrupted": True} for _ in self.qs[len(self.answers):]]
            self.done.set_result(self.answers + rest)

    def pick(self, i: int) -> None:
        ops = self.q["options"]
        if i >= len(ops):
            self.other, self.text = True, ""
            self.refresh(layout=True)
            return
        self._answer({"picked": [ops[i]["label"]]})

    def confirm(self) -> None:
        ops = self.q["options"]
        if self.sel >= len(ops):
            self.pick(self.sel)
        elif self.q["multi"]:
            idx = sorted(self.checked) or [self.sel]
            self._answer({"picked": [ops[i]["label"] for i in idx]})
        else:
            self.pick(self.sel)

    def on_resize(self) -> None:
        from .okay import keep_newest
        keep_newest(self.app)

    # -- keys ----------------------------------------------------------------------------------
    def give_up(self) -> None:
        """Nobody touched it: every question left is skipped, so a long run goes on without them."""
        if not self.done.done():
            self.done.set_result(self.answers + [{"skipped": True, "away": True} for _ in self.qs[len(self.answers):]])

    def on_key(self, event: events.Key) -> None:
        self.touched = time.monotonic()
        k = event.key
        if k == "ctrl+c" or self.qi >= len(self.qs):
            return                                       # the app's interrupt handles it (cancel())
        event.stop()
        event.prevent_default()
        if self.other:
            if k == "enter":
                if self.text.strip():
                    self._answer({"other": self.text.strip()})
            elif k == "escape":
                self.other = False
                self.refresh(layout=True)
            elif k == "backspace":
                self.text = self.text[:-1]
                self.refresh()
            elif event.is_printable and event.character:
                self.text += event.character
                self.refresh()
            return
        n = self.n_rows
        if k in ("up", "down"):
            self.sel = (self.sel + (1 if k == "down" else -1)) % n
            self.refresh()
        elif k == "enter":
            self.confirm()
        elif k == "escape":
            self._answer({"skipped": True})
        elif k == "space" and self.q["multi"] and self.sel < n - 1:
            self.checked ^= {self.sel}
            self.refresh()
        elif k.isascii() and k.isdigit() and 1 <= int(k) <= n:
            i = int(k) - 1
            if self.q["multi"] and i < n - 1:
                self.sel = i
                self.checked ^= {i}
                self.refresh()
            else:
                self.pick(i)

    def _row_at(self, y: int) -> int | None:
        return self.hit[y] if 0 <= y < len(self.hit) else None

    def on_mouse_move(self, event: events.MouseMove) -> None:
        self.touched = time.monotonic()
        i = self._row_at(event.y)
        if i is not None and i != self.sel and not self.other and self.qi < len(self.qs):
            self.sel = i
            self.refresh()

    def on_click(self, event: events.Click) -> None:
        i = self._row_at(event.y)
        if i is None or self.other or self.qi >= len(self.qs):
            return
        self.sel = i
        if self.q["multi"] and i < len(self.q["options"]):
            self.checked ^= {i}
            self.refresh()
        else:
            self.pick(i)

    def on_paste(self, event) -> None:
        self.touched = time.monotonic()
        if self.other:
            self.text += " ".join(event.text.split())
            self.refresh()
            event.stop()

    def type_text(self, text: str) -> None:
        """Words from voice land here while the type box is open."""
        self.touched = time.monotonic()
        if self.other and text:
            self.text = text
            self.refresh()

    # -- drawing -------------------------------------------------------------------------------
    def lines(self, w: int) -> list[Text]:
        if not self.qs:
            return []
        inner = max(20, w - 4)
        q = self.q
        out: list[Text] = []
        hit: list[int | None] = []

        def row(t: Text, opt: int | None = None) -> Text:
            hit.append(opt)
            r = Text("│ ", style=ACCENT)
            r.append_text(t)
            r.append(" " * max(0, inner - t.cell_len))
            r.append(" │", style=ACCENT)
            return r

        tag = f" {q['tag']} "
        count = f" {self.qi + 1}/{len(self.qs)} " if len(self.qs) > 1 else ""
        fill = max(1, w - 2 - len(tag) - len(count) - (1 if count else 0) - 1)
        top = Text("┌─", style=ACCENT)
        top.append(tag, style=f"bold {WHITE}")
        top.append("─" * fill, style=ACCENT)
        if count:
            top.append(count, style=MUTED)
            top.append("─", style=ACCENT)
        top.append("┐", style=ACCENT)
        out.append(top)
        hit.append(None)
        for ln in textwrap.wrap(q["question"], inner) or [""]:
            out.append(row(Text(ln, style=f"bold {WHITE}")))
        out.append(row(Text("")))
        ops = q["options"]
        for i in range(len(ops) + 1):
            on = i == self.sel
            last = i == len(ops)
            label = OTHER if last else ops[i]["label"] + (" (recommended)" if i == 0 else "")
            box = ""
            if q["multi"] and not last:
                box = "[x] " if i in self.checked else "[ ] "
            t = Text("▸ " if on else "  ", style=f"bold {WHITE}" if on else DIM)
            t.append(f"{i + 1}  {box}{label}", style=f"bold {WHITE}" if on else MUTED)
            out.append(row(t, i))
            if not last:
                why = textwrap.shorten(ops[i]["why"], inner - 5, placeholder="...") if ops[i]["why"] else ""
                out.append(row(Text("     " + why, style=DIM), i))
            elif self.other:
                out.append(row(Text("     ✎ " + self.text + "▌", style=f"bold {WHITE}")))
        out.append(row(Text("")))
        if self.other:
            hint = "type or talk  ·  enter send  ·  esc back"
        else:
            hint = (f"↑↓ move  ·  {'space toggle  ·  ' if q['multi'] else ''}enter {'confirm' if q['multi'] else 'pick'}"
                    f"  ·  1-{self.n_rows} jump  ·  click {'toggles' if q['multi'] else 'picks'}  ·  esc skip")
        out.append(row(Text(hint, style=DIM)))
        out.append(Text("└" + "─" * (w - 2) + "┘", style=ACCENT))
        hit.append(None)
        self.hit = hit
        return out

    def render(self) -> Text:
        w = self.size.width or 80
        ls = self.lines(w)
        h = len(ls)
        if self.styles.height is None or self.styles.height.value != h:
            self.styles.height = h
        t = Text()
        for i, l in enumerate(ls):
            if i:
                t.append("\n")
            t.append_text(l)
        return t
