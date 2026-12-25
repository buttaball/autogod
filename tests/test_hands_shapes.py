"""Answers that said what to do in the wrong shape."""
import pytest

from autogod_code import hands

C = hands.Cmd


@pytest.mark.parametrize("answer, want", [
    ('{"do":["look","the sign up button"]}', [C("look", "the sign up button")]),
    ('{"do":["say","Nothing new."]}', [C("say", "Nothing new.")]),
    ('{"do":{"do":["click 12"]}}', [C("click", "", 12)]),
    ('{"do":[{"do":["click 3"]},{"do":["press enter"]}]}', [C("click", "", 3), C("press", "enter")]),
    ('{"do":[{"command":"click","id":"113"},{"command":"type","text":"lofi"}]}', [C("click", "", 113), C("type", "lofi")]),
    ('{"do":[{"index":0,"label":"click","value":"click 115"}]}', [C("click", "", 115)]),
    ('{"do":["click","107"]}', [C("click", "", 107)]),
    ('{"do":["type hello","press enter"]}', [C("type", "hello"), C("press", "enter")]),
])
def test_the_shapes_it_writes_are_read(answer, want):
    assert hands.read(answer) == want


@pytest.mark.parametrize("answer", ['{"do":[]}', '{"do":[{"id":"4"}]}', '{"do":["frobnicate the thing"]}', '{"do":3}', "{", ""])
def test_what_says_nothing_is_still_unreadable(answer):
    assert hands.read(answer) is None
