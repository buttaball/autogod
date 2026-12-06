# Slash commands

Type / in the chat bar to see the list (up/down, enter runs, tab completes, esc closes). /help prints it in the chat.

- /help: the commands and keys. `/help <topic>` opens that page of this manual in the chat, the same text the brain reads: `/help subagents`, `/help keys`, `/help sub` (a start is enough). With no match it lists the topics.
- /status: this AUTOGOD at a glance: the working folder, version, brain and model, context room, memory folder; where the time went (the last launch and the last answer's first word, step by step); and, when `cluster_hosts` is set in config.yaml, GPU load, memory, temperature and power on every machine.
- /model: pick the brain: a local card, or a cloud model (Claude, GPT through Codex) when its CLI is installed and logged in. f marks favourites, the ones shift+tab cycles. The conversation comes along; a switch to a cloud model asks first, and an incognito chat never goes to one.
- /effort: how hard a cloud model thinks (low to max, ultra on some GPT models). Default high. Local models have no effort setting. /effort shows the choices, /effort max sets one.
- Settings: the terminal has no /settings. This copy's settings are in ~/.autogod/config.yaml; SETTINGS in the AUTOGOD app (autogod.org, or the AUTOGOD App on this PC) covers the core server's, when you run one.
- /update: update this copy. Needs update_command in config.yaml.
- Scheduled jobs (automations) are on the AUTOMATIONS and CALENDAR pages of the AUTOGOD app (autogod.org, or the AUTOGOD App on this PC).
- /new: start a fresh conversation (not while a turn is running; esc first). A clean chat is faster.
- /incognito: a fresh conversation that is never saved and never offered for memory. It is gone when you close it (not while a turn is running).
- /resume: open an earlier conversation from a list.
- /resume [words]: your conversations; pick one to open it. With words, only the ones that mention all of them.
- /rename title: rename this conversation.
- /export: save this conversation as a markdown file in ~/.autogod/exports (a chip opens it).
- /compact: squash older turns into a summary when the context meter is high. Not while a turn is running.
- /mcp: shows which outside tool servers (like Chrome) are connected and what tools they gave.
- /jobs: lists this chat's background jobs (commands that moved to the background), running ones first. `/jobs stop 3` stops job 3. They all stop when you quit or start a new chat; the chat bar shows `⚙ 2 running` while any run.
- /agents: lists the subagents (helpers the brain started with its agent tool), one line each with what it is doing. `/agents clean` removes the worktrees of the finished ones (a merged branch goes too; an unmerged one is kept). The same lines show in the tray under the chat bar while any exist (see the screen page).
- /agent name | task: starts a named subagent in the working folder (`/agent --copy name | task` gives it a git copy). `/agent N` opens agent N's chat to watch it or type to it, esc goes back; `/agent` alone lists them.
- /memory: pick SOUL, MEMORY or CODING to view or edit. A save applies on the next message.
- /guides: every guide the brain can open: the built-in ones, yours (~/brain/guides, they win over the others), then the ones it wrote itself, newest change first, with what each change was (the BRAIN tab shows those with open and undo buttons). `/help <name>` opens any of them. `/guides undo <name>` puts
  back the version before that learned guide's last change; run it again to undo the undo.
- /gripes: what the harness got in its way this session, newest first, with the tool call each one is about.
- /dreams: last night's dream: what the nightly pass merged, dropped or fixed in the learned guides, and the day's ranked gripes.
- /guide: opens the welcome page for family copies. On any other copy it says it is for family copies.
- /undo: put back the files the last turn changed. Files a command changed come back too (in a git repo); files a command made are listed, not deleted; anything you changed since is skipped.
- /rewind: pick one of your earlier messages from a list (up/down, enter) and cut the chat back to before it, with that message back in the chat bar to edit. esc esc in an empty chat bar does the same. Files are not changed (use /undo for that). Not while a turn is running.
- /diff: show what the last turn changed.
- /theme: change the colours (ice, ember, red, pink). `/theme ember` sets it; with no word it opens a picker. The app reopens into the same conversation.
- /quit: leave (also /exit).

A command that is not on the list answers "No command /x. /help lists them."
