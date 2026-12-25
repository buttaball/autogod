"""The prompt box (PromptInput) and the clipboard picture grabber it uses."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast

from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import TextArea

from .. import atpick, config, meter as voice_meter
from .commands import menu_rows

# A mouse report the terminal split: Textual read its ESC as the escape key and typed the rest ("[<35;40;12M").
# Happens when the app stalls for a moment, worst with /voice's mic and speaker threads running.
MOUSE_JUNK = re.compile(r"\[?<\d+;\d+;\d+[mM]")

if TYPE_CHECKING:
    from textual.binding import BindingType
    from textual.document._document import Document

    from .app import CodeApp


PASTE_DIR = Path(".autogod") / "pastes"   # under the working folder: the look rules only open images inside it


def grab_clipboard_image(folder: Path) -> str | None:
    """Save the picture on the OS clipboard (a screenshot) as a png under `folder`/.autogod/pastes and return its
    path relative to `folder`; None when the clipboard holds no picture. The terminal can only paste text, so this
    reads the clipboard itself."""
    import shutil
    import subprocess
    import sys
    d = folder / PASTE_DIR
    d.mkdir(parents=True, exist_ok=True)
    ign = d / ".gitignore"                 # screenshots never get committed, whatever repo AUTOGOD is opened in
    if not ign.exists():
        ign.write_text("*\n")
    base = time.strftime("paste-%Y%m%d-%H%M%S")
    if base.endswith(".png"):
        base = base[:-4]
    out = d / f"{base}.png"
    n = 1
    while out.exists():
        out = d / f"{base}-{n}.png"
        n += 1
    try:
        if sys.platform == "win32":
            ps = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                  "$i=[System.Windows.Forms.Clipboard]::GetImage();"
                  f"if($i){{$i.Save('{out}',[System.Drawing.Imaging.ImageFormat]::Png)}}")
            subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], timeout=8,
                           capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif shutil.which("wl-paste"):
            types = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=3).stdout
            if "image/png" in types.split():
                out.write_bytes(subprocess.run(["wl-paste", "--type", "image/png"], capture_output=True,
                                               timeout=5).stdout)
        elif shutil.which("xclip"):
            r = subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], capture_output=True,
                               timeout=5)
            if r.returncode == 0 and r.stdout:
                out.write_bytes(r.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    if out.exists() and out.stat().st_size > 0:
        return out.relative_to(folder).as_posix()
    out.unlink(missing_ok=True)
    return None


def grab_clipboard_text() -> str | None:
    """The text on the OS clipboard, off Windows. There ctrl+v reaches the app as a key (Windows Terminal turns it
    into a paste itself), and Textual's own ctrl+v pastes its private clipboard, which only holds what was copied
    inside the app. None on Windows, with no tool installed, or with no text copied."""
    import shutil
    import subprocess
    import sys
    if sys.platform == "win32":
        return None
    tools = [["pbpaste"]] if sys.platform == "darwin" else [
        ["wl-paste", "--no-newline", "--type", "text"], ["xclip", "-o", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--output"]]
    for argv in tools:
        if not shutil.which(argv[0]):
            continue
        try:
            r = subprocess.run(argv, capture_output=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout:
            return r.stdout.decode("utf-8", errors="replace")
    return None


class PromptInput(TextArea):
    """The prompt box. It wraps and grows a row at a time as you type (up to MAX_ROWS, then it scrolls), like Claude
    Code. enter sends; shift+enter, alt+enter or ctrl+j start a new line. A leading / opens the
    command menu (arrows move, tab completes, enter runs, esc closes). Multi-line pastes are kept whole behind a
    [paste] marker. `value` / `cursor_position` / `insert_text_at_cursor` keep the one-line box's names, so the rest
    of the app talks to it the same way. Typing the start of the guessed next message shows the rest in grey (right
    arrow or tab takes it)."""
    BINDINGS: ClassVar[list[BindingType]] = [Binding("ctrl+c", "smart_c", show=False)]
    NEWLINE_KEYS = ("shift+enter", "alt+enter", "ctrl+j")

    if TYPE_CHECKING:
        app: CodeApp

    class Submitted(Message):
        def __init__(self, value: str):
            super().__init__()
            self.value = value

    def __init__(self, *a, **kw):
        super().__init__(*a, soft_wrap=True, compact=True, show_line_numbers=False, highlight_cursor_line=False,
                         tab_behavior="focus", **kw)
        self.rows, self.sel, self.menu_open = [], 0, False
        self.pastes: list[str] = []
        self.images: list[str] = []   # pasted screenshots, behind [image N] markers until sent
        self.meter: float | None = None   # mic level 0..1 while recording: the caret draws as a level bar (meter.py)
        self._blink = True
        self.hist_pos = -1          # -1 = not browsing; else index into HISTORY (0 = newest)
        self.recalled: str | None = None   # text we just put in from history: a leading / must not pop the menu
        self.hist_draft = ""        # what they had typed before they started browsing
        self.rs: str | None = None  # ctrl+r search: the query while searching, None when not
        self.rs_n = 0               # which match (0 = newest) the preview is on
        self.at_open, self.at_rows, self.at_sel = False, [], 0     # the @ file picker
        self.at_q, self.at_start, self.at_dismiss = "", 0, None
        self.rw_open, self.rw_rows, self.rw_sel = False, [], 0      # the double-esc rewind list
        self.last_esc = 0.0

    # -- prompt history (shell style): up on the first line = older, down on the last = newer ---------------
    HISTORY: ClassVar[list[str]] = []
    HISTORY_MAX = 500
    HISTORY_PATH = config.HOME / "prompt_history.jsonl"     # ~/.autogod, or AUTOGOD_HOME when set (tests, a second profile)
    _history_loaded = False

    @classmethod
    def load_history(cls) -> None:
        """Read the file once (first box created); never again, so no disk reads on keypress. Local only."""
        if cls._history_loaded:
            return
        cls._history_loaded = True
        out: list[str] = []
        try:
            for line in cls.HISTORY_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    v = json.loads(line)
                except ValueError:
                    continue
                if isinstance(v, str) and v.strip():
                    out.append(v)
        except (OSError, UnicodeError):
            pass
        cls.HISTORY[:] = out[-cls.HISTORY_MAX:]

    @classmethod
    def record_history(cls, text: str) -> None:
        """Remember a sent message (slash commands too). Skips empty and an exact repeat of the last entry."""
        cls.load_history()
        if not text.strip() or (cls.HISTORY and cls.HISTORY[-1] == text):
            return
        cls.HISTORY.append(text)
        try:
            cls.HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            with cls.HISTORY_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(text, ensure_ascii=False) + "\n")
            if len(cls.HISTORY) > cls.HISTORY_MAX:        # trim the memory list and rewrite the file down to 500
                del cls.HISTORY[:-cls.HISTORY_MAX]
                cls.HISTORY_PATH.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in cls.HISTORY),
                                            encoding="utf-8")
        except OSError:
            pass

    def hist_step(self, older: bool) -> bool:
        """Move through history. True if it handled the key (the caret was on the edge line and there was somewhere to go)."""
        self.load_history()
        h = self.HISTORY
        if older:
            if self.cursor_location[0] != 0 or not h or self.hist_pos >= len(h) - 1:
                return False
            if self.hist_pos < 0:
                self.hist_draft = self.text
            self.hist_pos += 1
        else:
            if self.hist_pos < 0 or self.cursor_location[0] != self.document.line_count - 1:
                return False
            self.hist_pos -= 1
        self.recalled = h[-1 - self.hist_pos] if self.hist_pos >= 0 else self.hist_draft
        self.value = self.recalled
        return True

    # -- ctrl+r: reverse search through the history. The box itself is not touched until enter, so esc just closes ----
    def rs_matches(self) -> list[str]:
        """Past messages containing the query (case-insensitive), newest first, each text once."""
        self.load_history()
        q = (self.rs or "").lower()
        seen: set[str] = set()
        out: list[str] = []
        for t in reversed(self.HISTORY):
            if t not in seen and q in t.lower():
                seen.add(t)
                out.append(t)
        return out

    def rs_end(self, accept: bool) -> None:
        ms = self.rs_matches()
        pick = ms[self.rs_n % len(ms)] if accept and ms else None
        self.rs = None
        self.app.draw_menu(None, 0)
        if pick is not None:
            self.hist_pos = -1
            self.recalled = pick          # a leading / from history must not pop the command menu
            self.value = pick

    def rs_key(self, event: events.Key) -> None:
        k = event.key
        event.stop()
        event.prevent_default()
        if k in ("escape", "ctrl+c"):
            self.rs_end(False)
            return
        if k == "enter":
            self.rs_end(True)
            return
        if k == "ctrl+r":
            self.rs_n += 1
        elif k == "backspace":
            self.rs, self.rs_n = (self.rs or "")[:-1], 0
        elif event.is_printable and event.character:
            self.rs, self.rs_n = (self.rs or "") + event.character, 0
        self.app.draw_search(self)

    def set_meter(self, v: float | None) -> None:
        """Show the caret as a one-cell mic meter (v = 0..1), or None for the normal caret. Repaints only this box."""
        if v is None and self.meter is None:
            return
        if v is not None and self.meter is None:
            self._blink = self.cursor_blink
            self.cursor_blink = False             # no flicker while the meter is live
        elif v is None:
            self.cursor_blink = self._blink
        if v != self.meter:
            self.meter = v
            self.refresh()

    def render_line(self, y: int):
        strip = super().render_line(y)
        if self.meter is None:
            return strip
        from rich.segment import Segment
        from rich.style import Style
        from textual.strip import Strip
        from .motion import blend
        from .widgets import BOX_EDGE, WHITE
        cx, cy = self._cursor_offset
        sx, sy = self.scroll_offset
        col = cx - sx + self.gutter_width
        if y != cy - sy or not 0 <= col < strip.cell_length:
            return strip
        bg = next((seg.style.bgcolor for seg in strip.crop(col, col + 1) if seg.style and seg.style.bgcolor), None)
        ch = voice_meter.GLYPHS[max(1, round(self.meter * 8))]   # never blank: the caret stays findable when quiet
        style = Style(color=blend(BOX_EDGE, WHITE, self.meter), bgcolor=bg)   # brightness ramp, no hue change
        return Strip([*strip.crop(0, col), Segment(ch, style), *strip.crop(col + 1)], strip.cell_length)

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, v: str) -> None:
        self.load_text(v)
        self.move_cursor(self.document.end)

    @property
    def cursor_position(self) -> int:
        return cast("Document", self.document).get_index_from_location(self.cursor_location)

    @cursor_position.setter
    def cursor_position(self, i: int) -> None:
        self.move_cursor(cast("Document", self.document).get_location_from_index(max(0, min(i, len(self.text)))))

    def insert_text_at_cursor(self, t: str) -> None:
        self.insert(t)

    def move_cursor(self, location: tuple[int, int], select: bool = False, center: bool = False,
                    record_width: bool = True) -> None:
        # Textual's own keys pass center / record_width (down arrow does): a narrower signature crashed the app
        super().move_cursor(location, select=select, center=center, record_width=record_width)
        self.update_suggestion()

    def update_suggestion(self) -> None:
        g, v = getattr(self.app, "ghost", ""), self.text
        at_end = self.cursor_location == self.document.end
        self.suggestion = g[len(v):] if v and at_end and len(g) > len(v) and g.startswith(v) else ""

    def submit(self) -> None:
        self.hist_pos, self.hist_draft = -1, ""
        self.post_message(self.Submitted(self.text))

    def action_smart_c(self):
        self.app.cancel_predict()
        if self.app.copy_selection():
            return
        if self.app.busy:
            self.app.action_interrupt()
        elif not self.selection.is_empty:
            self.action_copy()
        else:
            self.app.notify("ctrl+q quits")

    def on_focus(self, event: events.Focus) -> None:
        self.app.draw_bar()          # the frame goes bright while you type

    def on_blur(self, event: events.Blur) -> None:
        self.app.draw_bar()

    def on_resize(self, event: events.Resize) -> None:
        if self.app.ghost:           # the grey guess is cut to the box, so it is re-cut when the box changes
            self.app.draw_placeholder()
        self.app.draw_bar()          # the frame's side walls follow the box's height

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        event.stop()
        v = self.text
        if MOUSE_JUNK.search(v):
            self.value = MOUSE_JUNK.sub("", v)     # fires this again with the clean text
            return
        self.app.motion.hold()     # typing wins: the smoke and banner sweep hold still until they pause
        self.app.input_label()
        self.app.typed(v)
        self.app.shell_cue(v.startswith("!"))
        if v == self.recalled:
            self.rows, self.menu_open = [], False
            self.at_open = False
        elif v.startswith("/") and " " not in v:
            self.recalled = None
            self.rows = menu_rows(v[1:], getattr(self.app, "cfg", None))
            self.sel = 0           # every new filter starts on its first row: the exact name when there is one
            self.menu_open = bool(self.rows)
        else:
            self.recalled = None
            was = self.menu_open
            self.rows, self.menu_open = [], False
            if was:                      # the slash was deleted: the menu goes with it
                self.app.draw_menu(None, 0)
            self.at_refresh()
            return
        self.at_open = False
        self.app.draw_menu(self.rows if self.menu_open else None, self.sel)

    def close_menu(self):
        self.rows, self.menu_open = [], False
        self.at_open, self.at_rows = False, []
        self.app.draw_menu(None, 0)

    async def paste_image(self) -> bool:
        """A picture on the clipboard shows in the box as [image N]; on send it becomes @.autogod/pastes/....png, which
        the normal @image attach sends with the message (say image, not the path). False when there
        is no picture."""
        rel = await asyncio.to_thread(grab_clipboard_image, self.app.cwd)
        if not rel:
            return False
        before = self.value[:self.cursor_position]
        self.images.append(rel)
        self.insert_text_at_cursor(("" if not before or before[-1].isspace() else " ") + f"[image {len(self.images)}] ")
        return True

    # -- @ file picker: @ at the start or after a space lists files under the working folder ----------------
    def at_token(self):
        """(start column, query) of the @token ending at the caret, or None."""
        row, col = self.cursor_location
        line = self.document.get_line(row)[:col]
        m = atpick.TOKEN.search(line)
        return (m.start(1) - 1, m.group(1)) if m else None

    def at_refresh(self) -> None:
        tok = self.at_token()
        if tok is None:
            self.at_dismiss = None          # the @ is gone: a new one may open the picker again
        if tok is None or tok[0] == self.at_dismiss:
            if self.at_open:
                self.at_open, self.at_rows = False, []
                self.app.draw_menu(None, 0)
            return
        start, q = tok
        if not self.at_open or q != self.at_q:
            self.at_sel = 0
        self.at_start, self.at_q, self.at_open = start, q, True
        idx = self.app.at_files()
        self.at_rows = atpick.rank(idx, q) if idx is not None else []
        self.at_sel = min(self.at_sel, max(0, len(self.at_rows) - 1))
        self.app.draw_at(self)

    def at_accept(self) -> None:
        path = self.at_rows[self.at_sel]
        row, col = self.cursor_location
        self.at_dismiss = None
        self.replace("@" + path + ("" if path.endswith("/") else " "), (row, self.at_start), (row, col))

    async def _on_paste(self, event: events.Paste) -> None:
        if await self._paste_special(event.text):
            event.stop()
            event.prevent_default()           # or TextArea's own paste handler types it in as well
        # Else a one-line paste: TextArea._on_paste types it. Textual calls every class's handler down the MRO, so
        # calling super() here too typed every terminal paste twice (first-run test).

    async def _paste_special(self, raw: str) -> bool:
        """The pastes that are not plain typing: a screenshot (empty paste), dropped files, several lines. True when
        it took the paste; False leaves a one-line paste to be typed in."""
        text = raw.replace("\r\n", "\n")
        if not text.strip():                  # ctrl+v with a screenshot copied: the terminal sends an empty paste
            await self.paste_image()
            return True
        dropped = self.app.dropped_files(text)
        if dropped:                           # files dragged in from Explorer: attach them, don't type their paths
            self.app._attach_paths(dropped)
            return True
        if "\n" in text.strip("\n"):
            self.pastes.append(text)
            n = text.strip("\n").count("\n") + 1
            self.insert_text_at_cursor(f"[paste {len(self.pastes)}: {n} lines]")
            return True
        return False

    def expand_paste(self, value: str) -> tuple[str, str]:
        """(what the agent gets, what the chat shows): pastes go in whole in both; [image N] stays in the chat and
        becomes its @path for the agent."""
        for i, t in enumerate(self.pastes, 1):
            n = t.strip("\n").count("\n") + 1
            value = value.replace(f"[paste {i}: {n} lines]", "\n" + t.strip("\n") + "\n")
        shown = value
        for i, rel in enumerate(self.images, 1):
            value = value.replace(f"[image {i}]", f"@{rel}")
        self.pastes.clear()
        self.images.clear()
        return value.strip(), shown.strip()

    def rewind_close(self) -> None:
        self.rw_open, self.rw_rows = False, []
        self.app.draw_menu(None, 0)

    def rewind_key(self, event: events.Key) -> bool:
        """Keys while the rewind list is open. True = the key was used."""
        k = event.key
        if k in ("up", "down"):
            self.rw_sel = (self.rw_sel + (1 if k == "down" else -1)) % len(self.rw_rows)
            self.app.draw_rewind(self)
        elif k == "enter":
            row = self.rw_rows[self.rw_sel]
            if row["old"]:
                self.app.chat_note("That message is from before the last compaction, so it can't be rewound to.", "warn")
                return True
            self.rewind_close()
            self.app.run_worker(self.app.rewind_to(row), exclusive=True, group="rewind")
        elif k in ("escape", "ctrl+c"):
            self.rewind_close()
        else:
            return False
        return True

    async def _on_key(self, event: events.Key) -> None:
        if self.rw_open:
            if self.rewind_key(event):
                event.stop()
                event.prevent_default()
                return
            self.rewind_close()                       # any other key: the list closes and the key types
        elif (event.key == "escape" and self.rs is None and not self.at_open and not self.menu_open
              and not getattr(getattr(self.app, "eye", None), "hands_free", False)):   # /voice: esc always leaves it
            if getattr(self.app, "ghost", ""):
                self.app.cancel_predict()
                event.stop()
                event.prevent_default()
                return
            now = time.monotonic()
            sw = self.app.shell_worker                # a finished "!" command no longer counts as something running
            quiet = not self.app.busy and (sw is None or sw.is_finished) \
                and not isinstance(self.app.screen, ModalScreen)
            if quiet and now - self.last_esc <= 0.5:
                self.last_esc = 0.0
                event.stop()
                event.prevent_default()
                self.app.open_rewind()
                return
            self.last_esc = 0.0 if self.app.busy else now
        if self.rs is not None:
            self.rs_key(event)
            return
        if event.key == "ctrl+r":
            event.stop()
            event.prevent_default()
            self.close_menu()
            self.rs, self.rs_n = "", 0
            self.app.draw_search(self)
            return
        if self.at_open:
            k = event.key
            if k == "escape":
                event.stop()
                event.prevent_default()
                self.at_dismiss = self.at_start
                self.at_open, self.at_rows = False, []
                self.app.draw_menu(None, 0)
                return
            if self.at_rows and k in ("up", "down"):
                event.stop()
                event.prevent_default()
                self.at_sel = (self.at_sel + (1 if k == "down" else -1)) % len(self.at_rows)
                self.app.draw_at(self)
                return
            if self.at_rows and k in ("tab", "enter"):
                event.stop()
                event.prevent_default()
                self.at_accept()
                return
        if self.menu_open and self.rows:
            k = event.key
            if k in ("up", "down"):
                event.stop()
                event.prevent_default()
                self.sel = (self.sel + (1 if k == "down" else -1)) % len(self.rows)
                self.app.draw_menu(self.rows, self.sel)
                return
            if k == "escape":
                event.stop()
                event.prevent_default()
                self.value = ""
                self.close_menu()
                return
            if k in ("tab", "enter"):
                event.stop()
                event.prevent_default()
                name = self.rows[self.sel][0]
                if k == "enter":
                    self.value = "/" + name
                    self.close_menu()
                    self.submit()
                    return
                self.value = "/" + name
                self.cursor_position = len(self.value)
                self.close_menu()
                return
        if event.key in ("up", "down") and not self.menu_open and self.hist_step(event.key == "up"):
            event.stop()
            event.prevent_default()
            return
        if event.key != "space" and (vc := getattr(self.app, "voice", None)) is not None:
            vc.other_key()                    # a letter between spaces: they were typed, never a hold
        if event.key == "space" and not self.menu_open and self.app.voice.space_down():   # held space = talking
            event.stop()
            event.prevent_default()
            return
        if (event.key == "tab" or (event.key == "right" and self.cursor_location == self.document.end)) and self.app.take_ghost():   # tab or right takes the grey guess
            event.stop()
            event.prevent_default()
            return
        if event.key in ("alt+v", "ctrl+v"):   # paste a screenshot; ctrl+v with no picture pastes text as usual
            got = await self.paste_image()
            if got or event.key == "alt+v":
                event.stop()
                event.prevent_default()
                if not got:
                    self.app.notify("no picture on the clipboard", timeout=2)
                return
            text = await asyncio.to_thread(grab_clipboard_text)     # ctrl+v, no picture: the system clipboard's text
            if text:
                event.stop()
                event.prevent_default()
                if not await self._paste_special(text):      # the same road a terminal paste takes
                    self.insert_text_at_cursor(text)
                return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.submit()
            return
        if event.key in self.NEWLINE_KEYS:
            event.stop()
            event.prevent_default()
            self.insert(chr(10))
            return
        await super()._on_key(event)
