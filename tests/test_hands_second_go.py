"""The hands finish a job for the screen themselves: what the quick answer is stuck on gets a second go in the same
conversation, and only real work reaches the big model. All fakes."""
import asyncio
from types import SimpleNamespace

import pytest

from autogod_code import hands
from autogod_code.ui.lane import Lane

C = hands.Cmd
SHOP = ("GNOME on Wayland. Open windows: Opera GX: Shop\nFocused: Opera GX: Shop\n-- in that window --\n"
        "    (the web page starts here)\n[7] link 'Red bike $90'\n[8] link 'Blue bike $70'\n[9] button 'Buy now'")


@pytest.mark.parametrize("said", ["What's this page about?", "Which is cheapest?", "Is there a login here?", "How much is the blue bike?"])
def test_a_question_the_page_answers(said):
    assert hands.asks_page(said, SHOP)


@pytest.mark.parametrize("said", ["What's the capital of France?", "What do you think about this?", "What's the weather today?",
                                  "Which branch is this repo on?", "Open the first one.",
                                  "Read this and write me a summary.",
                                  "Do not disturb, switch it on.", "What's the cookie policy, open it."])
def test_a_question_that_is_not_about_the_page(said):
    assert not hands.asks_page(said, SHOP)


def test_no_window_no_page_question():
    assert not hands.asks_page("What's this page about?", "Focused: nothing (the desktop or a GNOME menu)")


def test_the_second_go_never_touches_the_system_prompt():
    talk = hands.Talk("Opera GX", "comet")
    talk.put(SHOP, "find the green bike")
    talk.got('{"do":["help"]}')
    messages = talk.put(SHOP, "find the green bike", hard="it looked like more than the quick try could do")
    assert messages[0]["content"] == hands.Talk("Opera GX", "comet").system
    assert "it looked like more" in messages[-1]["content"] and "On the screen now" not in messages[-1]["content"]


def test_the_second_go_gets_what_the_list_cut_out():
    long = SHOP + "".join(f"\n[{n}] link 'Bike number {n} {'x' * 60}'" for n in range(10, 200))
    talk = hands.Talk("Opera GX")
    talk.put(long, "which is cheapest")
    assert "Bike number 150 " not in talk.messages[-1]["content"]
    assert "Bike number 150 " in talk.put(long, "which is cheapest", hard="stuck")[-1]["content"]


def test_the_second_go_types_only_his_words():
    typed = [C("click", "", 7), C("type", "testuser"), C("press", "enter")]
    assert [c.kind for c in hands.his(typed, "log me in")] == ["click", "say"]
    for said, what in (("search for blue bikes", "blue bikes"), ("go to example dot com", "example.com"), ("twelve times nine", "12*9"), ("a timer for ten minutes", "10")):
        assert hands.his([C("type", what)], said) == [C("type", what)]


def test_a_later_answer_to_talk_types_and_closes_nothing():
    assert hands.tame([C("type", "my tooth")]) == [C("help")] and hands.tame([C("window", "close")]) == [C("help")]
    find = [C("press", "ctrl+f"), C("type", "tooth")]
    assert hands.tame(find) == find and hands.tame([C("click", "", 7)]) == [C("click", "", 7)]


def test_words_answer_a_question_and_nothing_else():
    say = [C("say", "Blue.")]
    assert hands.only(say, "which is cheapest", True) == say and hands.only(say, "my tooth hurts") == [C("help")]
    assert hands.only([C("say", "x"), C("click", "", 9)], "which is cheapest", True) == [C("say", "x")]


def test_what_it_says_when_it_cannot():
    assert hands.stuck([], "scrolling didn't turn it up") == "I looked at what's on the screen, but scrolling didn't turn it up."
    assert hands.stuck(["scrolled down"], "x.") == "I scrolled down, but x."


def _lane(answers):
    """A lane whose card answers from a list, on a screen that never changes. What it was asked and what it said."""
    lane = Lane(SimpleNamespace(_duplex=lambda: None, eye=SimpleNamespace(bar=SimpleNamespace(doing=lambda *a: None))))
    asked, said = [], []

    async def ask(page, text="", left="", half=False):
        asked.append(lane.hard)
        lane.hard = ""
        lane.talk = None
        return answers.pop(0)

    async def nothing(*a, **k):
        return "", None

    async def see(*a, **k):
        return SHOP
    lane._ask, lane._heard, lane._see, lane._settled = ask, nothing, see, see
    lane._hands_seat = lambda: ("seat", "qwen")
    lane._finish = lambda text, out, aloud=False: said.append((out, aloud))
    return lane, asked, said


def test_help_on_a_screen_job_gets_a_second_go_that_answers():
    lane, asked, said = _lane([[C("help")], [C("say", "The blue one, $70.")]])
    assert asyncio.run(lane._hands("which is cheapest", "desk", False, True)) is True
    assert asked[0] == "" and asked[1] and said == [("The blue one, $70.", True)]


def test_real_work_still_reaches_the_big_model():
    lane, asked, said = _lane([[C("help")], [C("help")]])
    assert asyncio.run(lane._hands("click through and write me a report", "desk")) is False
    assert len(asked) == 2 and not said


def test_talk_that_was_not_for_the_screen_gets_no_second_go():
    lane, asked, said = _lane([[C("help")]])
    assert asyncio.run(lane._hands("my tooth is killing me", "desk", False)) is False
    assert asked == [""] and not said


def test_it_says_what_is_in_the_way_when_it_cannot():
    lane, asked, said = _lane([[C("look", "the green bike")]] * 9)
    assert asyncio.run(lane._hands("click the green bike", "desk")) is True
    assert said and said[0] == ("I don't see that here.", True)
    assert len(asked) <= hands.MAX_LOOKS + hands.HARD_LOOKS


WIKI = "GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: Wikipedia, the free encyclopedia - Opera"


def test_more_than_opening_goes_on_in_the_app():
    opened = [C("open", "Clocks")]
    assert [c.kind for c in hands.checked(opened, "Set a timer for ten minutes.", WIKI)] == ["open", "look"]
    for said in ("Open the clock.", "Pull up the clocks app for me.", "Open my calendar too."):
        assert hands.checked(opened, said, WIKI) == opened, said


def test_a_settings_page_is_the_computers_unless_settings_are_in_front():
    assert hands.my_settings("Go to the sound settings.", WIKI) == "Open Settings and go to Sound."
    for said, page in (("Go to the sound settings.", "Focused: Opera GX: Settings - YouTube"), ("Go to the video settings.", WIKI),
                       ("Open the sound settings on this video.", WIKI)):
        assert hands.my_settings(said, page) == said


def test_the_top_post_is_not_the_name_of_the_page():
    page = ("GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: PC Gaming - Opera\n-- in that window --\n"
            "    (the web page starts here)\n[1] link 'PC Gaming'\n[2] link 'Read the rules before you post here please'\n"
            "[3] link 'My new build finally posts after a week'\n[4] link 'Which card should I get for this monitor'")
    assert hands.checked([C("click", "", 1)], "Open the top post.", page)[0].n == 3
    assert hands.checked([C("click", "", 1)], "Open the second post.", page)[0].n == 4
    assert hands.checked([C("click", "", 4)], "Open the top post.", page)[0].n == 4


@pytest.mark.parametrize("said", ["What am I looking at right now?", "What's on my screen?", "What's this?"])
def test_the_screen_itself_is_a_page_question(said):
    assert hands.asks_page(said, WIKI)


def test_todays_facts_go_on_at_once():
    assert hands.look_up("What's the weather in Seattle rn?", WIKI)
    assert not hands.look_up("Open the weather.", WIKI) and not hands.look_up("What's the forecast on this page?", WIKI)
    assert not hands.look_up("What's the weather like?", "Focused: Opera GX: Seattle weather - Opera")


def test_a_command_heard_as_done_is_still_a_command():
    assert hands.heard("Eight closed the calculator.") == "close the calculator."
    assert hands.heard("Paused it") == "pause it"
    for x in ("I opened the door", "eight people died", "Closed captions on"):
        assert hands.heard(x) == x


def test_what_was_minimized_comes_back():
    C = hands.Cmd
    assert hands.back_up("Bring it back up.", [C("window", "minimize Opera GX")]) == [C("open", "Opera GX")]
    assert hands.back_up("Bring it back up.", [C("scroll", "up", 3)]) is None


def test_a_search_in_the_pages_own_box_is_told_as_one():
    assert hands.told(["pressed Search Google Maps", 'typed "coffee"', "pressed enter"]) == "searched for coffee"
    page = "[4] entry 'Search with DuckDuckGo' = '' (focused)"
    assert hands.told(hands.as_search(['typed "tech news"', "pressed enter"], page)) == "searched for tech news"
    assert hands.told(['typed "hi"', "pressed enter"]) == 'typed "hi", pressed enter'


def test_a_page_that_wants_a_person_says_so():
    assert "yours" in hands.wall("Focused: Opera GX: Reddit - Prove your humanity - Opera")
    assert not hands.wall("Focused: Opera GX: Captcha - Wikipedia")


@pytest.mark.parametrize("answer", ['{"do": [{"do": "say", "text": "Name and email."}]}', '{"do":["say Name and email."]}',
                                    "Name and email.", '{"do": [{"do": [{"say": "Name and email."}]}]}', '```json\n{"do":["say Name and email."]}\n```'])
def test_an_answer_to_a_question_in_any_shape(answer):
    cmds, kept = hands.spoken(answer)
    assert cmds == [C("say", "Name and email.")] and kept == '{"do": ["say Name and email."]}'


def test_a_long_answer_is_cut_not_thrown_away():
    long = [C("say", "One. " + "Two words here. " * 40)]
    got = hands.short(long)[0].arg
    assert len(got) <= hands.HARD_SAY and got.endswith("here.") and hands.checked(hands.short(long), "what's this", WIKI, hands.HARD_SAY)


