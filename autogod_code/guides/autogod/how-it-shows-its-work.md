# How AUTOGOD shows its work

There is no step limit. A turn runs until the work is done or you press esc. These are the pieces you see while it runs.

## Update lines
While working, AUTOGOD writes short plain lines like `● checking the dump size` so you know what it is doing. Every tool call carries a short reason ("why"). If a stretch goes quiet, the first silent step's reason is shown as an update, and after 3 minutes without one the next call's reason becomes a fresh update. The why also shows on approval boxes and on background job notes (`job 3 · waiting for the dump download · done in 4 s`). The final answer is not an update; it keeps its bubble.

## The fold line
All the tool calls and thinking between two things AUTOGOD says become one dim line. The cards are still there, hidden under it. Click it or press enter to open them. A fold right under an update is that update's details. Example:

`ran 3 commands, read app.py, widgets.py, edited app.py +14 -4 · thought 12s · 5 steps   1 failed: checking the dump size (exit 1)`

- ran N commands, read N files, ran N code searches, read N web pages: counts of what it did. One or two files read are named; more become a count.
- edited app.py +14 -4: lines added and removed, added up per file. A new file shows as `wrote new.py +3` (its line count).
- 1 failed: at the end, in its own block, names which call failed and why (the call's reason and the exit code or error). Failures are always spelled out in words.
- N steps: how many times the model went round in that stretch (shown from 3 up).
- thought 12s: time spent thinking. A fold with only thinking in it is hidden until a tool call shows it.
- An outside tool reads like `ran 3 chrome actions`.

While it is still running the line spins and keeps counting.

## ctrl+o and ctrl+f
ctrl+o opens every fold at once (the thinking-only ones too); press it again to fold them all. ctrl+f jumps to the newest failure: its fold and the failed card open and the chat scrolls there.

While a command is running and its card is open, its newest output lines stream into the card (marked `(still running)`); the full output replaces them when it ends.

## The live line
The line at the bottom of the chat while it works, bare facts only: `⣀⣤⣶⣿⣶⣤ thinking  1m 5s  2.1k tokens  2nd in queue`.
- A moving brain wave, then what it is doing right now in plain words: `thinking`, `writing`, the running call's own reason (`running the tests`), `editing app.py`, `reading app.py`, `searching the web for ...`, `compacting`, `waiting for you`. Then the time so far.
- `2.1k tokens`: tokens written this turn (thinking + answer), from the first token on.
- `2nd in queue` (or `next in queue`, `loading your session from the SSD`): only while the request waits for a brain another session is using; gone once it answers. While the card reads a long prompt it shows `reading 42% · 8,400 of 20,000 tokens` instead.
- When the turn is not moving, the last word says why: `paused for your game` (a full-screen game is up and this brain uses this PC's GPU; it resumes when the game closes), `brain busy` (another client is using it).
- After 4 seconds a second row hangs under it: `└ Tip: ...`, one short way to drive the app, a different one each turn.
Nothing else shows there: no machine name, no round or context numbers.

## The Done line
A turn longer than 10 seconds ends with the wave gone flat and a line like `⣀⣀⣀⣀⣀⣀ Done 2m 5s · 14 steps · 38k tokens`: time, steps (from 2 up) and tokens used, plus the cost on a cloud model. Stopped (esc) and Failed lines always show. A stopped turn, or one that failed for any reason but a down brain, gets a CONTINUE line under it: a click on it sends "continue". A message you sent mid-turn shows `<YOUR NAME> · seen` when the model has picked it up (your bubbles carry config.yaml's `name`, YOU when none is set).
