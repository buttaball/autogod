"""The /voice sound card process: the mic, the speaker, echo cancelling and speech detection, away from the terminal.

Drawing the screen can hold Python for 30 ms at a time. In one process that meant a 0.4 s speaker buffer, so the voice
could not go quiet or get softer until 0.4 s after it was told to. Here nothing else runs, so the buffer is small, and
the echo canceller (ears.py) gets the exact samples and moment each block leaves the speaker. If PortAudio crashes it
takes this process with it, not the chat.

    python -m autogod_code.voiceio '{"mic": "", "speaker": ""}'        started by VoiceIO; ends when its stdin closes

Frames both ways: 1 byte kind, 4 bytes length (big endian), then the bytes. Never logs or stores audio or words.
  to it:    N new utterance (its number)   P speech to play, s16le 24 kHz mono   X cut   D duck (b"1" / b"0")
  from it:  R ready   A cleaned mic frame, s16le 16 kHz   S speech started (the moments before it)   T speech paused
            (json {"done": how sure the turn is over, or null})   L json levels {"mic", "out", "n", "played", "left"}
            E a problem, in words
"""
from __future__ import annotations

import collections
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time

import numpy as np

log = logging.getLogger("autogod.voiceio")

RATE_OUT = 24000
BLOCK = 240            # 10 ms per speaker block
OUT_LATENCY = 0.06     # seconds the speaker holds
IN_LATENCY = 0.04      # seconds the mic holds
STOP_MS = 170          # a pause this long ends a stretch of speech (convo.PAUSE); convo decides if the turn is over
RAMP = 0.045           # seconds a change of volume takes: a cut is a quick fade, never a click
DUCK = 0.22            # how loud it keeps talking while they may be cutting in
REPORT = 0.04          # seconds between level reports
STALL = 5.0            # seconds without the sound card asking for or handing over sound: it is gone
HEAD = struct.Struct(">cI")


class Player:
    """What the speaker plays next, sample by sample. Pure: render(n) gives the next n samples."""

    def __init__(self):
        self.q: collections.deque = collections.deque()
        self.lock = threading.Lock()
        self.n = 0                 # the utterance playing
        self.played = 0            # samples of it that went out
        self.left = 0              # samples still waiting
        self.gain, self.want = 1.0, 1.0
        self.cutting = False
        self.next_n: int | None = None      # an utterance that starts once the fade is over
        self.held: list = []                # its speech, come in during the fade

    def new(self, n: int) -> None:
        with self.lock:
            if self.left:
                self.cutting, self.want, self.next_n, self.held = True, 0.0, n, []
            else:
                self._reset(n)

    def _reset(self, n: int) -> None:
        self.q.clear()
        self.n, self.played, self.left = n, 0, 0
        self.cutting, self.next_n, self.gain, self.want = False, None, 1.0, 1.0
        held, self.held = self.held, []
        for x in held:
            self.q.append(x)
            self.left += len(x)

    def play(self, pcm: bytes) -> None:
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], "<i2").astype(np.float32)
        if not len(x):
            return
        with self.lock:
            if self.next_n is not None:
                self.held.append(x)
            elif not self.cutting:
                self.q.append(x)
                self.left += len(x)

    def cut(self) -> None:
        with self.lock:
            self.next_n, self.held = None, []
            if self.left:
                self.cutting, self.want = True, 0.0

    def duck(self, on: bool) -> None:
        with self.lock:
            if not self.cutting:
                self.want = DUCK if on else 1.0

    def render(self, n: int) -> np.ndarray:
        with self.lock:
            out, at = np.zeros(n, np.float32), 0
            while at < n and self.q:
                x = self.q[0]
                k = min(len(x), n - at)
                out[at:at + k] = x[:k]
                at += k
                if k == len(x):
                    self.q.popleft()
                else:
                    self.q[0] = x[k:]
            self.played += at
            self.left -= at
            if self.gain != self.want or self.gain != 1.0:
                step = 1.0 / (RAMP * RATE_OUT)
                way = np.arange(1, n + 1, dtype=np.float32) * step
                g = np.maximum(self.gain - way, self.want) if self.want < self.gain else np.minimum(self.gain + way, self.want)
                out *= g
                self.gain = float(g[-1])
            if self.cutting and (self.gain <= 0.0 or not self.q):
                self._reset(self.next_n if self.next_n is not None else self.n)
            return out


