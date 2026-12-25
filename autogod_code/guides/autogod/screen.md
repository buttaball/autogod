# The screen

The window is one column: the chat, the chat bar, and under the bar a tray that shows only while there is a plan or a subagent. Where things are:
- Earlier conversations: /resume (add a word or two to search). Settings: ~/.autogod/config.yaml (see below). Memory files: /memory.
- Files the last turn changed: /diff (a folded card). /undo puts them back.
- The plan and the subagents: the tray under the chat bar (see below). /undo clears the plan when it reverts files.
- Seat, what it is doing right now: the chat bar's top line and the live line.
- Context: the meter on the chat bar's bottom line (when the tray hangs under the bar, it sits between the tray's two joints). A `~` before the number means a guess until the first reply counts it.
- Speed and token totals: not shown.

## The tray
- One U that hangs from the chat bar's bottom line. It shows only while there is a plan or a subagent, and only when the window is wide enough.
- Folded it is one row: `▸ plan 2/5 · [>] the current step │ agents · 2 running`. The plan part shows steps done out of all, and the step in progress. The agent part counts the agents by state.
- Click it to drop it down (`▾`): the plan as checkboxes (`[x]` done, `[>]` in progress, `[ ]` to do; a long plan shows a window of it and `+N more`), then one line per agent (see the subagents page). Click an agent's line to open its chat. Click the top row again to fold it.

## The AUTOGOD app
The terminal has no Control Center, and this release has no separate app. This terminal's own settings are in ~/.autogod/config.yaml.

## Chat
- Tool cards: one per tool call (what, status, a short result). Between two things AUTOGOD says, they are hidden behind one dim fold line; click it or press enter to open them. Unfolded, the `for:` line says why the tool ran. How the update lines, fold line and live line read: see the how-it-shows-its-work page.
- Updates: short plain lines (`● ...`) AUTOGOD writes while working so you know what it is doing. The final answer keeps its bubble.
- The thinking strip: unfolds to the model's reasoning.
- The chat bar: top line shows the brain's name (its seat label, like MAIN), the conversation's name in a cutout, `⚙ 2 running` while background jobs run, and `○ DOWN` at the right when the seat is not up. Shift+tab changes the brain. Bottom line has the context meter. Under the bar, when the working folder is a git repo, a line shows `git: <branch> · N changed` (refreshed every 30 seconds and after each turn). Outside a repo it shows nothing.
- Messages: a message you send while AUTOGOD is working shows `<YOUR NAME> · seen` (config.yaml's `name`, YOU when none is set) once the model has picked it up between steps. A turn over 10 seconds ends with a Done line (see how-it-shows-its-work); shorter turns leave none.
- The grey text in an empty chat bar is a guess at your next message (tab, or the right arrow at the end of the box, takes it). It comes from `predict: true` (the default). There is no tl;dr line under replies any more.
- The memory card ("remember?"): after a few turns of real work AUTOGOD may offer up to 3 short lines for MEMORY.md, each with yes / no. Nothing is saved without a yes. Turn it off with `memory_suggest: false`.
- The recap: after `recap_after` seconds idle (default 300) a short "where you left off" box (titled RECAP) is added at the end of the chat like any other message. It stays in the chat. When you reopen an old chat, the saved recap shows only if nothing was said after it.
- The guess, memory card, recap, chat title and the new-chat LOOSE ENDS list are extras. They only start when the brain is free: never while another chat or terminal is using it, and the guess, memory card and recap only while this chat is the one the brain has loaded. Otherwise they are simply skipped. The guess, memory card and recap (and the learning review) are sent as this chat's own request at the back of its card's line, with no time limit; your next key or message cancels them, so they never hold you up. The LOOSE ENDS list is shared by every terminal on the machine and kept for an hour per folder.
