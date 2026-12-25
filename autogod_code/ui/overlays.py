"""The prompt overlays: the / menu, rewind, the @ file picker, ctrl+r search and dropped files (mixed into CodeApp)."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from rich.text import Text
from textual.widgets import Static

from .. import atpick, sessions
from ..banner import Banner
from ..policy import resolve as resolve_path
from . import nativepick
from .commands import menu_text
from .prompt import PromptInput
from .screens import FilePicker
from .welcome import Welcome
from .widgets import DIM, INK, WHITE

def rewind_when(ts: float, now: float) -> str:
    """How long ago a message was sent, for the rewind list: minutes while recent, else the 12-hour time."""
    if not ts:
        return ""
    d = now - ts
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    t = time.localtime(ts)
    h = t.tm_hour % 12 or 12
    return f"{h}:{t.tm_min:02d} {'AM' if t.tm_hour < 12 else 'PM'}" + ("" if d < 86400 else time.strftime(" %b ", t) + str(t.tm_mday))



class OverlayMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    # -- menu ----------------------------------------------------------------------------------
    def menu_shown(self, m: Static, on: bool) -> None:
        """Show or hide the menu box (commands, @ files, rewind, ctrl+r). The welcome floats on the top layer, so it
        would paint over the menu: it goes invisible while the menu is up and comes back as it was when it closes."""
        m.styles.display = "block" if on else "none"
        self.query_one(Welcome).visible = not on

    def draw_menu(self, rows, sel):
        m = self.query_one("#menu", Static)
        if not rows:
            self.menu_shown(m, False)
            return
        self.menu_shown(m, True)
        wide = self.query_one("#left").size.width
        m.border_title = "COMMANDS · up/down · enter runs · tab completes · esc closes" if wide >= 70 else "COMMANDS"
        tray = len(self._tray_rows) + 1 if self._tray_rows else 0      # the tray's rows and its bottom line
        cap = max(3, min(16, self.size.height - self.query_one(Banner).height_now() - tray - 5 - 1))   # short window, short menu
        m.styles.max_height = cap
        room = cap - 2                                   # rows inside the border
        first = min(max(0, sel - room + 1), max(0, len(rows) - room))
        m.update(menu_text(rows[first:first + room], sel - first, max(20, wide - 2)))

    # -- rewind: double-esc or /rewind lists their earlier messages; picking one cuts the chat back to before it
    # --------
    def open_rewind(self) -> None:
        if self.busy:
            self.chat_note("Busy. esc stops the turn first.", "warn")
            return
        rows = sessions.user_turns(self.agent.session.messages)
        if not rows:
            self.chat_note("Nothing to rewind to yet.")
            return
        box = self.query_one("#prompt", PromptInput)
        box.close_menu()
        box.rw_rows = rows
        box.rw_sel = len(rows) - 1                    # newest (bottom) first
        box.rw_open = True
        self.draw_rewind(box)

    def draw_rewind(self, box) -> None:
        m = self.query_one("#menu", Static)
        wide = self.query_one("#left").size.width
        rows = box.rw_rows
        cap = max(3, min(12, self.size.height - 12))
        room = cap - 2
        self.menu_shown(m, True)
        m.styles.max_height = cap
        m.border_title = "REWIND · up/down · enter picks · esc closes" if wide >= 70 else "REWIND"
        first = min(max(0, box.rw_sel - room + 1), max(0, len(rows) - room))
        width = max(20, wide - 6)
        t = Text(no_wrap=True, overflow="ellipsis")
        now = time.time()
        last = min(len(rows), first + room) - 1
        for k in range(first, last + 1):
            r = rows[k]
            on = k == box.rw_sel
            when = rewind_when(r["ts"], now)
            tail = "  (before compaction)" if r["old"] else ""
            prev = " ".join(r["text"].split())
            left = ("▸ " if on else "  ") + prev
            right = f"  {when}{tail}"
            room_l = max(8, width - len(right))
            left = (left[:room_l - 1] + "…") if len(left) > room_l else left
            line = (left.ljust(room_l) + right)[:width].ljust(width)
            style = f"bold {WHITE} reverse" if on else (DIM if r["old"] else INK)
            t.append(line + ("\n" if k < last else ""), style=style)
        m.update(t)

    async def rewind_to(self, row: dict) -> None:
        self.cancel_predict()
        if self.busy:
            return
        sess = self.agent.session
        sess.truncate(row["i"])
        self.agent.rewound()                          # the old size is not this chat's any more
        self._sent = bool(sess.messages)
        self.sync_newchat()                           # back to the first message = an empty chat: the welcome returns
        await self.chat.remove_children()
        self.steps = []
        self.render_history(sess.messages)
        self.call_after_refresh(self.recount_crowded)   # rewound to a short chat: the logo comes back
        prev = " ".join(row["text"].split())
        prev = prev[:60] + "..." if len(prev) > 60 else prev
        self.chat_note(f"Rewound to before: {prev}. Files were not changed; use /undo for that.")
        self.draw_brief()
        box = self.query_one("#prompt", PromptInput)
        box.recalled = row["text"]                    # a leading / must not pop the command menu
        box.value = row["text"]
        box.cursor_position = len(box.value)
        box.focus()

    # -- @ file picker (the list is walked once in a thread, cached, refreshed when older than ~10 s) -----------
    def at_files(self):
        """The cached file list (None until the first walk ends). Starts a background walk when stale."""
        import threading
        import time as _t
        cache = getattr(self, "_at_cache", None)
        stale = cache is None or _t.time() - cache[0] > atpick.STALE_S or cache[2] != str(self.cwd)
        if stale and not getattr(self, "_at_busy", False):
            self._at_busy = True
            pol = self.agent.tools.policy
            root = self.cwd

            def work():
                stamp, err = _t.time(), None
                try:
                    idx = atpick.build_index(root, pol.blocked_file, pol.blocked_dir)
                except Exception as e:             # the picker would show nothing: say why, and look again in a few seconds
                    idx, err = [], f"{type(e).__name__}: {e}"
                    stamp -= atpick.STALE_S - 3
                self._at_cache = (stamp, idx, str(root))
                self._at_busy = False
                try:
                    if err:
                        self.call_from_thread(self.notify_once, "at-index", f"@ file list failed: {err}")
                    self.call_from_thread(self._at_done)
                except RuntimeError:               # the app is already closing
                    pass
            threading.Thread(target=work, daemon=True).start()
        return cache[1] if cache else None

    def _at_done(self) -> None:
        box = self.query_one("#prompt", PromptInput)
        if box.at_open:
            box.at_refresh()

    def draw_at(self, box) -> None:
        m = self.query_one("#menu", Static)
        wide = self.query_one("#left").size.width
        self.menu_shown(m, True)
        m.styles.max_height = atpick.MAX_ROWS + 2
        m.border_title = "FILES · up/down · tab/enter pick · esc closes" if wide >= 70 else "FILES"
        t = Text(no_wrap=True, overflow="ellipsis")
        width = max(10, wide - 6)
        if getattr(self, "_at_cache", None) is None:
            t.append("  indexing...", style=DIM)
        elif not box.at_rows:
            t.append("  no match", style=DIM)
        else:
            for k, p in enumerate(box.at_rows):
                on = k == box.at_sel
                line = ("▸ " if on else "  ") + p
                line = line[:width].ljust(width)
                t.append(line, style=f"bold {WHITE} reverse" if on else INK)
                if k < len(box.at_rows) - 1:
                    t.append("\n")
        m.update(t)

    def dropped_files(self, text: str) -> list[str]:
        """A drag-and-drop from Explorer arrives as a paste of full paths ("C:\\...\\a b.txt" quoted when it has spaces).
        All of them existing files = a drop; anything else is ordinary pasted text."""
        t = text.strip()
        if not t or "\n" in t:
            return []
        paths = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', t)]
        ok = paths and all(Path(x).is_absolute() and Path(x).is_file() for x in paths)
        return paths if ok else []

    # -- ctrl+r overlay ----------------------------------------------------------------------------
    def draw_search(self, box) -> None:
        from rich.markup import escape
        m = self.query_one("#menu", Static)
        ms = box.rs_matches()
        q = box.rs or ""
        wide = self.query_one("#left").size.width
        pos = f"  {box.rs_n % len(ms) + 1}/{len(ms)}" if ms else "  no match"
        hint = " | ctrl+r older | enter uses it | esc cancels" if wide >= 70 else ""
        self.menu_shown(m, True)
        m.styles.max_height = 8
        m.border_title = escape(f"search: {q}_{pos}{hint}")
        t = Text(no_wrap=True, overflow="ellipsis")
        width = max(20, wide - 6)
        if ms:
            start = box.rs_n % len(ms)
            for i, h in enumerate(ms[start:start + 5]):
                flat = " | ".join(x for x in h.split("\n") if x.strip()) or h
                t.append(("> " if i == 0 else "  ") + (flat if len(flat) <= width else flat[:width - 3] + "..."),
                         style=f"bold {WHITE}" if i == 0 else DIM)
                t.append("\n")
            t.rstrip()
        else:
            t.append("nothing in your history matches", style=DIM)
        m.update(t)

    async def _attach_native(self):
        """The cross: the real OS file explorer (a worker thread, so the screen does not freeze). Where there is
        none (or in a shot or test run, which never opens a real window) the app's own picker opens instead."""
        pick = nativepick.pick_files
        got = None
        if not (self.shot and pick is nativepick.REAL):
            try:
                got = await asyncio.to_thread(pick, self.cwd)
            except Exception:
                got = None
        if got is None:
            self.push_screen(FilePicker(self.cwd, self.agent.policy), self._attached)
        else:
            self._attach_paths(got)

    def _attached(self, path):
        if path:
            self.attach.append(path)
        self.set_phase("")
        self.focus_prompt()

    def _attach_paths(self, paths: list[str]) -> None:
        """Files picked in the OS explorer. The app's own picker never shows blocked folders or image/video files,
        so anything the explorer hands over is checked the same way here; the read tool checks again at send."""
        pol = self.agent.policy
        for raw in paths:
            p = resolve_path(raw, self.cwd)
            if pol.blocked_file(p):
                self.notify(f"{p.name}: {pol.why_blocked(p)}", severity="warning")
            elif not p.is_file():
                self.notify(f"{p.name}: not a file", severity="warning")
            elif str(Path(raw)) not in self.attach:
                self.attach.append(str(Path(raw)))
        self._attached(None)
