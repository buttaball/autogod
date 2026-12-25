"""AUTOGOD's own voice: Kyutai Pocket TTS (100M) on the CPU, never the GPU. Started by speak.py when /voice is on and
config names no speech server; runs in the voice env `autogod setup voice` makes, not the app's.

    <venv python> tts_pocket.py [port]

Listens on 127.0.0.1:<port> (11474). POST /v1/audio/speech {"input", "voice", "response_format": "pcm"|"wav"} -> s16le
24 kHz mono, streamed as it is made. GET /health and /v1/audio/voices. Never logs the words. Quits after IDLE seconds
with nothing said (POCKET_IDLE=0 turns that off).
"""
import json
import os
import re
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11474
IDLE = int(os.environ.get("POCKET_IDLE", "1800"))
THREADS = int(os.environ.get("POCKET_THREADS", "4"))
DEFAULT_VOICE = os.environ.get("POCKET_VOICE", "michael")
MAX_CHARS = 20000
SPLIT = re.compile(r"(?<=[.!?;:])\s+|\n+")
os.environ["CUDA_VISIBLE_DEVICES"] = ""


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _mine(self):
        """A web page can post to localhost too: only this machine's own programs are answered."""
        host = (self.headers.get("Host") or "").rpartition(":")[0]
        return host in ("127.0.0.1", "localhost") and not self.headers.get("Origin")

    def do_GET(self):
        p = self.path.split("?")[0].rstrip("/")
        if p == "/health":
            return self._json(200, {"ok": True, "model": "kyutai/pocket-tts", "voice": DEFAULT_VOICE})
        if p == "/v1/audio/voices":
            return self._json(200, {"voices": VOICES, "default": DEFAULT_VOICE})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        global last
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if 0 < n <= 4 * MAX_CHARS else b""
        if not self._mine():
            return self._json(403, {"error": "local programs only"})
        if self.path.split("?")[0].rstrip("/") != "/v1/audio/speech":
            return self._json(404, {"error": "not found"})
        try:
            req = json.loads(body or b"{}")
            text = str(req.get("input") or "").strip()
        except (ValueError, AttributeError):
            return self._json(400, {"error": "body must be a JSON object"})
        if not text or len(text) > MAX_CHARS:
            return self._json(400, {"error": f"input must be 1 to {MAX_CHARS} characters"})
        wav = str(req.get("response_format") or "pcm").lower() == "wav"
        voice = req.get("voice") if req.get("voice") in VOICES else DEFAULT_VOICE
        last = time.monotonic()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav" if wav else "audio/pcm")
            self.send_header("X-Sample-Rate", str(SR))
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if wav:
                self._chunk(b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, SR, SR * 2, 2, 16)
                            + b"data" + struct.pack("<I", 0xFFFFFFFF - 36))
            for a in synth(text, voice):
                self._chunk((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True                 # cut off mid-sentence: normal, they started talking
        except Exception as e:
            log("speak error", repr(e))
            self.close_connection = True
        last = time.monotonic()

    def _chunk(self, b):
        self.wfile.write(b"%x\r\n" % len(b) + b + b"\r\n")
        self.wfile.flush()


def synth(text, voice):
    """float32 chunks as Pocket makes them, sentence by sentence."""
    with LOCK, torch.no_grad():
        if voice not in STATES:
            STATES[voice] = model.get_state_for_audio_prompt(voice)
        for piece in (p.strip() for p in SPLIT.split(text)):
            if piece:
                for a in model.generate_audio_stream(STATES[voice], piece):
                    yield a.float().cpu().numpy().reshape(-1)


def rest():
    while True:
        time.sleep(30)
        if time.monotonic() - last > IDLE and not LOCK.locked():
            log("idle", IDLE, "s: quitting")
            srv.shutdown()
            return


if __name__ == "__main__":
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler, bind_and_activate=False)
        srv.server_bind()                       # first, so a second copy started at the same moment just leaves
    except OSError:
        log("port", PORT, "is taken: another server is already up")
        sys.exit(0)
    import numpy as np
    import torch
    from pocket_tts import TTSModel
    from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES
    torch.set_num_threads(THREADS)              # after the import: pocket_tts sets it to 1
    model = TTSModel.load_model()
    SR = model.sample_rate
    VOICES = sorted(_ORIGINS_OF_PREDEFINED_VOICES)
    if DEFAULT_VOICE not in VOICES:
        DEFAULT_VOICE = VOICES[0]
    STATES, LOCK, last = {}, threading.Lock(), time.monotonic()
    for _ in synth("Warming up.", DEFAULT_VOICE):
        pass
    if IDLE:
        threading.Thread(target=rest, daemon=True).start()
    srv.server_activate()
    log("listening on", PORT, "with", len(VOICES), "voices")
    srv.serve_forever()
