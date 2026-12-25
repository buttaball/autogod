"""The helpers about a chat (title, tl;dr + guess, recap, memory lines, the welcome list) must not change anything the
chat template puts before the conversation. The template on the user's cards writes "Reasoning effort is set to xhigh..."
as the first line of the prompt only when thinking is on, so a thinking-off helper made the card read the whole chat
again, and again for their next message (59,860 and 67,889 tokens, 43 s and 49 s)."""
import asyncio
import inspect
import json
from unittest.mock import Mock

from autogod_code import agent as agent_mod
from autogod_code.agent import SIDE_THINK, Agent
from autogod_code.config import Config, Seat
from autogod_code.llm import SeatState
from autogod_code.prompts import MEMORY_PROMPT, PREDICT_PROMPT, RECAP_PROMPT, TITLE_PROMPT
from autogod_code.ui import welcome


def _agent(tmp_path):
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    a.session.messages[:] = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    return a


def _prefix_parts(body):
    """Everything the chat template renders before the newest message."""
    return json.dumps([body["tools"], body["chat_template_kwargs"], body.get("tool_choice"), body["messages"][:-1]],
                      sort_keys=True)


def test_aside_changes_only_the_last_message_and_the_budget(tmp_path):
    a = _agent(tmp_path)
    turn = a.payload([*a.session.messages, {"role": "user", "content": "next"}], "m")
    side = a.aside(PREDICT_PROMPT, 100, "m")
    assert _prefix_parts(side) == _prefix_parts(turn)
    assert side["chat_template_kwargs"] == {"enable_thinking": True} and "tool_choice" not in side
    assert side["messages"][-1] == {"role": "user", "content": PREDICT_PROMPT}
    assert side["max_tokens"] == 100 + SIDE_THINK
    assert {k for k in side if side[k] != turn.get(k)} == {"messages", "max_tokens"}


def test_every_chat_helper_is_sent_with_thinking_as_the_turn_has_it(tmp_path):
    a = _agent(tmp_path)
    sent = []

    async def ready(kind="side"):
        return SeatState(model="m")

    async def complete(seat, body):
        sent.append(body)
        return "SUMMARY: did it\nNEXT: thanks", {}

    a.side_ready = ready
    a.client.complete = complete
    a.client.state = {"s": SeatState(model="m")}      # one record per seat: the turn and every helper read the name there

    async def go():
        await a._name_session()
        await a.predict()
        await a.recap()
        await a.memory_suggest()

    asyncio.run(go())
    asks = [b["messages"][-1]["content"] for b in sent]
    assert asks == [TITLE_PROMPT, PREDICT_PROMPT, RECAP_PROMPT, MEMORY_PROMPT]
    turn = a.payload([*a.session.messages, {"role": "user", "content": "next"}], "m")
    for b in sent:
        assert _prefix_parts(b) == _prefix_parts(turn), b["messages"][-1]["content"][:30]
        assert b["max_tokens"] > SIDE_THINK       # room to think, then the answer


def test_no_helper_turns_thinking_off_in_the_source():
    for fn in (Agent._name_session, Agent.predict, Agent.recap, Agent.memory_suggest, Agent.aside, welcome.suggestions):
        src = inspect.getsource(fn)
        assert "enable_thinking" not in src and "reasoning_effort" not in src, fn.__qualname__
    assert agent_mod.TITLE_TIMEOUT >= 15 and welcome.TIMEOUT >= 15     # they think before they answer now
