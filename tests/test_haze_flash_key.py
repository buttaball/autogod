"""The Control Center haze: the flash step was overwritten by the loop variable, so the style cache was keyed by the
whole piece (one entry per cell, never shared) and never by the flash."""
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip


def test_style_cache_is_keyed_by_the_flash_step_not_the_cell(monkeypatch):
    from autogod_code.ui import haze
    w = haze.HazeStatic("")
    blank = Segment(" ", Style())
    pieces = tuple((x, 1.0, Style(), blank) for x in range(6))
    strip = Strip([Segment(" " * 6)], 6)
    monkeypatch.setattr(haze, "pulse_step", lambda: 0)
    w._stamp(strip, pieces, "######", [200] * 6, 0, 0)
    keys = list(w._haze_styles)
    assert keys and all(k[2] == 0 for k in keys)          # the third part is the flash step, a number
    assert len(keys) == 1                                 # six equal cells share one style
    monkeypatch.setattr(haze, "pulse_step", lambda: 3)
    w._stamp(strip, pieces, "######", [200] * 6, 0, 0)
    assert {k[2] for k in w._haze_styles} == {0, 3}       # a flash frame gets its own entry and ends with the flash
