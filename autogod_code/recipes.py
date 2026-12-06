"""Recipes: features AUTOGOD installs himself, off a locked scoreboard.

A recipe is a guide (guides.py) with `kind: recipe` in its first lines and numbered steps. Each step:

    1. Install the speech model
       do: {python} -m pip install faster-whisper
       check: {python} -c "import faster_whisper"
       undo: {python} -m pip uninstall -y faster-whisper

`do` is the exact command, `check` proves it worked (exit 0 = pass), `undo` puts it back (optional). `{python}` is
the Python running AUTOGOD; `{venv:NAME}` is the Python of a recipe's own env in ~/.autogod/NAME/venv and
`{venvdir:NAME}` that folder (so heavy installs never land in the app's own env). Top lines may also carry
`needs:` (hardware, disk) and `size:` (what it downloads), both shown in the one approval, and `done_if:`, a
command that passes when the feature already works here (then nothing installs at all). The harness runs the commands itself; the model only says start / next / check /
stop, so it can't skip, invent or reorder a step, and a step only ticks when its check passes."""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field

_STEP = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
_KEY = re.compile(r"^\s+(do|check|undo):\s*(.*?)\s*$")


@dataclass
class Step:
    text: str
    do: str = ""
    check: str = ""
    undo: str = ""
    status: str = "pending"      # pending | in_progress | done
    ran: bool = False            # its do command ran (so its undo matters)


@dataclass
class Recipe:
    name: str
    description: str = ""
    needs: str = ""
    size: str = ""
    done_if: str = ""
    steps: list[Step] = field(default_factory=list)
    approved: bool = False

    def current(self) -> Step | None:
        return next((s for s in self.steps if s.status != "done"), None)

    def finished(self) -> bool:
        return all(s.status == "done" for s in self.steps)

    def board(self) -> list[dict]:
        """The scoreboard rows (the todo tool's shape)."""
        return [{"text": s.text, "status": s.status} for s in self.steps]

    def plan_text(self) -> str:
        """The whole list for the one approval: what runs, in order."""
        out = [self.description] if self.description else []
        if self.needs:
            out.append(f"Needs: {self.needs}")
        if self.size:
            out.append(f"Size: {self.size}")
        out.append("")
        for i, s in enumerate(self.steps, 1):
            out.append(f"{i}. {s.text}\n   runs: {s.do or '(nothing, check only)'}")
        return "\n".join(out)

    def undo_text(self) -> str:
        """What ran and how to put it back, newest first ('' when nothing ran)."""
        ran = [s for s in self.steps if s.ran]
        if not ran:
            return ""
        return "\n".join(f"- {s.text}: " + (f"undo with `{s.undo}`" if s.undo else "no undo given")
                         for s in reversed(ran))


def is_recipe(text: str) -> bool:
    return any(re.match(r"^kind:\s*recipe\s*$", l.strip(), re.I) for l in text.splitlines()[:12])


def _meta(text: str, key: str) -> str:
    for line in text.splitlines()[:12]:
        if line.lower().startswith(key + ":"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return ""


def _q(p: str) -> str:
    return f'"{p}"' if " " in p else p


def venv_dir(name: str) -> str:
    home = os.environ.get("AUTOGOD_HOME") or os.path.join(os.path.expanduser("~"), ".autogod")
    return os.path.join(home, name, "venv")


def fill(cmd: str) -> str:
    """`{python}` = the Python running AUTOGOD, `{venv:NAME}` = a recipe env's Python, `{venvdir:NAME}` its
    folder (each quoted when it has spaces)."""
    def env(m):
        d = venv_dir(m.group(2))
        if m.group(1) == "venvdir":
            return _q(d)
        return _q(os.path.join(d, "Scripts", "python.exe") if sys.platform.startswith("win")
                  else os.path.join(d, "bin", "python"))
    cmd = re.sub(r"\{(venv|venvdir):(\w+)\}", env, cmd)
    return cmd.replace("{python}", _q(sys.executable or "python3"))


def parse(name: str, text: str) -> tuple[Recipe | None, str]:
    """(recipe, '') or (None, what is wrong with it)."""
    r = Recipe(name, _meta(text, "description"), _meta(text, "needs"), _meta(text, "size"), fill(_meta(text, "done_if")))
    step = None
    for line in text.splitlines():
        if m := _STEP.match(line):
            step = Step(m.group(2)[:200])
            r.steps.append(step)
        elif step and (m := _KEY.match(line)):
            setattr(step, m.group(1), fill(m.group(2)))
    if not r.steps:
        return None, f"Recipe {name} has no numbered steps."
    bad = [s.text for s in r.steps if not s.check]
    if bad:
        return None, f"Recipe {name} is broken: no check on step(s): " + "; ".join(bad)
    return r, ""
