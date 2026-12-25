"""Approvals and asks: the ask card, Telegram relays and the done ping (mixed into CodeApp)."""
from __future__ import annotations

import asyncio
import socket
import time

from rich.text import Text

from .. import ping, quips, telegram, voiceok
from ..tools import ASK_TIMEOUT, TG_ASK_TIMEOUT, Ask
from . import okay
from .askcard import AskCard, AskLine
from .prompt import PromptInput


QUESTION_WAIT = 180   # seconds a question card waits untouched. It used to wait for ever, and a night stopped there


class AskMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    async def ask(self, req: Ask) -> str:
        waited = okay.lock(self).locked()
        async with okay.lock(self):
            if waited and (agent := getattr(self, "agent", None)) and agent.tools.auto() and agent.tools.away:
                return "timeout"                  # the one before it went unanswered: they are away
            return await self._ask_okay(req)

    async def _ask_okay(self, req: Ask) -> str:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()

        def done(v):
            if not fut.done():
                fut.set_result(v or "no")

        before = self.phase
        self.set_phase("waiting for your approval")
        phone = self.tg_approvals_on()
        if self.busy:
            self.done_ping()                      # AUTOGOD is waiting on them
            if not phone:                         # (with the phone on, the approval message itself is the ping)
                self.tg_away(f"AUTOGOD is waiting on your OK: {telegram.first_line(req.title, 160)}")
        card = okay.show(self, okay.Approval(req), done)
        if len(self.screen_stack) > 1:
            self.notify("AUTOGOD needs your okay. Esc goes back to the chat.")
        if (dup := self._duplex()) is not None:
            dup.wants_okay(quips.asks(req.warning, req.title, (req.detail.partition("\n\n")[2] or req.detail) if req.tool == "bash" else voiceok.typed(req.detail) if "terminal" in voiceok.kinds(req.warning) else "", req.total))          # said, and their spoken yes answers it (duplex._at_okay)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        # the phone side of this ask (tg_ask_watch fills it in): its id, who answered, when the wait ends, and "over"
        # once this ask is finished so a late-arriving phone message is closed instead of left with live buttons
        st = {"id": None, "by": "", "over": False, "t0": t0, "until": t0 + ASK_TIMEOUT, "out": "timeout"}
        if phone:
            self.run_worker(self.tg_ask_watch(req, fut, st, card), group="tgask", exit_on_error=False)
        try:
            while not fut.done():
                if card.typing:                          # they are typing why not: they are here, the clock waits for them
                    st["until"] = max(st["until"], loop.time() + 30)
                left = st["until"] - loop.time()
                if left <= 0:                            # no answer: not run, the model says so
                    card.close()
                    more = (". Auto mode skips anything else it blocks until you're back"
                            if (agent := getattr(self, "agent", None)) and agent.tools.auto() else "")
                    self.chat_note(f"No answer in {round(st['until'] - t0)} s: skipped {req.title}{more}", "warn")
                    return "timeout"
                await asyncio.wait({fut}, timeout=min(left, 1.0))
            ans = fut.result()
            if st["by"] == "phone":
                self.chat_note(f"{'Approved' if ans == 'yes' else 'Denied'} on phone: {req.title}", "info")
            return ans
        finally:
            card.close()
            out = fut.result() if fut.done() else "timeout"
            out = "no" if out.startswith("no:") else out     # a no with their reason is a no to the phone
            st["over"], st["out"] = True, (out if out in ("yes", "no", "always") else "timeout")
            if st["id"] and st["by"] != "phone":         # tell the phone how it ended (a phone answer already shows)
                self.run_worker(telegram.ask_close(self.cfg.core_url, self.cfg.core_token_file, st["id"], st["out"]),
                                group="telegram", exit_on_error=False)
            if self.busy:
                self.set_phase(before)   # back to running <tool> while it runs

    def tg_approvals_on(self) -> bool:
        """This ask may also go to their phone: the interactive app only (headless runs and shots never reach it)."""
        cfg = getattr(self, "cfg", None)
        return bool(cfg and cfg.telegram and cfg.telegram_approvals and cfg.core_url and not self.shot
                    and (not self.is_headless or getattr(self, "tg_in_tests", False)))

    async def tg_ask_watch(self, req: Ask, fut: asyncio.Future, st: dict, card) -> None:
        """Post the ask to the core (it sends the 👍/👎 message) and poll for a tap every ~2 s. A phone answer settles
        `fut` like a key press would; the keyboard answer (or the end of the wait) is closed out by ask() itself."""
        cfg = self.cfg
        aid = await telegram.ask_open(cfg.core_url, cfg.core_token_file, {
            "machine": socket.gethostname()[:60] or "this PC", "project": self.cwd.name[:80], "tool": req.tool[:40],
            "title": req.title[:600], "why": req.why[:2000], "warning": req.warning[:400], "detail": req.detail[:40000]})
        if not aid:                                      # core down or no token: exactly the old card and ping
            if self.busy:
                self.tg_away(f"AUTOGOD is waiting on your OK: {telegram.first_line(req.title, 160)}")
            return
        st["id"] = aid
        if st["over"]:                                   # the keyboard (or the clock) finished it while this was in flight
            await telegram.ask_close(cfg.core_url, cfg.core_token_file, aid, st["out"])
            return
        loop = asyncio.get_running_loop()
        st["until"] = st["t0"] + TG_ASK_TIMEOUT          # it reached their phone: ten minutes, not one
        down = 0
        while not fut.done() and not st["over"]:
            await asyncio.sleep(2)
            s = await telegram.ask_state(cfg.core_url, cfg.core_token_file, aid)
            down = down + 1 if s in (None, "gone", "expired") else 0
            if s in ("up", "down") and not fut.done():
                st["by"] = "phone"
                fut.set_result("yes" if s == "up" else "no")
                card.close()
                return
            if down >= 5 or s == "gone":                  # the phone side is lost: back to the normal wait
                st["until"] = max(st["t0"] + ASK_TIMEOUT, loop.time() + 30)
                return

    async def ask_card(self, qs: list[dict]) -> list[dict]:
        async with okay.lock(self):
            return await self._ask_card(qs)

    async def _ask_card(self, qs: list[dict]) -> list[dict]:
        """The ask tool: the question card takes the chat bar's place until the user answers (the bar and its text come
        back untouched). Esc on the card skips; ctrl+c cancels it (action_interrupt)."""
        inrow = self.query_one("#inrow")
        card = AskCard(qs)
        before = self.phase
        self.set_phase("waiting for your answer")
        try:
            self._ping(1e9)                               # a card is waiting on them: the same flash + sound rules
        except Exception as e:
            self.notify_once("ping", f"flash/sound ping failed: {type(e).__name__}: {e}")
        self.tg_away(f"AUTOGOD has a question for you: {telegram.first_line(qs[0].get('question', '') if qs else '', 200)}")
        inrow.display = False
        await self.query_one("#left").mount(card, before=inrow)
        self._ask = card
        self._place_version()                             # the card runs to the window's last cell: no room under it
        card.focus()
        if (dup := self._duplex()) is not None:
            dup.asks(card)                                # read out; their next words answer it
        try:
            while not card.done.done():
                if time.monotonic() - card.touched >= QUESTION_WAIT:
                    card.give_up()
                    self.chat_note(f"No answer in {round(QUESTION_WAIT / 60)} minutes: carrying on with its best guess.", "warn")
                await asyncio.wait({card.done}, timeout=1.0)
            answers = card.done.result()
        finally:
            self._ask = None
            card.remove()
            inrow.display = True
            self.query_one("#prompt", PromptInput).focus()
            if self.busy:
                self.set_phase(before)
            self._place_version()
        for q, a in zip(qs, answers):
            if a.get("interrupted"):
                continue
            got = "skipped" if a.get("skipped") else ("other: " + a["other"] if a.get("other") is not None else ", ".join(a["picked"]))
            self._mount(AskLine(Text(f"▸ {q['tag']}: {got}")))
        return answers

    # -- done ping -------------------------------------------------------------------------------
    def tg(self, text: str, loud: bool = False) -> None:
        """A Telegram ping in the background: loud buzzes their phone, otherwise silent (off without the config or the
        bot's keys; never blocks)."""
        if self.cfg.telegram and not self.shot and (not self.is_headless or getattr(self, "tg_in_tests", False)):
            where = f"AUTOGOD [{self.cwd.name}]"      # headless test runs never reach their phone unless a check opts in
            self.run_worker(telegram.send(self.cfg.core_url, self.cfg.core_token_file, text.replace("AUTOGOD", where, 1), loud),
                            group="telegram", exit_on_error=False)

    def tg_away(self, text: str) -> None:
        """A ping for something waiting on them: only when the AUTOGOD window is not the one in front."""
        try:
            here = ping.is_focused()
        except Exception:
            here = None
        if here is not True:
            self.tg(text, loud=True)

    def tg_plan_started(self, steps: list[str]) -> None:
        if self.busy and not self.tg_plan and len(steps) >= 2:
            self.tg_plan = True
            self.tg("AUTOGOD started a plan:\n" + "\n".join(f"{i}. {telegram.first_line(t, 120)}" for i, t in
                                                          enumerate(steps[:12], 1)))

    def done_ping(self) -> None:
        """Flash + sound if a long turn just ended (or is waiting on you) while this window is not in front."""
        if self._turn_t0:
            try:
                self._ping(time.monotonic() - self._turn_t0)
            except Exception as e:
                self.notify_once("ping", f"flash/sound ping failed: {type(e).__name__}: {e}")

    def _ping(self, elapsed: float) -> None:
        """The one door to the flash and the sound. A headless run (the checks, a shot) still makes the whole
        decision, but can never flash their taskbar or play the sound: a check started from their only terminal window
        while they were in another app did both for real, once per question card."""
        quiet: dict = {"do_flash": lambda: None, "do_sound": lambda _spec: None} if self.is_headless else {}
        ping.done_ping(self.cfg, elapsed, **quiet)