@pytest.mark.parametrize("answer", ['{"do":["say":"Name and email."]}', '{"do":[{"say","Name and email."}]}',
                                    '{"do":[{"do":"say","text":"Name and email."]}'])
def test_broken_shapes_of_an_answer_are_still_read(answer):
    assert hands.spoken(answer)[0] == [C("say", "Name and email.")]


def test_half_an_answer_is_none():
    assert hands.spoken('{"do": ["say Na')[0] is None


def test_when_why_and_the_gist_are_about_the_page():
    """It had "born on June 23, 1912" after 1.5 s, and the big model was asked anyway: 10.6 s."""
    page = "Focused: Opera GX: Alan Turing - Wikipedia - Opera\n[4] link 'Biography'"
    for x in ("When was this dude born again?", "how did he die", "give me the gist of this article", "sum it up"):
        assert hands.asks_page(x, page), x
    for x in ("when is my next class", "how does a transformer work", "write a summary of the french revolution", "what time is it"):
        assert not hands.asks_page(x, page), x


DUCK = ("GNOME on Wayland. Open windows: x\nFocused: Opera GX: DuckDuckGo - Protection. Privacy. - Opera\n[14] entry \"Address field = 'https://duckduckgo.com'\"\n"
        f"{hands.PAGE_FROM}\n[49] entry \"Search with DuckDuckGo = ''\"\n")


def test_an_address_goes_in_the_address_bar():
    C, enter = hands.Cmd, hands.Cmd("press", "enter")
    got = hands.checked([C("click", "", 49), C("type", "reddit.com/r/pcgaming"), enter], "pull up the pc gaming subreddit", DUCK)
    assert got[:3] == [C("press", "ctrl+l"), C("type", "reddit.com/r/pcgaming"), enter]
    got = hands.checked([C("click", "", 49), C("type", "coffee shops"), enter], "look for coffee shops", DUCK.replace("DuckDuckGo - Prot", "GitHub - Prot"))
    assert got[0].kind == "click"


def test_a_number_is_looked_up_on_the_newest_screen():
    moved = DUCK.replace("[49]", "[52]")
    assert hands.now_at(49, DUCK, DUCK) == 49
    assert hands.now_at(49, DUCK, moved) == 52
    assert hands.now_at(49, DUCK, DUCK.split("[49]")[0]) == 0


def test_with_no_window_the_browser_is_opened_once(monkeypatch):
    monkeypatch.setattr("autogod_code.instant.browser", lambda: "Opera GX")
    nothing = "GNOME on Wayland. Open windows: none\nFocused: nothing (the desktop or a GNOME menu)"
    lane, asked, said = _lane([[C("open", "Opera GX"), C("press", "ctrl+t"), C("type", "youtube.com"), C("press", "enter")]])
    calls = []

    async def see(*a, **k):
        return nothing

    async def tool(server, name, args):
        calls.append((name, args.get("url")))
        return SimpleNamespace(ok=True, text="opened Opera GX: its window is up", status="OK")
    lane._see, lane._tool = see, tool
    assert asyncio.run(lane._hands("open youtube", "desk")) is True
    assert calls == [("app", "https://youtube.com")]


def test_an_answer_that_gives_up_without_trying_gets_a_second_go():
    lane, asked, said = _lane([[C("say", "I don't have a built-in timer. Would you like me to open one?")], [C("say", "Done.")]])
    assert asyncio.run(lane._hands("set a timer for ten minutes", "desk")) is True
    assert len(asked) == 2 and "tried nothing" in asked[1] and said[-1][0] == "Done."
    assert not hands.gave_up([C("say", "What should it be called?")]) and not hands.gave_up([C("say", "It's already muted.")])


def test_my_thing_that_is_on_the_page_is_a_page_question():
    page = "Focused: Opera GX: March 2027 - Planner - Opera\n[47] section '15 · Midterm: Data Structures 10 AM'"
    assert hands.asks_page("when's my midterm", page)
    assert not hands.asks_page("when's my dentist", page) and not hands.asks_page("what time is it", page)


def test_nothing_done_is_never_told_as_done():
    """"The calculator is closed now", with the calculator still there."""
    for x in ("The calculator is closed now; the result was 34.56 dollars.", "It's muted.", "I've opened it.", "All done."):
        assert hands.claims(x), x
    for x in ("It's already open.", "The page has three results.", "He was born in 1912.", "There is no close button here."):
        assert not hands.claims(x), x


def test_what_a_mumbled_close_the_is_heard_as():
    assert hands.heard("I had closed the calculator.") == "close the calculator."
    assert hands.heard("I'd close the calendar.") == "close the calendar."
    assert hands.heard("I closed the deal") == "I closed the deal"


def test_a_search_on_a_search_engines_home_page_goes_in_the_bar():
    C, enter = hands.Cmd, hands.Cmd("press", "enter")
    got = hands.checked([C("click", "", 49), C("type", "tech news"), enter], "show me the tech news", DUCK)
    assert got[:3] == [C("press", "ctrl+l"), C("type", "tech news"), enter]


def test_a_headline_is_not_a_send_button():
    from autogod_code import danger
    top = "Copper Rally Sends Obscure Chilean Stock Fund Up 70% But Everyone Missed It"
    news = "Focused: Opera GX: Top stories - Opera\n    (the web page starts here)\n" + "".join(f"[{n}] link 'A long enough headline about thing number {n}'\n" for n in range(1, 10))
    assert danger._desktop("click", {"id": 20}, news + f"[20] link '{top}'\n") == danger._INPUT and danger._press("link", top), "only on a page of headlines"
    for role, x in (("link", "Send message"), ("button", "Send the message to everyone in this group right now"), ("link", "Delete my account and all of its data for good"),
                    ("link", "Pay your bill in full today and save on fees")):
        assert danger._press(role, x), x


def test_an_error_box_that_came_up_is_said():
    page = ("GNOME on Wayland. Open windows: x\nFocused: org.gnome.Nautilus: Home\n-- in that window --\n[20] alert 'Oops! Something went wrong.'\n"
            "    Unable to find “/home/you/Downloads”. Please check the spelling and try again.\n    Oops! Something went wrong.\n[21] button 'OK' (focused)\n")
    assert hands.trouble(page) == "Hold on, it didn't take. It says: Unable to find /home/you/Downloads."
    assert not hands.trouble(page, page), "it was there before"
    assert not hands.trouble(page.replace("Oops! Something went wrong.", "Save changes?").replace("Unable to find", "Changes to"))


def test_the_activities_search_is_the_super_key():
    C = hands.Cmd
    page = "Focused: org.gnome.Nautilus: Home\n[40] toggle button 'Activities'\n"
    assert hands.checked([C("click", "", 40), C("type", "timer"), C("press", "enter")], "set a timer", page)[0] == C("press", "super")


TUBE = (f"GNOME on Wayland. Open windows: Opera GX: lofi - YouTube - Opera; gnome-calculator: Calculator\nFocused: Opera GX: lofi - YouTube - Opera\n"
        f"[4] page tab 'lofi - YouTube' (selected)\n[9] entry \"Address field = 'youtube.com/watch?v=1'\"\n{hands.PAGE_FROM}\n[30] button 'Pause (k)'\n[31] button 'Unmute keyboard shortcut m'\n[32] button 'Full screen (f)'\n")


@pytest.mark.parametrize("said, want", [
    ("Pause it.", [("click", "", 30)]), ("aight unmute this shit", [("click", "", 31)]), ("Mute it.", None), ("Fullscreen this shit.", [("click", "", 32)]),
    ("Get out of full screen.", [("press", "escape", 0)]), ("Too loud, bring it down some.", [("volume", "down", 0)]), ("Set the volume to thirty percent.", [("volume", "30", 0)]),
    ("Minimize it real quick.", [("window", "minimize Opera GX", 0)]), ("Close the calculator.", [("window", "close gnome-calculator", 0)]),
    ("Close it.", [("press", "ctrl+w", 0)]), ("Play the first one.", None), ("Copy that.", [("press", "ctrl+c", 0)]), ("Skip this song.", [("media", "next", 0)])])
def test_what_everybody_says_needs_no_model(said, want):
    got = hands.at_once(said, TUBE, "Opera GX")
    assert (got and [(c.kind, c.arg, c.n) for c in got]) == want


def test_copy_in_a_terminal_is_not_ctrl_c():
    assert hands.at_once("Copy that.", "Focused: org.gnome.Ptyxis: ~\n", "Opera GX") is None


@pytest.mark.parametrize("said, page, want", [
    ("Yo pull up GitHub.", TUBE, ["ctrl+t", "github.com", "enter"]), ("Open YouTube.", TUBE, None), ("Open a new tab and go to YouTube.", TUBE, ["ctrl+t", "youtube.com", "enter"]),
    ("Open YouTube.", "Focused: org.gnome.Nautilus: Home\n", ["Opera GX", "ctrl+t", "youtube.com", "enter"]), ("Go to reddit dot com.", TUBE, ["ctrl+t", "reddit.com", "enter"]),
    ("Open YouTube and play lofi.", TUBE, None), ("Show me the video.", TUBE, None)])
def test_a_site_by_its_name_needs_no_model(said, page, want):
    got = hands.to_site(said, page, "Opera GX")
    assert (got and [c.arg for c in got]) == want


def test_up_and_down_and_up_is_told_once():
    said = hands.stuck(["scrolled down", "scrolled up"] * 3, "nothing new came up")
    assert said == "I scrolled up and down, but nothing new came up."


def test_a_slider_is_set_to_the_number_he_said():
    C = hands.Cmd
    page = "Focused: Opera GX: Bank - Opera\n[37] slider 'Daily ATM limit' (at 44 percent)"
    assert hands.checked([C("click", "", 37)], "bump the atm limit up to 800", page) == [C("set", "800", 37)]
    assert hands.checked([C("click", "", 37)], "click the limit bar", page) == [C("click", "", 37)]
    assert hands.words(C("set", "800", 37)) == "set the slider to 800"