class _Turn:
    """The sound of their turn so far, and how finished it seems (turnend.py). None until the model is in."""
    GAP = 2.2          # seconds: longer than convo.PATIENT, so what comes after is a new turn
    KEEP = 16000 * 2 * 9

    def __init__(self):
        self.audio, self.stopped, self.model = bytearray(), 0.0, None
        threading.Thread(target=self._load, daemon=True).start()

    def add(self, f: bytes) -> None:
        """Only the last KEEP is ever used: a quiet hour must not pile up in memory (115 MB of mic an hour)."""
        self.audio += f
        if len(self.audio) > 2 * self.KEEP:
            del self.audio[:-self.KEEP]

    def _load(self) -> None:
        try:
            from .turnend import TurnEnd
            self.model = TurnEnd()
        except Exception as e:                      # no package or no download: convo goes by the words instead
            log.info("no turn model: %s: %s", type(e).__name__, e)

    def start(self, pre: bytes) -> None:
        if time.monotonic() - self.stopped > self.GAP:
            self.audio = bytearray(pre)

    def done(self) -> float | None:
        self.stopped = time.monotonic()
        del self.audio[:-self.KEEP]
        try:
            return round(self.model.done(bytes(self.audio)), 3) if self.model else None
        except Exception:
            return None


def _device(d: str):
    return {"device": int(d) if d.isdigit() else d} if d else {}


def _no_dumps(value: str = "0") -> str | None:
    """A crash report must not carry what the mic heard: Linux leaves this process's memory out of it. Returns the
    setting it had, to put back (None where there is no such thing, like Windows)."""
    try:
        with open("/proc/self/coredump_filter") as f:
            was = f.read().strip()
        with open("/proc/self/coredump_filter", "w") as f:
            f.write(value)
        return was
    except OSError:
        return None


