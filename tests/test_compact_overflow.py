"""A long chat must not die when compaction overflows (the 2026-11-13 soak: a 106K-token chat on a 102K card, compaction
kept 77K as "recent turns", then the compaction request itself got HTTP 400 and every later turn failed).

A fake server stands in for the model card: it counts a request the way the terminal does (chars / 3) plus a 3000-token
system prompt, and answers HTTP 400 in Strata's words when the prompt plus the reply budget does not fit the window."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

from autogod_code import agent as agent_mod
from autogod_code.agent import Agent, Stats
from autogod_code.compaction import KEEP_FRAC, SUMMARY_HEAD
from autogod_code.fitchat import tok as _tok
from autogod_code.config import Config, Seat
from autogod_code.fitchat import fit, trim_msg
from autogod_code.llm import SeatState
from autogod_code.sessions import Session

WINDOW = 102_400
SYSTEM = 3000


def run(coro):
    return asyncio.run(coro)


class FakeCard:
    """client.complete: records every request, refuses the ones that do not fit like Strata does."""

    def __init__(self, window=WINDOW, tokens_per_est=1.0, always_400=False):
        self.window, self.k, self.always_400 = window, tokens_per_est, always_400
        self.sent = []          # (messages, prompt tokens by the card's count)
        self.state = {}

    def count(self, body):
        return int(_tok(body["messages"]) * self.k) + SYSTEM

    async def complete(self, seat, body):
        n = self.count(body)
        self.sent.append((json.dumps(body["messages"], sort_keys=True), n))
        if self.always_400 or n + body["max_tokens"] > self.window:
            raise RuntimeError('HTTP 400: {"error": {"type": "invalid_request_error", "message": "request exceeds the '
                               f'context window: prompt ({n} tokens) leaves no room to answer in the context ({self.window}); '
                               'requests are never truncated"}}')
        return "Goal: finish the job.\nDone so far: most of it.\nNext step: the rest.", {}


def make_agent(tmp_path, card, n_ctx=WINDOW):
    a = Agent.__new__(Agent)
    a.seat_id = "fixture"
    seat = Seat("fixture", "Fixture", "http://fixture.invalid")
    a.cfg = Config(seats={seat.id: seat}, compact_keep_turns=2, compact_keep_tokens=12000, compact_max_tokens=3000,
                   auto_compact=0.8)
    a.stats = Stats(n_ctx=n_ctx)
    a.hooks = Mock()
    a.hooks.set_phase = None
    a.session = Session(tmp_path / "session.jsonl")
    a.client = card
    a.ready = AsyncMock(return_value=SeatState(status="UP", model="fixture"))
    a.payload = lambda msgs, model: {"messages": msgs, "tools": [], "max_tokens": 4096, "_gate": {}}
    a.gate_class = "turn"
    a.compact_stuck = False
    return a


def notes(a):
    return [c.args[0] for c in a.hooks.notice.call_args_list]


def user(t):
    return {"role": "user", "content": t}


def rounds(i0, n, size=4000):
    """n tool rounds (assistant call + big tool result), `size` chars each result, like a job reading files."""
    out = []
    for i in range(i0, i0 + n):
        out.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {
            "name": "bash", "arguments": json.dumps({"command": f"pytest -x tests/t{i}.py"})}}]})
        out.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"round {i} " + "x" * size})
    return out


def report_full(a):
    """What the card's last reply would report: the real size of the chat as it stands."""
    a.stats.ctx_used = _tok(a.session.messages) + SYSTEM
    a.stats.ctx_msgs = len(a.session.messages)


def soak_chat(tmp_path, card, n_rounds=75, size=4000):
    """One user turn of tool rounds, bigger than the window by the card's count: the slug job's shape."""
    a = make_agent(tmp_path, card)
    a.session.messages = [user("add 65 tests to python-slugify, step 4: type hints"), *rounds(0, n_rounds, size)]
    report_full(a)
    return a


def test_overflowing_chat_recovers(tmp_path):
    card = FakeCard()
    a = soak_chat(tmp_path, card)
    assert a.stats.ctx_used > WINDOW, "the fixture must be bigger than the window"
    before = len(a.session.messages)
    run(a._auto_compact())
    m = a.session.messages
    assert len(m) < before and m[0]["content"].startswith(SUMMARY_HEAD)
    assert m[1]["content"].startswith("add 65 tests"), "his message stays word for word"
    # what is kept after the summary is at most a quarter of the window (plus the summary itself)
    assert _tok(m) <= WINDOW * KEEP_FRAC + _tok(m[0]) + 1000
    assert all(not str(n).startswith("Auto compact failed") for n in notes(a))
    # and the chat can go on: one more round fits the window with room for a reply
    a.session.messages += rounds(900, 1)
    assert _tok(a.session.messages) + SYSTEM + 4096 < WINDOW


def test_compaction_request_never_exceeds_window(tmp_path):
    for n_rounds in (30, 75, 150, 400):
        card = FakeCard()
        a = soak_chat(tmp_path, card, n_rounds)
        run(a._auto_compact(force=True))
        assert card.sent, n_rounds
        for _, n in card.sent:
            assert n + 3000 <= WINDOW, (n_rounds, n)
        assert a.session.messages[0]["content"].startswith(SUMMARY_HEAD)


