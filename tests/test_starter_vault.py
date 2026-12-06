import importlib

NAMES = ["SOUL.md", "MEMORY.md", "CODING.md", "notes/Welcome.md", ".obsidian/app.json"]


def _fresh(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AUTOGOD_HOME", str(home / ".autogod"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("AUTOGOD_CONFIG", raising=False)
    from autogod_code import config
    return importlib.reload(config), home


def _snap(root):
    return {n: (root / n).read_bytes() for n in NAMES}


def test_first_load_creates_vault_and_second_is_stable(tmp_path, monkeypatch):
    config, home = _fresh(tmp_path, monkeypatch)
    try:
        cfg = config.load()
        vault = home / "AUTOGOD"
        assert cfg.memory_dir == vault and cfg.vault_dir == vault
        snap = _snap(vault)
        for _, fn, cap in config.MEMORY_FILES:
            assert 0 < len(snap[fn]) < cap
        assert b"\r\n" not in b"".join(snap.values())
        assert snap[".obsidian/app.json"].strip() == b"{}"
        config.load()
        assert _snap(vault) == snap
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_existing_file_not_overwritten(tmp_path, monkeypatch):
    config, home = _fresh(tmp_path, monkeypatch)
    try:
        from autogod_code import starter_vault
        vault = home / "AUTOGOD"
        vault.mkdir()
        (vault / "SOUL.md").write_text("mine", encoding="utf-8")
        assert starter_vault.make(vault, "Ann") == [n for n in NAMES if n != "SOUL.md"]
        assert (vault / "SOUL.md").read_text(encoding="utf-8") == "mine"
        assert "Ann" in starter_vault.files("Ann")["SOUL.md"]
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_own_dirs_create_nothing(tmp_path, monkeypatch):
    config, home = _fresh(tmp_path, monkeypatch)
    try:
        mine = tmp_path / "mine"
        (home / ".autogod").mkdir()
        (home / ".autogod" / "config.yaml").write_text(
            f'memory_dir: "{mine.as_posix()}"\nvault_dir: "{mine.as_posix()}"\n', encoding="utf-8")
        cfg = config.load()
        assert cfg.memory_dir == mine and cfg.vault_dir == mine
        assert not (home / "AUTOGOD").exists() and not mine.exists()
    finally:
        monkeypatch.undo()
        importlib.reload(config)
