"""A word on a long job (autogod_code/voicebrain.py): its own latest step, as one clean spoken sentence, or nothing."""
from autogod_code import voicebrain


def test_comment_is_the_latest_step():
    assert voicebrain.comment(["a", "editing speak.py", "running the **tests**", ""]) == "Running the tests."
    assert voicebrain.comment([]) == "" and voicebrain.comment(["x" * 400]) == ""


def test_a_quick_answer_never_says_something_was_done():
    """"Eight closed the calculator" got "Got it, calculator closed." with nothing done."""
    for x in ("Got it, calculator closed.", "Sure, the tab is closed.", "I'll open that now.", "On it."):
        assert voicebrain.quick_answer(lambda m, x=x: x, "eight clubs of calculators") == ""
    assert voicebrain.quick_answer(lambda m: "Paris.", "capital of france") == "Paris."
    asked = []
    assert voicebrain.quick_answer(lambda m: asked.append(m) or "Sure.", "closed the calculator") == "" and not asked
