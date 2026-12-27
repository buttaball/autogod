"""The chat transcript: mounting, scroll follow, notes, diffs, tl;dr and replaying an old chat (mixed into CodeApp)."""
from __future__ import annotations

import json
import re

from rich.text import Text
from textual.containers import VerticalScroll

from .. import qwenstyle, sessions
from ..messages import EVENT_TAG, GO_TAG, GOD_TAG, REVIEW_TAG
from ..tools import Result
from ..wallpaper import refresh_inside
from .widgets import Answer, BubbleRow, Fold, Notice, StageCard, Thinking, ToolCard, TurnRule, UserMsg, is_update, ok_status, step_note
from .prompt import PromptInput
from .working import Working


_EXIT = re.compile(r"^\[exit code (-?\d+|None)(: nothing matched or the files differ, not an error)?\]$", re.M)


def saved_status(name: str, text: str) -> tuple[str, dict]:
    """A saved tool result's status word and card summary, as they were when it ran. The chat file keeps only the
    text, so a resumed or rewound chat showed every command as OK: a failed one lost its FAILED mark, the fold line
    its "1 failed", and ctrl+f found nothing. A command's text ends with its exit code line (tools.t_bash)."""
    if text.startswith("Refused"):
        return "BLOCKED", {}
    if text.startswith("Denied"):
        return "DENIED", {}
    if text.startswith(("Error", "Interrupted")):
        return "FAILED", {}
    if name == "bash" and (found := _EXIT.findall(text)):
        code, quiet = found[-1]                # the last one: the command's own output may print such a line too
        word = "OK" if code == "0" else "OK (no match)" if quiet else f"FAILED (exit {code})"
        return word, {"summary": f"exit {code}"}
    return "OK", {}


class TranscriptMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    def action_jump_failure(self) -> None:
        """ctrl+f: open the newest folded line with a failure in it, and its failed card, and scroll there."""
        for f in reversed(list(self.chat.query(Fold))):
            if not f.summary()[1]:
                continue
            card = next((w for w in reversed(f.items) if isinstance(w, ToolCard) and not ok_status(w.status)
                         and w.status != "BACKGROUND"), None)
            if not f.open:
                f.toggle()
            if card is not None:
                if not card.open:
                    card.toggle()
                self.stick = False                   # they went looking: don't drag them back to the bottom
                self.call_after_refresh(self.chat.scroll_to_widget, card, animate=False)
                card.focus()
            return
        self.notify("No failures in this chat.", timeout=2)

    # -- chat helpers --------------------------------------------------------------------------
    @property
    def chat(self) -> VerticalScroll:
        return self.query_one("#chat", VerticalScroll)

    def _at_end(self) -> bool:
        c = self.chat
        return c.scroll_y >= c.max_scroll_y - 2

    def _scrolled(self, old: float, new: float) -> None:
        """Any scroll up (wheel, scrollbar, keys, a drag past the top) lets go of the bottom; getting back to it holds on
        again. Any move up counts, however small: a wheel click is 2 rows, and "up" used to mean more than 2 rows from the
        bottom, so a click up while it printed never let go and the next word pulled them straight back. A chat that shrank pulls scroll_y down to its new bottom: that one is not them."""
        refresh_inside(self.chat, new - old)
        if new < old and new < self.chat.max_scroll_y:
            self.stick = False
        elif self._at_end():
            self.stick = True
            self.query_one("#jump").display = False

    def _to_end(self) -> None:
        """Follow the bottom, if they still want it when this runs: a scroll queued before their wheel click must not undo
        it, and while their mouse button is down the chat holds still, so the text they are dragging over doesn't slide away.
        immediate: this already runs after the refresh, and Textual's own scroll_end waits for one more, which landed
        after their wheel click and undid it.
        What was just mounted may not be laid out yet when this runs, so the bottom it reaches can be short of the real
        one: _grew follows the chat's size when the layout lands. force: at that moment the scrollbar may not be up yet
        (the chat only just outgrew the screen), and without it Textual refuses to scroll."""
        if self.stick and not self.mouse_held:
            self.chat.scroll_end(animate=False, immediate=True, force=True)

    def _grew(self, old, new) -> None:
        """The chat's content changed size (watched on its virtual_size): follow the new bottom if they still want it.
        Without this, a long chat opened part way up and a new line went unfollowed, because _to_end ran before the
        layout (scripts/stick_check.py)."""
        if new.height > old.height:
            self._to_end()
        self.check_crowded()

    def check_crowded(self) -> None:
        """The chat fills from the bottom; once it can scroll, it has reached the banner, so the banner leaves
        (bar.sync_newchat). Textual pads virtual_size up to the visible height, so "can scroll" is the test."""
        if not getattr(self, "_crowded", True) and self.chat.size.height and self.chat.max_scroll_y > 0:
            self._crowded = True
            self.sync_newchat()

    def recount_crowded(self) -> None:
        """After a resume or a rewind swapped the whole chat: a short one brings the logo back, a long one keeps it
        away. Run after the refresh, so the new rows are laid out."""
        full = bool(self.chat.size.height and self.chat.max_scroll_y > 0)
        if full != self._crowded:
            self._crowded = full
            self.sync_newchat()

    def jump_down(self) -> None:
        """Back to the newest message, and follow it from here."""
        self.stick = True
        self.query_one("#jump").display = False
        self.call_after_refresh(self.chat.scroll_end, animate=False)

    def _mount(self, w):
        follow = self.stick
        if isinstance(w, BubbleRow):
            self.motion.fade_in(w)
        live = self.working if self.working is not None and self.working.live and w is not self.working else None
        if live:
            self.chat.mount(w, before=live)   # the working line stays the last thing
        else:
            self.chat.mount(w)
        if follow:
            self.call_after_refresh(self._to_end)
        elif w.display:
            self.query_one("#jump").display = True     # they are reading further up: say there is something new
        return w

    def keep_place(self, w, change) -> None:
        """Open or close something without losing their place: the row they touched (w) stays on the same screen line
        after the chat re-lays out, and the chat stops following the bottom until they scroll back down."""
        c = self.chat
        before = w.region.y if w.region.height else None
        change()
        if before is None:
            return
        self.stick = False

        def put_back():
            if w.is_attached and w.region.height:
                c.scroll_to(y=c.scroll_y + w.region.y - before, animate=False)
        self.call_after_refresh(put_back)

    def _turn_rule(self, ts: float) -> None:
        """The line between turns, before every message of their but the chat's first."""
        if self.chat.query(UserMsg):
            self._mount(TurnRule(ts))

    def _follow(self):
        if self.stick:
            self.call_after_refresh(self._to_end)
        else:
            self.query_one("#jump").display = True

    def show_diff(self, d: str) -> None:
        """/diff: a long diff goes in a folded card (enter or a click opens it), not straight into the chat."""
        if not d:
            self.chat_note("The last turn changed no files.")
            return
        lines = d.splitlines()
        add = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
        sub = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
        card = self._mount(ToolCard("diff", "{}", "the last turn's changes"))
        card.finish(Result(d, True, "OK", "", {"summary": f"+{add} -{sub}"}))

    def chat_note(self, text: str, level: str = "info", fixable: bool | None = None, button: dict | None = None):
        """One boxed note. A warning gets a FIX line (click: fix_error) unless fixable=False, which the fix feature's own
        notes pass so a FIX never offers to fix a FIX. button (go, mark, hint: see Notice) puts its own button there."""
        if button:
            fixable = False
        n = Notice(Text(text), text if (level == "warn" if fixable is None else fixable and level == "warn") else "", **(button or {}))
        if level == "warn":
            n.add_class("warn")
        self._mount(n)

    def offer_continue(self, text: str = "") -> None:
        """A turn stopped short (esc, an error, or a chat resumed after a crash that ended mid-turn): one CONTINUE line,
        and a click sends "continue" so they don't have to type "go" each time. Only the newest one
        is live: the next turn takes it away."""
        self.drop_continue()
        self._go_on = self._mount(Notice(Text(text), go=self.continue_turn))

    def drop_continue(self) -> None:
        go = getattr(self, "_go_on", None)
        self._go_on = None
        if go is not None and go.is_attached:
            go.remove()

    def continue_turn(self) -> None:
        if self.busy:
            return
        box = self.query_one("#prompt", PromptInput)
        if box.text.strip():                          # sending would wipe what they have typed
            self.chat_note("Your message box has text. Send it, or clear it and press CONTINUE again.")
            return
        box.post_message(PromptInput.Submitted("continue"))

    def _last_shown(self):
        """The newest visible thing in the chat (the live working line and hidden widgets skipped)."""
        for w in reversed(self.chat.children):
            if not isinstance(w, Working) and w.display:
                return w
        return None

    def action_toggle_folds(self) -> None:
        """ctrl+o: open every folded line in the chat (the hidden thinking-only ones show too), or fold them all back."""
        Fold.reveal = not Fold.reveal
        top = self.chat.region.y            # the top row they can see stays put while everything opens or shuts
        anchor = next((w for w in self.chat.children if w.display and w.region.height and w.region.y >= top), None)

        def flip():
            for f in self.chat.query(Fold):
                if f.open != Fold.reveal:
                    f.toggle()
                else:
                    f.redraw()
        if anchor is None:
            flip()
            self._follow()
        else:
            self.keep_place(anchor, flip)

    def render_history(self, msgs: list[dict]):
        cards: dict[str, ToolCard] = {}
        said = False
        last_todo = ""
        for i, m in enumerate(msgs, 1):
            role = m.get("role")
            if role == "user":
                c = str(m.get("content") or "")
                if c.startswith("[Summary of the earlier conversation]"):
                    self.chat_note("(earlier turns were compacted into a summary)")
                    continue
                stamp = sessions._STAMP.match(c)
                if c.startswith("[") and "]\n" in c[:60]:
                    c = c[c.index("]\n") + 2:]
                if c.startswith(GO_TAG):
                    continue
                if c.startswith(REVIEW_TAG):
                    self._mount(StageCard("REVIEW", c.split("\n\n", 1)[-1]))
                    continue
                if c.startswith(GOD_TAG):       # an old chat's GOD MODE stage: not their words
                    continue
                c = sessions.strip_blocks(c)    # old [effort: ...] and mid-turn blocks are not what they typed
                c, sep, notes = c.partition(f"\n\n{EVENT_TAG}\n")
                if c.startswith(EVENT_TAG):     # job notes (or the wake-up line) are not their words either
                    c, sep, notes = "", "x", c[len(EVENT_TAG):].lstrip()
                if c.strip():
                    ts = 0.0
                    if stamp:
                        try:
                            from datetime import datetime
                            ts = datetime.strptime(stamp.group(1), "%b %d, %Y, %I:%M %p").timestamp()
                        except ValueError:
                            pass
                    self._turn_rule(ts)
                    self._mount(UserMsg(c, who=self.cfg.name))
                    said = False
                if sep:
                    for line in notes.split("\n\n"):
                        if re.match(r"job \d+ \(", line):
                            self.chat_note("(" + line.split("\n", 1)[0].rstrip(":") + ")")
            elif role == "assistant":
                if m.get("reasoning_content"):
                    f = self._fold()
                    last = f.items[-1] if f.items else None
                    if isinstance(last, Thinking) and last.restored:
                        last.buf.append("\n\n" + m["reasoning_content"])   # back-to-back steps stay one strip
                    else:
                        th = Thinking()
                        th.buf = [m["reasoning_content"]]
                        th.t1, th.restored = th.t0, True
                        self._fold_in(th, i)
                        th.redraw()
                body = str(m.get("content") or "")
                if body.lstrip().startswith("<plan>") and "</plan>" in body:
                    plan, body = body.lstrip()[6:].split("</plan>", 1)
                    self._mount(StageCard("PLAN", plan))
                if body.strip():
                    a = Answer()
                    a.buf = [body]
                    self._mount(a)
                    if m.get("tool_calls") and is_update(body):
                        a.as_update()
                        said = True
                    else:
                        a.done()
                        self._file_chips(a)
                if m.get("tool_calls") and not body.strip() and not said:
                    said = self._why_update(m["tool_calls"])
                for tc in m.get("tool_calls") or []:
                    name, args = qwenstyle.call(tc.get("function") or {})
                    if name == "todo":
                        last_todo = args     # the newest one is the checklist as it stood
                        continue        # plan progress is the PLAN card's job, never a chat card
                    cards[tc.get("id", "")] = self._fold_in(ToolCard(name, args, step_note(body)), i)
            elif role == "tool":
                card = cards.get(m.get("tool_call_id", ""))
                if card:
                    c = str(m.get("content") or "")
                    status, extra = saved_status(card.name_, c)
                    card.finish(Result(c, status.startswith("OK"), status, card.title, extra))
                    card.fold.redraw()
        for card in cards.values():       # a call with no saved result (the app was closed or killed while it ran):
            if card.status == "running":  # it is not running now, and it showed as running for good
                card.finish(Result("(no result was saved: the chat stopped while this ran)", False, "STOPPED", card.title))
                card.fold.redraw()
        try:
            steps = json.loads(last_todo or "{}").get("steps") or []
            self.steps = [{"text": str(x["text"]), "status": str(x.get("status", "pending"))}
                          for x in steps if isinstance(x, dict) and str(x.get("text", "")).strip()]
        except (ValueError, AttributeError, TypeError, KeyError) as e:
            self.notify_once("todo-steps", f"this chat's plan steps could not be read: {type(e).__name__}: {e}")
        self.agent.tools.todos = [dict(x) for x in self.steps]      # the plan shown is the plan the brain is held to
        self.call_after_refresh(self.chat.scroll_end, animate=False)
