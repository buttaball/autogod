"""Talk instead of type: hold space in the chat bar, talk, let go. The words stream into the input box as you
speak (Kyutai STT, ~0.5 s behind you); nothing is sent until enter.

Terminals only send key-downs, never key-ups, so a hold is read from key repeat: a press, then repeats coming faster
than anyone types (Hold). No repeat for a moment = let go. The mic opens on the first press when the box is empty,
so the half second before repeat starts isn't lost; a plain tap closes it again and throws that audio away.

Speech runs on this machine. The server speaks a tiny protocol (also used by the laptop's dictation engine): connect,
send raw s16le 16 kHz mono PCM, shut the write side when done; it answers JSON lines {"text": all so far,
"final": bool}. AUTOGOD uses a server already running (config voice_server, else the dictation engine's unix
socket), else starts its own (stt_kyutai.py, from the voice env in ~/.autogod/kyutai/venv).

    python -m autogod_code.voice test [--no-start]     exit 0 when the mic reader is in and a server answers
    python -m autogod_code.voice remove                deletes ~/.autogod/kyutai (the voice env); undo
    python -m autogod_code.voice forget-model          deletes the downloaded Kyutai model; undo
"""
from __future__ import annotations

import json
import logging
import os
import queue
import socket
import subprocess
import sys
import threading
import time

log = logging.getLogger("autogod.voice")
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from sounddevice import RawInputStream

RATE = 16000
PORT = 11471          # AUTOGOD's own server, localhost only
WARM_WAIT = 180       # seconds to wait for a server that is starting (loads the model, warms the GPU)
MAX_SECONDS = 300     # the mic closes itself after this long
MIC_BUFFER = 0.2      # seconds of audio the mic holds while Python is busy (Talk.open)
# Every mic stream that may still be running, held here until it is closed. A Talk and its stream point at each other
# (the callback closes over the Talk), so only Python's full garbage pass frees them; a stream freed while PortAudio's
# thread still calls it is a segfault (/voice crashed, after full passes moved to idle moments).
_OPEN: set = set()
_OPEN_LOCK = threading.Lock()


def home() -> Path:
    return Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod"))


def venv_python() -> Path:
    v = home() / "kyutai" / "venv"
    return v / ("Scripts/python.exe" if sys.platform.startswith("win") else "bin/python")


def addresses(server: str = "") -> list:
    """Where to look, in order: the config's voice_server (a socket path or host:port), else the dictation
    engine's unix socket (if this OS has one), then AUTOGOD's own port."""
    if server:
        if ":" in server and not server.startswith("/") and not Path(server).exists():
            host, _, port = server.rpartition(":")
            try:
                return [(host or "127.0.0.1", int(port))]
            except ValueError:
                pass
        return [server]
    out = []
    run = os.environ.get("XDG_RUNTIME_DIR")
    if run and hasattr(socket, "AF_UNIX"):
        out.append(os.path.join(run, "stt-kyutai.sock"))
    return out + [("127.0.0.1", PORT)]


def connect(server: str = "", timeout: float = 0.5) -> socket.socket | None:
    for a in addresses(server):
        s = None
        try:
            s = socket.socket(socket.AF_UNIX if isinstance(a, str) else socket.AF_INET)  # type: ignore[attr-defined] # Windows typeshed omits AF_UNIX.
            s.settimeout(timeout)
            s.connect(a)
            s.settimeout(None)
            return s
        except OSError:
            if s is not None:
                s.close()
    return None


def ready(server: str = "") -> str:
    """'' when voice can work here (cheap: no model is touched), else what is missing in plain words."""
    from importlib.util import find_spec
    if find_spec("sounddevice") is None:
        return "the mic reader isn't installed"
    if server or venv_python().exists():
        return ""
    if any(isinstance(a, str) and os.path.exists(a) for a in addresses()):
        return ""
    return "the speech model isn't installed (autogod setup voice)"


def venv_pythonw() -> Path:
    """The venv's windowless python on Windows (falls back to python.exe)."""
    py = venv_python()
    w = py.with_name("pythonw.exe")
    return w if w.exists() else py


class _DetachedOptions(TypedDict, total=False):
    creationflags: int
    start_new_session: bool


def spawn_detached(args: list, logname: str, env: dict | None = None, pidname: str = "") -> int:
    """Start a background process with no console window, output to ~/.autogod/kyutai/<logname>. Returns the
    launcher pid; with pidname it is also saved to <pidname>.launcher so 'off' can kill the whole tree (the uv
    venv python re-spawns the base python, and the child writes its own pid to <pidname>)."""
    kw: _DetachedOptions = {}
    if sys.platform.startswith("win"):
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    d = home() / "kyutai"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / logname, "ab") as f:
        p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env=env, **kw)
    if pidname:
        (d / (pidname + ".launcher")).write_text(str(p.pid))
    return p.pid


