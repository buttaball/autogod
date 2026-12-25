"""The open-mic /voice in the app. One mic for the whole of /voice, open while it speaks and while it works.

  voiceio.py   its own process: mic, speaker, echo cancelling, speech detection
  convo.py     decides: cutting in, nodding along, thinking, or done
  talkback.py  says the answer while it is being written
  this file    joins them to the chat: what they say is sent (or handed to the running task), what comes back is said

Anything that isn't here (a missing package, no mic, a crash) falls back to the taking-turns loop in eyewatch.py.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import threading
import time
from typing import TYPE_CHECKING

from .. import convo, danger, hands, nearness, quips, qwenstyle, speak, talkback, voice, voiceok
from .lane import HOLD, Lane
from .prompt import PromptInput
from . import okay
from .widgets import UserMsg

if TYPE_CHECKING:
    from .app import CodeApp

_ADDS = re.compile(r"\W*(?:and|also|plus|then|oh|wait|no|yes|yeah|nah|but|or|actually|i mean|use|with|after that|make sure|don't)\b", re.I)      # goes with what it is doing
_NO = re.compile(r"^(?:(?:no|nah|nope|nevermind|never mind|cancel(?: (?:that|it))?|(?:don't|do not)(?: (?:\w+))?(?: (?:it|that|this|them|anything))?|forget (?:it|that)|"
                 r"not (?:that|now|yet)|hell no|wait|actually|please|bro|man|dude|and|so|ok|okay|i changed my mind|i don't want (?:it|that|to))\b\s*)+")
# "I'll cancel that, don't buy it" got no answer at all, and the card stayed
_TAKES_BACK = re.compile(r"^(?:oh |um |uh )*(?:no|nah|nope|wait|never ?mind|scratch that|cancel that|forget (?:it|that)|(?:don't|do not|stop) (?:buy|order|send|post|delete|remove|pay|submit|do|book|call)\w*|cancel (?:it|that|the order))\b(?! (?:problem|worries|rush)\b)")
# the same later in the sentence: "bro don't", "actually leave it as a draft". Stopping one press too early is the cheap mistake
_DONT = re.compile(r"\b(?:(?:don't|do not)\b(?! (?:stop|worry|forget|wait|mind|know|think|care|have|see|want to stop))|chang(?:ed|ing) my mind|as a draft|leave (?:it|that|them)\b|hold (?:on|off|up)|scratch that|never ?mind|cancel (?:it|that))")
_KEEPS = re.compile(r"^(?:oh |um |wait |no )+(?:and|also|plus)\b|\b(?:keep going|carry on|go on|that's (?:right|it|good|fine)|you're good|(?:don't|do not) (?:take|rush|worry|stop|wait|forget)|no (?:rush|hurry))\b")
# and they called it off all the same: "never mind, that's fine", "that's good, don't send it" (attack 31)
_STILL_OFF = re.compile(r"^stop\b(?!ping)|\b(?:never ?mind|cancel|scratch that|forget (?:it|that)|(?:don't|do not|stop) (?!stop|take|rush|worry|wait|forget)\w+)\b")
_OTHER = re.compile(r"\bwrong (?:one|page|thing|tab|site|app|guy|person|chat|video|song)\b|^i (?:said|meant) .+\bnot\b|^stop(?:$| (?:that|it|stop|no|right there|now|doing)\b)|^(?:oh |um |uh |bro |dude |wait )*(?:that's|thats|this is|you're (?:on|in)|it's) (?:not (?:it|that|the (?:right )?(?:one|page|thing))|(?:the |a )?wrong(?! that))\b|^(?:not (?:that|this)(?: one)?\b(?! (?:i|it|you|he|she|they|we)\b))|^(?:actually|ugh|nah|bro)\b.*\binstead\b")
_REFUSES = re.compile(r"\b(?:cancel(?: (?:that|it|this))?|(?:don't|do not) (?!stop|wait|forget)\w+ (?:it|that|this|them|anything)|never ?mind|forget (?:it|that)|changed my mind)\b")
_YES = re.compile(r"(?:yes|yeah|yep|yup|ok|okay|sure|do it|go ahead|go for it|confirm|allow|approve)\b")
GOT_IT = ("Got it.", "Okay, adding that.", "Sure, noted.", "On it too.")
CALLED_OFF = ("[He called that off. Don't finish it or bring it up, now or later, unless he asks for it again.]")
HOLD_MAX = 12.0        # seconds an answer waits for them to finish; a TV that never stops must not mute it
HEARD_WORDS, UNHEARD_WORDS = 12, 30     # how much of each the cut-in note carries
HEARD_NOTE = ("[Voice mode is on: from here he hears your answers and rarely reads them. One sentence, under fifteen words whenever that holds it. "
              "After a job, only what came of it: not how, not what he can see happen himself. Say only what the screen or a tool showed you; when it isn't there, "
              "say that, and never fill it in from memory as if it were. No advice, offer or explanation he didn't ask for.]")
READ_NOTE = "[Voice mode is off: he reads your answers again.]"
ROOM_NOTE = ("[The next message came through the mic much quieter than he usually talks, so it may be a television or "
             "another person. Answer it in words. Change nothing and leave the desktop alone because of it.]")
ASKED = re.compile(r"^(?:(?:ok|okay|hey|yo|so|and|um|uh|now|well|autogod|can you|could you|please) )*(?:what|what's|why|how|how's|who|"
                   r"who's|when|where|which|is|are|did|does|do you|do i|am i|any|tell me|read|explain|find out|see if|"
                   r"check|look (?:up|for|at)|let me know)\b")
NEGATIONS = {"no", "not", "don't", "dont", "never", "neither", "nope", "isn't", "without"}
ORDER = {"first": 0, "one": 0, "1": 0, "second": 1, "two": 1, "2": 1, "third": 2, "three": 2, "3": 2,
         "fourth": 3, "four": 3, "4": 3}


def missing() -> str:
    """'' when the open mic can run here, else what isn't here, in plain words."""
    try:
        from ..ears import available
    except ImportError as e:
        return f"the echo canceller isn't in this copy ({e})"
    return available()


