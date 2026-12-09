"""Sessions on every machine messaging each other through the core (Jack, 2026-12-07; server side:
autogod_server/core/relay.py).

A window's Mailman checks in every SYNC_S seconds with the chat it has open (id, title, machine, seat, busy) and gets
the mail waiting for it. Each piece becomes a note for the model, like a finished job's: handed over between tool
rounds while a turn runs, or it wakes an idle window. It is acked on the next check-in, never before it was handed on.

hops: a chat Jack typed in sends with 0; a chat a message woke sends with that message's hops + 1. Mail at HOP_CAP or
past it is still handed over but wakes nothing, so two agents can't run each other in circles: the window says so.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable

from . import config, shared

SYNC_S = 3.0
HOP_CAP = 8
TAG = "[message from another AUTOGOD session]"


def note(m: dict) -> str:
    """The mail as the model sees it."""
    who = f"\"{m.get('from_title') or 'untitled'}\" on {m.get('from_machine') or '?'}"
    return (f"{TAG} from {who} (session {m.get('from')}). This is another AI session, not the user. Answer it with "
            f"the message tool (to: {m.get('from')}) if it needs an answer.\n\n{m.get('text', '')}")


def _ago(ts: float) -> str:
    s = max(0, int(time.time() - ts))
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h" if s < 172800 else f"{s // 86400} d"


class Mailman:
    def __init__(self, agent, deliver: Callable[[dict], None]):
        self.agent = agent
        self.deliver = deliver            # (mail) -> None: queue it for the model, tell the screen
        self.busy: Callable[[], bool] = lambda: False   # a turn is running (the UI sets it)
        self.running = False
        self.acks: list[str] = []
        self.seen: deque[str] = deque(maxlen=500)

    def on(self) -> bool:
        """Checking in now: the window runs it and the chat isn't incognito (a private chat tells the core nothing)."""
        return self.running and not self.agent.session.incognito

    def me(self) -> str:
        return self.agent.session.path.stem

    async def run(self) -> None:
        """Check in forever. A core that is down or not set up is retried every tick (shared.call backs off)."""
        self.running = True
        try:
            while True:
                await self.tick()
                await asyncio.sleep(SYNC_S)
        finally:
            self.running = False

    async def tick(self) -> None:
        a = self.agent
        if a.session.incognito:
            return
        sent = list(self.acks)
        r = await asyncio.to_thread(shared.call, "POST", "/relay/sync", {
            "id": self.me(), "title": a.session.title, "machine": config.machine_name(), "seat": a.seat_id,
            "busy": bool(self.busy()), "ack": sent})
        if not r or not r.get("ok"):
            return
        self.acks = [x for x in self.acks if x not in sent]
        for m in r.get("mail") or []:
            mid = str(m.get("id") or "")
            if mid not in self.seen:
                self.seen.append(mid)
                self.deliver(m)
            self.acks.append(mid)

    # -- the message tool -------------------------------------------------------------------------

    def _sessions(self) -> list[dict] | str:
        r = shared.call("GET", "/relay/sessions")
        if r is None:
            return "The AUTOGOD core didn't answer, so the session list is unknown."
        return [s for s in r.get("sessions") or [] if isinstance(s, dict)]

    def list_text(self) -> str:
        rows = self._sessions()
        if isinstance(rows, str):
            return rows
        mine = self.me()
        lines = []
        for s in rows:
            state = ("busy" if s.get("busy") else "idle") if s.get("live") else f"offline {_ago(s.get('seen', 0))}"
            you = " (this chat)" if s.get("id") == mine else ""
            wait = f", {s['waiting']} unread" if s.get("waiting") else ""
            lines.append(f"{s.get('id')}  \"{s.get('title') or 'untitled'}\" on {s.get('machine') or '?'}, "
                         f"{s.get('seat') or '?'}, {state}{wait}{you}")
        return "\n".join(lines) or "No sessions have checked in."

    def resolve(self, to: str) -> tuple[str, str]:
        """(session id, "") for a target given as an id or words of its title, or ("", why not)."""
        to = " ".join(str(to or "").split())
        if not to:
            return "", "Say who to send to: a session id or words from its title (action list shows them)."
        rows = self._sessions()
        if isinstance(rows, str):
            return "", rows
        rows = [s for s in rows if s.get("id") != self.me()]
        if any(s.get("id") == to for s in rows):
            return to, ""
        words = to.lower().split()
        hits = [s for s in rows if all(w in str(s.get("title") or "").lower() for w in words)]
        live = [s for s in hits if s.get("live")]
        hits = live if len(live) == 1 else hits
        if len(hits) == 1:
            return str(hits[0]["id"]), ""
        if not hits:
            return "", f"No other session matches \"{to}\". Sessions now:\n{self.list_text()}"
        return "", f"\"{to}\" matches {len(hits)} sessions; use an id:\n" + "\n".join(
            f"{s.get('id')}  \"{s.get('title')}\" on {s.get('machine')}" for s in hits)

    def send(self, to: str, text: str) -> tuple[bool, str]:
        text = str(text or "").strip()
        if not text:
            return False, "Nothing to send: text is empty."
        sid, why = self.resolve(to)
        if not sid:
            return False, why
        hops = int(getattr(self.agent, "relay_hops", 0))
        r = shared.call("POST", "/relay/send", {"from": self.me(), "to": sid, "text": text, "hops": hops})
        if r is None:
            return False, "The AUTOGOD core didn't answer; the message was NOT sent."
        if not r.get("ok"):
            return False, f"Not sent: {r.get('error') or 'the core refused it'}"
        if not r.get("live"):
            how = "it is offline: it gets the message when that chat is open again"
        elif r.get("busy"):
            how = "it is mid-turn: it reads it between tool rounds"
        else:
            how = "it was idle: it wakes up and reads it now"
        if hops + 1 >= HOP_CAP:
            how += f". This is hop {hops + 1} of {HOP_CAP}: its answer won't wake this chat again"
        return True, f"Sent to {sid}; {how}. Any answer arrives here as a message."