def start_server() -> bool:
    """Start AUTOGOD's own speech server in the background (it outlives the app, and quits after an idle half
    hour to give the GPU back). False when the voice env isn't there."""
    py = venv_pythonw()
    if not venv_python().exists():
        return False
    env = dict(os.environ)
    spawn_detached([str(py), str(Path(__file__).with_name("stt_kyutai.py")), str(PORT)], "server.log", env,
                   "server.pid")
    return True


def config_server() -> str:
    """voice_server as config.yaml says right now, so a window opened before the line was added still finds
    the remote server instead of loading a model on this GPU. If the config can't be read this raises: never
    guess "" here, that would start the speech model on this GPU."""
    import yaml
    from autogod_code.config import CONFIG
    try:
        raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return ""
    except Exception as e:
        raise RuntimeError(f"can't read voice_server: {CONFIG}: {e}") from e
    if not isinstance(raw, dict):
        raise RuntimeError(f"can't read voice_server: {CONFIG} is not a mapping")
    return str(raw.get("voice_server") or "").strip()


def reach(server: str = "", may_start: bool = True, status=lambda s: None) -> socket.socket | None:
    """A connected socket, starting our own server and waiting for it to warm up if need be."""
    server = server or config_server()
    s = connect(server)
    if s or server or not may_start or not start_server():
        return s
    status("warming up the speech model")
    end = time.monotonic() + WARM_WAIT
    while time.monotonic() < end:
        time.sleep(1)
        if s := connect():
            return s
    return None


class Hold:
    """Space key-downs in, press / hold / let-go out. Terminals repeat a held key after ~0.5 s, then every
    ~30 ms; nobody types three spaces with the last two under REPEAT apart."""
    REPEAT = 0.1      # repeats come faster than this
    FIRST = 0.8       # the first repeat comes within this of the press (else it was a tap)
    RELEASE = 0.25    # no repeat for this long = let go

    def __init__(self):
        self.times: list[float] = []
        self.holding = False

    def press(self, t: float) -> str:
        """'first' (a fresh press), 'typing' (more spaces, not a hold yet), 'hold' (just became one), 'held'."""
        if self.holding:
            self.times = [t]
            return "held"
        if self.times and t - self.times[-1] > self.FIRST:
            self.times = []
        self.times.append(t)
        if len(self.times) >= 3 and self.times[-1] - self.times[-2] < self.REPEAT:
            self.holding, self.times = True, [t]
            return "hold"
        if len(self.times) >= 3:              # typing spaces by hand: start over from this one
            self.times = [t]
        return "first" if len(self.times) == 1 else "typing"

    def other(self) -> bool:
        """Any key but space. Key repeat sends nothing between its spaces, so spaces with letters between them are
        typing, however fast they came (a fast "add a flag" became a hold and lost the words between).
        True when it ended a run of spaces that was not yet a hold."""
        if self.holding or not self.times:
            return False
        self.times = []
        return True

    def let_go(self, now: float) -> bool:
        return self.holding and bool(self.times) and now - self.times[-1] > self.RELEASE

    def tapped(self, now: float) -> bool:
        return not self.holding and bool(self.times) and now - self.times[-1] > self.FIRST

    def reset(self) -> None:
        self.times, self.holding = [], False