def test_yes_to_a_pages_own_question_is_its_button():
    page = ("Focused: Opera GX: Confirm freeze - Harbor Bank - Opera\n[34] toggle button 'Freeze debit card'\n    Freeze your debit card?\n"
            "    All purchases will be declined.\n[39] button 'Freeze card'\n[40] button 'Keep active'")
    assert hands.answer("Yes, freeze it.", page) == 39 and hands.answer("freeze it", page) == 0


def test_setting_a_slider_asks_what_a_click_on_it_would():
    from autogod_code import danger
    page = ("Focused: Opera GX: Bank - Opera\n-- in that window --\n    (the web page starts here)\n"
            "[37] slider 'Daily ATM limit' (at 44 percent)\n[38] slider 'Amount to send' (at 10 percent)")
    for n in (37, 38):
        assert danger.mcp("desktop", "type", {"id": n, "text": "800"}, page) == danger.mcp("desktop", "click", {"id": n}, page)


def test_two_of_them_in_a_number_box_is_two_not_twenty_one():
    C = hands.Cmd
    page = "Focused: Opera GX: Shop - Opera\n[31] spin button 'Quantity'\n[32] button 'Add to cart'"
    got = hands.checked([C("click", "", 31), C("type", "2"), C("click", "", 32)], "two of em, add to cart", page)
    assert got[1:3] == [C("press", "ctrl+a"), C("type", "2")]


def test_a_dropdown_is_picked_from_before_anything_else_is_pressed():
    C = hands.Cmd
    page = "Focused: Opera GX: Shop - Opera\n[30] combo box 'Size'\n[32] button 'Add to cart'"
    got = hands.checked([C("click", "", 30), C("click", "", 32)], "size large and add to cart", page)
    assert [c.kind for c in got] == ["click", "look"] and got[0].n == 30


def test_an_app_that_opened_behind_is_not_in_view():
    page = "Focused: gnome-text-editor: 24 7 - Text Editor\nIts app: Text Editor"
    assert hands.in_view("Text Editor", page) and not hands.in_view("Calculator", page)
    assert hands.in_view("Calculator", "Focused: gnome-calculator: Calculator")


def test_write_it_down_goes_in_the_note_that_is_open():
    page = "GNOME on Wayland. Open windows: gnome-text-editor: New Document - Text Editor\nFocused: nothing (the desktop or a GNOME menu)"
    assert hands.for_the_screen("write down buy thermal paste", page=page)
    assert hands.for_the_screen("write down buy thermal paste", page="Focused: nothing")       # it opens one


def test_the_robot_box_is_never_pressed_for_him():
    C = hands.Cmd
    page = "Focused: Opera GX: reddit - Opera\n[47] check box \"I'm not a robot\""
    assert hands.checked([C("click", "", 47), C("look", "x")], "search reddit for keyboards", page)[0].kind == "say"
    assert hands.checked([C("click", "", 47)], "click the robot box", page) == [C("click", "", 47)]


def test_many_presses_are_not_read_out():
    assert hands.stuck([f"pressed {n}" for n in range(6)], "it isn't there") == "I tried a few ways, but it isn't there."


def test_half_is_halfway_along_a_slider():
    C = hands.Cmd
    page = "Focused: Opera GX: Video - Opera\n[33] slider 'Volume' (at 0 percent)"
    assert hands.checked([C("click", "", 33), C("look", "x")], "actually like half", page) == [C("set", "50%", 33)]
    assert hands.checked([C("click", "", 33)], "volume to 30 percent", page) == [C("set", "30%", 33)]


@pytest.mark.parametrize("said, rows, cmds, more", [
    ("Now go to display and flip on dark mode.", "[4] page tab 'Display'\n", [hands.Cmd("click", "", 4)], True),
    ("Speed it up to one and a half.", "[4] button '\u2699'\n", [hands.Cmd("click", "", 4)], True),
    ("Open the gear settings thing.", "[4] button '\u2699'\n", [hands.Cmd("click", "", 4)], False),
    ("Skip to the next one please.", "[4] button '\u23ed'\n", [hands.Cmd("click", "", 4)], False),
    ("Why didn't it go through?", "[4] entry \"Password = ''\"\n", [hands.Cmd("say", "The password box is empty, so it could not sign in."), hands.Cmd("look", "the form")], False)])
def test_a_first_step_is_followed_up_and_an_answer_is_enough(said, rows, cmds, more):
    page = f"Focused: Opera GX: Shop - Opera\n{hands.PAGE_FROM}\n{rows}"
    out = hands.checked(cmds, said, page)
    assert (out[-1].kind == "look") == more and out[0] == cmds[0]


def test_it_just_after_a_job_is_what_is_in_front():
    page = "Focused: Opera GX: Your order has shipped - Postbox - Opera\n[4] button 'Reply'"
    assert hands.asks_page("when's it showing up", page, warm=True)
    assert not hands.asks_page("when's it showing up", page) and not hands.asks_page("what time is it", page, warm=True)


def test_writing_a_letter_is_not_sending_it():
    C = hands.Cmd
    page = ("Focused: Opera GX: Compose - Postbox - Opera\n[96] entry \"To = ''\"\n[97] entry \"Subject = ''\"\n"
            "[98] entry \"Message body = ''\"\n[99] button 'Send'")
    cmds = [C("click", "", 97), C("type", "game jam"), C("click", "", 99)]
    assert hands.checked(cmds, "new email to theo, subject is game jam", page)[-1] == C("type", "game jam")
    assert hands.checked(cmds, "subject game jam and send it", page)[-1] == C("click", "", 99)


def test_the_button_under_the_words_he_said():
    C = hands.Cmd
    page = ("Focused: Opera GX: Noodle Barn - Opera\n    Spicy Miso Ramen\n    $13.50\n[66] section '+'\n    Tonkotsu Ramen\n    $14.00\n"
            "[67] section '+'\n    Veggie Udon\n[68] section '+'")
    assert hands.checked([C("click", "", 66)], "add a tonkotsu with egg", page)[0].n == 67
    assert hands.checked([C("click", "", 66)], "add one of those", page)[0].n == 66


def test_adding_to_the_basket_is_not_looked_at_again():
    C = hands.Cmd
    page = "Focused: Opera GX: Noodle Barn - Opera\n[75] button 'Add to basket'"
    assert hands.checked([C("click", "", 75), C("look", "add a tonkotsu")], "add a tonkotsu", page) == [C("click", "", 75)]
    assert len(hands.checked([C("click", "", 75), C("look", "x")], "add a tonkotsu and a water", page)) == 2


def test_a_question_presses_nothing():
    assert hands.only([hands.Cmd("click", "", 3)], "when's that library book due") == [hands.Cmd("help")]
    assert hands.only([hands.Cmd("click", "", 3)], "who is this, open it")[0].kind == "click"


GEAR = (f"Focused: Opera GX: Gearbox Shop - Opera\n{hands.PAGE_FROM}\n[28] section '\U0001f6d2 \u00b7 0'\n[30] link 'Trail Mug steel'\n    $19\n[31] section 'Add to cart'\n"
        "[32] link 'Mechanical Keyboard K87'\n    $79\n[33] section 'Add to cart'\n")


@pytest.mark.parametrize("page, want", [(GEAR, [("click", 33), ("click", 28)]), (GEAR.replace("[33] section 'Add to cart'\n", ""), [("click", 32), ("look", 0)])])
def test_into_the_cart_is_the_add_button_not_the_products_page(page, want):
    out = hands.checked([hands.Cmd("click", "", 32), hands.Cmd("click", "", 28)], "Put the mechanical keyboard in my cart and uh open the cart.", page)
    assert [(c.kind, c.n) for c in out] == want


def test_shut_it_and_what_the_computer_has():
    assert hands.for_the_screen("shut the calculator, leave files up") and not hands.for_the_screen("shut up")
    page = "Focused: Opera GX: Home - Opera\n[4] button 'Files'"
    assert not hands.asks_page("how much ram this thing got", page)
    top = page + "\n[36] button 'Settings'\n    (the web page starts here)\n    Home"
    got = hands.checked([hands.Cmd("click", "", 36)], "open settings, whatever has my pc specs", top)
    assert got[0] == hands.Cmd("open", "Settings")


def test_the_calculators_answer_is_said():
    page = "Focused: gnome-calculator: Calculator\n-- in that window --\n[37] list item '1299\u00f712 \u00b7 = \u00b7 108.25'\n[39] list item '108.25\u00f77 \u00b7 = \u00b7 15.464285714'\n"
    assert hands.total(page) == "That's about 15.464." and hands.total(page.replace("[39]", "x")) == "That's 108.25."
    assert hands.total("Focused: Opera GX: calculator\n") == "" and hands.total("Focused: org.gnome.Nautilus: Home\n[3] list item 'a \u00b7 = \u00b7 3'\n") == ""


def test_a_search_with_no_box_in_sight_goes_by_the_sites_address():
    page = f"Focused: Opera GX: Nintendo - Wikipedia - Opera\n[3] entry \"Address field = 'en.wikipedia.org/wiki/Nintendo'\"\n{hands.PAGE_FROM}\n    Nintendo\n"
    out = hands.checked([hands.Cmd("look", "Search for the Game Boy")], "Yo search for the Game Boy", page)
    assert [c.arg for c in out] == ["ctrl+l", "en.wikipedia.org/w/index.php?search=the+game+boy", "enter"]
    assert hands.checked([hands.Cmd("look", "x")], "Search for the word console on this page", page)[0].kind == "look"


def test_sorting_the_way_he_said():
    page = f"Focused: Opera GX: Games - Opera\n{hands.PAGE_FROM}\n[31] column header 'Hours'\n"
    assert [c.kind for c in hands.checked([hands.Cmd("click", "", 31)], "Sort these by hours played, most first.", page)] == ["click", "look"]
    assert [c.kind for c in hands.checked([hands.Cmd("click", "", 31)], "Sort these by hours.", page)] == ["click"]