def test_card_counts_higher_than_the_guess_still_recovers_without_resending(tmp_path):
    """The terminal guesses 60K, the card counts 1.9x that: the first request 400s, the retries are smaller each time."""
    card = FakeCard(tokens_per_est=1.9)
    a = make_agent(tmp_path, card)
    a.session.messages = [user("big job"), *rounds(0, 42, 4000)]      # about 56K by the guess, 106K by the card
    a.stats.ctx_used = 0                                              # unknown: nothing real to go on
    run(a._auto_compact(force=True))
    assert len(card.sent) >= 2, "the first request should have been refused"
    assert len({s for s, _ in card.sent}) == len(card.sent), "the same request was sent twice"
    sizes = [n for _, n in card.sent]
    assert sizes == sorted(sizes, reverse=True) and card.sent[-1][1] + 3000 <= WINDOW
    assert a.session.messages[0]["content"].startswith(SUMMARY_HEAD)
    assert "cut down to a list of" not in " ".join(notes(a))          # the fallback notice; "in one go" (trimmed, then written) is fine


def test_every_try_fails_falls_back_to_a_hard_trim_and_the_chat_lives(tmp_path):
    card = FakeCard(always_400=True)
    a = soak_chat(tmp_path, card)
    run(a._auto_compact(force=True))
    assert 2 <= len(card.sent) <= agent_mod.COMPACT_TRIES
    assert len({s for s, _ in card.sent}) == len(card.sent), "the same request was sent twice"
    m = a.session.messages
    assert m[0]["content"].startswith(SUMMARY_HEAD) and "grew too big" in m[0]["content"]
    assert "pytest -x tests/t0.py" in m[0]["content"], "the tool ledger is what is known"
    assert "add 65 tests" in m[0]["content"], "and the first request"
    assert any("too big to write notes" in str(n) for n in notes(a)), "the user gets one plain line"
    assert _tok(m) <= WINDOW * KEEP_FRAC + 6000
    assert a.compacts == 1


def test_no_refire_loop(tmp_path):
    """A job that adds a round every step: compactions are far apart, and never come back to back."""
    card = FakeCard()
    a = make_agent(tmp_path, card)
    a.session.messages = [user("long job"), *rounds(0, 5)]
    fired, i = [], 5
    for step in range(300):
        before = a.compacts
        report_full(a)
        run(a._auto_compact())
        if a.compacts != before:
            fired.append(step)
        a.session.messages += rounds(i, 1, 6000)
        i += 1
        assert _tok(a.session.messages) + SYSTEM < WINDOW, f"the chat outgrew the window at step {step}"
    assert len(fired) >= 3
    gaps = [b - a_ for a_, b in zip(fired, fired[1:])]
    assert min(gaps) >= 10, gaps
    assert not any("failed" in str(n) for n in notes(a))


def test_a_compact_waits_for_growth(tmp_path):
    card = FakeCard()
    a = make_agent(tmp_path, card)
    a.session.messages = [user("one"), *rounds(0, 8), user("two"), *rounds(10, 8), user("three")]
    a.compact_mark = 80_000                          # just squashed, and the chat is still big (say, a huge system prompt)
    a.stats.ctx_used, a.stats.ctx_msgs = 85_000, 0
    run(a._auto_compact())
    assert not card.sent, "fired again with no growth"
    a.stats.ctx_used = 89_000                        # 8% of the window later
    run(a._auto_compact())
    assert card.sent


def test_a_single_huge_turn_is_cut_start_and_end(tmp_path):
    card = FakeCard()
    a = make_agent(tmp_path, card)
    huge = "START-OF-OUTPUT " + "y" * 270_000 + " END-OF-OUTPUT"            # about 90K tokens by itself
    a.session.messages = [user("check the log"), *rounds(0, 6, 2000),
                          {"role": "assistant", "content": "", "tool_calls": [{"id": "big", "type": "function",
                                                                                "function": {"name": "bash", "arguments": "{}"}}]},
                          {"role": "tool", "tool_call_id": "big", "content": huge}]
    report_full(a)
    assert a.stats.ctx_used > 0.8 * WINDOW
    run(a._auto_compact())
    m = a.session.messages
    big = [x for x in m if x.get("tool_call_id") == "big"]
    assert big and "START-OF-OUTPUT" in big[0]["content"] and "END-OF-OUTPUT" in big[0]["content"]
    assert "characters cut from the middle" in big[0]["content"]
    assert _tok(m) <= WINDOW * KEEP_FRAC + _tok(m[0]) + _tok(m[1]) + 1000
    for _, n in card.sent:
        assert n + 3000 <= WINDOW


