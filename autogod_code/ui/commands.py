"""The slash commands: the menu list, its rows and the /help text."""
from __future__ import annotations

from rich.text import Text

from .. import site
from .widgets import ACCENT, BOX_EDGE, HOVER, INK


COMMANDS = [
    ("help", "[topic]", "what's here and the keys; /help <topic> opens that page of the manual (/help subagents)"),
    ("status", "", "this AUTOGOD at a glance: folder, brain, context, where the time went, and GPUs (with cluster_hosts)"),
    ("model", "", "pick the model or brain (keeps the conversation); its [★] buttons mark the favourites shift+tab cycles"),
    ("effort", "[level]", "how hard the Claude and Codex models think (default high); /effort alone shows what this one allows"),
    ("update", "", "update this copy (update_command in config; a copy the installer made runs it again)"),
    ("pool", "[on|off|now]", "lend this box's GPU to the pool, or take it back (pool_card_command); off lets agents finish, now stops it this second"),
    *([("gamebox", "[on|off|now]", "the same as /pool: /gamebox on starts Qwen4 on GAMEBOX, off stops it")] if site.GAMING_HOST else []),
    ("voice", "[on|off]", "hands-free talk: just talk, it answers out loud, then listens again; /voice again stops"),
    ("new", "", "start a fresh conversation"),
    ("incognito", "", "fresh conversation that is never saved or remembered; gone when you close"),
    ("resume", "[words]", "open an earlier conversation; with words, only the ones that mention them"),
    ("rename", "title", "rename this conversation"),
    ("export", "", "save this conversation as a markdown file (~/.autogod/exports)"),
    ("compact", "", "squash older turns into a summary"),
    ("jobs", "[stop N]", "background jobs: list them, or stop one"),
    ("gripes", "", "what the model and the harness complained about (the last 30)"),
    ("guides", "", "every guide I can open (built-in, learned, yours), and put a learned one back (/guides undo <name>)"),
    ("dreams", "", "last night's dream: what it tidied in the guides, and the day's ranked gripes"),
    ("agents", "[clean]", "subagents: list them, or clean up the finished ones' worktrees"),
    ("agent", "[--copy] name | task", "start a named subagent, or /agent N opens agent N's chat"),
    ("mcp", "", "MCP servers (Chrome, Gmail...): what's connected and its tools"),
    ("memory", "", "view or edit SOUL / MEMORY / CODING"),
    ("guide", "", "what AUTOGOD is, how to use it, and the rules (family copies)"),
    ("undo", "", "put back the files the last turn changed"),
    ("rewind", "", "go back to an earlier message of yours and edit it (esc esc does the same)"),
    ("diff", "", "show what the last turn changed"),
    ("theme", "", "change the colours (reopens into this conversation)"),
    ("quit", "", "leave"),
]
KEYS = "enter sends · / commands · click anywhere to type · esc stops · ctrl+q quits"


def shown(cfg=None) -> list:
    """The commands this copy lists: /guide only on a family copy, /dreams only with a core (the core writes the dreams).
    A stranger's first /help listed both, and neither could ever do anything there (first-run test).
    Typed in full they still answer."""
    if cfg is None:
        return COMMANDS
    hide = set()
    if not getattr(cfg, "family", False):
        hide.add("guide")
    if not getattr(cfg, "core_url", ""):
        hide.add("dreams")
    if not getattr(cfg, "pool_card_command", ""):
        hide.update(("pool", "gamebox"))
    return [c for c in COMMANDS if c[0] not in hide]


def menu_rows(typed: str, cfg=None):
    """Menu rows for what follows the slash: an exact name first, then names that start with it, then names that
    contain it."""
    q = typed.lower()
    cmds = shown(cfg)
    exact = [c for c in cmds if c[0] == q]
    first = [c for c in cmds if c[0].startswith(q) and c not in exact]
    return exact + first + [c for c in cmds if q in c[0] and c not in exact and c not in first]


def menu_text(rows, sel: int, width: int) -> Text:
    t = Text(no_wrap=True, overflow="ellipsis")
    w = max((len(n) + 1 for n, _, _ in rows), default=0)
    for k, (n, _a, d) in enumerate(rows):
        on = k == sel
        line = f"{'▶' if on else ' '} /{n:<{w}}  {d}"
        line = line[:max(10, width - 4)].ljust(max(10, width - 4))
        t.append("┃ " if on else "│ ", style=f"bold {ACCENT}" if on else BOX_EDGE)
        t.append(line + ("\n" if k < len(rows) - 1 else ""), style=f"bold {ACCENT} on {HOVER}" if on else INK)
    return t


def _help(cfg=None) -> str:
    cmds = shown(cfg)
    w = max(len(n) for n, _, _ in cmds) + 1              # the longest name sets the column
    lines = ["Commands:"] + [f"  /{n:<{w}} {d}" for n, _, d in cmds] + [
        "",
        "Keys: " + KEYS,
        "ctrl+c also stops a turn. Tool calls and thinking fold into one dim line (ran 3 commands, read 2 files): click it "
        "(or tab to it, enter) to open it, then click a card to unfold that one. ctrl+o opens or folds them all; "
        "ctrl+f jumps to the newest failure.",
        "/memory edits SOUL / MEMORY / CODING; a save applies on your next message.",
        "Reading, writing, editing and commands just run (/undo puts files back). A box asks first only when a rule "
        "says why (deleting, pushing, outside the project, secrets): y approve · n deny · a allow for this session.",
        "The manual: /help <topic> (/help commands, /help keys, /help subagents). /guides lists every guide.",
    ]
    return "\n".join(lines)