def child(cfg: dict) -> int:
    """The process itself."""
    _no_dumps()
    out_lock = threading.Lock()
    pipe = sys.stdout.buffer

    def send(kind: bytes, data: bytes = b"") -> None:
        with out_lock:
            try:
                pipe.write(HEAD.pack(kind, len(data)) + data)
                pipe.flush()
            except (OSError, ValueError):
                pass

    player, mic = Player(), [0.0]
    try:
        import sounddevice as sd

        from .ears import Ears
        from .meter import level
        ears = Ears(device=str(cfg.get("mic") or ""), stop_ms=STOP_MS, latency=IN_LATENCY)
        turn = _Turn()

        def start(pre: bytes) -> None:
            turn.start(pre)
            send(b"S", pre)

        def audio(f: bytes) -> None:
            turn.add(f)
            send(b"A", f)
        ears.on_audio, ears.on_start = audio, start
        ears.on_stop = lambda *a: send(b"T", json.dumps({"done": turn.done()}).encode())

        def heard(v: float) -> None:
            mic[0] = max(mic[0], v)
        ears.on_level = heard
        loud, asked = [0.0], [0.0]

        def fill(data, frames, when, status):
            x = np.clip(player.render(frames), -32768, 32767).astype("<i2").tobytes()
            data[:] = x
            asked[0] = time.monotonic()
            wait = when.outputBufferDacTime - when.currentTime
            if not 0 <= wait < 1:
                wait = OUT_LATENCY
            ears.far(x, RATE_OUT, time.monotonic() + wait)
            loud[0] = max(loud[0], level(x))
        out = sd.RawOutputStream(samplerate=RATE_OUT, channels=1, dtype="int16", blocksize=BLOCK, latency=OUT_LATENCY,
                                 callback=fill, **_device(str(cfg.get("speaker") or "")))
        ears.start()
        out.start()
        asked[0] = ears.got_at = time.monotonic()
    except Exception as e:
        send(b"E", f"{type(e).__name__}: {e}".encode())
        return 1
    send(b"R")
    over = threading.Event()

    def report() -> None:
        lag = int(float(out.latency or 0) * RATE_OUT)
        while not over.wait(REPORT):
            # unplugged or wedged: the callbacks just stop, and it would sit there looking like it is listening
            if time.monotonic() - min(asked[0], ears.got_at) > STALL:
                send(b"E", b"the sound card stopped answering")
                os._exit(1)
            m, mic[0] = mic[0], 0.0
            o, loud[0] = loud[0], 0.0
            with player.lock:
                n, played, left = player.n, player.played, player.left
            send(b"L", json.dumps({"mic": round(m, 3), "out": round(o, 3), "n": n, "played": max(0, played - lag) if left else played,
                                   "left": left}).encode())
    threading.Thread(target=report, daemon=True).start()
    try:
        for kind, data in frames(sys.stdin.buffer):
            if kind == b"P":
                player.play(data)
            elif kind == b"N":
                player.new(int(data))
            elif kind == b"X":
                player.cut()
            elif kind == b"D":
                player.duck(data == b"1")
    finally:
        over.set()
        for close in (out.abort, out.close, ears.stop):
            try:
                close()
            except Exception:
                pass
    return 0


def frames(f):
    """Frames off a pipe until it closes."""
    while True:
        head = f.read(HEAD.size)
        if len(head) < HEAD.size:
            return
        kind, n = HEAD.unpack(head)
        data = f.read(n) if n else b""
        if len(data) < n:
            return
        yield kind, data


class VoiceIO:
    """The app's end. on(kind, data) is called from the reader thread; on_dead(why) once if the process goes away."""

    def __init__(self, mic: str = "", speaker: str = "", on=lambda kind, data: None, on_dead=lambda why: None,
                 cmd: list | None = None):
        self.cmd = cmd or [sys.executable, "-m", "autogod_code.voiceio", json.dumps({"mic": mic, "speaker": speaker})]
        self.on, self.on_dead = on, on_dead
        self.p: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.closing = False
        self.why = ""

    def start(self) -> None:
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform.startswith("win") else {}
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
        threading.Thread(target=self._read, daemon=True, name="voice-io").start()

    def _read(self) -> None:
        for kind, data in frames(self.p.stdout):
            if kind == b"E":
                self.why = data.decode("utf-8", "replace")
                continue
            try:
                self.on(kind, data)
            except Exception as e:
                log.warning("voice event failed: %s: %s", type(e).__name__, e)
        if not self.closing:
            self.on_dead(self.why or "the voice process stopped")

    def _send(self, kind: bytes, data: bytes = b"") -> None:
        with self.lock:
            try:
                self.p.stdin.write(HEAD.pack(kind, len(data)) + data)
                self.p.stdin.flush()
            except (OSError, ValueError, AttributeError):
                pass

    def new(self, n: int) -> None:
        self._send(b"N", str(n).encode())

    def play(self, pcm: bytes) -> None:
        self._send(b"P", pcm)

    def cut(self) -> None:
        self._send(b"X")

    def duck(self, on: bool) -> None:
        self._send(b"D", b"1" if on else b"0")

    def close(self) -> None:
        self.closing = True
        p = self.p
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass

        def reap() -> None:
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        threading.Thread(target=reap, daemon=True).start()


if __name__ == "__main__":
    code = child(json.loads(sys.argv[1]) if len(sys.argv) > 1 else {})
    os._exit(code)      # not a normal exit: that aborts if the turn model is still loading on its thread
