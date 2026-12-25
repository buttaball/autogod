"""Guides are not in the system prompt: the list was 15,000
characters in every chat and each guide learned changed it, so the card read the prompt again. A message a guide fits
names it instead, and the guide tool can search."""
import asyncio
from unittest.mock import Mock

import pytest

from autogod_code import guides, learn, prompt, sessions
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat
from autogod_code.messages import GO_TEXT, _is_real_user_turn


@pytest.fixture
def mem(tmp_path, monkeypatch):
    monkeypatch.setattr(guides, "LEARNED", tmp_path / "learned")
    g = tmp_path / "brain" / "guides"
    g.mkdir(parents=True)
    for name, desc in (("training-krea2-lora", "How to train a Krea 2 character LoRA with musubi-tuner"),
                       ("checking-steam-deals", "How to scan Steam store deals from the desktop"),
                       ("uploading-to-google-drive", "How to upload a file to Google Drive in the browser"),
                       ("restarting-strata", "Restart Strata on atlas and prove it answers")):
        (g / f"{name}.md").write_text(f"description: {desc}\n\nsteps for {name}\n", encoding="utf-8")
    return tmp_path / "brain"


def _agent(tmp_path, mem):
    seat = Seat("s", "S", "http://fixture.invalid")
    return Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=mem), Mock(), Mock(), tmp_path, "s")


def test_a_new_guide_does_not_change_the_system_prompt(tmp_path, mem):
    before = prompt.system_parts(mem, tmp_path, ["bash"])
    assert "restarting-strata" not in "".join(before)
    (mem / "guides" / "brand-new.md").write_text("description: something new\n", encoding="utf-8")
    assert prompt.system_parts(mem, tmp_path, ["bash"]) == before


def test_only_a_guide_that_fits_is_named(mem):
    assert [n for n, _ in guides.match(mem, "train a krea 2 lora for me")] == ["training-krea2-lora"]
    assert guides.match(mem, "i want pizza") == [] and guides.match(mem, "hey") == []


def test_the_tool_searches_and_an_unknown_name_shows_the_closest(mem):
    assert "restarting-strata: " in guides.lookup(mem, "strata")
    assert "checking-steam-deals" in guides.lookup(mem, "zzzz")        # nothing fits: the names there are
    ok, text = guides.load(mem, "strata-restart")
    assert not ok and "restarting-strata: " in text and "steam" not in text


def test_a_turn_carries_it_once_and_the_screen_never_shows_it(tmp_path, mem, monkeypatch):
    a = _agent(tmp_path, mem)

    async def nothing(*_):
        return None
    for f in ("ready", "_loop", "_name_session"):
        monkeypatch.setattr(a, f, nothing)
    a.tools.mcp = None
    for text in ("restart strata on atlas", "restart strata again"):
        asyncio.run(a.turn(text))
    one, two = (m["content"] for m in a.session.messages if m["role"] == "user")
    assert "\nrestarting-strata: " in one and guides.HINT_TAG not in two
    assert sessions._title(one) == "restart strata on atlas"
    assert _is_real_user_turn({"role": "user", "content": one})


def test_mid_turn_messages_get_it_and_harness_texts_do_not(tmp_path, mem):
    a = _agent(tmp_path, mem)
    a.inbox = ["now scan the steam store deals"]
    a._take_inbox()
    c = a.session.messages[-1]["content"]
    assert "\nchecking-steam-deals: " in c and sessions.strip_blocks(c.split("\n", 1)[1]) == "now scan the steam store deals"
    assert a._guide_hint(GO_TEXT) == ""
    a.tool_off = frozenset({"guide"})
    assert a._guide_hint("train a krea 2 lora") == ""


def test_a_correction_behind_the_block_still_reads_as_one(mem):
    body = guides.hint(mem, "restart strata on atlas") + "no, that's not what I asked"
    assert learn.corrected([{"role": "user", "content": body}])