def pick_option(said: str, options: list[dict]) -> int | None:
    """Which option their words mean: its number ("the second one") or its own words. None = something else."""
    ws = convo.plain(said).split()
    named = [i for i, o in enumerate(options) if (lab := convo.plain(o["label"])) and
             re.search(rf"\b{re.escape(lab)}\b", " ".join(ws))]
    labels = {w for i in named for w in convo.plain(options[i]["label"]).split()}
    if NEGATIONS.intersection(ws) - labels:          # "don't restart now" is not "Restart now": hand over their words
        return None
    if len(named) == 1:
        return named[0]
    if not named and len(ws) <= 5:
        nums = {ORDER[w] for w in ws if w in ORDER and not (w == "one" and len(ws) > 1)}
        if len(nums) == 1 and (n := nums.pop()) < len(options):
            return n
    return None


class Duplex:
    def __init__(self, app: CodeApp, eye, io=None):
        from ..voiceio import VoiceIO
        self.app, self.eye = app, eye
        cfg = app.cfg
        self.hears = False                 # they are talking now (the orb)
        self.cutter = talkback.Cutter()
        self.muted = False                 # they cut in: the rest of this reply is not said
        self.spoke = False                 # something was said this turn
        self.heard = ""                    # what they heard before they cut in, for the model's next message
        self.unheard = ""                  # and what they did not
        self.a_quip = ""                   # the last short line that was only there to break the silence
        self.held: list[str] = []          # sentences waiting until they have finished talking
        self.hold_lock = threading.RLock()
        self.said_at = 0.0
        self.asked = ""                    # what this turn was asked
        self.tools: list[str] = []         # and the tools it used
        self.kept: list[str] = []          # said by a job on the screen, and only worth saying if it's news
        self.whys: list[str] = []
        self.turn = 0
        self.quips = quips.Quips()
        self.stepped_at = 0.0              # when the hands last did something
        self.fact_at, self.place, self.news = 0.0, "", set()        # since when it is at that, where it began, what was told already
        self.began = self.loud_at = 0.0
        self.fact, self.quipped, self.ended, self.spoke_last = "", False, False, False
        self.card = None
        self.okay_line, self.okay_heard = "", False        # the newest question for their okay as it is said, and whether they heard it
        self.nudged, self.okay_quiet = False, 0.0     # asked once more when no answer came through
        self.closed = False
        self.io = io or VoiceIO(str(getattr(cfg, "mic_device", "") or ""), str(getattr(cfg, "speaker_device", "") or ""))
        self.io.on, self.io.on_dead = self._sound, self._died
        self.talk = talkback.Talkback(app.speak_url(), getattr(cfg, "speak_voice", "") or speak.VOICE_MODE_VOICE,
                                      self.io, on_word=self._word)
        self.talk.on_fail = lambda why: self._later(
            self.app.notify_once, "talk", f"I can't talk right now, the voice server didn't answer ({why}).")
        self.convo = convo.Convo(self, self._connect)
        self.near = nearness.Nearness(str(getattr(cfg, "mic_device", "") or ""))
        self.lane = Lane(app)
        app.agent.tools.sight, app.agent.tools.judge = self.lane._sight, self.lane._judge
        app.agent.tools.glance, app.agent.tools.costs = self.lane._glance, self.lane._costs

    def start(self) -> None:
        from .. import voiceio
        self._dumps = voiceio._no_dumps()             # their words and sound sit in this process too (convo.Said)
        self.app.speaker = self.talk                  # the orb, hush() and esc work on it like the plain speaker
        self.io.start()
        threading.Thread(target=self.convo.run, daemon=True, name="voice-convo").start()
        self._later(self._warm_up)
        self._later(self._start_ticking)

    def _start_ticking(self) -> None:
        self.ticking = self.app.set_interval(0.15, self._tick)
        self.talk.learn(quips.usual())

    def _warm_up(self) -> None:
        self.warming = asyncio.create_task(self.lane.warm_up())

    def close(self) -> None:
        if self.closed:
            return
        self.closed, self.hears = True, False
        self.lane.boss.close()
        if getattr(self, "told", None) is self.app.agent.session:
            self.app._shell_note(READ_NOTE)
        self.app.agent.tools.sight = self.app.agent.tools.judge = self.app.agent.tools.glance = self.app.agent.tools.costs = None
        if getattr(self, "ticking", None) is not None:
            self.ticking.stop()
        self.convo.close()
        self.talk.close()
        self.io.close()
        if self.app.speaker is self.talk:
            self.app.speaker = None
        if getattr(self, "_dumps", None) is not None:
            from .. import voiceio
            voiceio._no_dumps(self._dumps)

    def _connect(self):
        s = voice.reach(self.app.cfg.voice_server)
        if s is None:
            self._ui(self.app.notify_once, "hear", "The speech server didn't answer, so I can't hear you right now.")
        return s

    def _ui(self, f, *a):
        """Run f on the app's thread (every callback here comes from another one)."""
        if self.closed:
            return None
        try:
            return self.app.call_from_thread(f, *a)
        except Exception:                             # the app is closing
            return None

    def _later(self, f, *a) -> None:
        """Same, without waiting for it: a busy screen must never hold up the mic."""
        if not self.closed:
            self.app.call_later(f, *a)

    # -- the voice process ----------------------------------------------------------------------------------------
    def _sound(self, kind: bytes, data: bytes) -> None:
        if kind == b"A":
            self.convo.put("audio", data)
        elif kind == b"S":
            self.convo.put("start", data)
        elif kind == b"T":
            self.convo.put("stop", json.loads(data or b"{}").get("done"))
        elif kind == b"L":
            r = json.loads(data)
            self.eye.level = max(self.eye.level, float(r["mic"]))
            self.talk.report(r)

    def _died(self, why: str) -> None:
        self._ui(self._fall_back, why)

    def _fall_back(self, why: str) -> None:
        self.app.chat_note(f"The open mic stopped ({why}). Voice takes turns now; /voice off and on tries again.", "warn")
        self.close()
        if self.eye.duplex is self:
            self.eye.duplex = None
            self.eye.want = True

    def _word(self, sentence: str, k: int) -> None:
        self.said_at = time.monotonic()
        self._later(self.app.caption_word, sentence, k)

    # -- the conversation asks (convo.Host; its own thread) ------------------------------------------------------
    def speaking(self) -> bool:
        return self.talk.speaking

    def working(self) -> bool:
        return bool(self.app.busy)

    def saying(self) -> str:
        return self.talk.recent()

    def asking(self) -> bool:
        c = self.card
        return c is not None and self.app._ask is c and not c.done.done() and not self.held

    def awaits(self) -> bool:
        """One of their other agents asked, they heard it, and nothing was said since: a bare "yeah" is their answer."""
        return bool(self.lane.boss.awaits())

    def waiting(self) -> bool:
        return bool(self.held)

    def whole(self, text: str) -> bool:
        """"Go to about" ends like half a sentence; with About on the screen it is all of it."""
        return self.lane.complete(text)

    def answers(self, text: str) -> bool:
        return not self.working() and self.lane.answers(text)

    def stops(self, text: str) -> bool:
        """"Stop it" while nothing is said or done and a stopwatch or a video runs in front: that is what they mean, not us."""
        both = r"|play(?: or |/| / |-)pause" if "pause" in convo.plain(text) else ""      # one that is paused already would start on "stop"
        return not self.working() and convo.plain(text) in convo.STOPS_IT and bool(re.search(
            rf"^\[\d+\] (?:toggle )?button '(?:pause|stop{both})\b", self.lane.look[1].partition("\n-- GNOME")[0], re.M | re.I))

    def okay_up(self) -> bool:
        return okay.up(self.app) is not None

    def at_okay(self, text: str) -> None:
        self._ui(self._at_okay, text, self.near.hear(self.convo.audio, self.app.agent.tools.here()) == "him")

    def _at_okay(self, text: str, him: bool) -> None:
        """Their words while a card waits for their okay: a yes is a yes, a no is a no, and the next job is a no too. Not a yes that
        came with the question: it was for what was said before it."""
        a, said = self.app, convo.plain(text)
        card = okay.up(a)
        why = voiceok.kinds(str(getattr(getattr(card, "req", None), "warning", "") or ""))
        if not him and len(said.split()) == 1 and said in convo.plain(self.talk.recent()).split():
            return                                     # "yes" out of our own "Yes or no?", not as loud as they are
        if not him or card is None:
            self._send(text, him)
        elif voiceok.yes(said, why or None) and self._was_asked():
            a.agent.tools.mark_here()
            card.dismiss("yes")
        elif voiceok.yes(said) or voiceok.unsure(said) or voiceok.starts_yes(said) and len(said.split()) < 8 or len(said.split()) < 3 and not voiceok.no(said) and not _NO.match(said) and not convo.QUIT.match(said) and not hands.for_the_screen(text):
            a.agent.tools.mark_here()                  # "yeah go for it" came in as "for it", and nothing was said
            self._speak("Is that a yes or a no?")
        elif voiceok.no(said) or _NO.match(said) and not voiceok.yes(said) or convo.QUIT.match(said) or len(said.split()) < 10 and _REFUSES.search(said):
            a.agent.tools.mark_here()
            card.dismiss("no")
            rest = _NO.sub("", said).strip() if _NO.match(said) else ""
            if len(rest.split()) > 1 and hands.for_the_screen(rest):
                self._send(text, him)                  # "no, open the cart instead"
            elif not self.lane.running:                # the hands say that they didn't do it themselves
                self._speak("Okay, I won't.")
        else:
            # a question at a card waited behind it, in silence: they have moved on, and that is a no
            if hands.for_the_screen(text) or len(said.split()) > 2:
                card.dismiss("no")
            self._send(text, him)

    def keyed(self, text: str) -> bool:
        return not self.working() and self.lane.keyed(text)

    def decided(self) -> None:
        self._release()
        if self.lane.pending is not None or self.lane.done:
            self._later(self._settle)

    def _settle(self) -> None:
        self.app.run_worker(self.lane.settle(), group="lane", exit_on_error=False)

    def _speak(self, text: str) -> None:
        """One more sentence, but never over them: while they are talking it waits."""
        with self.hold_lock:
            if not self.hears:
                self.talk.add(text)
                return
            self.held.append(text)
            if len(self.held) == 1:
                self._later(self.app.set_timer, HOLD_MAX, self._release)

    def _release(self) -> None:
        with self.hold_lock:
            held, self.held = self.held, []
            for x in held:
                self.talk.add(x)
                if x == self.okay_line:
                    self.okay_from = self.talk.heard()

    def duck(self, on: bool) -> None:
        self.io.duck(on)

    def cut(self) -> None:
        with self.hold_lock:
            self.held = []
        if self.talk.speaking:
            self.heard, self.unheard = self.talk.heard(), self.talk.unheard()
            if convo.plain(f"{self.heard} {self.unheard}") == convo.plain(self.a_quip):       # "Working on it." isn't an answer they talked over
                self.heard = self.unheard = ""
            self.muted = True
            self.talk.stop()
        elif self.app.busy:
            self.muted = True                       # "be quiet" between two sentences means the next one too

    def caption(self, text: str, final: bool) -> None:
        self._later(self.eye.caption_you, text, final)
        self.lane.saying = text
        if not final and self.near.is_him(nearness.level(self.convo.audio), self.app.agent.tools.here()):
            self._later(self._early, text)

    def paused(self, text: str) -> None:
        """They stopped for a moment and these are their words: the hands can get their answer ready."""
        if self.near.is_him(nearness.level(self.convo.audio), self.app.agent.tools.here()):
            self._later(self._early, text, True)

    def _early(self, text: str, final: bool = False) -> None:
        """Half a sentence of theirs: the instant lane may open an app already."""
        if not self.asking() and not self.app.busy:
            self.app.agent.tools.mark_here()
            self.lane.partial(text)
            self.lane.ahead(text, final)

    def hearing(self, on: bool) -> None:
        self.hears = on

    def quit_task(self) -> None:
        if self.near.verdict(nearness.level(self.convo.audio)) != "room":   # stopping is the safe side: unsure stops
            self._ui(self._quit)

    def _quit(self) -> None:
        a = self.app
        if (card := okay.up(a)) is not None:
            card.dismiss("no")                    # called off: a no. A voice can never say yes to one
        if a._ask is not None:
            a._ask.cancel()
        if a.busy and a.turn_worker is not None:
            a.agent.inbox.clear()                     # called off with the task: not put back in a box they can't see
            a.unseen = []
            a.turn_worker.cancel()
            a._shell_note(CALLED_OFF)
            self.held, self.kept = [], []
            self._speak("Okay, stopped.")

    def _instead(self, text: str) -> None:
        """The slow model is still at the last thing on the screen and they say the next one: that is what they want now. It
        used to go in a box the slow model read a minute later, "go back to the inbox" and three more."""
        a = self.app
        if (card := okay.up(a)) is not None:
            card.dismiss("no")
        a.agent.inbox.clear()
        a.unseen, self.held, self.kept, self.lane.gave = [], [], [], False
        old = a.turn_worker
        old.cancel()

        async def go() -> None:
            for _ in range(60):
                if old.is_finished and not a.busy:
                    break
                await asyncio.sleep(0.05)
            self._send(text, True)
        a.run_worker(go(), group="voice-next", exit_on_error=False)

    def status(self, text: str) -> None:
        """"How's it going?" mid-task: the voice brain answers from the latest steps; the task never notices."""
        self.said_at = time.monotonic()
        if self.app.busy:
            where = self._where()
            self._speak(quips.news(self.fact) or (f"I'm on {where}." if where else "Still working on it."))

    def send(self, text: str) -> None:
        self._ui(self._send, text, self.near.hear(self.convo.audio, self.app.agent.tools.here()) == "him")

    def _send(self, text: str, him: bool = False) -> None:
        a = self.app
        if him:
            a.agent.tools.mark_here()                 # they spoke: auto mode counts them as here (an open mic alone doesn't)
        elif a.busy or self.asking():                 # the room never steers a task or answers its question
            a.chat_note(f"Heard \"{text}\" from too far off to be sure it was you, so the task didn't get it.", "warn")
            return
        with self.hold_lock:                          # they have moved on: what was waiting to be said is old news
            late, self.held = " ".join(self.held), []
        self.unheard = f"{self.unheard} {late}".strip()
        heard, self.heard = self.heard, ""
        unheard, self.unheard = self.unheard, ""
        if self.asking():
            # "no wait, make the subject something else": that isn't a yes, and it is still a job. The card gets their
            # words
            # as before (never a yes), and the job in them gets a turn of its own
            said = convo.plain(text)
            goes = (him and self.lane.running and len(said.split()) > 3 and (HOLD.match(said) or hands.for_the_screen(text))
                    and not _YES.match(said) and pick_option(text, self.card.q["options"]) is None)
            if voiceok.yes(text):                     # their yes to "delete all three?" is them saying it
                t = a.agent.tools
                t.heard_more(voiceok.offer(str(self.card.q.get("question") or "")))
            self._answer(text)
            if goes:
                self._queue(text)
            return
        note = ""
        if heard or unheard:
            last = f"The last he heard: \"...{' '.join(heard.split()[-HEARD_WORDS:])}\"." if heard else "He heard none of it."
            rest = f" He did not hear: \"{' '.join(unheard.split()[:UNHEARD_WORDS])}\"" if unheard else ""
            note = f"[He cut in while you were talking. {last}{rest}]"
        if a.busy and self.lane.running:              # its own turn right after, so it can be instant too
            # once off it stays off until that job has stopped: "never mind", and then "what's the weather", set it going again (attack 29)
            self.lane.off = self.lane.off or him and not (_KEEPS.search(convo.plain(text)) and not _STILL_OFF.search(convo.plain(text))) and bool(_TAKES_BACK.match(convo.plain(text)) or _DONT.search(" ".join(convo.plain(text).split()[:7])) or _OTHER.search(convo.plain(text)))
            a.agent.tools.agreed = None               # a purchase they okayed is off the table once they say anything else
            self._queue(text)
            return
        if a.busy and self.lane.gave and not _ADDS.match(text) and a.turn_worker is not None and hands.maybe(text, self.lane.look[1]):
            self._instead(text)
            return
        if a.busy:                                    # the running task reads it between steps
            a.agent.inbox.append(f"{note}\n{text}" if note else text)
            a.agent.tools.heard_more(text)            # one job, more of their words
            self.asked = text                         # a question in the middle of a task gets its answer said
            row = a._mount(UserMsg(text, who=a.cfg.name))
            row.raw, row.raw_files = text, []
            a.unseen.append(row)
            if not self.talk.speaking:
                self._speak(random.choice(GOT_IT))
            return
        if getattr(self, "told", None) is not a.agent.session:      # once for each chat
            self.told = a.agent.session
            a._shell_note(HEARD_NOTE)
        if note:
            a._shell_note(note)
        found = a.query("#prompt")
        if not found:                                 # another screen is up: say so, never drop their words silently
            a.chat_note(f"Heard \"{text}\" but couldn't send it from this screen.", "warn")
            return
        box = found.first(PromptInput)
        typed = box.value                             # words they typed by hand stay in the box
        self.lane.armed = [text] if him else []
        if not him:
            self.lane.forget()
        self.asked = text
        if not him:                                   # answered as chat: not presence, not the instant lane
            a.agent.tools.room = True
            a._shell_note(ROOM_NOTE)
            a.chat_note("That sounded farther off than you usually are, so it doesn't count as you.", "warn")
        box.post_message(PromptInput.Submitted(text))
        if typed.strip():
            a.set_timer(0.3, lambda: None if box.value else setattr(box, "value", typed))

    # -- the turn (called by turn.py, on the app's thread) -------------------------------------------------------
    def turn_start(self, text: str = "") -> None:
        self.asked = text or self.asked
        self.turn += 1
        self.spoke, self.spoke_last, self.muted, self.whys = False, False, False, []
        self.tools, self.kept = [], []
        with self.hold_lock:
            self.held = []
        self.cutter = talkback.Cutter()
        turn = self.turn
        self.began = self.loud_at = time.monotonic()
        self.fact, self.quipped, self.ended = "", False, False
        self.fact_at, self.place, self.news, self.stepped_at = self.began, self._where(), set(), 0.0

    # -- while it works: only what is news to them -----
    def _tick(self) -> None:
        """Several times a second: whether there is something to say."""
        now = time.monotonic()
        if self.closed or self.talk.speaking or self.hears or self.held:
            self.loud_at = now
            return
        if self.okay_up():
            if not self._was_asked() and self.okay_line:            # they talked over it, so it went unsaid: it is asked again
                self.talk.add(self.okay_line)
                self.okay_from = self.talk.heard()
            elif self.okay_line and not self.nudged and not self.talk.speaking and not self.hears:
                self.okay_quiet = self.okay_quiet or now       # a short "yes" can come out of their ears as nothing, and it waited in silence (exam 6)
                if now - self.okay_quiet > 4.0:
                    self.nudged = True
                    self._speak("I didn't catch that. Yes or no?")
            return
        if not (self.app.busy or self.lane.running) or self.asking() or self.ended or self.muted:
            return
        if now - self.loud_at < (quips.QUIET if self.quipped or self.spoke else quips.FIRST):
            return
        if (line := self._news(now)) and self.talk.step(line):
            self.quipped, self.loud_at, self.said_at, self.a_quip = True, now, now, line

    def _where(self) -> str:
        """The page or window in front, as the hands saw it last."""
        look = getattr(self, "lane", None) and self.lane.look[1] or ""
        m = re.search(r"^(?:Focused|Shown[^:\n]*): [^:\n]+: (.+)$", look, re.M)
        return quips.at(m[1]) if m else ""

    def _news(self, now: float) -> str:
        """What they can't know yet about the job that runs, each thing once. "" most of the time."""
        waits, where = now - self.fact_at, self._where()
        # the name of a page is only news on the way through a long job, when it is one of the things they named: "On
        # Welcome to
        # Python.org now" was where they had just asked to go
        there = (now - self.began > quips.LONG and where and where != self.place and len(where.split()) < 5
                 and len(self.asked.split()) > 9 and quips.he_said_it(where, self.asked))
        late = self.fact.startswith(("opening ", "going to "))
        card = not self.fact or self.fact.startswith(("thinking", "reading the page", "reading the screen"))        # nothing happens until the model answers
        for key, line in ((self.fact, quips.news(self.fact) if waits > quips.OPENS or not late else ""), (where, f"{where} is up, doing the rest." if there else ""),
                          ("slow", "Still on it." if card and waits > quips.SLOW else ""),
                          ("stuck", "Still stuck on that one. Say stop and I'll drop it." if card and waits > quips.STUCK else "")):
            if line and key not in self.news:
                self.news.add(key)
                return line
        return ""

    def doing(self, fact: str) -> None:
        """What the job is at now."""
        if fact and fact != self.fact:
            self.fact, self.fact_at = fact, time.monotonic()

    def stepped(self) -> None:
        """That step is over: what it was about is no news any more ("Files is still opening", and it was open)."""
        self.fact, self.fact_at = "", time.monotonic()
        self.stepped_at = self.fact_at

    def did(self, done: str, now: str = "", steps: int = 1) -> None:
        """A job of the hands is done: what they have now, when the look at the screen found that out, else a word on what was done."""
        self.ended = self.quipped = True
        self.loud_at = self.said_at = time.monotonic()
        if self.closed or self.muted or self.hears:            # they are already on to the next thing
            return
        fact = quips.last(done)
        if not now and fact.startswith("pressed ") and (quips.he_said_it(fact, self.asked) or re.fullmatch(r"pressed (?:verify|submit|continue|confirm|next|ok|okay|done|save|apply|sign in|log ?in|go)", fact, re.I)):
            fact = "did that"                          # "Verify." out loud was its own click read back
        if not now and fact.startswith("went to ") and (name := fact[8:].lower().split("/")[0].split(".")[-2:][0]) and name in f"{self.asked} {self._where()}".lower().replace(" ", ""):      # "Xkcd.", and they had been there all along
            fact = "it's up"
        # they saw it happen: a bare "Done." seconds later is old news
        if not now and self.stepped_at and self.said_at - self.stepped_at > quips.STALE:
            if steps < 3:
                return
            fact = "did that"                          # a job of several steps ends with a word: their mail to Sam took 22 s, and went out in silence
        self.a_quip = now or self.quips.done(fact)
        self.talk.add(self.a_quip)

    def step_start(self) -> None:
        self.cutter, self.muted = talkback.Cutter(), False
        self.lane.warm = False                        # the big model has it now: "yes, do that" is for it

    def written(self, d: str) -> None:
        self._say(self.cutter.feed(d))

    def used(self, calls) -> None:
        """The tools a step called, before they run."""
        self.tools += [qwenstyle.call(c.get("function") or {})[0] for c in calls or ()]
        self.spoke_last = self.spoke_last and not calls

    def _on_screen_only(self) -> bool:
        """This turn only worked their screen, and they didn't ask a question: they can see how it went."""
        return (bool(self.tools) and not ASKED.match(convo.plain(self.asked))
                and all(t.startswith("mcp__") and danger.is_desktop(t.split("__")[1]) for t in self.tools))

    def step_end(self, tools: bool) -> None:
        self._say(self.cutter.finish())
        self.cutter = talkback.Cutter()
        if tools:                                      # said on the way to a press: by the end it is old news ("Let me look at that lab
            self.kept = []                             # page", read out with the answer that came of it)

    def turn_done(self) -> None:
        self._say(self.cutter.finish())
        self.ended = True
        kept, self.kept = self.kept, []
        for x in kept if not self.muted else ():       # how it went is said, every time (it used to be left out)
            self._speak(x)
        if not kept and not self.muted and self.tools and not self.spoke_last:
            self._speak("That's all I did on that one.")       # it stopped without a word: they'd wait for more

    def _say(self, parts: list[str]) -> None:
        if self.muted:
            return
        if self._on_screen_only():
            self.kept += parts
            return
        self.kept += [x for x in parts if quips.plans(x)]            # said if nothing comes of it, dropped once it does it
        for x in (x for x in parts if not quips.plans(x)):
            self.spoke, self.spoke_last, self.said_at = True, True, time.monotonic()
            self._speak(x)

    def say(self, text: str) -> None:
        """A quick answer, whole. Queued behind what is playing (the filler), never chopping it off."""
        c = talkback.Cutter()
        parts = c.feed(text) + c.finish()
        self.spoke = self.ended = True
        for x in parts:
            self._speak(x)

    def part(self, sentence: str) -> None:
        """One sentence of an answer that is still being written."""
        self.spoke = self.ended = True
        self._speak(sentence)

    def working_on(self, why: str) -> None:
        """A step starts: what the next word on it says."""
        if why:
            self.whys.append(why)
            self.doing(why)

    # -- questions ------------------------------------------------------------------------------------------------
    def wants_okay(self, what: str) -> None:
        self.spoke = True
        # in one breath: "I need your okay." and a pause after it had their yes come before they heard to what
        what = talkback.spoken(speak.clean(what, max_chars=170))
        self.okay_line = f"I need your okay, i{what[1:]} Yes or no?" if what.startswith("It ") else f"I need your okay. {what} Yes or no?"
        self.okay_heard = self.nudged = False
        self.okay_quiet = 0.0
        self._speak(self.okay_line)
        self.okay_from = self.talk.heard()             # after it: a new breath starts from nothing

    def _was_asked(self) -> bool:
        """They have heard what the question is about, so a yes is the answer to it and not to what came before. Once heard it stays
        so: something else may be said while it waits."""
        line = self.okay_line.removesuffix("Yes or no?").strip()
        # "It clicks Place order" says what the yes is to: a "yeah" over the "this may spend money" after it was asked
        # about again
        # With a total, a command or a second reason in it they hear all of it
        # and only when the button's own name says it: "It clicks OK" could be anything
        short = re.fullmatch(r"(I need your okay(?:\. It|, it) clicks [^.:$]*\b(?:order|buy|pay|purchase|check ?out|donate|send|post|publish|reply|delete|remove|discard|cancel|erase|trash)\b[^.:$]*:) "
                             r"(?:this|it) [^.:$]+\.", line, re.I)
        if short and "money" in line and not re.search(r"\b(?:order|buy|pay|purchase|check ?out|donate)\b", short[1], re.I):
            short = None                               # "It clicks Send: this may spend money": they hear that it is money
        need = (short[1] if short else line).split()
        if need and not self.okay_heard and self.okay_line not in getattr(self, "held", ()):
            now, was = self.talk.heard(), getattr(self, "okay_from", "")      # the one before it was asked in the same words, and their yes was to that
            self.okay_heard = " ".join(need) in " ".join((now[len(was):] if was and now.startswith(was) else now).split())
        return self.okay_heard

    def meant(self, text: str) -> str:
        """What their sentence asks for. A bare "yeah" to a question they heard means what the question said."""
        offer = voiceok.offer(self.talk.recent()) if voiceok.yes(text) else ""
        return f"{text}. {offer}" if offer else text

    def _queue(self, text: str) -> None:
        a = self.app
        self.lane.armed.append(text)
        a.queue.append((text, []))
        row = a._mount(UserMsg(text, queued=True, who=a.cfg.name))
        row.raw, row.raw_files = text, []
        keep = len(a.queue) - 1
        a.held = (a.held[-keep:] if keep else []) + [row]

    def asks(self, card) -> None:
        self.card, self.spoke = card, True
        self._read_question()

    def _read_question(self) -> None:
        q = self.card.q
        if not q or self.card.done.done():
            self.card = None
            return
        self._speak(talkback.spoken(speak.clean(str(q.get("question") or ""), max_chars=240)))
        labels = [str(o["label"]) for o in q["options"]]
        if labels:
            self._speak(talkback.spoken(", ".join(labels[:-1]) + (", or " if len(labels) > 1 else "") + labels[-1] + "?"))

    def _answer(self, text: str) -> None:
        i = pick_option(text, self.card.q["options"])
        if i is None:
            self.card._answer({"other": text})
        else:
            self.card.pick(i)
        self._read_question()
