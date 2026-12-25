"""Faults the practice table found: the code's checks left a right answer wrong. Made-up pages and sentences."""
import pytest

from autogod_code import hands

C = hands.Cmd
TOP = "Focused: Settings: Settings\n"


def checked(cmds, said, rows):
    return hands.checked(cmds, said, TOP + rows)


SWITCHES = ("[1] switch 'Wi-Fi' (checked)\n[2] switch 'Night light'\n[3] check box 'Weekly digest' (checked)\n"
            "[4] check box 'House rules'\n")


@pytest.mark.parametrize("cmds, said, stays", [
    ([1, 2], "turn off wi-fi and night light on", [1, 2]),
    ([1, 2], "turn wi-fi off then switch night light on", [1, 2]),
    ([3, 4], "check the weekly digest off and check the house rules", [3, 4]),
    ([3, 4], "uncheck the weekly digest check the house rules", [3, 4]),
    ([3], "go ahead and like check that weekly digest box off", [3]),
    ([1, 2], "turn on wi-fi and night light", [2]),
    ([2], "turn night light on", [2]),
    ([2, 3], "turn night light on and click weekly digest", [2, 3]),
])
def test_on_and_off_go_by_the_part_that_names_the_box(cmds, said, stays):
    assert [c.n for c in checked([C("click", "", n) for n in cmds], said, SWITCHES)] == stays


@pytest.mark.parametrize("n, said", [(1, "turn wi-fi on"), (2, "switch off the night light"), (3, "check the weekly digest")])
def test_what_is_so_already_is_left(n, said):
    assert checked([C("click", "", n)], said, SWITCHES)[0].kind == "say"


MENU = ("[1] link 'Sides'\n[2] heading 'Fries'\n[3] label '$4'\n[4] button '+'\n[5] heading 'Lemonade'\n[6] label '$3'\n[7] button '+'\n"
        "[8] link 'Lemonades'\n")


def test_the_links_above_a_menu_are_not_over_its_first_dish():
    menu = "[1] link 'Lemonade deals'\n" + MENU
    assert checked([C("click", "", 7)], "add the lemonade", menu) == [C("click", "", 7)]


def test_one_press_on_a_described_thing_is_not_asked_about():
    assert checked([C("click", "", 4)], "add the potato sticks", MENU) == [C("click", "", 4)]
    assert checked([C("click", "", 4), C("click", "", 4)], "add two eta mame", MENU)[0].kind == "say"


def test_two_sliders_get_two_numbers():
    rows = "[1] slider 'Speakers' = '30'\n[2] slider 'Microphone' = '40'\n"
    got = checked([C("click", "", 1), C("click", "", 2)], "set speakers to 50 and the mic to 70", rows)
    assert got == [C("set", "50", 1), C("set", "70", 2)]


def test_a_plus_that_counts_adds_no_look():
    assert checked([C("click", "", 7)], "add one of the lemonade please", MENU) == [C("click", "", 7)]


@pytest.mark.parametrize("said, by_code", [("bookmark this page for later", True), ("bookmark it actually print it", False),
                                           ("bookmark this and close it", False)])
def test_a_bookmark_with_more_in_the_breath_is_the_models(said, by_code):
    page = "Focused: Opera GX: A story - Opera\n[1] button 'Back'\n(the web page starts here)\n[2] heading 'A story'\n"
    assert (hands.at_once(said, page, "Opera GX") is not None) is by_code
