"""Pop-ups: approve a tool, edit a memory file, pick from a list, confirm, pick a file, add or edit a server."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static, Switch, TextArea
from textual.widgets.option_list import Option

from .. import catalog, config
from ..config import Seat
from ..llm import ctx_label
from ..theme import recolour as T
from .widgets import ACCENT, BG, BOX_EDGE, BUTTON, DIM, FIELD, HOVER, INK, MUTED, WHITE

if TYPE_CHECKING:
    from textual.binding import BindingType

BOX = f"border: heavy {ACCENT}; background: {BG}; padding: 0 1;"
BTN = f"""
    Button {{ min-width: 10; height: 3; margin: 0 1 0 0; background: {BUTTON}; color: {INK}; border: solid {BOX_EDGE}; text-style: bold; }}
    Button:hover {{ border: solid {ACCENT}; color: {ACCENT}; }}
    Button:focus {{ border: heavy {ACCENT}; color: {ACCENT}; background: {HOVER}; }}
"""


class ApproveScreen(ModalScreen[str]):
    """write / edit / bash (and secret reads) wait here. y approve, n deny (a box asks why: enter sends it, empty is
    fine, and the model gets his words with the no), a allow this same reason for the rest of the session."""
    DEFAULT_CSS = f"""
    ApproveScreen {{ align: center middle; background: #000000 55%; }}
    #abox {{ width: 90%; max-width: 120; height: auto; max-height: 90%; {BOX} }}
    #atitle {{ color: {ACCENT}; text-style: bold; padding-top: 1; }}
    #awhy {{ color: {INK}; }}
    #awarn {{ color: {T('#06121c')}; background: {ACCENT}; text-style: bold; padding: 0 1; margin-top: 1; }}
    #adetail {{ height: auto; max-height: 30; margin-top: 1; background: {FIELD}; color: {INK}; padding: 0 1; border: solid {BOX_EDGE}; }}
    #abtns {{ height: 3; margin: 1 0; }}
    #areason {{ display: none; margin-top: 1; }}
    {BTN}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("y", "pick('yes')", "approve"), Binding("n", "pick('no')", "deny"),
                Binding("a", "pick('always')", "allow for session"), Binding("escape", "pick('no')", "deny")]

    def __init__(self, req):
        super().__init__()
        self.req = req

    def compose(self):
        r = self.req
        with Vertical(id="abox"):
            yield Static(Text(self._title()), id="atitle")
            if r.why:
                yield Static(Text(f"for: {r.why}"), id="awhy")
            if r.warning:
                yield Static(f"WARNING: {r.warning}", id="awarn")
            with VerticalScroll(id="adetail"):
                yield Static(Text(r.detail))
            with Horizontal(id="abtns"):
                yield Button("\\[y] Approve", id="yes")
                yield Button("\\[n] Deny", id="no")
                if r.allow_session:
                    # it lets this same reason through, not every r.tool call (Jack, 2026-11-18: make [a] mean it)
                    yield Button("\\[a] Allow this for the session", id="always")
            yield Input(placeholder="why not? (enter denies; leave it empty to just say no)", id="areason")

    def _title(self, room: int = 100) -> str:
        """The card's title in one line. A long command was cut at 120 characters by whoever built the title, usually
        in the middle of a path; the full command is in the box below, so keep both ends of it here instead."""
        r = self.req
        lines = r.detail.split("\n\n", 1)[1].strip().splitlines() if r.tool == "bash" and "\n\n" in r.detail else []
        cmd = lines[0] if lines else ""
        t = "RUN " + cmd if cmd and r.title.startswith("RUN ") else r.title
        if len(t) <= room:
            return t
        return t[:room * 2 // 5] + " ... " + t[-(room * 3 // 5 - 5):]

    def on_mount(self):
        self.query_one("#yes", Button).focus()

    typing = False          # the why box is open: the app holds the answer clock while he types

    def on_button_pressed(self, e: Button.Pressed):
        v = e.button.id or "no"
        if self.typing:             # a click is never a typed letter: with the why box open it still answers
            if v == "no":
                why = " ".join(self.query_one("#areason", Input).value.split())[:300]
                self.dismiss(f"no:{why}" if why else "no")
            elif v != "always" or self.req.allow_session:
                self.dismiss(v)
            return
        self.action_pick(v)

    def action_pick(self, v: str):
        if self.typing:             # y / n / a type into the why box; only esc gets here: a plain no
            if v == "no":
                self.dismiss("no")
            return
        if v == "always" and not self.req.allow_session:
            return
        if v == "no":
            box = self.query_one("#areason", Input)
            box.display, self.typing = True, True
            box.focus()
            return
        self.dismiss(v)

    def on_input_submitted(self, e: Input.Submitted):
        why = " ".join(e.value.split())[:300]
        self.dismiss(f"no:{why}" if why else "no")


class MemoryScreen(ModalScreen[bool]):
    """View and edit SOUL / MEMORY / CODING. ctrl+s saves (applies on the next message)."""
    DEFAULT_CSS = f"""
    MemoryScreen {{ align: center middle; background: #000000 55%; }}
    #mbox {{ width: 92%; height: 90%; {BOX} }}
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
        try:
            self.orig = path.read_text(encoding="utf-8", errors="replace")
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
            tmp.write_text(t, encoding="utf-8")      # a failed write never touches the file that's there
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
    Picker {{ align: center middle; background: #000000 55%; }}
    #pbox {{ width: 96; max-width: 95%; height: auto; max-height: 80%; {BOX} }}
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


# a cloud model's mark beside its name (Jack, 2026-11-18). Braille, not ☁: Windows Terminal draws emoji-capable
# symbols as colour boxes (windows-terminal-emoji-glyphs); braille always renders as dots.
CLOUD = "⢔⣊⣉⡢"
# each cloud provider's own colour on its model names (Jack, 2026-11-18: "Codex is blue, like their signature blue, and
# then Anthropic is their like green-orange thing"). Brand colours, so not passed through the theme. The group heading
# and the cloud mark still say which is which: colour is never the only sign.
BRAND = {"claude": "#d77757", "codex": "#3b82f6"}


class StarList(OptionList):
    """The /model list: a click on a row's [★] button toggles the favourite and stays; a click anywhere else on the
    row switches, as before."""
    STAR = range(2, 5)            # the button's columns: after the "│ " edge mark

    async def _on_click(self, event: events.Click) -> None:
        index = event.style.meta.get("option")
        if index is not None and event.x in self.STAR and isinstance(self.screen, ModelPicker):
            event.stop()
            event.prevent_default()
            self.highlighted = index
            self.screen.favourite(index)
            return
        # Anywhere else: nothing to do here. Textual runs every class's own click handler itself unless one calls
        # prevent_default, so OptionList._on_click still selects the row. Calling super() as well selected it twice
        # and the second dismiss popped the last screen: ScreenStackError on every click (Jack, 2026-11-30).


class ModelPicker(ModalScreen[str | None]):
    """/model: every brain grouped LOCAL, CLAUDE, CODEX, GEMINI, each with its state in words. enter or a click switches;
    the [★] button on a row (or f) marks a favourite, the ones shift+tab cycles through (Jack, 2026-11-18: "it should
    be a button, not F"). A row that is not ready stays in the list, dim, with its fix line."""
    DEFAULT_CSS = f"""
    ModelPicker {{ align: center middle; background: #000000 55%; }}
    #mbox {{ width: 92; max-width: 98%; height: auto; max-height: 98%; {BOX} }}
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
        here = next((r.sid for r in self.rows if r.here), "")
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
                out += [(r.sid, r, "") for r in rs]
        return out

    def _line(self, row: ModelRow | None, title: str, on: bool, w: int) -> Text:
        t = Text(no_wrap=True, overflow="ellipsis")
        if row is None:
            t.append(title, style=f"bold {INK}")
            return t
        ready = row.word == "ready"
        t.append("┃ " if on else "│ ", style=f"bold {ACCENT}" if on else BOX_EDGE)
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
            ol.add_option(Option(Text(""), id=oid, disabled=row is None))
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
        if sid and not sid.startswith("h-"):
            self.on_favourite(sid)
            self.fill()

    def action_dismiss_none(self):
        self.dismiss(None)


class Confirm(ModalScreen[bool]):
    """A yes / no question. y or enter on Yes says yes; n or esc says no."""
    DEFAULT_CSS = f"""
    Confirm {{ align: center middle; background: #000000 55%; }}
    #cbox {{ width: 76; max-width: 95%; height: auto; {BOX} }}
    #ctitle {{ color: {ACCENT}; text-style: bold; padding-top: 1; }}
    #cdetail {{ color: {MUTED}; margin-top: 1; }}
    #cbtns {{ height: 3; margin: 1 0; }}
    {BTN}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("y", "answer(True)", "yes"), Binding("n", "answer(False)", "no"),
                Binding("escape", "answer(False)", "no")]

    def __init__(self, title: str, detail: str = ""):
        super().__init__()
        self.title_, self.detail = title, detail

    def compose(self):
        with Vertical(id="cbox"):
            yield Static(Text(self.title_), id="ctitle")
            if self.detail:
                yield Static(Text(self.detail), id="cdetail")
            with Horizontal(id="cbtns"):
                yield Button("\\[y] Yes", id="yes")
                yield Button("\\[n] No", id="no")

    def on_mount(self):
        self.query_one("#no", Button).focus()  # the safe answer has focus

    def on_button_pressed(self, e: Button.Pressed):
        self.dismiss(e.button.id == "yes")

    def action_answer(self, v: bool):
        self.dismiss(v)


class FilePicker(ModalScreen[str | None]):
    """Pick a file to attach to the next message. Blocked folders and image/video files never show."""
    DEFAULT_CSS = f"""
    FilePicker {{ align: center middle; background: #000000 55%; }}
    #fbox {{ width: 90; max-width: 95%; height: 80%; {BOX} }}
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


# -- the servers ("seats") you talk to: shared by the Settings page (pages.py) and the add/edit form ------------------------------------------------------
TEST_ID = "__test__"   # the probe slot a form test uses, so an unsaved server never touches a real seat's state


def seat_status(seat: Seat, st, testing: bool) -> tuple[str, bool]:
    """(plain words, is it up) for one row."""
    if testing:
        return "testing...", False
    if st is None:
        return "not checked yet", False
    if st.up:
        return f"UP · {st.model or 'model'} · {ctx_label(st.n_ctx)}", True
    if st.asleep:
        return "ASLEEP · " + ("first message wakes it" if seat.may_wake else "won't be woken"), False
    if st.status == "REFUSED":
        return "REFUSED · not a local or Tailscale address", False
    return f"{st.status} · {st.note or 'unreachable'}", False


def seat_row(seat: Seat, text: str, up: bool, tags: str, w: int, on: bool, cols=None) -> Text:
    """One server as a row. cols = (name, tags, address) widths for the wide one-line layout, None for the
    narrow one: name and tags, then the status, then the address, one short line each."""
    cur = "> " if on else "  "
    dot = "●" if up else "○"
    base = f"bold {ACCENT}" if on else INK
    t = Text(no_wrap=True, overflow="ellipsis")
    if cols:
        name_w, tag_w, addr_w = cols
        t.append(cur + dot + " " + _fit(seat.label, name_w) + " ", style=base)
        t.append(_fit(tags, tag_w) + "  ", style=ACCENT if on else MUTED)
        t.append(_fit(seat.url, addr_w) + "  ", style=ACCENT if on else MUTED)
        t.append(_fit(text, max(8, w - 8 - name_w - tag_w - addr_w)).rstrip(), style=INK if up else MUTED)
        return t
    room = w - 4
    tag_part = f"  {tags}" if tags else ""
    t.append(cur + dot + " " + _fit(seat.label, max(6, room - len(tag_part))).rstrip(), style=base)
    t.append(tag_part + "\n", style=ACCENT if on else MUTED)
    t.append("    " + _fit(text, room).rstrip() + "\n", style=INK if up else MUTED)
    t.append("    " + _fit(seat.url, room).rstrip(), style=MUTED)
    return t


def _fit(s: str, n: int) -> str:
    n = max(1, n)
    return s.ljust(n) if len(s) <= n else s[:n - 1] + "…"


class SeatForm(ModalScreen):
    """Add or edit one server. Dismisses with {"seat", "key", "remove_key"} or None. Nothing is written here."""
    DEFAULT_CSS = f"""
    SeatForm {{ align: center middle; background: #000000 55%; }}
    #sf-box {{ width: 84; max-width: 96%; height: auto; max-height: 98%; {BOX} }}
    #sf-title {{ color: {ACCENT}; text-style: bold; height: 2; padding-top: 1; }}
    {BTN}
    #sf-body {{ height: auto; }}
    SeatForm Input {{ height: 3; background: {FIELD}; color: {INK}; border: solid {BOX_EDGE}; border-title-color: {MUTED};
                      padding: 0 1; }}
    SeatForm Input:focus {{ border: heavy {ACCENT}; border-title-color: {ACCENT}; }}
    SeatForm Input > .input--placeholder {{ color: {DIM}; }}
    .sf-note {{ color: {DIM}; height: auto; }}
    .sf-say {{ color: {INK}; text-style: bold; height: auto; }}
    #sf-keyrow {{ height: auto; }}
    #sf-keystat {{ width: 1fr; }}
    #sf-rmkey {{ height: 1; min-width: 14; margin: 0; padding: 0 1; border: none; }}
    #sf-rmkey:focus {{ border: none; text-style: bold reverse; }}
    .sf-sw {{ height: auto; margin-top: 1; }}
    SeatForm Switch {{ width: 8; height: 1; border: none; background: {FIELD}; padding: 0; }}
    SeatForm Switch:focus {{ border: none; background: {HOVER}; }}
    SeatForm Switch > .switch--slider {{ color: {T('#4a535b')}; background: {T('#2a323a')}; }}
    SeatForm Switch.-on > .switch--slider {{ color: {ACCENT}; }}
    .sf-swl {{ height: auto; width: 1fr; padding-left: 1; color: {INK}; }}
    SeatForm.-narrow .sf-sw {{ layout: vertical; }}
    SeatForm.-narrow .sf-swl {{ padding-left: 0; }}
    #sf-result {{ margin-top: 1; }}
    #sf-btns {{ height: 3; margin: 1 0 0 0; }}
    #sf-btns Button {{ min-width: 8; padding: 0 1; margin: 0 1 0 0; }}
    #sf-hint {{ color: {DIM}; height: auto; padding-top: 1; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("ctrl+s", "save", "save", priority=True), Binding("ctrl+t", "test", "test", priority=True),
                Binding("escape", "cancel", "cancel")]

    def __init__(self, seat: Seat | None, client, taken):
        super().__init__()
        self.seat, self.client, self.taken = seat, client, set(taken)
        self.has_key = bool(seat and seat.api_key_file)
        self.remove_key = False
        self.testing = False

    def compose(self):
        s = self.seat
        with Vertical(id="sf-box"):
            yield Static(Text(f"EDIT  {s.label}" if s else "ADD A SERVER"), id="sf-title")
            with VerticalScroll(id="sf-body"):
                yield Input(s.label if s else "", placeholder="Strata on the big GPU", id="sf-name")
                yield Input(s.url if s else "", placeholder="gpu-box:8080   or   10.0.0.5:8080   or   https://host/v1", id="sf-addr")
                yield Static("", id="sf-norm", classes="sf-note")
                yield Static("", id="sf-prob", classes="sf-say")
                yield Input("", placeholder="most local servers don't need one", password=True, id="sf-key")
                with Horizontal(id="sf-keyrow"):
                    yield Static("", id="sf-keystat", classes="sf-note")
                    if self.has_key:
                        yield Button("Remove key", id="sf-rmkey")
                with Horizontal(classes="sf-sw"):
                    yield Switch(bool(s and s.allow_remote), id="sf-remote")
                    yield Static("", id="sf-remote-lbl", classes="sf-swl")
                yield Static("", id="sf-remote-warn", classes="sf-say")
                with Horizontal(classes="sf-sw"):
                    yield Switch(bool(s and s.may_wake), id="sf-wake")
                    yield Static("", id="sf-wake-lbl", classes="sf-swl")
                yield Static("Off: a server with no model loaded is left alone, never woken.", classes="sf-note")
            yield Static("", id="sf-result", classes="sf-say")
            with Horizontal(id="sf-btns"):
                yield Button("Test", id="sf-test")
                yield Button("Save", id="sf-save")
                yield Button("Cancel", id="sf-cancel")
            yield Static("tab moves · enter saves · ctrl+t tests · esc cancels", id="sf-hint")

    def on_mount(self):
        for iid, title in (("sf-name", "Name"), ("sf-addr", "Address"), ("sf-key", "API key (optional)")):
            self.query_one("#" + iid, Input).border_title = title
        self.query_one("#sf-name", Input).focus()
        self._update()
        self._fit_body()

    def on_resize(self, e):
        self._fit_body()

    def _fit_body(self):
        self.set_class(self.size.width < 60, "-narrow")   # the switch labels sit above their switch
        self.query_one("#sf-body").styles.max_height = max(6, self.size.height - 13)

    # -- live feedback ---------------------------------------------------------------------------
    def _addr(self) -> tuple[str, str]:
        """(normalised address, plain-words problem). Both empty while the field is empty."""
        text = self.query_one("#sf-addr", Input).value.strip()
        remote = self.query_one("#sf-remote", Switch).value
        if not text:
            return "", ""
        url = config.normalize_address(text)
        if not url:
            return "", "That doesn't look like an address. Try gpu-box:8080 or 10.0.0.5:8080."
        return url, config.address_problem(url, remote)

    def _update(self):
        url, prob = self._addr()
        self.query_one("#sf-norm", Static).update(Text(f"Will use: {url}" if url else ""))
        self.query_one("#sf-prob", Static).update(Text("× " + prob if prob else ""))
        remote = self.query_one("#sf-remote", Switch).value
        wake = self.query_one("#sf-wake", Switch).value
        self.query_one("#sf-remote-lbl", Static).update(Text(f"Allow internet addresses: {'ON' if remote else 'off'}"))
        self.query_one("#sf-wake-lbl", Static).update(Text(f"May wake a sleeping server: {'ON' if wake else 'off'}"))
        self.query_one("#sf-remote-warn", Static).update(
            Text("Only for servers you trust. Your code and prompts go there." if remote else ""))
        typed = bool(self.query_one("#sf-key", Input).value.strip())
        self.query_one("#sf-keystat", Static).update(Text(
            "A new key will be saved." if typed else
            "The saved key will be removed when you save." if self.remove_key else
            "A key is saved. Leave this blank to keep it." if self.has_key else "No key."))

    def on_input_changed(self, e: Input.Changed):
        e.stop()
        self._update()

    def on_switch_changed(self, e: Switch.Changed):
        e.stop()
        self._update()

    def _tell(self, text: str):
        self.query_one("#sf-result", Static).update(Text(text))

    # -- actions ---------------------------------------------------------------------------------
    def _seat(self, sid: str) -> Seat:
        url, _ = self._addr()
        keep = "" if self.remove_key or not self.seat else self.seat.api_key_file
        seat = Seat(sid, self.query_one("#sf-name", Input).value.strip(), url,
                    may_wake=self.query_one("#sf-wake", Switch).value,
                    allow_remote=self.query_one("#sf-remote", Switch).value, api_key_file=keep,
                    vision=bool(self.seat and self.seat.vision))
        try:
            config.check_address(url, seat.allow_remote)
        except config.SeatRefused as e:
            seat.error = str(e)
        return seat

    def action_save(self):
        name = self.query_one("#sf-name", Input).value.strip()
        text = self.query_one("#sf-addr", Input).value.strip()
        _, prob = self._addr()
        if not name:
            self._tell("Give the server a name first.")
            self.query_one("#sf-name", Input).focus()
        elif not text:
            self._tell("Type the server's address first, like gpu-box:8080.")
            self.query_one("#sf-addr", Input).focus()
        elif prob:
            self._tell("Not saved. " + prob)
            self.query_one("#sf-addr", Input).focus()
        else:
            sid = self.seat.id if self.seat else config.slug(name, self.taken)
            key = self.query_one("#sf-key", Input).value.strip()
            self.dismiss({"seat": self._seat(sid), "key": key, "remove_key": self.remove_key and not key})

    def action_test(self):
        if self.testing:
            return
        url, _ = self._addr()
        if not url:
            self._tell("Type the server's address first, then test it.")
            return
        seat = self._seat(TEST_ID)
        key = self.query_one("#sf-key", Input).value.strip() or None
        self.testing = True
        self._tell("Testing...")
        self.run_worker(self._run_test(seat, key), exit_on_error=False)

    async def _run_test(self, seat: Seat, key: str | None):
        try:
            kind, text = await self.client.test(seat, key)
        except Exception as e:
            kind, text = "bad", f"The test itself failed ({type(e).__name__})."
        self.client.state.pop(TEST_ID, None)
        self.testing = False
        if self.is_attached:
            self._tell(("● " if kind == "ok" else "○ ") + text)

    def action_cancel(self):
        self.dismiss(None)

    def on_input_submitted(self, e: Input.Submitted):
        e.stop()   # the app's own handler would send this text to the model as a message
        self.action_save()

    def on_button_pressed(self, e: Button.Pressed):
        e.stop()
        bid = e.button.id
        if bid == "sf-save":
            self.action_save()
        elif bid == "sf-test":
            self.action_test()
        elif bid == "sf-cancel":
            self.action_cancel()
        elif bid == "sf-rmkey":
            self.remove_key = True
            e.button.display = False
            self._update()


class AutoForm(ModalScreen):
    """Add or edit one automation (a task + a schedule). `submit(fields)` is the caller's async save: it returns "" when
    the backend took it, else its own words for what is wrong, which show here with the form kept open. Dismisses True
    once saved, None on cancel. Nothing is written here."""
    DEFAULT_CSS = f"""
    AutoForm {{ align: center middle; background: #000000 55%; }}
    #af-box {{ width: 84; max-width: 96%; height: auto; max-height: 98%; {BOX} }}
    #af-title {{ color: {ACCENT}; text-style: bold; height: 2; padding-top: 1; }}
    {BTN}
    #af-body {{ height: auto; }}
    AutoForm Input {{ height: 3; background: {FIELD}; color: {INK}; border: solid {BOX_EDGE}; border-title-color: {MUTED};
                      padding: 0 1; }}
    AutoForm Input:focus {{ border: heavy {ACCENT}; border-title-color: {ACCENT}; }}
    AutoForm Input > .input--placeholder {{ color: {DIM}; }}
    #af-task {{ height: 6; background: {FIELD}; color: {INK}; border: solid {BOX_EDGE}; border-title-color: {MUTED}; }}
    #af-task:focus {{ border: heavy {ACCENT}; border-title-color: {ACCENT}; }}
    .af-note {{ color: {DIM}; height: auto; }}
    #af-err {{ color: {INK}; text-style: bold; height: auto; margin-top: 1; }}
    #af-btns {{ height: 3; margin: 1 0 0 0; }}
    #af-btns Button {{ min-width: 8; padding: 0 1; margin: 0 1 0 0; }}
    #af-hint {{ color: {DIM}; height: auto; padding-top: 1; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("ctrl+s", "save", "save", priority=True),
                Binding("escape", "cancel", "cancel")]
    SCHEDULES = "daily 20:00 · weekdays 08:00 · weekends 10:00 · every 30m · every 2h 08:00-22:00"

    def __init__(self, auto: dict | None, submit):
        super().__init__()
        self.auto, self.submit = auto, submit
        self.saving = False

    def compose(self):
        a = self.auto or {}
        with Vertical(id="af-box"):
            yield Static(Text(f"EDIT  {a.get('name', '')}" if self.auto else "NEW AUTOMATION"), id="af-title")
            with VerticalScroll(id="af-body"):
                yield Input(a.get("name", ""), placeholder="Morning brief", id="af-name")
                yield TextArea(a.get("task", ""), id="af-task", soft_wrap=True, show_line_numbers=False)
                yield Input(a.get("schedule", ""), placeholder="daily 20:00", id="af-sched")
                yield Static(self.SCHEDULES, classes="af-note")
                yield Input(a.get("cwd") or "/home/vault/projects", id="af-cwd")
            yield Static("", id="af-err")
            with Horizontal(id="af-btns"):
                yield Button("Save", id="af-save")
                yield Button("Cancel", id="af-cancel")
            yield Static("tab moves · enter or ctrl+s saves · esc cancels", id="af-hint")

    def on_mount(self):
        for wid, title in (("af-name", "Name"), ("af-task", "Task: what the agent should do"), ("af-sched", "Schedule"),
                           ("af-cwd", "Folder")):
            self.query_one("#" + wid).border_title = title
        self.query_one("#af-name", Input).focus()
        self.on_resize(None)

    def on_resize(self, e):
        self.query_one("#af-body").styles.max_height = max(6, self.size.height - 11)

    def fields(self) -> dict:
        return {"name": self.query_one("#af-name", Input).value.strip(), "task": self.query_one("#af-task", TextArea).text.strip(),
                "schedule": self.query_one("#af-sched", Input).value.strip(), "cwd": self.query_one("#af-cwd", Input).value.strip()}

    def tell(self, text: str):
        self.query_one("#af-err", Static).update(Text(("× " + text) if text else ""))

    def action_save(self):
        if self.saving:
            return
        f = self.fields()
        for key, word, wid in (("name", "a name", "af-name"), ("task", "a task", "af-task"), ("schedule", "a schedule", "af-sched")):
            if not f[key]:
                self.tell(f"Give it {word} first.")
                self.query_one("#" + wid).focus()
                return
        self.saving = True
        self.tell("")
        self.run_worker(self._save(f), exit_on_error=False)

    async def _save(self, f: dict):
        try:
            err = await self.submit(f)
        except Exception as e:
            err = str(e) or type(e).__name__
        self.saving = False
        if not self.is_attached:
            return
        if err:
            self.tell(err)
        else:
            self.dismiss(True)

    def action_cancel(self):
        self.dismiss(None)

    def on_input_submitted(self, e: Input.Submitted):
        e.stop()   # the app's own handler would send this text to the model as a message
        self.action_save()

    def on_button_pressed(self, e: Button.Pressed):
        e.stop()
        if e.button.id == "af-save":
            self.action_save()
        else:
            self.action_cancel()
