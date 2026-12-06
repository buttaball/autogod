from pathlib import Path

from autogod_code import config, sessions


def test_recent_sessions_ignores_file_that_disappeared(tmp_path, monkeypatch):
    gone = tmp_path / "gone.jsonl"
    gone.touch()
    kept = tmp_path / "kept.jsonl"
    kept.write_text(
        '{"type": "meta", "created": 1}\n'
        '{"type": "msg", "msg": {"role": "user", "content": "Fixture"}}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "SESSIONS", tmp_path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    monkeypatch.setattr(sessions, "VIEWER", {"name": "", "owner": True})
    stat = Path.stat

    def fixture_stat(path, *args, **kwargs):
        if path == gone:
            raise FileNotFoundError(path)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fixture_stat)

    assert [row.path for row in sessions.recent()] == [kept]
