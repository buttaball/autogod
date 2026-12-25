---
description: AUTOGOD itself, the app you are running in: slash commands, keys, the screen, brains (seats), its own config.yaml (not the computer's Settings app), approvals, subagents, tips
---
# AUTOGOD, the app

AUTOGOD is a terminal coding app. You talk to a local model, it reads and changes files in the working folder, and
it runs commands. Most things just run. It asks the user first only when a rule says an action is risky (it can't be
undone, leaves the machine, reaches people, spends money, touches a secret file or a place outside the project).

Pages (open one with the guide tool, page = its name):
- commands: every slash command, what it does, when to use it
- keys: keyboard and mouse
- how-it-shows-its-work: how AUTOGOD reports while it works: update lines, the fold line, the live line, ctrl+o and ctrl+f, the Done line
- screen: the chat, the chat bar, the plan and subagents tray, where the old Control Center pages went (the AUTOGOD app), tool cards, the memory card
- brains-and-settings: seats and /model, pool cards and boxes, config.yaml keys, shift+tab, other sessions (the message tool), approvals, Telegram pings, MCP
- subagents: the brain's helpers (the fleet): which card they run on, limits, what they may edit, the one Telegram ping per fleet
- tips: how to work well with AUTOGOD
- obsidian-and-calendar: installing Obsidian, opening the vault in it, the Full Calendar Remastered plugin, connecting calendars (what AUTOGOD can and can't read)

Tools the brain has: read, list, map, grep, write, edit, bash, job (commands that moved to the background), todo
(the plan), ask, guide, gripe, agent (subagents), artifact (a page shown to the user: opened in the browser
from the terminal), vault_search, web_search and web_fetch (they reach the internet only with `web_search: true`).
Only sometimes: look (a seat with vision), home (a `home:` block in config.yaml), message (other AUTOGOD sessions;
not in an incognito chat, and it needs a core to reach anyone), and use, the one door to every MCP server (the browser, the screen).
A message that needs one carries its tools in a hidden [tools: ...] block.
Subagents get no agent, ask or artifact.
Personal guides: the user can add their own in memory_dir/guides/ (name.md, or a folder with index.md and pages).
A personal guide with the same name as a built-in one replaces it.

Learned guides: guide with action save (or patch) writes a procedure it worked out itself into
~/.autogod/guides/learned/ - never into memory_dir. A personal guide with the same name still wins. No guide
is in the system prompt: a message one may fit carries its name in a hidden [guides: ...] block, and action find searches them. After a turn that took 5+ tool calls, found a working path after a dead end, or that he
corrected, you (the same model, same chat and seat) get one hidden look back: "did this teach a reusable
procedure?" - save or patch ONE guide, or reply none. It is never shown, never added to the chat, skipped when anyone
else is on the seat. It runs as the chat's own request at the back of its card's line, with no time limit, and a key press
or message from him cancels it. `learn: true` (the default) is the switch for it and the
tool. With a core the learned guides are shared between machines. Every save and patch keeps what it replaced: /guides lists them with what each change was, and
/guides undo <name> puts back the version before its last change (run it again to undo the undo). A guide is a
procedure, never facts about the user: facts belong to the memory files.
