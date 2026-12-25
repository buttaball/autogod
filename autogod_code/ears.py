"""Ears for voice mode: one mic that stays open the whole session, also while the app is talking, so you can talk over
it. The app hands over what the speaker plays (far), that sound is taken out of the mic, and speech is picked up in
what is left.

    ears = Ears(on_audio=..., on_start=..., on_stop=..., on_level=...)
    ears.start()                              # opens the mic
    ears.far(pcm_s16le, 24000, at)            # what the speaker plays, at = time.monotonic() when it is HEARD
    ears.far_cut(time.monotonic())            # playback was cut: nothing after this moment was heard
    ears.stop()

Two echo cancellers run side by side, because each is good at one thing:
  * WebRTC's (livekit) removes nearly all of the app's voice, but also chews up yours while both talk. It is used to
    DETECT speech.
  * a small linear canceller here (numpy) leaves your voice whole, but leaves a faint trace of the app's. It is the
    AUDIO handed on, so speech-to-text gets your words, and it also catches quiet talkers over a loud speaker.
Both get the reference lined up by a delay finder, so `at` only has to be roughly right (it copes with echo from
300 ms before `at` to 400 ms after).

HOW TO FEED far() (it decides how well this works):
  * keep ONE speaker stream open for the voice session and hand over EVERYTHING written to it, the silence too, in
    order, just before writing it. Then only the first `at` matters. Sending each sentence on its own instead, each
    with its own `at` a few ms off, makes the linear canceller relearn every time (about 6 dB of echo removed
    instead of 15-20).
  * `at` = when its first sample is HEARD: time.monotonic() plus what is still queued in the speaker.
  * call it before the sound is heard, or there is nothing to take out. To stop talking, far_cut(now) and go on
    writing (and handing over) silence.
The first second or two of the first thing said are the weakest: the room isn't learned yet.

Callbacks come from the ears' own worker thread (or from feed() when start() was never called), never PortAudio's.
    on_audio(frame)    every cleaned 10 ms frame, s16le 16 kHz mono, in order
    on_start(preroll)  somebody started talking; preroll is the last ~400 ms (or more) up to and including the frame
                       just given to on_audio, so the next on_audio frame follows straight on
    on_stop()          they paused for stop_ms
    on_level(float)    0..1 loudness of the cleaned mic, per frame
"""
from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Any

log = logging.getLogger("autogod.ears")

RATE = 16000
FRAME = 160                 # 10 ms, what WebRTC wants
FRAME_BYTES = FRAME * 2
VAD_CHUNK = 512             # what Silero wants (32 ms)

# the linear canceller: 26 blocks = 260 ms of room, lined up so the echo starts about LEAD into it
PARTS = 26
LEAD = int(0.030 * RATE)
FIRST_OFFSET = -int(0.060 * RATE)        # before the delay is known: covers echo from -60 to +200 ms around `at`
FIND_EVERY = 50             # frames between delay searches (0.5 s)
FIND_WINDOW = 2 * RATE      # mic heard per search
FIND_REACH = RATE // 2      # searched: the echo from 500 ms before `at` to 500 ms after
KEEP = 4 * RATE             # reference and mic kept

# speech detection: (Silero probability, windows of 32 ms in a row)
QUIET_ON = (0.5, 2)
PLAYING_ON = (0.7, 4)       # stricter while the app is talking
SECOND_OPINION = 0.2        # the linear path is only believed if WebRTC hears at least this much
OFF_PROB = 0.35
MAX_PREROLL_MS = 1500
CONVERGED_DB = 8.0          # the linear canceller is trusted once it takes this much off the echo
OVER_LEAK = 3.0             # its residual must be this far (power) above the usual echo trace to count as a person

NEEDS = (("numpy", "numpy (the maths library)"), ("livekit", "livekit (WebRTC echo cancelling)"),
         ("silero_vad_lite", "silero-vad-lite (speech detection)"))


def available() -> str:
    """'' when the packages are there, else plain words saying what is missing."""
    from importlib.util import find_spec
    missing = [words for name, words in (*NEEDS, ("sounddevice", "sounddevice (the mic reader)"))
               if find_spec(name) is None]
    return "not installed: " + ", ".join(missing) if missing else ""


