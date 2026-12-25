"""The rack camera in the chat (config `eye_events`; the rack only, off everywhere else).

rackeye (rack/eye/rackeye.py, its own user on saturn) sees someone walk in, has the brain write a greeting, says it
out loud, then appends {"kind": "greeted", "text": ...} to its events file. This tails that file and:

  1. shows the greeting in the chat as AUTOGOD's own words (already spoken, so it is not read aloud again), after
     starting a clean chat if the last one was used and has gone quiet, so the next person never sees it;
  2. opens the room mic hands-free for LISTEN seconds. Words go into the box live, and END_QUIET seconds
     of quiet after them sends it like Enter would. No words in the window = the mic closes;
  3. after the answer has been read aloud, opens the mic again for another LISTEN seconds, so it is a conversation.

The mic only opens when nothing is speaking (it must not hear itself) and no turn is running. Holding space, or
typing, takes over from it. Nothing here knows or says who walked in.

/voice (hands_free) runs the same loop on any box, with no camera and no window: the mic opens whenever nothing is
speaking and no turn runs, one word is enough, and it keeps going until /voice again. Talk back goes to config
speak_url, else to the Kokoro beside the speech server (speak.beside), the user's prototype.
"""
from __future__ import annotations

import collections
import json
import os
import time
from typing import TYPE_CHECKING

from .. import instant, nearness, voice
from ..meter import CEIL_DB, FLOOR_DB
from .capbar import CapBar
from .prompt import PromptInput
from .widgets import Answer

if TYPE_CHECKING:
    from .app import CodeApp

LISTEN = 30.0        # seconds the mic stays open waiting for someone to start talking
END_QUIET = 1.3      # quiet after words = they're done
MIN_WORDS = 2        # fewer is a cough or the TV, not someone talking
VOICE_ON_NOTE = ("Voice mode is on: the user is talking to you out loud and hears your answers through a speaker. "
                 "Talk like a Jarvis-style assistant: calm, quick and sharp, always a step ahead; precise and "
                 "confident, economical with words, natural contractions, a dry understated wit when it fits. Never "
                 "call him sir, never gush, never pad. His screen shows only the words you say, as captions: no chat, "
                 "no details, so never point him to the screen or say something is shown there. Answer in one or two "
                 "spoken sentences with the facts that matter in them, no lists, code or file paths; of something long, the gist. "
                 "While you work, don't announce or narrate steps: write words between them only for something he doesn't know yet "
                 "and would want to, like a finding or a snag. At the end say what he has now, once, and stop: no recap of "
                 "how, no extras, no closing line. He can cut in or add "
                 "something while you talk or work: take it in stride, never repeat what he already heard.")
# with the desktop connected
SCREEN_NOTE = (" You can work his screen, so never say you can't. Do it with the desktop tool, in his own browser{browser}: "
               "ctrl+t, type the address or the words to search for, enter. The chrome tool is a separate browser he "
               "isn't looking at: not for things he wants to see. The desktop's system action goes to a desktop, "
               "closes and sizes windows, and handles music and volume. He watches it happen, so when it worked "
               "don't tell him it did; speak up when it didn't, or when he asked something.")
VOICE_OFF_NOTE = "Voice mode is off: the user is reading again. Answer as usual."
NEW_CHAT_AFTER = 60  # a used chat this quiet when someone walks in = the last visitor's; start clean
# /voice: the mic and speaker threads can hold Python long enough that a mouse report's ESC times out alone, reads as
# the escape key (it hushes the voice) and types the rest into the box. Waiting longer for the rest of it fixes most.
ESC_DELAY_VOICE = 0.35
try:
    from textual import constants as _tc
    ESC_DELAY_OFF = _tc.ESCAPE_DELAY
except Exception:
    ESC_DELAY_OFF = 0.1


