from autogod_code import config


def test_missing_default_uses_an_existing_seat(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(
        "seats:\n  available:\n    url: http://127.0.0.1:8100\ndefault_seat: removed\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG", path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)

    loaded = config.load()

    assert loaded.default_seat in loaded.seats
