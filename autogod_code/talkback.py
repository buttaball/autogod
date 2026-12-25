"""Talk back for the open-mic /voice: says an answer while it is still being written.

Cutter turns the model's text, as it streams, into sentences worth hearing. Talkback fetches each one from Pocket and
plays it through the voice process (voiceio.py) as the audio arrives, so the first words come out about when the first
sentence is written, not when the whole answer is. It knows exactly which word is coming out of the speaker, for the
captions and for "what did they hear before they cut in".

Same face as speak.Speaker (say, step, stop, speaking, level_now), so the orb and the app use either.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import queue
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

from . import config, speak

log = logging.getLogger("autogod.talkback")

RATE = 24000
MAX_SENTENCES, MAX_CHARS = 2, speak.VOICE_SAY_CHARS     # per reply: the user said it talked too much (speak.gist)
SEC_PER_WEIGHT = 0.19      # how long a syllable takes, until the sentence's real length is known
END = re.compile(r"(?<=[.!?])[\"')\]]*\s+|\n+")
SHORT = re.compile(r"(?:^|\s)(?:e\.g|i\.e|vs|etc|mr|mrs|ms|dr|st|no|approx)\.$", re.I)
UNITS = {"gb": "gigabytes", "mb": "megabytes", "kb": "kilobytes", "tb": "terabytes", "ms": "milliseconds",
         "ghz": "gigahertz", "mhz": "megahertz", "tok/s": "tokens per second", "gb/s": "gigabytes per second",
         "mb/s": "megabytes per second"}


def spoken(t: str) -> str:
    """Written shorthand as a person would say it: units, ~, arrows, file paths, snake_case."""
    t = re.sub(r"(?<!\w)(?:~|/)?(?:/?[\w.\-]+/){2,}([\w.\-]+)", r"\1", t)              # a path: just the file
    t = re.sub(r"(?<=\w)~(?=\d)", " tilde ", t)                                       # HEAD~1
    t = re.sub(r"~\s*(?=\d)", "about ", t)
    t = re.sub(r"(\d)\s*(tok/s|GB/s|MB/s|GB|MB|KB|TB|ms|GHz|MHz)\b", lambda m: f"{m[1]} {UNITS[m[2].lower()]}", t)
    t = re.sub(r"\s*(?:->|→|=>)\s*", " to ", t)
    t = re.sub(r"(?<=\d)\s*[–-]\s*(?=\d)", " to ", t) if re.search(r"\d\s*[–-]\s*\d+\s*[a-z%]", t) else t
    t = re.sub(r"\s+[\u2012-\u2015]\s+|[\u2014\u2015]", ", ", t)
    t = re.sub(r"(?<=\w)_(?=\w)", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]", "", t)
    return " ".join(t.split())


class Cutter:
    """Streaming text in, whole spoken sentences out. Code and tables are never said. Pure."""

    def __init__(self, sentences: int = MAX_SENTENCES, chars: int = MAX_CHARS):
        self.max_n, self.max_c = sentences, chars
        self.buf, self.code = "", False
        self.n = self.c = 0
        self.more = False          # something was left out

    def feed(self, d: str) -> list[str]:
        self.buf += d
        out: list[str] = []
        while True:
            fence = self.buf.find("```")
            if self.code:
                if fence < 0:
                    self.buf = self.buf[-2:]
                    return out
                self.buf, self.code = self.buf[fence + 3:], False
                continue
            head = self.buf if fence < 0 else self.buf[:fence]
            at = 0
            for m in END.finditer(head):
                if SHORT.search(head[at:m.start()]):
                    continue
                self._take(head[at:m.start()], out)
                at = m.end()
            if fence < 0:
                self.buf = self.buf[at:]
                return out
            self._take(head[at:], out)
            self.buf, self.code, self.more = self.buf[fence + 3:], True, True

    def finish(self) -> list[str]:
        out: list[str] = []
        if not self.code:
            self._take(self.buf, out)
        self.buf = ""
        return out

    def _take(self, raw: str, out: list[str]) -> None:
        if raw.strip().startswith("|"):
            self.more = True
            return
        t = spoken(speak.clean(re.sub(r"https?://\S+", "a link", raw)))
        if not re.search(r"\w", t):
            return
        if self.n >= self.max_n or (self.n and self.c + len(t) > self.max_c):
            self.more = True
            return
        self.n, self.c = self.n + 1, self.c + len(t)
        out.append(t[: self.max_c])


REST = 3.0             # seconds of quiet before a line is made ready
CLIPS, CLIP_CHARS = 250, 60      # short lines kept as sound (about 70 kB each)
LOUD = 60               # sample level (rms of 10 ms) where a voice starts
LEAD_FIRST, LEAD_NEXT = 0.02, 0.18      # seconds of quiet kept before the first sentence, and between sentences


class _Lead:
    """Pocket starts every clip with 0.3 to 0.5 s of silence. That is dead air before each answer and a stall between
    sentences, so only a little of it is kept. feed() gives back what to play."""

    def __init__(self, keep: float):
        self.keep, self.held, self.over = int(keep * RATE), np.zeros(0, "<i2"), False

    def feed(self, pcm: bytes) -> bytes:
        if self.over:
            return pcm
        x = self.held = np.concatenate([self.held, np.frombuffer(pcm, "<i2")])
        k = len(x) // 240
        loud = np.flatnonzero(np.sqrt(np.mean(np.square(x[: k * 240].reshape(k, 240).astype(np.float32)), axis=1)) > LOUD) if k else []
        if not len(loud):
            return b""
        self.over, self.held = True, x[:0]
        return x[max(0, int(loud[0]) * 240 - self.keep):].tobytes()


class _Line:
    """One sentence: its words, and where its audio sits in the utterance (samples)."""

    def __init__(self, text: str):
        self.text, self.start, self.size, self.whole = text, 0, 0, False

    def word_at(self, played: int) -> int:
        secs = self.size / RATE if self.whole else max(self.size / RATE, SEC_PER_WEIGHT * sum(
            speak._weight(w) for w in self.text.split()))
        at, k = (played - self.start) / RATE, -1
        for i, t in enumerate(speak.word_times(self.text, secs)):
            if t <= at:
                k = i
        return k


class Talkback:
    def __init__(self, url: str, voice: str, io, on_word=None, on_done=None, timeout: float = 10.0):
        self.url, self.voice, self.io, self.timeout = url, voice, io, timeout
        self.on_word, self.on_done = on_word, on_done
        self.lock = threading.RLock()
        self.n = 0                      # the utterance: a cut or a new answer makes every older sentence stale
        self.lines: list[_Line] = []
        self.before = ""                # the breath before this one: its echo can still be on the way
        self.on_fail = None             # called with the reason when a sentence got no sound at all
        self.jobs: queue.Queue = queue.Queue()
        self.waiting = 0                # sentences not fetched yet
        self.played = self.left = 0
        self.fresh = False              # audio went out that the voice process has not reported on yet
        self.level = 0.0
        self.said: tuple = ("", -1)
        self.quiet_since = 0.0
        self.last_error = ""
        self.underruns = 0
        self.conn: http.client.HTTPConnection | None = None
        self.dead = False
        self.clips: OrderedDict = OrderedDict()         # short lines as they sounded: said again, they start at once
        threading.Thread(target=self._fetch_loop, daemon=True, name="talkback").start()

    # -- what to say --------------------------------------------------------------------------------------------------
    @property
    def speaking(self) -> bool:
        return bool(self.waiting or self.left or self.fresh)

    def add(self, sentence: str) -> None:
        """One more sentence, after whatever is being said."""
        if not sentence or self.dead:
            return
        with self.lock:
            if not self.speaking:                          # a new breath: positions start over
                self.n += 1
                self.before = " ".join(ln.text for ln in self.lines) if time.monotonic() - self.quiet_since < 4 else ""
                self.lines, self.played, self.said = [], 0, ("", -1)
                self.io.new(self.n)
            line = _Line(sentence)
            self.lines.append(line)
            self.waiting += 1
            self.jobs.put((self.n, line))

    def say(self, text: str) -> bool:
        c = Cutter()
        parts = c.feed(text) + c.finish()
        if not parts:
            return False
        self.stop()
        for x in parts:
            self.add(x)
        return True

    def step(self, text: str) -> bool:
        """A word while it works: only when nothing is being said, so it never piles up."""
        t = spoken(speak.clean(text, max_chars=200))
        if not t or self.speaking:
            return False
        self.add(t)
        return True

    def stop(self) -> None:
        with self.lock:
            was = self.speaking
            self.n += 1
            self.waiting = self.left = 0
            self.fresh = False
            if was:
                self.io.cut()
        if was:
            c = self.conn
            if c is not None and c.sock is not None:       # Pocket stops making the rest when we hang up
                try:
                    c.sock.shutdown(2)
                except OSError:
                    pass
            self._quiet()

    def close(self) -> None:
        self.stop()
        self.dead = True
        self.jobs.put(None)

    def heard(self) -> str:
        """The words that have come out of the speaker in this breath."""
        with self.lock:
            out = []
            for ln in self.lines:
                k = ln.word_at(self.played) if ln.size else -1
                out += ln.text.split()[: k + 1]
            return " ".join(out)

    def recent(self) -> str:
        """Everything said or about to be, this breath and the one just ended: what an echo could contain."""
        with self.lock:
            return " ".join(filter(None, [self.before, *(ln.text for ln in self.lines)]))

    def unheard(self) -> str:
        """The words of this breath that have not come out yet."""
        with self.lock:
            every = " ".join(ln.text for ln in self.lines).split()
            return " ".join(every[len(self.heard().split()):])

    def level_now(self) -> float:
        return self.level

    # -- the sound ----------------------------------------------------------------------------------------------------
    def report(self, r: dict) -> None:
        """The voice process says where the speaker is (every 40 ms)."""
        done = False
        with self.lock:
            self.level = float(r.get("out") or 0.0)
            if r.get("n") != self.n:
                return
            was = self.speaking
            self.played, self.left = int(r["played"]), int(r["left"])
            if self.played or self.left:
                self.fresh = False
            word = None
            for ln in self.lines:
                if ln.size and self.played >= ln.start:
                    k = ln.word_at(self.played)
                    if k >= 0:
                        word = (ln.text, k)
            if word and word != self.said and self.on_word is not None:
                self.said = word
            else:
                word = None
            done = was and not self.speaking
        if word:
            self.on_word(*word)
        if done:
            self._quiet()

    def _quiet(self) -> None:
        self.quiet_since = time.monotonic()
        if self.on_done is not None:
            self.on_done()

    def _open(self) -> http.client.HTTPConnection:
        if self.conn is None:
            u = urlsplit(self.url)
            self.conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=self.timeout)
            self.conn.connect()
        return self.conn

    def _drop(self) -> None:
        c, self.conn = self.conn, None
        if c is not None:
            c.close()

    def _fetch_loop(self) -> None:
        try:
            self._open()                                    # the trip to saturn is paid before they talk
        except OSError:
            self._drop()
        while (job := self.jobs.get()) is not None:
            n, line = job
            if n != self.n:
                continue
            for last in (False, True):                      # an idle connection may have been closed: once more
                try:
                    self._fetch(n, line)
                    self.last_error = ""
                    break
                except (OSError, http.client.HTTPException) as e:
                    self._drop()
                    if n != self.n:
                        break
                    if last or line.size:
                        self.last_error = f"{type(e).__name__}: {e}"
                        log.info("talk back failed: %s", self.last_error)
                        if self.on_fail is not None:
                            self.on_fail(self.last_error)
                        break
            done = False
            with self.lock:
                if n == self.n:
                    line.whole = True
                    self.waiting = max(0, self.waiting - 1)
                    done = not self.speaking
            if done:
                self._quiet()

    def _clip(self, text: str) -> Path:
        return config.HOME / "voice" / "lines" / (hashlib.sha1(f"{self.url} {self.voice} {text}".encode()).hexdigest()[:20] + ".pcm")

    def learn(self, lines: list[str]) -> None:
        """Get the sound of these ready in the background: "On it." took 0.4 s to start, after every sentence of theirs