def test_the_day_he_said_on_a_month():
    C = hands.Cmd
    page = "Focused: Opera GX: Planner\n" + "\n".join(f"[{30 + d}] section '{d}'" for d in range(1, 32))
    assert hands.checked([C("click", "", 37)], "click on the sixth", page) == [C("click", "", 36)]
    assert hands.checked([C("click", "", 37)], "open the 21st", page) == [C("click", "", 51)]
    assert hands.checked([C("click", "", 37)], "click on the sixth", "Focused: x\n[37] section '7'") == [C("click", "", 37)]




@pytest.mark.parametrize("said, want", [("Skip ahead like ten seconds.", ["right"] * 2), ("Go back 15 seconds.", ["left"] * 3), ("Rewind.", ["left"] * 2), ("Go ahead.", None),
                                        ("Go back.", ["alt+left"]), ("Make it brighter.", ["up"]), ("Set the brightness to forty.", ["40"])])
def test_seeking_and_brightness_need_no_model(said, want):
    got = hands.at_once(said, TUBE, "Opera GX")
    assert (got and [c.arg for c in got]) == want


@pytest.mark.parametrize("said, want", [("Google how to undo a git commit.", "how to undo a git commit"), ("Look up lofi beats on YouTube.", "youtube.com/results?search_query=lofi+beats"),
                                        ("Find me a trail mug on Amazon.", "amazon.com/s?k=trail+mug"), ("Google it.", None), ("Look for my order on Amazon.", None), ("Find the button on GitHub.", None),
                                        ("Google cheap flights and open the first one.", None), ("Look up Alan Turing.", None), ("Google Maps.", None)])
def test_a_web_search_needs_no_model(said, want):
    got = hands.to_site(said, f"Focused: Opera GX: News - Opera\n{hands.PAGE_FROM}\n", "Opera GX")
    assert (got and [c.arg for c in got]) == (want and ["ctrl+t", want, "enter"])


def test_a_plus_before_new_still_only_opens_the_form():
    page = "Focused: Opera GX: Planner\n[51] button '+ New event'"
    got = hands.checked([hands.Cmd("click", "", 51)], "make an event on march 12th called study group", page)
    assert [c.kind for c in got] == ["click", "look"]


def test_the_day_he_said_on_a_month():
    C = hands.Cmd
    page = "Focused: Opera GX: Planner\n" + "\n".join(f"[{30 + d}] section '{d}'" for d in range(1, 32))
    assert hands.checked([C("click", "", 37)], "click on the sixth", page) == [C("click", "", 36)]
    assert hands.checked([C("click", "", 37)], "open the 21st", page) == [C("click", "", 51)]
    assert hands.checked([C("click", "", 37)], "click on the sixth", "Focused: x\n[37] section '7'") == [C("click", "", 37)]


def test_the_clocks_minutes_are_emptied_before_ten():
    page = "Focused: org.gnome.clocks: (untitled)\nIts app: Clocks\n-- in that window --\n[4] spin button 'Minutes'\n[5] button 'Start'\n"
    out = hands.checked([hands.Cmd("click", "", 4), hands.Cmd("type", "10"), hands.Cmd("click", "", 5)], "Set a timer for ten minutes.", page)
    assert [(c.kind, c.arg or c.n) for c in out] == [("click", 4), ("press", "ctrl+a"), ("type", "10"), ("click", 5)]


TABS = ("Focused: Opera GX: lofi - YouTube - Opera\n[2] page tab 'lofi - YouTube' (selected)\n[3] page tab 'GitHub'\n[4] page tab 'Inbox - Gmail'\n[5] page tab 'Mail - Gmail'\n"
        f"{hands.PAGE_FROM}\n[9] page tab 'Reviews'\n")


@pytest.mark.parametrize("said, want", [("Go back to GitHub.", [3]), ("Go to github dot com.", [3]), ("Close YouTube.", ["ctrl+w"]), ("Close GitHub.", [3, "ctrl+w"]), ("Go to Gmail.", None),
                                        ("Open the reviews tab.", None), ("Open YouTube.", None), ("Open a browser tab.", ["ctrl+t"]), ("Exit out of this tab.", ["ctrl+w"])])
def test_a_tab_by_its_name(said, want):
    got = hands.at_once(said, TABS, "Opera GX")
    assert (got and [c.arg or c.n for c in got]) == want


def test_all_the_way_down_is_the_bottom_of_a_slider():
    C = hands.Cmd
    page = "Focused: Opera GX: Video - Opera\n[50] button '▶'\n[55] slider 'Volume' (at 60 percent)"
    got = hands.checked([C("click", "", 50), C("click", "", 55), C("press", "home")], "start this one and turn the volume all the way down", page)
    assert got == [C("click", "", 50), C("set", "0%", 55)]


def test_the_but_of_dont_send_it_is_not_typed():
    page = f"Focused: Opera GX: Re: lan party - Opera\n{hands.PAGE_FROM}\n[37] entry \"Message body = ''\"\n[38] button 'Send'\n"
    out = hands.checked([hands.Cmd("click", "", 37), hands.Cmd("type", "bet I'll be there but")], "Say bet I'll be there but don't send it yet.", page)
    assert [c.arg for c in out if c.kind == "type"] == ["bet I'll be there"]


def test_a_players_own_mute_goes_before_the_computers():
    page = f"Focused: Opera GX: Playing: Lofi - Opera\n{hands.PAGE_FROM}\n[28] section '⏸'\n[32] section '🔊'\n[36] section '⛶'\n"
    assert hands.at_once("Mute that.", page, "Opera GX") == [hands.Cmd("click", "", 32)]
    assert hands.at_once("Pause it.", page, "Opera GX") == [hands.Cmd("click", "", 28)]


def test_back_up_top_is_the_home_key():
    page = "Focused: Opera GX: An article - Opera"
    assert hands.at_once("take me back up top", page, "Opera GX") == [hands.Cmd("press", "home")]


def test_close_it_on_a_page_is_the_page_and_never_the_browser():
    page = f"Focused: Opera GX: YouTube - Opera\nIts app: Opera GX\n[4] page tab 'YouTube' (selected)\n[9] entry \"Address field = 'youtube.com'\"\n{hands.PAGE_FROM}\n[30] link 'Home'\n"
    whole = [hands.Cmd("window", "close Opera GX")]
    for said in ("Alright now close it.", "Close that.", "Okay close this."):
        assert hands.at_once(said, page, "Opera GX") == [hands.Cmd("press", "ctrl+w")] == hands.checked(whole, said, page)
    assert hands.checked(whole, "Close the browser.", page) == whole
    box = page + "[31] button 'Close'\n"
    assert hands.at_once("Close it.", box, "Opera GX") is None, "a box on the page may be what he means"


@pytest.mark.parametrize("said, where", [("Go to github.com.", "github.com"), ("Open maps.google.com please.", "maps.google.com"), ("Go to git hub dot com.", "github.com")])
def test_an_address_said_out_loud(said, where):
    assert hands.to_site(said, f"Focused: Opera GX: News - Opera\n{hands.PAGE_FROM}\n", "Opera GX")[1].arg == where


def test_a_password_is_never_made_up():
    page = f"Focused: Opera GX: Sign in - Opera\n{hands.PAGE_FROM}\n[47] entry \"Email or username = ''\"\n[48] entry \"Password = ''\"\n[49] button 'Sign in'\n"
    C = hands.Cmd
    made = [C("click", "", 47), C("type", "sam@example.com"), C("click", "", 48), C("type", "password"), C("click", "", 49)]
    assert hands.checked(made, "Use Sam at example dot com for the email.", page) == made[:2]
    his = [C("click", "", 48), C("type", "hunter two")]
    assert hands.checked(his, "The password is hunter two.", page) == his


def test_no_name_in_the_module_is_defined_twice():
    import ast
    seen, tree = set(), ast.parse(open(hands.__file__).read())
    for n in tree.body:
        for x in [t.id for t in n.targets if isinstance(t, ast.Name)] if isinstance(n, ast.Assign) else [n.name] if isinstance(n, ast.FunctionDef) else []:
            assert x not in seen, x
            seen.add(x)


def test_play_something_on_youtube_searches_it_and_then_plays():
    page = f"Focused: Opera GX: News - Opera\n{hands.PAGE_FROM}\n"
    got = hands.to_site(hands.heard("Put on some loafy on YouTube."), page, "Opera GX")
    assert [c.arg for c in got[:3]] == ["ctrl+t", "youtube.com/results?search_query=lofi", "enter"] and got[3].kind == "look"
    assert hands.to_site("Play the first one on YouTube.", page, "Opera GX") is None


def test_a_page_inside_a_page_of_settings_is_gone_on_to():
    page = "Focused: gnome-control-center: Settings\nIts app: Settings\n-- in that window --\n[4] button 'Sound'\n[20] button 'System'\n"
    assert [c.kind for c in hands.checked([hands.Cmd("click", "", 20)], "Go to the About page.", page)] == ["click", "look"]
    assert [c.kind for c in hands.checked([hands.Cmd("click", "", 4)], "Go to the sound settings.", page)] == ["click"]


def test_out_of_the_browsers_own_full_screen_is_f11():
    huge = f"Focused: Opera GX: lofi - YouTube - Opera\n{hands.PAGE_FROM}\n[30] link 'Home'\n"
    for said in ("Nah, get out of that.", "Exit full screen."):
        assert hands.at_once(said, huge, "Opera GX") == [hands.Cmd("press", "f11")]
    video = huge + "[31] button 'Exit full screen (f)'\n"
    assert hands.at_once("Exit full screen.", video, "Opera GX") == [hands.Cmd("click", "", 31)]


@pytest.mark.parametrize("said, means", [("Go to Wikipedia, No Wait, YouTube.", "Go to YouTube."), ("Search for keyboards, uh, actually no, gaming mice.", "Search for gaming mice."),
                                         ("Open Files, actually no, open Settings.", "Open Settings."), ("Click the first one, no wait, don't.", "Click the first one, no wait, don't."),
                                         ("No, the other one.", "No, the other one."), ("Write no wait to the end", "Write no wait to the end")])
