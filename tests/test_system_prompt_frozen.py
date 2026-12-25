"""The system prompt is built once per chat. Built per request, a memory line accepted mid-chat, a guide the review just
saved or a guide that synced in changed message 0 and the card read the whole chat again (prefix.log 
4:20 PM: first_change=0, +187 characters). A new chat, a resumed chat and a compact pick the changes up."""
import asyncio
from unittest.mock import Mock

from autogod_code.agent import Agent
from autogod_code.config import Config, Seat


def _agent(tmp_path):
    mem = tmp_path / "memory"
    mem.mkdir()
    (mem / "MEMORY.md").write_text("- the user likes tabs\n", encoding="utf-8")
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=mem), Mock(), Mock(), tmp_path, "s")
    return a, mem


def _sys(a):
    m = a.payload([{"role": "user", "content": "hi"}], "m")["messages"]
    return m[0]["content"] + "\n\n" + m[1]["content"]    # the fixed part, then where it runs


def test_memory_and_project_file_changes_wait_for_the_next_chat(tmp_path):
    a, mem = _agent(tmp_path)
    first = _sys(a)
    assert "the user likes tabs" in first
    (mem / "MEMORY.md").write_text("- the user likes tabs\n- and hates amber\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("always run the tests", encoding="utf-8")
    assert _sys(a) == first                      # same chat: byte for byte, whatever changed on disk
    a.new_session()
    second = _sys(a)
    assert "and hates amber" in second and "always run the tests" in second
    assert _sys(a) == second


def test_resume_and_compact_rebuild_it(tmp_path):
    a, mem = _agent(tmp_path)
    a.session.add({"role": "user", "content": "one"})
    a.session.add({"role": "assistant", "content": "two"})
    path = a.session.path
    first = _sys(a)
    (mem / "MEMORY.md").write_text("- changed once\n", encoding="utf-8")
    assert _sys(a) == first
    a.resume(path)
    assert "changed once" in _sys(a)
    (mem / "MEMORY.md").write_text("- changed twice\n", encoding="utf-8")
    assert "changed twice" not in _sys(a)
    a.refresh_prompt()                           # what a compact calls once the chat has been rewritten
    assert "changed twice" in _sys(a)


def test_a_compact_calls_refresh(tmp_path):
    a, mem = _agent(tmp_path)
    for i in range(6):
        a.session.add({"role": "user", "content": f"ask {i}"})
        a.session.add({"role": "assistant", "content": f"answer {i}"})
    first = _sys(a)
    (mem / "MEMORY.md").write_text("- learned mid chat\n", encoding="utf-8")

    async def ready():
        return Mock(model="m")

    async def complete(seat, body):
        return "Goal: test\nDone so far: all of it", {}

    a.ready = ready
    a.client.complete = complete
    assert asyncio.run(a._squash(8)) is True
    assert _sys(a) != first and "learned mid chat" in _sys(a)


def test_a_real_change_of_what_it_is_made_from_rebuilds_it(tmp_path):
    a, _ = _agent(tmp_path)
    first = _sys(a)
    other = tmp_path / "elsewhere"
    other.mkdir()
    a.cwd = other                                # they moved to another folder: the prompt names it
    assert _sys(a) != first and str(other) in _sys(a)
