from autogod_code import guides


def test_unreadable_guide_does_not_break_the_index(tmp_path, monkeypatch):
    monkeypatch.setattr(guides, "BUILTIN", tmp_path / "empty")
    folder = tmp_path / "guides"
    folder.mkdir()
    (folder / "broken.md").write_bytes(b"\xff")
    (folder / "good.md").write_text("description: Fixture", encoding="utf-8")

    assert any(name == "good" for name, _, _ in guides.index(tmp_path))
