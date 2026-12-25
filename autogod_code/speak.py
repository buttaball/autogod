"""Talk back: read each finished answer out loud through a Kokoro-style speech server (OpenAI shape:
POST {url} JSON {"input", "voice", "response_format": "pcm"} -> s16le 24 kHz mono, streamed sentence by sentence).

Off unless config `speak_url` is set. Made for a screen nobody sits at (the rack screen): you ask out loud, it
answers out loud. Code blocks, tables and links are not read; it says they are on the screen. A new turn, the mic
opening, or Esc stops it mid-sentence.

    python -m autogod_code.speak "text"      say it with the config's server (exit 1 when it can't)
"""
from __future__ import annotations

import collections
import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("autogod.speak")

RATE = 24000
MAX_CHARS = 1200        # past this it stops and says the rest is on the screen
CHUNK = 4800            # bytes per read = 0.1 s of audio
BUFFER = 0.4            # seconds the speaker holds. The default (35 ms on the rack) ran dry whenever the UI
                        # held Python for a moment, and the HDMI speaker then dropped a whole word.
SILENCE = b"\0" * CHUNK  # fed while the next sentence is still coming, so the speaker never runs dry
KOKORO_PORT = 11472     # a server's Kokoro (kokoro-tts.service, on the 1660): what speak_url pointed at before Pocket
POCKET_PORT = 11474     # a server's Pocket TTS (pocket-tts.service): Kyutai's 100M voice on the CPU, same API as Kokoro;
                        # "deadass better than Kokoro", first audio ~0.1 s, keeps voice off the GPUs
VOICE_MODE_VOICE = "michael"     # /voice with no speak_voice: the user picked Michael of 27 Pocket voices


def own_installed() -> bool:
    from . import voice
    env = voice.venv_python().parent.parent
    return any(env.glob("lib/python*/site-packages/pocket_tts")) or (env / "Lib/site-packages/pocket_tts").is_dir()


def own_start(url: str) -> bool:
    """Start this machine's own voice when url is its address and nobody answers there yet. It loads in a few seconds,
    outlives the app, and quits after an idle half hour. True when it was started."""
    import socket

    from . import voice
    if url != f"http://127.0.0.1:{POCKET_PORT}/v1/audio/speech" or not own_installed():
        return False
    try:
        socket.create_connection(("127.0.0.1", POCKET_PORT), 0.3).close()
        return False
    except OSError:
        voice.spawn_detached([str(voice.venv_pythonw()), str(Path(__file__).with_name("tts_pocket.py")), str(POCKET_PORT)],
                             "tts.log")
        return True


def beside(server: str) -> str:
    """The Pocket TTS on the same host as a host:port speech server, for /voice when speak_url is empty. With a
    socket path or no server: this machine's own one (tts_pocket.py) if `autogod setup voice` put it here, else ''."""
    server = str(server or "").strip()
    if not server or server.startswith("/") or ":" not in server:
        return f"http://127.0.0.1:{POCKET_PORT}/v1/audio/speech" if own_installed() else ""
    host = server.rpartition(":")[0]
    return f"http://{host}:{POCKET_PORT}/v1/audio/speech" if host else ""


