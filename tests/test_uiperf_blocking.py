"""Calls that used to run on the UI thread (2026-11-21): the guide sync behind MEMORY, a finished agent's chat."""
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

from autogod_code.ui import agentchat

CFG = 'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(CFG)
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    return CodeApp(shot=True)


def test_a_finished_agents_chat_file_is_read_once_until_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "agent.jsonl"
    path.write_text("x")
    reads = []

    def fake(sub):
        reads.append(1)
        return [{"role": "user", "content": f"task {len(reads)}"}]

    monkeypatch.setattr(agentchat, "messages_of", fake)
    chat = agentchat.AgentChat(1)
    sub = SimpleNamespace(session=path, child=None, state="done")
    assert chat._msgs(sub)[0]["content"] == "task 1"
    for _ in range(5):
        assert chat._msgs(sub)[0]["content"] == "task 1"
    assert len(reads) == 1                               # five more draws, no more reads
    path.write_text("longer now")                        # the file changed: read again
    assert chat._msgs(sub)[0]["content"] == "task 2"
    live = SimpleNamespace(session=path, child=object(), state="running")
    chat._msgs(live)
    chat._msgs(live)
    assert len(reads) == 4                               # a running agent is read live every time
