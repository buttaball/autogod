"""On the first go it types only their words, and sends only when asked. Made-up pages and sentences."""
import pytest

from autogod_code import hands

C = hands.Cmd
CHAT = ("Focused: Opera GX: Rooms - Opera\n-- in that window --\n[1] entry \"Message the room = ''\"\n[2] button 'Send'\n"
        "[3] button 'Reply'\n[4] button 'Post'\n")
FIND = "Focused: Opera GX: Shop - Opera\n-- in that window --\n[1] entry \"Search the shop = ''\"\n"


def checked(cmds, said, page=CHAT):
    return hands.only_his(cmds, said, page)


@pytest.mark.parametrize("said, typed", [
    ("reply to nadia", "sure, seven is fine by me"),
    ("open the thread", "count me in, see you there"),
    ("email my landlord", "landlord@example.org"),
])
def test_made_up_words_are_not_typed(said, typed):
    out = checked([C("click", "", 1), C("type", typed), C("press", "enter")], said)
    assert [c.kind for c in out] == ["click", "say"]


@pytest.mark.parametrize("said, typed", [
    ("type running ten minutes late", "running ten minutes late"),
    ("tell them i'm running late", "I'm running late"),
    ("ask if she's free", "are you free?"),
    ("write q u i n n in there", "Quinn"),
    ("put sam at example dot com in the box", "sam@example.com"),
    ("search for you tube", "youtube"),
    ("type twelve hundred", "1200"),
    ("go to the weather site", "weather.gov"),
])
def test_his_words_however_they_are_written_are(said, typed):
    assert C("type", typed) in checked([C("type", typed)], said)


@pytest.mark.parametrize("said, sends", [
    ("say i'm on my way", True), ("reply on my way", True), ("tell them on my way", True), ("type on my way and send it", True),
    ("type on my way", False), ("put on my way in the box", False), ("type on my way but don't send it", False),
])
def test_it_sends_only_when_asked(said, sends):
    for last in (C("click", "", 2), C("press", "enter")):
        assert (last in checked([C("click", "", 1), C("type", "on my way"), last], said)) is sends, last


def test_a_remark_is_not_posted():
    assert checked([C("click", "", 4)], "what a nice bike")[0].kind == "say"
    assert checked([C("click", "", 3)], "reply to that one") == [C("click", "", 3)]


def test_what_goes_in_a_search_may_be_put_its_way():
    cmds = [C("click", "", 1), C("type", "soft lamp for reading"), C("press", "enter")]
    assert checked(cmds, "find me something to read by", FIND) == cmds


def test_enter_still_searches():
    cmds = [C("click", "", 1), C("type", "desk lamp"), C("press", "enter")]
    assert checked(cmds, "find me a desk lamp", FIND) == cmds


def test_he_can_leave_the_words_to_us():
    from autogod_code import hands as h
    page = "Focused: Chat: Juniper\n-- in that window --\n[4] entry \"Message = ''\"\n[5] button 'Send'"
    made = [h.Cmd("type", "you are doing great"), h.Cmd("press", "enter")]
    assert h.only_his(made, "tell him something nice", page) == [h.Cmd("help")]
    assert h.only_his(made, "reply to juniper", page)[-1].kind == "say"


def test_a_box_he_said_nothing_for_is_left_alone():
    from autogod_code import hands as h
    form = "Focused: Opera: Game Jam\n-- in that window --\n    (the web page starts here)\n[1] entry \"Full name = ''\"\n[2] entry \"Email = ''\"\n[3] spin button 'Month Arrival date'\n[4] combo box 'T-shirt size'"
    C = h.Cmd
    got = h.only_his([C("click", "", 1), C("type", "Sam Rivers"), C("click", "", 3), C("type", "03/20/2027"), C("click", "", 4)], "Sign me up. Name is Sam Rivers, large shirt.", form)
    assert got == [C("click", "", 1), C("type", "Sam Rivers"), C("click", "", 4)]
