"""The loop: stream a reply, run any tool calls, feed results back, repeat until a plain answer.

The conversation is strictly append-only and the system prompt has no clock in it, so every
request shares its whole prefix with the one before and llama.cpp only has to read the new part
(cache_prompt). Reasoning is kept in history and sent back verbatim for the same reason.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Protocol, TypedDict, cast

from . import autojudge, gripes, guides, instant, ondemand, prefixlog, problems, qwenstyle, redact, chatmail, timeline, toolrepair, usage, vision
from . import home as smarthome
from .compaction import (COMPACT_GROWTH, COMPACT_MARGIN, COMPACT_TRIES, KEEP_FRAC, SUMMARY_HEAD, _cut_rounds,
                         _cut_turns, _ledger, _parse_ledger, _prose, stub_old_results)
from .config import HOME, Config, Seat, through_pool
from .gitrec import head_of as git_head, orient as git_orient, record as git_record
from .fitchat import cut_text, fit, is_overflow, overflow_numbers, tok, trim_msg
from .jobs import Jobs, Job
from .messages import EMPTY_NUDGE, EVENT_TAG, ONLY_SAID, SAID_NUDGE, WAKE_TEXT, _is_real_user_turn, scrub_invisible
from .llm import CardDown, Client, SeatDown, SeatState, small_window_note
from .policy import IMAGE_EXT, Policy, resolve
from .prompt import stamp, system_parts
from .prompts import COMPACT_PROMPT, MEMORY_PROMPT, PREDICT_PROMPT, RECAP_PROMPT, TITLE_PROMPT   # moved to prompts.py
from .sessions import MIDTURN_TAG, Session, _strip_think, clean_title, parse_memory, parse_prediction, parse_recap
from .sessions import take_problems as sessions_problems
from .subagents import Agents
from .tool_schemas import HOME_SCHEMA, LOOK_SCHEMA, MESSAGE_SCHEMA, SCHEMAS, USE_SCHEMA
from .tools import Ask, Result, Tools
from .undo import Snapshots


class _ToolDelta(TypedDict):
    id: str
    name: str
    args: list[str]

# @path/to/pic.png (or @"a path with spaces.png") in a user message attaches that image
IMAGE_AT = re.compile(r'(?<!\S)@(?:"([^"\n]+\.(?:png|jpe?g|gif|webp|bmp))"|(\S+?\.(?:png|jpe?g|gif|webp|bmp)))'
                      r'(?=$|[\s,;:!?)\]])', re.I)
TITLE_TIMEOUT = 20  # seconds; a slow seat just keeps the first-message title (it thinks first now, see SIDE_THINK)
# The helpers that ask about this very chat (title, tl;dr + guess, recap, memory lines) keep thinking ON, like the turn
# they follow. The chat template writes "Reasoning effort is set to xhigh..." as the FIRST line of the prompt only when
# thinking is on, so a thinking-off request differs from the chat at character 17: the card re-read the whole chat for
# the helper, and again for their next message (59,860 and 67,889 tokens re-read, 43 s and 49 s, with a
# byte-identical prefix; : 72,776 and 79 s). reasoning_effort moves that same first line, so there is no
# cheaper thinking either: the only cap that leaves the prefix alone is max_tokens, the answer plus this much room to
# think. A helper that thinks past it comes back empty and is dropped, like a timeout.
SIDE_THINK = 600
# Side requests (title, tl;dr + guess, recap, memory suggestions, the welcome list) only run when they are free
# The main brain holds ONE live conversation: a request whose prompt is not that conversation's prefix pushes it
# out, and a 90K session then re-reads for ~100 s. And on a cold session a side request starts that full re-read
# itself, then gets cancelled at its timeout with nothing to show (75 s of GPU thrown away in one burst).
WARM_SLACK = 2000      # tokens: the seat's newest finished request this close to one of ours means we are the warm one
QUIET_SECS = 60        # the welcome list (its own little conversation) waits until the seat has been quiet this long
# Strata sends no prompt_progress, so the read line is a guess: tokens to read (chars / 3 of what was added since the
# last reply) over that pool card's measured read speed. Per card, shared by every agent in this process; a card not
# measured yet shows "waiting for 1st token" instead of a made-up number. Reads shorter than READ_RATE_MIN are too
# noisy to measure the speed from.
READ_TPS: dict[str, float] = {}
READ_RATE_MIN = 512

# No tool round cap: when they watch they spot loops themselves, and when they step away
# the work is meant to run on its own.
# Legacy: the plan step, self-review and GOD MODE are gone (v1.69.0), but old saved chats hold their messages.
# The model writes a plan once and never ticks it, so
# after this many tool rounds without a todo call, with steps still open, the newest tool result carries a reminder.
PLAN_NUDGE_ROUNDS = 4
PLAN_NUDGE = ("\n\n[plan] Your plan still has open steps and you have not updated it in {n} tool rounds. If a step "
              "finished or you moved on to the next one, call todo now with the whole list (finished steps done, "
              "the current one in_progress). If it is still right, carry on.")
# Going in circles: the same call with the same arguments giving the same answer, or edits to one file failing over
# and over (Anthropic's agent posts: runaway repeats are where agents burn the most time). A note on that result,
# never a stop: there is no round cap.
# Agent.wake_loop: how long a run nobody watches stays for a background command that sends no note
WAIT_CAP = 1800.0      # when bash_timeout is off (0): a waited command that moved to the background has no cap then
SERVER_WAIT = 300.0    # for one started with wait: false (never capped: a server), before the run ends and stops it
LOOP_REPEATS = 3
LOOP_SKIP = {"todo", "job", "gripe", "ask", "agent"}   # checking on a job or a plan repeats by design
LOOP_NUDGE = ("\n\n[loop] You made this exact {name} call {n} times in a row and got the same result. Running it "
              "again will not change it. Change your approach, or ask the user.")
EDIT_LOOP_NUDGE = ("\n\n[loop] Edits to {path} have failed {n} times in a row. Read the part you are changing again "
                   "before the next edit, change your approach, or ask the user.")
REPLY_TOKENS = 65536      # one reply's wall: thinking plus answer share it
# what a tool call cut off at that wall answers instead of running (see _step)
CUT_OFF = ("Error: your reply hit its token limit in the middle of this {name} call, so the call was cut off and "
           "was not run. Send it again, complete. If it was too long to fit in one reply, do it in smaller pieces: "
           "write the first part of a long file and add the rest with edit, or split a long command.")
MIN_REPLY_ROOM = 4096     # a too-big request is resent with the room the server names only if at least this is left;
                          # less than that and the chat is squashed first (thinking alone eats a few thousand)
RETRY_HTTP = ("HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")
RETRY_ERRORS = ("ConnectError", "ConnectTimeout", "RemoteProtocolError", "ReadError", "PoolTimeout")
MCP_FIRST_WAIT = 15   # seconds a turn waits for MCP servers still starting; a server that's slower is left out, as before
PARALLEL_OK = ("read", "list", "grep", "web_search", "web_fetch", "vault_search", "guide", "job", "map", "gripe")   # reads only: safe to run together




def _is_json(text: str) -> bool:
    """Whether a tool call's arguments arrived whole (none at all counts: a call can have no arguments)."""
    try:
        json.loads(text or "{}")
        return True
    except ValueError:
        return False


def _k(n: int) -> str:
    return f"{n / 1000:.1f}K" if n < 10000 else f"{round(n / 1000)}K"


def _num(x: Any) -> float:
    """A number from a server's JSON, or 0 for anything else (missing, null, text)."""
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


class Hooks(Protocol):
    def step_start(self) -> None: ...
    def reasoning(self, delta: str) -> None: ...
    def text(self, delta: str) -> None: ...
    def step_end(self, msg: dict) -> None: ...
    def tool_start(self, name: str, args: str) -> Any: ...
    def tool_end(self, handle: Any, result: Result) -> None: ...
    async def ask(self, req: Ask) -> str: ...
    def stats(self, s: Stats) -> None: ...
    def notice(self, text: str, level: str = "info") -> None: ...


@dataclass
class Stats:
    seat: str = ""
    model: str = ""
    n_ctx: int = 0
    ctx_used: int = 0
    ctx_msgs: int = 0              # how many session messages ctx_used already counts
    first_token_s: float = 0.0
    read_tps: float = 0.0          # prompt processing, last request
    write_tps: float = 0.0         # generation, last request
    prompt_n: int = 0              # session totals (tokens actually processed)
    prompt_ms: float = 0.0
    cached_n: int = 0
    pred_n: int = 0
    pred_ms: float = 0.0
    requests: int = 0
    cost_usd: float = 0.0          # cloud seats: what this chat's tokens would cost at API list price (not what a plan charges)
    plan: str = ""                 # cloud seats: the plan limit line from the last rate_limit_event, e.g. "plan: ok, 5 hour resets 3:40 PM"
    first_tokens: list[float] = field(default_factory=list)

    @property
    def cost_text(self) -> str:
        return f"~${self.cost_usd:.2f} API value" if self.cost_usd else ""

    @property
    def avg_read(self) -> float:
        return self.prompt_n / (self.prompt_ms / 1000) if self.prompt_ms else 0.0

    @property
    def avg_write(self) -> float:
        return self.pred_n / (self.pred_ms / 1000) if self.pred_ms else 0.0


def _about(secs: float) -> str:
    s = max(1, int(round(secs)))
    return f"about {s} s" if s < 90 else f"about {round(s / 60)} min"


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def queue_text(w: dict) -> str:
    """The place in line while a turn waits at the gate (llm.Client.gate_where's answer), or "" for nothing to say.
    "2nd in queue · about 30 s", "next in queue · about 6 s", "loading your session from the SSD" (the live line
    puts the machine name in front); answering (reading the new part of the prompt) is the usual "waiting for 1st
    token"."""
    state = w.get("state")
    if state == "waiting":
        ahead = int(w.get("ahead") or 0)          # counts the one running too, so it is also my place among the waiting
        eta = float(w.get("eta_s") or 0)
        where = "next in queue" if ahead <= 1 else f"{_nth(ahead)} in queue"
        return f"{where} · {_about(eta)}" if eta else where
    if state == "running":
        phase = w.get("phase")
        if phase == "loading":
            return "loading your session from the SSD"
        if phase == "answering":
            return "waiting for 1st token"
    return ""


def read_progress(ch: dict) -> tuple[int, int] | None:
    """(tokens read, tokens to read) of the new part of the prompt from a llama.cpp prompt_progress chunk, or None.
    `total` and `processed` both count the cached start (`cache`), which is not read again, so it is taken off."""
    p = ch.get("prompt_progress")
    if not isinstance(p, dict):
        return None
    try:
        cache, total, done = int(p.get("cache") or 0), int(p.get("total") or 0), int(p.get("processed") or 0)
    except (TypeError, ValueError):
        return None
    need = total - cache
    return (max(0, min(need, done - cache)), need) if need > 0 else None


