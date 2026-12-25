"""Talk back while the answer is written (talkback.py) and the voice process's player (voiceio.py). No sound card."""
from __future__ import annotations

import io
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from autogod_code import talkback, voiceio
from autogod_code.talkback import Cutter


def _all(text, size=3, **kw):
    c, out = Cutter(**kw), []
    for i in range(0, len(text), size):
        out += c.feed(text[i:i + size])
    return out + c.finish(), c


def test_cutter_says_sentences_as_they_finish():
    c = Cutter()
    assert c.feed("Atlas is fine. It has") == ["Atlas is fine."]
    assert c.feed(" 3.5 GB free") == []
    assert c.finish() == ["It has 3.5 gigabytes free."]


def test_cutter_never_says_code_or_tables():
    said, c = _all("Try this.\n```bash\nsudo rm. It works.\n```\nThat's all.\n| a | b |\n")
    assert said == ["Try this.", "That's all."] and c.more
    said, _ = _all("```py\nx = 1. y\n")
    assert said == []


def test_cutter_stops_after_two_and_knows_there_is_more():
    said, c = _all("One. Two. Three.")
    assert said == ["One.", "Two."] and c.more


def test_spoken():
    assert talkback.spoken("~70 tok/s, 5-10 ms") == "about 70 tokens per second, 5 to 10 milliseconds"
    assert talkback.spoken("see /home/user/x/foo_bar.py") == "see foo bar.py"
    assert talkback.spoken("on 2026-12-21, v1.2.3, and/or") == "on 2026-12-21, v1.2.3, and/or"


def test_player_cut_is_a_fade_and_the_next_one_starts_clean():
    p = voiceio.Player()
    p.new(1)
    p.play((np.ones(24000, "<i2") * 10000).tobytes())
    assert p.render(240)[0] == 10000 and p.played == 240
    p.cut()
    a = np.concatenate([p.render(240) for _ in range(6)])
    assert np.abs(np.diff(a)).max() < 60, "no click"
    assert a[-1] == 0 and p.left == 0
    p.new(2)
    p.play((np.ones(480, "<i2") * 5000).tobytes())
    assert p.render(240)[0] == 5000 and p.n == 2


def test_player_new_during_speech_keeps_what_comes_next():
    p = voiceio.Player()
    p.new(1)
    p.play((np.ones(24000, "<i2") * 10000).tobytes())
    p.render(240)
    p.new(2)
    p.play((np.ones(480, "<i2") * 5000).tobytes())
    out = np.concatenate([p.render(240) for _ in range(12)])
    assert p.n == 2 and p.played == 480 and (np.diff(np.flatnonzero(out == 5000)[-480:]) == 1).all()


def test_player_duck_and_back():
    p = voiceio.Player()
    p.new(1)
    p.play((np.ones(48000, "<i2") * 10000).tobytes())
    p.duck(True)
    assert abs(np.concatenate([p.render(240) for _ in range(8)])[-1] - 10000 * voiceio.DUCK) < 1
    p.duck(False)
    assert np.concatenate([p.render(240) for _ in range(8)])[-1] == 10000


def test_frames_round_trip():
    raw = b"".join(voiceio.HEAD.pack(k, len(d)) + d for k, d in ((b"P", b"abc"), (b"X", b"")))
    assert list(voiceio.frames(io.BytesIO(raw + b"P\0"))) == [(b"P", b"abc"), (b"X", b"")]


def test_voice_process_dying_is_told_once():
    dead, got = [], []
    code = "import sys,struct; o=sys.stdout.buffer; o.write(struct.pack('>cI',b'R',0)+struct.pack('>cI',b'E',6)+b'no mic'); o.flush()"
    v = voiceio.VoiceIO(on=lambda k, d: got.append(k), on_dead=dead.append, cmd=[sys.executable, "-c", code])
    v.start()
    end = time.time() + 5
    while not dead and time.time() < end:
        time.sleep(0.01)
    assert dead == ["no mic"] and got == [b"R"]
    v.close()


class IO:
    """The voice process, played by hand."""
    def __init__(self):
        self.n, self.data, self.cuts = 0, b"", 0

    def new(self, n): self.n, self.data = n, b""
    def play(self, b): self.data += b
    def cut(self): self.cuts += 1


def _server(secs=1.0, gap=0.0):
    seen = []

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            seen.append((json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"], id(self.connection)))
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for _ in range(10):
                    b = b"\0\4" * int(2400 * secs)
                    self.wfile.write(b"%x\r\n" % len(b) + b + b"\r\n")
                    self.wfile.flush()
                    time.sleep(gap)
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass

        def log_message(self, *a): pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _until(f, s=5.0):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.005)
    assert f()


def test_talkback_follows_the_words_and_knows_what_he_heard():
    srv, seen = _server()
    words, done, dev = [], [], IO()
    t = talkback.Talkback(f"http://127.0.0.1:{srv.server_port}/v1", "michael", dev,
                          on_word=lambda s, k: words.append((s, k)), on_done=lambda: done.append(1))
    try:
        t.add("Alpha beta gamma delta.")
        t.add("Second one here.")
        _until(lambda: len(dev.data) == 96000)
        _until(lambda: not t.waiting)
        assert len({c for _, c in seen}) == 1, "one connection, kept"
        t.report({"n": dev.n, "played": 12000, "left": 36000, "out": 0.5})
        assert words[-1][0].startswith("Alpha") and t.heard().startswith("Alpha beta") and "Second" not in t.heard()
        t.report({"n": dev.n, "played": 40000, "left": 8000, "out": 0.5})
        assert words[-1][0].startswith("Second") and t.speaking and not done
        t.report({"n": dev.n, "played": 48000, "left": 0, "out": 0})
        assert not t.speaking and done == [1]
    finally:
        t.close()
        srv.shutdown()


def test_talkback_stop_drops_the_rest_and_can_start_again():
    srv, seen = _server(gap=0.05)
    dev = IO()
    t = talkback.Talkback(f"http://127.0.0.1:{srv.server_port}/v1", "michael", dev)
    try:
        t.add("One long sentence.")
        t.add("Never said.")
        _until(lambda: len(dev.data) > 0)
        t.stop()
        got = len(dev.data)
        assert dev.cuts and not t.speaking
        time.sleep(0.2)
        assert len(dev.data) == got and [s for s, _ in seen] == ["One long sentence."]
        t.add("Fresh start.")
        _until(lambda: len(dev.data) == 48000)
        assert seen[-1][0] == "Fresh start." and not t.last_error
    finally:
        t.close()
        srv.shutdown()


def test_talkback_with_no_server_goes_quiet_with_a_reason():
    t = talkback.Talkback("http://127.0.0.1:9/v1", "michael", IO())
    t.add("Hello.")
    _until(lambda: not t.speaking)
    assert t.last_error
    t.close()


def test_the_silence_a_clip_starts_with_is_not_played():
    quiet, loud = b"\1\0" * 9600, b"\0\4" * 4800
    lead = talkback._Lead(0.02)
    clip = quiet + loud + quiet
    got = b"".join(lead.feed(clip[i:i + 1000]) for i in range(0, len(clip), 1000))
    assert got == b"\1\0" * 480 + loud + quiet, "20 ms of it kept, and nothing after the first sound touched"
