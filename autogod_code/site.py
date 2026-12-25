"""Names and rules for one particular setup (machines, GPU cards, a shared core). Generic values here.

Fork-friendly: if you run AUTOGOD across several machines of your own, this is the one file to fill in.
"""
from __future__ import annotations

import os

CORE_NAME = "the core"          # what the shared core is called in messages ("the core did not answer")

# -- core (danger, llm, tools, agents) --
# danger.py: ssh aliases for your own machines, reached without asking (config cluster_hosts adds more)
OWN_SSH_ALIASES: frozenset[str] = frozenset()
# danger.py: hostname of a PC whose GPU is kept for games; running a model on it asks first ("" = no such rule)
GAMING_HOST = ""
# danger.py: the reason shown when a command pokes low-level hardware (firmware, MSRs, sensor chips)
LOWLEVEL_WHY = "this pokes low-level hardware (firmware, CPU registers or sensor chips)"
# llm.py: the pool's cards, offered as the other choices when one is down (empty = just "another seat")
POOL_CARDS: tuple[str, ...] = ()
# tool_schemas.py: how the agent tool's description says to pin a seat (appended after "...and stays there.")
AGENT_PIN_HINT = " Pin a seat with seat only when the job needs a particular one."
# tool_schemas.py: the agent tool's `seat` parameter description
AGENT_SEAT_HELP = "A seat id from config.yaml; omit it to use the default."
# cal.py: a word in an event title that marks work from an outside site; such events get their own kind ("" = none)
CAL_SCHOOL_KIND = ""

# cookbook.py: the share of RAM a model may take (tune it so the cookbook's picks match what your machines really run)
COOKBOOK_RAM_SHARE = 0.6
# bar.py: the port of a pool queue in front of your seats; a seat whose url has it is described as "through the pool
# queue" (0 = no pool)
POOL_PORT = 0
# cli.py: the port of the web brain, shown in --help (0 = leave the port out)
WEB_PORT = 0

# search.py: vault folders the note search never opens (private notes that must not reach a model), by folder name
VAULT_PRIVATE_DIRS: frozenset[str] = frozenset()

# -- ui (themes, screens, welcome) --
# ui/widgets.py: one colour per brain for the chat bar's word, keyed by seat id, as "#rrggbb" written in the ice look
# (the theme moves it), e.g. {"main": "#cf8a52", "fast": "#eaf4ff"}. A seat not listed keeps the text colour.
SEAT_INK: dict[str, str] = {}

# -- family pool --
# family.py: who runs the pool and approves new computers, in the messages a family copy shows
POOL_OWNER = "the pool owner"

# -- updates --
INSTALL_SH = "https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.sh"
INSTALL_PS1 = "https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.ps1"
# ui/updatectl.py: what /update says when config.yaml has no update_command and default_update_command() gives none
UPDATE_BY_HAND = ("To update, close AUTOGOD and run the install line again: "
                  + (f"irm {INSTALL_PS1} | iex" if os.name == "nt" else f"curl -fsSL {INSTALL_SH} | sh")
                  + " (or set update_command in config.yaml).")


def default_update_command() -> list[str]:
    """ui/updatectl.py: what /update runs when config.yaml's update_command is empty. On Linux and macOS, a copy the
    installer made runs the installer again, into the same folders. [] = none (Windows, where the running program's
    files are locked, and a copy built from source, which updates with git): /update says UPDATE_BY_HAND."""
    import sys
    from pathlib import Path
    venv = Path(sys.prefix)
    if os.name == "nt" or venv.name != "venv" or "site-packages" not in Path(__file__).parts:
        return []
    cmd = f'curl -fsSL {INSTALL_SH} | AUTOGOD_INSTALL_DIR="$1"'
    args = ["sh", "-c", "", "sh", str(venv.parent)]
    link = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    try:
        if link is not None and link.is_symlink() and link.resolve() == (venv / "bin" / "autogod").resolve():
            cmd += ' AUTOGOD_BIN_DIR="$2"'                # the folder the installer put `autogod` in
            args.append(str(link.parent))
    except OSError:
        pass
    args[2] = cmd + " sh"
    return args

# config.py: what /voice asks about when config.yaml has no voice_asks: "money" = only a press that pays, "all" = also
# sending, deleting for good and acting as root when the sentence didn't ask for it
VOICE_ASKS = "all"
