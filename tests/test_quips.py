"""What /voice says while it works and when it's done: true, short, and not the same line twice in a row."""
import re

import pytest

from autogod_code import quips


@pytest.mark.parametrize("done,fact", [
    ("Went to youtube.com.", "went to youtube.com"), ("pressed ctrl+w", "closed the tab"), ("opened Firefox, pressed ctrl+w", "closed the tab"),
    ("pressed alt+left", "went back"), ("opened Opera GX, searched youtube.com for cats, dogs", "searched youtube.com for cats, dogs"),
    ("typed \"12*3\", pressed enter", "typed \"12*3\""), ("media: pause", "paused it"), ("pressed pgdn twice", "scrolled down"), ("pressed Sign in", "pressed Sign in")])
def test_the_step_he_asked_for(done, fact):
    assert quips.last(done) == fact


def test_every_line_can_be_said():
    for rx, lines in quips.LINES["did"]:
        re.compile(rx)
        assert len(set(lines)) == len(lines) and len(lines) > 1
        for x in lines:
            got = x.format("Wikipedia", "moon")
            assert "{" not in got and got[-1] == "." and len(got.split()) <= 6


def test_not_the_same_line_twice_in_a_row():
    q = quips.Quips()
    assert q.done("closed the tab") != q.done("closed the tab")
    assert "YouTube" in q.done("went to youtube.com") and "Wikipedia" in q.done("went to en.wikipedia.org/wiki/Moon")
    assert q.done("moved the window to desktop 2") == "Moved the window to desktop 2."      # no line: the fact


@pytest.mark.parametrize("fact", ["thinking it through", "thinking about it", "reading the page", "pressing Add to cart", "typing \"piano\"", "scrolling down", "",
                                  "Check the wrong-code state before retyping"])
def test_that_it_is_still_at_it_is_no_news(fact):
    assert quips.news(fact) == ""


def test_what_is_news():
    assert quips.news("opening Steam") == "Steam is still opening."
    assert quips.news("going to youtube.com") == "Still waiting for YouTube to load."
    assert quips.news("looking for the billing section") == "Looking for the billing section."


def test_a_page_by_its_short_name():
    assert quips.at("Checkout - Opera") == "Checkout"
    assert quips.at("youtube.com/results?search_query=x - Opera") == ""


def test_a_button_he_named_himself_is_not_read_back():
    assert quips.he_said_it("pressed Reject", "reject those cookies")
    assert quips.he_said_it("pressed Continue", "hit continue on this")
    assert not quips.he_said_it("pressed Relaxing Piano Music", "click on the first video")


@pytest.mark.parametrize("told, want", [("Pressed Exit full screen keyboard shortcut f.", "left full screen"), ("pressed Mute (m)", "muted it"),
                                        ("pressed Building A Creamy Keyboard - My Favorite Keyboard Builds 4 m", "pressed Building A Creamy Keyboard"),
                                        ("pressed Sign in", "pressed Sign in")])
def test_a_button_by_the_name_somebody_would_say(told, want):
    assert quips.last(told) == want


@pytest.mark.parametrize("did, said", [("pressed \u25b6", "hit play"), ("pressed \u2606", "pressed star"), ("pressed \U0001f6d2 1", "pressed the cart"), ("volume mute", "muted it"),
                                       ("pressed 3. Lofi Beats to Code To", "pressed Lofi Beats to Code To"), ("turned off Marketing offers", "turned off Marketing offers")])
def test_a_sign_is_said_as_a_word(did, said):
    assert quips.last(did) == said


def test_no_jokes_about_sleep():
    from autogod_code import voicebrain
    assert voicebrain.quick_answer(lambda m: "Anytime, man. Go back to sleep or something.", "thanks bro") == "Anytime, man."


def test_an_app_is_called_what_he_calls_it():
    from autogod_code import quips
    assert quips.last("closed gnome-calculator") == "closed Calculator"
    assert quips.last("Minimized org.gnome.Nautilus") == "minimized Files" and quips.last("closed gnome-control-center") == "closed Settings"


def _voice(asked, place="Shop"):
    from autogod_code.ui.duplex import Duplex
    d = Duplex.__new__(Duplex)
    d.asked, d.place, d.news, d.fact, d.began, d.fact_at = asked, place, set(), "", 0.0, 0.0
    return d


def test_a_place_is_news_only_on_the_way_through_a_long_job():
    d = _voice("open my cart so I can see it, then go find the hoodie, get it in extra large and add one")
    d._where = lambda: "Black Hoodie"
    d.fact_at = 14.0
    assert d._news(5.0) == "" and d._news(14.0) == "Black Hoodie is up, doing the rest." and d._news(15.0) == ""
    d = _voice("go to the official python site")
    d._where, d.fact_at = (lambda: "Welcome to Python.org"), 14.0
    assert d._news(20.0) == ""


def test_what_just_opened_is_not_still_opening():
    d = _voice("open my files")
    d._where, d.fact, d.fact_at = (lambda: ""), "opening Files", 10.0
    assert d._news(11.0) == "" and d._news(15.0) == "Files is still opening."
    d.stepped()
    assert d.fact == ""


def test_a_bare_done_is_not_said_late():
    said = []
    d = _voice("go back to the python homepage")
    d.closed = d.muted = d.hears = False
    d.quips, d.talk = quips.Quips(), type("T", (), {"add": staticmethod(said.append)})
    import time
    d.stepped_at = time.monotonic() - 5
    d.did("pressed Python")
    assert said == []
    d.did("pressed Python", "The python homepage is up.")
    d.stepped_at = time.monotonic()
    d.did("pressed Python")
    assert said == ["The python homepage is up.", "Done."]


@pytest.mark.parametrize("x, plan", [("Let me look at that lab page for a starter-file section.", True), ("Okay, I'll check the course page.", True), ("First, let me pull that up.", True),
                                     ("There's no starter file for it.", False), ("The syllabus page only shows the grading policy, so let me check the People tab for office hours info.", True), ("Let me know if you want the other one.", False), ("I'll be honest, it looks bad.", False), ("Your cart has four items.", False)])
def test_what_it_is_about_to_do_is_no_news(x, plan):
    assert quips.plans(x) == plan
