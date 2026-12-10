"""Fast typing never becomes a hold-space talk (2026-12-09 first-run test: "Add a --shout flag" typed quickly came
out as "Addflag": three spaces inside 0.1 s read as a held space bar, which took back the words between them)."""
from autogod_code import voice


def test_letters_between_fast_spaces_keep_it_typing():
    h = voice.Hold()
    got = []
    for t in (0.0, 0.04, 0.08, 0.12):      # space, a letter, space, a letter... far faster than any repeat gap
        got.append(h.press(t))
        h.other()
    assert "hold" not in got and "held" not in got
    assert not h.holding


def test_key_repeat_is_still_a_hold():
    h = voice.Hold()
    assert [h.press(t) for t in (0.0, 0.5, 0.533, 0.566)] == ["first", "typing", "hold", "held"]
    assert h.other() is False and h.holding       # a key during a hold does not end it; letting go does


def test_other_reports_a_dropped_first_press():
    h = voice.Hold()
    assert h.other() is False                     # nothing pending
    h.press(0.0)
    assert h.other() is True and h.times == []
