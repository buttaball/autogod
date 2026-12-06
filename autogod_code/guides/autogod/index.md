---
description: AUTOGOD itself, the app you are running in: slash commands, keys, the screen, brains (seats), config.yaml settings, approvals, subagents, tips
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
- brains-and-settings: seats and /model, config.yaml keys, shift+tab, approvals, Telegram pings, MCP
- subagents: the brain's helpers (the fleet): which card they run on, limits, what they may edit, the one Telegram ping per fleet
- tips: how to work well with AUTOGOD
- obsidian-and-calendar: installing Obsidian, opening the vault in it, the Full Calendar Remastered plugin, connecting calendars (what AUTOGOD can and can't read)

Recipes: some guides are marked as recipes (the guide list says so). A recipe installs a feature. When the user
wants one: open it with the guide tool (its steps go on the scoreboard, locked), say what it adds and needs, and
on a yes drive it with the recipe tool: start (the user approves the whole list once), then next until done.
A step only ticks when its check passes. If one fails, fix the cause, then recipe check; or recipe stop, which
lists what ran so recipe undo can put it back. Users can write their own as name.md with `kind: recipe` and
numbered steps, each with `do:`, `check:` and `undo:` lines.

Personal guides: the user can add their own in memory_dir/guides/ (name.md, or a folder with index.md and pages).
A personal guide with the same name as a built-in one replaces it.

Learned guides: guide with action save (or patch) writes a procedure it worked out itself into
~/.autogod/guides/learned/ - never into memory_dir. They are listed with the others, and a personal guide with the
same name still wins. After a turn that took 5+ tool calls, found a working path after a dead end, or that he
corrected, you (the same model, same chat and seat) get one hidden look back: "did this teach a reusable
procedure?" - save or patch ONE guide, or reply none. It is never shown, never added to the chat, skipped when anyone
else is on the seat. It runs as the chat's own request at the back of its card's line, with no time limit, and a key press
or message from him cancels it. `learn: true` (the default) is the switch for it and the
tool; the BRAIN tab lists what was learned, with open and undo. Every save and patch keeps what it replaced: /guides lists them with what each change was, and
/guides undo <name> puts back the version before its last change (run it again to undo the undo). A guide is a
procedure, never facts about the user: facts belong to the memory files.