class Talk:
    """One utterance. open() starts the mic (audio waits in a queue); go() connects and streams it, words come
    back through on_text(text, final) from a worker thread; release() ends it; cancel() throws it away."""

    before: str  # prompt text kept by the app while dictating

    def __init__(self, server: str = "", on_text=lambda text, final: None, on_status=lambda s: None, device: str = ""):
        self.device = str(device or "").strip()      # config mic_device; "" = the system default mic
        self.server, self.on_text, self.on_status = server, on_text, on_status
        self.q: queue.Queue = queue.Queue()
        self.stream: RawInputStream | None = None
        self.n = 0
        self.dead = False
        self._meter_warned = False
        self.closing = False        # the mic is being closed: its callback does nothing more
        self.overflows = 0          # times the mic had to drop audio (input overflow)
        self._overflow_said = False
        self.sock: socket.socket | None = None
        self.on_level: Callable[[float], None] | None = None       # optional callback(float 0..1), called from the mic thread per block

    def open(self) -> None:
        import sounddevice as sd

        def take(data, frames, when, status):
            if self.closing:
                return
            if status and getattr(status, "input_overflow", False):
                self.overflows += 1                   # audio the mic had to throw away: Kyutai hears a gap
            if self.n < RATE * MAX_SECONDS:
                self.n += frames
                self.q.put(bytes(data))
                if self.n >= RATE * MAX_SECONDS:
                    self.q.put(None)
                    threading.Thread(target=self._close_mic, daemon=True).start()
            if self.on_level is not None:
                try:
                    from .meter import level
                    self.on_level(level(bytes(data)))
                except Exception as e:
                    if not self._meter_warned:       # a level meter that breaks never stops the recording: say so once
                        self._meter_warned = True
                        log.warning("mic level meter failed: %s", e)

        kw = {"device": int(self.device) if self.device.isdigit() else self.device} if self.device else {}
        # A deep buffer, so a moment where the app holds Python (the /voice orb, the speaker) can't make the mic drop
        # audio. /voice misheard badly where hold-space didn't: comet's mic buffer was 9 ms by
        # default ("high" is only 35 ms) and the voice screen held other threads up to 30 ms.
        st = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", callback=take, latency=MIC_BUFFER, **kw)
        with _OPEN_LOCK:
            _OPEN.add(st)
            self.stream = st
        st.start()

    def _close_mic(self) -> None:
        if self.overflows and not self._overflow_said:
            self._overflow_said = True
            log.warning("mic dropped audio %d times in this utterance", self.overflows)
        with _OPEN_LOCK:                              # two closers at once (the 5-minute cap and a release) can't
            st, self.stream = self.stream, None       # both stop the same stream
        if st is None:
            return
        try:
            st.stop()                                 # stop, not abort: the last buffered words still go out
        except Exception as e:
            log.warning("mic stop failed: %s", e)
        self.closing = True
        try:
            st.close()
        except Exception as e:
            log.warning("mic close failed, keeping it referenced: %s", e)
            return                                    # stays in _OPEN: never freed under PortAudio
        with _OPEN_LOCK:
            _OPEN.discard(st)

    def go(self) -> None:
        threading.Thread(target=self._send, daemon=True).start()

    def release(self) -> None:
        self._close_mic()
        self.q.put(None)

    def cancel(self) -> None:
        self.dead = True
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        self.release()

    def _send(self) -> None:
        try:
            s = reach(self.server, status=self.on_status)
        except Exception as e:
            s, err = None, str(e)
        else:
            err = "no speech server answered. Ask me to set up voice."
        if s is None:
            self.cancel()
            self.on_status(err)
            self.on_text("", True)
            return
        self.sock = s
        threading.Thread(target=self._read, args=(s,), daemon=True).start()
        try:
            while (b := self.q.get()) is not None and not self.dead:
                s.sendall(b)
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def _read(self, s: socket.socket) -> None:
        try:
            s.settimeout(30.0)
        except Exception as e:
            log.warning("speech socket timeout not set: %s", e)
        text, buf = "", b""
        try:
            while d := s.recv(4096):
                buf += d
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = json.loads(line)
                    text = msg.get("text", "")
                    if not self.dead:
                        self.on_text(text, bool(msg.get("final")))
                    if msg.get("final"):
                        return
        except (OSError, ValueError) as e:
            if not self.dead:
                log.warning("speech socket read failed: %s", e)
        finally:
            s.close()
            if self.sock is s:
                self.sock = None
            self.release()        # the talk is over however it ended: never leave its mic open. /voice's 30 s quiet
                                  # timeout used to end here with the mic still running, one more each time (soak test)
        if not self.dead:
            self.on_text(text, True)


def _test(may_start: bool) -> int:
    try:
        import sounddevice as sd
        sd.query_devices(kind="input")
    except Exception as e:
        print(f"the mic reader can't find a microphone: {e}")
        return 1
    try:
        s = reach("", may_start, status=lambda m: print(m + "...", flush=True))
    except RuntimeError as e:
        print(e)
        return 1
    if s is None:
        print("no speech server answered")
        return 1
    s.sendall(b"\0\0" * RATE)
    s.shutdown(socket.SHUT_WR)
    s.settimeout(60)
    got = b""
    try:
        while d := s.recv(4096):
            got += d
    except OSError:
        pass
    if b'"final": true' not in got:
        print("the speech server didn't finish")
        return 1
    print("voice ready: hold space in the chat bar and talk")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["test"]:
        sys.exit(_test("--no-start" not in sys.argv))
    if sys.argv[1:2] in (["remove"], ["forget-model"]):
        import shutil
        hub = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub"
        shutil.rmtree(home() / "kyutai" if sys.argv[1] == "remove" else hub / "models--kyutai--stt-1b-en_fr", True)
        sys.exit(0)
    print(__doc__)
