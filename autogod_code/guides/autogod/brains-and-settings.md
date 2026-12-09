# Brains, settings, approvals

## Seats (brains)
A seat is a model server: a label, a url and a few flags. /model picks one and keeps the conversation. Seats are added and edited in ~/.autogod/config.yaml (the `seats:` block). A server that is asleep is shown as DOWN or ASLEEP and is only woken if its seat says `may_wake: true`. The only network traffic is the seat addresses: they must be localhost, a Tailscale address or a tailnet name unless the seat says `allow_remote: true`. A seat can set `vision: true` (it accepts images), `model:` (which model to ask for when the server holds several, as Ollama and LM Studio do) and `context:` (the context window in tokens, for servers that do not report it, like Ollama). Servers that are not llama.cpp (Ollama, vLLM, LM Studio) cannot say whether they are asleep, so they show UP and load on demand.

The seat id `pool` is special: it is not a chat seat. It is the "any free card" route (config.FREE) to a pool server (one queue in front of several GPU cards), used by subagents. It only exists if the config has a `pool` seat, which it does not by default. It is hidden from /model, shift+tab and the down-brain offer. Every other seat is a chat seat and is pinned: a chat waits in its own card's line and never moves to another card.

Seat behaviour:
- Busy: before each request AUTOGOD asks the seat if another client is using it. If so the live line says `MAIN is busy with another request · yours waits its turn`. Your request is still sent and waits in line on that card.
- Down: if the brain is down when you send, AUTOGOD checks the others and offers the first one that is up ("MAIN is down. Switch to FAST?", with your own seat names). Yes switches and sends your message again (or tells the new brain to carry on if it died mid-job). If nothing else is up it names them.
- Every brain is re-checked every 30 seconds, so one that comes back shows as up again.
- Gaming first: when a full-screen game is running (checked every 3 seconds), all screen effects turn off, and a request to a seat served from this PC's own GPU waits until the game closes. The live line says `paused: a game is running`. Seats on other machines carry on. The model stays loaded; only sending work stops.

## config.yaml
File: ~/.autogod/config.yaml. Keys that matter:
- seats, default_seat: the brains and which starts.
- memory_dir: folder with SOUL.md, MEMORY.md, CODING.md (read fresh every turn). Personal guides go in its guides/ folder.
- learn (default true): it may write its own guides after a hard turn, in ~/.autogod/guides/learned/ (never in
  memory_dir), and guide save/patch is open. Off: it writes none and the one look back after a hard or corrected turn never runs (switch: BRAIN tab).
- blocked_paths: folders no tool may ever touch. secret_patterns: more secret file names (reading one always asks).
- max_tokens, bash_timeout (seconds a waited command may run in total before it is killed, default 1800), compact_keep_turns, context_warn (the meter warns at this fraction).
- effects: full, lite or off (screen motion).
- predict, memory_suggest, recap_after: see screen.
- bypass_permissions (default false; also SETTINGS > "Skip approvals"): nothing asks for approval, deletes, force pushes, sends and buys included. Blocked folders (blocked_paths) stay blocked.
- web_search: true lets the web_search and web_fetch tools use the internet (off by default). searxng_url: use your own SearXNG. vault_dir: the notes folder vault_search reads. brain_search_url: an optional search server for the notes (empty by default); when set, vault_search searches the notes by meaning and keywords there first, and still scans the vault.
- home: the smart-home tool (lights, plugs, TVs, scenes on an Alexa account, no Echo needed). `token_file` = an Alexa refresh token from an alexa-cookie2 proxy login; `room` = the room or rooms (comma list) that "the lights" means. Without a home block the tool is not sent at all. Alarms, cameras and Echos are never touched; a name shared by several devices ("TV") is never guessed. Cookies are kept in ~/.autogod/home-cookies.json.
- update_command, update_check_command: for /update.
- auto_compact: share of the context (default 0.8 = 80%) where older turns are squashed by themselves, checked before every request, even in the middle of a long job. A chat note says when it happened. 0 turns it off. /compact still works.
- telegram (default on), core.url and core.token_file (default ~/.config/autogod/core.token), telegram_after_s (default 120): phone pings, sent through the AUTOGOD core (a separate server you run; none by default). No core or no token file means no pings. See the Telegram section below.
- mcp_servers: outside tool servers (like Chrome). See the MCP section below.
- subagents: where the brain's helpers run. seat (default empty: any free card through the `pool` route if the config has that seat, else the chat's own seat; a seat id pins every helper there), max (default 8, running or waiting at once; a 9th is refused), max_working_minutes (default 0 = no time limit; old name max_minutes still read; if set, time parked in line does not count), max_rounds (default 0 = no limit). See the `subagents` page.
- Automations (the scheduled jobs on the calendar) have no time limit: a run goes until it is done.

