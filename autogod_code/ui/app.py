"""The screen: one column, the chat over the chat bar."""
from __future__ import annotations

import asyncio
import httpx
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast

from rich.text import Text
from textual import events
from textual.app import App
from textual.filter import ANSIToTruecolor
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, Static, TextArea

from .. import __version__, config, family, mcp_link, ping, problems, telegram, timeline
from ..agent import Agent
from ..banner import Banner
from .. import smoke
from ..wallpaper import SmokedStatic, SmokeScroll, SmokeVertical, fade_in
from ..llm import Client
from ..prompt import cut_files

from .motion import Motion
from .clone import CloneButton
from .welcome import Welcome
from .welcome_family import FamilyWelcome
from . import okay
from .askcard import AskCard
from .recap import RecapCtl
from .tabtitle import TabTitle
from ..theme import recolour as T
from .chatbar import BarFx, BarLine
from .orb import VoiceOrb
from .widgets import ACCENT, BG, CARD, DIM, INK, MUTED, PANEL, WHITE, Answer, StageCard, Thinking, Fold, JumpHint, copy_text
from .working import Working
from .eyewatch import EyeWatch
from .voicectl import VoiceCtl
from .updatectl import UpdateCtl
from .seats import SeatMixin
from .firstmodel import FirstModelMixin
from .turn import TurnMixin
from .bar import BarMixin
from .transcript import TranscriptMixin
from .commands_mixin import CommandsMixin
from . import gcpace, wire
from .overlays import OverlayMixin
from .predict import PredictMixin
from .asks import AskMixin
from .prompt import PromptInput

wire.install()   # same screen, only the cells that changed go to the terminal (ui/wire.py)

if TYPE_CHECKING:
    from textual.binding import BindingType
    from textual.worker import Worker

PROMPT_ROWS = 8      # the prompt box grows to this many rows, then scrolls inside