Kept on disk, so it is made once. Making all 141 at every start held the voice up for two minutes, so
        now one is made only when it has said nothing for a while."""
        def run():
            u = urlsplit(self.url)
            for x in dict.fromkeys(spoken(speak.clean(x, max_chars=200)) for x in lines):
                if self._clip(x).exists():
                    continue                             # read when it is said
                while not self.dead and (self.speaking or time.monotonic() - self.quiet_since < REST):
                    time.sleep(0.3)
                if self.dead or not u.hostname:
                    return
                try:
                    c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=self.timeout)
                    c.request("POST", u.path, json.dumps({"input": x, "voice": self.voice, "response_format": "pcm"}).encode(),
                              {"Content-Type": "application/json"})
                    r = c.getresponse()
                    pcm = r.read() if r.status == 200 else b""
                    c.close()
                except (OSError, http.client.HTTPException) as e:
                    log.info("lines not made ready: %s", type(e).__name__)
                    return
                if self._keep(x, pcm):
                    try:
                        self._clip(x).parent.mkdir(parents=True, exist_ok=True)
                        whole = self._clip(x).with_suffix(f".{os.getpid()}")
                        whole.write_bytes(pcm)
                        whole.replace(self._clip(x))
                    except OSError:
                        pass                                 # it still has it for this session
                time.sleep(0.5)
        threading.Thread(target=run, daemon=True, name="talkback-learn").start()

    def _keep(self, text: str, pcm: bytes) -> bool:
        if ok := len(text) <= CLIP_CHARS and len(pcm) > RATE // 4:
            self.clips[text] = pcm
            self.clips.move_to_end(text)
            while len(self.clips) > CLIPS:
                self.clips.popitem(last=False)
        return ok

    def _fetch(self, n: int, line: _Line) -> None:
        pcm = self.clips.get(line.text)
        if pcm is None and len(line.text) <= CLIP_CHARS:
            try:
                pcm = self._clip(line.text).read_bytes()
            except OSError:
                pass
        if pcm is not None:
            d = _Lead(LEAD_FIRST if self.lines and line is self.lines[0] else LEAD_NEXT).feed(pcm[: len(pcm) // 2 * 2])
            with self.lock:
                if n == self.n and d:
                    line.start, line.size, self.fresh = sum(x.size for x in self.lines if x is not line), len(d) // 2, True
                    self.io.play(d)
            return
        body, whole = json.dumps({"input": line.text, "voice": self.voice, "response_format": "pcm"}).encode(), []
        c = self._open()
        c.request("POST", urlsplit(self.url).path, body, {"Content-Type": "application/json"})
        r = c.getresponse()
        if r.status != 200:
            r.read()
            raise http.client.HTTPException(f"speech server said {r.status}")
        odd, lead = b"", _Lead(LEAD_FIRST if self.lines and line is self.lines[0] else LEAD_NEXT)
        while d := r.read1(4800):
            whole.append(d)
            d = odd + d
            odd = d[len(d) // 2 * 2:]
            d = lead.feed(d[: len(d) // 2 * 2])
            if not d:
                continue
            with self.lock:
                if n != self.n:
                    self._drop()
                    return
                if not line.size:
                    line.start = sum(x.size for x in self.lines if x is not line)
                line.size += len(d) // 2
                self.fresh = True
                self.io.play(d)
        self._keep(line.text, b"".join(whole))
