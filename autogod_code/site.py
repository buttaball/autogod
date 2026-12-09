"""Names and rules for one particular setup (machines, GPU cards, a shared core). Generic values here.

Fork-friendly: if you run AUTOGOD across several machines of your own, this is the one file to fill in.
"""
from __future__ import annotations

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

# search.py: vault folders the note search never opens (private notes that must not reach a model), by folder name
VAULT_PRIVATE_DIRS: frozenset[str] = frozenset()

# -- ui (themes, screens, welcome) --
# ui/widgets.py: one colour per brain for the chat bar's word, keyed by seat id, as "#rrggbb" written in the ice look
# (the theme moves it), e.g. {"main": "#cf8a52", "fast": "#eaf4ff"}. A seat not listed keeps the text colour.
SEAT_INK: dict[str, str] = {}

# -- family pool --
# family.py: who runs the pool and approves new computers, in the messages a family copy shows
POOL_OWNER = "the pool owner"
