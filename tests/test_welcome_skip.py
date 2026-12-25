"""The new-chat digest keeps the chats listed in config.welcome_skip out."""
import json
from pathlib import Path

from autogod_code import config
from autogod_code.ui import welcome


def _write(path: Path, cwd: str, title: str, first: str) -> None:
    path.write_text(
        json.dumps({"type": "meta", "created": 1, "cwd": cwd, "seat": "local"}) + "\n"
        + json.dumps({"type": "msg", "msg": {"role": "user", "content": first}}) + "\n"
        + json.dumps({"type": "title", "title": title}) + "\n",
        encoding="utf-8",
    )


def _sessions(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "SESSIONS", tmp_path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)


def test_skip_drops_a_chat_by_its_title(tmp_path, monkeypatch):
    _sessions(tmp_path, monkeypatch)
    _write(tmp_path / "a.jsonl", "/home/user", "Surprise Party Readiness Check", "is the surprise party ready")
    _write(tmp_path / "b.jsonl", "/home/user", "Garden repo status check", "check the garden repo")
    digest = welcome.digest(Path("/home/user"), Path("/nowhere"), ["party", "gift"])
    assert "Garden repo" in digest
    assert "Surprise Party" not in digest
    both = welcome.digest(Path("/home/user"), Path("/nowhere"))       # no skip: both are there
    assert "Surprise Party" in both and "Garden repo" in both


def test_skip_drops_a_chat_by_its_first_message(tmp_path, monkeypatch):
    _sessions(tmp_path, monkeypatch)
    # a title that says nothing about the work, but the first message does
    _write(tmp_path / "a.jsonl", "/home/user", "Late night chat", "find a gift for the birthday")
    _write(tmp_path / "b.jsonl", "/home/user", "Weekly plan", "plan the week")
    digest = welcome.digest(Path("/home/user"), Path("/nowhere"), ["gift"])
    assert "Weekly plan" in digest
    assert "Late night chat" not in digest


def test_skip_drops_a_whole_folder(tmp_path, monkeypatch):
    _sessions(tmp_path, monkeypatch)
    _write(tmp_path / "a.jsonl", "/home/user/party", "Weekly plan", "plan the week")
    digest = welcome.digest(Path("/home/user/party"), Path("/nowhere"), ["/home/user/party"])
    assert digest == ""            # the folder in the list keeps its own chats out of their own welcome