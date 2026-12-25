"""The live 'still going' line at the bottom of the chat during a turn, bare facts only: the brain wave, what they are
doing right now (thinking, writing, running the tests, editing app.py), the time so far, the tokens written this turn,
and the place in line while it waits at the gate. When the turn ends the wave goes flat: 'Done 1m 5s' (or Stopped /
Failed).

A turn still going after TIP_AFTER seconds grows a second row under it, `└ Tip: ...`, one way to drive the harness
The facts line itself stays bare: the tip is its own row and never joins it."""
from __future__ import annotations

import random
import time

from rich.text import Text
from textual.widgets import Static

from .motion import wave
from .widgets import ACCENT, DIM, INK, MUTED

FLAT = "⣀⣀⣀⣀⣀⣀"          # the wave at rest, once the turn ends

# One line under the working line while they wait, teaching the harness itself (pointing at the
# same thing in Claude Code). Every line is cut from the guides AUTOGOD already ships: guides/autogod/tips.md,
# keys.md and commands.md are the long form, these are the one-row version. Nothing here that is not in them.
TIPS = (
    "Type while it works. What you send is read between steps.",
    "esc stops the turn. Nothing you typed is lost.",
    "shift+tab switches to the next brain in your config.",
    "/diff shows what the last turn changed, /undo puts it back.",
    "ctrl+o opens every folded line at once, or folds them all back.",
    "ctrl+f jumps to the newest failure and opens its card.",
    "@path in a message attaches that file. Or just name the file.",
    "tab takes the grey guess in an empty chat bar.",
    "/compact squashes the old turns when the context meter runs high.",
    "/resume and a word or two finds an old chat.",
    "Drag files from Explorer into the window to attach them.",
    "/memory holds what it always knows and how it builds.",
    "/agents lists the subagents, /agent 2 opens one to watch it.",
    "Hold space in the chat bar to talk instead of type.",
    "No step limit: walk away and a long job runs to the end.",
)
TIP_AFTER = 4.0      # seconds into a turn before the tip shows: a quick reply stays bare
_next_tip = random.randrange(len(TIPS))     # the rotation starts somewhere different each launch


def _take_tip() -> str:
    """The next tip, in order from wherever this launch started (no repeat until the list is through)."""
    global _next_tip
    _next_tip += 1
    return TIPS[(_next_tip - 1) % len(TIPS)]
STUCK = (("paused: a game is running", "paused for your game"), ("is busy with another request", "brain busy"))   # app.set_phase text -> the word the bare line shows while the turn waits
DOING = {"READ": "reading", "EDIT": "editing", "WRITE": "writing", "LIST": "looking in", "GREP": "searching for",
         "WEB": "searching the web for", "FETCH": "reading", "VAULT": "searching the vault for"}   # card verb -> line verb


def tokens_text(n: int) -> str:
    """850 tokens, 2.1k tokens, 12k tokens (the Done line's rule); nothing before the first token."""
    if n <= 0:
        return ""
    return f"{n} tokens" if n < 1000 else f"{n / 1000:.1f}k tokens" if n < 10_000 else f"{n // 1000}k tokens"


def took(secs: float) -> str:
    """12s, 1m 5s, 1h 2m."""
    s = int(secs)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60}s"
    return f"{s // 3600}h {s % 3600 // 60}m"


class Working(Static):
    DEFAULT_CSS = """
    Working { height: auto; width: auto; max-width: 100%; padding: 0 1 0 0; margin: 1 0 0 0; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self):
        super().__init__("")
        self.t0 = time.perf_counter()
        self.live = True
        self.frame = 0
        self.tip = _take_tip()      # this turn's tip, shown under the line once the turn is TIP_AFTER seconds old
        self.spare = False          # the tip's row is held (blank) before and after it shows: the chat above never moves
        self.redraw()

    def tick(self, frame: int) -> bool:
        self.frame = frame
        if frame % 2 == 0:
            self.redraw()
        return self.live

    def finish(self, how: str = "Done", extra: str = "") -> None:
        """Freeze as 'Done 1m 5s · 14 steps · 38k tokens'. how = Done / Stopped / Failed; extra = the counts."""
        if not self.live:
            return
        self.live = False
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(FLAT + " ", style=DIM)
        t.append(f"{how} ", style=f"bold {MUTED}" if how == "Done" else f"bold {ACCENT}")
        t.append(took(time.perf_counter() - self.t0), style=MUTED)
        if extra:
            t.append(f" · {extra}", style=DIM)
        if self.spare:
            t.append("\n ")                 # the tip's row stays, empty: the lines above do not drop a row when the turn ends
        self.update(t)

    def redraw(self) -> None:
        if not self.live:
            return
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(wave(self.frame) + " ", style=f"bold {ACCENT}")
        app = self.app if self.is_attached else None
        t.append(doing(app), style=f"bold {INK}")       # bare facts only: no machine, no small print
        t.append(f"  {took(time.perf_counter() - self.t0)}", style=MUTED)
        count = tokens_text(getattr(getattr(app, "agent", None), "live_tokens", 0))
        if count:
            t.append(f"  {count}", style=MUTED)
        phase = str(getattr(app, "phase", "") or "")
        if "in queue" in phase or "from the SSD" in phase:   # the gate's place in line (agent.queue_text), no ETA
            t.append(f"  {phase.split(' · ')[0]}", style=MUTED)
        elif phase.startswith("reading prompt"):             # app.reading: "reading prompt · 42% · 8,400 of 20,000 tokens"
            t.append(f"  reading {phase.split(' · ', 1)[1]}", style=f"bold {INK}")
        else:     # a turn that is not moving says why; nothing else ever shows (approvals and questions have their card)
            stuck = next((w for k, w in STUCK if phase.startswith(k) or k in phase), "")
            if stuck:
                t.append(f"  {stuck}", style=f"bold {INK}")
        if self.tip and not getattr(app, "shot", False):
            self.spare = True
            if time.perf_counter() - self.t0 >= TIP_AFTER:
                t.append("\n└ ", style=DIM)          # its own row, like the facts line's small print never is
                t.append(f"Tip: {self.tip}", style=MUTED)   # MUTED, not DIM: DIM vanishes into the smoke
            else:
                t.append("\n ")                   # the row is held from the first frame, so the tip never shoves the chat up
        self.update(t)


def doing(app) -> str:
    """What they are doing right now, in plain words: the running card's own title (`running the chat bar tests`,
    `editing app.py`), else the phase (`writing`, `waiting for you`), else `thinking`."""
    phase = str(getattr(app, "phase", "") or "")
    if phase.startswith("running "):
        fold = getattr(app, "cur_fold", None)
        card = next((w for w in reversed(getattr(fold, "items", []))
                     if getattr(w, "status", "") == "running" and hasattr(w, "title")), None)
        if card is not None:
            verb, _, rest = card.title.partition(" ")
            if verb == "RUN":                          # its why reads as a sentence already: `running the tests`
                return rest if rest.split(" ", 1)[0].endswith("ing") else f"running {rest}"
            if verb in ("READ", "EDIT", "WRITE"):        # the file's own name, not its whole path
                rest = rest.replace("\\", "/").rsplit("/", 1)[-1]
            if verb in DOING:
                return f"{DOING[verb]} {rest}".strip()
            return f"using {verb.lower()} {rest}".strip()
        return phase
    if phase in ("writing", "compacting"):
        return phase
    if phase.startswith("waiting for your"):
        return "waiting for you"
    if phase in ("self-review", "planning", "acting on the review"):
        return {"self-review": "reviewing"}.get(phase, phase)
    return "thinking"