class Agent:
    compacts = 0         # how many times this chat was squashed or trimmed (a recovery checks that it moved)
    compact_mark = 0     # the chat's size (tokens, guess) right after the last compact: the next waits for growth
    _cut: frozenset[str] | set[str] = frozenset()   # ids of the newest reply's tool calls that were cut off at the token
                                                    # wall (_step sets it; here so an Agent built without __init__ has one)

    _guess = None        # ctx_guess' last count: (the list, its length, its last message, tokens)

    def __init__(self, cfg: Config, client: Client, hooks: Hooks, cwd: Path, seat_id: str = ""):
        self.cfg, self.client, self.hooks, self.cwd = cfg, client, hooks, cwd
        if client is not None and getattr(client, "notice", None) is None:
            client.notice = hooks.notice      # a seat starting its own server says so in this chat (starter.py)
        self.seat_id = seat_id if seat_id in cfg.seats else cfg.default_seat
        self.policy = Policy(cfg.blocked_paths, cfg.secret_patterns, cwd, cfg.cluster_hosts)
        self.tools = Tools(self.policy, cwd, hooks.ask, cfg.bash_timeout, cfg.shell)
        self.tools.web, self.tools.searxng_url, self.tools.vault_dir = cfg.web_search, cfg.searxng_url, cfg.vault_dir
        self.tools.brain_search_url = cfg.brain_search_url
        if cfg.home_token_file:      # the smart-home tool: only where the Alexa login file is configured
            self.tools.home = smarthome.Home(Path(cfg.home_token_file), cfg.home_room)
        self.trail = gripes.Trail()      # newest tool calls: the evidence on a gripe
        self.repeats: dict[str, tuple[int, int]] = {}   # this turn: call -> (times in a row with the same result, its hash)
        self.edit_fails: dict[str, int] = {}             # this turn: file -> failed edits in a row
        self.tools.doctor = lambda: self.session.doctor     # a fix chat: write and edit refuse AUTOGOD's own code
        self.tools.on_gripe = lambda text: gripes.log(self, text) or (
            "Noted (incognito: nothing was saved)." if self.incognito
            else "Error: the gripe could not be saved (the problems line says why).")
        # a guide the agent wrote (by itself or in its look back): one quiet line, with the way back
        self.tools.on_learn = lambda name, desc: self.hooks.notice(
            f"learned: {desc or name}  (/guides undo puts it back)")
        self.tools.learn = cfg.learn
        self.tools.bypass = lambda: cfg.bypass_permissions   # read live: the switch reaches running agents too
        self.tools.only_money = lambda: cfg.voice_asks != "all"
        self.tools.auto = lambda: cfg.auto_mode              # read live, like bypass
        self.tools.decide = self._auto_judge
        self.tools.on_block = lambda text: self.hooks.notice(text)
        self.tools.memory_dir = cfg.memory_dir
        self.tools.vision = lambda: self.seat.vision
        self.inbox: list[str] = []   # what the user sent while a turn runs: handed to the model between tool rounds
        self.events: list[str] = []  # notes from jobs that ended in the background: same hand-over as the inbox
        self.wake = asyncio.Event()  # set when a job note arrives: the UI runs wake_turn() if no turn is running
        self.relay_hops = 0          # agent-to-agent turns since the user last typed here: rides on what this chat sends
        self.mail = chatmail.Mailman(self, self._mail_in)   # other sessions' messages (chatmail.py); the UI starts its run()
        self.tools.mail = self.mail
        self.jobs = Jobs(HOME / "jobs", self._job_done, getattr(hooks, "jobs_changed", None))
        self.tools.jobs, self.tools.bg_after = self.jobs, cfg.bg_after
        if hasattr(hooks, "todo"):
            self.tools.on_todo = hooks.todo
        self.session = Session.new(cwd, self.seat_id)
        self.jobs.log_dir = self.jobs_dir()
        self.git_base = git_head(cwd)    # the commit this chat started on: the compaction record diffs against it
        self.stats = Stats()
        self.live_tokens = 0          # tokens written this turn so far (thinking + answer, every round); the app zeroes it at turn start
        self.warned = False
        self.small_warned: set = set()   # (seat id, model) already warned as running in too small a window: once each
        self._bg_down: set[str] = set()   # background helpers (title, predict...) that failed last time: one notice per kind
        self.compact_stuck = False   # an auto compact found nothing to squash or failed: fall back to the warning
        self.last_finish = ""        # finish_reason of the newest reply
        self.empty_replies = 0       # empty or cut-off replies caught (for the torture runner)
        self.wake_ok: set[str] = set()   # seats the user said may be woken this run
        self.tool_off: frozenset[str] = frozenset()   # tools left out of the request and refused (a subagent's)
        self.extra_prompt = ""       # added to the end of the system prompt (a subagent's header); fixed per Agent
        self.gate_class = "turn"     # what the gate is told this Agent's requests are; a subagent's say "agent"
        self.gate_session = ""       # the session id the gate parks this Agent's conversation under ("" = the session file's name)
        self.gate_priority = "normal"   # a subagent's high / normal / low (X-Autogod-Priority)
        self.agents = Agents(self)   # the subagents this chat's agent tool started
        self.tools.agents = self.agents
        self.link = None             # agent_link.AgentLink: the agent tool for a Claude seat, started on its first turn
        # prompt sizes of this session's newest real requests (prompt, prompt + reply): side_ready's "are we warm"
        self.recent_prompts: list[int] = []
        self.prefix_state: dict | None = None   # prefixlog: what the last real request looked like (hashes only)
        self._trace_task: asyncio.Future | None = None   # the prefix log write of the last step (it runs beside the request)
        self._snaps()

    @property
    def incognito(self) -> bool:
        return self.session.incognito

    def _snaps(self) -> None:
        self.snaps = Snapshots(self.session.path.with_suffix(""), self.session.incognito)
        self.tools.before_change = self.snaps.save
        self.tools.after_change = self.snaps.save_after
        self.tools.before_command = self.snaps.before_command

    # -- seats ---------------------------------------------------------------------------------
    @property
    def seat(self) -> Seat:
        return self.cfg.seats[self.seat_id]

    @property
    def tool_style(self) -> str:
        """The tool language for this brain: the seat's own tool_style when it has one, else the global setting. Every
        read goes through here, so switching seats switches the language (an engine seat's CLI brings its own tools)."""
        return self.seat.tool_style or self.cfg.tool_style

    def set_seat(self, sid: str) -> None:
        self.seat_id = sid
        st = self.client.state.get(sid)
        self.stats.seat, self.stats.model = self.seat.label, (st.model if st else "")
        self.stats.n_ctx = st.n_ctx if st else 0
        self.hooks.stats(self.stats)

    async def ready(self) -> SeatState:
        seat = self.seat
        st = self.client.state.get(seat.id)
        fresh = st is not None and st.up and (time.time() - st.checked) < 30
        # A seat that must never be woken is re-checked right before every request.
        if st is None or not fresh or not seat.may_wake:
            st = await self.client.probe(seat)
        if not self.client.usable(seat, st, seat.id in self.wake_ok):
            if st.card_down:
                raise CardDown(st.card_down)
            raise SeatDown(f"{seat.label} is {st.status} ({st.note or 'unreachable'}). Pick another with /model.")
        self.stats.seat, self.stats.model, self.stats.n_ctx = seat.label, st.model, st.n_ctx or self.stats.n_ctx
        self._warn_small(seat, st)
        return st

    def _warn_small(self, seat: Seat, st: SeatState) -> None:
        """One warning per (seat, model) whose window is too small for AUTOGOD (llm.small_window_note)."""
        if seat.provider == "local" and (note := small_window_note(seat.label, st.model, st.n_ctx)) \
                and (seat.id, st.model) not in self.small_warned:
            self.small_warned.add((seat.id, st.model))
            self.hooks.notice(note, "warn")

    async def check_window(self) -> None:
        """On seat connect and on a seat or model switch, before anything is sent: find the window the seat will really
        run its model with (llm.Client.window_ahead: Ollama only) and warn now if it is too small, instead of after the
        first request has already been cut short. Anything else is left as the probe found it."""
        seat = self.seat
        if seat.provider != "local":
            return
        st = self.client.state.get(seat.id)
        if st is None or not st.up:
            return
        if not st.n_ctx and st.listed and (n := await self.client.window_ahead(seat, st.model)):
            now = self.client.state.get(seat.id)      # a probe may have run while Ollama was loading the model
            if now is not None and now.model == st.model and not now.n_ctx:
                now.n_ctx = n
            st.n_ctx = n
            if self.seat_id != seat.id or (now is not None and now.model != st.model):
                return              # switched away while it loaded: the new seat or model gets its own check
            self.stats.n_ctx = n
            self.hooks.stats(self.stats)
        self._warn_small(seat, st)

    # -- one user turn -------------------------------------------------------------------------
    async def turn(self, text: str, attach: list[str] | None = None) -> None:
        text = self._scrub(text)
        if self.seat.provider != "local":         # Claude / Codex: their own CLI runs the turn (engines/turn.py)
            from .engines.turn import engine_turn
            await engine_turn(self, text, attach)
            return
        said = text
        await self.ready()
        if self.tools.mcp is not None:   # a message sent the moment AUTOGOD opens still gets the desktop and Chrome tools
            await self.tools.mcp.wait_ready(MCP_FIRST_WAIT)   # (comet: Qwen4 said "no desktop tools here")
        files, pics = [], []
        for path in attach or []:  # attached files go through the read tool: same limits, blocks, secret prompt
            if Path(path).suffix.lower() in IMAGE_EXT:     # a picture goes as pixels, by the look tool's rules
                pics.append(path)
                continue
            r = await self.tools.t_read(path)
            files.append(f'<file path="{path}">\n{r.text}\n</file>')
        if files:
            text = text + "\n\nAttached files:\n" + "\n".join(files)
        text, images = await self._at_images(text, pics)
        if where := self._on_this_screen(text):
            text += f"\n\n[That is {where}, on this computer. It gets done there, on screen, not by a command.]"
        hint = await asyncio.to_thread(self._hints, said)
        self.snaps.start_turn()
        first = not any(m.get("role") == "user" and not re.match(r"[^\n]{1,40} ran `", str(m.get("content") or "")) for m in self.session.messages) and not self.session.title
        if first:                         # where it is: branch, uncommitted files, last commits (hidden on screen)
            repo = await asyncio.to_thread(git_orient, self.cwd)
            if repo:
                text = repo + "\n\n" + hint + text
                hint = ""
        text = hint + text
        umsg: dict[str, Any] = {"role": "user", "content": f"{stamp()}\n" + text}
        if images:
            umsg["images"] = images       # path + size only; the pixels are added when the request is built
        self.session.add(umsg)
        try:
            await self._loop()
            if first:                     # after the first answer, not before it ( it ate ~4 s of
                await self._name_session()    # the first word, and a chat is better named once it has gone somewhere)
        finally:
            await asyncio.to_thread(self.snaps.end_turn)     # what this turn's commands changed, for /undo

    def _guide_hint(self, text: str) -> str:
        """The guides that fit what was just asked, as a block in front of it (guides.hint); each once per chat. It rides
        in the message, never in the system prompt, so nothing already read changes."""
        if "guide" in self.tool_off or not _is_real_user_turn({"role": "user", "content": text}):
            return ""
        seen = "\n".join(str(m.get("content") or "") for m in self.session.messages
                         if m.get("role") == "user" and guides.HINT_TAG in str(m.get("content") or ""))
        return guides.hint(self.cfg.memory_dir, text, self.policy.blocked_file, seen)

    def _hints(self, text: str) -> str:
        """What goes in front of a message: the guides that fit it, then the browser's or the screen's tools when it
        needs them (ondemand.py), each once per chat."""
        out = self._guide_hint(text)
        if self.tools.mcp is not None and _is_real_user_turn({"role": "user", "content": text}):
            seen = "\n".join(str(m.get("content") or "") for m in self.session.messages if m.get("role") in ("user", "tool"))
            out += ondemand.hint(self.tools.mcp, text, seen)
        return out

    def _on_this_screen(self, text: str) -> str:
        """The switch they named and where it is, or the app they asked for the job to be done in, when the desktop can be used (Qwen4 made the folder they wanted "in
        files" with mkdir, whatever the prompt said)."""
        m = self.tools.mcp
        if m is None or not any(s.session is not None and m.many(n) for n, s in getattr(m, "servers", {}).items()):
            return ""
        if where := instant.place(text):
            return where
        app = instant.named(text, instant.apps())
        return f"for the {app} app" if app else ""

    async def _loop(self) -> None:
        """The model/tool rounds of a turn, from the message already added to the session until the answer."""
        empties = 0
        did = told = False  # any tool ran in this turn, and it was told once that none did
        stale = 0          # tool rounds since the plan was last touched
        self.repeats, self.edit_fails = {}, {}    # a new message from the user is a fresh start
        while True:
            self._take_inbox()
            await self._auto_compact()
            msg = await self._step()
            calls = msg.get("tool_calls") or []
            if calls:
                did = True
                empties = empties + 1 if self._cut else 0     # cut off inside a call: counted like an empty reply
                if self.tool_style == "qwen":     # a call with no why gets the first line of the text before it
                    self.tools.lead_why = qwenstyle.lead_why(msg.get("content") or "")
                names = {qwenstyle.internal_name((tc.get("function") or {}).get("name") or "") for tc in calls}
                # a round of only job calls is waiting on background work: no plan step can move then
                stale = 0 if names & {"todo"} else stale if names <= {"job"} else stale + 1
                tail = ""
                if stale >= PLAN_NUDGE_ROUNDS and self._plan_open():
                    tail, stale = PLAN_NUDGE.format(n=stale), 0
                slow = asyncio.create_task(self._release_if_slow()) if self.gate_class == "agent" else None
                try:
                    await self._run_tools(calls, tail)
                finally:
                    if slow:
                        slow.cancel()
                if self._cut:
                    self.empty_replies += 1
                    if empties >= 2:
                        self.hooks.notice("Two replies in a row were cut off at the token limit in the middle of a "
                                          "tool call, so I stopped. Nothing half-sent was run. Send a message to "
                                          "carry on.", "warn")
                        break
                await self.ready()
                continue
            if not (msg.get("content") or "").strip() or self.last_finish == "length":
                # no text and no tool call, or cut off at the token wall: not an answer. Go again.
                empties += 1
                self.empty_replies += 1
                if empties >= 2:
                    self.hooks.notice("Two empty or cut-off replies in a row, so I stopped. "
                                      "Send a message to carry on.", "warn")
                    break
                self.session.add({"role": "user", "content": EMPTY_NUDGE})
                continue
            if not did and not told and len(msg["content"].split()) < 30 and ONLY_SAID.match(msg["content"].strip()) \
                    and not re.search(r"\?|\b(?:would|won't|will not|can't|cannot|should|could|first|unless|permanent)\b", msg["content"].replace("’", "'"), re.I):      # that waits for them
                told = True        # "Typing slurp10 into the promo field and pressing Apply." was all it did
                self.session.add({"role": "user", "content": SAID_NUDGE})
                continue
            if self._take_inbox(events=False):
                continue           # they wrote while this reply streamed: answer them first (job notes wait for the next wake)
            break
        self._maybe_warn()

    def _plan_open(self) -> bool:
        """A todo plan with a step not done yet."""
        return any(s.get("status") != "done" for s in self.tools.todos)

    async def wake_turn(self) -> bool:
        """A background job ended while no turn was running: show the model its note and let it carry on.
        False when there was nothing to hand over."""
        if not (self.events or self.inbox):
            return False
        if self.seat.provider != "local":         # an engine seat runs no jobs of ours, but its agents' notes go on
            notes, self.events = self.events, []
            said, self.inbox = "\n\n".join(self.inbox), []
            await self.turn("\n\n".join([*([said] if said else []), *notes, *([WAKE_TEXT] if notes else [])]))
            return True
        await self.ready()
        self.snaps.start_turn()
        self._take_inbox()
        self.session.add({"role": "user", "content": WAKE_TEXT})
        try:
            await self._loop()
        finally:
            await asyncio.to_thread(self.snaps.end_turn)
        return True

    async def fleet_link(self) -> str:
        """The address of this chat's fleet link (agent_link.py), started on the first Claude turn."""
        if self.link is None:
            from .agent_link import AgentLink
            self.link = AgentLink(self)
        return await self.link.start()

    def jobs_dir(self) -> Path:
        """Where this chat's job logs and its agents' reports go: ~/.autogod/jobs/<chat>/. One folder per chat, since
        job and agent numbers start at 1 in every window: two windows shared job-1.log and agent-1/report.md."""
        return HOME / "jobs" / self.session.path.stem

    def quiet_cap(self) -> float:
        """wake_loop's usual cap, for the jobs running now. A waited command that moved to the background ends by
        itself or at its hard cap (bash_timeout): stay that long. One started with wait: false has no cap (a server):
        give it SERVER_WAIT, then stop waiting."""
        t = self.cfg.bash_timeout
        full = float(t) if t and t > 0 else WAIT_CAP
        capped = any(j.notify and (j.kind != "bash" or j._watch is not None) for j in self.jobs.running())
        return full if capped else min(full, SERVER_WAIT)

    async def wake_loop(self, quiet_cap: float | Callable[[], float] = 0,
                        tick: Callable[[float], None] | None = None) -> list[Job]:
        """For a run nobody watches (a subagent, an automation): after its turn, stay for the commands it left in the
        background, and hand the model each [jobs] note as it arrives, until nothing it is waiting on is left.
        quiet_cap: the longest it waits (seconds) with no note arriving, or a function that says it for the jobs
        running now; 0 = no cap. A `wait: false` command has no hard cap of its own (a server), so without this one
        a helper that started one would never end.
        tick(secs): called about once a second while it waits, with the seconds since the last call; it may raise to
        end the run (a subagent's time limit).
        Returns the jobs it stopped waiting for ([] = everything ended); the caller stops them."""
        while self.events or any(j.notify for j in self.jobs.running()):
            if not self.events:
                self.wake.clear()            # a set flag with no note behind it must not spin this loop
                t0 = last = time.monotonic()
                while not self.events and any(j.notify for j in self.jobs.running()):
                    now = time.monotonic()
                    if tick is not None:
                        tick(now - last)
                    last = now
                    cap = quiet_cap() if callable(quiet_cap) else quiet_cap
                    if cap and now - t0 >= cap:
                        return [j for j in self.jobs.running() if j.notify]
                    step = min(1.0, cap - (now - t0)) if cap else 1.0
                    try:
                        await asyncio.wait_for(self.wake.wait(), max(0.01, step))
                    except asyncio.TimeoutError:
                        pass
                    self.wake.clear()
                if not self.events:
                    continue                 # the job ended without a note (stopped): look again
            await self.wake_turn()
        return []

    async def _auto_judge(self, body: dict) -> bool | None:
        """autojudge's question to this chat's own local model. None = off, not a local seat, or no answer in time."""
        if not self.cfg.auto_judge or self.seat.provider != "local":
            return None
        st = self.client.state.get(self.seat_id)
        body = {**body, "model": (st.model if st else "") or self.seat.model,
                "_gate": {"session": f"{self.gate_session or self.session.path.stem}-asked", "class": "turn",
                          "incognito": self.incognito}}
        try:
            async with asyncio.timeout(autojudge.WAIT):
                return autojudge.verdict((await self.client.complete(self.seat, body))[0])
        except Exception as e:                    # slow, down or odd: they are asked, as before
            logging.getLogger("autogod").warning("auto judge: %s: %s", type(e).__name__, e)
            return None

    def _mail_in(self, m: dict) -> None:
        """Another session's message: a note for the model like a job's. It wakes the UI unless the chain of agents
        answering each other has reached chatmail.HOP_CAP (the UI's mail_in hook says which)."""
        hops = int(m.get("hops") or 0)
        wakes = hops < chatmail.HOP_CAP
        self.events.append(chatmail.note(m))
        self.relay_hops = max(self.relay_hops, hops + 1)
        if wakes:
            self.wake.set()
        fn = getattr(self.hooks, "mail_in", None)
        if fn:
            fn(m, wakes)

    def _job_done(self, job: Job) -> None:
        """A job that was in the background has ended: queue a note for the model and wake the UI."""
        head = f"job {job.id} ({job.title}) finished"
        if job.kind == "bash":
            body = f"{head}: exit {job.code} after {job.secs()} s. Last lines:\n{self.jobs.output(job, 30)[-3000:]}"
        else:
            r = job.result
            text = getattr(r, 'text', '') or ''
            body = f"{head} after {job.secs()} s ({job.status}):\n{text if job.kind == 'agent' else text[:3000]}"
        self.events.append(body)
        self.wake.set()
        fn = getattr(self.hooks, "job_done", None)
        if fn:
            fn(job)

    def _scrub(self, text: str) -> str:
        """Their message without characters that show as nothing (pasted zero-width and tag characters), said on screen."""
        text, gone = scrub_invisible(text)
        if gone:
            self.hooks.notice(f"Removed {gone} invisible character{'' if gone == 1 else 's'} from your message "
                              "(zero-width, text-direction or hidden tag characters).", "info")
        return text

    def _take_inbox(self, events: bool = True) -> bool:
        """Hand the model whatever the user sent mid-turn and any job notes, as one user message between tool
        rounds. True when there was something."""
        if not (self.inbox or (events and self.events)):
            return False
        said, self.inbox = self._scrub("\n\n".join(self.inbox)), []
        notes, self.events = (self.events, []) if events else ([], self.events)
        if said and hasattr(self.hooks, "inbox_taken"):
            self.hooks.inbox_taken()          # their mid-turn messages just reached the model: the screen marks them seen
        if events:
            self.wake.clear()
        if said:
            said = self._hints(said) + said
        if not notes:
            self.session.add({"role": "user", "content": f"{stamp()}\n{MIDTURN_TAG}\n\n{said}"})
            return True
        body = f"{stamp()}\n"
        if said:
            body += f"{MIDTURN_TAG}\n\n{said}\n\n"
        body += f"{EVENT_TAG}\n" + "\n\n".join(notes)
        still = self.jobs.summary(only_running=True)
        if still:
            body += f"\n\nStill running:\n{still}"
        self.session.add({"role": "user", "content": body})
        return True

    async def _at_images(self, text: str, extra: list[str] | None = None) -> tuple[str, list[dict]]:
        """Find @image mentions in the user's text, plus the pictures they attached (extra). Allowed ones become
        references (the same rules as the look tool); the rest are said out loud to them and to the model, so nothing
        is dropped silently."""
        refs, notes, seen = [], [], set()
        for path in [m.group(1) or m.group(2) for m in IMAGE_AT.finditer(text)] + list(extra or []):
            if path in seen:
                continue
            seen.add(path)
            ref, err = await self.tools.image(path, f"LOOK {path}")
            if ref:
                refs.append(ref)
                notes.append(f"[attached image: {ref['path']}, {ref['w']}x{ref['h']}]")
            else:
                why = cast(Result, err).text.removeprefix("Refused: ").removeprefix("Error: ").replace(" Do not try again.", "")
                self.hooks.notice(f"Not attached: {path}. {why}", "warn")
                notes.append(f"[image {path} was not attached: {why}]")
        return (text + "\n\n" + "\n".join(notes) if notes else text), refs

    def _can_overlap(self, tc: dict) -> bool:
        """A call that only reads and never asks anything, so it may run beside others."""
        name, raw = qwenstyle.call(tc.get("function") or {})
        if name not in PARALLEL_OK:
            return False
        try:
            args = json.loads(raw or "{}")
        except ValueError:
            return False
        if not isinstance(args, dict):
            return False
        if name == "read":     # a secret file asks first: that one waits its turn
            return not self.tools.policy.is_secret(resolve(str(args.get("path", "")), self.tools.root))
        if name == "guide":    # opening a guide overlaps; saving or patching one writes a file
            return str(args.get("action") or "").strip().lower() not in ("save", "patch")
        return True

    async def _run_one(self, tc: dict) -> Result:
        fn = tc.get("function") or {}
        name, args = qwenstyle.call(fn)       # the screen, the phone and the trail see internal names and arguments
        h = self.hooks.tool_start(name, qwenstyle.with_why(args, self.tools.lead_why))
        t0 = time.monotonic()
        if tc.get("id") in self._cut:
            res = Result(CUT_OFF.format(name=name or "tool"), False, "FAILED", (name or "tool").upper())
        else:
            res = await self.tools.run(fn.get("name", ""), fn.get("arguments", ""))
        self.hooks.tool_end(h, res)
        self._note_call(name, args, res, time.monotonic() - t0)
        res.text += self._loop_note(name, args, res)
        if name == "bash" and self.agents.finished():
            await self.agents.sweep()     # that command may have merged a subagent's branch: tidy its worktree
        return res

    def _note_call(self, name: str, args: str, res: Result, secs: float) -> None:
        """Keep the call for gripe evidence; log the harness's own gripes: a failed call, the same call failing twice,
        a call slower than a minute. Never raises."""
        if name == "gripe":
            return
        try:
            bad = not res.ok and res.status not in ("DENIED", "BLOCKED")     # a no from the user or the policy is not a fault
            n = self.trail.add(name, args, not bad, secs, res.text)
            noise = bad and gripes.noise_failure(name, self.trail.calls[-1]["error"])   # exit code only: nothing to act on
            if bad and n == 1 and not noise:
                gripes.log(self, f"{name} failed: {gripes.short_error(res.text)}", "auto")
            elif bad and n == 2 and not noise:
                gripes.log(self, f"{name} failed {n} times in a row with the same arguments", "auto")
            if secs > gripes.SLOW_TOOL_S and name not in gripes.SLOW_SKIP:
                gripes.log(self, f"{name} took {secs:.0f} s", "auto")
        except Exception as e:
            self._bg_failed("recording the tool call", e)

    def _loop_note(self, name: str, args: str, res: Result) -> str:
        """The [loop] note for this result ("" when it is not going in circles): the same call and the same answer
        LOOP_REPEATS times running, or that many failed edits of one file. Again at every multiple, never a stop."""
        if name in LOOP_SKIP or res.status in ("DENIED", "BLOCKED", "BACKGROUND"):
            return ""
        if name == "edit":
            try:
                path = str(json.loads(args or "{}").get("path") or "")
            except (ValueError, AttributeError):
                path = ""
            if path and not res.ok:
                n = self.edit_fails[path] = self.edit_fails.get(path, 0) + 1
                if n % LOOP_REPEATS == 0:
                    gripes.log(self, f"loop: {n} failed edits of {path} in a row", "auto")
                    return EDIT_LOOP_NUDGE.format(path=path, n=n)
                return ""
            self.edit_fails.pop(path, None)
        key, h = name + "\0" + (args or ""), hash(res.text)
        n, last = self.repeats.get(key, (0, h))
        n = n + 1 if last == h else 1
        self.repeats[key] = (n, h)
        if n % LOOP_REPEATS == 0:
            gripes.log(self, f"loop: the same {name} call {n} times with the same result", "auto")
            return LOOP_NUDGE.format(n=n, name=name)
        return ""

    async def _release_if_slow(self) -> None:
        """A subagent's tools still running after 2 s: the pool stops holding its card for it (quick tools keep it)."""
        await asyncio.sleep(2.0)
        await self.client.pool_release(self.seat, self.gate_session or self.session.path.stem)

    async def _run_tools(self, calls: list[dict], tail: str = "") -> None:
        # the model's order holds; a run of reads side by side goes together, so a read after a write sees the write
        groups: list[list[dict]] = []
        for tc in calls:
            if groups and self._can_overlap(tc) and all(self._can_overlap(g) for g in groups[-1]):
                groups[-1].append(tc)
            else:
                groups.append([tc])
        results: dict[int, Result] = {}

        async def go(tc: dict) -> None:
            name, args = qwenstyle.call(tc.get("function") or {})
            if not self._can_overlap(tc) or name == "job":
                results[id(tc)] = await self._run_one(tc)     # may ask the user, or waits by itself: no timer
                return
            job = self.jobs.start_task(name, name.upper(), self._run_one(tc))
            try:
                job.why = " ".join(str(json.loads(args or "{}").get("why") or self.tools.lead_why).split())[:160]
            except (ValueError, AttributeError):
                pass
            try:
                done = await self.jobs.wait(job, self.cfg.bg_after)
            except asyncio.CancelledError:
                await self.jobs.stop(job)
                raise
            if done or job._done.is_set():
                results[id(tc)] = cast(Result, job.result)
            else:
                job.notify = True
                results[id(tc)] = Result(
                    f"Still running after {self.cfg.bg_after} s, so it moved to the background as job {job.id}. "
                    "Its result comes back as a [jobs] note.", True, "BACKGROUND", name.upper())

        try:
            for g in groups:
                await asyncio.gather(*(go(tc) for tc in g)) if len(g) > 1 else await go(g[0])
        finally:
            # results go back in the model's order with its ids; a call that never finished is marked as such
            for tc in calls:
                res = results.get(id(tc))
                # `tail` (the plan reminder) goes on the end of the newest result only: append-only, the cache prefix holds
                if res and self.cfg.hide_secrets and self.seat.provider != "local":   # a cloud seat: secrets stay on this machine
                    res.text, hid = redact.hide(res.text)
                    res.text += redact.NOTE if hid else ""
                tmsg = {"role": "tool", "tool_call_id": tc.get("id", ""),
                        "content": (res.text + (tail if tc is calls[-1] else "")) if res else
                                   "Interrupted by the user before this finished."}
                if res and res.extra.get("images"):
                    tmsg["images"] = res.extra["images"]     # look: path + size here, the picture rides on the request
                self.session.add(tmsg)

    def ctx_guess(self) -> int:
        """Rough size of the chat in tokens (chars / 3 plus the system prompt): what the bar shows until a reply has
        reported the real one. Counting means dumping the whole chat to JSON, and the bar asks on every keystroke
        after a resume or a compact, so the count is kept until the chat changes (a new list, a new length or a new
        last message; the list itself is held so its identity can't be reused)."""
        msgs = self.session.messages
        last = msgs[-1] if msgs else None
        c = self._guess
        if c is None or c[0] is not msgs or c[1] != len(msgs) or c[2] is not last:
            c = self._guess = (msgs, len(msgs), last, tok(msgs) + 3000)
        return c[3]

    def _reply_wall(self, messages: list[dict], sysmsg: dict, tools: list[dict] | None = None) -> int:
        """max_tokens for one reply. Thinking and the answer share it, so it is big; it is only ever cut down so
        that prompt + reply fits the seat's context (with a margin) when both sizes are known. The tool definitions
        count too: a browser MCP server adds thousands of tokens of them, and leaving them out of the guess is what
        sent a 75K prompt with a 60K reply to a 131K seat."""
        wall = max(self.cfg.max_tokens, REPLY_TOKENS)
        n_ctx = self.stats.n_ctx
        if not n_ctx:
            return wall
        # The last request's real size already counts everything up to message ctx_msgs (tools and system prompt
        # too), so only the messages added since (a 20K-token grep, the user's new line) are guessed at, chars/3.
        # Guessing the whole chat instead put a 43K-token chat at 95K and clamped every reply to 1024 tokens
        # With no real size yet, the guess is the whole chat.
        st = self.stats
        if st.ctx_used and 0 < st.ctx_msgs <= len(messages):
            prompt = st.ctx_used + tok(messages[st.ctx_msgs:])
        else:
            guess = (len(json.dumps(messages, ensure_ascii=False)) + len(sysmsg["content"])
                     + len(json.dumps(tools or [], ensure_ascii=False))) // 3 + 3000
            prompt = max(st.ctx_used, guess)
        return max(1024, min(wall, n_ctx - prompt - 4096))

    def show_problems(self) -> None:
        """Show what code without a screen of its own queued (guide sync, session lock, model client, policy...)."""
        for why in (guides.take_sync_error(), *sessions_problems(), *problems.take()):
            if why:
                self.hooks.notice(why, "warn")

    def _bg_failed(self, kind: str, e: BaseException) -> None:
        """A helper that runs behind the turn (title, predict, recap, memory lines) failed: say so once, never raise."""
        if kind not in self._bg_down:
            self._bg_down.add(kind)
            try:
                self.hooks.notice(f"{kind} failed: {str(e) or type(e).__name__}", "warn")
            except Exception:
                pass

    def _bg_ok(self, kind: str) -> None:
        self._bg_down.discard(kind)

    def _system_text(self, see: bool, st_model: str = "") -> tuple[str, str]:
        """The system prompt, built ONCE per chat and then sent byte for byte. system_prompt() reads MEMORY.md
        and the project file from disk; built on every request, a memory line they accepted changed message 0 mid-chat and the card read the whole chat again
        (prefix.log  4:20 PM: first_change=0, +187 characters, twice). It is built again for a new or resumed
        chat and after a compact (the chat is read from the top then anyway), and when what it is made from changes
        for a real reason: another folder, a seat that sees or doesn't, another tool style. refresh_prompt() drops it."""
        # what the prompt says it is: the model the card reports. A request that doesn't know keeps the last one, so the
        # prompt only changes when the card really holds another model (it reads the chat from the top then anyway)
        model = usage.nice_model(str(st_model), "") if st_model else getattr(self, "_model_said", "")
        self._model_said = model
        key = (self.session.path, see, self.tool_style, str(self.cwd), tuple(self.tools.shell[:1]), str(self.cfg.memory_dir), model)
        if getattr(self, "_sys_for", None) != key:
            self._sys_for = key
            self._sys_text = system_parts(self.cfg.memory_dir, self.cwd, self.tools.shell, see, self.tool_style, model)
        else:
            guides.refresh_async()      # what system_prompt() kicks off on every build: keep the copy on disk fresh
            gripes.kick()               # for the NEXT chat, and send any gripe the core has not heard yet
        return self._sys_text

    def refresh_prompt(self) -> None:
        """The next request builds the system prompt from disk again (new chat, resume, compact)."""
        self._sys_for = None

    def payload(self, messages: list[dict], st_model: str) -> dict:
        see = self.seat.vision
        self.show_problems()
        fixed, here = self._system_text(see, st_model)
        here += "".join(f"\n\n{x}" for x in (ondemand.connected(self.tools.mcp), self.extra_prompt) if x)
        sysmsg = {"role": "system", "content": fixed + "\n\n" + here}   # its size, for the reply wall
        # Through the AUTOGOD pool: two system messages, the fixed one first, so the pool's pin on it fits a new chat
        # from any folder (prompt.HERE). Any other server gets ONE: some chat templates refuse a second system message.
        sysmsgs = ([{"role": "system", "content": fixed}, {"role": "system", "content": here}]
                   if through_pool(self.seat) else [sysmsg])
        schemas = [s for s in SCHEMAS if s["function"]["name"] not in self.tool_off] if self.tool_off else SCHEMAS
        if self.tools.mcp is not None and hasattr(self.tools.mcp, "beside_bash"):
            schemas = self.tools.mcp.beside_bash(schemas)
        tools = [*schemas, *([LOOK_SCHEMA] if see else []),
                 *([HOME_SCHEMA] if self.tools.home is not None and "home" not in self.tool_off else []),
                 *([MESSAGE_SCHEMA] if self.mail.on() and "message" not in self.tool_off else []),
                 *([USE_SCHEMA] if getattr(self.tools.mcp, "servers", None) else [])]
        if self.tool_style == "qwen":
            tools = qwenstyle.shape(tools)
        history = toolrepair.fill_orphans(messages)
        if self.seat.provider == "local":
            history = toolrepair.fill_thoughts(history)
        return {
            "model": st_model or self.seat_id,
            "messages": [*sysmsgs, *vision.wire(history, self.policy, self.cwd, see)],
            "tools": tools,
            "stream": True,
            "cache_prompt": True,
            "max_tokens": self._reply_wall(messages, sysmsg, tools),
            # thinking stays ON: this model's tool calling falls apart without it
            "chat_template_kwargs": {"enable_thinking": True},
            "stream_options": {"include_usage": True},
            "return_progress": True,       # llama.cpp: chunks with prompt_progress while the prompt is read (live line)
            # for the gate in front of the brain (llm.py turns this into headers, never sent in the body): whose
            # session, and turn / agent / side, so turns go first and the session is loaded back before its turn
            "_gate": {"session": self.gate_session or self.session.path.stem, "class": self.gate_class,
                      "incognito": self.incognito, "priority": self.gate_priority},
        }

    def aside(self, ask: str, answer: int, model: str) -> dict:
        """The request for a helper about this very chat: the chat as it is plus one ask, built by payload() and sent
        with NOTHING that touches the cached prefix changed (thinking stays on, the tool list stays, no tool_choice:
        learn.py found that one breaks Strata's cache too). Only max_tokens differs: `answer` tokens plus SIDE_THINK."""
        body = self.payload([*self.session.messages, {"role": "user", "content": ask}], model)
        body["max_tokens"] = answer + SIDE_THINK
        return body

    async def _name_session(self) -> None:
        """After a new conversation's first answer: one quick request for a 3-4 word title. It used to go
        before the first answer and cost ~4 s of the first word. Sent as the chat's own
        request, not a side one: the pool refuses a side request on a hot chat (409 side_on_hot_chat, it would wipe
        the chat's state). Built by aside(): the same payload(), thinking on, no tool_choice "none" (either one
        re-renders the prompt and breaks the cache), so it reads only the title ask and the next turn still reuses
        the whole chat. Any trouble: say nothing, the conversation list keeps the first-message title."""
        if not await self.side_ready("title"):     # an idle seat; as the chat's own request the pool loads it back
            return
        try:
            st = self.client.state.get(self.seat_id) or SeatState()
            body = self.aside(TITLE_PROMPT, 16, st.model)
            text, _ = await asyncio.wait_for(self.client.complete(self.seat, body), TITLE_TIMEOUT)
            title = clean_title(text)
        except Exception as e:
            self._bg_failed("naming the chat", e)
            return
        self._bg_ok("naming the chat")
        if title:
            self.session.set_title(title)
            if hasattr(self.hooks, "titled"):
                self.hooks.titled(title)

    async def bg_ready(self) -> SeatState | None:
        """Seat check for background completions (predict, recap, memory suggestions, welcome).
        Never wakes a seat with may_wake: false unless wake_ok was granted this run (H1-02, H1-03).
        If load state is unknown or the seat may not wake, probes first to ensure it has not slept.
        A Claude or Codex seat: None, always. The helpers are a local-only feature; on a cloud seat they just don't
        happen."""
        try:
            seat = self.seat
        except Exception as e:
            self._bg_failed("finding the seat for a background request", e)
            return None
        if seat.provider != "local":
            return None
        st = self.client.state.get(seat.id)
        fresh = st and st.up and (time.time() - st.checked) < 30
        if not fresh or (not seat.may_wake and seat.id not in self.wake_ok):
            st = await self.client.probe(seat)
        if not st or not st.up or st.asleep:
            return None
        return st

    async def side_ready(self, kind: str = "side") -> SeatState | None:
        """bg_ready plus "is it free": the gate every side request goes through. None means skip, which looks exactly
        like a timeout used to (nothing shown, no error). kind:
          side     predict, recap, memory suggestions: this session must be the warm one on the seat, or the request
                   would start a full re-read (and push out whoever is live).
          title    after a new chat's first answer, sent as the chat's own request: only when the seat is idle.
          welcome  its own unrelated conversation: idle AND nobody has finished a request in QUIET_SECS.
        Always: skip when another client has the seat (client.busy). Seats with Strata's /metrics also say what is
        live ("live.state") and what finished last ("requests", newest first); seats without it get busy() only."""
        st = await self.bg_ready()
        if not st:
            return None
        seat = self.seat
        if await self.client.busy(seat):
            return None
        m = await self.client.metrics(seat)
        if m is None:     # no metrics on this seat: busy() was the whole check. A Strata seat that didn't answer in
            return None if seat.id in self.client.strata else st     # time is too loaded to tell: skip
        live = m.get("live") or {}
        if str(live.get("state") or "idle") != "idle" or _num(live.get("queued")) > 0:
            return None
        last = next((r for r in m.get("requests") or [] if isinstance(r, dict)), None)
        if kind == "title":
            return st
        if kind == "welcome":
            return st if not last or time.time() - _num(last.get("time")) >= QUIET_SECS else None
        if not last:
            return None                                # the engine restarted: nothing of ours is held
        # Strata's prompt_tokens / prompt_total: take the bigger, the slack covers the few tokens between them
        got = max(_num(last.get("prompt_tokens")), _num(last.get("prompt_total")))
        return st if any(n and abs(got - n) <= WARM_SLACK for n in self.recent_prompts) else None

    def behind(self, body: dict) -> dict:
        """A helper about this very chat (tl;dr + guess, recap, memory lines, the learning review): sent as the chat's
        own request at the back of its card's line (agent class, low), saved like any request. Never side class: the
        pool refuses a side request for a chat that is hot on a card, and side_ready only sends when this chat IS the
        hot one, so as a side request every one of them was refused or skipped. No clock either:
        their next key cancels it."""
        if isinstance(body.get("_gate"), dict):
            body["_gate"] = {**body["_gate"], "class": "agent", "priority": "low"}
        return body

    def one_shot(self, body: dict) -> dict:
        """A side request nothing will continue (tl;dr, recap, memory, welcome; NOT the title, whose prefix the real
        reply reuses). On Strata it saves no checkpoints and keeps no session, so it can't rotate a live conversation's
        checkpoints out of the engine's 6 slots. Only for seats known to be Strata: another OpenAI-style server
        might refuse a field it doesn't know."""
        if self.seat.id in self.client.strata:
            body["strata_checkpoint"] = False
        if isinstance(body.get("_gate"), dict):
            body["_gate"] = {**body["_gate"], "class": "side"}   # the gate skips it unless the brain is free
        return body

    async def predict(self, wait: float = 0) -> str | None:
        """The turn just ended with a final reply. Ask for a guess at what the user types next (no tl;dr: ). Same payload() as every other request, so the cached prefix is reused
        (built by aside(), thinking stays on). No stats are taken (the stats are the real turns') and the session is not touched. Never
        wakes a seat: if it is not UP, say nothing. wait: seconds to keep asking while the seat is busy (the new
        chat's title runs right after its first reply). Cancelling this task closes the connection, so the GPU is
        free for the user's real message. Any trouble: None."""
        st = await self.side_ready()
        end = time.monotonic() + wait
        while not st and time.monotonic() < end:
            await asyncio.sleep(1)
            st = await self.side_ready()
        if not st:
            return None
        try:
            body = self.aside(PREDICT_PROMPT, 100, st.model)
            text, _ = await self.client.complete(self.seat, self.behind(body))
        except Exception as e:   # CancelledError is not an Exception: a cancel still gets through
            self._bg_failed("the next-message guess", e)
            return None
        self._bg_ok("the next-message guess")
        return parse_prediction(text)[1] or None

    async def recap(self) -> list[str] | None:
        """The user has been away a while. Ask for 2-3 short lines on where we left off. Same payload() as every
        other request (aside(): system prompt, tools and template settings byte-identical, the conversation is the shared
        prefix), no stats, and the session is not touched: the answer is never fed back into the history.
        Never wakes a seat: if it is not UP, say nothing. Cancelling this task closes the connection. Any trouble:
        None."""
        st = await self.side_ready()
        if not st:
            return None
        try:
            body = self.aside(RECAP_PROMPT, 160, st.model)
            text, _ = await self.client.complete(self.seat, self.behind(body))
        except Exception as e:   # CancelledError is not an Exception: a cancel still gets through
            self._bg_failed("the recap", e)
            return None
        self._bg_ok("the recap")
        return parse_recap(text) or None

    async def memory_suggest(self) -> list[str] | None:
        """After a conversation with real work in it: ask for up to 3 lines worth keeping in MEMORY.md. Same
        pattern as predict(): aside() so the cached prefix is reused, no stats, session
        untouched, never wakes a seat. Cancelling closes the connection. Nothing is written here. Any trouble: None."""
        if self.incognito:       # nothing from an incognito chat is offered for memory
            return None
        st = await self.side_ready()
        if not st:
            return None
        try:
            body = self.aside(MEMORY_PROMPT, 120, st.model)
            text, _ = await self.client.complete(self.seat, self.behind(body))
        except Exception as e:   # CancelledError is not an Exception: a cancel still gets through
            self._bg_failed("the memory suggestions", e)
            return None
        self._bg_ok("the memory suggestions")
        return parse_memory(text) or None

    async def _step(self, tool_choice: str = "") -> dict:
        self.hooks.step_start()
        st = self.client.state.get(self.seat_id) or SeatState()
        body = self.payload(self.session.messages, st.model)
        if tool_choice:
            body["tool_choice"] = tool_choice
        # the prefix log's hashing and its state file run beside the request, not in front of it: started here, waited
        # for once the answer is in
        trace = self._trace_task = asyncio.ensure_future(self._trace_prefix(
            {"tools": body["tools"], "messages": list(body["messages"])}, self.stats.ctx_used, self._trace_task))
        timeline.mark("turn", "request built", self)
        text, reasoning = [], []
        calls: dict[int, _ToolDelta] = {}
        t0 = time.perf_counter()
        first = None
        t_last = t0                          # when the last chunk came: the end of the write, for its speed
        final: dict = {}
        self.last_finish = ""
        self._cut = set()
        tokens0 = self.live_tokens
        gpu_wait = getattr(self.hooks, "gpu_wait", None)
        if gpu_wait:
            await gpu_wait(self.seat)         # a game is running and this seat is this PC's GPU: wait it out
        seat_busy = getattr(self.hooks, "seat_busy", None)
        if seat_busy and await self.client.busy(self.seat):
            seat_busy(self.seat.label)        # another client has the seat: ours queues behind it (sent anyway)
        seat_queue = getattr(self.hooks, "seat_queue", None)
        ss, msgs = self.stats, self.session.messages
        known = bool(ss.ctx_used) and 0 < ss.ctx_msgs <= len(msgs)     # the last reply's size covers msgs[:ctx_msgs]
        need = tok(msgs[ss.ctx_msgs:] if known else msgs) + (0 if known else 3000)
        anchor: list = []                     # the last real prompt_progress: [(when, read, to read)]; the line guesses on from it
        hook, high = getattr(self.hooks, "reading", None), [0]

        def reading(done: int, total: int) -> None:
            """The read line only moves forward: a guess that ran ahead is not pulled back by the next real count."""
            high[0] = max(high[0], done)
            if hook:
                hook(min(high[0], total), total)
        line = asyncio.create_task(self._watch_line(seat_queue, reading if hook else None, need, anchor)) \
            if seat_queue else None
        timeline.mark("turn", "sent", self)
        try:
            async for ch in self._chunks(body):
                t_last = time.perf_counter()
                timeline.mark("turn", "line done", self)    # the pool opens the answer once a card is ours
                if "prompt_progress" in ch:       # still reading the prompt: no words yet, only how far it is
                    timeline.mark("turn", "reading prompt", self)
                    rp = read_progress(ch)
                    if rp and (not anchor or anchor[0][1:] != rp):    # Strata repeats the same count every 10 s
                        anchor[:] = [(time.monotonic(), *rp)]
                        reading(*rp)
                    continue
                # Strata's first chunk (role only) comes at once, before the read: only real words end the line
                if line is not None and any(c.get("finish_reason") or any((c.get("delta") or {}).get(k) for k in
                                            ("reasoning_content", "reasoning", "content", "tool_calls")) for c in ch.get("choices") or []):
                    line.cancel()             # the answer started: the place in line is over
                    line = None
                for c in ch.get("choices") or []:
                    d = c.get("delta") or {}
                    if c.get("finish_reason"):
                        self.last_finish = c["finish_reason"]
                    # Thinking is reasoning_content on llama.cpp, but reasoning on Ollama and vLLM: read either, or an
                    # Ollama chat showed nothing at all while the model thought (first-run test).
                    r, t, tcs = d.get("reasoning_content") or d.get("reasoning"), d.get("content"), d.get("tool_calls")
                    if (r or t or tcs) and first is None:
                        first = time.perf_counter() - t0
                        timeline.mark("turn", "first token", self)
                    if r or t or tcs:
                        self.live_tokens += 1      # about one token per chunk: the live line's count (exact once the step ends)
                    if r:
                        reasoning.append(r)
                        self.hooks.reasoning(r)
                    if t:
                        text.append(t)
                        self.hooks.text(t)
                    if tcs and hasattr(self.hooks, "calling"):
                        self.hooks.calling()       # they are writing a tool call: no text, but not idle either
                    for tc in tcs or []:
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": []})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        f = tc.get("function") or {}
                        if f.get("name"):
                            slot["name"] += f["name"]
                        if f.get("arguments"):
                            slot["args"].append(f["arguments"])
                if ch.get("timings") or ch.get("usage"):
                    final = ch
        except (asyncio.CancelledError, Exception):
            # a stop (esc), or a stream that died part-way (the server's own error, a dropped line, no bytes for too
            # long): the words they already saw stay in the chat, marked, so the next message picks up from them. An
            # error used to drop them: they were on the screen and nowhere in the conversation.
            if line is not None:
                line.cancel()
            if text or reasoning:
                imsg: dict[str, Any] = {"role": "assistant", "content": "".join(text) + "\n[interrupted]",
                        "reasoning_content": "".join(reasoning)}
                self.session.add(imsg)
                self.hooks.step_end(imsg)
            raise
        finally:
            if line is not None:
                line.cancel()
        await trace                    # never raises; a cancelled step leaves it to finish by itself
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(text), "reasoning_content": "".join(reasoning)}
        if not calls and "<" in msg["content"]:       # calls printed as text become real ones (known tool names only)
            msg["content"], printed = toolrepair.text_calls(msg["content"], body["tools"])
            calls = {i: {"id": "", "name": c["name"], "args": [json.dumps(c["args"], ensure_ascii=False)]}
                     for i, c in enumerate(printed)}
        if calls:                 # a call with no id of its own (printed as text, or a server that sends none) gets one
            stem = secrets.token_hex(4)       # no other round has: a repeated id used to lose the later round's result
            msg["tool_calls"] = [
                {"id": s["id"] or f"call_{stem}_{i}", "type": "function",
                 "function": {"name": s["name"], "arguments": toolrepair.clean_args("".join(s["args"]))}}
                for i, s in sorted(calls.items())]
            if self.last_finish == "length":      # the token wall fell inside a call: what arrived of its arguments is
                # not JSON. clean_args closes it so the chat stays valid, which also made it runnable: a write saved
                # half a file, a command ran half a line. Such a call is answered, never run (_run_one).
                self._cut = {tc["id"] for tc, (_, s) in zip(msg["tool_calls"], sorted(calls.items()))
                             if not _is_json("".join(s["args"]))}
        self.session.add(msg)
        self._take_stats(final, first, t_last - t0)
        exact = int(((final.get("timings") or {}).get("predicted_n")) or ((final.get("usage") or {}).get("completion_tokens")) or 0)
        if exact:
            self.live_tokens = tokens0 + exact
        self.hooks.step_end(msg)
        return msg

    LINE_FIRST_S = 0.8     # a turn that starts within this long never shows a place in line (no flicker)
    LINE_EVERY_S = 1.0
    READ_EVERY_S = 0.25    # the read guess moves this often (the gate is still asked once a second)

    async def _watch_line(self, seat_queue, reading=None, need: int = 0, anchor: list | None = None) -> None:
        """While this turn waits for its first word: ask the gate where it is about once a second and hand the
        status line its text (queue_text). Once a pool card is reading the prompt and that card's read speed is
        known, the reading hook gets a guessed "read of need" instead (READ_TPS), carried on from the last real
        prompt_progress in `anchor` when there is one (Strata sends one per 8192 tokens), held under 100% until the
        first word. A card this process has not measured yet guesses on the speed the pool sends (read_tps). Stops by
        itself when the seat has no gate; cancelled when the answer starts."""
        await asyncio.sleep(self.LINE_FIRST_S)
        sid = self.session.path.stem
        t_read, w, asked, t_wait = None, None, 0.0, 0.0
        while True:
            if w is None or time.monotonic() - asked >= self.LINE_EVERY_S:
                w, asked = await self.client.gate_where(self.seat, sid), time.monotonic()
                if w is None:
                    return
                state = "waiting in line" if w.get("state") == "waiting" else {
                    "loading": "card loading", "answering": "card reading"}.get(str(w.get("phase")), "")
                if state:                     # first seen at a poll: as fine as LINE_FIRST_S / LINE_EVERY_S
                    timeline.mark("turn", state, self)
            if w.get("state") == "waiting":
                t_wait = t_wait or time.monotonic()
                if time.monotonic() - t_wait > gripes.SLOW_WAIT_S and not self.trail.waited:
                    self.trail.waited = True
                    gripes.log(self, f"waited over {int(gripes.SLOW_WAIT_S)} s in the pool's line ({queue_text(w)})", "auto")
            else:
                t_wait, self.trail.waited = 0.0, False
            tps = READ_TPS.get(str(w.get("card") or ""), 0.0) or float(w.get("read_tps") or 0)
            if reading and tps and w.get("state") == "running" and w.get("phase") == "answering" \
                    and (anchor or need >= READ_RATE_MIN):
                t_read = t_read if t_read is not None else time.monotonic()
                t0, done, total = anchor[0] if anchor else (t_read, 0, need)
                reading(min(total * 99 // 100, done + int((time.monotonic() - t0) * tps)), total)
                await asyncio.sleep(self.READ_EVERY_S)
                continue
            elif anchor:
                pass                          # real progress is on the line and there is no speed to guess on with
            else:
                text = queue_text(w)
                if text:
                    seat_queue(text)
            await asyncio.sleep(self.LINE_EVERY_S)

    async def _trace_prefix(self, body: dict, prev_ctx: int | None = None, after: asyncio.Future | None = None) -> None:
        """One line in ~/.autogod/logs/prefix.log per real request: where it first differs from this session's last
        one (prefixlog.py says why). Lengths and hashes only, never content. Never stops a turn. _step runs it as a
        task beside the request: `body` is its own copy of the two lists that are hashed, prev_ctx the size as it was
        when the request was built, and `after` the task of the step before (cut short by Esc, it may still be
        writing), so the lines stay in order."""
        if self.incognito:
            return
        sid = self.session.path.stem
        try:
            if after is not None and not after.done():
                await asyncio.wait({after})
            fp = await asyncio.to_thread(
                prefixlog.record, sid, body, self.prefix_state, self.stats.ctx_used if prev_ctx is None else prev_ctx)
            if self.session.path.stem == sid:      # a new chat was opened while this was writing: not its state
                self.prefix_state = fp
        except Exception as e:
            self._bg_failed("the prefix log", e)

    async def _chunks(self, body: dict) -> AsyncIterator[dict]:
        """client.stream, but a request that fails before anything came back is mended and sent again instead of
        ending the whole turn (one 400 killed a 55-minute run on). Once chunks have arrived an error
        still raises: resending then would repeat what was already shown."""
        tries = 0
        while True:
            got = False
            try:
                async for ch in self.client.stream(self.seat, body):
                    if not got:
                        self.show_problems()       # a failover to the fallback address shows before the answer does
                    got = True
                    yield ch
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if got:
                    raise
                fixed = await self._recover(e, body, tries)
                if fixed is None:
                    raise
                body, tries = fixed, tries + 1

    async def _recover(self, e: Exception, body: dict, tries: int) -> dict | None:
        """What to send after a request failed with nothing back, or None to give up (the error then reaches the
        screen as before). Too big for the context: resend with the reply room the server names (Strata says "at
        most N"), or squash the chat and rebuild when there is no room worth having (llama.cpp names no number).
        A brief server or network fault: wait a few seconds and send the same thing again, twice at most."""
        msg = str(e)
        if is_overflow(msg):
            if tries >= 3:
                return None
            s = self.stats
            prompt, window = overflow_numbers(msg)
            if prompt:
                s.ctx_used = prompt                  # the real size: the next guess starts from it
                s.ctx_msgs = len(self.session.messages)
            if not s.n_ctx and window:
                s.n_ctx = window
            m = re.search(r"at most (\d+)", msg)
            room = int(m.group(1)) - 512 if m else 0
            if room >= MIN_REPLY_ROOM and room < int(body.get("max_tokens") or 0):
                self.hooks.notice(f"That request was too big for the model's context, so it went again with "
                                  f"room for a {room:,}-token reply.")
                return {**body, "max_tokens": room}
            if not s.n_ctx:
                return None
            before = self.compacts
            await self._auto_compact(force=True, tighter=tries)      # each try keeps half as much as the one before
            if self.compacts == before:
                return None                          # nothing could be squashed or trimmed: the error stands
            st = self.client.state.get(self.seat_id) or SeatState()
            new = self.payload(self.session.messages, st.model)
            if tok(new.get("messages") or []) >= tok(body.get("messages") or []):
                # This try kept as much as the request that just failed (the chat is at its keep floor: the minimum
                # number of rounds, cut to MIN_CAP). Sending it again would only get the same 400 back. Request
                # against request: the chat alone is always smaller than a request, which carries the system
                # prompt too, so measured that way this never stopped anything.
                return None
            s.ctx_used = self.ctx_guess()
            s.ctx_msgs = len(self.session.messages)
            if "tool_choice" in body:
                new["tool_choice"] = body["tool_choice"]
            return new
        if tries < 2 and (msg.startswith(RETRY_HTTP) or type(e).__name__ in RETRY_ERRORS):
            wait = 3 * (tries + 1)
            self.hooks.notice(f"The model server stumbled ({msg[:80] or type(e).__name__}); trying again in "
                              f"{wait} s.", "warn")
            await asyncio.sleep(wait)
            return body
        return None

    def _usage_timings(self, us: dict, first: float | None, total: float | None) -> dict:
        """OpenAI usage as llama.cpp timings, or {} (and a warning naming what came) when it lacks what that needs:
        a usage with no prompt_tokens used to zero the context figure, which turned off the 80% auto compact."""
        prompt, out = us.get("prompt_tokens"), us.get("completion_tokens")
        cached = (us.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        if not (isinstance(prompt, int) and isinstance(out, int) and isinstance(cached, int) and 0 <= cached <= prompt):
            problems.warn(f"{self.seat.label} sent token usage AUTOGOD can't read ({json.dumps(us)[:200]}): the "
                          "context figure falls back to total_tokens and the speed figures stay empty.",
                          f"usage {self.seat.label}")
            return {}
        tm = {"cache_n": cached, "prompt_n": prompt - cached, "predicted_n": out}
        if first is not None and total is not None and total > first and out > 1:
            tm["predicted_ms"] = (total - first) * 1000
            tm["predicted_per_second"] = (out - 1) / (total - first)    # the first token came at `first`, not after it
        return tm

    def _take_stats(self, final: dict, first: float | None, total: float | None = None) -> None:
        s = self.stats
        tm, us = final.get("timings") or {}, final.get("usage") or {}
        if not tm and us:
            # Strata's official build (saturn, GAMEBOX Qwen4) sends only OpenAI usage, no timings: every figure read 0
            # and
            # the reused tokens counted as read. Map usage onto timings: cached_tokens is the reuse, the rest
            # was read. Write speed is timed here (first token to the last chunk); read speed is left out, since the
            # first token also waits on the pool's line.
            tm = self._usage_timings(us, first, total)
        s.requests += 1
        if first is not None:
            s.first_token_s = first
            s.first_tokens.append(first)
        if tm:
            s.read_tps = float(tm.get("prompt_per_second") or 0)
            card = self.client.cards.get(self.session.path.stem, "") if hasattr(self.client, "cards") else ""
            if card and s.read_tps and int(tm.get("prompt_n") or 0) >= READ_RATE_MIN:
                READ_TPS[card] = s.read_tps
            s.write_tps = float(tm.get("predicted_per_second") or 0)
            s.prompt_n += int(tm.get("prompt_n") or 0)
            s.prompt_ms += float(tm.get("prompt_ms") or 0)
            s.cached_n += int(tm.get("cache_n") or 0)
            s.pred_n += int(tm.get("predicted_n") or 0)
            s.pred_ms += float(tm.get("predicted_ms") or 0)
            s.ctx_used = int(tm.get("cache_n") or 0) + int(tm.get("prompt_n") or 0) + int(tm.get("predicted_n") or 0)
        elif us:
            s.ctx_used = int(us.get("total_tokens") or 0)
            s.pred_n += int(us.get("completion_tokens") or 0)
            s.prompt_n += int(us.get("prompt_tokens") or 0)
        s.ctx_msgs = len(self.session.messages)
        if tm:                                            # HOME's token graphs (usage.py)
            usage.add(self.seat.label, s.model, int(tm.get("prompt_n") or 0), int(tm.get("cache_n") or 0),
                      int(tm.get("predicted_n") or 0))
        elif us:
            usage.add(self.seat.label, s.model, int(us.get("prompt_tokens") or 0), 0,
                      int(us.get("completion_tokens") or 0))
        # the whole prompt this request had (reused + read) and that plus the reply: what the seat's /metrics shows
        # for it, or for a side request on top of it. The last few, since the newest one may not be listed yet.
        prompt = int(tm.get("cache_n") or 0) + int(tm.get("prompt_n") or 0) if tm else int(us.get("prompt_tokens") or 0)
        if prompt:
            self.recent_prompts = [*self.recent_prompts, prompt, s.ctx_used][-8:]
        if timeline.is_open("turn", self):                # the first model call of the turn: its record is done
            card = self.client.cards.get(self.session.path.stem, "") if hasattr(self.client, "cards") else ""
            timeline.mark("turn", "reply done", self)
            timeline.fact("turn", self, seat=self.seat.label, card=card, prompt_tokens=prompt or None,
                          read_new=int(tm.get("prompt_n") or 0) if tm else None,
                          reused=int(tm.get("cache_n") or 0) if tm else None,
                          read_s=round(float(tm["prompt_ms"]) / 1000, 2) if "prompt_ms" in tm else None,
                          read_tps=round(s.read_tps) if "prompt_per_second" in tm else None,
                          write_tps=round(s.write_tps) if "predicted_per_second" in tm else None)
            timeline.finish("turn", self)
        self.hooks.stats(s)

    def _maybe_warn(self) -> None:
        s = self.stats
        if self.cfg.auto_compact > 0 and not self.compact_stuck and self.seat.provider == "local":
            return                 # the next request compacts by itself; the warning is for when it can't
        if s.n_ctx and s.ctx_used / s.n_ctx >= self.cfg.context_warn:
            if not self.warned:
                self.warned = True
                hint = (" /compact squashes the older turns into a summary." if self.seat.provider == "local"
                        else "")       # our /compact can't shrink the context a Claude/Codex CLI holds
                self.hooks.notice(f"Context is {s.ctx_used * 100 // s.n_ctx}% full.{hint}", "warn")
        else:
            self.warned = False

    # -- commands ------------------------------------------------------------------------------
    def new_session(self, incognito: bool = False, doctor: bool = False) -> None:
        """A fresh chat. incognito: kept in memory only (no file, not listed); the old incognito chat is dropped."""
        old = self.session if self.session.incognito else None
        if old is not None:
            self.forget_incognito(old)
        def swap() -> None:
            self.session = Session.new(self.cwd, self.seat_id, incognito, doctor)
            self.git_base = git_head(self.cwd)
        self._reset_for_new_session(swap)

    def _reset_for_new_session(self, swap: Callable[[], None]) -> None:
        """What a new or resumed chat shares: stop the jobs and clear the queues, then `swap` puts the new session in
        (it runs at the same point in the order as before), then the per-chat state starts over."""
        self.jobs.stop_all()
        self.agents.reset()          # the old chat's subagents: stopped with its jobs, and off the list
        self.events.clear()
        self.inbox.clear()
        from .engines.claude import close_live
        close_live(self.session.path.stem)     # the old chat's live claude process, if it had one
        swap()
        self.jobs.log_dir = self.jobs_dir()
        self._snaps()
        self.tools.allowed.clear()
        self.tools.typed = []      # another chat's words are no yes in this one
        # the plan on the scoreboard belongs to the chat that made it. Left behind, the next chat got
        # "[plan] Your plan still has open steps" about a plan it never made.
        # (A resumed chat's own plan comes back with its history: ui/transcript.py.)
        self.tools.todos = []
        self.stats.ctx_used = 0
        self.stats.cost_usd = 0.0
        self.compact_mark = 0
        self.recent_prompts = []   # another chat: not warm until its first reply says so
        self.prefix_state = None
        self.refresh_prompt()      # and its system prompt is read from disk afresh
        self.warned = False
        self.hooks.stats(self.stats)

    def forget_incognito(self, sess: Session | None = None) -> list:
        """Drop an incognito chat for good: its messages, and (best effort) the pool's RAM copy. The UI calls this on
        close for the chat in front; new_session and resume call it for the one they replace."""
        sess = sess or self.session
        if not sess.incognito:
            return []
        sids = [sess.path.stem, *(s.sid for s in self.agents.subs.values())]
        sess.messages, sess.summaries, sess.recaps, sess.title = [], [], [], ""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return []                    # no loop (the window is gone): the pool's own idle cleanup is the fallback
        return [loop.create_task(self.client.gate_forget(self.seat, sid)) for sid in sids]

    def resume(self, path: Path) -> None:
        from . import sessions
        if not sessions.visible(path):
            raise PermissionError("Cannot open that conversation.")
        if self.session.incognito:
            self.forget_incognito()
        def swap() -> None:
            self.session = Session.load(path)
            if self.session.skipped:
                self.hooks.notice(f"{self.session.skipped} unreadable lines skipped in {path.name}", "warn")
        self._reset_for_new_session(swap)

    def _keep_cap(self, tighter: int = 0) -> int:
        """The most tokens a compact leaves word for word: KEEP_FRAC of the window (halved per `tighter`), 0 = window unknown."""
        n = self.stats.n_ctx
        return (int(n * KEEP_FRAC) >> tighter) if n else 0

    def rewound(self) -> None:
        """The chat was cut back (/rewind): the last reply's size no longer describes it, so the size is a guess again
        until the next reply counts it, as after a compact. Left stale, a rewind out of a nearly full chat kept the
        old percentage on the meter and squashed the short chat on the next message."""
        self.stats.ctx_used = 0
        self.compact_mark = 0
        self.compact_stuck = False

    def _used_now(self) -> int:
        """The chat's size in tokens now: the last reply's real count plus a guess at what was added since (a 20K-token
        grep result), so a request that would not fit is caught before it is sent."""
        s, msgs = self.stats, self.session.messages
        if s.ctx_used and 0 < s.ctx_msgs <= len(msgs):
            return s.ctx_used + tok(msgs[s.ctx_msgs:])
        return s.ctx_used

    async def compact(self) -> str:
        msgs = self.session.messages
        hard = self._keep_cap()
        cut = _cut_turns(msgs, max(1, self.cfg.compact_keep_turns), min(self.cfg.compact_keep_tokens, hard or 10**9), hard)
        if cut is None:
            return "Nothing to compact yet."
        cut, kept = cut[0], cut[1]
        before = self.stats.ctx_used
        if not await self._squash(cut):
            return "The model returned an empty summary; nothing changed."
        m0, rest = self.session.messages[0], self.session.messages[1:]
        n_kept = sum(1 for m in rest if _is_real_user_turn(m))
        return (f"Compacted {cut} older messages into a {_k(tok(m0))} summary; kept the last "
                f"{n_kept} turns ({_k(tok(rest))}) word for word." + (
                    f" Context was {before:,} tokens; the next reply shows the new size." if before else ""))

    def _notes_without_model(self, head: list[dict], lead: str = "") -> str:
        """What is known when the model could not write notes (the chat was too big even for the summary request): the
        first request word for word, cut, and the newest one. The tool ledger goes under it."""
        first = head[0] if head else {}
        c = str(first.get("content") or "")
        if c.startswith(SUMMARY_HEAD):
            keep = [cut_text(_prose(c[len(SUMMARY_HEAD):]), 3000)]
        else:
            asks = [str(m.get("content") or "") for m in head if _is_real_user_turn(m)]
            keep = ["First request: " + cut_text(asks[0], 1500)] if asks else []
            if len(asks) > 1:
                keep.append("Newest request in the part that was cut: " + cut_text(asks[-1], 1500))
        return ((lead or "The chat grew too big for the model to write notes on, so the older steps were cut. This is all "
                 "that is left of them:") + "\n" + "\n".join(keep))

    async def _squash(self, cut: int, task: dict | None = None, cap: int | None = None) -> bool:
        """Replace messages[:cut] with one summary message. task = their message for a turn still in progress, kept word
        for word right after the summary (it is inside the part being summarised). What stays word for word after the
        summary is cut down to `cap` tokens (default KEEP_FRAC of the window): the start and end of an over-big message
        stay, the middle goes. False when the summary came back empty and nothing changed.

        The request normally is the WHOLE chat plus the prompt, an extension of what the card holds: cutting the chat
        short (messages[:cut] + prompt) is not, and a card cannot rewind (a parked chat restored on another card re-read
        all of it: 60 s+ on the main brain). The prompt says where the notes stop; the part after the cut stays word for word.
        When that does not fit the window (the chat is near full, so the request is too), or the server says it did not,
        only the part being squashed is sent, cut down to fit and cut harder each time the server says no (never the
        same request twice). If every try fails, notes are made without the model so the chat keeps working."""
        msgs = self.session.messages
        st = await self.ready()
        head, tail = msgs[:cut], msgs[cut:]
        n_ctx = self.stats.n_ctx
        if tail and _is_real_user_turn(tail[0]):
            stop = ("Write the notes only for what came before the user message that begins " + json.dumps(str(tail[0]["content"])[:80])
                    + ". That message and everything after it stay in the chat word for word, so do not repeat them.")
        else:
            stop = (f"Write the notes only for what came before the last {sum(1 for m in tail if m.get('role') == 'assistant')} "
                    "assistant steps. Those steps stay in the chat word for word, so do not repeat them.")
        whole_ask = {"role": "user", "content": COMPACT_PROMPT + "\n\n" + stop}
        head_ask = {"role": "user", "content": COMPACT_PROMPT + "\n\nWrite the notes for everything above."}
        reply = self.cfg.compact_max_tokens

        def build(ask_msgs: list[dict], ask: dict, no_tools: bool = False) -> dict:
            body = self.payload(ask_msgs + [ask], st.model)
            # Not a normal turn: no tool calls, the same answer every time, its own reply budget. The tool list stays as
            # payload() built it, and so does chat_template_kwargs: enable_thinking=False re-renders the whole prompt
            # and the card re-reads the entire chat (measured on the pool : cache_n 0 with it, 99% without).
            # tool_choice "none" costs the same thing for a different reason: the engine leaves the tool block out of
            # the prompt, so the request no longer starts like the chat the card holds and the whole chat is read over
            # (measured , compact torture case T: cache_n 0 and 100-110 s at 85-95K, against 31.6 s with 99%
            # reused on a 30K chat). So the notes are asked for in the prompt, and tool_choice is only sent when the
            # model answered with a tool call anyway. Temperature and max_tokens do not touch the cached prefix.
            # max_tokens is the summary's own budget, not the normal reply wall: that one is cut to what is left of the
            # window and, on a 90% full chat, is a couple of thousand tokens that thinking alone eats (measured :
            # 1830 allowed, empty notes). The size check below already leaves room for compact_max_tokens.
            body.update(temperature=0, max_tokens=self.cfg.compact_max_tokens)
            if no_tools:
                body["tool_choice"] = "none"
            # the chat's own class and id (turn, or agent for a subagent), never "side": the pool keeps the chat's state as
            # its owner's, and refuses a side request under the id of a hot chat (it would wipe that state)
            body["_gate"] = {**body.get("_gate", {}), "class": self.gate_class}
            return body

        first = build(msgs, whole_ask)
        overhead = 3000 + tok(first.get("tools") or [])      # the system prompt and the tool list
        s = self.stats
        known = bool(s.ctx_used) and 0 < s.ctx_msgs <= len(msgs)
        size = (s.ctx_used + tok(msgs[s.ctx_msgs:]) if known else tok(msgs) + overhead) + tok(whole_ask)
        room = n_ctx - reply - COMPACT_MARGIN if n_ctx else 0           # what the whole request may hold
        target = None                  # None: the whole chat, as is. A number: the squashed part only, cut to this many tokens
        if room and size > room:
            target = max(room - overhead - tok(head_ask), 500)
        summary, done, sent = "", False, None
        for attempt in range(COMPACT_TRIES):
            if target is None:
                ask_msgs, ask, body = msgs, whole_ask, first
            else:
                ask_msgs = fit(head, target, protect_first=True)
                ask, body = head_ask, build(ask_msgs, head_ask)
            now = tok(ask_msgs)
            if sent is not None and now >= sent:
                break                  # nothing smaller left to send: the same request would only get the same answer
            sent = now
            try:
                summary, _r = await self.client.complete(self.seat, body)
                done = True
                if _r.get("finish_reason") == "tool_calls":
                    # It answered with a tool call instead of notes. Only now is the re-read tool_choice "none" costs
                    # worth paying: the messages are the same, so what comes back is the notes the prompt asked for.
                    try:
                        forced, _r3 = await self.client.complete(self.seat, build(ask_msgs, ask, no_tools=True))
                        if _strip_think(forced).strip():
                            summary, _r = forced, _r3
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        self.hooks.notice(f"The retry that asked for the notes without tools failed ({e}), so this "
                                          "compact carries the ledger and the parts kept word for word.", "warn")
                if _r.get("finish_reason") == "length" or not _strip_think(summary).strip():
                    # thinking (or the notes) ran out of budget: once more with a bigger one. The prompt is the same, so
                    # the card reuses its cache and only the writing is done again.
                    seen = int(((_r.get("timings") or {}).get("cache_n") or 0) + ((_r.get("timings") or {}).get("prompt_n") or 0))
                    more = min(reply * 2, n_ctx - (seen or size) - COMPACT_MARGIN) if n_ctx else reply * 2
                    if more >= reply + 500:
                        try:
                            again, _r2 = await self.client.complete(self.seat, {**body, "max_tokens": more})
                            if _strip_think(again).strip() and (_strip_think(again).strip() != _strip_think(summary).strip()):
                                summary = again
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            self.hooks.notice(f"The second try at the notes failed ({e}), so the cut-off or empty first "
                                              "summary was kept.", "warn")
                    else:
                        self.hooks.notice("The notes came back cut off or empty and there was no room for a longer try, "
                                          "so that summary was kept.", "warn")
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not is_overflow(str(e)):
                    raise
                p, w = overflow_numbers(str(e))
                if w and not n_ctx:
                    n_ctx = s.n_ctx = w
                # the real size says how far over it was, the guess says how big it was: cut what is over, plus a fifth
                ratio = p / (now + overhead) if p else 0
                over = p + reply + COMPACT_MARGIN - w if p and w else 0
                gone = int(over / ratio * 1.2) if over > 0 and 0.2 < ratio < 3 else 0
                target = max(min(int(now * 0.6), now - gone), 300)
        summary = _prose(_strip_think(summary))
        ledger = _ledger(head)      # the model cannot lose this: read off the tool calls, appended under its notes
        if done and not summary and not ledger:
            return False
        if done and not summary:
            # thinking ate the budget twice (the model spent it all before writing a line): no notes of its own, so keep
            # what is known without it, the first and newest request, so the ledger is not all that is left
            summary = self._notes_without_model(head, "The model ran out of room before it wrote notes on this chat, so the "
                                                "older steps were cut. This is all that is left of them:")
            self.hooks.notice("The model used up its note-writing budget thinking, so the older steps were cut down to the "
                              "first and newest request plus a list of files and commands.", "warn")
        if done and attempt:
            self.hooks.notice("The chat was too big to write notes on in one go, so the oldest steps were trimmed "
                              "before the notes were written.", "warn")
        if not done:
            summary = self._notes_without_model(head)
            self.hooks.notice("The chat was too big to write notes on, so the older steps were cut down to a list of "
                              "files and commands.", "warn")
        # what the chat changed in git, read from git itself, so the next turn need not re-read files to find out
        gitrec = ""
        if ledger or summary:
            try:
                gitrec = await asyncio.to_thread(git_record, self.cwd, self.git_base, _parse_ledger(ledger)["changed"])
            except Exception as e:
                gitrec = ""
                self.hooks.notice(f"Could not read what the chat changed in git ({e}), so the summary has no git part.",
                                  "warn")
        text = SUMMARY_HEAD + "\n" + "\n\n".join(x for x in (summary, ledger, gitrec) if x)
        # big results of turns that are over do not ride along whole until the next compact (compaction.stub_old_results)
        tail, stubbed, freed = stub_old_results(tail)
        if stubbed:
            self.hooks.notice(f"{stubbed} big tool result{'s' if stubbed != 1 else ''} from finished turns "
                              f"{'were' if stubbed != 1 else 'was'} cut to start and end ({_k(freed)} freed).")
        cap = self._keep_cap() if cap is None else cap
        if cap:                        # what stays word for word may not be what overflows the window next time
            whole = tok(tail) + (tok(task) if task else 0)
            task = trim_msg(task, max(cap // 3, 500)) if task else None
            tail = fit(tail, max(cap - (tok(task) if task else 0), 500), protect_first=True)
            kept = tok(tail) + (tok(task) if task else 0)
            if kept < whole * 0.98:    # a pasted file or a giant result lost its middle for good: say so
                self.hooks.notice(f"What stays word for word was too big ({_k(whole)}), so the middle of the biggest "
                                  f"messages was cut to fit ({_k(kept)} kept).", "warn")
        tail = vision.mark_seen(tail)[0]     # older screenshots become notes now, while it's read from the top anyway
        self.session.replace([{"role": "user", "content": text}, *([task] if task else []), *tail])
        self.compacts += 1
        self.refresh_prompt()      # the chat is read from the top after this anyway: pick up new memory and guides
        self.stats.ctx_used = 0
        self.compact_mark = self.ctx_guess()
        self.warned = False
        self.hooks.stats(self.stats)
        return True

    async def _trim_chat(self, tighter: int = 0) -> bool:
        """Nothing older to summarise (one turn, a couple of rounds) but the chat is full, almost always a few giant
        tool results or one pasted file: cut the biggest messages down in place (start and end kept, the cut marked)
        to half the window. False if that frees under a tenth."""
        s, msgs = self.stats, self.session.messages
        before = tok(msgs)
        new = fit(msgs, (s.n_ctx // 2) >> tighter, protect_first=True)
        if tok(new) > before * 0.9:
            return False
        new = vision.mark_seen(new)[0]       # older screenshots become notes now (vision module note)
        self.session.replace(new)
        self.compacts += 1
        self.refresh_prompt()
        s.ctx_used = 0
        self.compact_mark = self.ctx_guess()
        self.warned = False
        self.hooks.stats(s)
        gripes.log(self, "context was full with nothing older to summarise: biggest results cut down", "auto")
        self.hooks.notice(f"Context was full and there was nothing older to summarise, so the biggest results were cut "
                          f"down to their start and end ({_k(before)} to about {_k(tok(new))}).")
        return True

    async def _auto_compact(self, force: bool = False, tighter: int = 0) -> None:
        """Before each request: past auto_compact of the context, squash the older part by itself. Between turns (or
        with older turns to spare) it cuts like /compact; inside one long turn it keeps their message and the newest
        tool rounds and summarises the rounds before them. What is kept word for word is sized by compact_keep_tokens
        (whole turns or rounds, newest first), never less than compact_keep_turns / KEEP_ROUNDS, and never more than
        KEEP_FRAC of the window (a turn bigger than that is cut down). The size counts what was added since the last
        reply, so a request that would not fit is compacted first. After a compact the next waits until the chat has
        grown by COMPACT_GROWTH of the window (force, after a request overflowed, skips that wait; `tighter` keeps
        half as much per step). Nothing to squash or a failed summary: say so once and let the context warning take over."""
        s, frac = self.stats, self.cfg.auto_compact
        used = self._used_now()
        if not s.n_ctx or (not force and (frac <= 0 or used / s.n_ctx < frac)):   # force: a request overflowed
            self.compact_stuck = False
            return
        if not force and used - self.compact_mark < COMPACT_GROWTH * s.n_ctx:
            return                     # squashed a moment ago: not again until the chat has really grown
        msgs = self.session.messages
        starts = [i for i, m in enumerate(msgs) if _is_real_user_turn(m)]
        hard = self._keep_cap(tighter)
        budget = min(self.cfg.compact_keep_tokens >> tighter, hard)
        task = None
        found = _cut_turns(msgs, max(1, self.cfg.compact_keep_turns), budget, hard)
        if found is not None and starts and found[0] == starts[-1] and hard and found[1] > hard:
            # only the turn in progress is kept and it is over the cap by itself: cutting at its start would summarise
            # the older turns and then cut the middles out of this turn's tool results (lost, never noted). Cut between
            # its tool rounds instead, so the older turns and its older rounds go into the notes together.
            u = starts[-1]
            lead = tok(msgs[u])
            inner = _cut_rounds(msgs, u, max(0, budget - lead), max(0, hard - lead))
            if inner is not None:
                found, task = inner, msgs[u]
        if found is None:
            u = starts[-1] if starts else -1
            lead = tok(msgs[u]) if u >= 0 else 0
            found = _cut_rounds(msgs, u, max(0, budget - lead), max(0, hard - lead))
            if found is None:
                if await self._trim_chat(tighter):
                    self.compact_stuck = False
                    return
                if not self.compact_stuck:
                    self.compact_stuck = True
                    gripes.log(self, f"context {used * 100 // s.n_ctx}% full and nothing older to squash", "auto")
                    self.hooks.notice(f"Context is {used * 100 // s.n_ctx}% full and there is nothing older "
                                      "to squash yet.", "warn")
                return
            task = msgs[u] if u >= 0 else None
        cut = found[0]
        pct, n = used * 100 // s.n_ctx, cut - (1 if task else 0)
        phase = getattr(self.hooks, "set_phase", None)
        if phase:
            phase("compacting")
        failed = False
        try:
            ok = await self._squash(cut, task, hard)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # server trouble: carry on uncompacted, the warning covers it
            ok, failed = False, True
            gripes.log(self, f"auto compact failed: {str(e)[:120]}", "auto")
            self.hooks.notice(f"Auto compact failed ({e}). /compact tries again.", "warn")
        if ok:
            self.compact_stuck = False
            m0 = self.session.messages[0]
            kept = tok(self.session.messages) - tok(m0)
            what = "your message and the newest steps" if task else "recent turns"
            self.hooks.notice(f"Context was {pct}% full, so {n} older messages were squashed into a {_k(tok(m0))} summary"
                              f"; kept {_k(kept)} of {what} word for word (about {_k(self.ctx_guess())} now"
                              f" of {_k(s.n_ctx)}).")
        else:
            self.compact_stuck = True
            if not failed:
                gripes.log(self, "auto compact got an empty summary from the model", "auto")
                self.hooks.notice("Auto compact got an empty summary from the model, so nothing was squashed. "
                                  "/compact tries again.", "warn")
