"""Who is talking, and what to do about it: the open-mic /voice conversation.

They can talk at any time. This decides, from the sounds and words coming in, whether they are cutting in, just saying
"yeah", thinking mid-sentence, or done. Pure logic on one thread: sounds in through put(), what to do out through the
Host. No sound card, no screen, no network of its own (hear() makes the speech-to-text link).
"""
from __future__ import annotations

import json
import logging
import queue
import re
import socket
import threading
import time
from difflib import SequenceMatcher
from typing import Protocol

log = logging.getLogger("autogod.convo")

PAUSE = 0.17            # ears.py says "stopped" this long after their last sound
FINAL_WAIT = 4.0        # the last words must be back from the speech server by then
CONNECTS = 3
RETRIES = 3             # reads of one turn when the link to the speech server keeps breaking
MAX_TALK = 120.0        # seconds: one turn of theirs never runs longer
BYTES_S = 32000
# How long the quiet has to last before it is their answer, by how finished they sound.
QUICK, NORMAL, PATIENT = 0.45, 0.85, 1.9
SURE = 0.34             # and when the turn model has no doubt: 83 of 101 commands scored 0.95 or more
# a last word that belongs to its verb: "go ahead and log in" was waited on for 1.9 s as if more had to come
PHRASAL = re.compile(r"\b(?:(?:log|sign|check|clock|zoom)(?: me| us)? (?:in|out)|(?:turn|switch|put|shut) (?:it|that|this|them|the \w+|my \w+) (?:on|off|up|down)|(?:hang|back|shut|speed) (?:up|out|down|off)|scroll (?:up|down)|log (?:off|on))\W*$", re.I)

NODS = set("yeah yep yup yes ya uh huh uhhuh uh-huh mhm mm hmm mmhmm mm-hmm mmm hm okay ok kay right sure cool nice "
           "wow oh ah aha true alright gotcha lol haha ha great sweet word dope bet".split())
NUMBERS = set("a and point zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
              "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand "
              "million".split())
HUSH = re.compile(r"^(?:ok(?:ay)? |no |hey |yo )*(?:stop(?: talking)?|shut up|shush|hush|quiet|be quiet|hold on|hang on|"
                  r"wait|one sec(?:ond)?|pause|enough|that's enough)(?: (?:please|bro|dude|man|now|a sec|a second|wait|stop))*$")
STOPS_IT = {"stop it", "stop that", "stop", "pause", "pause it", "pause that", "okay stop it", "ok stop it", "alright stop it", "okay stop", "ok stop", "okay pause it"}
_LEAD = r"(?:ok|okay|no|nah|hey|yo|oh|um|uh|actually|wait|please|autogod|dude|bro|man)"
_CALL_OFF = (r"(?:cancel(?: that| it| the task)?|never ?mind(?: (?:that|it|about (?:that|it)))?|forget (?:it|that|about (?:it|that))|"
             r"abort|quit it|knock it off|cut it out|stop (?:that|it|this|working|the task|everything|what you're doing|doing (?:that|it|this)|"
             r"right (?:here|there|now))|kill it|leave it|(?:don't|do not) (?:worry about (?:it|that)|bother|do (?:that|it)))")
# said on their own, or one after the other: "Never mind. Stop." went to the task as if it were more work
QUIT = re.compile(rf"^(?:{_LEAD} )*(?:(?:just )?stop )*{_CALL_OFF}"
                  rf"(?: (?:(?:{_LEAD}|and|just|don't just) )*(?:{_CALL_OFF}|stop))*(?: (?:please|bro|dude|man|now|for now|thanks))*$")
# the whole sentence has to be the question: "how long is the saturn uptime" is work for the task, not a status check
STATUS = re.compile(r"^(?:(?:ok|okay|hey|yo|so|and|um|uh|autogod) )*(?:how's it going|how is it going|how's that going|"
                    r"how's it coming(?: along)?|what are you doing|what're you doing|where are you at|you still there|"
                    r"are you still there|(?:are )?(?:you )?still working|you there|are you there|(?:are you )?almost done|"
                    r"are you done|you done|how much longer|how long)"
                    r"(?: (?:is (?:it|this|that) (?:gonna|going to) take|will (?:it|this|that) take|left|yet|now|so far|"
                    r"on (?:it|that|this)|with (?:it|that|this)|dude|man|bro))*$")
TRAILS = re.compile(r"(?:\b(?:and|but|so|or|because|cause|like|um|uh|the|a|an|to|of|for|with|if|when|that|my|your|is|"
                    r"are|was|i|we|it's|its|then|about|on|in|at|just|also|maybe|wanna|gonna|you know)|,|-|\.\.\.|…)[.?!]?$", re.I)

