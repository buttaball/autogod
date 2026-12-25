"""A reply that says what it is doing and does nothing gets one push to do it."""
from autogod_code.agent import ONLY_SAID


def test_what_counts_as_only_saying_it():
    for x in ("Typing slurp10 into the promo field and pressing Apply.", "Okay, opening Spotify now.", "Clicking Save."):
        assert ONLY_SAID.match(x), x
    for x in ("Done. Spotify is open.", "The page says 10% off.", "I can't press that one.", "Opened Files."):
        assert not ONLY_SAID.match(x), x
