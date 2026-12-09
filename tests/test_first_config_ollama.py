"""A brand-new config points its seat at Ollama when Ollama is the only model server running here (a stranger's first
screen used to say DOWN: the default is llama-server's :8080)."""
import yaml

from autogod_code import config


def _servers(monkeypatch, *up):
    monkeypatch.setattr(config, "_answers", lambda url, timeout=0.4: url in up)


def test_nothing_running_keeps_the_default(monkeypatch):
    _servers(monkeypatch)
    assert config.first_yaml() == config.DEFAULT_YAML


def test_llama_server_running_keeps_the_default(monkeypatch):
    _servers(monkeypatch, config.LLAMA_URL, config.OLLAMA_URL)
    assert config.first_yaml() == config.DEFAULT_YAML


def test_only_ollama_running_points_the_seat_at_it(monkeypatch):
    _servers(monkeypatch, config.OLLAMA_URL)
    seat = yaml.safe_load(config.first_yaml())["seats"]["local"]
    assert seat["url"] == config.OLLAMA_URL and seat["label"] == "Ollama"


def test_ensure_home_writes_it(tmp_path, monkeypatch):
    _servers(monkeypatch, config.OLLAMA_URL)
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(config, "expand", lambda p: tmp_path / "vault")
    config.ensure_home()
    assert config.OLLAMA_URL in (tmp_path / "config.yaml").read_text(encoding="utf-8")
