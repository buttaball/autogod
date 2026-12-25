"""Talk back (speak.py): what gets read aloud, and that the audio streams, stops and fails quietly."""
from __future__ import annotations

import json
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from autogod_code import speak


def test_clean_strips_markdown_and_keeps_words():
    t = speak.clean("## Fix\n- run `systemctl status kokoro-tts`\n- **then** check [the log](http://x/y)")
    assert t == "Fix. run systemctl status kokoro-tts. then check the log."


def test_clean_code_and_tables_point_at_screen():
    assert speak.clean("Try this:\n```bash\nsudo reboot\n```") == "Try this: The details are on the screen."
    assert speak.clean("```\nonly code\n```") == "It's on the screen."
    assert speak.clean("| a | b |\n|---|---|\n| 1 | 2 |") == "It's on the screen."
    assert "sudo" not in speak.clean("Run it\n```\nsudo rm -rf /x\n")       # unclosed fence still dropped


def test_clean_drops_thinking_and_bare_urls():
    t = speak.clean("<think>secret plan</think>Open https://autogod.org now")
    assert t == "Open the link on screen now."


def test_clean_caps_long_answers_at_a_sentence():
    t = speak.clean("This is one sentence. " * 200, max_chars=300)
    assert t.endswith("sentence. The rest is on the screen.")
    assert len(t) < 360


def test_clean_empty():
    assert speak.clean("") == "" and speak.clean("   \n ") == ""


class _Out:
    """Stand-in for sounddevice.RawOutputStream: keeps what was written."""
    made: list = []

    def __init__(self, samplerate, channels, dtype, latency=None, device=None):
        assert (samplerate, channels, dtype) == (24000, 1, "int16")
        assert latency == speak.BUFFER          # the 35 ms default ran dry and dropped words on the rack
        self.device = device
        self.data, self.aborted, self.stopped = b"", False, False
        _Out.made.append(self)

    def start(self):
        pass

    def write(self, b):
        assert len(b) % 2 == 0              # whole samples only
        self.data += bytes(b)

    def stop(self):
        self.stopped = True

    def abort(self):
        self.aborted = True

    def close(self):
        pass


def _server(chunks: list[bytes], gap: float = 0.0):
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.end_headers()
            try:
                for c in chunks:
                    self.wfile.write(c)
                    self.wfile.flush()
                    time.sleep(gap)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _fake_sd(monkeypatch):
    _Out.made = []
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(RawOutputStream=_Out))


def test_speaker_streams_pcm_and_sends_voice(monkeypatch):
    _fake_sd(monkeypatch)
    srv, seen = _server([b"\x01\x02\x03", b"\x04\x05\x06"])       # odd split: a sample across two reads
    try:
        sp = speak.Speaker(f"http://127.0.0.1:{srv.server_port}/v1/audio/speech", "af_heart")
        assert sp.say("**Hello** there")
        sp.wait(5)
        assert sp.last_error == ""
        assert seen == [{"input": "Hello there.", "response_format": "pcm", "voice": "af_heart"}]
        assert _Out.made[0].data == b"\x01\x02\x03\x04\x05\x06" and _Out.made[0].stopped
    finally:
        srv.shutdown()


def test_speaker_stop_cuts_it_off(monkeypatch):
    _fake_sd(monkeypatch)
    srv, _ = _server([b"\x00" * speak.CHUNK] * 50, gap=0.05)       # ~2.5 s of sending
    try:
        sp = speak.Speaker(f"http://127.0.0.1:{srv.server_port}/v1/audio/speech")
        sp.say("long answer")
        time.sleep(0.3)
        assert sp.speaking
        sp.stop()
        sp.wait(2)
        assert not sp.speaking and (not _Out.made or _Out.made[0].aborted)
    finally:
        srv.shutdown()


def test_speaker_no_server_is_quiet(monkeypatch):
    _fake_sd(monkeypatch)
    sp = speak.Speaker("http://127.0.0.1:9/v1/audio/speech", timeout=1)
    assert sp.say("anyone there")
    sp.wait(5)
    assert sp.last_error and not _Out.made


def test_speaker_off_without_url_or_words():
    assert not speak.Speaker("").say("hi")
    assert not speak.Speaker("http://x").say("")


