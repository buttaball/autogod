"""Lists and editors along the bottom of the chat: a memory file, a list to pick from, a file. Their okay is okay.py."""
from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .. import catalog, config
from ..theme import recolour as T
from .widgets import ACCENT, BG, BOX_EDGE, BUTTON, DIM, FIELD, HOVER, INK, MUTED, WHITE

if TYPE_CHECKING:
    from textual.binding import BindingType

# no frame, a thin line on top, across the bottom of the chat: they hate pop-ups
BOX = f"border: none; border-top: solid {DIM}; background: {BG}; padding: 0 1;"
BTN = f"""
    Button {{ min-width: 10; height: 3; margin: 0 1 0 0; background: {BUTTON}; color: {INK}; border: solid {BOX_EDGE}; text-style: bold; }}
    Button:hover {{ border: solid {ACCENT}; color: {ACCENT}; }}
    Button:focus {{ border: heavy {ACCENT}; color: {ACCENT}; background: {HOVER}; }}
"""


class MemoryScreen(ModalScreen[bool]):
    """View and edit SOUL / MEMORY / CODING. ctrl+s saves (applies on the next message)."""
    DEFAULT_CSS = f"""
    MemoryScreen {{ align: left bottom; background: transparent; }}
    #mbox {{ width: 100%; height: 90%; {BOX} }}
    #mtitle {{ color: {ACCENT}; text-style: bold; padding-top: 1; height: 2; }}
    #minfo {{ color: {DIM}; height: 1; }}
    #mtext {{ height: 1fr; margin-top: 1; background: {FIELD}; border: solid {BOX_EDGE}; }}
    #mtext:focus {{ border: heavy {ACCENT}; }}
    #mhint {{ color: {DIM}; height: 2; padding-top: 1; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("ctrl+s", "save", "save", priority=True), Binding("escape", "close", "close")]

    def __init__(self, key: str, path: Path, cap: int):
        super().__init__()
        self.key, self.path, self.cap = key, path, cap
        self.eol = "\n"                     # the line ends the file has: kept on save (a new file gets LF everywhere)
        try:
            with open(path, encoding="utf-8", errors="replace", newline="") as f:
                raw = f.read()
            self.eol = "\r\n" if "\r\n" in raw else "\n"
            self.orig = raw.replace("\r\n", "\n")
        except FileNotFoundError:           # a new file: saving creates it
            self.orig = ""
        except OSError as e:                # there but unreadable: opening blank would let a save wipe it
            raise OSError(f"can't open {path} to edit it: {e}") from e
        self.confirm_close = False

    def compose(self):
        with Vertical(id="mbox"):
            yield Static(self.key, id="mtitle")
            yield Static("", id="minfo")
            yield TextArea(self.orig, id="mtext", soft_wrap=True, show_line_numbers=False)
            yield Static("ctrl+s saves (applies on your next message) · esc closes", id="mhint")

    def on_mount(self):
        self.query_one(TextArea).focus()
        self._info()

    def on_text_area_changed(self, e):
        self.confirm_close = False
        self._info()

    def _info(self):
        n = len(self.query_one(TextArea).text.strip())
        over = "  OVER THE CAP: only the first part is sent" if n > self.cap else ""
        dirty = "  (unsaved)" if self.query_one(TextArea).text != self.orig else ""
        self.query_one("#minfo", Static).update(f"{self.path}  ·  {n:,} / {self.cap:,} characters{over}{dirty}")

    def action_save(self):
        t = self.query_one(TextArea).text
        tmp: Path | None = None
        try:
            dest = self.path.resolve()               # a symlinked file: replace its target, the link stays a link
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
            # a failed write never touches the file that's there. newline="": in text mode Windows turned every LF
            # into CRLF, so one save from GAMEBOX rewrote SOUL / MEMORY / CODING (synced to Linux) with CRLF
            tmp.write_text(t.replace("\r\n", "\n").replace("\n", self.eol), encoding="utf-8", newline="")
            if dest.exists():
                shutil.copymode(dest, tmp)
            else:
                config.make_private(tmp, False)
            os.replace(tmp, dest)
        except OSError as e:
            if tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self.app.notify(f"couldn't save: {e}", severity="error")
            return
        self.orig = t
        self._info()
        self.app.notify(f"{self.key} saved. It applies on your next message.")

    def action_close(self):
        if self.query_one(TextArea).text != self.orig and not self.confirm_close:
            self.confirm_close = True
            self.query_one("#mhint", Static).update("Unsaved changes. esc again throws them away · ctrl+s saves")
            return
        self.dismiss(True)


class Picker(ModalScreen[str | None]):
    """A titled list; arrows + enter pick, esc closes."""
    DEFAULT_CSS = f"""
    Picker {{ align: left bottom; background: transparent; }}
    #pbox {{ width: 100%; height: auto; max-height: 60%; {BOX} }}
    #ptitle {{ color: {ACCENT}; text-style: bold; height: 2; padding-top: 1; }}
    #plist {{ height: auto; max-height: 30; background: {BG}; border: none; color: {INK}; }}
    #plist > .option-list--option-highlighted {{ background: {BG}; }}
    #phint {{ color: {DIM}; height: 2; padding-top: 1; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss_none", "close")]

    def __init__(self, title: str, rows: list[tuple[str, str]], current: str = "", hint: str = ""):
        super().__init__()
        self.title_, self.rows, self.current = title, rows, current
        self.hint = hint or "up/down moves · enter picks · esc closes"

    def compose(self):
        with Vertical(id="pbox"):
            yield Static(self.title_, id="ptitle")
            yield OptionList(id="plist")
            yield Static(self.hint, id="phint")

    def on_mount(self):
        self.fill(self.rows)
        self.query_one(OptionList).focus()

    def fill(self, rows):
        self.rows = rows
        ol = self.query_one(OptionList)
        hi = ol.highlighted
        ol.clear_options()
        w = max(30, (ol.size.width or 88) - 2)
        for oid, label in rows:
            ol.add_option(Option(box_row(label, w, False), id=oid))
        if not rows:
            ol.add_option(Option("(nothing here yet)", id="", disabled=True))
            return
        idx = next((i for i, r in enumerate(rows) if r[0] == self.current), 0)
        ol.highlighted = hi if hi is not None and hi < len(rows) else idx

    def on_option_list_option_selected(self, e):
        self.dismiss(e.option.id or None)

    def on_option_list_option_highlighted(self, e):
        ol = self.query_one(OptionList)
        w = max(30, (ol.size.width or 88) - 2)
        for i, (_, label) in enumerate(self.rows):
            ol.replace_option_prompt_at_index(i, box_row(label, w, i == ol.highlighted))

    def action_dismiss_none(self):
        self.dismiss(None)


