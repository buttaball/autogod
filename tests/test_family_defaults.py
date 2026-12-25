import importlib


def test_fresh_home_has_neutral_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    from autogod_code import config
    config = importlib.reload(config)
    try:
        cfg = config.load()
        text = config.CONFIG.read_text(encoding="utf-8")
        assert cfg.core_url == "" and cfg.telegram is False and cfg.cluster_hosts == []
        assert not hasattr(cfg, "god_mode") and cfg.user == "you"
        assert "the user" not in text.lower()
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_old_god_mode_line_in_config_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    from autogod_code import config
    config = importlib.reload(config)
    try:
        config.load()
        config.CONFIG.write_text(config.CONFIG.read_text(encoding="utf-8") + "\ngod_mode: true\n", encoding="utf-8")
        assert not hasattr(config.load(), "god_mode")
    finally:
        monkeypatch.undo()
        importlib.reload(config)
