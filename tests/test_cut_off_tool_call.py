"""A reply that hits the token wall in the middle of a tool call must not run that call.

The arguments arrive as cut-off JSON. toolrepair closes the open string and braces so the chat stays valid, which
also made the call runnable: a `write` saved half a file, a `bash` ran half a command, and nothing said so. Now a
call from a reply that ended with finish_reason "length" is not run; its result tells the model it was cut off."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from autogod_code import prefixlog, usage
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat

HOOKS = ["step_start", "step_end", "text", "reasoning", "stats", "notice", "tool_start", "tool_end", "ask"]


def _agent(tmp_path, monkeypatch, rounds):
    """An Agent whose model is a script: one list of stream chunks per request."""
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    monkeypatch.setattr(usage, "add", lambda *a, **k: None)
    seat = Seat("s", "S", "http://fixture.invalid")
    work = tmp_path / "work"
    work.mkdir()
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), work, "s")
    left = list(rounds)
    sent: list[list[dict]] = []

    async def chunks(body):
        sent.append([dict(m) for m in body["messages"]])
        for ch in left.pop(0):
            yield ch

    async def no_busy(seat):
        return False

    async def ready():
        return SimpleNamespace(model="m")

    a._chunks, a.client.busy, a.ready = chunks, no_busy, ready
    a.hooks = Mock(spec=HOOKS)
    a.hooks.ask = a.tools.ask = AsyncMock(return_value="yes")      # anything that asks is approved: nothing but
    return a, work, sent                                           # the cut-off rule stands between a call and a run


def _call(name: str, args_text: str, finish: str) -> list[dict]:
    return [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": name, "arguments": args_text}}]}}]},
            {"choices": [{"delta": {}, "finish_reason": finish}]}]


SAY_DONE = [{"choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}]}]


def _run(a) -> list[dict]:
    async def go():
        a.session.add({"role": "user", "content": "write the file"})
        await a._loop()
    asyncio.run(go())
    return a.session.messages


def test_a_write_cut_off_at_the_token_wall_is_not_run(tmp_path, monkeypatch):
    cut = '{"why": "save the notes", "path": "big.txt", "content": "line 1\\nline 2\\nline 3 was cut ri'
    a, work, sent = _agent(tmp_path, monkeypatch, [_call("write", cut, "length"), SAY_DONE])
    msgs = _run(a)
    assert not (work / "big.txt").exists()                       # half a file was saved here
    call = next(m for m in msgs if m.get("tool_calls"))
    json.loads(call["tool_calls"][0]["function"]["arguments"])   # the chat still holds valid JSON for the server
    result = next(m for m in msgs if m.get("role") == "tool")
    assert result["tool_call_id"] == "c1"
    assert "cut off" in result["content"] and "not run" in result["content"]
    assert len(sent) == 2 and sent[1][-1]["role"] == "tool"      # the model is told, and goes again


def test_a_command_cut_off_at_the_token_wall_is_not_run(tmp_path, monkeypatch):
    cut = '{"why": "make the marker", "command": "echo made > marker.txt && echo this part was cu'
    a, work, _ = _agent(tmp_path, monkeypatch, [_call("bash", cut, "length"), SAY_DONE])
    msgs = _run(a)
    assert not (work / "marker.txt").exists()
    assert "cut off" in next(m for m in msgs if m.get("role") == "tool")["content"]


def test_a_whole_call_still_runs(tmp_path, monkeypatch):
    whole = json.dumps({"why": "save the notes", "path": "big.txt", "content": "line 1\nline 2\n"})
    a, work, _ = _agent(tmp_path, monkeypatch, [_call("write", whole, "tool_calls"), SAY_DONE])
    _run(a)
    assert (work / "big.txt").read_text(encoding="utf-8") == "line 1\nline 2\n"


def test_two_cut_off_calls_in_a_row_stop_the_turn(tmp_path, monkeypatch):
    cut = '{"why": "save the notes", "path": "big.txt", "content": "line 1\\nline 2\\nline 3 was cut ri'
    a, work, sent = _agent(tmp_path, monkeypatch, [_call("write", cut, "length"), _call("write", cut, "length"), SAY_DONE])
    msgs = _run(a)
    assert len(sent) == 2 and not (work / "big.txt").exists()   # no third request: it stopped and said so
    assert any("cut off" in str(c.args[0]) for c in a.hooks.notice.call_args_list)
    assert [m["role"] for m in msgs[-2:]] == ["assistant", "tool"]   # the chat still ends on a call and its result


def test_a_whole_call_before_the_cut_one_still_runs(tmp_path, monkeypatch):
    """Two calls in one reply, the wall inside the second: the first arrived whole and is run."""
    whole = json.dumps({"why": "first", "path": "one.txt", "content": "one\n"})
    cut = '{"why": "second", "path": "two.txt", "content": "tw'
    reply = [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "write", "arguments": whole}}]}}]},
             {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "write", "arguments": cut}}]}}]},
             {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    a, work, _ = _agent(tmp_path, monkeypatch, [reply, SAY_DONE])
    msgs = _run(a)
    assert (work / "one.txt").read_text(encoding="utf-8") == "one\n" and not (work / "two.txt").exists()
    results = {m["tool_call_id"]: m["content"] for m in msgs if m.get("role") == "tool"}
    assert "cut off" not in results["c1"] and "cut off" in results["c2"]


def test_words_already_shown_stay_in_the_chat_when_the_stream_dies(tmp_path, monkeypatch):
    """A stream that fails part-way (a server error, a dropped line) used to drop what had already streamed: it was on
    the screen and nowhere in the conversation, so the next message started from nothing. Now it is kept, marked, the
    way a stop with esc keeps it."""
    a, _, _ = _agent(tmp_path, monkeypatch, [])

    async def chunks(body):
        yield {"choices": [{"delta": {"reasoning_content": "let me think"}}]}
        yield {"choices": [{"delta": {"content": "The answer starts like this"}}]}
        raise RuntimeError("Stream error: the server went away")

    a._chunks = chunks

    async def go():
        a.session.add({"role": "user", "content": "explain"})
        await a._loop()

    try:
        asyncio.run(go())
        raised = ""
    except RuntimeError as e:
        raised = str(e)
    assert "Stream error" in raised                               # the turn still fails, and says why
    last = a.session.messages[-1]
    assert last["role"] == "assistant" and last["content"] == "The answer starts like this\n[interrupted]"
    assert last["reasoning_content"] == "let me think"