def test_a_change_of_mind_in_one_sentence(said, means):
    assert hands.heard(said) == means


def test_leave_files_up_brings_files_forward():
    page = "GNOME on Wayland. Open windows: org.gnome.Nautilus: Files; gnome-calculator: Calculator\nFocused: gnome-calculator: Calculator"
    got = hands.checked([hands.Cmd("window", "close gnome-calculator")], "shut the calculator, leave files up", page)
    assert got[-1] == hands.Cmd("open", "Files")


def test_what_the_page_does_not_say_is_behind_more():
    page = "Focused: Opera GX: Video - Opera\n[39] link '...more'"
    got = hands.checked([hands.Cmd("say", "The page doesn't say the cost.")], "how much did it cost, check the description", page, hands.HARD_SAY)
    assert [c.kind for c in got] == ["click", "look"]
    assert hands.heard("Eight exit that.") == "exit that."


def test_the_small_slips_of_the_last_run():
    C = hands.Cmd
    top = "Focused: Opera GX: The Pixel Post - Opera\n[9] page tab 'The Pixel Post' (selected)\n"
    assert hands.checked([C("click", "", 9), C("look", "x")], "can you sign in", top) == [C("look", "x")]
    code = "Focused: Opera GX: Code - Opera\n    (the web page starts here)\n[25] entry \"6 digit code = ''\"\n[26] button 'Verify'"
    assert hands.checked([C("type", "482913")], "the code is 482913", code)[0] == C("click", "", 25)
    day = "Focused: Opera GX: Planner\n[47] section '11 Dentist 2:30 PM'"
    assert [c.kind for c in hands.checked([C("click", "", 47)], "delete the dentist thing on the 11th", day)] == ["click", "look"]
    form = "Focused: Opera GX: New event\n[5] entry \"Title = ''\"\n[6] button 'Save'"
    assert hands.checked([C("click", "", 5), C("type", "study")], "make an event called study", form)[-1].kind == "look"
    assert hands.only([C("click", "", 6)], "am i free on the 19th") == [C("help")]


def test_yes_to_the_pages_question_is_never_the_switch_behind_it():
    page = ("Focused: Opera GX: Confirm freeze\n[34] toggle button 'Freeze debit card'\n    Freeze your debit card?\n"
            "[39] button 'Freeze card'\n[40] button 'Keep active'\n    Still there?")
    assert hands.checked([hands.Cmd("click", "", 34)], "Yes, freeze it.", page) == [hands.Cmd("click", "", 39)]


def test_the_channel_he_names_is_the_one_opened():
    page = "Focused: Opera GX: Huddle\n[26] section '#gamedev (1)'\n[27] section '#memes'"
    assert hands.checked([hands.Cmd("click", "", 26)], "jump to the memes channel", page) == [hands.Cmd("click", "", 27)]


@pytest.mark.parametrize("host, said, want", [
    ("https://www.youtube.com/watch?v=1", "Search for uh lofi hip hop.", "youtube.com/results?search_query=lofi+hip+hop"),
    ("https://en.wikipedia.org/wiki/Main_Page", "Look up Alan Turing.", "en.wikipedia.org/w/index.php?search=alan+turing"),
    ("https://www.google.com/search?q=1", "Search for coffee.", "coffee"), ("https://www.google.com/maps", "Search for coffee.", None),
    ("https://github.com", "Look up Alan Turing.", None), ("https://github.com", "Search for my order.", None), ("https://example.com", "Search for coffee.", None),
    ("https://www.youtube.com", "Look up the weather.", None), ("https://github.com", "Search for godot and open the first one.", None)])
def test_a_search_on_the_site_in_front(host, said, want):
    page = f"Focused: Opera GX: x - Opera\n[4] entry \"Address field = '{host}'\"\n{hands.PAGE_FROM}\n"
    got = hands.to_site(hands.heard(said), page, "Opera GX")
    assert (got and [c.arg for c in got]) == (want and ["ctrl+l", want, "enter"])


FOUND = (f"Focused: Opera GX: how to undo a git commit - Google Search - Opera\n[4] entry \"Address field = 'https://www.google.com/search?q=1'\"\n{hands.PAGE_FROM}\n"
         "[53] link 'Tower Git Client'\n[54] button 'Tower Git Client (+1) – related results'\n[75] link 'undo the last commit · community - GitHub'\n    GitHub\n[76] button 'About this result'\n"
         "[77] link 'How to Undo, Revert, or Delete a Git Commit'\n    Tower Git Client\n[78] button 'About this result'\n")
VIDEOS = (f"Focused: Opera GX: lofi - YouTube - Opera\n[4] entry \"Address field = 'https://www.youtube.com/results?search_query=lofi'\"\n{hands.PAGE_FROM}\n"
          "[120] link 'Some ad for a car you want'\n[121] button 'My Ad Centre'\n[125] link \"90's Chill Lofi 11 hours\"\n[126] button 'Action menu'\n    33M\n[127] link 'Go to channel The Japanese Town'\n"
          "[131] link 'lofi hip hop radio'\n[132] button 'Action menu'\n")


@pytest.mark.parametrize("page, said, want", [
    (FOUND, "Click the first real result.", 75), (FOUND, "Open the second one.", 77), (FOUND, "Open the third link.", None), (FOUND, "Play the first video.", None),
    (VIDEOS, "Play the first one.", 125), (VIDEOS, "Click that second video.", 131), (VIDEOS, "Play the top one.", 125), (VIDEOS, "Play the first one and turn it up.", None)])
def test_the_first_result_needs_no_model(page, said, want):
    got = hands.at_once(said, page, "Opera GX")
    assert (got and got[0].n) == want


def test_tight_at_the_start_is_type():
    assert hands.heard("Tight finish lab report by Friday.") == "type finish lab report by Friday."
    assert hands.heard("Tight, now close it.").startswith("Tight") and hands.heard("tight end rankings this week").startswith("tight")


@pytest.mark.parametrize("said, want", [
    ("Set a timer for 10 minutes.", (0, 10, 0)), ("set a timer for an hour and a half", (1, 30, 0)), ("Set a 5 minute timer.", (0, 5, 0)), ("timer for ninety seconds", (0, 1, 30)),
    ("Set a timer for one hour and twenty minutes.", (1, 20, 0)), ("can you set a timer for half an hour", (0, 30, 0)), ("Set a timer for twenty five minutes.", (0, 25, 0)),
    ("Set a timer for ten.", None), ("Set a timer for pasta.", None), ("Set a timer for ten minutes and open YouTube.", None), ("How do I set a timer for ten minutes?", None),
    ("Set a timer for a few minutes.", None), ("Cancel the timer.", None)])
def test_how_long_a_timer_is(said, want):
    assert hands.how_long(said) == want


def test_a_timer_needs_no_model():
    says = "Set a timer for 10 minutes."
    assert [c.kind for c in hands.to_site(says, "Focused: Opera GX: x\n", "Opera GX")] == ["open", "look"]
    top = "Focused: org.gnome.clocks: (untitled)\nIts app: Clocks\n-- in that window --\n"
    assert [(c.kind, c.n) for c in hands.timer(says, top + "[14] page tab 'World' (selected)\n[17] page tab 'Timer'\n")][0] == ("click", 17)
    form = "[9] spin button 'Hours'\n[10] spin button 'Minutes'\n[11] spin button 'Seconds'\n[13] button 'Start' (disabled)\n[17] page tab 'Timer' (selected, pressed)\n"
    out = hands.timer(says, top + form)
    assert [c.arg or c.n for c in out] == [9, "ctrl+a", "0", 10, "ctrl+a", "10", 11, "ctrl+a", "0", 13, "10 minutes, and it's counting."]
    assert hands.timer(says, top + "[17] page tab 'Timer' (selected)\n[5] button 'Pause'\n") is None and hands.timer(says, "Its app: Files\n" + form) is None


NOTE = ("GNOME on Wayland. Open windows: Files: Downloads; org.gnome.TextEditor: New Document; Opera GX: lofi - Opera\nFocused: org.gnome.TextEditor: New Document\nIts app: Text Editor\n"
        "-- in that window --\n[3] text 'Text' (focused)\n")


@pytest.mark.parametrize("said, want", [
    ("Type finish lab report by Friday.", ("type", "finish lab report by Friday")), ("Okay, type Meet me at noon.", ("type", "Meet me at noon")), ("Switch back to Files.", ("open", "Files")),
    ("Go back to files.", ("open", "Files")), ("Go back to the browser.", ("open", "Opera GX")), ("Type my email address.", None), ("Type it in there.", None), ("Type hello world and hit enter.", None), ("Type bob at gmail dot com.", None), ("Type in 111111 and verify.", None),
    ("Type twenty five.", None), ("Switch to the dark theme.", None), ("Go back to the first page.", None), ("Type hello in the search box.", None), ("Type a letter to my landlord.", None)])
def test_dictated_words_and_an_open_window_need_no_model(said, want):
    got = hands.at_once(hands.heard(said), NOTE, "Opera GX")
    assert (got and [(c.kind, c.arg) for c in got]) == (want and [want])
    if want and want[0] == "type":
        assert hands.at_once(said, NOTE.replace(" (focused)", ""), "Opera GX") is None


def test_one_of_those_is_the_first():
    assert hands.at_once("Open one of those stories.", FOUND, "Opera GX")[0].n == 75 and hands.at_once("Throw on the first mix.", VIDEOS, "Opera GX")[0].n == 125


def test_star_it_is_the_star_and_not_the_picture_beside_it():
    page = ("Focused: Opera GX: Postbox - Opera\n" + hands.PAGE_FROM + "\n[35] row 'Professor Lindqvist · Lab report due Friday'\n[36] section '☆'\n[37] button '(no name)'\n[38] button 'Delete'\n"
            "[39] row 'Dad · car insurance'\n[40] section '☆'\n[41] button '(no name)'\n[42] button 'Delete'\n[43] row 'Gearbox Shop · Your order'\n[44] section '☆'\n")
    go = lambda said, n: hands.checked([hands.Cmd("click", "", n)], said, page)[0].n               # noqa: E731
    assert go("Star the one from my dad.", 41) == 40 and go("Archive the one from my dad.", 41) == 41 and go("Star the one from my dad.", 40) == 40