# "that" ends a sentence when it points at something ("add five hundred to that") and not when more comes ("so that")
POINTS = re.compile(r"\b(?:to|by|on|in|of|with|from|about|at|for|do|open|close|click|press|play|pause|read|use|pick|try|want|"
                    r"undo|copy|paste|save|like) that[.?!]?$", re.I)
KEYED = 0.3            # a sentence that is one key ("close this tab"): it is the same key if more follows


def plain(t: str) -> str:
    return " ".join(re.sub(r"[^\w' -]", " ", str(t or "").lower().replace("’", "'")).split())


NOD_PHRASES = re.compile(r"\b(?:that makes sense|makes sense|got it|got you|i see|sounds good|for sure|fair enough)\b")


def is_nod(t: str) -> bool:
    """'Yeah', 'mm-hmm', 'oh okay cool', 'got it': they're listening, not talking."""
    ws = NOD_PHRASES.sub("okay", plain(t)).split()
    return bool(ws) and len(ws) <= 4 and all(w in NODS for w in ws)


def is_echo(t: str, saying: str) -> bool:
    """Its own voice come back through the mic: the second guard, behind the echo canceller."""
    a, b = plain(t).split(), plain(saying).split()
    if len(a) < 2 or not b:
        return False
    same = sum(m.size for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size >= 2)
    if same / len(a) >= 0.7:
        return True
    # misheard, or "140" for "a hundred and forty": nearly the same letters once the numbers are out
    x, y = ("".join(w for w in re.sub(r"[^a-z ]", "", " ".join(ws)).split() if w not in NUMBERS) for ws in (a, b))
    same = sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks() if m.size >= 3)
    return len(x) >= 12 and same / len(x) >= 0.85


def unfinished(text: str) -> bool:
    """These words stop where no sentence stops: "normal speed, leave the"."""
    t = text.strip().rstrip(",. ")
    return bool(TRAILS.search(t)) and not POINTS.search(t) and not PHRASAL.search(t)


def patience(text: str, done: float | None = None, whole: bool = False) -> float:
    """Seconds of quiet before what they said counts as finished. done: the turn model's 0..1, when there is one. whole:
    the host knows it is a complete command, so a last word like "about" doesn't mean more is coming."""
    if not whole and TRAILS.search(text.strip()) and not (done is not None and (done >= 0.6 and POINTS.search(text.strip()) or done >= 0.9 and PHRASAL.search(text.strip()))):
        return PATIENT
    if done is not None:
        return SURE if done >= 0.95 else QUICK if done >= 0.6 else NORMAL if done >= 0.3 else PATIENT
    return QUICK + 0.15 if text.strip()[-1:] in ("?", ".", "!") else NORMAL


class Host(Protocol):
    def speaking(self) -> bool: ...
    def working(self) -> bool: ...
    def saying(self) -> str: ...
    def asking(self) -> bool: ...                    # a question card they have heard is waiting for them
    def waiting(self) -> bool: ...                   # something to say is being held until their turn is decided
    def decided(self) -> None: ...                   # their turn is dealt with: say what was held
    def duck(self, on: bool) -> None: ...
    def cut(self) -> None: ...                       # stop talking, and remember where
    def send(self, text: str) -> None: ...
    def quit_task(self) -> None: ...
    def status(self, text: str) -> None: ...
    def caption(self, text: str, final: bool) -> None: ...
    def hearing(self, on: bool) -> None: ...


class Hear:
    """One read of what they are saying by the speech server: sound in, on_text(self, text, final) out."""

    def __init__(self, connect, on_text):
        self.on_text, self.q, self.dead = on_text, queue.Queue(), False
        self.sock: socket.socket | None = None
        self.connect = connect
        threading.Thread(target=self._send, daemon=True, name="voice-hear").start()

    def audio(self, b: bytes) -> None:
        self.q.put(b)

    def finish(self) -> None:
        self.q.put(None)

    def cancel(self) -> None:
        self.dead = True
        self.q.put(None)

    def _send(self) -> None:
        s = None
        for _ in range(CONNECTS):                    # what they say waits in the queue meanwhile. Over a relay one connection
            try:                                     # in a hundred isn't there in time ("pause it" was lost)
                s = self.sock = self.connect()
            except Exception as e:
                log.warning("speech server: %s", e)
            if s is not None or self.dead:
                break
        if s is None:
            if not self.dead:
                self.on_text(self, None, True)
            return
        threading.Thread(target=self._read, args=(s,), daemon=True, name="voice-hear-read").start()
        try:
            while (b := self.q.get()) is not None:
                s.sendall(b)
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def _read(self, s: socket.socket) -> None:
        buf = b""
        try:
            s.settimeout(MAX_TALK + 10)
            while d := s.recv(4096):
                buf += d
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    m = json.loads(ln)
                    text = str(m.get("text") or "").strip()
                    if not self.dead:
                        self.on_text(self, text, bool(m.get("final")))
                    if m.get("final"):
                        return
        except (OSError, ValueError) as e:
            log.info("speech server link ended: %s", type(e).__name__)
        finally:
            s.close()
        if not self.dead:
            self.on_text(self, None, True)                # it hung up without a last word


