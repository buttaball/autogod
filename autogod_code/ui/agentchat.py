"""One subagent's chat, as a pop-up: what it was told, what it said, one short line per tool call, live while it
runs. Type at the bottom and enter to talk to it (Agents.say); esc goes back to the main chat. Opening and closing
it changes nothing about the agent. Boxed, square corners, no hint rows (the keys are in /help). The state is
written as a word and a symbol, never colour alone."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from .. import qwenstyle
from ..subagents import LIVE
from .widgets import ACCENT, BG, BOX_EDGE, FIELD, INK, MUTED

if TYPE_CHECKING:
    from textual.binding import BindingType

MARK = {"waiting": "◇", "running": "◆", "done": "✓", "unfinished": "△", "failed": "✗", "stopped": "■"}
TOOL_CAP = 110
TEXT_CAP = 4000


class SessionLoadError(Exception):
    """The agent's saved chat file is there but can't be read: showing anything else would be the wrong transcript."""


def messages_of(sub) -> list[dict]:
    """The agent's conversation: live from its child while it runs, else from its saved session file."""
    child = getattr(sub, "child", None)
    if child is not None and sub.state in LIVE:
        return list(child.session.messages)
    path = getattr(sub, "session", None)
    if path is not None:
        try:
            if path.is_file():
                from ..sessions import Session
                from .. import problems
                s = Session.load(path)
                if s.skipped:
                    problems.warn(f"{s.skipped} unreadable lines skipped in {path}", kind=f"skipped:{path}")
                return list(s.messages)
        except (OSError, ValueError, KeyError) as e:
            raise SessionLoadError(f"can't load this agent's saved chat {path}: {type(e).__name__}: {e}") from e
    return list(child.session.messages) if child is not None else []


def tool_line(call: dict) -> str:
    """`▸ read: looking at the parser` : the tool and its why, never the raw arguments."""
    name, raw = qwenstyle.call(call.get("function") or {})
    name = name or "tool"
    try:
        args = json.loads(raw or "{}")
    except (ValueError, TypeError):
        args = {}
    why = " ".join(str(args.get("why") or "").split()) if isinstance(args, dict) else ""
    t = f"▸ {name}" + (f": {why}" if why else "")
    return t if len(t) <= TOOL_CAP else t[:TOOL_CAP - 3] + "..."


def render(msgs: list[dict], n: int, notes: list[str]) -> Text:
    t = Text()
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        body = str(m.get("content") or "").strip()
        if role == "user" and body:
            t.append(f"you: ", style=f"bold {ACCENT}")
            t.append(body[:TEXT_CAP] + "\n\n", style=INK)
        elif role == "assistant":
            if body:
                t.append(f"agent {n}: ", style=f"bold {ACCENT}")
                t.append(body[:TEXT_CAP] + "\n", style=INK)
            for c in m.get("tool_calls") or []:
                t.append("  " + tool_line(c) + "\n", style=MUTED)
            t.append("\n")
    for line in notes:
        t.append(line + "\n", style=f"bold {INK}")
    if not t.plain.strip():
        t.append("Nothing said yet.", style=MUTED)
    return t


class AgentChat(ModalScreen[None]):
    """Watch or talk to one subagent."""
    DEFAULT_CSS = f"""
    AgentChat {{ align: left bottom; background: transparent; }}
    #gbox {{ width: 100%; height: 100%; border: none; border-top: solid {BOX_EDGE}; background: {BG}; padding: 0 1; }}
    #gtitle {{ height: 3; border: solid {BOX_EDGE}; padding: 0 1; color: {INK}; text-style: bold; }}
    #gscroll {{ height: 1fr; border: solid {BOX_EDGE}; background: {FIELD}; padding: 0 1; }}
    #gtext {{ height: auto; }}
    #ginput {{ height: 3; border: solid {BOX_EDGE}; background: {FIELD}; color: {INK}; }}
    #ginput:focus {{ border: heavy {ACCENT}; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "close", "close")]

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self.notes: list[str] = []
        self._key: tuple = ()
        self._file: tuple = ()            # the saved chat file last read (path, time, size) and what it held
        self._file_msgs: list[dict] = []

    @property
    def agents(self):
        return self.app.agent.agents

    def compose(self):
        with Vertical(id="gbox"):
            yield Static("", id="gtitle")
            with VerticalScroll(id="gscroll"):
                yield Static("", id="gtext")
            yield Input(placeholder="say something to this agent", id="ginput")

    def on_mount(self) -> None:
        self.query_one("#ginput", Input).focus()
        self.draw()
        self.set_interval(1, self.draw)

    def _msgs(self, s) -> list[dict]:
        """messages_of, but a finished agent's saved file is read once, not on every one-second draw: it is read
        again only when the file changed (its time or size)."""
        path = getattr(s, "session", None)
        if path is None or (getattr(s, "child", None) is not None and s.state in LIVE):
            return messages_of(s)
        try:
            st = path.stat()
            stamp = (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            return messages_of(s)
        if stamp != self._file:
            msgs = messages_of(s)             # a file that can't be read raises here, and is tried again next time
            self._file, self._file_msgs = stamp, msgs
        return self._file_msgs

    def head(self) -> Text:
        s = self.agents.subs.get(self.n)
        if s is None:
            return Text(f"agent {self.n} · gone", no_wrap=True, overflow="ellipsis")
        name = s.title if s.named and s.title else f"agent {self.n}"
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(f"{name} · {MARK.get(s.state, '·')} {s.state} · {self.agents.live()} of {self.agents.cfg.max}")
        return t

    def draw(self) -> None:
        s = self.agents.subs.get(self.n)
        self.query_one("#gtitle", Static).update(self.head())
        try:
            msgs = self._msgs(s) if s is not None else []
        except SessionLoadError as e:           # say so in place of the transcript (never a different one)
            if self._key != ("error", str(e)):
                self._key = ("error", str(e))
                self.query_one("#gtext", Static).update(Text(str(e)))
                self.app.notify_once("agentchat", str(e))
            return
        key = (len(msgs), len(str(msgs[-1])) if msgs else 0, len(self.notes))
        if key == self._key:
            return
        self._key = key
        box = self.query_one("#gscroll", VerticalScroll)
        at_end = box.scroll_y >= box.max_scroll_y - 1
        self.query_one("#gtext", Static).update(render(msgs, self.n, self.notes))
        if at_end:
            box.call_after_refresh(box.scroll_end, animate=False)

    async def on_input_submitted(self, e: Input.Submitted) -> None:
        e.stop()
        text = e.value.strip()
        e.input.value = ""
        if not text:
            return
        s = self.agents.subs.get(self.n)
        if s is not None and s.state not in LIVE:
            self.notes.append(f"agent {self.n} is {s.state}, so it can't take messages.")
        else:
            reply = await self.agents.say(self.n, text)
            self.notes.append(reply or f"you (sent, agent {self.n} hears it after its current step): {text[:300]}")
        self._key = ()
        self.draw()

    def action_close(self) -> None:
        self.dismiss(None)
