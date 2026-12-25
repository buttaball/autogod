"""The open-mic conversation (convo.py): cutting in, nodding, thinking, done. No sound, no network, a hand-set clock."""
from autogod_code import convo


class Host:
    def __init__(self):
        self.log, self.talking, self.busy, self.line = [], False, False, ""

    def speaking(self): return self.talking
    def working(self): return self.busy
    def saying(self): return self.line
    def asking(self): return False
    def waiting(self): return False
    def decided(self): pass
    def duck(self, on): self.log.append(("duck", on))

    def cut(self):
        self.log.append(("cut",))
        self.talking = False

    def send(self, t): self.log.append(("send", t))
    def quit_task(self): self.log.append(("quit",))
    def status(self, t): self.log.append(("status", t))
    def caption(self, t, final): pass
    def hearing(self, on): pass


class Hear:
    made: list = []

    def __init__(self, connect, on_text):
        self.on_text, self.got, self.over, self.dead = on_text, b"", False, False
        Hear.made.append(self)

    def audio(self, b): self.got += b
    def finish(self): self.over = True
    def cancel(self): self.dead = True


class Talk:
    def __init__(self, talking=False, busy=False, line=""):
        Hear.made = []
        self.t, self.h = 100.0, Host()
        self.h.talking, self.h.busy, self.h.line = talking, busy, line
        self.c = convo.Convo(self.h, None, clock=lambda: self.t, hear=Hear)

    def go(self, *ev):
        self.c.handle(*ev)
        self.c.tick()

    def says(self, text, final=False): self.go("text", Hear.made[-1], text, final)

    def wait(self, s):
        self.t += s
        self.c.tick()

    def whole(self, text, wait=3.0):
        self.go("start", b"\1\1")
        self.go("audio", b"\2\2")
        self.go("stop", None)
        self.says(text, True)
        self.wait(wait)
        return [x for x in self.h.log if x[0] != "duck"]


def test_finished_sentence_goes_fast_and_a_trailing_one_waits():
    a = Talk()
    a.go("start", b"")
    a.go("stop", None)
    a.says("Check the disk on atlas.", True)
    a.wait(0.1)
    assert not a.h.log, "not cut off the instant he breathes"
    a.wait(0.4)
    assert a.h.log == [("send", "Check the disk on atlas.")]
    b = Talk()
    b.go("start", b"")
    b.go("stop", None)
    b.says("Check the disk on atlas and", True)
    b.wait(1.2)
    assert not b.h.log
    b.wait(0.7)
    assert b.h.log == [("send", "Check the disk on atlas and")]


def test_going_on_after_a_pause_is_read_again_whole():
    a = Talk()
    a.go("start", b"\1\1")
    a.go("audio", b"\2\2")
    a.go("stop", None)
    a.go("audio", b"\0\0")                    # the pause, kept
    a.go("start", b"\1\1")                    # before the last words were even back
    a.go("audio", b"\3\3")
    assert len(Hear.made) == 2 and Hear.made[0].dead
    assert Hear.made[1].got == b"\1\1\2\2\0\0\3\3"
    a.go("text", Hear.made[0], "old", True)   # a late answer to the first half
    a.wait(5)
    assert not a.h.log, "he is still talking"
    a.go("stop", None)
    a.says("check atlas then saturn.", True)
    a.wait(1)
    assert a.h.log == [("send", "check atlas then saturn.")]


def test_cutting_in_ducks_at_once_and_stops_on_real_words():
    a = Talk(talking=True, line="The disk on atlas has plenty of room.")
    a.go("start", b"")
    assert a.h.log == [("duck", True)]
    a.says("No I meant")
    assert a.h.log[-1] == ("cut",)
    a.go("stop", None)
    a.says("No, I meant saturn.", True)
    a.wait(1)
    assert a.h.log[-1] == ("send", "No, I meant saturn.") and a.h.log.count(("cut",)) == 1


def test_nods_noise_and_echo_do_not_stop_it():
    for said in ("Yeah.", "Mm-hmm.", "Oh, okay, cool.", "", "disk on atlas has plenty"):
        a = Talk(talking=True, line="The disk on atlas has plenty of room.")
        assert a.whole(said) == [], said
        assert a.h.log[-1] == ("duck", False), said


def test_yes_is_an_answer_when_it_is_quiet():
    assert Talk().whole("Yeah.") == [("send", "Yeah.")]


def test_stop_words():
    assert Talk(talking=True).whole("Stop.") == [("cut",), ("cut",)] or Talk(talking=True).whole("Stop.")[0] == ("cut",)
    assert ("quit",) not in Talk(talking=True, busy=True).whole("Stop."), "talking over it: be quiet, keep working"
    assert ("quit",) in Talk(busy=True).whole("Stop.")
    assert ("quit",) in Talk(talking=True, busy=True).whole("Never mind.")
    assert ("quit",) not in Talk(busy=True).whole("Wait.")
    assert Talk(busy=True).whole("Stop the web service on Basement.")[-1][0] == "send"


