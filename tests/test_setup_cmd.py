"""`autogod setup`: looks without changing anything, adds the desktop server once, never runs sudo."""
import subprocess

import yaml

from autogod_code import cli, config, setup_cmd


def _home(tmp_path, monkeypatch, text):
    f = tmp_path / "config.yaml"
    f.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", f)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    monkeypatch.setattr(setup_cmd, "look", lambda: 0)
    monkeypatch.setattr(setup_cmd.sys, "platform", "linux")
    return f


SEATS = 'default_seat: local\nseats:\n  local:\n    label: "Local"   # mine\n    url: "http://127.0.0.1:8080/v1"\n'


def test_the_desktop_server_is_added_once_and_the_rest_stays(tmp_path, monkeypatch):
    f = _home(tmp_path, monkeypatch, SEATS)
    monkeypatch.setattr(setup_cmd, "_configured", lambda: "desktop" in (yaml.safe_load(f.read_text()).get("mcp_servers") or {}))
    assert setup_cmd.main(["desktop"]) == 0
    once = f.read_text()
    assert once.startswith(SEATS) and yaml.safe_load(once)["mcp_servers"]["desktop"]["command"][1].endswith("desktop_linux.py")
    assert setup_cmd.main(["desktop"]) == 0 and f.read_text() == once
    assert [p.read_text() for p in tmp_path.glob("config.yaml.bak-*")] == [SEATS]


def test_servers_that_are_there_are_kept(tmp_path, monkeypatch):
    f = _home(tmp_path, monkeypatch, SEATS + "mcp_servers:\n  chrome:\n    command: [\"x\"]   # keep\n")
    monkeypatch.setattr(setup_cmd, "_configured", lambda: False)
    assert setup_cmd.main(["desktop"]) == 0
    assert set(yaml.safe_load(f.read_text())["mcp_servers"]) == {"chrome", "desktop"} and "# keep" in f.read_text()


def test_looking_changes_nothing_and_nothing_runs_sudo(tmp_path, monkeypatch, capsys):
    ran = []
    real = subprocess.run
    monkeypatch.setattr(setup_cmd.subprocess, "run", lambda a, **k: (ran.append(a), real(["true"], **{x: v for x, v in k.items() if x != "cwd"}))[1])
    monkeypatch.setattr(setup_cmd, "_configured", lambda: False)
    assert cli.main(["setup"]) == 0
    out = capsys.readouterr().out
    assert "voice:" in out and "screen:" in out and not any("sudo" in str(a) for a in ran)


def test_a_word_it_does_not_know():
    assert setup_cmd.main(["nonsense"]) == 2


def test_what_voice_asks_about(tmp_path, monkeypatch):
    from autogod_code import site
    for line, want in (("", site.VOICE_ASKS), ("voice_asks: all\n", "all"), ("voice_asks: money\n", "money"), ("voice_asks: x\n", site.VOICE_ASKS)):
        _home(tmp_path, monkeypatch, SEATS + line)
        assert config.load().voice_asks == want, line
