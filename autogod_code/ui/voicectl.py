"""Voice in the chat bar: hold space to talk, the caret mic meter, (voice.py, meter.py)."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

from .. import voice
from .prompt import PromptInput

if TYPE_CHECKING:
    from textual.timer import Timer

    from .app import CodeApp


class VoiceCtl:
    """Owns the mic state so the app only holds one `voice`. Built in CodeApp.__init__; start() on mount, close() on unmount."""
    def __init__(self, app: CodeApp):
        self.app = app
        self.hold = voice.Hold()   # hold space in the chat bar = talk (voice.py)
        self.talk: voice.Talk | None = None           # the mic that is open now (speculative on a first press, or talking)
        self.talk_before = ("", 0)  # the input box before the hold typed its spaces
        self.talk_timer: Timer | None = None
        self._talk_gen = 0
        self.mic_raw, self.mic_t = 0.0, time.monotonic()   # caret meter state (meter.py)
        self.mic_lvl: float | None = None
        self.listening = ""        # shown in the empty input while talking

    def start(self) -> None:
        self.app.set_interval(1 / 30, self._meter_tick)

    def close(self) -> None:
        if self.talk is not None:
            self.talk.cancel()
            self.talk = None

    def space_down(self) -> bool:
        """A space key-down in the chat bar, read by voice.Hold. True = eaten (a hold is talking)."""
        kind = self.hold.press(time.monotonic())
        box = self.app.query_one("#prompt", PromptInput)
        if kind == "held":
            return True
        if kind == "typing":
            return False
        if kind == "first":
            self.talk_before = (box.value, box.cursor_position)
            self._talk_drop()
            if not box.value and not voice.ready(self.app.cfg.voice_server):
                self._talk_open()                # empty box: listen from the press, so the start isn't lost
            if self.talk_timer is None:
                self.talk_timer = self.app.set_interval(0.05, self._talk_tick)
            return False
        box.value, box.cursor_position = self.talk_before   # a hold: take back the spaces it typed
        if why := voice.ready(self.app.cfg.voice_server):
            self.app.notify(f"Hold-space voice cannot start: {why}. Ask me to set up voice and I'll install it.")
            return True
        if self.talk is None and not self._talk_open():
            return True
        talk = cast(voice.Talk, self.talk)
        talk.before = self.talk_before[0]
        talk.go()
        self.listening = "● listening · let go of space to stop"
        self.app.draw_placeholder()
        return True

    def other_key(self) -> None:
        """Any other key in the chat bar: the spaces before it were typing, not a hold. A mic opened on the first
        press is closed again, as a tap would close it."""
        if self.hold.other():
            self._talk_drop()

    def _talk_open(self) -> bool:
        self.app.hush()                  # it stops talking when you start
        self._talk_gen += 1
        gen = self._talk_gen
        t: voice.Talk = voice.Talk(self.app.cfg.voice_server,
                       lambda text, final: self.app.call_from_thread(self._talk_text, t, gen, text, final),
                       lambda s: self.app.call_from_thread(self.app.notify, f"Voice: {s}"),
                       device=getattr(self.app.cfg, "mic_device", ""))
        t.before = ""
        t.on_level = self._mic_level
        try:
            t.open()
        except Exception as e:
            t.cancel()                           # a half-open mic is closed, never left for the garbage pass
            self.app.notify(f"The mic didn't open: {e}", severity="warning")
            return False
        self.talk = t
        return True

    def _mic_level(self, v: float) -> None:
        """Mic thread: keep the loudest block since the last meter tick."""
        self.mic_raw = max(self.mic_raw, v)

    def _meter_tick(self) -> None:
        """~30 fps: the caret is a level bar while this app's mic is open."""
        now = time.monotonic()
        dt, self.mic_t = now - self.mic_t, now
        raw, self.mic_raw = self.mic_raw, 0.0
        src = raw if self.talk is not None else None
        if src is None:
            if self.mic_lvl is not None:
                self.mic_lvl = None
                self.app.query_one("#prompt", PromptInput).set_meter(None)
            return
        self.mic_lvl = src if self.mic_lvl is None or src >= self.mic_lvl else max(src, self.mic_lvl - dt / 0.15)
        self.app.query_one("#prompt", PromptInput).set_meter(self.mic_lvl)

    def _talk_drop(self) -> None:
        """A tap, not a hold: close the mic opened on the press and throw its audio away."""
        self._talk_gen += 1
        if self.talk is not None:
            self.talk.cancel()
            self.talk = None

    def _talk_tick(self) -> None:
        now = time.monotonic()
        if self.hold.let_go(now):
            self.hold.reset()
            if self.talk is not None:
                self.talk.release()              # the server finishes the last words, then says final
                self.talk = None
                self.listening = "writing it down..."
                self.app.draw_placeholder()
        elif self.hold.tapped(now):
            self.hold.reset()
            self._talk_drop()

    def _talk_text(self, t, gen: int, text: str, final: bool) -> None:
        """Words from the speech server (live while you talk, then once more at the end)."""
        if gen != self._talk_gen or t.dead:
            return
        found = self.app.query("#prompt")
        if self.app._ask is not None and self.app._ask.other and text:
            self.app._ask.type_text(text)                     # the ask card's type box takes the words
        elif found and text:
            box = found.first(PromptInput)
            box.value = t.before + (" " if t.before and not t.before.endswith(" ") else "") + text
            box.cursor_position = len(box.value)
        if final:
            if self.listening:
                self.listening = ""
                self.app.draw_placeholder()
            if not text and not t.dead:
                self.app.notify("Didn't catch anything.")
