"""/voice captions: one spoken sentence at a time under their words."""
from autogod_code.ui.captions import FADE_IN, FADE_OUT, Captions


def _say(c, t, sentence):
    for k in range(len(sentence.split())):
        t[0] += 0.2
        c.said(sentence, k)


def _shown(c):
    return [" ".join(w for w, _, _ in ln) for ln in c.frame()]


def test_each_sentence_replaces_the_last_and_his_words_hold_still():
    t = [0.0]
    c = Captions(clock=lambda: t[0])
    c.width, c.rows = 40, 6
    c.you("how much space is left on atlas", True)
    _say(c, t, "Checking atlas now.")
    _say(c, t, "Atlas has forty gigabytes free.")
    t[0] += FADE_OUT / 2
    mid = c.frame()
    assert [b for _, b, _ in mid[0]] == [1.0] * 7, "his words stay at full strength while the old sentence fades"
    t[0] += FADE_OUT + FADE_IN
    assert _shown(c) == ["how much space is left on atlas", "", "Atlas has forty gigabytes free."]


def test_a_new_question_clears_everything():
    t = [0.0]
    c = Captions(clock=lambda: t[0])
    c.you("first question", True)
    _say(c, t, "First answer.")
    c.you("second question", True)
    t[0] += FADE_OUT + FADE_IN
    assert _shown(c) == ["second question"]