def test_one_turn_with_no_older_rounds_is_trimmed_in_place(tmp_path):
    """Nothing older to summarise (one question, one giant result): the result is cut down instead of the chat dying."""
    card = FakeCard()
    a = make_agent(tmp_path, card)
    huge = "HEAD " + "z" * 280_000 + " TAIL"
    a.session.messages = [user("read the log"), *rounds(0, 1, 10)[:1], {"role": "tool", "tool_call_id": "c0", "content": huge}]
    report_full(a)
    run(a._auto_compact())
    m = a.session.messages
    assert not card.sent, "no summary request is needed"
    assert "HEAD" in m[2]["content"] and "TAIL" in m[2]["content"] and "cut from the middle" in m[2]["content"]
    assert _tok(m) <= WINDOW // 2 + 500
    assert any("cut down" in str(n) for n in notes(a))


def test_recover_squashes_and_rebuilds_instead_of_giving_up(tmp_path):
    """The turn's own request got HTTP 400 (the dead-chat case): _recover compacts, then hands back a request that fits."""
    card = FakeCard()
    a = soak_chat(tmp_path, card)
    a.seat_id = "fixture"
    a.client.state = {}
    err = RuntimeError('HTTP 400: {"error": {"message": "request exceeds the context window: prompt (106782 tokens) '
                       'leaves no room to answer in the context (102400); requests are never truncated"}}')
    body = a.payload(a.session.messages, "fixture")
    fixed = run(a._recover(err, body, 0))
    assert fixed is not None and fixed["messages"] is a.session.messages or fixed["messages"] == a.session.messages
    assert _tok(fixed["messages"]) + SYSTEM + fixed["max_tokens"] < WINDOW
    assert a.compacts == 1


def test_recover_keeps_less_each_try(tmp_path):
    card = FakeCard()
    a = soak_chat(tmp_path, card)
    a.client.state = {}
    err = RuntimeError("HTTP 400: request exceeds the context window: prompt (99999 tokens) leaves no room to answer "
                       "in the context (102400)")
    keeps = []
    for tries in range(3):
        a.session.messages = [user("job"), *rounds(0, 75)]
        a.stats.ctx_used = 0
        run(a._recover(err, a.payload(a.session.messages, "fixture"), tries))
        keeps.append(_tok(a.session.messages) - _tok(a.session.messages[0]))
    assert keeps[0] > keeps[1] >= keeps[2], keeps
    # The floor is real: below a certain target the chat is already at its minimum (compact_keep_turns rounds, each cut
    # to MIN_CAP), so a tighter try keeps the same thing. With 4000-character tool results (dense: counted near 2
    # characters per token) that floor is reached by the second try, not the third. _recover gives up there instead of
    # sending the same request again.
    assert run(a._recover(err, a.payload([user("job"), *rounds(0, 75)], "fixture"), 3)) is None


def test_fit_keeps_tool_calls_valid_and_never_orphans_a_result():
    msgs = [{"role": "user", "content": "task"}] + rounds(0, 40, 3000)
    msgs[2]["content"] = "T" * 60_000
    msgs[1]["tool_calls"][0]["function"]["arguments"] = json.dumps({"path": "a.py", "content": "w" * 90_000})
    out = fit(msgs, 5000, protect_first=True)
    assert out[0] is msgs[0]
    assert sum(_tok(m) for m in out) <= 5000
    for i, m in enumerate(out):
        for c in m.get("tool_calls") or []:
            assert isinstance(json.loads(c["function"]["arguments"]), dict)
        if m["role"] == "tool":
            assert out[i - 1].get("tool_calls") or out[i - 1]["role"] == "tool", "orphaned tool result"
    t = trim_msg(msgs[1], 200)
    assert json.loads(t["tool_calls"][0]["function"]["arguments"])["path"] == "a.py"
    assert _tok(t) < 1000
    small = [user("a"), {"role": "assistant", "content": "b"}]
    assert fit(small, 5000) == small and fit(small, 5000)[0] is small[0]


def test_dense_tool_output_is_counted_near_its_real_size():
    """chars / 3 is a bad guess for a log or a hex dump. Measured on the 2026-11-14 compact torture: 1.14-1.88 characters
    per token there, which is how a real 72K chat was called 30K, passed the size check and came back HTTP 400. Long
    space-free runs are counted near 2 characters per token; prose and ordinary code keep the plain guess, and nothing is
    ever counted lower than chars / 3, so a chat that fit before still fits."""
    log = "\n".join(f"2026-11-14T03:{m:02d}:01 INFO pool seat{m} drained job-{m}-"
                    f"abcdef0123456789abcdef0123456789 status=ok rc=0" for m in range(60))
    prose = "The scheduler drains the queue and hands each job to a seat. " * 60
    code = "def drain(seat):\n    while queue:\n        job = queue.pop()\n        seat.run(job)\n" * 40
    assert _tok(log) > len(log) // 3, "a log counts more than chars / 3"
    assert _tok(log) < len(log), "and never more than one token per character"
    assert _tok(prose) == len(prose) // 3 and _tok(code) == len(code) // 3, "prose and ordinary code keep the plain guess"
    msgs = [user("read the log"), {"role": "tool", "tool_call_id": "c1", "content": log}]
    out = fit(msgs, 300, protect_first=True)
    assert sum(_tok(m) for m in out) <= 340, "the cut lands near the real budget instead of about 3 times over it"
    assert "cut from the middle" in out[1]["content"] and len(out[1]["content"]) < len(log)
