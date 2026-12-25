"""Strata's official build (saturn, GAMEBOX Qwen4) ends a stream with OpenAI usage and no timings. Every figure read 0
and the reused tokens counted as read: 74K "read" for a task that reused almost all of it."""
import asyncio
from unittest.mock import Mock

from autogod_code import prefixlog, usage
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat

USAGE = {"prompt_tokens": 12096, "completion_tokens": 23, "total_tokens": 12119,
         "prompt_tokens_details": {"cached_tokens": 11853}}


def _agent(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    monkeypatch.setattr(usage, "add", lambda *a, **k: None)
    seat = Seat("s", "S", "http://fixture.invalid")
    return Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")


def test_usage_only_splits_reused_from_read_and_times_the_write(tmp_path, monkeypatch):
    a = _agent(tmp_path, monkeypatch)
    a._take_stats({"usage": USAGE}, 0.5, 1.5)
    s = a.stats
    assert (s.cached_n, s.prompt_n, s.pred_n, s.ctx_used) == (11853, 243, 23, 12119)
    assert s.write_tps == 22.0 and s.read_tps == 0       # 22 tokens after the first, in 1 s


def test_usage_only_without_cache_details_reads_everything(tmp_path, monkeypatch):
    a = _agent(tmp_path, monkeypatch)
    a._take_stats({"usage": {"prompt_tokens": 100, "completion_tokens": 1, "total_tokens": 101}}, None, None)
    s = a.stats
    assert (s.cached_n, s.prompt_n, s.pred_n) == (0, 100, 1) and s.write_tps == 0


def test_a_whole_stream_with_usage_only(tmp_path, monkeypatch):
    a = _agent(tmp_path, monkeypatch)

    async def chunks(body):
        yield {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": USAGE}

    async def no_busy(seat):
        return False

    a._chunks, a.client.busy = chunks, no_busy
    a.hooks = Mock(spec=["step_start", "step_end", "text", "reasoning", "stats", "notice"])

    async def go():
        a.session.add({"role": "user", "content": "one"})
        await a._step()

    asyncio.run(go())
    assert (a.stats.cached_n, a.stats.prompt_n) == (11853, 243)


def test_usage_it_cant_read_is_said_out_loud_not_zeroed(tmp_path, monkeypatch):
    from autogod_code import problems
    said = []
    monkeypatch.setattr(problems, "warn", lambda text, kind="": said.append(text))
    a = _agent(tmp_path, monkeypatch)
    a._take_stats({"usage": {"total_tokens": 50000}}, 0.5, 1.5)
    assert a.stats.ctx_used == 50000 and said and "can't read" in said[0]
    said.clear()
    b = _agent(tmp_path, monkeypatch)
    b._take_stats({"usage": {"prompt_tokens": 100, "completion_tokens": 5,
                             "prompt_tokens_details": {"cached_tokens": 400}}}, 0.5, 1.5)
    assert b.stats.prompt_n >= 0 and b.stats.cached_n == 0 and said