def box_row(label: str, w: int, on: bool) -> Text:
    """One option as its own box: thin edge normally, heavy bright edge and a marker when picked."""
    tl, h, tr, v, bl, br = ("┏", "━", "┓", "┃", "┗", "┛") if on else ("┌", "─", "┐", "│", "└", "┘")
    inner = w - 4
    body = ("▶ " if on else "  ") + label.strip()
    body = body if len(body) <= inner else body[:inner - 1] + "…"
    edge = f"bold {ACCENT}" if on else BOX_EDGE
    t = Text(no_wrap=True)
    t.append(tl + h * (w - 2) + tr + "\n", style=edge)
    t.append(v + " ", style=edge)
    t.append(body.ljust(inner), style=f"bold {ACCENT}" if on else INK)
    t.append(" " + v + "\n", style=edge)
    t.append(bl + h * (w - 2) + br, style=edge)
    return t


@dataclass
class ModelRow:
    sid: str
    group: str       # local | claude | codex | gemini
    label: str
    word: str        # ready, down, asleep, not installed, not logged in, checking... (words, never colour alone)
    fix: str = ""    # the one line that fixes it, shown on a row that is not ready
    fav: bool = False
    here: bool = False
    model: str = ""       # set: one model of the seat's server (Ollama, vLLM...), listed under the seat; label = its name
    pickable: bool = True  # False: an embedding-only model, shown dim and skipped by the cursor

    @property
    def oid(self) -> str:
        """The option id: the seat id, or seat id + MODEL_SEP + model for a model row (what the picker dismisses with)."""
        return self.sid + MODEL_SEP + self.model if self.model else self.sid


MODEL_SEP = "\x1f"     # between the seat id and the model name in a model row's option id (no seat id holds it)