def clean(text: str, max_chars: int = MAX_CHARS) -> str:
    """The words worth hearing: no code, no markdown marks, no links, no tables. '' when nothing is left."""
    t = str(text or "")
    t = re.sub(r"<think>.*?</think>", " ", t, flags=re.S)
    code = bool(re.search(r"```", t))
    t = re.sub(r"```.*?(```|$)", "\n", t, flags=re.S)                 # fenced code (and an unclosed fence)
    table = bool(re.search(r"^\s*\|.*\|\s*$", t, flags=re.M))
    t = re.sub(r"^\s*\|.*\|\s*$", "", t, flags=re.M)                   # table rows
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)                         # images
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                     # [words](link) -> words
    t = re.sub(r"https?://\S+", "the link on screen", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)                                 # inline code: keep the words
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)                 # headings
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)                      # bullets
    t = re.sub(r"^\s*>\s?", "", t, flags=re.M)                          # quotes
    t = re.sub(r"(\*\*|__|\*|~~)", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    lines = [ln.strip() for ln in t.splitlines()]
    out = []
    for ln in lines:
        if ln:
            out.append(ln if ln[-1] in ".!?:;," else ln + ".")
    t = " ".join(out).strip()
    if len(t) > max_chars:
        cut = t[:max_chars]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        t = (cut[:end + 1] if end > max_chars // 3 else cut) + " The rest is on the screen."
    elif t and (code or table):
        t += " The details are on the screen."
    elif not t and (code or table):
        t = "It's on the screen."
    return t


def _device(d: str):
    """A config device as sounddevice takes it: a number stays a number, anything else is a (part of a) name."""
    return int(d) if d.strip().isdigit() else d


def sentences(words: str) -> list[str]:
    """clean() text cut into sentences, each one request: its audio length then times its words exactly."""
    return [x for x in re.split(r"(?<=[.!?;:])\s+", words.strip()) if x.strip()]


VOICE_SAY_CHARS = 300   # /voice reads this much of an answer at most: two sentences, then where the rest is
FILLERS = ("Working on it.", "Hmm, one sec.", "Let me check.", "On it.", "Give me a second.", "Okay, looking.",
           "Hmm.", "Checking.")


def gist(text: str, max_chars: int = VOICE_SAY_CHARS, max_sentences: int = 2) -> str:
    """The first sentence or two of an answer, for /voice (it talked too much). The /voice screen
    shows only captions, so a cut answer says where the rest is (it said "on screen" and they couldn't find it)."""
    parts = sentences(clean(text))
    out: list[str] = []
    for x in parts[:max_sentences]:
        if out and len(" ".join(out + [x])) > max_chars:
            break
        out.append(x)
    said = " ".join(out)[:max_chars]
    return said                                # no word on the rest being in the chat: they didn't like hearing it


def _weight(word: str) -> float:
    """How long a word takes to say, roughly: its vowel groups (syllables), plus a pause after , ; : . ! ?"""
    w = max(1, len(re.findall(r"[aeiouy]+", word.lower())))
    if re.search(r"\d", word):
        w += len(re.findall(r"\d", word))            # digits are read one by one or as long numbers
    if word[-1:] in ",;:":
        w += 1
    elif word[-1:] in ".!?":
        w += 1.5
    return w


def word_times(sentence: str, seconds: float) -> list[float]:
    """When each word of `sentence` starts, in seconds from the sentence's start, spread over `seconds` by weight."""
    ws = sentence.split()
    if not ws:
        return []
    weights = [_weight(w) for w in ws]
    total = sum(weights)
    out, at = [], 0.0
    for w in weights:
        out.append(seconds * at / total)
        at += w
    return out


class Speaker:
    """One voice at a time. say() stops whatever is playing and starts now (an answer); step() waits for the
    step that is playing, and only the newest waiting step is kept (steps that went by are not worth hearing late).
    stop() cuts it off now. on_word(sentence, index) fires as each word starts playing (the caption follows it);
    on_done() when it falls quiet. Both are called from the speaking thread."""

    def __init__(self, url: str, voice: str = "", timeout: float = 10.0, device: str = "",
                 on_word=None, on_done=None):
        self.url = url
        self.voice = voice
        self._levels: collections.deque = collections.deque(maxlen=400)   # (when it is heard, loudness): the /voice orb
        self.device = device
        self.timeout = timeout
        self.on_word = on_word
        self.on_done = on_done
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pending: str = ""
        self.last_error = ""
        self.underruns = 0

    @property
    def speaking(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def say(self, text: str) -> bool:
        words = clean(text)
        if not words or not self.url:
            return False
        with self._lock:
            self._pending = ""
            self.stop()
            self._start(words)
        return True

    def step(self, text: str) -> bool:
        """A step in a running turn: said after the one playing (only the newest waits)."""
        words = clean(text, max_chars=200)
        if not words or not self.url:
            return False
        with self._lock:
            if self.speaking and not self._stop.is_set():
                self._pending = words
            else:
                self._start(words)
        return True

    def _start(self, words: str) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(words, self._stop), daemon=True,
                                        name="autogod-speak")
        self._thread.start()

    def stop(self) -> None:
        self._pending = ""
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)
        if self._thread is not t and self._thread:      # a waiting step started after it
            self._thread.join(timeout)

    def _fetch(self, sentence: str) -> bytes:
        body = {"input": sentence, "response_format": "pcm"}
        if self.voice:
            body["voice"] = self.voice
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = r.read()
        return data[:len(data) - len(data) % 2]

    def _run(self, words: str, stop: threading.Event) -> None:
        out = None
        try:
            import sounddevice as sd
            while True:
                out = self._play(sd, words, stop, out)
                with self._lock:
                    words, self._pending = self._pending, ""
                if not words or stop.is_set():
                    break
            self.last_error = ""
        except Exception as e:  # no server, no speaker, no sounddevice: stay quiet, keep the reason
            self.last_error = f"{type(e).__name__}: {e}"
            log.info("speak failed: %s", self.last_error)
        finally:
            if out is not None:
                try:
                    if stop.is_set():
                        out.abort()
                    else:
                        out.stop()
                    out.close()
                except Exception:
                    pass
            if self.on_done is not None:
                try:
                    self.on_done()
                except Exception:
                    pass

    def _write(self, out, b: bytes) -> None:
        self._note_levels(out, b)
        if out.write(b):                 # True = the speaker ran dry before this (a gap you can hear)
            self.underruns += 1
            log.warning("speak: speaker ran dry (%d so far)", self.underruns)

    def _note_levels(self, out, b: bytes) -> None:
        """Remember how loud each 25 ms of this chunk is and when it comes out of the speaker (after what the
        speaker already holds), so the orb moves with what you hear, not what was fetched."""
        try:
            from .meter import level
            ahead = max(0.0, float(getattr(out, "latency", 0.0) or 0.0))
            step = RATE // 40 * 2                       # 25 ms of s16le
            at = time.monotonic() + ahead
            for k in range(0, len(b), step):
                self._levels.append((at + k / 2 / RATE, level(b[k:k + step])))
        except Exception:
            pass

    def level_now(self) -> float:
        """0..1 loudness of what the speaker is playing right now (meter.level scale)."""
        now, v = time.monotonic(), 0.0
        while self._levels and self._levels[0][0] <= now:
            v = self._levels.popleft()[1]
        return v

    def _play(self, sd, words: str, stop: threading.Event, out):
        """Say `words` sentence by sentence (the next one is fetched while this one plays), firing on_word on time."""
        parts = sentences(words)
        got: list = [None] * len(parts)
        ready = [threading.Event() for _ in parts]

        def fetch_all() -> None:
            for i, sent in enumerate(parts):
                if stop.is_set():
                    break
                try:
                    got[i] = self._fetch(sent)
                except Exception as e:
                    got[i] = e
                ready[i].set()
                if isinstance(got[i], Exception):
                    break
            for e in ready:
                e.set()
        threading.Thread(target=fetch_all, daemon=True, name="autogod-speak-fetch").start()

        ends = 0.0                       # when the sentence before this one finishes playing (monotonic clock)
        for i, sent in enumerate(parts):
            while not ready[i].wait(0.05):
                if stop.is_set():
                    return out
                if out is not None and ends - time.monotonic() < 0.15:
                    self._write(out, SILENCE)
                    ends = max(ends, time.monotonic()) + len(SILENCE) / 2 / RATE
            pcm = got[i]
            if stop.is_set() or pcm is None:
                return out
            if isinstance(pcm, Exception):
                raise pcm
            if out is None:
                kw = {"device": _device(self.device)} if self.device else {}
                out = sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16", latency=BUFFER, **kw)
                out.start()
            lat = float(getattr(out, "latency", 0.0) or 0.0)
            secs = len(pcm) / 2 / RATE
            times = word_times(sent, secs)
            begin = max(time.monotonic() + lat, ends)
            ends = begin + secs
            said = -1
            pos = 0

            def tick() -> None:
                nonlocal said
                at = time.monotonic() - begin
                k = said
                while k + 1 < len(times) and times[k + 1] <= at:
                    k += 1
                if k != said and self.on_word is not None:
                    said = k
                    try:
                        self.on_word(sent, k)
                    except Exception:
                        pass
            while pos < len(pcm) and not stop.is_set():
                self._write(out, pcm[pos:pos + CHUNK])
                pos += CHUNK
                tick()
            if i == len(parts) - 1:          # the last one: follow the words to the end of what is buffered
                while not stop.is_set() and time.monotonic() < ends:
                    tick()
                    time.sleep(0.03)
                tick()
        return out


def main(argv: list[str]) -> int:
    from .config import load
    cfg = load()
    if not cfg.speak_url:
        print("speak_url is not set in config.yaml")
        return 1
    sp = Speaker(cfg.speak_url, cfg.speak_voice, device=cfg.speaker_device)
    if not sp.say(" ".join(argv) or "AUTOGOD can talk."):
        print("nothing to say")
        return 1
    sp.wait()
    if sp.last_error:
        print(sp.last_error)
        return 1
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