def _power(x) -> float:
    import numpy as np
    return float(np.square(x).sum()) / max(1, len(x))     # not np.dot: its threads spin for ages afterwards


class Resampler:
    """Any rate down (or up) to 16 kHz, chunk by chunk without clicks at the seams."""

    def __init__(self, rate: int):
        import numpy as np
        self.rate = rate
        self.step = rate / RATE
        if rate > RATE:                              # low-pass first, so high tones don't fold down
            n = np.arange(-31, 32)
            fc = 0.45 * RATE / rate
            h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(len(n))
            self.h = h / h.sum()
        else:
            self.h = np.ones(1)
        self.tail = np.zeros(len(self.h) - 1)
        self.last = 0.0
        self.pos = 1.0                               # next output, in samples of [last] + this chunk

    def __call__(self, x):
        import numpy as np
        if self.rate == RATE or not len(x):
            return x
        full = np.concatenate([self.tail, x])
        y = np.convolve(full, self.h, "valid")
        self.tail = full[len(full) - len(self.h) + 1:]
        y = np.concatenate([[self.last], y])
        at = np.arange(self.pos, len(y) - 1 + 1e-9, self.step)
        out = np.interp(at, np.arange(len(y)), y)
        self.pos = (at[-1] + self.step if len(at) else self.pos) - (len(y) - 1)
        self.last = y[-1]
        return out


class Reference:
    """What the speaker plays, on the ears' own sample clock (16 kHz). Silent where nothing was given. Each stretch
    of unbroken playback is one segment: [start, samples]."""

    def __init__(self):
        self.parts: list = []                        # segments in order

    @property
    def end(self) -> int:
        return self.parts[-1][0] + len(self.parts[-1][1]) if self.parts else -10 ** 12

    def add(self, start: int, x, follows: bool) -> None:
        import numpy as np
        if not len(x):
            return
        if follows and self.parts:
            self.parts[-1][1] = np.concatenate([self.parts[-1][1], x])
        else:
            self.parts.append([start, x])

    def cut(self, at: int) -> None:
        self.parts = [[s, x[:at - s]] for s, x in self.parts if s < at]

    def drop_before(self, at: int) -> None:
        self.parts = [p for p in self.parts if p[0] + len(p[1]) >= at]
        for p in self.parts:
            if at - p[0] > RATE:                     # trim a long one now and then
                p[0], p[1] = at, p[1][at - p[0]:]

    def read(self, start: int, n: int):
        import numpy as np
        out = np.zeros(n)
        for s, x in self.parts:
            a, b = max(s, start), min(s + len(x), start + n)
            if a < b:
                out[a - start:b - start] = x[a - s:b - s]
        return out


class Linear:
    """Partitioned frequency-domain Kalman echo canceller: learns the path from speaker to mic and subtracts it.
    Somebody talking over it mostly just slows the learning, so their voice comes through untouched."""

    def __init__(self):
        import numpy as np
        f = FRAME + 1
        self.w = np.zeros((PARTS, f), complex)
        self.x = np.zeros((PARTS, f), complex)
        self.p = np.full((PARTS, f), 0.1)
        self.noise = np.full(f, 1e-6)
        self.before = np.zeros(FRAME)

    def __call__(self, mic, ref):
        """One 10 ms block (floats in -1..1): (mic minus echo, the echo estimate)."""
        import numpy as np
        self.x = np.roll(self.x, 1, 0)
        self.x[0] = np.fft.rfft(np.concatenate([self.before, ref]))
        self.before = ref
        echo = np.fft.irfft((self.x * self.w).sum(0))[FRAME:]
        out = mic - echo
        err = np.fft.rfft(np.concatenate([np.zeros(FRAME), out]))
        self.noise = 0.8 * self.noise + 0.2 * np.abs(err) ** 2
        x2 = np.abs(self.x) ** 2
        mu = self.p / ((x2 * self.p).sum(0) + 2.0 * self.noise + 1e-8)
        g = np.fft.irfft(mu * self.x.conj() * err, axis=1)
        g[:, FRAME:] = 0
        a = 0.999
        self.w = a * (self.w + np.fft.rfft(g, axis=1))
        self.p = a * a * (1 - 0.5 * mu * x2) * self.p + (1 - a * a) * np.abs(self.w) ** 2
        return out, echo


