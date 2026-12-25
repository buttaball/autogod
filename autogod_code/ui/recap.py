"""The idle recap: after a quiet spell, a few plain words on where you left off, as a box in the chat like any other
message, labelled RECAP (a chat box, not an overlay).

RecapCtl is the clock and the request. recap_after seconds (config; 0 = never) with no key or click, no turn running,
nothing queued, no page or dialog open, a conversation with at least one exchange, new messages since the last recap
and the seat already UP: ONE short request (Agent.recap, built like predict) in a worker group "recap". It fires
once per idle stretch. Any key, click, send, command or switch cancels a request in flight (a box already in the chat
stays). The text is stored in the session file as a "recap" record and shown again when the conversation is resumed
with nothing new since. It never goes back into the chat history.
"""
from __future__ import annotations

import time

from rich.text import Text

from .. import sessions
from .widgets import INK, THINK, BubbleRow

CHECK_EVERY = 10    # motion ticks between idle checks (0.5 s)


def lines_of(text: str) -> list[str]:
    """A stored recap record's text as its lines (at most sessions.RECAP_LINES)."""
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()][:sessions.RECAP_LINES]



class RecapNote(BubbleRow):
    """The recap in the chat: AUTOGOD's side, labelled RECAP, a dim title line over the recap's lines."""

    def __init__(self, lines: list[str]):
        t = Text()
        t.append("where you left off", style=f"italic {THINK}")    # only the title is italic
        for ln in lines:
            t.append("\n" + ln, style=INK)
        super().__init__(t, False, "RECAP")
        self.lines = list(lines)


class RecapCtl:
    """The idle clock and the request. `clock` is injectable (tests move it by hand instead of waiting)."""

    def __init__(self, app, clock=time.monotonic) -> None:
        self.app = app
        self.clock = clock
        self.last_input = clock()      # when the user last pressed a key or clicked (or the app was last busy)
        self.fired = False             # a request was made in this idle stretch
        self.gen = 0                   # bumped on every stop, so a late answer can tell it is stale
        self.asked = 0                 # requests made so far (tests)
        self.freshed = 0               # chats it cleared after fresh_after (tests)

    def show(self, lines: list[str]) -> None:
        """A RECAP box at the end of the chat (not twice in a row with the same words)."""
        last = self.app._last_shown()
        if isinstance(last, RecapNote) and last.lines == list(lines):
            return
        self.app._mount(RecapNote(lines))

    # -- the user is here --------------------------------------------------------------------------------------
    def poke(self, dismiss: bool = True) -> None:
        """A key, click or scroll: a new idle stretch starts now."""
        self.stop(dismiss)

    def stop(self, dismiss: bool = True) -> None:
        """Cancel a request in flight. Called on every key, click, send, command and switch; the idle clock restarts and
        the next stretch may fire once more. A recap already in the chat stays (dismiss is kept for old callers)."""
        self.gen += 1
        self.last_input = self.clock()
        self.fired = False
        self.app.workers.cancel_group(self.app, "recap")

    # -- the idle check ------------------------------------------------------------------------------------------
    def tick(self, frame: int) -> bool:
        try:
            if frame % CHECK_EVERY == 0:
                self.check()
        except Exception as e:                 # a recap problem must never take the shared tick down, but it is said
            self.app.notify_once("recap", f"recap failed: {type(e).__name__}: {e}")
        return True

    def busy(self) -> bool:
        """Something has the user's attention (or the app's): that counts as activity, so the idle clock restarts."""
        app = self.app
        return bool(app.busy or app.queue or len(app.screen_stack) > 1 or getattr(app, "_okay", None) is not None)

    def ready(self) -> bool:
        """Everything but the clock: is a recap worth asking for right now?"""
        app = self.app
        if app.cfg.recap_after <= 0 or self.fired or app.query_one("#welcome").display:
            return False
        s = app.agent.session
        roles = {m.get("role") for m in s.messages}
        if "user" not in roles or "assistant" not in roles:               # at least one exchange
            return False
        last = s.last_recap()
        if len(s.messages) == (last["after"] if last else 0):             # nothing new since the last recap
            return False
        st = app.client.state.get(app.agent.seat_id)
        return bool(st and st.up)                                         # never wake a sleeping server

    def check(self) -> bool:
        """True when this call started the request."""
        if self.busy():
            self.last_input = self.clock()
            return False
        if self.fresh_due():
            self.last_input = self.clock()
            self.freshed += 1
            self.app.run_worker(self._fresh(), group="fresh", exit_on_error=False)
            return False
        if self.clock() - self.last_input < self.app.cfg.recap_after or not self.ready():
            return False
        self.fired = True
        self.asked += 1
        session, after, gen = self.app.agent.session, len(self.app.agent.session.messages), self.gen
        self.app.run_worker(self._run(session, after, gen), group="recap", exit_on_error=False)
        return True

    def fresh_due(self) -> bool:
        """fresh_after (config) quiet seconds on a chat someone used, or with words left in the box: time for a clean
        screen. For a screen that is shared (the rack), so the next person does not walk into the last one's chat."""
        app = self.app
        after = getattr(app.cfg, "fresh_after", 0)
        if after <= 0 or self.clock() - self.last_input < after:
            return False
        used = any(m.get("role") == "user" for m in app.agent.session.messages)
        try:
            typed = bool(app.query_one("#prompt").value)
        except Exception:
            typed = False
        return used or typed

    async def _fresh(self) -> None:
        app = self.app
        if app.busy:
            return
        app.hush()
        try:
            app.query_one("#prompt").value = ""
        except Exception:
            pass
        await app.new_conversation()

    async def _run(self, session, after: int, gen: int) -> None:
        app = self.app
        try:
            lines = await app.agent.recap()
        except Exception as e:
            app.notify_once("recap", f"recap failed: {type(e).__name__}: {e}")
            return
        if (not lines or gen != self.gen or session is not app.agent.session or len(session.messages) != after
                or app.busy):
            return
        session.add_recap("\n".join(lines))
        self.show(lines)

    # -- a conversation was opened -----------------------------------------------------------------------------------
    def show_stored(self) -> None:
        """/resume: its latest stored recap shows at the end of the chat, when nothing
        new was said after it."""
        s = self.app.agent.session
        rec = s.last_recap()
        if rec and s.messages and rec.get("after") == len(s.messages):
            self.show(lines_of(rec["text"]))
