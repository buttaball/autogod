"""A number heard as a word, after desktop, tab and volume."""
import pytest

from autogod_code import hands


@pytest.mark.parametrize("said, meant", [
    ("go to desktop for", "go to desktop four"),
    ("switch to tab to please", "switch to tab two please"),
    ("then go to desk top too", "then go to desktop two"),
    ("volume to ate", "volume to eight"),
])
def test_a_number_that_was_heard_as_a_word(said, meant):
    assert hands.heard(said) == meant


@pytest.mark.parametrize("said", ["close this tab too", "go to desktop for me", "open a new tab to the shop", "turn the volume up too",
                                  "clean the desk top computer", "move this tab to the left"])
def test_the_word_stays_a_word(said):
    assert hands.heard(said) == said
