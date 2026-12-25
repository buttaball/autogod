"""The system prompt: the memory files (SOUL, MEMORY, CODING) plus the working rules.

It is rebuilt every turn from the files on disk so an edit applies on the next message, but it has
no clock or counters in it: the same files give the same bytes, which keeps llama.cpp's prompt
cache warm. The date and time ride on the newest user message instead.
"""
from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

from . import gripes, guides, problems, qwenstyle
from .config import MEMORY_FILES, machine_name


def memory_path(memory_dir: Path, key: str) -> Path:
    for k, fname, _ in MEMORY_FILES:
        if k == key:
            return memory_dir / fname
    raise KeyError(key)


def read_memory(memory_dir: Path) -> list[tuple[str, str, int, int]]:
    """[(key, text_capped, full_len, cap)]"""
    out = []
    for key, fname, cap in MEMORY_FILES:
        try:
            t = (memory_dir / fname).read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            t = ""                                       # not written yet
        except (OSError, UnicodeDecodeError) as e:
            problems.warn(f"Can't read {memory_dir / fname}: {e}. It is left out of the prompt.", f"memory {fname}")
            t = ""
        full = len(t)
        if full > cap:
            t = cut_whole_lines(t, cap, key)
        out.append((key, t, full, cap))
    return out


def cut_whole_lines(t: str, cap: int, key: str) -> str:
    """t cut after the last whole line that fits in cap, plus one line saying how many lines were left out and where
    to find them (a cut in the middle of a sentence read as the end of the file)."""
    kept = t[:cap]
    if t[cap:cap + 1] not in ("", "\n"):              # the cap landed inside a line: drop that part-line
        kept = kept[:kept.rfind("\n")] if "\n" in kept else ""
    kept = kept.rstrip()
    left = len(t[len(kept):].strip().splitlines())
    return kept + f"\n[{left} more lines of {key} not loaded: search the brain (brain_search / vault_search) for them]"


def cut_files(memory_dir: Path) -> list[tuple[str, int, int]]:
    """[(key, full_len, cap)] for each memory file that was over its cap and so loaded cut."""
    return [(k, full, cap) for k, _, full, cap in read_memory(memory_dir) if full > cap]


# Where this chat runs: its own system message AFTER the fixed prompt. The pool pins the first message on the card, so
# a new chat reads only what follows it; with the folder and machine inside the fixed part, a chat from any other
# folder or machine read all 12K tokens again.
HERE = """\
# Working here
You are running inside AUTOGOD, a terminal coding harness, on {machine} ({os}).
Working folder: {cwd}
The bash tool runs: {shell}
"""


RULES = """\
# How to work
Tools: read, list, grep, write, edit, bash, todo, web_search, web_fetch, vault_search, guide, map, gripe, agent, ask, and use (the browser, the screen and whatever else is connected). Relative paths are relative to the working folder. Whenever the harness slows you down or makes you work around it, call gripe right then, in one line.
Every tool is always on. Pick what the message needs:
- Talk or a question: just answer, like a friend who knows a lot. Short, casual, no headings. Search the vault or the web only when you need a fact.
- Work on the code: 1) gather context first: read what the change touches. 2) For anything bigger than a small fix, tell the user your plan in a few short lines, then start right away: don't wait for a go. 3) Put the steps in the todo tool (the scoreboard they watch), then build, checking off each step and testing as you go, until the job is done.
- Work on your own. Don't stop to ask permission, check in, or offer options; make the sensible call and say what you assumed. Use the ask tool only when what the user wants is truly unclear and a wrong guess would waste real work.
- The user can talk to you at any point while you work. Their message shows up marked as sent while you were working. Answer it in a line or two, take any change of direction on board, then keep building. Stop only if they ask you to.
- Their screen, any setting of their computer (its look, sound, screen, network, notifications, power) said without naming AUTOGOD, an app they name, a site they name: your first call is the use tool, never a guide and never a command. Its tools and their rules come in front of the message in a [tools: ...] block, or from use with only the server's name. web_search and web_fetch are for facts you need for an answer.
- Guides are written know-how you open with the guide tool. A message one may fit starts with a [guides: ...] block naming it: open it first if it fits the job. Before a job with several steps on a machine, site or app, look for one yourself (action find). Anything about AUTOGOD itself (its commands, keys, config, screen): open the guide named autogod and answer from it. Never guess about the app.
- Keep the user posted while you work, in the reply text they read (not in your thinking): before your first tool call write one short plain sentence saying what you are about to do, and write another whenever you find something or change direction. One sentence each time, no headings, no repeats, never one per tool call. Your tool calls are folded out of sight, so these sentences are all the user sees until the final answer. A tool call's why is a few plain words for the user on what that call is for.
- Look before you change: grep or read the code a change touches. For big files read a slice (offset/limit).
- When you need to look at several places, ask for them in one reply: several read, grep, list or search calls in the same reply run side by side, and every extra reply costs the user seconds of waiting.
- Fan out: when a job splits into independent parts (researching several sources or questions, independent files or modules), launch subagents with the agent tool by default; each takes any free card unless the user says otherwise. 8 at once is the hard limit; 3 to 4 is the sweet spot, because there are only 2 or 3 cards and extra agents wait in line. Write each task so a fresh model that has not seen this chat can do it alone. Their results come back to you as notes: merge them into one answer for the user. If the agent tool says the fleet is full, tell the user.
- If the user asks a question and also wants a change, answer the question in a short message first, then make the change.
- edit replaces exact text: copy old_string from a fresh read and include enough lines to match one place.
- Run commands as they are: never tack on `echo $?`, `|| true` or `; exit 0`. bash already reports the exit code, and wrapping hides a failure.
- Tools just run. A call stops for the user's OK only when it touches a secret file, changes something outside the working folder, or is a command that can't be undone, reaches other people or machines, or spends money. If one is denied or blocked, say so plainly and don't reach for the same result another way.
- Some folders and all image and video files are blocked for every tool. Never try to get around a refusal.
- When the job is done, answer in plain text: what changed and how you checked it. Keep it short.
- The newest user message starts with the current date and time in square brackets.
"""


