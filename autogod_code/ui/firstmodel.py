"""The chat's side of firstmodel.py: what a new install sees while it has no model, and the two one-click fixes."""
from __future__ import annotations

import asyncio

import httpx
from rich.text import Text

from .. import config, firstmodel
from .widgets import Notice

EVERY = 3.0             # seconds between looks for a model server


class FirstModelMixin:
    """Uses only cfg, client, agent, shot, busy, _mount, chat_note, input_label, check_window and start_turn from the app."""
    _fm_on = False              # the looking loop runs
    _fm_busy = False            # a download or a copy runs
    _fm_card: Notice | None = None
    _fm_held: tuple | None = None       # (text, files) typed before there was a model; sent once there is one

    def first_model(self, text: str | None = None, files: list | None = None) -> bool:
        """The brain is down. On an install nobody has set up yet: show how to get a model, keep looking, and return
        True. False: it is the user's own server, and the usual words apply."""
        if self.shot or firstmodel.stock_seat(self.cfg) is None:
            return False
        if text:
            self._fm_held = (text, files or [])
        if not self._fm_on:
            self._fm_on = True
            self.run_worker(self._fm_wait(), group="firstmodel", exit_on_error=False)
        elif text:
            self.chat_note("Still no model. Your message goes out as soon as one connects.")
        return True

    def _fm_show(self, text: str, go=None, mark: str = "", hint: str = "") -> None:
        """One card for the whole wait: the new words take the old card's place."""
        old, self._fm_card = self._fm_card, self._mount(Notice(Text(text), go=go, mark=mark, hint=hint))
        if old is not None and old.is_attached:
            old.remove()

    async def _fm_wait(self) -> None:
        shown = None
        try:
            while (seat := firstmodel.stock_seat(self.cfg)) is not None:
                found = await firstmodel.look(self.client.http())
                if found and found.models and not self._fm_busy:
                    await self._fm_connect(seat, found)
                    return
                now = found.label if found else ""
                if now != shown and not self._fm_busy:
                    shown = now
                    if not found:
                        self._fm_show(firstmodel.no_server_note())
                    else:
                        tag, size = firstmodel.pick(await asyncio.to_thread(firstmodel.memory_gb))
                        ollama = found.label == "Ollama"
                        self._fm_show(firstmodel.no_model_note(found.label, tag, size),
                                      go=(lambda t=tag: self._fm_start(self._fm_get(t))) if ollama else None,
                                      mark=" GET IT ", hint=f"click: download {tag} and connect")
                await asyncio.sleep(EVERY)
        finally:
            self._fm_on = False

    async def _fm_connect(self, seat, found: firstmodel.Found, model: str = "") -> None:
        """Point the stock seat at the server that was found, keep that in config.yaml, and carry on."""
        seat.label, seat.url = found.label, found.url
        try:
            await asyncio.to_thread(config.save_seats, self.cfg.seats, self.cfg.default_seat)
            if model:
                await asyncio.to_thread(config.save_seat_model, seat.id, model)
        except config.SaveFailed as e:
            self.chat_note(f"Connected for now, but it could not be saved: {e}", "warn")
        seat.model = model or seat.model
        st = await self.client.probe(seat)
        self.agent.set_seat(seat.id)
        self.input_label()
        if not st.up:
            self.chat_note(f"{seat.label} is {st.status} ({st.note}).", "warn")
            return
        self._fm_show(f"Connected to {seat.label}, running {st.model}. You're good to go.")
        self._fm_card = None
        await self.check_window()
        held, self._fm_held = self._fm_held, None
        if held and not self.busy:
            self.start_turn(*held)

    def _fm_start(self, job) -> None:
        if self._fm_busy:
            job.close()
            return
        self._fm_busy = True
        self.run_worker(self._fm_job(job), group="firstmodel-job", exit_on_error=False)

    async def _fm_job(self, job) -> None:
        try:
            await job
        except (httpx.HTTPError, RuntimeError, ValueError) as e:
            self.chat_note(f"Ollama could not finish that: {e or type(e).__name__}", "warn", fixable=False)
        finally:
            self._fm_busy = False

    async def _fm_get(self, tag: str) -> None:
        root = config.OLLAMA_URL.removesuffix("/v1")
        self._fm_show(f"Downloading {tag}...")
        card, last = self._fm_card, [""]

        def say(text: str) -> None:
            if text != last[0] and card is not None and card.is_attached:
                last[0] = text
                card.update(Text(text))
        await firstmodel.pull(self.client.http(), root, tag, say)
        name = await firstmodel.widen(self.client.http(), root, tag)
        seat = firstmodel.stock_seat(self.cfg)
        if seat is not None:
            await self._fm_connect(seat, firstmodel.Found("Ollama", config.OLLAMA_URL, (name,)), name)

    def small_window(self) -> dict | None:
        """The button for the "window too small" warning when the seat is this computer's own Ollama, else None."""
        seat = self.agent.seat
        st = self.client.state.get(seat.id)
        if self.shot or seat.url.rstrip("/") != config.OLLAMA_URL or st is None or not st.model:
            return None
        model = st.model
        return {"go": lambda: self._fm_start(self._fm_widen(seat, model)), "mark": " FIX ",
                "hint": f"click: run {model} with a 32K window (no new download)"}

    async def _fm_widen(self, seat, model: str) -> None:
        name = await firstmodel.widen(self.client.http(), seat.root, model)
        await asyncio.to_thread(config.save_seat_model, seat.id, name)
        seat.model = name
        await self._after_model_pick(seat.id, name)
