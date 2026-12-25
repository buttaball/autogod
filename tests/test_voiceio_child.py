"""The /voice sound process with a FAKE sound card (no real device can open: sounddevice is replaced before anything
imports it)."""
import hashlib
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("numpy")
pytest.importorskip("livekit")
pytest.importorskip("silero_vad_lite")

from autogod_code import turnend, voiceio  # noqa: E402

ROOT = str(Path(__file__).resolve().parent.parent)

CHILD = """
import os, sys, threading, time, types
sys.path.insert(0, %r)
DIES = float(sys.argv[1])
class Stream:
    latency = 0.01
    def __init__(self, callback, blocksize, **kw):
        self.cb, self.n, self.mic = callback, blocksize, kw['samplerate'] == 16000
    def start(self):
        def run():
            end = time.monotonic() + DIES
            when = types.SimpleNamespace(currentTime=1.0, inputBufferAdcTime=0.99, outputBufferDacTime=1.01)
            while time.monotonic() < end:
                self.cb(bytes(self.n * 2), self.n, when, None) if self.mic else self.cb(bytearray(self.n * 2), self.n, when, None)
                time.sleep(0.01)
        threading.Thread(target=run, daemon=True).start()
    def stop(self): pass
    abort = close = stop
sys.modules['sounddevice'] = types.SimpleNamespace(RawInputStream=Stream, RawOutputStream=Stream)
from autogod_code import voiceio
voiceio._Turn._load = lambda self: None
voiceio.STALL = 1.0
os._exit(voiceio.child({}))
""" % ROOT


def run(dies, seconds):
    got, dead = [], []
    io = voiceio.VoiceIO(cmd=[sys.executable, "-c", CHILD, str(dies)], on=lambda k, d: got.append(k),
                         on_dead=dead.append)
    io.start()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not dead:
        time.sleep(0.05)
    return io, got, dead


def test_a_sound_card_that_stops_answering_is_reported():
    io, got, dead = run(1.0, 15)
    assert b"A" in got
    assert dead == ["the sound card stopped answering"]
    io.close()


def test_a_working_sound_card_is_left_alone_and_close_ends_the_process():
    io, got, dead = run(60, 3)
    assert b"A" in got and not dead
    io.close()
    assert io.p.wait(5) == 0


def test_quiet_mic_does_not_pile_up(monkeypatch):
    monkeypatch.setattr(voiceio._Turn, "_load", lambda self: None)
    t = voiceio._Turn()
    for _ in range(60000):                     # ten minutes of 10 ms frames
        t.add(bytes(320))
    assert len(t.audio) <= 2 * t.KEEP


def test_a_damaged_turn_model_is_fetched_again(tmp_path, monkeypatch):
    good = b"model"
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setattr(turnend, "SHA", hashlib.sha256(good).hexdigest())

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return good
    monkeypatch.setattr(turnend.urllib.request, "urlopen", lambda *a, **k: Reply())
    p = turnend.path()
    p.parent.mkdir(parents=True)
    p.write_bytes(b"junk")
    assert turnend.fetch().read_bytes() == good


def test_open_mic_keeps_the_app_out_of_crash_reports_and_gives_it_back(monkeypatch, tmp_path):
    """Their words and sound sit in the app while /voice is on, so a crash dump must leave its memory out then."""
    from autogod_code import voiceio
    f = tmp_path / "filter"
    f.write_text("33\n")
    real = open

    def fake(path, *a, **k):
        return real(f if path == "/proc/self/coredump_filter" else path, *a, **k)
    monkeypatch.setattr("builtins.open", fake)
    was = voiceio._no_dumps()
    assert was == "33" and f.read_text() == "0"
    voiceio._no_dumps(was)
    assert f.read_text() == "33"