# a cloud model's mark beside its name. Braille, not ☁: Windows Terminal draws emoji-capable
# symbols as colour boxes (windows-terminal-emoji-glyphs); braille always renders as dots.
CLOUD = "⢔⣊⣉⡢"
# each cloud provider's own colour on its model names. Brand colours, so not passed through the theme. The group heading
# and the cloud mark still say which is which: colour is never the only sign.
BRAND = {"claude": "#d77757", "codex": "#3b82f6"}


class StarList(OptionList):
    """The /model list: a click on a row's [★] button toggles the favourite and stays; a click anywhere else on the
    row switches, as before."""
    STAR = range(2, 5)            # the button's columns: after the "│ " edge mark

    async def _on_click(self, event: events.Click) -> None:
        index = event.style.meta.get("option")
        if index is not None and event.x in self.STAR and isinstance(self.screen, ModelPicker) \
                and MODEL_SEP not in str(self.get_option_at_index(index).id):      # a model row has no star
            event.stop()
            event.prevent_default()
            self.highlighted = index
            self.screen.favourite(index)
            return
        # Anywhere else: nothing to do here. Textual runs every class's own click handler itself unless one calls
        # prevent_default, so OptionList._on_click still selects the row. Calling super() as well selected it twice
        # and the second dismiss popped the last screen: ScreenStackError on every click.