def test_mid_task_words_reach_it_and_status_does_not_disturb_it():
    assert Talk(busy=True).whole("Also check saturn.") == [("send", "Also check saturn.")]
    assert Talk(busy=True).whole("How's it going?") == [("status", "How's it going?")]
    assert Talk(busy=True).whole("Okay cool.") == []


def test_dead_speech_server_ends_the_turn_quietly():
    a = Talk()
    a.go("start", b"")
    a.go("stop", None)
    for _ in range(convo.RETRIES):
        a.go("text", Hear.made[-1], None, True)
    a.wait(1)
    assert len(Hear.made) == convo.RETRIES and a.c.said is None and [x for x in a.h.log if x[0] == "send"] == []


def test_a_broken_link_is_read_again_from_the_start():
    a = Talk()
    a.go("start", b"\1\1")
    a.go("text", Hear.made[-1], None, True)         # refused while they talk
    a.go("audio", b"\2\2")
    a.go("stop", None)
    assert len(Hear.made) == 2 and Hear.made[1].got == b"\1\1\2\2" and Hear.made[1].over
    a.go("text", Hear.made[-1], None, True)         # and once more after
    a.says("Check atlas.", True)
    a.wait(1)
    assert a.h.log == [("send", "Check atlas.")]


def test_its_own_voice_misheard_is_still_its_own_voice():
    line = ("Atlas has about a hundred and forty gigabytes free, so you have plenty of room. "
            "The old model files are the first thing I would clear out.")
    for heard in ("Atlas has about a", "Atlas has about 148 bytes of free.", "Atlas has about 140 gigabytes for you."):
        assert convo.is_echo(heard, line), heard
    for his in ("No, I meant the other server.", "What about saturn?", "clear out the old model files", "Wait, stop.",
                "are the model files big", "is there plenty of room on saturn"):
        assert not convo.is_echo(his, line), his


def test_no_and_straight_on_stops_it_on_the_no():
    a = Talk(talking=True, line="Atlas has plenty of room.")
    a.go("start", b"")
    a.go("stop", None)
    first = Hear.made[-1]
    a.wait(0.1)
    a.go("start", b"")                                    # they went on before the words of the "No." were back
    assert Hear.made[-1] is not first and not first.dead
    a.go("text", first, "No.", True)
    assert ("cut",) in a.h.log and not [x for x in a.h.log if x[0] == "send"], "stops now, answers when he is done"
    a.go("stop", None)
    a.says("No. I meant the other server.", True)
    a.wait(3)
    assert a.h.log[-1] == ("send", "No. I meant the other server.")


def test_talking_that_came_back_without_words_is_read_once_more():
    loud, quiet = b"\x00\x10" * 8000, b"\x02\x00" * 8000
    for sound, reads in ((loud, 2), (quiet, 1)):
        a = Talk()
        a.go("start", sound)
        a.go("stop", None)
        a.says("", True)
        assert len(Hear.made) == reads, "a quiet noise is not him"
    a = Talk()
    a.go("start", loud)
    a.go("stop", None)
    a.says("", True)
    assert Hear.made[-1].got == loud and Hear.made[-1].over
    a.says("Pause it.", True)
    a.wait(1.0)
    assert a.h.log[-1] == ("send", "Pause it.")
    b = Talk()
    b.go("start", loud)
    b.go("stop", None)
    b.says("", True)
    b.says("", True)
    assert len(Hear.made) == 2 and b.c.said is None, "once, not for ever"


def test_a_speech_server_that_is_there_the_second_time():
    import socket
    ours, theirs = socket.socketpair()
    got, tried = [], []

    def connect():
        tried.append(1)
        return ours if len(tried) == 2 else None
    h = convo.Hear(connect, lambda _h, t, final: got.append((t, final)))
    h.audio(b"abcd")
    h.finish()
    theirs.settimeout(3)
    assert theirs.recv(10) == b"abcd" and len(tried) == 2 and not got
    h.cancel()
    theirs.close()


def test_his_yes_over_our_yes_or_no_is_heard():
    a = Talk()
    a.h.okay_up, got = (lambda: True), []
    a.h.at_okay = got.append
    a.h.speaking, a.h.saying = (lambda: True), (lambda: "I need your okay. It clicks Place order: this may spend money. Yes or no?")
    a.go("start", b"")
    a.go("stop", None)
    a.says("Yes.", True)
    a.wait(1.0)
    assert got == ["Yes."]
