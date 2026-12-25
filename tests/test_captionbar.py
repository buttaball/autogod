"""The /voice caption bar over the desktop (captionbar.py, ui/capbar.py): what it shows and when it goes away."""
from autogod_code import captionbar
from autogod_code.ui import capbar


def test_it_shows_his_words_then_the_answer_word_by_word_and_fades():
    now = [100.0]
    w = captionbar.Words(lambda: now[0])
    assert w.alpha() == 0
    w.take({"you": "open  the door"})
    assert w.you == "open the door" and w.alpha() == 1
    w.take({"said": "It is open.", "k": 1})
    assert (w.you, w.said) == ("open the door", "It is")
    w.take({"said": "", "k": -1})                          # the speaker saying it is done: the words stay a moment
    assert w.said == "It is"
    now[0] += captionbar.HOLD + captionbar.FADE / 2
    assert 0 < w.alpha() < 1
    now[0] += 1
    assert w.alpha() == 0
    w.take({"you": "and close it"})                        # a new exchange clears the old answer
    assert w.said == "" and w.alpha() == 1


def test_no_screen_no_bar_and_a_dead_one_is_no_problem(monkeypatch):
    b = capbar.CapBar()
    monkeypatch.setattr(capbar, "possible", lambda: False)
    b.on = True
    b.start()
    b.you("hello"), b.said("hi there", 0), b.close()
    assert b.p is None

    class Dead:
        class stdin:
            fileno = staticmethod(lambda: 999999)          # its pipe is gone
            close = staticmethod(lambda: None)

        def wait(self, secs): return 0
    b.p = Dead()
    b.you("hello")
    assert b.p is None
