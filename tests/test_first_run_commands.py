"""What a stranger's /help lists and what their /update does (first-run test)."""
from types import SimpleNamespace

from autogod_code import site
from autogod_code.ui.commands import COMMANDS, _help, menu_rows, shown


def _names(rows):
    return [r[0] for r in rows]


def test_a_plain_copy_hides_the_family_and_core_commands():
    cfg = SimpleNamespace(family=False, core_url="")
    names = _names(shown(cfg))
    assert "guide" not in names and "dreams" not in names and "help" in names
    assert "/guide " not in _help(cfg) and "/dreams" not in _help(cfg)
    assert _names(menu_rows("dre", cfg)) == []


def test_family_and_core_copies_still_list_them():
    assert "guide" in _names(shown(SimpleNamespace(family=True, core_url="")))
    assert "dreams" in _names(shown(SimpleNamespace(family=False, core_url="http://core:1")))
    assert shown(None) == COMMANDS and "/dreams" in _help()


def test_help_says_how_approvals_really_work():
    text = _help(SimpleNamespace(family=False, core_url=""))
    assert "just run" in text and "write, edit and bash ask first" not in text


def test_site_has_an_update_default_and_a_by_hand_line():
    assert isinstance(site.default_update_command(), list)
    assert site.UPDATE_BY_HAND.strip()


def _public_site():
    """The public build's site.py (in the private repo at public/overlay; in the public tree it is autogod_code/site.py)."""
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "public" / "overlay" / "autogod_code" / "site.py"
    if not p.exists():
        return site
    spec = importlib.util.spec_from_file_location("public_site_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_public_update_runs_the_installer_into_the_same_folders(tmp_path, monkeypatch):
    import os
    import sys
    import pytest
    pub = _public_site()
    if os.name == "nt" or not hasattr(pub, "INSTALL_SH"):
        pytest.skip("the installer default is the public build's, on Linux and macOS")
    venv = tmp_path / "share" / "autogod" / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "autogod").write_text("#!/bin/sh\n")
    link = tmp_path / "bin" / "autogod"
    link.parent.mkdir()
    link.symlink_to(venv / "bin" / "autogod")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "argv", [str(link)])
    monkeypatch.setattr(pub, "__file__", str(venv / "lib" / "site-packages" / "autogod_code" / "site.py"))
    cmd = pub.default_update_command()
    assert cmd[:2] == ["sh", "-c"] and pub.INSTALL_SH in cmd[2]
    assert 'AUTOGOD_INSTALL_DIR="$1"' in cmd[2] and 'AUTOGOD_BIN_DIR="$2"' in cmd[2]
    assert cmd[3:] == ["sh", str(venv.parent), str(link.parent)]
    monkeypatch.setattr(pub, "__file__", str(tmp_path / "src" / "autogod_code" / "site.py"))   # built from source
    assert pub.default_update_command() == []


def test_pool_is_listed_only_where_a_card_can_be_lent():
    assert "pool" not in _names(shown(SimpleNamespace(family=False, core_url="", pool_card_command="")))
    assert "pool" in _names(shown(SimpleNamespace(family=False, core_url="", pool_card_command=["x"])))
