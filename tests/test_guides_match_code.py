"""The built-in AUTOGOD manual (autogod_code/guides/autogod/) has to match the code both ways, or the model reads old
docs and tells the user wrong things (Jack, 2026-11-18). Every slash command and key the app has is in the manual,
and every one the manual names still exists."""
import re
from pathlib import Path

import pytest

pytest.importorskip("textual")
from autogod_code.ui import app as ui_app  # noqa: E402
from autogod_code.ui import commands as ui_commands  # noqa: E402

GUIDE = Path(ui_app.__file__).resolve().parents[1] / "guides" / "autogod"
UI = Path(ui_app.__file__).resolve().parent


def code_commands() -> set[str]:
    return {c[0] for c in ui_commands.COMMANDS}


def manual_commands() -> set[str]:
    return set(re.findall(r"^- /([a-z][a-z-]*)", (GUIDE / "commands.md").read_text(encoding="utf-8"), re.M))


def test_every_command_is_in_the_manual():
    missing = code_commands() - manual_commands()
    assert not missing, f"commands.md has no '- /name' line for: {sorted(missing)}"


def test_the_manual_names_no_dead_command():
    dead = manual_commands() - code_commands()
    assert not dead, f"commands.md lists commands the app no longer has: {sorted(dead)}"


def app_keys() -> set[str]:
    out = set()
    for b in ui_app.CodeApp.BINDINGS:
        key = b.key if hasattr(b, "key") else b[0]
        for k in str(key).split(","):
            out.add({"escape": "esc"}.get(k.strip(), k.strip()))
    return out


def test_every_app_key_is_in_the_manual():
    text = (GUIDE / "keys.md").read_text(encoding="utf-8")
    missing = {k for k in app_keys() if not re.search(rf"(^|[\s(,]){re.escape(k)}([\s:,)]|$)", text, re.M)}
    assert not missing, f"keys.md never mentions: {sorted(missing)}"


def test_the_manual_names_no_dead_key():
    text = (GUIDE / "keys.md").read_text(encoding="utf-8")
    named = set(re.findall(r"^- ((?:ctrl|shift|alt)\+[a-z]+)", text, re.M))
    ui_src = "\n".join(p.read_text(encoding="utf-8") for p in UI.rglob("*.py"))
    dead = {k for k in named if f'"{k}"' not in ui_src and f"'{k}'" not in ui_src}
    assert not dead, f"keys.md lists keys nothing in the app binds: {sorted(dead)}"
