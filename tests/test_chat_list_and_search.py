"""The chat list and chat search read a session file the way the chat itself is loaded.

summary() opened the file strictly: one torn character (a crash mid-write) made its row read "can't read this chat"
while load() opened the same file fine. search() looks through the raw JSON text, where a backslash or a quote is
written escaped, so a word with one in it (a Windows path) never matched."""
from autogod_code import config, sessions


def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SESSIONS", tmp_path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    monkeypatch.setattr(sessions, "VIEWER", {"name": "", "owner": True})


def test_a_torn_character_does_not_hide_the_chat_in_the_list(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    p = tmp_path / "torn.jsonl"
    p.write_bytes(b'{"type": "meta", "created": 1}\n'
                  b'{"type": "msg", "msg": {"role": "user", "content": "fix the build"}}\n'
                  b'{"type": "msg", "msg": {"role": "assistant", "content": "caf\xc3\n'      # cut inside the e-acute
                  b'{"type": "msg", "msg": {"role": "user", "content": "carry on"}}\n')
    row = sessions.summary(p)
    assert row is not None and row.title == "fix the build" and row.turns == 2
    assert "can't read" not in row.title


def test_search_finds_a_windows_path(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    s = sessions.Session(tmp_path / "paths.jsonl")
    s.add({"role": "user", "content": r"open C:\Users\the user\notes.py and say \"hi\""})
    assert [r.path.name for r in sessions.search(r"C:\Users\the user")] == ["paths.jsonl"]
    assert [r.path.name for r in sessions.search("notes.py open")] == ["paths.jsonl"]      # plain words as before
    assert sessions.search(r"C:\Users\nobody") == []
