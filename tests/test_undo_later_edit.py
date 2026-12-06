from autogod_code import undo


def test_undo_preserves_edits_made_after_the_tool_change(tmp_path, monkeypatch):
    monkeypatch.setattr(undo, "make_private", lambda *_: None)
    path = tmp_path / "draft.txt"
    path.write_text("original\n", encoding="utf-8")
    snapshots = undo.Snapshots(tmp_path / "snapshots")
    snapshots.save(path)
    path.write_text("tool version\n", encoding="utf-8")
    path.write_text("tool version\nmanual addition\n", encoding="utf-8")

    snapshots.undo()

    assert "manual addition" in path.read_text(encoding="utf-8")