class ModelPicker(ModalScreen[str | None]):
    """/model: every brain grouped LOCAL, CLAUDE, CODEX, GEMINI, each with its state in words. enter or a click switches;
    the [★] button on a row (or f) marks a favourite, the ones shift+tab cycles through. A row that is not ready stays in the list, dim, with its fix line. A server that holds several
    models (Ollama, vLLM, LM Studio) lists them under its seat: enter on one makes it the seat's model and saves it;
    an embedding-only one is dim and can't be picked."""
    DEFAULT_CSS = f"""
    ModelPicker {{ align: left bottom; background: transparent; }}
    #mbox {{ width: 100%; height: auto; max-height: 98%; {BOX} }}
    #mtitle {{ color: {ACCENT}; text-style: bold; height: 1; }}
    #mkeys {{ color: {DIM}; height: 1; }}
    #mlist {{ height: auto; max-height: 100%; margin-top: 1; background: {BG}; border: none; color: {INK}; }}
    #mlist > .option-list--option-highlighted {{ background: {BG}; }}
    #mlist > .option-list--option-disabled {{ color: {INK}; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss_none", "close"), Binding("f", "favourite", "favourite")]

    def __init__(self, rows_fn, on_favourite):
        super().__init__()
        self.rows_fn, self.on_favourite = rows_fn, on_favourite
        self.rows: list[ModelRow] = []

    def compose(self):
        with Vertical(id="mbox"):
            yield Static("MODELS", id="mtitle")
            yield Static("enter or click switches · [★] favourite (shift+tab cycles them) · esc closes", id="mkeys")
            yield StarList(id="mlist")

    def on_mount(self):
        self.fill()
        ol = self.query_one(OptionList)
        ol.focus()
        here = next((r.oid for r in self.rows if r.here and r.model), "") or next((r.sid for r in self.rows if r.here), "")
        if here:
            ol.highlighted = ol.get_option_index(here)
            self._paint()

    def _entries(self):
        """(option id, row or None, group title) in display order: a heading then its rows, empty groups left out."""
        out = []
        for g in catalog.GROUPS:
            rs = [r for r in self.rows if r.group == g]
            if rs:
                out.append((f"h-{g}", None, catalog.GROUP_TITLE[g]))
                out += [(r.oid, r, "") for r in rs]
        return out

    def _line(self, row: ModelRow | None, title: str, on: bool, w: int) -> Text:
        t = Text(no_wrap=True, overflow="ellipsis")
        if row is None:
            t.append(title, style=f"bold {INK}")
            return t
        ready = row.word == "ready"
        t.append("┃ " if on else "│ ", style=f"bold {ACCENT}" if on else BOX_EDGE)
        if row.model:                                  # one of the seat's server's models, under the seat
            nw = min(30, max(len(r.label) for r in self.rows if r.model and r.sid == row.sid)) + 2
            body = f"  {row.label:<{nw}}{row.word:<10} {row.fix}"
            body = (body if len(body) <= w - 4 else body[:w - 5] + "…").ljust(w - 4)
            t.append(body, style=f"bold {ACCENT} on {HOVER}" if on else (INK if row.pickable else DIM))
            return t
        t.append("[★]" if row.fav else "[☆]", style=f"bold {WHITE}" if row.fav else BOX_EDGE)
        t.append(" ")
        name = row.label.upper() + (" " + CLOUD if row.group != "local" else "")
        body = f"{name:<22}{row.word + (', here' if row.here else ''):<16}  {row.fix}"
        body = (body if len(body) <= w - 8 else body[:w - 9] + "…").ljust(w - 8)
        base = f"bold {ACCENT} on {HOVER}" if on else (INK if ready else DIM)
        brand = BRAND.get(row.group)
        if brand:                                      # the name and its cloud in the provider's colour
            cut = min(len(name), len(body))
            t.append(body[:cut], style=f"bold {brand}" + (f" on {HOVER}" if on else "") + ("" if ready or on else " dim"))
            t.append(body[cut:], style=base)
        else:
            t.append(body, style=base)
        return t

    def fill(self):
        self.rows = self.rows_fn()
        ol = self.query_one(OptionList)
        hi = ol.highlighted
        old = ol.get_option_at_index(hi).id if hi is not None and ol.option_count > hi else None
        ol.clear_options()
        ids = []
        for oid, row, title in self._entries():
            ol.add_option(Option(Text(""), id=oid, disabled=row is None or not row.pickable))
            ids.append(oid)
        if old in ids:
            ol.highlighted = ids.index(old)
        self._paint()

    def _paint(self):
        ol = self.query_one(OptionList)
        w = max(30, (ol.size.width or 88))
        for i, (oid, row, title) in enumerate(self._entries()):
            ol.replace_option_prompt_at_index(i, self._line(row, title, i == ol.highlighted, w))

    def on_option_list_option_highlighted(self, e):
        self._paint()

    def on_option_list_option_selected(self, e):
        self.dismiss(e.option.id)

    def action_favourite(self):
        ol = self.query_one(OptionList)
        if ol.highlighted is not None:
            self.favourite(ol.highlighted)

    def favourite(self, index: int):
        sid = self.query_one(OptionList).get_option_at_index(index).id
        if sid and not sid.startswith("h-") and MODEL_SEP not in sid:
            self.on_favourite(sid)
            self.fill()

    def action_dismiss_none(self):
        self.dismiss(None)


class FilePicker(ModalScreen[str | None]):
    """Pick a file to attach to the next message. Blocked folders and image/video files never show."""
    DEFAULT_CSS = f"""
    FilePicker {{ align: left bottom; background: transparent; }}
    #fbox {{ width: 100%; height: 60%; {BOX} }}
    #ftitle {{ color: {ACCENT}; text-style: bold; height: 2; padding-top: 1; }}
    #ftree {{ height: 1fr; background: {BG}; border: solid {BOX_EDGE}; }}
    #ftree:focus {{ border: heavy {ACCENT}; }}
    #fhint {{ color: {DIM}; height: 2; padding-top: 1; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss_none", "close")]

    def __init__(self, root: Path, policy):
        super().__init__()
        self.root, self.policy = root, policy

    def compose(self):
        from textual.widgets import DirectoryTree

        policy = self.policy

        class SafeTree(DirectoryTree):
            def filter_paths(self, paths):
                out = []
                for p in paths:
                    try:
                        if p.is_dir():
                            if not policy.blocked_dir(p) and p.name not in (".git", "node_modules", "__pycache__"):
                                out.append(p)
                        elif not policy.blocked_file(p):
                            out.append(p)
                    except OSError:
                        continue
                return out

        with Vertical(id="fbox"):
            yield Static(f"ATTACH A FILE  ·  {self.root}", id="ftitle")
            yield SafeTree(str(self.root), id="ftree")
            yield Static("arrows move · enter opens a folder or picks a file · esc closes", id="fhint")

    def on_mount(self):
        self.query_one("#ftree").focus()

    def on_directory_tree_file_selected(self, e):
        self.dismiss(str(e.path))

    def action_dismiss_none(self):
        self.dismiss(None)
