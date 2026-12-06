from autogod_code import guides


def test_advertised_mixed_case_guide_can_be_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(guides, "BUILTIN", tmp_path / "empty")
    monkeypatch.setattr(guides, "LEARNED", tmp_path / "learned")     # not the real ~/.autogod learned guides
    personal = tmp_path / "guides"
    personal.mkdir()
    (personal / "FixtureGuide.md").write_text("description: fixture\n", encoding="utf-8")
    advertised, = guides.index(tmp_path)

    ok, text = guides.load(tmp_path, advertised[0])

    assert ok, text
    assert "description: fixture" in text