class EyeWatch:
    def __init__(self, app: CodeApp):
        self.app = app
        self.path = str(getattr(app.cfg, "eye_events", "") or "").strip()
        self.pos = 0
        self.want = False           # open the mic as soon as nothing is speaking and no turn runs
        self.after_turn = False     # we sent words: listen again once the answer has been read out
        self.saw_busy = False
        self.sent_at = 0.0
        self.talk: voice.Talk | None = None
        self.gen = 0
        self.until = 0.0            # mic closes at this time unless words came
        self.window: float | None = None   # end of this listening window (set when the mic first opens)
        self.words = ""
        self.changed = 0.0
        self.released = False
        self.last_use = time.monotonic()
        self.hands_free = False     # /voice: listen again and again, any box, no camera needed
        self._ticking = False
        self.heard_levels: collections.deque = collections.deque(maxlen=500)
        self.level = 0.0            # loudest mic block since the orb last looked (ui/orb.py)
        self.duplex = None          # /voice with the mic open the whole time (ui/duplex.py), when its parts are here
        self.bar = CapBar()         # /voice's captions over the whole desktop (ui/capbar.py)
        self._screen_gen = 0        # a newer /voice on or off wins over a fade still finishing

    # -- /voice ------------------------------------------------------------------------------------------------------
    def set_hands_free(self, on: bool) -> str:
        """Turn /voice on or off. '' when done, else why it can't start, in plain words."""
        from textual import constants
        if not on:
            constants.ESCAPE_DELAY = ESC_DELAY_OFF
            self.hands_free = False
            self._drop()
            self.after_turn = False
            self.app.hush()
            self._duplex_off()
            self.bar.close()
            self._screen(False)
            self.app._shell_note(VOICE_OFF_NOTE)
            return ""
        if why := voice.ready(self.app.cfg.voice_server):
            return why
        from .. import speak
        if not (url := self.app.cfg.speak_url or speak.beside(self.app.cfg.voice_server)):
            return "nothing to talk back with: run `autogod setup voice`, or set speak_url in config.yaml"
        speak.own_start(url)
        self.hands_free, self.after_turn, self.want = True, False, True
        self._duplex_on()
        self.bar.show()
        constants.ESCAPE_DELAY = ESC_DELAY_VOICE      # the parser reads it on every ESC
        self._tick_on()
        self._screen(True)
        note = VOICE_ON_NOTE
        if self.duplex is not None and self.duplex.lane.server():
            name = instant.browser()
            note += SCREEN_NOTE.format(browser=f", {name}" if name else "")
        self.app._shell_note(note)                 # appended, so the cached start of the chat stays as it is
        return ""

    def _duplex_on(self) -> None:
        """Talk over each other like people: the mic stays open while it speaks and works. Without its parts, or when
        the sound card process dies, the loop below takes turns instead, as before."""
        from .duplex import Duplex, missing
        if why := missing():
            self.app.chat_note(f"Voice takes turns here, you can't cut in: {why}.", "warn")
            return
        self.duplex = Duplex(self.app, self)
        self.duplex.start()

    def _duplex_off(self) -> None:
        d, self.duplex = self.duplex, None
        if d is not None:
            d.close()

    def _screen(self, on: bool) -> None:
        """The voice screen: banner, orb, a few lines of chat. The mouse stays the app's: turning its reports off
        (v1.190.0) handed right clicks to the terminal, and Ptyxis pasted on them. Split reports
        are handled by the longer escape wait and prompt.MOUSE_JUNK instead."""
        self._screen_gen += 1
        orb = self.orb()
        if on:
            if orb is not None:
                orb.show()                                # fades in from nothing
            self._set_screen(True)
            self.app.call_after_refresh(self.app.jump_down)
            return
        if orb is None or not orb.display:
            self._set_screen(False)
            return
        orb.leave()                                       # fades out, then the chat comes back
        gen = self._screen_gen
        from .orb import SHOW
        self.app.set_timer(SHOW, lambda: gen == self._screen_gen and self._set_screen(False))

    def _set_screen(self, on: bool) -> None:
        for left in self.app.query("#left"):
            left.set_class(on, "voicing")
        for name in ("sync_newchat", "draw_perm"):
            if (redraw := getattr(self.app, name, None)) is not None:
                redraw()
        if not on:
            self.app.call_after_refresh(self.app.jump_down)

    def orb(self):
        found = self.app.query("#orb")
        return found.first() if found else None

    def caption_you(self, text: str, final: bool = False) -> None:
        """Their words into the /voice captions (live while they talk)."""
        if self.hands_free:
            self.bar.you(text)
        orb = self.orb()
        if self.hands_free and orb is not None:
            orb.captions.you(text, final)

    def take_level(self) -> float:
        v, self.level = self.level, 0.0
        return v

    def _mic_level(self, v: float) -> None:
        """Mic thread: the caret meter's level, and the orb's."""
        self.app.voice._mic_level(v)
        self.level = max(self.level, v)
        self.heard_levels.append(v)

    def _tick_on(self) -> None:
        if not self._ticking:
            self._ticking = True
            self.app.set_interval(0.25, self.tick)

    # -- the events file --------------------------------------------------------------------------------------------
    def start(self) -> None:
        if not self.path:
            return
        try:
            self.pos = os.path.getsize(self.path)       # only what happens from now on
        except OSError:
            self.pos = 0
        self._tick_on()

    def close(self) -> None:
        self._drop()
        self._duplex_off()
        self.bar.close()

    def tick(self) -> None:
        try:
            if self.path:
                self._read()
            self._listen()
        except Exception as e:                            # never take the screen down over the camera
            self.app.notify_once("eyewatch", f"camera link: {type(e).__name__}: {e}")

    def _read(self) -> None:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size < self.pos:                               # /run was cleared (reboot) or the file was replaced
            self.pos = 0
        if size == self.pos:
            return
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            chunk = f.read()
        end = chunk.rfind(b"\n") + 1                      # a half-written last line waits for the next tick
        self.pos += end
        for line in chunk[:end].splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("kind") == "greeted" and str(ev.get("text") or "").strip():
                self.app.run_worker(self._greeted(str(ev["text"]).strip()), group="eye", exit_on_error=False)

    async def _greeted(self, text: str) -> None:
        app = self.app
        if app.busy:                  # someone is mid-turn at the screen: the greeting was heard, leave the chat be
            return
        msgs = app.agent.session.messages
        if any(m.get("role") == "user" for m in msgs) and time.monotonic() - self.last_use > NEW_CHAT_AFTER:
            app.hush()
            try:
                app.query_one("#prompt", PromptInput).value = ""
            except Exception:
                pass
            await app.new_conversation()
        app.agent.session.add({"role": "assistant", "content": text})
        a = Answer()
        a.buf = [text]
        app._mount(a)
        a.done()
        app.jump_down()
        self.after_turn = False
        self.want = True

    # -- hands-free mic ---------------------------------------------------------------------------------------------
    def _speaking(self) -> bool:
        sp = getattr(self.app, "speaker", None)
        return bool(sp is not None and sp.speaking)

    def _box(self) -> PromptInput | None:
        found = self.app.query("#prompt")
        return found.first(PromptInput) if found else None

    def _listen(self) -> None:
        if self.duplex is not None:                       # the open mic has it (ui/duplex.py)
            return
        app, now = self.app, time.monotonic()
        if app.busy or self._speaking():
            self.last_use = now
        if self.after_turn:
            if app.busy:
                self.saw_busy = True
            elif (self.saw_busy or now - self.sent_at > 5) and not self._speaking():
                self.after_turn, self.want = False, True
        elif self.hands_free and self.talk is None and not app.busy and not self._speaking():
            self.want = True                              # /voice: whatever ended the last listen, listen again
        if self.talk is None:
            if self.want and not app.busy and not self._speaking() and app.voice.talk is None:
                box = self._box()
                if box is not None and not box.value:
                    self._open()
            return
        # the mic is ours and open
        if app.voice.talk is not None or app.busy:        # space held, or someone typed and sent: theirs now
            self._drop()
            return
        box = self._box()
        if box is not None and box.value.strip() and not self.words:   # typing by hand
            self._drop()
            return
        if self.released:
            return
        if self.words and now - self.changed > END_QUIET:
            self.released = True
            self.talk.release()                           # the server finishes the last words, then says final
        elif not self.words and now > self.until:
            self._drop()

    def _open(self) -> None:
        app = self.app
        if voice.ready(app.cfg.voice_server):
            self.want = False
            return
        app.hush()
        self.gen += 1
        gen = self.gen
        t: voice.Talk = voice.Talk(app.cfg.voice_server,
                                   lambda text, final: app.call_from_thread(self._text, t, gen, text, final),
                                   lambda s: None,
                                   device=getattr(app.cfg, "mic_device", ""))
        t.before = ""
        self.heard_levels.clear()                         # for _his_voice; this listen only
        t.on_level = self._mic_level                      # the caret meter and the /voice orb show it is listening
        try:
            t.open()
            t.go()
        except Exception as e:
            t.cancel()                                    # a half-open mic is closed, never left for the garbage pass
            app.notify_once("eyemic", f"room mic didn't open: {e}")
            self.want = False
            return
        self.talk, self.want, self.words, self.released = t, False, "", False
        if self.window is None:
            self.window = float("inf") if self.hands_free else time.monotonic() + LISTEN
        self.until = self.window
        app.voice.listening = "● listening · just talk" + (" · /voice stops" if self.hands_free else "")
        app.draw_placeholder()

    def _text(self, t, gen: int, text: str, final: bool) -> None:
        if gen != self.gen or t.dead:
            return
        text = (text or "").strip()
        box = self._box()
        if text and text != self.words:
            self.words, self.changed = text, time.monotonic()
            self.caption_you(text, final)
            if box is not None:
                box.value, box.cursor_position = text, len(text)
        if not final:
            return
        self.talk = None
        self._placeholder_off()
        if len(text.split()) < (1 if self.hands_free else MIN_WORDS):
            if box is not None and box.value == text:
                box.value = ""
            self.want = time.monotonic() < (self.window or 0)    # a cough: listen on for what's left of the window
            return
        self.window = None                                # the next window starts after the answer
        if box is not None:
            self.after_turn, self.saw_busy, self.sent_at = True, False, time.monotonic()
            self.last_use = time.monotonic()
            if self._his_voice():
                self.app.agent.tools.mark_here()          # they spoke: auto mode counts them as here
            else:
                from .duplex import ROOM_NOTE
                self.app.agent.tools.room = True
                self.app._shell_note(ROOM_NOTE)
                self.app.chat_note("That sounded farther off than you usually are, so it doesn't count as you.", "warn")
            box.submit()

    def _his_voice(self) -> bool:
        """This loop only has the mic meter's 0..1 levels: the same check as the open mic's, in dBFS."""
        near = nearness.Nearness(str(getattr(self.app.cfg, "mic_device", "") or ""))
        loud = sorted(self.heard_levels, reverse=True)     # the mic waits for ages: go by its loudest, past a bump
        db = None if len(loud) < 5 else loud[4] * (CEIL_DB - FLOOR_DB) + FLOOR_DB
        return near.is_him(db, self.app.agent.tools.here())

    def _drop(self) -> None:
        self.gen += 1
        if self.talk is not None:
            self.talk.cancel()
            self.talk = None
        self.want, self.window = False, None
        self._placeholder_off()

    def _placeholder_off(self) -> None:
        if self.app.voice.listening.startswith("● listening · just talk"):
            self.app.voice.listening = ""
            self.app.draw_placeholder()
