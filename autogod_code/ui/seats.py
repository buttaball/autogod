"""The brain seats: probing, switching, favourites, effort, the shift+tab cycle (mixed into CodeApp)."""
from __future__ import annotations

import asyncio

from textual.actions import SkipAction

from .. import catalog, config
from ..llm import SMALL_WINDOW, ServerModel, ctx_label, is_embedding
from ..starter import STARTER
from ..wallpaper import pulse
from . import okay
from .screens import MODEL_SEP, ModelPicker, ModelRow


class SeatMixin:
    """Seat methods CodeApp inherits. They use only cfg, client, agent, chat_note, cancel_predict and input_label from the app."""
    async def probe_all(self):
        seats = list(self.cfg.seats.values())
        await asyncio.gather(*(self.client.probe(s) for s in seats), return_exceptions=True)
        st = self.client.state.get(self.agent.seat_id)
        if st:
            self.agent.stats.model, self.agent.stats.n_ctx = st.model, st.n_ctx
        self.input_label()
        if st and st.status == "DOWN":
            self.first_model()
        await self.check_window()

    async def check_window(self) -> None:
        """Before the first request on this seat and model: warn now if its window is too small (Agent.check_window,
        which may load the model on an Ollama seat). Not while a game holds this PC's GPU: the first message waits
        for the game anyway, and its own check warns then."""
        if self.shot or (self.gaming and self.local_gpu(self.agent.seat)):
            return                  # a headless shot (and the tests) never loads a model on a real Ollama
        await self.agent.check_window()

    @staticmethod
    def local_gpu(seat) -> bool:
        """A seat served from this PC (its own GPU): it waits while a game runs (gaming first)."""
        from urllib.parse import urlparse
        return (urlparse(seat.url).hostname or "") in ("127.0.0.1", "localhost", "::1")

    async def gpu_wait(self, seat) -> None:
        """Hook, before each request: on a local GPU seat, wait while a game is in front (checked every 3 s)."""
        if not (self.gaming and self.local_gpu(seat)):
            return
        before = self.phase
        self.set_phase("paused: a game is running and this brain uses this PC's GPU · resumes when you close it")
        while self.gaming:
            await asyncio.sleep(3)
        self.set_phase(before)

    def seat_busy(self, label: str) -> None:
        """Hook: every slot of the seat is taken by another client; this request waits its turn."""
        self.set_phase(f"{label} is busy with another request · yours waits its turn")

    def seat_queue(self, text: str) -> None:
        """Hook: where this turn is at the gate in front of the seat (agent.queue_text), while it waits for its first
        word. "thinking" / "writing" replace it the moment the answer starts."""
        self.set_phase(text)

    def reading(self, done: int, total: int) -> None:
        """Hook: the model is reading the prompt (llama.cpp prompt_progress): tokens read of tokens to read."""
        self.set_phase(f"reading prompt · {done * 100 // total}% · {done:,} of {total:,} tokens")

    def switch_seat(self, sid: str) -> str:
        """Move to another brain (the picker comes here); returns what happened."""
        if not sid or sid == self.agent.seat_id:
            return "Already on that brain."
        if sid == config.FREE:
            brains = ", ".join(k for k in self.cfg.seats if k != config.FREE)
            return f"That's the free-card route for agents, not a brain to chat on. Brains: {brains}."
        st = self.client.state.get(sid)
        seat = self.cfg.seats[sid]
        if st and st.asleep and not seat.may_wake:
            self.run_worker(self._switch_to(sid), group="probe", exit_on_error=False)
            return f"{seat.label} is asleep; waking it, then switching."
        if not st or not self.client.usable(seat, st, sid in self.agent.wake_ok):
            msg = (f"{seat.label} is {st.status if st else 'unknown'}"
                   f"{' (' + st.note + ')' if st and st.note else ''}. Staying on {self.agent.seat.label}.")
            self.chat_note(msg, "warn")
            return msg
        self.cancel_predict()
        self.agent.set_seat(sid)
        self.motion.release()    # a hold from the key they just typed would eat the flash
        pulse()                  # the smoke flashes blue: the switch is felt, not only read off the bar
        self.input_label()   # no chat note: the chat bar shows the switch
        self.run_worker(self.check_window(), group="window", exit_on_error=False)
        return f"Now talking to {seat.label} ({st.model}). Same conversation."

    async def _offer_other_seat(self, text: str | None, files: list) -> None:
        """The brain is down: find one that's up and offer it. text = their message when it never reached the brain (it
        is sent again there); None = it died mid-job (the new one is told to carry on)."""
        cur = self.agent.seat
        others = [s for s in self.cfg.seats.values() if s.id not in (cur.id, config.FREE) and s.provider == "local"]   # a paid engine is never a silent stand-in
        await asyncio.gather(*(self.client.probe(s) for s in others), return_exceptions=True)
        up = next((s for s in others if (st := self.client.state.get(s.id)) and st.up), None)
        if up is None:
            down = ", ".join(s.label for s in others) or "none"
            self.chat_note(f"No other brain is up either ({down}).", "warn")
            return
        how = "send your message there" if text is not None else "it carries on where this one stopped"
        detail = f"It rereads the chat and {how}."

        def answer(yes) -> None:
            if not yes or self.busy:
                return
            self.switch_seat(up.id)
            self.start_turn(text if text is not None else "The last brain went down mid-task. Carry on where it left off.",
                            files if text is not None else [])

        okay.yes_no(self, f"{cur.label} is down. Switch to {up.label}?", detail, answer)

    def model_rows(self) -> list[ModelRow]:
        """Every brain for /model: local seats first, then Claude, Codex, Gemini, each with its state in words."""
        favs = set(self.favorites())
        rows = []
        for s in self.cfg.seats.values():
            if s.id == config.FREE:
                continue
            word, fix = catalog.state_word(s, self.client.state.get(s.id))
            if s.provider == "local" and word == "ready":
                st = self.client.state[s.id]
                fix = f"{st.model}  {_k(st.n_ctx)} ctx" if st.model else ""
            rows.append(ModelRow(s.id, s.provider, s.label, word, fix, s.id in favs, s.id == self.agent.seat_id))
            rows += self._server_model_rows(s)
        return rows

    def _server_model_rows(self, seat) -> list[ModelRow]:
        """The models under a ready seat whose server holds several (Ollama, vLLM, LM Studio; never llama.cpp, which
        serves the one it was started with): the details once /model has fetched them, the bare names until then."""
        st = self.client.state.get(seat.id)
        if seat.provider != "local" or not st or not st.up or len(st.listed) < 2:
            return []
        have = {m.id: m for m in self.server_catalog.get(seat.id, [])}
        rows = []
        for mid in st.listed:
            m = have.get(mid) or ServerModel(mid, embedding=is_embedding(mid))
            here = mid == st.model
            word = "embedding" if m.embedding else ("in use" if here else "")
            rows.append(ModelRow(seat.id, "local", mid, word, model_detail(m), False,
                                 here and seat.id == self.agent.seat_id, model=mid, pickable=not m.embedding))
        return rows

    def pick_seat(self):
        picker = ModelPicker(self.model_rows, self.toggle_favorite)

        async def live():
            catalog.forget()     # a login done since the last look shows at once
            await asyncio.gather(*(self.client.probe(s) for s in self.cfg.seats.values()), return_exceptions=True)
            if picker.is_attached:
                picker.fill()
            many = [s for s in self.cfg.seats.values() if s.provider == "local"
                    and (st := self.client.state.get(s.id)) and st.up and len(st.listed) >= 2]
            got = await asyncio.gather(*(self.client.server_models(s) for s in many), return_exceptions=True)
            for s, ms in zip(many, got):
                if isinstance(ms, list) and ms:
                    self.server_catalog[s.id] = ms
            if many and picker.is_attached:
                picker.fill()

        def chosen(sid):
            if sid and MODEL_SEP in sid:
                self.pick_server_model(*sid.split(MODEL_SEP, 1))
            elif sid and sid != self.agent.seat_id:
                self.switch_seat(sid)

        self.push_screen(picker, chosen)
        self.run_worker(live(), group="probe", exit_on_error=False)

    def pick_server_model(self, sid: str, model: str) -> str:
        """A model row in /model: make it the seat's model (seats.<id>.model in config.yaml, saved like every other
        setting), re-check the seat, move to it if it is not the current one, then check its window before anything
        is sent (Agent.check_window). Returns what happened, also said in the chat."""
        seat = self.cfg.seats.get(sid)
        st = self.client.state.get(sid)
        if seat is None:
            return ""
        if st and st.model == model and seat.model in ("", model):
            return self.switch_seat(sid) if sid != self.agent.seat_id else "Already on that model."
        try:
            config.save_seat_model(sid, model)
        except config.SaveFailed as e:
            msg = f"Model not changed. {e}"
            self.chat_note(msg, "warn")
            return msg
        seat.model = model
        self.cancel_predict()
        self.run_worker(self._after_model_pick(sid, model), group="probe", exit_on_error=False)
        return f"{seat.label} now runs {model}."

    async def _after_model_pick(self, sid: str, model: str) -> None:
        seat = self.cfg.seats[sid]
        st = await self.client.probe(seat)
        if not st.up:
            self.chat_note(f"{seat.label} is {st.status} ({st.note or 'unreachable'}). {model} is saved as its model; "
                           "it is used once the server answers.", "warn")
            return
        self.chat_note(f"{seat.label} now runs {model} (saved in config.yaml). Same conversation.")
        if sid != self.agent.seat_id:
            self.switch_seat(sid)           # its own window check comes with the switch
            return
        self.agent.set_seat(sid)            # the bar and /status show the new model
        self.input_label()
        await self.check_window()

    def favorites(self) -> list[str]:
        """The seat ids shift+tab cycles: the saved `favorites`, or (never set) the local seats plus opus."""
        seats = [s for s in self.cfg.seats.values() if s.id != config.FREE]
        if self.cfg.favorites is None:
            return catalog.default_favorites([s.id for s in seats], {s.id: s.provider for s in seats})
        return [f for f in self.cfg.favorites if f in self.cfg.seats]

    def toggle_favorite(self, sid: str) -> bool:
        """Flip a seat in or out of the favourites and save the list; returns whether it is a favourite now."""
        favs = self.favorites()
        want = sid not in favs
        new = [*favs, sid] if want else [f for f in favs if f != sid]
        try:
            config.save_values({"favorites": new})
        except config.SaveFailed as e:
            self.chat_note(f"Favourites not saved. {e}", "warn")
            return not want
        self.cfg.favorites = new
        return want

    def command_effort(self, arg: str) -> None:
        """/effort: the allowed levels for this model with the set one marked; /effort <level> sets it for every
        engine model and saves it. A local model has none (it says so, and still keeps a valid level for later)."""
        seat, cur = self.agent.seat, self.cfg.effort
        if not arg:
            self.chat_note(catalog.effort_report(seat, cur))
            return
        if arg not in catalog.EFFORTS:
            self.chat_note(f"No effort called {arg}. The levels are {', '.join(catalog.EFFORTS)}.", "warn")
            return
        try:
            config.save_values({"effort": arg})
        except config.SaveFailed as e:
            self.chat_note(f"Effort not changed. {e}", "warn")
            return
        self.cfg.effort = arg
        if seat.provider == "local":
            self.chat_note(f"Effort {arg} saved for the Claude and Codex models. {seat.label} is local and has no effort setting.")
        else:
            self.chat_note(f"Effort is {arg}. " + catalog.effort_note(seat, arg), "warn" if catalog.effort_note(seat, arg) else "info")

    def reload_seats(self):
        """Re-read the seats from config.yaml into the live Config (the agent holds the same object)."""
        self.cancel_predict()
        new = config.load()
        if not new.seats:
            return
        self.cfg.seats.clear()
        self.cfg.seats.update(new.seats)
        self.cfg.default_seat = new.default_seat if new.default_seat in new.seats else next(iter(new.seats))
        for sid in [k for k in self.client.state if k not in self.cfg.seats]:
            del self.client.state[sid]
        self.agent.wake_ok &= set(self.cfg.seats)
        if self.agent.seat_id not in self.cfg.seats:
            gone = self.agent.stats.seat
            self.agent.set_seat(self.cfg.default_seat)
            self.chat_note(f"{gone} was deleted. Now talking to {self.agent.seat.label}. Same conversation.")
        else:
            self.agent.set_seat(self.agent.seat_id)   # a rename shows up in the stats right away
        self.run_worker(self.probe_all(), group="probe", exit_on_error=False)
        self.input_label()

    # -- the seat cycle (shift+tab) --------------------------------------------------------------
    def action_cycle_seat(self):
        """shift+tab: the next favourite brain (the order of cfg.seats; /model, key f, picks the favourites). The old `pool`
        seat and any brain that is down, asleep for good, not installed or not answering are skipped. The bar's word says where it landed, so
        no chat note. Over a popup it moves the focus back as usual."""
        if len(self.screen_stack) > 1:
            raise SkipAction()
        if self.busy:
            self.notify("Busy. esc stops the turn first.")
            return
        sid = self.next_seat()
        if sid:
            self.switch_seat(sid)
        else:
            self.notify("No other favourite is ready. /model lists every brain; f marks the favourites.")

    def next_seat(self) -> str:
        """The next favourite after the current seat that is up (or may be woken), or "" when there is none."""
        ids = [s.id for s in self.cfg.seats.values() if s.id != config.FREE]

        def usable(sid: str) -> bool:
            st = self.client.state.get(sid)
            return bool(st) and self.client.usable(self.cfg.seats[sid], st, sid in self.agent.wake_ok)

        return catalog.next_in_cycle(ids, set(self.favorites()), self.agent.seat_id, usable)

    async def _switch_to(self, sid: str):
        self.cancel_predict()
        seat = self.cfg.seats[sid]
        st = await self.client.probe(seat)
        if st.asleep and not seat.may_wake and sid not in self.agent.wake_ok:
            fut = asyncio.get_running_loop().create_future()
            gpu = seat.label.split(" ")[0]
            okay.yes_no(self, f"Load Strata on the {gpu}? It uses the game GPU.",
                        f"{seat.label} has no model loaded. Yes lets your next message load it "
                        f"(this run only). No stays on {self.agent.seat.label}.",
                        lambda v: None if fut.done() else fut.set_result(v))
            if not await fut:
                self.chat_note(f"Staying on {self.agent.seat.label}.")
                return
            self.agent.wake_ok.add(sid)
        if not self.client.usable(seat, st, sid in self.agent.wake_ok):
            self.chat_note(f"{seat.label} is {st.status} ({st.note or 'unreachable'}). Staying on "
                           f"{self.agent.seat.label}.", "warn")
            return
        old = self.agent.seat_id
        self.agent.set_seat(sid)
        if old != sid and STARTER.leave(old):       # a server AUTOGOD started for the seat you left: free its GPU
            self.chat_note(f"Stopping {self.cfg.seats[old].label if old in self.cfg.seats else old}: you switched seats.")
        if st.asleep:
            self.chat_note(f"{seat.label}: your next message " + ("starts it." if seat.start_command else "loads the model."))
        self.input_label()
        self.run_worker(self.check_window(), group="window", exit_on_error=False)


def _win(n: int) -> str:
    """A window as model cards write it: 40960 is "40k", 4096 is "4k" (ctx_label's 41.0k reads as a different model)."""
    return f"{n // 1024}k" if n % 1024 == 0 else ctx_label(n)


def model_detail(m: ServerModel) -> str:
    """One model's facts for its /model row, in words: "2.5 GB  4.0B  40k max  runs 4k, too small"."""
    if m.embedding:
        return "can't chat: makes embeddings only"
    bits = []
    if m.size:
        bits.append(f"{m.size / 1e9:.1f} GB" if m.size >= 1e9 else f"{m.size / 1e6:.0f} MB")
    if m.params:
        bits.append(m.params)
    if m.ctx_max:
        bits.append(f"{_win(m.ctx_max)} max")
    if m.window:
        bits.append(f"runs {_win(m.window)}" + (", too small" if m.window < SMALL_WINDOW else ""))
    return "  ".join(bits)


def _k(n: int) -> str:
    if not n:
        return "0"
    return f"{n / 1000:.1f}k" if n < 100_000 else f"{n // 1000}k"