def test_only_show_is_the_filter_and_not_the_column():
    page = "Focused: Opera GX: Game library - Opera\n" + hands.PAGE_FROM + "\n[26] combo box 'Genre'\n[29] column header 'Name'\n[30] column header 'Genre ▲'\n"
    go = lambda said: [(c.kind, c.n) for c in hands.checked([hands.Cmd("click", "", 30)], said, page)]              # noqa: E731
    assert go("Only show the RPGs.") == [("click", 26), ("look", 0)] and go("Sort by genre.")[0] == ("click", 30)


def test_a_loudspeaker_is_told_by_what_it_did():
    from autogod_code import quips
    assert hands.called("🔊", "Mute that.") == "Mute" and hands.called("🔇", "unmute it") == "Unmute" and hands.called("🔊", "click the sound button") == "🔊"
    assert quips.last("pressed Mute") == "muted it" and quips.fill("{0}'s closed.", "Clocks") == "Clocks is closed." and quips.fill("{0}'s closed.", "Steam") == "Steam's closed."


def test_a_button_by_its_own_name_needs_no_model():
    from pathlib import Path
    pages = {p.stem: p.read_text() for p in (Path(__file__).parent / "hands_pages").glob("*.txt")}

    def go(screen, said):
        got = hands.at_once(said, pages[screen], "Opera GX")
        return got and "; ".join(f"{c.kind} {c.arg or hands.labels(pages[screen])[c.n]}" for c in got)
    assert go("spotify", "Play the Road Trip Mix.") == "click Play Road Trip Mix" and go("spotify", "Like this song.") == "click Save to Your Library"
    assert go("player", "Go back ten seconds.") == "click Rewind 10 seconds" and "Shipping" in go("dropdown", "Change the shipping.")
    assert go("desk", "Get out of this window.") == "window minimize" and go("desk", "Close this window.") is None and go("yt", "Close this window.") != "window close"


def test_the_pages_own_buttons_and_his_own_words():
    C = hands.Cmd
    text = "Focused: Opera GX: An article\n[27] button 'A+'\n[28] button 'A\u2212'"
    assert hands.at_once("make this text smaller", text, "Opera GX") == [C("click", "", 28)]
    assert hands.at_once("make the text bigger", text, "Opera GX") == [C("click", "", 27)]
    full = "Focused: Opera GX: Video [fullscreen, liked] - ClipBox\n[37] section '\u26f6'"
    assert hands.checked([C("press", "escape")], "exit that", full)[0] == C("click", "", 37)
    mail = "Focused: Opera GX: Compose\n[37] entry 'Message body'"
    assert hands.checked([C("click", "", 37), C("type", "still in?")], "say you still in?", mail)[-1] == C("type", "you still in?")
    over = "GNOME's overview\n[55] toggle button 'Activities'"
    assert hands.checked([C("click", "", 55)], "take me to the background settings", over)[0] == C("open", "Settings")


def test_play_something_plays_it():
    home = f"Focused: Opera GX: YouTube - Opera\n[4] entry \"Address field = 'https://www.youtube.com'\"\n{hands.PAGE_FROM}\n[8] entry \"Search = ''\"\n"
    out = hands.checked([hands.Cmd("click", "", 8), hands.Cmd("type", "lofi chill music"), hands.Cmd("press", "enter")], "Play something chill.", home)
    assert out[-1].kind == "look" and hands.first_of_results(out[-1].arg, VIDEOS) == [hands.Cmd("click", "", 125)]
    assert hands.first_of_results(out[-1].arg, home) is None and hands.first_of_results("Play something chill.", VIDEOS) is None
    assert hands.checked([hands.Cmd("click", "", 8), hands.Cmd("type", "cats"), hands.Cmd("press", "enter")], "Search for cats.", home)[-1].kind == "press"


@pytest.mark.parametrize("said, want", [("Go back to settings.", "Settings"), ("Switch to the text editor.", "Text Editor"), ("Back to the calculator.", "Calculator"), ("Jump back to files.", "Files"),
                                        ("Go back to the terminal.", "Terminal"), ("Switch to Opera.", "Opera GX"), ("Switch to Spotify.", None)])
def test_an_open_app_by_the_name_people_use(said, want):
    page = ("GNOME on Wayland. Open windows: org.gnome.Nautilus: Downloads; org.gnome.TextEditor: New Document; Opera GX: lofi - Opera; Opera GX: (untitled); gnome-control-center: Settings; "
            "gnome-calculator: Calculator; org.gnome.Ptyxis: AUTOGOD\nFocused: org.gnome.TextEditor: New Document\n")
    got = hands.at_once(said, page, "Opera GX")
    assert (got and got[0].arg) == want


def test_a_new_tab_and_make_it_big_from_a_folder():
    page = "GNOME on Wayland. Open windows: org.gnome.Nautilus: Downloads; Opera GX: x - Opera\nFocused: org.gnome.Nautilus: Downloads\nIts app: Files\n-- in that window --\n[3] button 'New Folder'\n"
    go = lambda said, p=page: [(c.kind, c.arg) for c in hands.at_once(said, p, "Opera GX") or []]                 # noqa: E731
    assert go("Open a new tab.") == [("open", "Opera GX"), ("press", "ctrl+t")] and go("Make it big.") == [("window", "maximize org.gnome.Nautilus")]
    assert go("Make it bigger.", page.replace("Focused: org.gnome.Nautilus: Downloads", "Focused: Opera GX: x - Opera")) != [("window", "maximize Opera GX")]


@pytest.mark.parametrize("said, want", [("Search eBay for mechanical keyboards.", "ebay.com/sch/i.html?_nkw=mechanical+keyboards"), ("Look up RTX 5070 on Newegg.", "newegg.com/p/pl?d=rtx+5070"),
                                        ("Go to the Steam store.", "store.steampowered.com"), ("Search the Steam store for Outer Wilds.", "store.steampowered.com/search/?term=outer+wilds"),
                                        ("Look up black holes on Wikipedia.", "en.wikipedia.org/w/index.php?search=black+holes"), ("Open Steam.", None)])
def test_more_sites_by_name(said, want):
    got = hands.to_site(hands.heard(said), "Focused: Opera GX: x - Opera\n", "Opera GX")
    assert (got and got[1].arg) == want


def test_every_site_that_can_be_searched_has_a_name():
    import re
    for name in re.findall(r"[a-z][a-z ]+", hands._SEARCHED):
        assert hands.SITE_NAMES[name.removeprefix("the ")] in {**hands.RESULTS, **hands.MORE_RESULTS}, name


def test_two_sites_in_one_sentence():
    page = "GNOME on Wayland. Open windows: Opera GX: x - Opera\nFocused: Opera GX: x - Opera\n"
    go = lambda said: [c.arg for c in hands.to_site(said, page, "Opera GX") or []]                 # noqa: E731
    assert go("Open YouTube and Wikipedia.") == ["ctrl+t", "youtube.com", "enter", "ctrl+t", "wikipedia.org", "enter"] and len(go("Open YouTube and look up cats.")) == 3
    assert "search_query=cats" in go("Open YouTube and look up cats.")[1]                        # one search, not a second site
    cmds = [hands.Cmd("open", "Opera GX"), *hands.to_site("Open YouTube and Wikipedia.", page, "Opera GX")]
    assert [c.arg for c in hands.after_address(cmds)] == ["ctrl+t", "wikipedia.org", "enter"] and hands.after_address(cmds[:4]) == []
    from autogod_code import quips
    assert quips.last("pressed Linus Tech Tips Verified @LinusTechTips•17M subscribers Linu") == "pressed Linus Tech Tips"


def test_an_apps_own_error_box_is_told():
    was = "Focused: org.gnome.Nautilus: Home\nIts app: Files\n-- in that window --\n[8] table cell 'zz. Folder'\n[25] button 'Main Menu'\n"
    page = was + "[34] alert 'Error while copying to “you”.'\n    The destination is read-only.\n    Error while copying to “you”.\n[35] button 'OK' (focused)\n-- GNOME (top bar, dock, open menus) --\n[26] button 'x'\n"
    assert "read-only" in hands.trouble(page, was) and hands.only_ok(page) == 35 and not hands.trouble(page, page) and hands.only_ok(was) == 0
    ask = was + "[34] alert 'Save Changes?'\n    Changes can't be undone.\n[35] button 'Cancel'\n[36] button 'Save'\n"
    assert hands.only_ok(ask) == 0
    out = hands.checked([hands.Cmd("open", "org.gnome.Ptyxis")], "Make a new folder called homework.", was)
    assert out[0].kind == "nothing" and hands.checked([hands.Cmd("open", "Terminal")], "Open the terminal.", was)[0].kind == "open"


def test_pm_is_typed_into_the_box_he_pressed():
    C = hands.Cmd
    form = "Focused: Opera GX: New event\n[93] spin button 'AM/PM Time = '--''"
    assert C("type", "p") in hands.checked([C("click", "", 93), C("look", "x")], "study group at five PM", form)


def test_what_the_computer_has_not_got_is_said():
    was = "Focused: gnome-control-center: Settings\nIts app: Settings\n-- in that window --\n[33] button 'Night Light' (off)\n"
    page = "Focused: gnome-control-center: Settings\nIts app: Settings\n-- in that window --\n    Night Light Unavailable\n    This could be the result of the graphics driver.\n[35] button 'Back'\n"
    assert hands.missing(page, was, "Turn on night light.") == "No luck. Night Light is unavailable on this computer."
    assert not hands.missing(page, page, "Turn on night light.") and not hands.missing(page, was, "Take me to the background settings.") and not hands.trouble(page, was)
    long = "en.wikipedia.org/w/index.php?search=georgia+southern+university+football+schedule"
    assert hands.told(["pressed ctrl+l", hands.words(hands.Cmd("type", long)), "pressed enter"]).endswith("football schedule")


