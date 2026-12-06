from unittest.mock import AsyncMock, Mock

import pytest

from autogod_code.agent import Agent, Stats
from autogod_code.messages import GO_TEXT
from autogod_code.config import Config, Seat
from autogod_code.llm import SeatState
from autogod_code.sessions import Session


@pytest.mark.parametrize("keep_tokens", [0, 12000])
def test_compact_keeps_two_actual_user_turns(tmp_path, monkeypatch, keep_tokens):
    runner = Agent.__new__(Agent)
    runner.seat_id = "fixture"
    seat = Seat("fixture", "Fixture", "http://fixture.invalid")
    runner.cfg = Config(seats={seat.id: seat}, compact_keep_turns=2, compact_keep_tokens=keep_tokens)
    runner.stats = Stats()
    runner.hooks = Mock()
    runner.session = Session(tmp_path / "session.jsonl")
    first = {"role": "user", "content": "First user message"}
    second = {"role": "user", "content": "Second user message"}
    third = {"role": "user", "content": "Third user message"}
    runner.session.messages = [
        first, {"role": "assistant", "content": "First reply"},
        second, {"role": "assistant", "content": "Second reply"},
        third, {"role": "assistant", "content": "Plan"},
        {"role": "user", "content": GO_TEXT},
        {"role": "assistant", "content": "Third reply"},
    ]
    before = list(runner.session.messages)
    replace = Mock()
    monkeypatch.setattr(runner.session, "replace", replace)
    runner.ready = AsyncMock(return_value=SeatState(status="UP", model="fixture"))
    runner.client = Mock(complete=AsyncMock(return_value=("Fixture summary", {})))
    runner.payload = Mock(return_value={})
    runner.gate_class = "turn"

    # Every await is an immediate mock. Drive the coroutine without an event loop.
    with pytest.raises(StopIteration) as done:
        runner.compact().send(None)

    if keep_tokens:
        # Small chats fit the size budget, so even the older turn stays word for word.
        replace.assert_not_called()
        runner.client.complete.assert_not_awaited()
        assert runner.session.messages == before
        assert done.value.value == "Nothing to compact yet."
        return

    replace.assert_called_once()
    messages, = replace.call_args.args
    assert second in messages
    assert third in messages
    assert messages[1:] == before[2:]
