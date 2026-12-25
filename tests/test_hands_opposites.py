"""The opposite of what they asked for is not pressed, and a look at an unchanged screen is an answer."""
import pytest

from autogod_code import hands

C = hands.Cmd
PAGE = ("Focused: Opera GX: Show - Opera\n-- in that window --\n[1] button 'Next track'\n[2] button 'Previous track'\n"
        "[3] button 'Hide sidebar'\n[4] button 'Show comments'\n[5] button 'Pause'\n")


@pytest.mark.parametrize("cmd, said, got", [
    (C("click", "", 1), "previous one", C("click", "", 2)),
    (C("click", "", 2), "next track", C("click", "", 1)),
    (C("click", "", 1), "next one", C("click", "", 1)),
    (C("media", "next"), "previous song", C("media", "previous")),
    (C("media", "pause spotify"), "resume spotify", C("media", "play spotify")),
    (C("click", "", 1), "next not previous", C("click", "", 1)),
])
def test_it_goes_the_way_he_said(cmd, said, got):
    assert hands.checked([cmd], said, PAGE) == [got]


def test_with_no_such_button_the_opposite_is_left_alone():
    assert hands.checked([C("click", "", 4)], "hide the comments", PAGE)[0].kind == "say"
    assert hands.checked([C("click", "", 4)], "show me how to hide them", PAGE) == [C("click", "", 4)]     # both words


def test_only_a_lone_look_at_the_same_screen_is_nowhere():
    look = [C("look", "the export button")]
    assert hands.nowhere(look, PAGE, PAGE.replace("[5]", "[9]"))[0].kind == "say"
    assert hands.nowhere(look, PAGE, PAGE + "[6] button 'Export'\n") == look
    both = [C("click", "", 1), *look]
    assert hands.nowhere(both, PAGE, PAGE) == both and hands.nowhere(None, PAGE, PAGE) is None
