import pytest

from autogod_code import config


def _load(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    return config.load()


def test_nonmapping_config_raises(tmp_path, monkeypatch):
    with pytest.raises(config.ConfigError, match="must be a mapping"):
        _load(tmp_path, monkeypatch, "- misplaced list entry\n")


def test_seat_without_url_raises(tmp_path, monkeypatch):
    with pytest.raises(config.ConfigError, match="seats.local needs a url"):
        _load(tmp_path, monkeypatch, "seats:\n  local:\n    label: x\n")


def test_non_numeric_setting_names_the_key(tmp_path, monkeypatch):
    with pytest.raises(config.ConfigError, match="done_ping_after_s"):
        _load(tmp_path, monkeypatch, "done_ping_after_s: soon\n")
    with pytest.raises(config.ConfigError, match="subagents.max_rounds"):
        _load(tmp_path, monkeypatch, "subagents:\n  max_rounds: lots\n")


def test_typo_boolean_names_the_key(tmp_path, monkeypatch):
    with pytest.raises(config.ConfigError, match="web_search"):
        _load(tmp_path, monkeypatch, "web_search: ture\n")
    assert _load(tmp_path, monkeypatch, "web_search: yes\nlearn: off\n").learn is False
