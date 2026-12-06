"""The starter vault: a small Obsidian-ready folder made on first run (also callable by the installer).

make(path, name) writes only files that do not exist yet, so it is safe to call again and never
overwrites anything the person has edited."""
from pathlib import Path

_SOUL = """\
# SOUL

Who the AI is to {who} and how it should act. Edit this any time; it is read every turn.

## Who you are to {who}
- Example: a patient helper who explains things in plain words.

## How to talk
- Example: short answers first, details after.

## What matters to {who}
- Example: ask before changing anything important.
"""

_MEMORY = """\
# MEMORY

AUTOGOD adds lasting facts here as it learns them, and you can edit this file any time.
"""

_CODING = """\
# CODING

Default rules for working on this computer. Change them to fit you.

- Ask before deleting anything.
- Make small changes, one at a time.
- Say when you are not sure instead of guessing.
- Never touch files outside the project being worked on without asking.
- Check that a change worked before saying it is done.
- Keep passwords and private files out of anything you write.
- Explain what you did in plain words.
"""

_WELCOME = """\
# Welcome

This folder is your AUTOGOD vault: a plain folder of notes. AUTOGOD reads SOUL.md, MEMORY.md and
CODING.md from it every time you chat, and it can search the notes inside.

You can open this folder in Obsidian (a free notes app) to read and edit everything.
In Obsidian choose "Open folder as vault" and pick this folder. Add your own notes in notes/.
"""


def files(name: str = "") -> dict:
    who = (name or "").strip() or "you"
    return {
        "SOUL.md": _SOUL.format(who=who),
        "MEMORY.md": _MEMORY,
        "CODING.md": _CODING,
        "notes/Welcome.md": _WELCOME,
        ".obsidian/app.json": "{}\n",
    }


def make(path, name: str = "") -> list:
    """Create the starter vault at `path`; returns the relative names it wrote. Never overwrites."""
    root = Path(path)
    wrote = []
    for rel, text in files(name).items():
        f = root / rel
        if f.exists():
            continue
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        wrote.append(rel)
    return wrote
