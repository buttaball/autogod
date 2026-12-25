"""Every part of what they said is carried out, and same-named buttons say whose they are. Made-up pages and sentences."""
import pytest

from autogod_code import hands

C = hands.Cmd
PAGE = ("Focused: Opera GX: Planner - Opera\n[1] button 'Mute'\n[2] link 'Inbox'\n[3] entry \"Search the list = ''\"\n[4] button 'Save'\n"
        "[5] switch 'Dark theme'\n[6] link 'Calendar'\n[7] button '(no name)'\n")


def left(cmds, said, page=PAGE):
    out = hands.whole_of_it(cmds, said, page)
    if out == cmds:
        return None
    assert out[-1].kind == "look"
    return out[-1].arg


@pytest.mark.parametrize("cmds, said, still", [
    ([C("media", "pause")], "Pause the song and open the calendar.", "open the calendar"),
    ([C("scroll", "down", 9)], "Scroll down and archive the newsletter.", "archive the newsletter"),
    ([C("press", "ctrl+w")], "Close this tab, then open my inbox.", "open my inbox"),
    ([C("click", "", 2), C("click", "", 5)], "Open the inbox, turn on dark theme and mute the tab.", "mute the tab"),
    ([C("click", "", 3), C("type", "invoices"), C("press", "enter")], "Search for invoices and then open the calendar.", "open the calendar"),
    ([C("type", "see you at noon")], "Type see you at noon and send it.", "send it"),
])
def test_what_is_left_is_carried_on_with(cmds, said, still):
    assert still in left(cmds, said).partition(" is done: now ")[2]


@pytest.mark.parametrize("cmds, said", [
    ([C("media", "pause")], "Pause the song."),
    ([C("media", "pause")], "Pause it, thanks man."),
    ([C("media", "pause")], "Pause it and don't close anything."),
    ([C("media", "pause")], "Pause it and do not open the inbox."),
    ([C("media", "pause")], "Pause it, no wait, open the inbox."),
    ([C("click", "", 2), C("click", "", 5)], "Open the inbox and turn on dark theme."),
    ([C("click", "", 3), C("type", "invoices"), C("press", "enter")], "Search for invoices."),
    ([C("click", "", 3), C("type", "invoices"), C("press", "enter")], "Click the box, type invoices and hit enter."),
    ([C("type", "see you at noon"), C("press", "enter")], "Type see you at noon and send it."),
    ([C("type", "salt and black pepper")], "Type salt and black pepper."),
    ([C("press", "ctrl+t"), C("type", "example.org"), C("press", "enter")], "Open a new tab and go to example.org."),
    ([C("press", "ctrl+c"), C("press", "ctrl+v")], "Copy that and paste it."),
    ([C("press", "ctrl+a"), C("press", "ctrl+c")], "Select everything and copy it."),
    ([C("volume", "up"), C("press", "f11")], "Make it louder and go full screen."),
    ([C("click", "", 7), C("click", "", 5)], "Open the gear and turn on dark theme."),        # a press with no name: can't be told
    ([C("click", "", 2), C("click", "", 6)], "Show me what I have this week."),
    ([C("click", "", 2), C("say", "Done.")], "Open the inbox and read me the first one."),
    ([C("click", "", 2), C("look", "the rest")], "Open the inbox and mute the tab."),
    ([C("nothing")], "Open the inbox and mute the tab."),
])
def test_what_was_all_done_is_left_alone(cmds, said):
    assert left(cmds, said) is None


SHOP = ("Focused: Opera GX: Garden - Opera\n[10] heading 'Spring picks'\n[11] link 'Clay Plant Pot'\n    $8.00\n[12] button 'Add to cart'\n"
        "[13] link 'Copper Watering Can'\n    $21.00\n[14] button 'Add to cart'\n[15] link 'Seed Starter Tray'\n    $5.00\n[16] button 'Add to cart'\n")


def test_each_button_says_whose_it_is():
    shown = hands.screen(SHOP)
    for n, item in ((12, "Clay Plant Pot"), (14, "Copper Watering Can"), (16, "Seed Starter Tray")):
        assert f"{n} button: Add to cart (for {item})" in shown
    assert "(for" not in hands.screen(SHOP.split("[13]")[0])              # only one of it
    rows = "[1] table cell 'Priya'\n[2] button 'Delete'\n[3] table cell 'Marco'\n[4] button 'Delete'\n"
    assert "Delete (for Priya)" in hands.screen(rows) and "Delete (for Marco)" in hands.screen(rows)


def test_no_owner_is_better_than_a_wrong_one():
    assert "(for" not in hands.screen("[1] button 'Close'\n[2] button 'Close'\n")                       # nothing between them
    assert "(for" not in hands.screen("    Item\n[2] button 'Buy'\n    Item\n[4] button 'Buy'\n")       # the same words over both
    assert "(for" not in hands.screen("[1] link 'Home'\n[2] link 'About us'\n[3] link 'Ferns'\n[4] link 'About us'\n")    # links, not buttons
    far = "[1] button 'Share'\n" + "".join(f"[{i}] link 'Story {i}'\n" for i in range(2, 40)) + "[40] button 'Share'\n"
    assert "(for" not in hands.screen(far)


def test_a_thing_named_by_its_row_counts_as_done():
    both = [C("click", "", 12), C("click", "", 14)]
    assert left(both, "Add the plant pot and grab the watering can.", SHOP) is None
    one = left(both, "Add the plant pot, add the watering can, and add the seed tray.", SHOP)
    assert one.endswith("now add the seed tray, or nothing if that is done too)")


def test_an_answer_can_never_be_empty():
    do = hands.SHAPE["json_schema"]["schema"]["properties"]["do"]
    assert do["minItems"] == 1 and hands.read('{"do": ["nothing"]}') == [C("nothing")] and hands.read('{"do": []}') is None


@pytest.mark.parametrize("cmds, said", [
    ([C("media", "next")], "Skip this song."),
    ([C("media", "pause")], "Go ahead and pause it."),
    ([C("media", "pause")], "Hold on, pause it for a second."),
    ([C("media", "pause")], "Pause it and let me think."),
    ([C("scroll", "down", 9)], "Come on, scroll down, I wanna see."),
    ([C("volume", "mute")], "Mute it, my mom is calling."),
    ([C("press", "alt+left")], "Nah, that's wrong, go back."),
    ([C("press", "alt+left")], "Go back and try again."),
    ([C("window", "close Files")], "Close files and we're good."),
])
def test_chatter_is_not_another_job(cmds, said):
    assert left(cmds, said) is None


def test_go_ahead_is_no_job_of_its_own():
    page = "Focused: Opera: Northwind\n-- in that window --\n    (the web page starts here)\n[1] entry 'Email'\n[2] button 'Log in'"
    for said in ("Go ahead and log in.", "go on and log in", "yeah go ahead, log in"):
        assert hands.whole_of_it([hands.Cmd("click", "", 2)], said, page) == [hands.Cmd("click", "", 2)], said
