"""AUTOGOD's own speech server: Kyutai STT 1B, streaming, on the NVIDIA GPU. Started by voice.py when nothing else
answers; runs in the voice recipe's venv (torch + moshi), not the app's.

    <venv python> stt_kyutai.py [port]

Listens on 127.0.0.1:<port> (11471). Protocol: send raw s16le 16 kHz mono PCM, shut the write side when the
utterance ends; JSON lines {"text": whole transcript so far, "final": false} come back as words arrive, then one
{"text": ..., "final": true}, then it closes. Kyutai writes each word once and never revises it, ~0.5 s behind.
Quits after IDLE seconds with no one talking, to give the GPU back (the next hold of space starts it again).
KYUTAI_IDLE=0 turns that off. Writes its own pid and idle setting to ~/.autogod/kyutai/server.pid.
"""
import json
import os
import socket
import sys
import time

import numpy as np
if sys.platform.startswith("win"):
    os.environ.setdefault("NO_TORCH_COMPILE", "1")     # torch.compile needs triton, which Windows torch lacks
import torch
from moshi.models import LMGen, loaders

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11471
REPO = os.environ.get("KYUTAI_STT_REPO", "kyutai/stt-1b-en_fr")
IDLE = int(os.environ.get("KYUTAI_IDLE", "1800"))
dev = "cuda" if torch.cuda.is_available() else "cpu"


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


srv = socket.socket(socket.AF_INET)
try:
    srv.bind(("127.0.0.1", PORT))         # first, so a second copy started at the same moment just leaves
except OSError:
    log("port", PORT, "is taken: another server is already up")
    sys.exit(0)

info = loaders.CheckpointInfo.from_hf_repo(REPO)
mimi = info.get_mimi(device=dev)
tok = info.get_text_tokenizer()
lm = info.get_moshi(device=dev, dtype=torch.bfloat16)
gen = LMGen(lm, temp=0, temp_text=0)
FRAME = int(mimi.sample_rate / mimi.frame_rate)          # 1920 samples @ 24 kHz = 80 ms
IN_FRAME = FRAME * 16000 // 24000                         # 1280 samples @ 16 kHz
PAD_L = int(info.stt_config.get("audio_silence_prefix_seconds", 0.0) * mimi.frame_rate)
PAD_R = int((info.stt_config.get("audio_delay_seconds", 0.5) + 0.5) * mimi.frame_rate)
mimi.streaming_forever(1)
gen.streaming_forever(1)
log("loaded", REPO, "on", dev)


def up16to24(x, prev):
    """Linear 16k -> 24k for one block, carrying the previous block's last sample."""
    src = np.concatenate([[prev], x]).astype(np.float32)
    t = np.arange(len(x) * 3 // 2, dtype=np.float32) * (2 / 3) + 1
    return np.interp(t, np.arange(len(src)), src).astype(np.float32)


@torch.no_grad()
def session(conn):
    mimi.reset_streaming()
    gen.reset_streaming()
    text, first = [], [True]

    def step(pcm24):
        codes = mimi.encode(torch.from_numpy(pcm24).to(dev)[None, None])
        if first[0]:
            gen.step(codes)                    # the first slice must be seen twice (see moshi run_inference)
            first[0] = False
        t = gen.step(codes)
        if t is None:
            return False
        i = t[0, 0, 0].item()
        if i in (0, 3):
            return False
        text.append(tok.id_to_piece(i).replace("▁", " "))
        return True

    def send(final=False):
        conn.sendall((json.dumps({"text": "".join(text).strip(), "final": final}) + "\n").encode())

    silence = np.zeros(FRAME, np.float32)
    for _ in range(PAD_L):
        step(silence)
    buf, prev = b"", 0.0
    while d := conn.recv(8192):
        buf += d
        while len(buf) >= IN_FRAME * 2:
            x = np.frombuffer(buf[:IN_FRAME * 2], np.int16).astype(np.float32) / 32768
            buf = buf[IN_FRAME * 2:]
            if step(up16to24(x, prev)):
                send()
            prev = x[-1]
    for _ in range(PAD_R):
        if step(silence):
            send()
    send(final=True)


# The first steps compile CUDA graphs (~20 s). Pay that now, not on the first hold of space.
with torch.no_grad():
    for _ in range(2):
        mimi.reset_streaming()
        gen.reset_streaming()
        z = torch.zeros(1, 1, FRAME, device=dev)
        for _ in range(8):
            gen.step(mimi.encode(z))
srv.listen(2)
srv.settimeout(IDLE or None)
try:
    _home = os.environ.get("AUTOGOD_HOME") or os.path.join(os.path.expanduser("~"), ".autogod")
    with open(os.path.join(_home, "kyutai", "server.pid"), "w") as _f:
        _f.write(f"{os.getpid()} {IDLE}")
except OSError:
    pass
log("listening on", PORT)
while True:
    try:
        c, _ = srv.accept()
        c.settimeout(60.0)
    except socket.timeout:   # kyutai runs in its own venv, maybe older than 3.10
        log("idle", IDLE, "s: quitting to free the GPU")
        break
    t0 = time.time()
    try:
        session(c)
    except Exception as e:
        log("session error", repr(e))
    finally:
        try:
            c.close()
        except Exception:
            pass
    log("session %.1fs" % (time.time() - t0))