class MiddleColumn(SmokeVertical):
    """The one column. The smoke fills its edges; the input bar, its menu and the strip above it are inset by half the
    side band (resized with the column), the chat only by a quarter: wider than the bar, a little over the smoke."""

    band = -1
    chat_w = -1

    def on_resize(self) -> None:
        b = smoke.band_cols(self.size.width)
        w = max(1, self.size.width - 2 * (b // 4))
        if w != self.chat_w:                 # in cells: a 1fr width would take off the bar's wider margin too
            self.chat_w = w
            self.query_one("#chat").styles.width = w
        if b == self.band:                   # only when the band changes: a style change costs a layout pass
            return
        self.band = b
        for c in self.children:
            if c.id == "chat":
                c.styles.margin = (0, b // 4, 1, b // 4)   # one clear row between the last chat line and the chat bar: a margin,
                                                           # which the column paints with smoke (padding showed as a black band)
            elif c.id == "inrow":
                c.styles.margin = (0, b // 2, 0, b // 2)   # flush to the bottom of the window
            elif c.id == "menu":
                c.styles.margin = (0, b // 2)


class CodeApp(TurnMixin, BarMixin, TranscriptMixin, CommandsMixin, OverlayMixin, PredictMixin, AskMixin, SeatMixin, FirstModelMixin, App):
    TITLE = "AUTOGOD"
    CSS = f"""
    Screen {{ background: {BG}; color: {INK}; layers: base top; }}
    ModalScreen {{ background: transparent; }}   /* the chat stays as it is behind a list (the rule above beat theirs) */
    Screen > .screen--selection {{ background: {WHITE}; color: {BG}; }}   /* the default was navy on navy: invisible */
    #left {{ layers: base top; }}   /* the new-chat welcome floats over the chat */
    #ver {{ layer: top; position: absolute; width: auto; height: 1; background: transparent; color: {T('#2c343c')}; }}   /* under the D of the logo, quiet but readable */
    #main {{ height: 1fr; }}
    #orb {{ display: none; height: 1fr; min-height: 7; }}
    #left.voicing {{ align-horizontal: center; }}   /* /voice: banner, orb, a few lines of chat (eyewatch._screen) */
    #left.voicing #orb {{ display: block; }}
    #left.voicing #chat, #left.voicing #caption {{ display: none; }}   /* the stage (orb.py) draws the captions itself */
    #left.voicing #tray, #left.voicing #perm, #left.voicing #jump, #left.voicing #menu {{ display: none; }}
    #left {{ width: 1fr; }}
    #chat {{ height: 1fr; padding: 0 1; align-vertical: bottom; scrollbar-size-vertical: 0; scrollbar-color: {DIM}; scrollbar-background: {BG}; }}   /* runs down to the chat bar: a spacer there showed as a black band */
    #menu {{ display: none; height: auto; max-height: 16; background: {PANEL}; margin: 0 1; border: heavy {ACCENT};
             border-title-color: {ACCENT}; border-title-style: bold; }}
    #inrow {{ height: 3; margin: 0 1; }}
    #inbox {{ width: 1fr; height: auto; }}
    #row1 {{ width: 1fr; height: auto; }}
    #inline {{ width: 1fr; height: auto; background: {CARD}; }}
    #bar-l, #bar-r {{ width: 1; }}
    #pmark {{ width: 3; color: {DIM}; text-style: bold; background: {CARD}; }}
    #inbox:focus-within #pmark {{ color: {ACCENT}; }}
    #pmark.-shell, #inbox:focus-within #pmark.-shell {{ color: {WHITE}; text-style: bold reverse; }}   /* "!" = shell mode: shape and brightness, not hue */
    #prompt, #prompt:focus {{ width: 1fr; height: auto; max-height: {PROMPT_ROWS}; border: none; padding: 0 1 0 0;
        background: {CARD}; color: {WHITE}; text-style: bold; scrollbar-size-vertical: 0; }}
    #prompt > .text-area--placeholder {{ color: {T('#4f5960')}; text-style: not bold; }}
    #prompt.-ghost > .text-area--placeholder, #prompt > .text-area--suggestion {{ color: {T('#747d84')}; text-style: not bold; }}
    #prompt.-ghost.-fade > .text-area--placeholder {{ color: {T('#5b646b')}; }}
    #inrow {{ height: auto; align: left bottom; margin-top: 2; margin-bottom: 0; }}   /* flush to the bottom; two blank rows above the bar: the working line stays clear */
    #perm {{ height: 1; padding: 0 2; background: transparent; }}
    #tray {{ display: none; height: auto; background: transparent; }}   /* the plan and the subagents, hanging from the bar */
    #caption {{ display: none; height: auto; width: 100%; padding: 0 4; margin: 0 0 1 0; content-align: center middle;
                text-align: center; }}
    #jump {{ display: none; height: 1; width: 100%; padding: 0 2; content-align: right middle; color: {MUTED}; }}
    #jump:hover {{ color: {INK}; text-style: bold; }}
    Toast {{ background: {CARD}; color: {INK}; }}
    ToastRack {{ dock: top; align: right top; margin-bottom: 0; margin-top: 1; }}   /* pop-ups top right: at the bottom they covered the chat bar in a small window */
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+c", "interrupt", show=False),
        Binding("escape", "interrupt", show=False),
        Binding("ctrl+q", "quit", "quit", priority=True),
        Binding("shift+tab", "cycle_seat", show=False, priority=True),
        Binding("ctrl+o", "toggle_folds", show=False, priority=True),
        Binding("ctrl+f", "jump_failure", show=False, priority=True),
    ]

    def __init__(self, bench: float | None = None, shot: bool = False, incognito: bool = False):
        super().__init__()
        self.start_incognito = incognito
        # Textual's ANSI colour filter recolours ANSI-named colours and blends `dim` for every line drawn. AUTOGOD draws
        # in its own hex colours (checked : 2.6M drawn cells, none changed by it), and it was ~half of every
        # repaint: most of the Control Center's click lag.
        self._filters = [f for f in self._filters if not isinstance(f, ANSIToTruecolor)]
        self.bench = bench
        self.bench_s = 0.0
        self.shot = shot
        self.busy = False
        self.phase = ""
        self.working: Working | None = None   # the live 'main · 12s · 2k tokens' line at the bottom during a turn
        self.queue: list[tuple[str, list[str]]] = []
        self.shell_worker: Worker | None = None          # the running "!" command, if any
        self.shell_pending: list[str] = []   # "!" notes made while a turn runs: given to the model when it ends
        self._turn_t0 = 0.0               # when the running turn began (the done ping measures from here)
        self.turn_worker: Worker | None = None
        self.cur_think: Thinking | None = None
        self.cur_answer: Answer | None = None
        self.mcp: mcp_link.MCP | None = None  # the MCP servers in config, when there are any
        self.unseen: list = []                # their mid-turn bubbles the model hasn't picked up yet (marked "seen" when it does)
        self.held: list = []                  # the bubbles of messages waiting in self.queue (attachments), oldest first
        self.gaming = False                   # a full-screen game (not AUTOGOD) is in front: effects off, local GPU seats wait
        self.server_catalog: dict = {}        # seat id -> [llm.ServerModel]: what /model found on servers holding several models
        self.git_info = ""                    # "master · 3 changed" when the working folder is a git repo (under the bar)
        self.stick = True                     # the chat follows the bottom until they scroll up; back at the bottom, it follows again
        self.mouse_held = False               # their mouse button is down (a click or a drag): the chat stops following meanwhile
        self._down_at = None                  # where on the screen it went down, so letting go somewhere else reads as a drag
        self.cur_fold: Fold | None = None     # the folded line the current stretch of tool calls and thinking goes under
        self.todo_live = False                # the checklist was set this turn, so its step in progress is current
        self.said = False                     # an update line was shown this turn (the model's own, or made from a why)
        self.said_at = 0.0                    # when the newest update line was shown (monotonic)
        self.whys: dict[int, str] = {}        # running tool calls -> what each is for (the live line's detail)
        self.tg_plan = False                  # this turn's plan already went to Telegram
        self.turn_steps = 0                   # model rounds this turn (the live line counts them, so a loop shows)
        self.job_waits: dict[int, int] = {}   # running `job` calls -> the job number each is waiting on
        self.tg_loop = telegram.Loop()        # the same call over and over: one ping a turn
        self.cwd = Path.cwd()
        self.cfg = config.load()
        self.client = Client()
        self.update = UpdateCtl(self)                    # the update button, /update, restart (updatectl.py)
        self.restart_requested = False                   # set by restart_now; cli.finish() re-execs after the screen is gone
        if self.cfg.walkup:                              # a screen anyone can walk up to (walkup.py)
            from ..walkup import WalkupAgent
            self.agent = WalkupAgent(self.cfg, self.client, self, self.cwd)
        else:
            self.agent = Agent(self.cfg, self.client, self, self.cwd)
        self.agent.tools.on_ask = self.ask_card
        self._ask: AskCard | None = None
        self._okay: okay.Okay | None = None             # what waits for their okay, in the chat bar's place (okay.py)
        self.machine = config.machine_name()
        self.motion = Motion(self)
        self.motion.setting = self.cfg.effects
        self.steps: list[dict] = []          # the live plan checklist (todo tool, or seeded from <plan>)
        self.step_anim: dict[int, int] = {}   # step index -> frame its check-off / light-up started
        self.plan_mode: str | None = None
        self.plan_buf = ""
        self.cur_plan: StageCard | None = None
        self.tray_open = False                 # the tray under the chat bar is one row until they click it open
        self._tray_rows: list[Text] = []       # what the tray shows (draw_brief); empty = no tray
        self._tray_ns: list[int] = []          # the agent number on each tray row, 0 for the rest
        self._layout_at: tuple[int, int] = (-1, -1)   # window size the layout was last worked out for
        self.attach: list[str] = []
        self.ghost = ""        # the guess at their next message (grey text in the empty input); "" = none
        self.voice = VoiceCtl(self)   # hold space = talk, the caret meter (voicectl.py)
        self.eye = EyeWatch(self)     # the rack camera: walk-in greeting + hands-free listening (eyewatch.py; config eye_events)
        self.speaker = None           # talk back (speak.py), made on the first answer when speak_url is set
        self._sent = False     # a message went out in this conversation: the new-chat splash is over
        self._pgen = 0         # bumped on every cancel, so a late prediction can tell it is stale
        self.barfx = BarFx()   # chat bar flash + typing-in clock
        self._bar_key: tuple | None = None     # what the chat bar shows now (redrawn only on a change)
        self._ghost_on = False                 # the guess is showing (its fade-in runs once per guess)
        self._ac_want = ""                     # the newest prompt text still waiting for a guess
        self._ac_running = False               # the autocomplete loop is running (one request in flight at most)
        self._autocomplete_gen = 0
        self._autocomplete_http: httpx.AsyncClient | None = None
        self.recap = RecapCtl(self)            # the idle "where you left off" note (ui/recap.py)
        self._ver_at: tuple[int, int] | None = None   # where #ver was last put (_place_version)
        self._logo_up = True                   # the logo is showing or coming in (sync_newchat); the version sits under it
        self._crowded = False                  # the chat has grown up to the logo: it leaves and stays gone this chat

    # -- layout --------------------------------------------------------------------------------
    def _handle_exception(self, error: Exception) -> None:
        """A crash is also written to ~/.autogod/crash.log with its whole traceback, before Textual prints it and
        quits: the terminal it printed in is usually gone by the time anyone asks."""
        try:
            import traceback
            config.HOME.mkdir(parents=True, exist_ok=True)
            with open(config.HOME / "crash.log", "a", encoding="utf-8") as f:
                f.write(f"--- {time.strftime('%Y-%m-%d %I:%M:%S %p')}  v{__version__}\n")
                f.write("".join(traceback.format_exception(type(error), error, error.__traceback__)))
        except OSError:
            pass                                       # the crash itself still shows on screen, as before
        super()._handle_exception(error)

    def compose(self):
        with Horizontal(id="main"):
            with MiddleColumn(id="left"):
                yield Banner(id="banner")
                yield Welcome(id="welcome")
                yield VoiceOrb(id="orb")                 # /voice only (orb.py)
                yield SmokeScroll(id="chat")
                yield JumpHint("↓ new below · click to jump", id="jump")
                yield Static("", id="menu")
                yield Static("", id="caption")   # talk back: the sentence being said, its word lit (speak.py)
                with Horizontal(id="inrow"), Vertical(id="inbox"):
                    yield BarLine(id="bar-front", watching=True)
                    with Horizontal(id="row1"):
                        with Horizontal(id="inline"):
                            yield BarLine(id="bar-l")
                            yield Static(" ▶ ", id="pmark")
                            yield PromptInput(placeholder="", id="prompt")
                        yield BarLine(id="bar-r")
                    yield BarLine(id="bar-bot")
                    yield Static("", id="tray")            # the plan and the subagents, a U hanging from the bar; hidden when there are none. Not smoked: the smoke would show inside the U
                    yield SmokedStatic("", id="perm")      # git's branch under the bar (no permission mode: one permission)
        yield Static(f"v{__version__}", id="ver")   # the version, in the screen's last cell
        yield CloneButton(id="clone")                # [+] top right: another AUTOGOD in a new window (v1.119.0)

    def on_mount(self):
        if not self.shot:                    # the smoke comes up out of the dark with the window; a shot wants it full
            fade_in()
        self.query_one("#prompt", PromptInput).focus()
        if self.start_incognito:                 # autogod --incognito: the first chat is already a private one
            self.agent.new_session(True)
        if family.needs_signing(self.cfg) and not self.shot and self.bench is None:
            self.push_screen(FamilyWelcome(self.cfg, sign=True), lambda _: self.query_one("#prompt", PromptInput).focus())
        if self.cfg.mcp_servers and not self.shot:       # Chrome, Gmail...: started in the background, tools join when up
            self.mcp = mcp_link.MCP(self.cfg.mcp_servers, config.HOME)
            self.agent.tools.mcp = self.mcp
            self.mcp.start()
        self.run_worker(self.refresh_git(), group="git", exit_on_error=False)
        if not self.shot and self.bench is None:       # other sessions' messages (relay.py)
            self.agent.mail.busy = lambda: self.busy
            self.run_worker(self.agent.mail.run(), group="relay", exit_on_error=False)
        self.watch(self.chat, "scroll_y", self._scrolled, init=False)
        self.watch(self.chat, "virtual_size", self._grew, init=False)
        self.voice.start()
        self.eye.start()
        self.apply_layout()
        self.call_after_refresh(self.sync_newchat)
        self.input_label()
        self.draw_perm()
        self.motion.start()
        self.motion.add("layout-watch", self._watch_layout)  # a resize re-fits the strip and the bar; checked on the shared tick
        self.motion.add("recap", self.recap.tick)             # the idle clock for the recap
        self.motion.add("pulse", lambda f: f % 5 or not self.busy or self.input_label())  # never False: motion drops a job that returns False
        self.tabtitle = TabTitle(self)   # terminal tab title + progress ring, polled on the tick
        self.tabtitle.start()
        self.agent.stats.seat = self.agent.seat.label
        self.input_label()
        if not self.shot and self.bench is None and (cut := cut_files(self.cfg.memory_dir)):      # once per start
            self.chat_note("Memory loaded cut: " + ", ".join(f"{k} is {full:,} of {cap:,} characters" for k, full, cap in cut)
                           + ". Raise its cap in config.py MEMORY_FILES.", "warn")
        if self.bench is not None:
            self.call_after_refresh(self._bench_done)
            return
        self.call_after_refresh(self._launch_done)
        self.run_worker(self.probe_all(), group="probe", exit_on_error=False)
        self.update.start()
        self.set_interval(30, self._tick)
        self.set_interval(1, self._agents_tick)      # a running subagent's clock
        self.set_interval(3, self._game_check)
        self.set_interval(3, self._problems_tick)
        gcpace.start()
        self.set_interval(1, lambda: gcpace.tick(bool(self.busy)))   # Python's full garbage pass, when they are idle
        back = os.environ.pop("AUTOGOD_RESUME", "")    # restart_now(keep_chat=True): open the same conversation
        if back and Path(back).exists():
            self.call_later(self.load_session, Path(back))

    def _launch_done(self) -> None:
        """The first frame is drawn: the launch timeline (cli.py started it) ends here."""
        timeline.mark("launch", "ready to type")
        timeline.finish("launch")

    def _bench_done(self):
        self.bench_s = time.perf_counter() - cast(float, self.bench)
        self.exit()


    def _tick(self):
        self.run_worker(self.refresh_git(), group="git", exit_on_error=False)
        if not self.busy:
            self.run_worker(self.client.probe(self.agent.seat), group="probe", exit_on_error=False)
            self.call_later(self.input_label)
        for seat in self.cfg.seats.values():      # the other brains too, so one that comes back shows up (read-only)
            if seat.id != self.agent.seat_id:
                self.run_worker(self.client.probe(seat), group="probe-others", exit_on_error=False)

    def _problems_tick(self) -> None:
        """Every 3 s: show what code with no screen of its own queued (problems.warn). Without this they waited for the
        next request."""
        for text in problems.take():
            self.chat_note(text, "warn")

    def _you(self) -> str:
        """The name shell notes use for the user ("You ran `ls`" when no name is set)."""
        return self.cfg.name or "You"

    def _game_check(self) -> None:
        """Every 3 s: is a full-screen game (anything full-screen that isn't AUTOGOD's own window) in front?"""
        if not self.cfg.pool_card_command:        # no lent card on this box: nothing waits on a game
            return
        try:
            now = bool(ping.in_fullscreen()) and ping.is_focused() is False
        except Exception:
            now = False
        if now != self.gaming:
            self.gaming = now
            self.motion.gaming = now


    def notify_once(self, kind: str, text: str) -> None:
        """A toast for a failure, once per kind (a loop that keeps failing must not stack toasts)."""
        told = self.__dict__.setdefault("_told", set())
        if kind not in told:
            told.add(kind)
            self.notify(text, severity="error", timeout=8)


    async def on_event(self, event: events.Event) -> None:
        """A key or click means they are here: the idle recap request stops (a recap already in the chat stays). The event itself
        carries on untouched (the key still types). Scrolling only restarts the idle clock. A click or a scroll holds the
        smoke still for a moment: its frames repaint most of the screen and the scroll waited behind them."""
        if isinstance(event, (events.Key, events.MouseDown, events.MouseScrollDown, events.MouseScrollUp)):
            gcpace.poke()
        if isinstance(event, (events.Key, events.MouseDown)):
            self.recap.poke()
            self.agent.tools.mark_here()                 # auto mode: they are at the machine
            if isinstance(event, events.MouseDown):
                self.motion.hold()
                self.mouse_held, self._down_at = True, event.screen_offset
        elif isinstance(event, (events.MouseScrollDown, events.MouseScrollUp)):
            self.recap.poke(dismiss=False)
            self.motion.hold()
        elif isinstance(event, events.MouseMove) and self.mouse_held and not event.button:
            self._let_go()                           # the release happened outside the window: it never came
        if not isinstance(event, events.MouseUp) or not self.mouse_held:
            await super().on_event(event)
            return
        dragged = self._down_at is not None and event.screen_offset != self._down_at
        if dragged:
            # A drag is not a click: Textual makes a Click of any press and release on the same widget, so a drag over
            # a card's text flipped it open or shut (and the highlight with it), and one over a FIX or CONTINUE line
            # ran it. With no widget pressed, Textual makes no Click.
            self._mouse_down_widget = None
        await super().on_event(event)
        self._let_go()
        if dragged:
            text = self.screen.get_selected_text()
            if text:                                 # let go = copied, like a terminal; the highlight stays to show what
                copy_text(self, text)
            self.call_after_refresh(self._click_to_prompt)   # keys go back to the chat bar, as after a click

    def _let_go(self) -> None:
        self.mouse_held, self._down_at = False, None
        if self.stick:                               # catch up with anything that came in while they held it
            self.call_after_refresh(self._to_end)


    def copy_selection(self) -> bool:
        """ctrl+c in the chat bar: text dragged over in the chat is copied and the highlight cleared. Textual's own
        ctrl+c copy only runs when the chat bar isn't focused, and a click always focuses it. False when nothing is
        highlighted."""
        text = self.screen.get_selected_text()
        if not text:
            return False
        copy_text(self, text)
        self.screen.clear_selection()
        return True


    AGENT_USAGE = "Usage: /agent name | task   (/agent --copy name | task gives it a git copy; /agent N opens agent N's chat)"


    def on_click(self, e: events.Click) -> None:
        """A click anywhere on the chat screen lands in the chat bar, like Claude Code. Runs after
        the clicked thing's own handler, so buttons and cards still work. Popups keep focus."""
        if len(self.screen_stack) < 2:
            wid = getattr(e.widget, "id", None)
            if wid == "tray":        # an agent's line opens its chat; anywhere else on the tray drops it down or folds it
                n = self._tray_ns[e.y] if 0 <= e.y < len(self._tray_ns) else 0
                if n:
                    self.open_agent(n)
                    return
                self.tray_open = not self.tray_open
                self.draw_brief()
            self.call_after_refresh(self._click_to_prompt)

    def _click_to_prompt(self) -> None:
        if self._okay is not None:
            self._okay.focus()
            return
        if self._ask is not None:                     # a question card hides the chat bar: keys stay on the card
            self._ask.focus()
            return
        f = self.focused
        if isinstance(f, (Input, TextArea)) and f.id != "prompt":    # another text field took the click: leave it
            return
        self.query_one("#prompt", PromptInput).focus()


    async def on_unmount(self):
        if getattr(self, "_autocomplete_http", None) is not None and not self._autocomplete_http.is_closed:
            await self._autocomplete_http.aclose()
        if self.mcp is not None:
            await self.mcp.stop()                    # closes the servers (their node processes go with them)
        self.tabtitle.stop()
        self.cancel_predict()
        self.agent.jobs.stop_all()
        if self.agent.incognito:                     # the chat in front is dropped for good, the pool told before the client closes
            sent = self.agent.forget_incognito()
            if sent:
                await asyncio.wait(sent, timeout=2.5)
        self.voice.close()
        self.eye.close()
        await self.client.close()
