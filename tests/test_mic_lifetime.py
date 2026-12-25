"""A mic stream is never freed while PortAudio may still call it."""
import gc
import sys
import threading
import types

from autogod_code import voice


class FakeStream:
    made = []

    def __init__(self, callback=None, close_fails=False, **kw):
        self.callback, self.stopped, self.closed, self.stops = callback, False, False, 0
        self.close_fails = FakeStream.close_fails
        FakeStream.made.append(self)

    def start(self):
        pass

    def stop(self):
        self.stops += 1
        self.stopped = True

    def close(self):
        if self.close_fails:
            raise RuntimeError("PaErrorCode -9999")
        self.closed = True


def _fake_sd(monkeypatch):
    FakeStream.made, FakeStream.close_fails = [], False
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(RawInputStream=FakeStream))


def test_open_streams_are_held_until_closed(monkeypatch):
    _fake_sd(monkeypatch)
    t = voice.Talk("x:1")
    t.open()
    st = FakeStream.made[0]
    assert st in voice._OPEN
    del t
    gc.collect()
    assert st in voice._OPEN, "dropped without a close: still held, so the garbage pass can't free it under PortAudio"
    voice._OPEN.discard(st)


def test_release_closes_once_and_lets_go(monkeypatch):
    _fake_sd(monkeypatch)
    t = voice.Talk("x:1")
    t.open()
    st = FakeStream.made[0]
    ts = [threading.Thread(target=t._close_mic) for _ in range(8)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert st.closed and st.stops == 1 and st not in voice._OPEN and t.stream is None
    assert t.closing
    st.callback(b"\0\0" * 160, 160, None, None)          # a late callback does nothing
    assert t.n == 0


def test_a_failed_close_stays_held(monkeypatch):
    _fake_sd(monkeypatch)
    FakeStream.close_fails = True
    t = voice.Talk("x:1")
    t.open()
    t.release()
    assert FakeStream.made[0] in voice._OPEN
    voice._OPEN.discard(FakeStream.made[0])


def test_a_talk_that_times_out_closes_its_mic():
    """/voice soak: 30 s of quiet timed the speech socket out and the mic stayed open, one more each time."""
    import socket as _socket

    from autogod_code import voice

    class Quiet:
        def settimeout(self, t):
            pass

        def recv(self, n):
            raise _socket.timeout("timed out")

        def close(self):
            pass

    closed = []
    t = voice.Talk("x", on_text=lambda text, final: None)
    t._close_mic = lambda: closed.append(True)
    t._read(Quiet())
    assert closed, "the mic is closed when the talk ends on a timeout"
