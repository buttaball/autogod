"""The guess at the next message, the grey ghost in the empty input, autocomplete and the memory offer (mixed into CodeApp)."""
from __future__ import annotations

import asyncio

import httpx

from .. import learn, sessions
from ..prompt import memory_path
from .prompt import PromptInput
from .widgets import MemCard, _clip

MEM_MIN_TURNS, MEM_AGAIN = 4, 8     # memory offer: user turns before the first ask, and more turns before another
PREDICT_WAIT = 15    # seconds the guess keeps asking while the card is busy (the title goes first on a new chat)


class PredictMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    # -- the guess at the next message ------------------------------------------------------------
    def start_predict(self) -> None:
        """A turn ended normally with a final reply and nothing is queued: while they read, ask for a guess at what
        they type next. Never while they already have text in the box."""
        eye = getattr(self, "eye", None)
        if eye is not None and eye.hands_free:
            return                         # /voice: nobody reads a guess, and esc only cleared it
        msgs = self.agent.session.messages
        last = msgs[-1] if msgs else {}
        if (not (self.cfg.predict or self.cfg.memory_suggest) or self.busy or last.get("role") != "assistant" or last.get("tool_calls")
                or not str(last.get("content") or "").strip() or self.query_one("#prompt", PromptInput).value):
            return
        self.cancel_predict()
        self.run_worker(self._predict(self.agent.session, len(msgs), self._pgen), group="predict",
                        exit_on_error=False)

    async def _predict(self, session, after: int, gen: int) -> None:
        nxt = await self.agent.predict(wait=PREDICT_WAIT) if self.cfg.predict else None
        if (nxt and not (gen != self._pgen or session is not self.agent.session or len(session.messages) != after
                         or self.busy) and not self.query_one("#prompt", PromptInput).value):
            self.ghost = nxt
            self.draw_placeholder()
        await self._memory_offer(session, after, gen)

    def start_learn(self) -> None:
        """A turn ended with real work in it, or they corrected it: the model looks back once, in this chat on this
        seat (learn.py). Nothing shows but the one "learned:" line. Their next message cancels it (start_turn)."""
        if not learn.trigger(self.agent):
            return
        self.run_worker(self._learn(), group="learn", exit_on_error=False)

    async def _learn(self) -> None:
        """The tl;dr guess goes first: two side requests at once would each see the seat busy and skip."""
        for _ in range(60):
            if not any(w.group == "predict" and not w.is_finished for w in self.workers):
                break
            await asyncio.sleep(0.5)
        if self.busy:
            return
        await learn.review(self.agent)

    async def _memory_offer(self, session, after: int, gen: int) -> None:
        """Once per conversation after a few turns (again only after MEM_AGAIN more): ask for lines worth keeping
        and show them as a card. Nothing is written until they say yes to a line."""
        turns = sum(1 for m in session.messages if m.get("role") == "user")
        last = getattr(session, "mem_asked", 0)
        if (not self.cfg.memory_suggest or turns < MEM_MIN_TURNS
                or (last and turns < last + MEM_AGAIN) or self.busy or self.query_one("#prompt", PromptInput).value
                or gen != self._pgen or self.query("MemCard")):
            return
        session.mem_asked = turns
        lines = await self.agent.memory_suggest()
        if (not lines or gen != self._pgen or session is not self.agent.session or len(session.messages) != after
                or self.busy or self.query_one("#prompt", PromptInput).value):
            return
        card = MemCard(lines, self.keep_memory, self.focus_prompt)
        self._mount(card)
        card.focus()

    def keep_memory(self, line: str) -> None:
        try:
            sessions.append_memory(memory_path(self.cfg.memory_dir, "MEMORY"), line)
        except OSError as e:
            self.notice(f"could not save to MEMORY.md: {e}", "warn")
            return
        self.notice("kept in MEMORY.md")

    def cancel_predict(self, autocomplete: bool = True) -> None:
        """Drop the request the instant they type, sends, runs a command, switches brain or conversation, or
        interrupts: it closes the connection, so their real message never waits behind it on the GPU. The idle recap
        request goes the same way. Typing keeps the autocomplete loop going (autocomplete=False): it is on its own
        card and fires again for the newest text the moment its answer lands."""
        if autocomplete:
            self._ac_want, self._ac_running = "", False
            self._autocomplete_gen = getattr(self, "_autocomplete_gen", 0) + 1
            self.workers.cancel_group(self, "autocomplete")
            self.workers.cancel_group(self, "learn")       # the look back never makes their message wait
        self.recap.stop()
        self._pgen += 1
        self.workers.cancel_group(self, "predict")
        if self.ghost:
            self.ghost = ""
            self.draw_placeholder()

    def typed(self, value: str) -> None:
        """The input changed. Typing the start of the guess keeps the rest as grey text; anything else drops it."""
        g = self.ghost
        if g and value and len(value) < len(g) and g.startswith(value):
            found = self.query("#prompt")
            if found:
                found.first(PromptInput).update_suggestion()
            return
        self.cancel_predict(autocomplete=False)
        server = getattr(self.cfg, "autocomplete_server", "").strip()
        if not server or server.lower() in ("off", "false", "no", "0"):
            return
        clean = value.strip()
        hands_free = getattr(getattr(self, "eye", None), "hands_free", False)
        if not clean or clean.startswith(("/", "!", "@")) or hands_free:
            self._ac_want = ""                      # /voice: the box fills with what they say, no guess at it; the
            return                                  # 1660 stays free for the voice brain
        self._ac_want = value                       # every keystroke: the loop picks up the newest text
        if not self._ac_running:
            self._ac_running = True
            self.run_worker(self._autocomplete_loop(), group="autocomplete", exit_on_error=False)

    async def _autocomplete_loop(self) -> None:
        """One guess in flight at a time, no pause needed: the moment one lands it shows (if it still fits what is
        typed) and the next is asked for whatever they typed meanwhile. Stops once the newest text has its answer."""
        gen, sent = self._autocomplete_gen, None
        try:
            while self._ac_want and self._ac_want != sent:
                sent = self._ac_want
                comp = await self._fetch_autocomplete(sent)
                if gen != self._autocomplete_gen:
                    return                          # sent, switched or interrupted meanwhile
                found = self.query("#prompt")
                if not found:
                    return
                box = found.first(PromptInput)
                full = sent + comp
                if comp and box.value and len(box.value) < len(full) and full.startswith(box.value):
                    self.ghost = full
                    box.update_suggestion()
                    self.draw_placeholder()
        finally:
            if gen == self._autocomplete_gen:       # a cancelled loop leaves the flag to the one that replaced it
                self._ac_running = False

    async def _fetch_autocomplete(self, prefix: str) -> str:
        server = getattr(self.cfg, "autocomplete_server", "").rstrip("/")
        if not server:
            return ""
        url = server + "/complete"
        if self._autocomplete_http is None or self._autocomplete_http.is_closed:
            self._autocomplete_http = httpx.AsyncClient(timeout=1.5)   # a late guess still counts: stale ones are dropped below
        msgs = getattr(self.agent.session, "messages", [])
        last = next((m for m in reversed(msgs) if m.get("role") == "assistant" and str(m.get("content") or "").strip()), {})
        ctx = str(last.get("content") or "")[-300:]           # how the last reply ended: what they're answering
        recent = [r["text"][:200] for r in sessions.user_turns(msgs) if not r["old"]][-6:]   # how they write
        try:
            res = await self._autocomplete_http.post(url, json={"prefix": prefix, "context": ctx, "recent": recent})
            return str(res.json().get("completion") or "") if res.status_code == 200 else ""
        except (httpx.HTTPError, ValueError) as e:      # a guess is cosmetic, but a dead server should be said once
            self.notify_once("autocomplete", f"autocomplete server failed: {type(e).__name__}: {e}")
            return ""

    def take_ghost(self) -> bool:
        """Tab: the guess (or what is left of it) goes into the box, cursor at the end. Enter still sends."""
        g, box = self.ghost, self.query_one("#prompt", PromptInput)
        if not g or (box.value and not g.startswith(box.value)):
            return False
        self.cancel_predict()
        box.value = g
        box.cursor_position = len(g)
        return True

    def draw_placeholder(self) -> None:
        """The empty input shows its prompt, or the guess in grey (tab takes it), cut to one line."""
        found = self.query("#prompt")
        if not found:
            return                       # the app is closing: the input is already gone
        box = found.first(PromptInput)
        if self.voice.listening:
            box.placeholder = self.voice.listening
        elif self.ghost:
            room = max(4, (box.size.width or self.size.width // 2) - 1)
            box.placeholder = _clip(" ".join(self.ghost.split()), room)
        else:
            box.placeholder = ""
        box.set_class(bool(self.ghost), "-ghost")
        box.update_suggestion()          # the grey rest of the guess after what is typed
        if self.ghost and not self._ghost_on and self.motion.tier != "off":
            self._fade_ghost(box)
        self._ghost_on = bool(self.ghost)

    def _fade_ghost(self, box) -> None:
        box.add_class("-fade")
        left = [2]

        def step(_):
            left[0] -= 1
            if left[0] > 0:
                return True
            box.remove_class("-fade")
            return False

        self.motion.add("ghost-fade", step)
