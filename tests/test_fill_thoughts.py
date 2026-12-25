"""A step with no thinking goes back to the card with its own reason in the think block, not an empty one: the model
copied the empty ones and stopped thinking."""
import copy
import json
from unittest.mock import Mock

import pytest

from autogod_code import prefixlog, toolrepair
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat


def step(args, thought="", content="", name="run_shell_command"):
    a = args if isinstance(args, str) else json.dumps(args)
    return {"role": "assistant", "content": content, "reasoning_content": thought,
            "tool_calls": [{"id": "c", "type": "function", "function": {"name": name, "arguments": a}}]}


@pytest.mark.parametrize("msg,want", [
    (step({"command": "ls", "why": "See the\nfolder"}), "See the folder"),
    (step({"command": "ls", "description": "List files"}), "List files"),
    (step({"command": "ls"}, content="Looking first.\nmore"), "Looking first."),
    (step({"command": "ls"}), "Next: run_shell_command."),
    (step("not json"), "Next: run_shell_command."),
    (step("[1]"), "Next: run_shell_command."),
    (step({"why": "x"}, thought="I already thought"), "I already thought"),
])
def test_what_goes_in(msg, want):
    before = copy.deepcopy(msg)
    assert toolrepair.fill_thoughts([msg])[0]["reasoning_content"] == want
    assert msg == before                                     # the saved chat keeps what the model wrote


def test_answers_and_his_words_are_left_alone():
    ms = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hey", "reasoning_content": ""},
          {"role": "tool", "tool_call_id": "c", "content": "x"}]
    assert toolrepair.fill_thoughts(ms) == ms


@pytest.mark.parametrize("provider,want", [("local", "See it"), ("other", "")])
def test_only_a_local_seat_gets_it_and_the_same_each_time(tmp_path, monkeypatch, provider, want):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid", provider=provider)
    ag = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    ms = [{"role": "user", "content": "go"}, step({"command": "ls", "why": "See it"}), {"role": "tool", "tool_call_id": "c", "content": "x"}]
    sent = [m for m in ag.payload(ms, "m")["messages"] if m["role"] == "assistant"]
    assert sent[0]["reasoning_content"] == want
    assert ag.payload(ms, "m")["messages"] == ag.payload(ms, "m")["messages"]
