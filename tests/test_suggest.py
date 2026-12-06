"""TRY THIS (suggest.py): which features a setup is not using, the dismiss file, the system prompt's few lines.
Obsidian, the calendar and the cookbook are faked; nothing is read from this computer."""
import json
import os
from types import SimpleNamespace

import pytest

from autogod_code import suggest


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A setup that uses everything: tips() is empty until a test takes one thing away."""
    monkeypatch.setattr(suggest.config, "HOME", tmp_path / "home")
    state = SimpleNamespace(cfg=SimpleNamespace(vault_dir=str(tmp_path / "vault"), telegram=True, learn=True),
                            sources=[{"type": "local"}], jobs=[{"id": 1}])
    monkeypatch.setattr(suggest, "obsidian_installed", lambda: True)
    monkeypatch.setattr(suggest, "vault_known", lambda vault: True)
    monkeypatch.setattr(suggest.cal, "sources", lambda vault: state.sources)
    monkeypatch.setattr(suggest.cal, "jobs", lambda vault: (state.jobs, []))
    from autogod_code import cookbook
    monkeypatch.setattr(cookbook, "saved", lambda: (object(), 1.0))
    return state


def keys(cfg):
    return [t.key for t in suggest.tips(cfg)]


def test_a_setup_that_uses_everything_gets_no_tips_and_no_prompt_lines(setup):
    assert suggest.tips(setup.cfg) == [] and suggest.prompt_block(setup.cfg) == ""


def test_obsidian_missing_then_vault_not_open(setup, monkeypatch):
    monkeypatch.setattr(suggest, "obsidian_installed", lambda: False)
    monkeypatch.setattr(suggest, "vault_known", lambda vault: False)
    assert keys(setup.cfg) == ["obsidian"]                       # not installed: the vault tip would be noise
    monkeypatch.setattr(suggest, "obsidian_installed", lambda: True)
    (tip,) = suggest.tips(setup.cfg)
    assert tip.key == "vault" and tip.text == "Open vault in Obsidian so you can browse it"


def test_calendar_steps_none_then_no_local_then_no_jobs(setup, monkeypatch):
    setup.sources = []
    assert keys(setup.cfg) == ["calendar"]
    setup.sources = [{"type": "ical"}]
    assert keys(setup.cfg) == ["calendar-local"]
    setup.sources = [{"type": "ical"}, {"type": "local"}]
    setup.jobs = []
    (tip,) = suggest.tips(setup.cfg)
    assert tip.key == "jobs" and tip.action == "section:calendar"


def test_a_calendar_that_cannot_be_read_is_never_guessed_at(setup, monkeypatch):
    def broken(vault):
        raise OSError("vault is gone")

    monkeypatch.setattr(suggest.cal, "jobs", broken)
    assert keys(setup.cfg) == []                                 # can't tell if jobs exist: don't suggest
    monkeypatch.setattr(suggest.cal, "sources", broken)
    assert keys(setup.cfg) == ["calendar"]                       # no sources readable = not connected


def test_settings_tips_and_their_order(setup, monkeypatch):
    from autogod_code import cookbook
    setup.cfg.telegram = False
    setup.cfg.learn = False
    monkeypatch.setattr(cookbook, "saved", lambda: None)
    setup.sources = []
    monkeypatch.setattr(suggest, "obsidian_installed", lambda: False)
    assert keys(setup.cfg) == ["obsidian", "calendar", "telegram", "cookbook", "learn"]


def test_dismissed_tips_stay_gone(setup):
    setup.cfg.telegram = False
    setup.cfg.learn = False
    assert suggest.dismissed() == set()
    suggest.dismiss("telegram")                                  # the home folder does not exist yet: it is made
    suggest.dismiss("telegram")
    suggest.dismiss("zzz")
    assert suggest.dismissed() == {"telegram", "zzz"}
    assert keys(setup.cfg) == ["learn"]
    path = suggest.config.HOME / "suggest.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"dismissed": ["telegram", "zzz"]}
    assert not path.with_suffix(".tmp").exists()


@pytest.mark.parametrize("body", ["", "nope", "[]", '{"dismissed": 5}', "null"])
def test_a_broken_dismiss_file_reads_as_nothing_dismissed(setup, body):
    suggest.config.HOME.mkdir(parents=True)
    (suggest.config.HOME / "suggest.json").write_text(body, encoding="utf-8")
    assert suggest.dismissed() == set()


def test_prompt_block_lists_at_most_four_and_says_when_to_speak(setup, monkeypatch):
    from autogod_code import cookbook
    setup.cfg.telegram = False
    setup.cfg.learn = False
    monkeypatch.setattr(cookbook, "saved", lambda: None)
    setup.sources = []
    monkeypatch.setattr(suggest, "obsidian_installed", lambda: False)
    block = suggest.prompt_block(setup.cfg)
    rows = [r for r in block.splitlines() if r.startswith("- ")]
    assert len(rows) == 4 and rows[0].startswith("- Obsidian isn't installed: ")
    assert all(r.endswith("(Control Center HOME > TRY THIS)") for r in rows)
    assert "learning is off" not in block                        # the fifth is left out
    assert block.startswith("\n\nFeatures this user has not set up yet:\n")
    assert "at most once per chat. Never list them unasked." in block


def test_prompt_block_never_breaks_the_prompt(setup, monkeypatch):
    def boom(cfg):
        raise RuntimeError("anything")

    monkeypatch.setattr(suggest, "tips", boom)
    assert suggest.prompt_block(setup.cfg) == ""


def test_vault_known_reads_obsidians_own_list(tmp_path, monkeypatch):
    conf = tmp_path / "obsidian.json"
    monkeypatch.setattr(suggest, "obsidian_config", lambda: conf)
    vault = tmp_path / "My Vault"
    assert not suggest.vault_known(vault)                        # no file yet
    conf.write_text("not json", encoding="utf-8")
    assert not suggest.vault_known(vault)
    conf.write_text(json.dumps({"vaults": {"a": {"path": str(tmp_path / "other")}, "b": "junk", "c": {}}}),
                    encoding="utf-8")
    assert not suggest.vault_known(vault)
    conf.write_text(json.dumps({"vaults": {"a": {"path": os.path.join(str(vault), "sub", "..")}}}), encoding="utf-8")
    assert suggest.vault_known(vault)                            # the same folder, spelled another way
    conf.write_text("{}", encoding="utf-8")
    assert not suggest.vault_known(vault)


def test_obsidian_counts_as_installed_once_it_has_run(tmp_path, monkeypatch):
    conf = tmp_path / "obsidian.json"
    monkeypatch.setattr(suggest, "obsidian_config", lambda: conf)
    monkeypatch.setattr(suggest.shutil, "which", lambda name: None)
    monkeypatch.setattr(suggest.sys, "platform", "linux")
    assert not suggest.obsidian_installed()
    monkeypatch.setattr(suggest.shutil, "which", lambda name: "/usr/bin/obsidian")
    assert suggest.obsidian_installed()
    monkeypatch.setattr(suggest.shutil, "which", lambda name: None)
    conf.write_text("{}", encoding="utf-8")
    assert suggest.obsidian_installed()