def test_config_reads_speak_keys(tmp_path, monkeypatch):
    from autogod_code import config
    raw = {"speak_url": " http://127.0.0.1:11472/v1/audio/speech ", "speak_voice": "af_heart"}
    p = tmp_path / "config.yaml"
    p.write_text(json.dumps(raw))                 # JSON is YAML
    monkeypatch.setattr(config, "CONFIG", p)
    cfg = config.load()
    assert cfg.speak_url == "http://127.0.0.1:11472/v1/audio/speech" and cfg.speak_voice == "af_heart"


def test_speaker_device_name_or_number(monkeypatch):
    _fake_sd(monkeypatch)
    srv, _ = _server([b"\x00\x00"])
    try:
        url = f"http://127.0.0.1:{srv.server_port}/v1/audio/speech"
        for dev, want in (("rack_speaker", "rack_speaker"), ("4", 4), ("", None)):
            sp = speak.Speaker(url, device=dev)
            sp.say("hi")
            sp.wait(5)
            assert _Out.made[-1].device == want, (dev, _Out.made[-1].device)
    finally:
        srv.shutdown()


def test_mic_device_reaches_the_stream(monkeypatch):
    from autogod_code import voice
    got = []

    class _In:
        def __init__(self, **kw):
            got.append(kw.get("device"))

        def start(self):
            pass
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(RawInputStream=_In))
    for dev, want in (("rack_mic", "rack_mic"), ("3", 3), ("", None)):
        voice.Talk("", device=dev).open()
    assert got == ["rack_mic", 3, None]


def test_config_reads_device_keys(tmp_path, monkeypatch):
    from autogod_code import config
    p = tmp_path / "config.yaml"
    p.write_text(json.dumps({"speaker_device": " rack_speaker ", "mic_device": "rack_mic"}))
    monkeypatch.setattr(config, "CONFIG", p)
    cfg = config.load()
    assert (cfg.speaker_device, cfg.mic_device) == ("rack_speaker", "rack_mic")


def test_each_sentence_is_its_own_request_and_words_light_in_order(monkeypatch):
    _fake_sd(monkeypatch)
    srv, seen = _server([b"\x00\x00" * 2400])          # 0.1 s of audio per sentence
    try:
        lit = []
        sp = speak.Speaker(f"http://127.0.0.1:{srv.server_port}/v", on_word=lambda s, k: lit.append((s, k)))
        sp.say("Check the brain. Then the cable!")
        sp.wait(5)
        assert [b["input"] for b in seen] == ["Check the brain.", "Then the cable!"]
        assert lit[0] == ("Check the brain.", 0) and lit[-1] == ("Then the cable!", 2)
        per = {}
        for s_, k in lit:
            per.setdefault(s_, []).append(k)
        assert all(ks == sorted(ks) for ks in per.values())
    finally:
        srv.shutdown()


def test_steps_wait_their_turn_and_only_the_newest_waits(monkeypatch):
    _fake_sd(monkeypatch)
    srv, seen = _server([b"\x00\x00" * 4800], gap=0.0)
    try:
        done = []
        sp = speak.Speaker(f"http://127.0.0.1:{srv.server_port}/v", on_done=lambda: done.append(1))
        sp.step("Checking the brain")
        sp.step("Reading the log")            # waits
        sp.step("Pinging atlas")              # replaces the one waiting
        sp.wait(5)
        sp.wait(5)
        assert [b["input"] for b in seen] == ["Checking the brain.", "Pinging atlas."]
        assert done
    finally:
        srv.shutdown()


def test_word_times_spread_by_syllables():
    t = speak.word_times("a reasonably long word", 3.0)
    assert t[0] == 0 and t == sorted(t) and t[-1] < 3.0
    assert t[2] - t[1] > t[1] - t[0]            # "reasonably" takes longer than "a"


def test_level_now_follows_what_is_heard(monkeypatch):
    """The /voice orb reads the loudness of the audio coming out now, not of what was just fetched."""
    import time
    from autogod_code import speak
    sp = speak.Speaker("http://127.0.0.1:9/v1/audio/speech")

    class Out:
        latency = 0.2
    loud = (b"\x00\x40" * (speak.RATE // 10))             # 0.1 s at half scale
    sp._note_levels(Out(), loud)
    assert sp.level_now() == 0.0, "still in the speaker's buffer"
    time.sleep(0.25)
    assert sp.level_now() > 0.8
