"""Features you are not using yet, and the one thing that sets each up (Jack, 2026-11-18: "AutoGOD should recommend
features that you're not using, you know what I mean? Like if nothing's plugged into your calendar he should
recommend doing that"). Shown in two places, his pick: HOME's TRY THIS tile, and a short list in the system prompt so
the model brings one up in chat only when the conversation makes it clearly useful.

Every check only reads local files and settings; none asks a server. A suggestion the user dismisses stays gone
(~/.autogod/suggest.json).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import cal, config


@dataclass(frozen=True)
class Tip:
    key: str            # stable id, for dismissing
    text: str           # what it would give you, in one line
    button: str         # the one word on its button
    action: str         # docs:<page> / section:<control center tab> / ask:<a message for the model>
    why: str            # what the check found: the model's hint says this


def obsidian_config() -> Path:
    """Where Obsidian keeps its list of vaults (it exists once Obsidian has run)."""
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", "")) / "obsidian" / "obsidian.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    return Path.home() / ".config" / "obsidian" / "obsidian.json"


def obsidian_installed() -> bool:
    if obsidian_config().is_file():
        return True
    if sys.platform == "win32":
        return (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Obsidian" / "Obsidian.exe").is_file()
    if sys.platform == "darwin":
        return Path("/Applications/Obsidian.app").is_dir()
    return bool(shutil.which("obsidian"))


def vault_known(vault: Path) -> bool:
    """Obsidian has this folder in its vault list."""
    try:
        d = json.loads(obsidian_config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    want = os.path.normcase(os.path.abspath(vault))
    return any(os.path.normcase(os.path.abspath(str(v.get("path") or ""))) == want
               for v in (d.get("vaults") or {}).values() if isinstance(v, dict))


def _dismissed_path() -> Path:
    return config.HOME / "suggest.json"


def dismissed() -> set[str]:
    try:
        d = json.loads(_dismissed_path().read_text(encoding="utf-8"))
        return {str(k) for k in d.get("dismissed") or []}
    except (OSError, ValueError, AttributeError, TypeError):     # TypeError: "dismissed" is there but not a list
        return set()


def dismiss(key: str) -> None:
    """Never show this one again. Raises OSError when it can't be saved (the caller says so)."""
    keys = sorted(dismissed() | {key})
    p = _dismissed_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump({"dismissed": keys}, f)
    tmp.replace(p)


def tips(cfg) -> list[Tip]:
    """What this setup isn't using, most useful first, dismissed ones left out."""
    out: list[Tip] = []
    vault = Path(cfg.vault_dir)
    if not obsidian_installed():
        out.append(Tip("obsidian", "Read and edit your notes and calendar in Obsidian", "set up",
                       "docs:obsidian-and-calendar", "Obsidian isn't installed"))
    elif not vault_known(vault):
        out.append(Tip("vault", f"Open {vault.name} in Obsidian so you can browse it", "show me",
                       "docs:obsidian-and-calendar", "this vault isn't open in Obsidian yet"))
    try:
        srcs = cal.sources(vault)
    except (OSError, ValueError):
        srcs = None
    if not srcs:
        out.append(Tip("calendar", "Connect your calendar: deadlines on HOME, jobs on a schedule", "set up",
                       "docs:obsidian-and-calendar", "no calendar is connected (no Full Calendar sources)"))
    elif not any(s.get("type") == "local" for s in srcs):
        out.append(Tip("calendar-local", "Add a local calendar so AUTOGOD can add events and jobs", "show me",
                       "docs:obsidian-and-calendar", "the calendar has no local calendar to write to"))
    else:
        try:
            has_jobs = bool(cal.jobs(vault)[0])
        except (OSError, ValueError):
            has_jobs = True                       # can't tell: don't suggest
        if not has_jobs:
            out.append(Tip("jobs", "Schedule a job: AUTOGOD works on its own at a time you pick", "open",
                           "section:calendar", "no AUTOGOD jobs are scheduled"))
    if not cfg.telegram:
        out.append(Tip("telegram", "Get pings on your phone when a long turn ends", "open", "section:settings",
                       "Telegram pings are off"))
    from . import cookbook
    if cookbook.saved() is None:
        out.append(Tip("cookbook", "See which local model this computer can run", "open", "section:models",
                       "the cookbook has never scanned this computer"))
    if not cfg.learn:
        out.append(Tip("learn", "Let AUTOGOD learn how-tos from your hard turns", "open", "section:memory",
                       "learning is off"))
    gone = dismissed()
    return [t for t in out if t.key not in gone]


def prompt_block(cfg) -> str:
    """The system prompt's few lines: what isn't set up, and when (only then) to mention it."""
    try:
        got = tips(cfg)
    except Exception:                             # a hint is never worth breaking the prompt for
        return ""
    if not got:
        return ""
    lines = "\n".join(f"- {t.why}: {t.text} (Control Center HOME > TRY THIS)" for t in got[:4])
    return ("\n\nFeatures this user has not set up yet:\n" + lines + "\nMention one only when the conversation makes "
            "it clearly useful (they talk about a deadline and no calendar is connected), in one sentence at the end, "
            "at most once per chat. Never list them unasked.")