class Said:
    """One turn of theirs, from their first sound until it is acted on."""

    def __init__(self, over: bool):
        self.audio = bytearray()
        self.hear: Hear | None = None
        self.before: Hear | None = None       # the read a pause closed: its words still count for cutting in
        self.text = ""
        self.final = False
        self.failed = False
        self.tries = 0
        self.again = False                    # read once more because no word came back
        self.quiet: float | None = None       # when their last sound ended; None while they are making one
        self.done: float | None = None
        self.over = over                      # they started while it was speaking
        self.cut = False                      # and it has stopped for them


class Convo:
    def __init__(self, host: Host, connect, clock=time.monotonic, hear=Hear):
        self.host, self.connect, self.clock, self.Hear = host, connect, clock, hear
        self.q: queue.Queue = queue.Queue()
        self.said: Said | None = None
        self.audio = b""                  # the sound behind what the host is being told (nearness.py)
        self.dead = False

    # -- in ---------------------------------------------------------------------------------------------------------
    def put(self, *event) -> None:
        self.q.put(event)

    def run(self) -> None:
        while not self.dead:
            try:
                ev = self.q.get(timeout=0.03)
            except queue.Empty:
                ev = None
            try:
                if ev is not None:
                    self.handle(*ev)
                self.tick()
            except Exception as e:                       # one bad moment never ends the conversation
                log.warning("convo: %s: %s", type(e).__name__, e)

    def close(self) -> None:
        self.dead = True
        for x in (self.said.hear, self.said.before) if self.said else ():
            if x is not None:
                x.cancel()

    # -- what happened ----------------------------------------------------------------------------------------------
    def handle(self, kind: str, *a) -> None:
        getattr(self, "_" + kind)(*a)

    def _start(self, pre: bytes) -> None:
        s, speaking = self.said, self.host.speaking()
        if s is None:
            s = self.said = Said(speaking)
            s.audio += pre
            self.host.hearing(True)
        else:                                            # they only paused: read it again whole, with the rest
            s.over = s.over or (speaking and not s.cut)
        paused, s.quiet, s.done = s.quiet is not None, None, None
        if speaking:
            self.host.duck(True)
        if s.hear is None or paused:                      # the pause closed the last read
            self._listen(s)

    def _listen(self, s: Said) -> None:
        if s.before is not None:
            s.before.cancel()
        s.before = s.hear
        if s.before is not None and (s.cut or not s.over):
            s.before.cancel()                             # nothing to cut in on: only the new read matters
            s.before = None
        s.final = s.failed = False
        s.hear = self.Hear(self.connect, lambda h, t, f: self.put("text", h, t, f))
        s.hear.audio(bytes(s.audio))

    def _audio(self, frame: bytes) -> None:
        s = self.said
        if s is None:
            return
        s.audio += frame                                  # the pause too: they may go on
        if s.quiet is None and s.hear is not None:
            s.hear.audio(frame)

    def _stop(self, done: float | None = None) -> None:
        s = self.said
        if s is None or s.quiet is not None:
            return
        s.quiet, s.done = self.clock() - PAUSE, done
        if s.failed:
            self._listen(s)                               # the link broke while they talked: read the whole thing now
        if s.hear is not None:
            s.hear.finish()

    def _text(self, hear, text: str | None, final: bool) -> None:
        s = self.said
        if s is None or hear is None or hear not in (s.hear, s.before):
            return
        if hear is s.before:                              # "No." and they went straight on: that is enough to stop for them
            if text:
                self._cutting(s, text)
            return
        if text is None:                                  # the link broke. Their words are still here: send them again
            s.failed, s.tries = True, s.tries + 1
            if s.quiet is not None:
                if s.tries < RETRIES:
                    self._listen(s)
                    s.hear.finish()
                else:
                    s.final = True
            return
        s.final = final
        if text:
            s.text = text
        elif final:
            s.text = ""
            from . import nearness                        # numpy, which only /voice needs
            if s.quiet is not None and not s.again and (nearness.level(bytes(s.audio)) or -99) > nearness.FIRST:
                s.again, s.final = True, False            # that was somebody talking, and no word came back: read it once more
                self._listen(s)
                s.hear.finish()
        if not s.text:
            return
        if self._cutting(s, s.text):
            self.audio = bytes(s.audio)
            self.host.caption(s.text, False)
            if final and (paused := getattr(self.host, "paused", None)):
                paused(s.text)                            # they stopped: it may be all of it, tick() decides that

    def _cutting(self, s: Said, text: str) -> bool:
        """Real words while it talks stop it. False: these don't count (its own voice, or just "yeah")."""
        if s.over and not s.cut and self.host.speaking():
            if is_nod(text):
                self.host.duck(False)                     # only a nod: back to full voice now, not after the pause
                return False
            if is_echo(text, self.host.saying()) or self._own_word(text) or len(plain(text)) < 2:
                return False
            s.cut = True
            self.host.cut()
        return True

    def _own_word(self, text: str) -> bool:
        """One word, and it is one being said: more likely its own voice than them. "Stop" and the like still count."""
        said = plain(text)
        return (len(said.split()) == 1 and said in plain(self.host.saying()).split()
                and not (HUSH.match(said) or QUIT.match(said)))

    def tick(self) -> None:
        s, now = self.said, self.clock()
        if s is None:
            return
        if not s.over and self.host.speaking():           # it began while they were already talking: make way
            s.over = True
            self.host.duck(True)
            if s.text:
                self._cutting(s, s.text)
        if s.quiet is None:
            if len(s.audio) > MAX_TALK * BYTES_S:
                self._stop()
            return
        quiet = now - s.quiet
        whole = getattr(self.host, "whole", None)
        keyed = getattr(self.host, "keyed", None)
        if s.final and (not s.text or (quiet >= KEYED and keyed and keyed(s.text)) or quiet >= patience(s.text, s.done, bool(
                whole and TRAILS.search(s.text.strip()) and whole(s.text)))):
            self._decide(s)
        elif not s.final and quiet > FINAL_WAIT * max(1, s.tries):
            self._decide(s)

    # -- what to do -------------------------------------------------------------------------------------------------
    def _decide(self, s: Said) -> None:
        try:
            self._act(s)
        finally:
            self.host.decided()

    def _act(self, s: Said) -> None:
        self.said = None
        self.audio = bytes(s.audio)
        for x in (s.hear, s.before):
            if x is not None:
                x.cancel()
        h, t, said = self.host, s.text, plain(s.text)
        h.hearing(False)
        speaking, working = h.speaking(), h.working()
        okay = getattr(h, "okay_up", None)             # a card waits for their okay: "no" and "yeah do it" both went nowhere
        asking = h.asking() or bool(okay and okay())   # their "yes" over our "Yes or no?" was taken for our own voice
        if not said or (s.over and not s.cut and (is_echo(t, h.saying()) or (not asking and self._own_word(t)))):
            h.duck(False)
            return
        meant = getattr(h, "answers", None)           # "cancel" to a window that asks: its button, not us
        if okay and okay() and not HUSH.match(said):
            h.cut()
            h.caption(t, True)
            h.at_okay(t)
            return
        stops = getattr(h, "stops", None)
        # "pause" with music on is the music, also while we are saying something. "Stop" then is us (exam 4)
        running = not working and (not speaking and not s.cut or said.startswith("pause")) and bool(stops and stops(t))
        if not running and QUIT.match(said) and (speaking or working or not (meant and meant(t))):
            h.cut()
            if working:
                h.quit_task()
            return
        if not running and HUSH.match(said):
            was = speaking or s.cut
            h.cut()
            if working and not was and said.split()[-1] == "stop":
                h.quit_task()                              # nothing is being said, so "stop" means the work
            return
        # "yes" to a question card is the answer, though the task that asked is still running
        if is_nod(t) and (speaking or (not asking and not getattr(h, "awaits", lambda: False)() and (working or h.waiting() or (s.over and not s.cut)))):
            h.duck(False)
            return
        if speaking:
            h.cut()
        h.caption(t, True)
        if working and STATUS.search(said) and len(said.split()) <= 8:
            h.status(t)
            return
        h.send(t)
