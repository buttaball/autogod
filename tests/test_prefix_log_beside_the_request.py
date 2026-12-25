"""The prefix log (hashing every message, loading and saving its state file) runs beside the request, not in front of
it: the request goes on the wire first, and the line is still there, in order, when the step ends."""
import asyncio
from unittest.mock import Mock

from autogod_code import prefixlog
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat


def test_request_is_sent_before_the_log_is_written_and_the_log_is_there_after(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    order = []
    real = prefixlog.record

    def record(*args):
        order.append("log")
        return real(*args)

    async def chunks(body):
        order.append("sent")
        await asyncio.sleep(0.05)              # the answer takes a moment: the log is written meanwhile
        yield {"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}], "timings": {"predicted_n": 1}}

    async def no_busy(seat):
        return False

    monkeypatch.setattr(prefixlog, "record", record)
    a._chunks, a.client.busy = chunks, no_busy
    a.hooks = Mock(spec=["step_start", "step_end", "text", "reasoning", "stats", "notice"])

    async def go():
        a.session.add({"role": "user", "content": "one"})
        await a._step()
        a.session.add({"role": "user", "content": "two"})
        await a._step()

    asyncio.run(go())
    assert order[0] == "sent" and order.count("log") == 2
    lines = prefixlog.log_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and "first_change=first" in lines[0] and "first_change=none" in lines[1]
    # one system message: the fixture seat is not the pool (config.through_pool)
    assert a.prefix_state and a.prefix_state["r"] == ["tools", "system", "user", "assistant", "user"]


def test_a_log_write_that_outlives_its_chat_does_not_become_the_new_chats_state(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")

    async def go():
        body = {"tools": [], "messages": [{"role": "user", "content": "x"}]}
        task = asyncio.ensure_future(a._trace_prefix(body, 0, None))
        await asyncio.sleep(0)                 # it has started: the write is in its thread
        a.new_session()
        await task

    asyncio.run(go())
    assert a.prefix_state is None
