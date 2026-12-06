"""Helpers about this chat (tl;dr, recap, memory, learning) go as the chat's own request at the back of its card's line.
As side requests the pool refused every one with 409 side_on_hot_chat (Jack, 2026-11-18: "learning breaks and then
recaps break")."""
import inspect
from unittest.mock import Mock

from autogod_code import learn
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat


def test_behind_is_agent_low_and_keeps_the_save(tmp_path):
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    body = a.behind(a.payload([{"role": "user", "content": "hi"}], "m"))
    assert body["_gate"]["class"] == "agent" and body["_gate"]["priority"] == "low"
    assert "strata_checkpoint" not in body


def test_no_helper_is_sent_as_side_or_on_a_clock():
    for fn in (Agent.predict, Agent.recap, Agent.memory_suggest, learn._ask, learn.review):
        src = inspect.getsource(fn)
        assert "one_shot" not in src and "wait_for" not in src, fn.__qualname__


def test_helpers_skip_cloud_seats(tmp_path):
    """On a Claude or Codex seat the helpers just don't happen: no probe, no request, no "failed" warning. They used to
    reach llm.stream, which refuses every engine seat (Jack, 2026-11-30)."""
    import asyncio
    seat = Seat("opus", "OPUS 5.5", "", provider="claude", model="opus")
    client = Mock()
    a = Agent(Config(seats={"opus": seat}, default_seat="opus", memory_dir=tmp_path), client, Mock(), tmp_path, "opus")
    assert asyncio.run(a.bg_ready()) is None
    assert asyncio.run(a.side_ready()) is None
    assert asyncio.run(a.predict()) is None
    client.probe.assert_not_called()
    client.complete.assert_not_called()
