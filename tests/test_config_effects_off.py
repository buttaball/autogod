import pytest

from autogod_code import config


@pytest.mark.parametrize("raw,want", [("off", "off"), ("'off'", "off"), ("lite", "lite"), ("full", "full"), ("nope", "lite")])
def test_effects_off_is_off(tmp_path, monkeypatch, raw, want):
    """YAML reads a bare `effects: off` as false: it still means off, not the default."""
    path = tmp_path / "config.yaml"
    path.write_text(f"effects: {raw}\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)

    assert config.load().effects == want
