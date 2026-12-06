from autogod_code import config


def test_memory_editor_opens_with_invalid_utf8(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_THEME", "ice")
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code.ui.screens import MemoryScreen

    path = tmp_path / "memory.md"
    raw = b"fixture \xff"
    path.write_bytes(raw)

    screen = MemoryScreen("MEMORY", path, 6000)

    assert isinstance(screen.orig, str)
    assert path.read_bytes() == raw


def test_memory_editor_refuses_an_unreadable_file(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setenv("AUTOGOD_THEME", "ice")
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    from autogod_code.ui.screens import MemoryScreen

    folder = tmp_path / "memory.md"          # exists but can't be read as a file
    folder.mkdir()
    with pytest.raises(OSError, match="can't open"):
        MemoryScreen("MEMORY", folder, 6000)
    assert MemoryScreen("MEMORY", tmp_path / "new.md", 6000).orig == ""     # missing = a new file