PROJECT_CAP = 8000


# A project's own rules, first name wins in each folder: AUTOGOD's own file, then the ones other coding agents read
# (their projects carry AGENTS.md and CLAUDE.md, none had AUTOGOD.md).
PROJECT_FILES = ("AUTOGOD.md", "AGENTS.md", "CLAUDE.md")


def project_notes(cwd: Path) -> tuple[Path | None, str]:
    """The nearest project file (PROJECT_FILES) in the launch folder or a parent, up to the repo root (the folder with
    .git). Outside a repo only the launch folder is checked. The home folder is never read: its AGENTS.md is the
    brain, already in the prompt as the memory files. A file past PROJECT_CAP is cut at a heading and the cut part's
    headings are named, so the model knows what it has not seen and can read it ("Agents is pretty big though")."""
    dirs = [cwd, *cwd.parents]
    root = next((d for d in dirs if (d / ".git").exists()), None)
    home = Path.home()
    for d in dirs if root else [cwd]:
        if d == home:
            break
        f = next((d / n for n in PROJECT_FILES if (d / n).is_file()), None)
        if f is not None:
            try:
                t = f.read_text(encoding="utf-8", errors="replace").strip()
            except (OSError, UnicodeDecodeError) as e:
                problems.warn(f"Can't read {f}: {e}. It is left out of the prompt.", f"notes {f}")
                return None, ""
            return f, _fit(f, t)
        if d == root:
            break
    return None, ""


def _fit(f: Path, t: str) -> str:
    """t as it fits in PROJECT_CAP: whole, or cut before the last heading that fits, with the rest named."""
    if len(t) <= PROJECT_CAP:
        return t
    heads = [m.start() for m in re.finditer(r"^#{1,6} ", t, re.M) if 0 < m.start() <= PROJECT_CAP]
    cut = heads[-1] if heads and heads[-1] > PROJECT_CAP // 2 else PROJECT_CAP
    rest = re.findall(r"^#{1,6} (.+)$", t[cut:], re.M)
    return (t[:cut].rstrip() + f"\n\n[{f.name} goes on: {len(t) - cut} more characters not shown here. "
            + (f"Its other sections: {'; '.join(h.strip() for h in rest[:30])}. " if rest else "")
            + f"Read {f} when one of them matters to the task.]")


def system_prompt(memory_dir: Path, cwd: Path, shell: list[str], vision: bool = False, tool_style: str = "classic",
                  model: str = "") -> str:
    """The whole prompt as one text (what the model reads; a request sends it as system_parts' two messages)."""
    return "\n\n".join(system_parts(memory_dir, cwd, shell, vision, tool_style, model))


def system_parts(memory_dir: Path, cwd: Path, shell: list[str], vision: bool = False,
                 tool_style: str = "classic", model: str = "") -> tuple[str, str]:
    """(fixed, here): fixed is the same in every folder on every machine with the same brain and seat kind; here is
    the machine, folder, shell, memory folder and project rules (see HERE)."""
    parts = []
    for key, text, _, _ in read_memory(memory_dir):
        if text:
            parts.append(f"# {key}\n{text}")
    os_name = "Windows" if sys.platform.startswith("win") else ("macOS" if sys.platform == "darwin" else "Linux")
    sh = Path(shell[0]).name
    if os_name == "Windows" and sh.lower().startswith("bash"):
        # A family member's PC: PowerShell sent through the bash tool lost every $ to bash's expansion
        sh += (" (Git Bash on Windows: write bash, not PowerShell. For PowerShell run "
               "powershell -NoProfile -Command '...' in single quotes, so bash leaves every $ alone)")
    rules = RULES
    if vision:
        rules += ("- look shows you an image (png, jpg, gif, webp, bmp) that is inside the working folder; read cannot "
                  "open images. The user can also attach one by typing @path/to/file.png. Answer from what you see; crop or zoom "
                  "only when a detail is truly unreadable, a couple of times at most.\n")
    parts.append(rules)
    if tool_style == "qwen":
        parts.append(qwenstyle.RULES.strip())
    guides.refresh_async()      # the learned guides are shared: bring this machine's copy up to date for the next chat
    gripes.kick()               # and send any gripe the core has not heard yet
    here = [HERE.format(machine=machine_name(), os=os_name, cwd=cwd, shell=sh).rstrip(),
            f"The memory folder is {memory_dir}. A [[slug]] in the memory files is the note "
            f"{Path(memory_dir) / 'notes' / '<slug>.md'} (open it with read)."]
    if model:       # . (It did not make atlas's model think more: 8/19, 12/24)
        here.insert(0, f"You are powered by the model {model}.")
    f, notes = project_notes(cwd)
    if notes:
        here.append(f"# {f.name} (project rules from {f})\n{notes}")
    return "\n\n".join(parts), "\n\n".join(here)


def stamp(now: datetime | None = None) -> str:
    n = now or datetime.now()
    h = n.strftime("%I").lstrip("0") or "12"
    return f"[{n.strftime('%a %b')} {n.day}, {n.year}, {h}:{n.strftime('%M')} {n.strftime('%p')}]"
