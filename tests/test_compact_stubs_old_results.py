"""At compact time the big tool results of turns that are already over are cut to their start and end in the part
that stays word for word. The chat is read from the top after a compact anyway, so it costs no extra re-read, and the
kept part no longer carries a 20K-token file listing into every turn until the next compact. The turn in progress is
never touched, and the notes request itself is not changed (it must stay an extension of what the card holds)."""
import asyncio
from unittest.mock import Mock

from autogod_code.agent import Agent
from autogod_code.compaction import STUB_OVER, STUB_TO, stub_old_results
from autogod_code.config import Config, Seat
from autogod_code.fitchat import tok

BIG = "line of a big file\n" * 1200           # about 7,600 tokens


def _turn(ask, result, cid):
    return [{"role": "user", "content": ask},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "type": "function", "function": {"name": "read", "arguments": '{"path": "a.py"}'}}]},
            {"role": "tool", "tool_call_id": cid, "content": result},
            {"role": "assistant", "content": "done with " + ask}]


def test_only_big_results_of_finished_turns_are_cut():
    tail = [*_turn("first", BIG, "c1"), *_turn("second", "small result", "c2"), *_turn("third", BIG, "c3")]
    out, n, saved = stub_old_results(tail)
    assert n == 1 and saved > tok(BIG) - STUB_TO - 200
    assert tok(out[2]) <= STUB_TO + 50 and "characters cut from the middle" in out[2]["content"]
    assert out[2]["content"].startswith("line of a big file") and out[2]["tool_call_id"] == "c1"
    assert out[10] is tail[10] and tok(out[10]) > STUB_OVER          # the newest turn's big result is whole
    assert [m for i, m in enumerate(out) if i != 2] == [m for i, m in enumerate(tail) if i != 2]
    assert tail[2]["content"] == BIG                                  # the input list is not changed


def test_a_tail_inside_one_long_turn_is_left_alone():
    rounds = _turn("only", BIG, "c1")[1:] + _turn("x", BIG, "c2")[1:]    # no user message in it at all
    out, n, saved = stub_old_results(rounds)
    assert (out, n, saved) == (rounds, 0, 0)
    assert stub_old_results([]) == ([], 0, 0)


def test_a_compact_stubs_the_kept_part_but_sends_the_notes_request_whole(tmp_path):
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    msgs = [*_turn("zero", "old", "c0"), *_turn("first", BIG, "c1"), *_turn("second", BIG, "c2")]
    for m in msgs:
        a.session.add(m)
    sent = []

    async def ready():
        return Mock(model="m")

    async def complete(seat, body):
        sent.append(body)
        return "Goal: test\nDone so far: zero", {}

    a.ready, a.client.complete = ready, complete
    assert asyncio.run(a._squash(4)) is True
    asked = sent[0]["messages"]
    assert [m.get("content") for m in asked[1:-1]] == [m.get("content") for m in msgs]     # the request: untouched (one system message: not a pool seat)
    kept = a.session.messages
    assert kept[0]["content"].startswith("[Summary of the earlier conversation]")
    results = [m for m in kept if m.get("role") == "tool"]
    assert len(results) == 2 and tok(results[0]) <= STUB_TO + 50 and results[1]["content"] == BIG
    notes = [c.args[0] for c in a.hooks.notice.call_args_list]
    assert any("1 big tool result from finished turns was cut" in t for t in notes), notes