## Switching brains
shift+tab cycles the favourite brains (f in /model marks them; until you mark any, every local seat plus the default cloud model), in the order of your config's seats, then the first again. A brain that is down is skipped, and the `pool` (any free card) route is never in the cycle. /model opens the picker instead. There is no effort setting: every turn just works until the job is done or you press esc, and no turn has a tool round limit.

## Approvals
There are no modes and no /permission command. Reading, listing, searching, writing, editing and running commands just run. An approval box only appears when a rule gives a reason, shown on the box: the action can't be undone (deleting, force pushes, throwing away changes, dropping a database, uninstalling), leaves the machine or reaches people (posting, publishing, sending mail or data), spends money, changes system settings or low-level hardware, writes outside the project, or touches a secret file. On the box: y approve; n deny, then type why (enter sends it, the brain gets your words with the no; empty is a plain no); a allow that same reason for the rest of the session. Edit boxes show a real diff: only the changed lines, numbered, - removed and + added. Blocked folders and image or video files are never open to tools. The "Skip approvals" setting (bypass_permissions) turns the asking off.

## Telegram pings
AUTOGOD messages your phone from its own Telegram bot, never the Claude Code one: it posts the text to the core server (POST /text), which sends it to your chat. This needs a core: without core.url and its token there are no pings and no phone approvals. It reads the core token when it sends and never shows or logs it. No token file: no pings.
- Buzzes (you hear it): a turn that finished after telegram_after_s seconds (or had a plan), any failure, and an approval or question waiting on you while the AUTOGOD window is not in front.
- Silent (shows up, no sound): a plan starting, and an alert when the same call repeats 3 times in a row (one per turn, it never stops anything).
- Never pings when you press esc.
- Approve from your phone (telegram_approvals, default on): every approval card also goes to your phone as its own buzzing message with the exact command, why it wants it, and 👍 / 👎 buttons. The first answer wins, phone or keyboard, and the other side updates ("Approved on phone" / "Approved at keyboard"). Only your own Telegram account can answer, each button works once, and an old one can't approve a new command. When it reached your phone the wait is 10 minutes instead of 60 s, then it says no and the model works around it. "Allow for this session" stays on the keyboard. If the core can't be reached, it is the old card with the 60 s wait.

## MCP (outside tool servers)
mcp_servers in config.yaml lists tool servers AUTOGOD starts in the background (a slow one never holds up the chat). Each has a command, a `tools` list (only these reach the model) and a `trust` list. Their tools show up as mcp__<server>__<tool>.
- Read-only tools (the server marks them) and trusted tools just run. Anything else asks first because it acts in your browser or mail.
- A dead server or a turned-off tool fails at once.
- Chrome is set up. It needs the agent Chrome running; if not, the call says Chrome isn't running. Gmail is not set up yet (it needs its own Google sign-in).
- Pictures (like take_screenshot) are kept in memory only, never saved as a file, and only sent to a seat that can see images. A seat without vision is told to use a text tool such as take_snapshot. Only the newest picture a tool returned is sent; an older one turns into a one-line note once a newer one arrives (take it again to see it again). Pictures the user attached are always sent.
- /mcp shows what is connected.

## Subagents

The brain's helpers (agent tool, up to 8 at once, on any free card by default): open this guide's page `subagents` for how they work, their limits, what they may edit, and the one Telegram ping per fleet.
