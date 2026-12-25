"""A turn on an engine seat (engines/turn.py): the reply lands in the chat, the CLI session is kept and resumed, a chat
that moved on without the engine is handed over, incognito never goes to the cloud. A fake runner stands in for the
CLI: no real model calls."""
import asyncio
from types import SimpleNamespace

import pytest

from autogod_code import config
from autogod_code.agent import Agent, Stats
from autogod_code.engines import EngineError, EngineResult
from autogod_code.engines import turn as et
from autogod_code.sessions import Session
from autogod_code.tools import Result


class Hooks:
    def __init__(self):
        self.log = []

    def step_start(self): self.log.append(("step_start",))
    def text(self, d): self.log.append(("text", d))
    def reasoning(self, d): self.log.append(("reasoning", d))
    def step_end(self, msg): self.log.append(("step_end", bool(msg.get("tool_calls")), msg.get("content")))
    def tool_start(self, name, args): self.log.append(("tool_start", name)); return name
    def tool_end(self, h, r): self.log.append(("tool_end", h, r.text))
    def stats(self, s): self.log.append(("stats",))
    def notice(self, text, level="info"): self.log.append(("notice", text))


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(et, "HANDOFF", tmp_path / "handoff")
    a = Agent.__new__(Agent)
    a.hooks, a.cwd, a.inbox, a.stats = Hooks(), tmp_path, [], Stats()
    a.session = Session(tmp_path / "chat.jsonl")
    seat = config.Seat(id="opus", label="OPUS 5.5", url="", provider="claude", model="claude-opus-5-5",
                       efforts=("low", "medium", "high", "xhigh", "max"))
    a.cfg = SimpleNamespace(effort="high", auto_compact=0, context_warn=0.75, bypass_permissions=False, seats={"opus": seat}, mcp_servers={},
                            hide_secrets=True)       # the handoff reads it (v1.177.0)
    a.seat_id, a.compact_stuck, a.warned = "opus", False, False
    monkeypatch.setattr(et.usage, "add", lambda *a_, **k: None)
    a.calls = []

    def fake_run(prompt, cwd, hooks, model, effort, session_id="", bypass=False, seat="", **extra):
        a.calls.append({"prompt": prompt, "model": model, "effort": effort, "sid": session_id})

        async def run():
            hooks.step_start()
            hooks.text("Reading it.")
            h = hooks.tool_start("Read", '{"file_path": "note.txt"}')
            hooks.tool_end(h, Result("pineapple"))
            hooks.step_start()
            hooks.text("The word is pineapple.")
            return EngineResult(session_id="sess-1", text="The word is pineapple.")
        return SimpleNamespace(run=run)
    monkeypatch.setitem(et.RUNNERS, "claude", fake_run)
    return a


def test_first_turn_keeps_the_reply_and_the_session(agent):
    asyncio.run(agent.turn("what is the word?"))
    msgs = agent.session.messages
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["content"] == "The word is pineapple."
    assert agent.session.engines["claude"] == {"id": "sess-1", "upto": 2}
    assert agent.calls[0]["prompt"] == "what is the word?" and agent.calls[0]["sid"] == ""
    assert agent.calls[0]["effort"] == "high" and agent.calls[0]["model"] == "claude-opus-5-5"
    log = agent.hooks.log
    # the step with a tool call is closed before its card; the last step is closed at the end
    assert log.index(("step_end", True, "Reading it.")) < log.index(("tool_start", "Read"))
    assert log[-1] == ("step_end", False, "The word is pineapple.")
    # the engine record survives a reload
    assert Session.load(agent.session.path).engines["claude"] == {"id": "sess-1", "upto": 2}


def test_next_turn_resumes_and_hands_over_what_it_missed(agent):
    asyncio.run(agent.turn("what is the word?"))
    agent.session.add({"role": "user", "content": "local question about bananas"})
    agent.session.add({"role": "assistant", "content": "local answer"})
    asyncio.run(agent.turn("and now?"))
    second = agent.calls[1]
    assert second["sid"] == "sess-1"
    assert second["prompt"].startswith("[handoff]") and "bananas" in second["prompt"] and "pineapple" not in second["prompt"]
    assert second["prompt"].endswith("The new message:\nand now?")
    files = list(et.HANDOFF.iterdir())
    assert len(files) == 1 and "bananas" in files[0].read_text(encoding="utf-8")
    assert agent.session.engines["claude"]["upto"] == 6
    asyncio.run(agent.turn("again"))                      # nothing missed: no hand-off
    assert agent.calls[2]["prompt"] == "again"


def test_a_rewind_starts_the_engine_afresh_with_the_cut_chat(agent):
    """/rewind cut the chat, but the CLI's own session (resumed by id) still held the turns that were cut away, so
    the cloud model went on remembering what they had taken back."""
    asyncio.run(agent.turn("what is the word?"))
    asyncio.run(agent.turn("and something I will take back"))
    assert agent.calls[1]["sid"] == "sess-1"
    agent.session.truncate(2)                             # /rewind to before the second message
    asyncio.run(agent.turn("carry on"))
    third = agent.calls[2]
    assert third["sid"] == ""                             # a new CLI session, not the one that saw the cut turn
    assert "what is the word?" in third["prompt"] and "take back" not in third["prompt"]


def test_a_rewind_that_cuts_nothing_the_engine_saw_keeps_its_session(agent):
    asyncio.run(agent.turn("what is the word?"))          # the engine has seen 2 messages
    agent.session.add({"role": "user", "content": "a local question"})
    agent.session.add({"role": "assistant", "content": "a local answer"})
    agent.session.truncate(2)                             # cuts only what the engine never had
    asyncio.run(agent.turn("again"))
    assert agent.calls[1]["sid"] == "sess-1" and agent.calls[1]["prompt"] == "again"


def test_a_chat_that_started_elsewhere_hands_everything_over(agent):
    agent.session.add({"role": "user", "content": "started on strata"})
    agent.session.add({"role": "assistant", "content": "hi from strata"})
    asyncio.run(agent.turn("take over"))
    p = agent.calls[0]["prompt"]
    assert "started on strata" in p and "hi from strata" in p and agent.calls[0]["sid"] == ""


def test_incognito_never_goes_to_the_cloud(agent, tmp_path):
    agent.session = Session(tmp_path / "secret.jsonl", incognito=True)
    with pytest.raises(EngineError, match="incognito"):
        asyncio.run(agent.turn("hello"))
    assert not agent.calls


def test_effort_is_clamped_to_what_the_model_takes(agent):
    agent.cfg.effort = "ultra"                            # codex has ultra; claude tops out at max
    asyncio.run(agent.turn("hi"))
    assert agent.calls[0]["effort"] == "max"