def find_delay(mic, ref) -> tuple[int, float]:
    """Where is `ref` inside `mic`? ref is len(mic) + 2*FIND_REACH long, centred on the same moment. Returns
    (samples the echo comes after the reference, how much the best match stands out; under ~1.3 means don't know)."""
    import numpy as np
    n = 1 << 16
    a = np.fft.rfft(mic, n)
    b = np.fft.rfft(ref, n)
    c = b * a.conj()
    c /= np.abs(c) ** 0.7 + 1e-9                     # sharpen the peak (speech alone gives a broad one)
    r = np.abs(np.fft.irfft(c, n))[:2 * FIND_REACH + 1]
    k = int(np.argmax(r))
    best = float(r[k])
    r[max(0, k - 320):k + 320] = 0                   # the next best, more than 20 ms away
    return FIND_REACH - k, best / (float(r.max()) + 1e-12)


class Core:
    """The whole thing without a sound card or threads: frames in, events out. Not thread safe."""

    def __init__(self, stop_ms: int = 600, preroll_ms: int = 400):
        import numpy as np
        from livekit import rtc
        from silero_vad_lite import SileroVAD
        self.np, self.rtc = np, rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=True, high_pass_filter=True)
        self.vad_webrtc = SileroVAD(RATE)
        self.vad_linear = SileroVAD(RATE)
        self.linear = Linear()
        self.ref = Reference()
        self.stop_windows = max(1, round(stop_ms / 32))
        self.preroll_frames = max(1, preroll_ms // 10)
        self.offset = FIRST_OFFSET                   # mic sample n hears reference sample n - offset
        self.aec_offset = FIRST_OFFSET               # WebRTC's own line-up: it copes with 0..400 ms, so it rarely moves
        self.found: int | None = None                # the last delay search's answer
        self.delay: int | None = None                # the trusted one
        self.pos = 0                                 # mic samples so far = the clock
        self.frames = 0
        self.mic_hist = np.zeros(KEEP)
        self.speaking = False                        # a person is talking right now
        self.playing = False                         # the app's voice can be in the mic right now
        self.run = 0
        self.quiet = 0
        self.maybe: int | None = None                # frame where the current run of maybe-speech began
        self.out_hist: collections.deque = collections.deque(maxlen=MAX_PREROLL_MS // 10)
        self.clean_buf = np.zeros(0)                 # WebRTC output waiting for a VAD window
        self.lin_buf = np.zeros(0)
        self.echo_power = 0.0                        # of the linear echo estimate, over this VAD window
        self.lin_power = 0.0
        self.echo_frames = 0
        self.erle = 0.0                              # dB the linear canceller takes off, smoothed
        self.leak = 1.0                              # its usual residual / echo estimate (power)
        self.sum_echo = self.sum_rest = 0.0
        self.hp_x = 0.0
        self.hp_y = 0.0
        self.probs = (0.0, 0.0)

    def late(self, start: int) -> None:
        """Playback for `start` onward only arrived now. Where a canceller had already read past it, it was handed
        silence, and would be every time: line it up later, by just enough. (A sound card asks for its next 10 ms
        maybe 20 ms before they are heard, and the first guess wants them 60 ms before.)"""
        by = self.pos - self.aec_offset - start
        if 0 < by <= RATE // 4:
            self.aec_offset += by + FRAME
        by = self.pos - self.offset - start
        if 0 < by <= RATE // 4:
            self.offset += by + FRAME
            self.linear = Linear()

    @property
    def converged(self) -> bool:
        return self.erle > CONVERGED_DB

    def _highpass(self, x):
        """Rumble and desk bumps (under ~80 Hz) out, for the linear path (WebRTC has its own)."""
        out = self.np.empty_like(x)
        px, py = self.hp_x, self.hp_y
        for i, v in enumerate(x.tolist()):
            py = 0.97 * (py + v - px)
            px = v
            out[i] = py
        self.hp_x, self.hp_y = px, py
        return out

    def _webrtc(self, mic, ref):
        np, rtc = self.np, self.rtc
        def frame(x):
            return rtc.AudioFrame(bytearray(np.clip(x, -32768, 32767).astype("<i2").tobytes()), RATE, 1, FRAME)
        self.apm.process_reverse_stream(frame(ref))
        self.apm.set_stream_delay_ms(100)            # only a hint, it finds the delay itself; changing it upsets it
        near = frame(mic)
        self.apm.process_stream(near)
        return np.frombuffer(bytes(near.data), "<i2").astype(float)

    def _find(self) -> None:
        start = self.pos - FIND_WINDOW
        ref = self.ref.read(start - FIND_REACH, FIND_WINDOW + 2 * FIND_REACH)
        mic = self.mic_hist[-FIND_WINDOW:]
        if _power(ref) < 1e4 or _power(mic) < 100:
            return
        lag, sure = find_delay(mic, ref)
        if sure < 1.3:
            return
        agrees = self.found is not None and abs(lag - self.found) < 320
        self.found = lag
        if not agrees and sure < 2.0:
            return
        self.delay = lag
        if not RATE // 100 <= lag - self.aec_offset <= RATE * 4 // 10:
            self.aec_offset = lag - 4 * LEAD
        if not LEAD // 4 <= lag - self.offset <= LEAD * 4:
            self._realign(lag - LEAD)

    def _realign(self, offset: int) -> None:
        """A better line-up: start the linear canceller again on it and let it relearn from the last seconds."""
        self.offset = offset
        self.linear = Linear()
        n = min(self.pos, KEEP - RATE) // FRAME * FRAME
        ref = self.ref.read(self.pos - n - offset, n)
        mic = self.mic_hist[-n:] if n else self.mic_hist[:0]
        mic_e = out_e = 0.0
        for i in range(0, n, FRAME):
            r = ref[i:i + FRAME]
            out, _ = self.linear(mic[i:i + FRAME] / 32768, r / 32768)
            if i >= n // 2 and _power(r) > 1e4:
                mic_e += _power(mic[i:i + FRAME] / 32768)
                out_e += _power(out)
        self.erle = max(0.0, 10 * self.np.log10((mic_e + 1e-12) / (out_e + 1e-12)))
        self.sum_echo = self.sum_rest = 0.0

    def process(self, raw) -> tuple[bytes, list]:
        """One 10 ms mic frame (floats in int16 range) -> (cleaned frame, events). Events: ("start", preroll),
        ("stop", b"")."""
        np = self.np
        mic = self._highpass(raw)
        self.mic_hist = np.concatenate([self.mic_hist[FRAME:], mic])
        ref = self.ref.read(self.pos - self.offset, FRAME)
        webrtc = self._webrtc(raw, self.ref.read(self.pos - self.aec_offset, FRAME))
        lin, echo = self.linear(mic / 32768, ref / 32768)
        # can the app's voice be in the mic now? (the last 400 ms of reference, at this line-up)
        ahead = RATE // 2 if self.delay is None else 0      # not sure of the delay yet: look further
        self.playing = _power(self.ref.read(self.pos - self.offset - int(0.4 * RATE), int(0.4 * RATE) + FRAME + ahead)) > 100
        lin = lin * 32768
        if _power(lin) > _power(mic) * 1.2:          # never hand on something louder than the mic itself
            lin = mic
        echo_now = _power(echo * 32768)
        out = lin if self.playing else mic           # the linear path: it leaves the person's words whole
        if echo_now > 1e3:
            self.echo_power += echo_now
            self.lin_power += _power(lin)
            self.echo_frames += 1
        self.pos += FRAME
        self.frames += 1
        if self.frames % FIND_EVERY == 0:
            self._find()
        self.ref.drop_before(self.pos - self.offset - KEEP - FIND_REACH)

        pcm = np.clip(out, -32768, 32767).astype("<i2").tobytes()
        self.out_hist.append(pcm)
        self.clean_buf = np.concatenate([self.clean_buf, webrtc])
        self.lin_buf = np.concatenate([self.lin_buf, lin])
        events: list = []
        while len(self.clean_buf) >= VAD_CHUNK:
            a, self.clean_buf = self.clean_buf[:VAD_CHUNK], self.clean_buf[VAD_CHUNK:]
            b, self.lin_buf = self.lin_buf[:VAD_CHUNK], self.lin_buf[VAD_CHUNK:]
            self._window(a, b, events)
        return pcm, events

    def _window(self, webrtc, lin, events: list) -> None:
        np = self.np
        pa = self.vad_webrtc.process((webrtc / 32768).astype(np.float32).tobytes())
        pb = self.vad_linear.process((lin / 32768).astype(np.float32).tobytes())
        have = self.echo_frames > 0
        echo = self.echo_power / max(1, self.echo_frames)
        rest = self.lin_power / max(1, self.echo_frames)
        self.echo_power = self.lin_power = 0.0
        self.echo_frames = 0
        need_p, need_n = PLAYING_ON if self.playing else QUIET_ON
        p = pa
        if not self.playing:
            p = max(pa, pb)
        elif self.converged and max(pa, self.probs[0]) >= SECOND_OPINION and pb >= need_p and rest > OVER_LEAK * self.leak * echo and rest > 3e3:
            p = max(pa, pb)                          # clearly more than the usual echo trace: a person
        self.probs = (pa, pb)
        # learn how much the linear canceller takes off, only while it is (as far as we can tell) just echo
        if have and self.playing and not self.speaking and pa < 0.3 and self.run == 0:
            # weighted by loudness: the faint tails between words say little about how good the canceller is
            self.sum_echo = 0.97 * self.sum_echo + echo
            self.sum_rest = 0.97 * self.sum_rest + min(rest, 4 * echo)
            self.leak = self.sum_rest / (self.sum_echo + 1e-9)
            self.erle = float(10 * np.log10(1 + 1 / (self.leak + 1e-9)))
        if self.speaking:
            self.quiet = self.quiet + 1 if p < OFF_PROB else 0
            if self.quiet >= self.stop_windows:
                self.speaking, self.run, self.quiet, self.maybe = False, 0, 0, None
                events.append(("stop", b""))
            return
        if p >= OFF_PROB or pa >= OFF_PROB:
            if self.maybe is None:
                self.maybe = self.frames
        elif self.run == 0:
            self.maybe = None
        self.run = self.run + 1 if p >= need_p else 0
        if self.run >= need_n:
            back = self.preroll_frames
            if self.maybe is not None:               # slow to be sure: reach back to where it first sounded likely
                back = max(back, self.frames - self.maybe + 20)
            self.speaking, self.quiet = True, 0
            events.append(("start", b"".join(list(self.out_hist)[-back:])))


class Ears:
    """The mic plus the Core, on a worker thread. See the module doc."""

    def __init__(self, on_audio=None, on_start=None, on_stop=None, on_level=None, device: str = "",
                 stop_ms: int = 600, preroll_ms: int = 400, latency: float | None = None):
        self.on_audio, self.on_start, self.on_stop, self.on_level = on_audio, on_start, on_stop, on_level
        self.device = str(device or "").strip()
        self.latency = latency                       # seconds the mic may hold; None = voice.MIC_BUFFER
        self.core = Core(stop_ms, preroll_ms)
        self.stream: Any = None
        self.overflows = 0
        self.got_at = 0.0                            # time.monotonic() the mic last handed anything over
        self.dropped = 0                             # mic frames thrown away because the worker fell behind
        self._q: queue.Queue = queue.Queue(maxsize=500)
        self._thread: threading.Thread | None = None
        self._closing = False
        self._lock = threading.Lock()                # the core's reference and clock
        self._t0: float | None = None                # time.monotonic() of the core's sample 0
        self._mic = b""
        self._resample: Resampler | None = None
        self._said: set = set()

    @property
    def speaking(self) -> bool:
        return self.core.speaking

    def _index(self, at: float) -> int:
        if self._t0 is None:
            self._t0 = at - 100.0                    # so that nothing lands before sample 0
        return int(round((at - self._t0) * RATE))

    def far(self, pcm: bytes, rate: int, at: float) -> None:
        import numpy as np
        x = np.frombuffer(pcm[:len(pcm) - len(pcm) % 2], "<i2").astype(float)
        with self._lock:
            start = self._index(at)
            ref = self.core.ref
            follows = abs(start - ref.end) < RATE // 8      # a clock that wobbles must not tear the sound apart
            if self._resample is None or self._resample.rate != rate or not follows:
                self._resample = Resampler(rate)
            self.core.late(ref.end if follows else start)
            ref.add(start, self._resample(x), follows)

    def far_cut(self, at: float) -> None:
        with self._lock:
            self.core.ref.cut(self._index(at))
            self._resample = None

    def feed(self, mic_pcm: bytes, at: float) -> None:
        """Mic sound, s16le 16 kHz mono, `at` = time.monotonic() its first sample was captured. With no worker
        running (tests) it is processed, and the callbacks run, before this returns."""
        if self._thread is not None:
            try:
                self._q.put_nowait((mic_pcm, at))
            except queue.Full:
                self.dropped += 1
        else:
            self._take(mic_pcm, at)

    def _call(self, name: str, *args) -> None:
        fn = getattr(self, name)
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as e:                       # a broken callback never deafens the app: say so once
            if name not in self._said:
                self._said.add(name)
                log.warning("ears %s failed: %s", name, e, exc_info=True)

    def _take(self, mic_pcm: bytes, at: float) -> None:
        import numpy as np
        from .meter import level
        with self._lock:
            start = self._index(at) - len(self._mic) // 2
            # the sample count is the clock; only a real gap (dropped audio, the first frame) moves it
            if self.core.frames == 0 or abs(start - self.core.pos) > RATE // 5:
                self.core.pos = start
        self._mic += mic_pcm
        while len(self._mic) >= FRAME_BYTES:
            raw, self._mic = self._mic[:FRAME_BYTES], self._mic[FRAME_BYTES:]
            with self._lock:
                pcm, events = self.core.process(np.frombuffer(raw, "<i2").astype(float))
            self._call("on_audio", pcm)
            if self.on_level is not None:
                self._call("on_level", level(pcm))
            for kind, data in events:
                if kind == "start":
                    self._call("on_start", data)
                else:
                    self._call("on_stop")

    def _work(self) -> None:
        while (item := self._q.get()) is not None and not self._closing:
            try:
                self._take(*item)
            except Exception as e:
                if "work" not in self._said:
                    self._said.add("work")
                    log.warning("ears worker failed on a frame: %s", e, exc_info=True)

    def start(self) -> None:
        """Open the mic and start listening. Raises when there is no mic; nothing is left running then."""
        import sounddevice as sd

        from . import voice

        if self.stream is not None:
            return
        self._closing = False
        self._q, self._mic = queue.Queue(maxsize=500), b""     # nothing left over from a session before

        def take(data, frames, when, status):
            if self._closing:
                return
            if status and getattr(status, "input_overflow", False):
                self.overflows += 1
            now = self.got_at = time.monotonic()
            ago = when.currentTime - when.inputBufferAdcTime if when.inputBufferAdcTime else 0.0
            if not 0.0 < ago < 1.0:
                ago = frames / RATE
            try:
                self._q.put_nowait((bytes(data), now - ago))
            except queue.Full:
                self.dropped += 1

        kw = {"device": int(self.device) if self.device.isdigit() else self.device} if self.device else {}
        st = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", callback=take, blocksize=FRAME * 2,
                               latency=voice.MIC_BUFFER if self.latency is None else self.latency, **kw)
        with voice._OPEN_LOCK:                       # never freed while PortAudio may still call it (voice._OPEN)
            voice._OPEN.add(st)
            self.stream = st
        self._thread = threading.Thread(target=self._work, daemon=True, name="autogod-ears")
        self._thread.start()
        try:
            st.start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        from . import voice
        self._closing = True
        with voice._OPEN_LOCK:
            st, self.stream = self.stream, None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception as e:
                log.warning("mic close failed, keeping it referenced: %s", e)
            else:
                with voice._OPEN_LOCK:
                    voice._OPEN.discard(st)
        t, self._thread = self._thread, None
        if t is not None:
            while True:                              # make room for the goodbye
                try:
                    self._q.put_nowait(None)
                    break
                except queue.Full:
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        pass
            if t is not threading.current_thread():  # stop() from inside a callback must not wait for itself
                t.join(2)