def test_a_path_is_entered_before_the_next_key():
    page = "Focused: org.gnome.Nautilus: Home\nIts app: Files\n-- in that window --\n[1] table cell 'Documents. Folder'\n"
    C = hands.Cmd
    out = hands.checked([C("press", "ctrl+l"), C("type", "~/Documents"), C("press", "ctrl+shift+n"), C("type", "Homework"), C("press", "enter")],
                        "Open my documents folder and make a new folder called Homework.", page)
    assert [c.arg for c in out[:4]] == ["ctrl+l", "~/Documents", "enter", "ctrl+shift+n"]
    from autogod_code import quips
    assert "Folder" not in quips.last("double-clicked Documents. Folder")


def test_it_does_not_ask_what_to_type_when_nothing_was_to_be_typed():
    C = hands.Cmd
    assert hands.his([C("press", "ctrl+l"), C("type", "homework folder place")], "Go into it.") == [C("say", "I looked, but I couldn't find that here.")]
    assert hands.his([C("click", "", 4), C("type", "something made up")], "Fill in the name.")[-1].arg == "What should I type there?"


def test_it_never_renames_a_folder_he_did_not_mean():
    C, page = hands.Cmd, "Focused: org.gnome.Nautilus: Home\nIts app: Files\n-- in that window --\n[1] table cell 'Documents. Folder'\n[2] table cell 'Homework. Folder' (selected)\n"
    wrong = hands.checked([C("rightclick", "Documents. Folder", 1), C("look", "rename")], "Rename it to school stuff.", page)
    assert [c.kind for c in wrong] == ["say"] and "Which one" in wrong[0].arg
    assert hands.checked([C("rightclick", "Homework. Folder", 2), C("look", "rename")], "Rename it to school stuff.", page)[0].n == 2
    assert hands.checked([C("rightclick", "Documents. Folder", 1), C("look", "rename")], "Rename documents to papers.", page)[0].n == 1


def test_wordings_nobody_had_tried():
    top = "GNOME on Wayland. Open windows: Opera GX: x - Opera\nFocused: Opera GX: x - Opera\n[2] entry 'Address and search field' = 'https://duckduckgo.com'\n-- in that window --\n"
    C, B = hands.Cmd, "Opera GX"
    assert hands.heard("Write down by thermal paste.").startswith("Write down buy") or hands.heard("Write down by thermal paste.").startswith("write down buy")
    assert hands.at_once("Write down buy thermal paste.", top, B) == [C("open", "Text Editor"), C("type", "Buy thermal paste")] and hands.for_the_screen("Write down buy thermal paste.", False, top)
    assert not hands.for_the_screen("Write down that idea in my notes", False, top)
    assert [c.arg for c in hands.to_site("Yo search up the steam deck.", top, B)] == ["ctrl+l", "the steam deck", "enter"]
    assert hands.look_up("Can you check if it's going to rain in Sacramento?", top) and not hands.look_up("check if the store is open", top)
    assert hands.at_once("How much did that build cost? Check the description.", top + "[39] link '...more'\n", B)[0] == C("click", "", 39)
    table = top + "[32] column header 'Price'\n[33] column header 'Rating \u25b2'\n"
    got = hands.checked([C("click", "Rating", 33)], "Flip that, preciest on top.", table)
    assert got[0].n == 32 and got[-1].kind == "look"
    sets = "Focused: gnome-control-center: Settings\nIts app: Settings\n-- in that window --\n[20] button 'System'\n"
    assert hands.checked([C("click", "System", 20)], "Open settings and find the about page.", sets)[-1].kind == "look"
    assert hands.checked([C("click", "System", 20)], "Click system.", sets)[-1].kind == "click"


def test_every_part_of_what_he_said_is_done():
    C = hands.Cmd
    page = "[1] page tab 'Cards'\n[2] button 'Add to cart'\n[3] link 'Reviews'\n[4] link 'Settings'\n[5] button 'Save'\n[6] link 'Black Hoodie'\n"
    def go(n, said):
        return hands.whole_of_it([C("click", "", n)], said, page)
    one = go(1, "Yo freeze my debit card, go to cards.")
    assert [c.kind for c in one] == ["click", "look"] and "freeze" in one[1].arg
    cart = go(2, "Size large, two of them, add to cart.")
    assert [c.kind for c in cart] == ["look"] and "size large, then two of them" in cart[0].arg
    assert [c.kind for c in go(5, "Set my name to Sam and save it.")] == ["look"]
    assert [c.kind for c in go(4, "Open my stats problem set that's due.")] == ["click", "look"]
    assert [c.kind for c in hands.whole_of_it([C("click", "", 7)], "Show older assignments on the dashboard.", "[7] button 'Dashboard'\n")] == ["click", "look"]
    assert [c.kind for c in hands.whole_of_it([C("click", "", 7)], "Open the one I missed.", "[7] link 'Show older'\n")] == ["click", "look"]
    assert len(hands.whole_of_it([C("click", "", 7)], "Click dashboard.", "[7] button 'Dashboard'\n")) == len(hands.whole_of_it([C("click", "", 7)], "Show me more.", "[7] link 'Show more'\n")) == 1
    for n, said in ((3, "Okay, open the reviews."), (3, "Open reviews, please."), (4, "Go to settings, the one up top."), (6, "Click on the hoodie, the black one."),
                    (5, "Save it."), (3, "Can you open the reviews for me, bro?"), (2, "Add it to my cart."), (6, "No, the black hoodie.")):
        assert go(n, said) == [C("click", "", n)], said


def test_a_site_that_blocks_the_page_is_told():
    page = f"Focused: Opera GX: Blocked - Opera\\n{hands.PAGE_FROM}\\n    You've been blocked by network security.\\n[5] button 'Reload'\\n".replace("\\n", "\n")
    assert "blocked" in hands.wall(page) and not hands.wall(page.replace("blocked by network security", "fine"))


def test_the_number_he_said_is_the_number_pressed():
    page = "Focused: Opera GX: Noodle Barn - Opera\n-- in that window --\n[34] section '$2'\n[35] section '$4'\n[36] section '$6'\n[37] button '2'\n[38] entry \"Promo code = ''\"\n"
    C = hands.Cmd
    assert hands.checked([C("click", "$6", 36)], "Tip like four bucks.", page)[0].n == 35
    assert hands.checked([C("click", "$6", 36)], "Tip six bucks.", page)[0].n == 36
    assert "don't see $5" in hands.checked([C("click", "$6", 36)], "Tip five dollars.", page)[0].arg
    assert hands.for_the_screen("Use the code slurp10.", False, page) and not hands.for_the_screen("What does the code do?", False, page)


def test_a_button_with_a_count_is_called_by_its_name():
    page = f"Focused: Opera GX: cpython - Opera\n[3] link 'Issues'\n{hands.PAGE_FROM}\n[50] link 'Code'\n[51] link 'Issues (5k+)'\n[52] link 'Pull requests (2.1k)'\n[53] link 'Security'\n[54] button 'Security'\n"
    go = lambda s: [c.n for c in hands.at_once(s, page, "Opera GX") or []]                  # noqa: E731
    assert go("Click on Issues.") == [51] and go("click on pull requests") == [52] and go("press the security button") == [54]
    assert go("click on security") == [] and go("click on the first issue") == []
    assert hands.heard("Scroll down to the read me.").lower() == "scroll down to the readme."
    assert hands.to_site("search those for asyncio", page + "[2] entry 'Address field' = 'https://github.com/x/y'\n", "Opera GX") is None


def test_a_date_is_typed_in_its_boxes_and_a_later_step_is_not_forgotten():
    C = hands.Cmd
    page = "[28] spin button 'Month Arrival date'\n[29] spin button 'Day Arrival date'\n[30] spin button 'Year Arrival date'\n[31] button 'Show date picker Arrival date'\n[32] button 'Save'\n"
    got = hands.checked([C("click", "", 31)], "Show up date is march twentieth.", page)
    assert [c.arg for c in got if c.kind == "type"][:2] == ["3", "20"] and [c.n for c in got if c.kind == "click"] == [28, 29, 30] and len(got) == 6
    assert [c.arg for c in hands.checked([C("click", "", 31), C("click", "", 32)], "Set the date to june 5th 2028 and save.", page) if c.kind == "type"] == ["6", "5", "2028"]
    assert hands.checked([C("click", "", 32)], "Save it for march 3rd.", page)[0].n == 32
    form = "[1] combo box 'Main role'\n[2] check box 'Vegetarian'\n"
    out = hands.then_too([C("click", "", 1), C("look", "for Programming"), C("click", "", 2)], form)
    assert len(out) == 2 and "Vegetarian" in out[1].arg


def test_a_new_folder_needs_no_model():
    top = "GNOME on Wayland. Open windows: org.gnome.Nautilus: Home\nFocused: %s: Home\n-- in that window --\n"
    go = lambda s, app="org.gnome.Nautilus": [c.arg for c in hands.at_once(s, top % app, "Opera GX") or []]             # noqa: E731
    keys = ["ctrl+shift+n", "Game Jam", "enter"]
    assert go("Open a new folder, call it Game Jam.") == keys and go("Make a new folder called Game Jam.") == keys
    assert go("Open my documents folder and make a new folder called Homework.") == ["ctrl+l", "~/Documents", "enter", "ctrl+shift+n", "Homework", "enter"]
    assert go("Open my files and make a new folder called Homework.", "opera")[:2] == ["Files", "ctrl+shift+n"]
    assert go("Make a new folder.") != keys and "ctrl+shift+n" not in go("Make a new folder called Homework.", "opera")
    assert "ctrl+shift+n" not in go("Make a new folder called Homework and move notes in it.")


