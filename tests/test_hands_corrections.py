"""They change their mind halfway through a sentence, with a bare "no", "wait" or "actually"."""
import pytest

from autogod_code import hands


@pytest.mark.parametrize("said, meant", [
    ("add the soup no the salad", "add the salad"),
    ("add the soup, actually the salad", "add the salad"),
    ("open the old one wait the one from dana", "open the one from dana"),
    ("go to library wait downloads", "go to downloads"),
    ("set the timer to twenty no thirty", "set the timer to thirty"),
    ("line height twelve no fourteen", "line height fourteen"),
    ("like it no save it", "Save it"),
    ("pause it actually skip it", "Skip it"),
])
def test_what_he_meant(said, meant):
    assert hands.heard(said) == meant


@pytest.mark.parametrize("said", [
    "type no thanks I'm good", "reply saying wait I actually can", "tell them no the other day works", "text sam no rush",
    "search for no country for old men", "there's no sound", "can you actually open it", "open it and wait for it to load",
    "wait what was that", "actually never mind", "scroll down no more", "play the one with no vocals", "is this actually free?",
    "click the one that says no thanks", "go to settings no i can't find it",
])
def test_the_rest_keeps_every_word(said):
    assert hands.heard(said) == said