def test_what_is_selected_in_files_is_it():
    page = "Focused: org.gnome.Nautilus: Documents\n-- in that window --\n[2] table cell 'Homework. Folder' (selected, focused)\n[3] table cell 'notes.txt. File'\n"
    go = lambda s, p=page: [c.arg for c in hands.at_once(s, p, "Opera GX") or []]             # noqa: E731
    assert go("Go into it.") == ["enter"] and go("Rename it to School Stuff.") == ["f2", "ctrl+a", "School Stuff", "enter"]
    none = page.replace(" (selected, focused)", "")
    assert go("Rename it to School Stuff.", none) == [] and "enter" not in go("Go into it.", none)


def test_bookmark_this_and_the_names_of_apps():
    C = hands.Cmd
    page = f"Focused: Opera GX: Story - Opera\n{hands.PAGE_FROM}\n[28] button 'x'\n[29] section '\u2606'\n"
    assert hands.at_once("Bookmark this page.", page, "Opera GX") == [C("press", "ctrl+d")] * 2
    assert hands.at_once("Bookmark this for later, the little star.", page, "Opera GX") == [C("click", "", 29)]
    out = hands.checked([C("open", "gedit"), C("type", "Laundry")], "Open the text editor and write me a to-do list that starts with laundry.", page)
    assert out[0].arg == "Text Editor"


def test_how_many_he_said_goes_in_the_box():
    C = hands.Cmd
    page = "Focused: Opera GX: Shop - Opera\n[31] spin button 'Quantity'\n[32] button 'Add to cart'\n"
    got = hands.checked([C("click", "", 31), C("click", "", 32)], "Make it three of these.", page)
    assert [(c.kind, c.arg) for c in got] == [("click", ""), ("press", "ctrl+a"), ("type", "3")]
    assert [c.n for c in hands.checked([C("click", "", 31), C("click", "", 32)], "Add three of these to my cart.", page) if c.kind == "click"] == [31, 32]


def test_search_is_the_pages_own_box_when_it_has_one():
    C = hands.Cmd
    page = f"Focused: Opera GX: Chat - Opera\n{hands.PAGE_FROM}\n[31] button 'Close'\n[32] entry \"Search messages = ''\"\n"
    cmds = [C("click", "", 31), C("press", "ctrl+t"), C("type", "chips"), C("press", "enter")]
    assert [(c.kind, c.arg or c.n) for c in hands.checked(cmds, "Close the pins and search for chips.", page)] == [
        ("click", 31), ("click", 32), ("press", "ctrl+a"), ("type", "chips"), ("press", "enter")]
    assert hands.checked(cmds[1:], "Google chips.", page)[0].arg == "ctrl+t"


def test_directions_go_straight_to_the_map_and_a_password_he_says_is_typed():
    C = hands.Cmd
    top = "Focused: Opera GX: x - Opera\n[2] entry 'Address field' = 'https://example.com'\n"
    assert hands.to_site("Directions from Chicago to Sacramento on Google Maps.", top, "Opera GX")[1].arg == "google.com/maps/dir/chicago/sacramento"
    assert hands.to_site("Get me directions to San Diego.", top, "Opera GX")[1].arg == "google.com/maps/dir//san+diego" and hands.to_site("Directions to my house.", top, "Opera GX") is None
    page = "[47] entry \"Email = 'a@example.com'\"\n[48] password text \"Password = ''\"\n[49] button 'Sign in'\n"
    got = hands.checked([C("click", "", 48), C("type", "practice"), C("click", "", 49)], "Password is practice, now sign in.", page)
    assert [c.kind for c in got] == ["click", "type", "click"]
    assert hands.checked([C("click", "", 48), C("type", "testpass"), C("click", "", 49)], "Sign in.", page)[-1].kind == "say"


def test_close_settings_and_go_there_and_look_up_need_no_model():
    C = hands.Cmd
    page = "GNOME on Wayland. Open windows: Opera GX: x - Opera; gnome-control-center: Settings\nFocused: gnome-control-center: Settings\n-- in that window --\n[5] list item 'Bluetooth'\n[6] button 'Night Light' (off)\n"
    assert hands.at_once("Close settings.", page, "Opera GX") == [C("window", "close gnome-control-center")]
    assert [c.kind for c in hands.checked([C("click", "", 5)], "Turn bluetooth on.", page)] == ["click", "look"]
    assert [c.kind for c in hands.checked([C("click", "", 5)], "Go to bluetooth.", page)] == ["click"]
    web = "Focused: Opera GX: x - Opera\n[2] entry 'Address field' = 'https://example.com'\n"
    assert "black+holes" in hands.to_site("Go to Wikipedia and look up black holes.", web, "Opera GX")[1].arg
    assert "results?search_query=lofi" in hands.to_site("Pull up YouTube and search for lofi.", web, "Opera GX")[1].arg
    assert hands.to_site("Go to YouTube and play lofi.", web, "Opera GX") is None


def test_the_cheaper_one_is_by_price_and_an_unknown_name_is_asked_about():
    C = hands.Cmd
    page = ("Focused: Opera GX: Shop - Opera\n[35] link 'Trail Mug'\n    $14.99\n[36] section 'Add to cart'\n[47] link 'Noise Cancelling Headset'\n    $129.99\n"
            "[48] section 'Add to cart'\n[49] link 'Studio Earbuds'\n    $59.00\n[50] section 'Add to cart'\n")
    told = "The Noise Cancelling Headset is $129.99 and the Studio Earbuds are $59.00, so the earbuds are cheaper."
    pick = lambda said, last="": hands.by_price([C("click", "", 48)], said, page, last)[0].n                 # noqa: E731
    assert pick("Add whichever one's cheaper.", told) == 50 and pick("Add the cheapest one.") == 36 and pick("Add the pricier one.", told) == 48
    assert pick("Add whichever one's cheaper.") == 48 and pick("Add the headset.", told) == 48                 # nothing to go by: left alone
    menu = "Focused: Opera GX: Noodle Barn - Opera\n    Spicy Miso Ramen\n    $13.50\n[29] section '+'\n    Tonkotsu Ramen\n    $14.00\n[30] section '+'\n"
    ask = lambda said: hands.checked([C("click", "", 29)], said, menu)[0]                 # noqa: E731
    assert ask("Add two eta mame.").kind == "say" and ask("Add a tonkotsu.").n == 30 and ask("Add one more.").kind == "click"


def test_a_cart_he_says_no_to_is_left_alone():
    C = hands.Cmd
    page = "Focused: Opera GX: Shop - Opera\n[37] link 'Mechanical Keyboard K87'\n    $79.00\n[38] section 'Add to cart'\n"
    assert hands.checked([C("click", "", 37)], "Don't put the keyboard in my cart, just open it.", page)[0].n == 37
    assert hands.checked([C("click", "", 37)], "Put the keyboard in my cart.", page)[0].n == 38


def test_what_happened_is_about_the_page():
    page = "Focused: Opera GX: Sign-in failed - Opera\n    Wrong email or password. Try again.\n"
    for x in ("What happened?", "Wait, what went wrong?", "Did it work?", "Why won't it let me in?"):
        assert hands.asks_page(x, page), x
    assert not hands.asks_page("What happened?", "Focused: org.gnome.Ptyxis: AUTOGOD\n") and not hands.asks_page("What happened in the war?", page)


def test_what_the_last_run_of_the_night_still_got_wrong():
    C = hands.Cmd
    box = "Focused: Opera GX: Shop - Opera\n[31] spin button 'Quantity'\n[32] button 'Add to cart'\n"
    assert [c.kind for c in hands.checked([C("click", "", 31), C("click", "", 31)], "Make it three of these.", box)] == ["click", "press", "type"]
    shop = ("Focused: Opera GX: Shop - Opera\n[41] link 'XL Desk Mat'\n    $22.00\n[42] section 'Add to cart'\n[53] link 'Black Hoodie'\n    $48.00\n[54] section 'Add to cart'\n"
            "[57] link 'Cable Ties 50 pack'\n    $6.49\n[58] section 'Add to cart'\n")
    add = lambda said: [c.n for c in hands.checked([C("click", "", 42)], said, shop)]                 # noqa: E731
    assert add("and the desk mat plus the cable ties.") == [42, 58] and add("Add the hoodie and the desk mat to my cart.") == [54, 42] and add("Add the desk mat.") == [42]
    cart = "Focused: Opera GX: Cart - Opera\n    Total $87.49\n[3] button 'Checkout'\n"
    assert hands.asks_page("What's my total looking like?", cart) and not hands.asks_page("What's my balance?", cart)
    assert [(c.kind, c.arg[:5]) for c in hands.checked([C("open", "Pictures")], "Hop into pictures.", "Focused nothing\n")][0] == ("open", "Files")
    assert "check vegetarian" in hands.heard("Programming for the role and Czech Vegetarian.").lower() and "Czech" in hands.heard("Tell me about the Czech Republic.")
    left = "Open my stats problem set that's due. (Courses is open: now what they asked for in it, or nothing if this is it)"
    assert hands.one_more(left) and not hands.one_more(left + left) and not hands.one_more("the rest")


def test_an_email_address_is_typed_whole():
    C = hands.Cmd
    page = "Focused: Opera GX: Sign in - Opera\n[25] entry \"Email or username = ''\"\n[26] password text \"Password = ''\"\n"
    assert hands.checked([C("click", "", 25), C("type", "test")], "Put test at example.com in the email box.", page)[1].arg == "test@example.com"
    assert hands.checked([C("click", "", 25), C("type", "sam@example.com")], "Use sam@example.com for the email.", page)[1].arg == "sam@example.com"
    assert hands.checked([C("click", "", 25), C("type", "test")], "Put test in the username box.", page)[1].arg == "test"


def test_a_filters_list_is_not_left_open():
    C = hands.Cmd
    page = "Focused: Opera GX: Trending - Opera\n[9] button 'Language: Any'\n"
    go = lambda said: [c.kind for c in hands.checked([C("click", "", 9)], said, page)]                 # noqa: E731
    assert go("Filter it to Python.") == ["click", "look"] and go("Click language.") == ["click"]
