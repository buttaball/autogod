"""Subagents: the agent tool hands one job to a second Agent and gets a summary back.

The helper runs on its own seat: the agent tool's `seat` (a card picked for the job, see site.AGENT_SEAT_HELP), else
config `subagents: seat`, else any free card (config.FREE), else the parent's. A pinned card that
is off at birth is swapped for any free card (pick_seat); after that never a fallback) with the main session's tools, minus agent and ask, and stricter editing (tools.apply_exact: read
first, exact match). By default it works in the parent's folder and its note lists the files it wrote or edited;
with git_copy it works in its own git worktree (~/.autogod/worktrees/<repo>-agent-N on branch agent/N), committed
for it at the end. It rides the jobs path as kind "agent": when it ends, Agent._job_done hands the brain a [jobs]
note with the result, and the job tool can stop it. At most `max` are running or waiting; one more is refused. Its
time limit counts working time only (llm.Client.working_secs), not time parked in line. One Telegram ping per fleet.
the user can start a named one themselves: Agents.launch(). The UI hookup lives outside this file (see launch, say, wake_quiet).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config, danger, problems, qwenstyle
from .llm import CardDown, SeatDown
from .grep_tool import SKIP_DIRS
from .tools import Result

if TYPE_CHECKING:
    from .agent import Agent
    from .jobs import Job

# A subagent cannot start another (no nesting) and cannot reach the user (ask, artifact) or drive the app. Everything else is on.
OFF = frozenset({"agent", "ask", "artifact"})
WEB_CAP = 6000       # characters of a web page a subagent reads at once: reading is most of a research agent's time
# Goes on the end of the normal system prompt. The task itself is the first user message.
HEAD = """\
# You are a subagent
Another AUTOGOD session started you to do one job on your own. Nobody is watching and nobody can answer you, so \
these rules come before the ones above: never wait for a go, never ask a question, and when something is unclear \
make the sensible call and note it as an assumption. The agent and ask tools are not available to you.
Your task is the first user message. {where}
Be careful with files that already exist: read a file before you change it, copy old_string exactly (it must appear \
exactly once), and if a change is refused because the file changed since you read it, read it again and redo it. \
Web pages come to you trimmed to the parts that match the focus you give web_fetch.
On a long job, every few steps write one or two plain lines saying what you have found or done so far: if you \
are stopped early, those lines are what gets passed back. Test what you change when you can. When you are done, end with a short plain summary in three parts: what you \
changed (the files), what you checked and what it showed, and any assumptions you made. {ending}
For research or any long job, create your report file in your first few tool calls and update it as you go, so a \
cut run still leaves your work. You may write this report outside the working folder.
End your final answer with one line 'verified: <the check you ran and its result>' or 'failed: <what failed>'."""
HEADER = HEAD.format(
    where="Work only in the working folder named above: it is your own git worktree (a copy of the repository on its "
          "own branch), so change files there freely and never touch files outside it.",
    ending="Everything in the folder is committed for you when you finish.")
HEADER_SHARED = HEAD.format(
    where="Work in the working folder named above and never touch files outside it. Other helpers may be working in "
          "the same folder on other parts of the job, so change only what your task covers and do not tidy or "
          "revert anything else.",
    ending="Nothing is committed for you; your note lists the files you wrote or edited.")
LIVE = ("waiting", "running")
HEADER_READ = HEAD.split("\nBe careful with files")[0].format(
    where="Work in the working folder named above. You only read and check: write and edit are switched off, and "
          "you change nothing (no file edits through bash either). Running read-only commands and tests is fine.") + """
On a long job, every few steps write one or two plain lines saying what you have found so far: if you are stopped \
early, those lines are what gets passed back. Your final answer is your whole report, so put everything you found in \
it, plainly, with file paths and line numbers."""
READ_OFF = OFF | {"write", "edit"}
ENDED = ("done", "unfinished", "failed")   # finished on its own: a git_copy one's branch waits to be merged
SUMMARY_CHARS = 600    # of its final message in the result; the full answer stays in report.md
# What the finishing commit stages: everything, minus build junk a repo without a .gitignore would pick up (the live
# test on the second GPU box committed __pycache__ from the check it ran).
ADD = ["add", "-A", "--", ".", *(f":(exclude,glob)**/{d}/**" for d in sorted(SKIP_DIRS - {".git"})),
       ":(exclude,glob)**/*.pyc"]


class RoundLimit(Exception):
    """Raised from SubHooks.step_start once a subagent has used its replies (config subagents: max_rounds)."""


class WorkLimit(Exception):
    """Raised from SubHooks.step_start once a subagent has used its working time (max_working_minutes)."""


@dataclass
class Sub:
    n: int
    title: str
    task: str
    repo: Path | None          # the main tree's top folder (None: not a git repository, no copy asked for)
    tree: Path | None          # its worktree; None for an agent that works in the parent's folder (no git copy)
    branch: str                # "" without a git copy
    base: str                  # the commit it started from ("" without a git copy)
    seat: str
    state: str = "waiting"     # waiting / running / done / unfinished / failed / stopped / merged
    now: str = ""              # what it is doing, for the line under the chat bar
    trail: list[str] = field(default_factory=list)
    rounds: int = 0
    started: float = 0.0       # time.monotonic() when it got a slot
    ended: float = 0.0
    files: int = 0
    why: str = ""              # unfinished or failed: the reason
    job: Job | None = None
    session: Path | None = None
    git_copy: bool = True
    cwd: Path | None = None    # where it works: its worktree, or the parent's folder
    sid: str = ""              # what the seat's pool knows it by: agent-<N>-<parent session id>
    named: bool = False        # the user started it themselves (Agents.launch)
    read_only: bool = False    # no write or edit: its answer is its report
    priority: str = "normal"   # high / normal / low: its place in the pool's line (X-Autogod-Priority)
    touched: list[str] = field(default_factory=list)   # files it wrote or edited (write and edit calls), in order
    work_s: int = 0            # working seconds so far (the seat's own count, else the summed request time)
    child: Agent | None = None
    closed: bool = False       # its end has been counted toward the fleet (once)
    live: Any = None           # the open lock on <worktree>.live while it runs (_hold): other windows leave it alone
    tokens: int = 0            # prompt plus reply tokens over every request so far, from the engine's usage (Stats)
    warned: bool = False
    wrapping: bool = False
    home: Path | None = None   # its parent chat's jobs folder (Agent.jobs_dir); its own folder is agent-<N> inside it
    wait_s: float = 0.0        # seconds it sat waiting for its own background commands after its turn (counts as working)

    @property
    def report(self) -> Path:
        return self.dir / "report.md"

    @property
    def dir(self) -> Path:
        """Its folder: report.md, progress.md and its own commands' logs. Under its parent chat's jobs folder, so
        agent 1 of one window never meets agent 1 of another."""
        return (self.home or config.HOME / "jobs") / f"agent-{self.n}"

    def secs(self) -> int:
        return int((self.ended or time.monotonic()) - self.started) if self.started else 0


STRIP_KEEP_S = 30              # an ended agent keeps its line under the chat bar this long


def tok(n: int) -> str:
    """12.4K tok: the tokens an agent has used."""
    return f"{n / 1000:.1f}K tok" if n >= 1000 else f"{n} tok"


def clock(s: int) -> str:
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def _mins(s: float) -> str:
    return f"{s / 60:.0f} min" if s >= 90 else f"{max(1, int(round(s)))} s" if s >= 1 else "0 s"


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def pool_text(info: dict | None, work_s: float) -> str:
    """Where an agent is in the pool, in plain words: waiting in line (with place and time so far) / writing / running
    a tool, plus the running totals. "" when it never asked the pool."""
    if not info:
        return ""
    seat = info.get("seat") or "the pool"
    tot = f"{_mins(info['line_s'])} in line, {_mins(work_s)} working in total"
    if info["state"] == "waiting":
        pl = info.get("place") or 0
        place = "next" if pl <= 1 else _nth(pl)
        return (f"Waiting in line on {seat}, {place}, for {_mins(info['now_s'])} so far ({tot}). "
                "Waiting in line is normal, the agent is not stuck or hung.")
    if info["state"] == "writing":
        return f"On {seat} now, reading or writing ({tot})."
    return f"Running a tool, between model requests ({tot})."


def line(s: Sub, wait: str = "") -> str:
    """One line for the strip under the chat bar. The state reads from the symbol and the word, never colour.
    `wait` (short pool text) replaces what it is doing while it waits in line."""
    head = f"agent {s.n}" + (f" {s.priority}" if s.priority in ("high", "low") else "")   # normal shows nothing
    if s.state == "waiting":
        return f"◇ {head} · {s.title} · waiting for {s.seat}"
    if s.state == "running":
        return f"◆ {head} · {s.title} · {wait or s.now or 'starting'} · {clock(s.secs())} · {tok(s.tokens)}"
    files = f"{s.files} file{'' if s.files == 1 else 's'}"
    merge = (f" · merge {s.branch}" if s.files else " · nothing to merge") if s.git_copy else ""
    if s.state == "done":
        return f"✓ {head} · done, {files}{merge} · {tok(s.tokens)}"
    if s.state == "unfinished":
        return f"△ {head} · unfinished: {s.why}, {files}{merge} · {tok(s.tokens)}"
    if s.state == "failed":
        return f"✗ {head} · failed: {s.why} · {tok(s.tokens)}"
    if s.state == "stopped":
        return f"■ {head} · stopped" + (" · worktree kept" if s.tree else "") + f" · {tok(s.tokens)}"
    return f"· {head} · {s.state}"


def _git(cwd: Path, *args: str, env: dict | None = None) -> tuple[int, str]:
    """(exit code, stdout + stderr) of one git command; no window flashes up on Windows."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=60, env=env,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


async def git(cwd: Path, *args: str, env: dict | None = None) -> tuple[int, str]:
    return await asyncio.to_thread(_git, cwd, *args, env=env)


def what(name: str, args: str) -> str:
    """A tool call in a few words for the strip: `edit ui/app.py`, `run pytest -q`."""
    try:
        a = json.loads(args or "{}")
    except ValueError:
        a = {}
    a = a if isinstance(a, dict) else {}
    if name == "bash":
        cmd = str(a.get("command") or "").strip().splitlines()
        out = "run " + (cmd[0] if cmd else "")
    elif name == "guide" and str(a.get("action") or "").lower() in ("save", "patch"):
        out = f"guide {str(a['action']).lower()} {a.get('name') or ''}"      # wrote one, not opened one
    elif a.get("path"):
        out = f"{name} {a['path']}"
    elif a.get("pattern"):
        out = f"{name} {a['pattern']}"
    elif a.get("url") or a.get("query"):           # web_fetch / web_search: a gripe's evidence said only "web_fetch"
        out = f"{name} {a.get('url') or a.get('query')}"
    else:
        out = name
    return out if len(out) <= 48 else out[:47] + "…"


class SubHooks:
    """Headless hooks for a subagent (the model is PlainHooks): nothing is printed. It keeps what the helper is doing
    now and a short trail for the screen, refuses every approval that still asks (outside its folder, secrets), and
    stops the run once it has used its rounds."""

    def __init__(self, owner: Agents, sub: Sub):
        self.owner, self.sub = owner, sub

    def step_start(self) -> None:
        self.sub.rounds += 1
        if self.owner.cfg.max_rounds and self.sub.rounds > self.owner.cfg.max_rounds:
            raise RoundLimit()
        worked = self.owner.working(self.sub)
        limit = self.owner.cfg.max_working_minutes   # 0 = no limit (same convention as max_rounds)
        cap = limit * 60
        if limit and worked >= cap:
            raise WorkLimit()
        child = self.sub.child
        if child is not None and limit:
            if worked >= cap * 2 / 3 and not self.sub.warned:
                self.sub.warned = True
                child.session.add({"role": "user", "content": (
                    f"You have {(cap - worked) / 60:g} minutes of working time left. Make sure your report is written "
                    f"at {self.sub.report} and keep it updated.")})
            if worked >= cap * 5 / 6 and not self.sub.wrapping:
                self.sub.wrapping = True
                child.session.add({"role": "user", "content": "Write your final answer now and stop. "
                                   f"Make sure your report is written at {self.sub.report}."})
        if not self.sub.now:
            self.sub.now = "thinking"      # until its first tool call; after that the line keeps the newest call

    def reasoning(self, delta: str) -> None:
        pass

    def text(self, delta: str) -> None:
        pass

    def step_end(self, msg: dict) -> None:
        pass

    def tool_start(self, name: str, args: str) -> Any:
        self.sub.now = what(name, args)
        self._trail(self.sub.now)
        self.owner.changed()
        return name

    def tool_end(self, handle: Any, result: Result) -> None:
        if not result.ok:
            self._trail(f"  {result.status}: {result.text.strip()[:120]}")

    async def ask(self, req) -> str:
        if req.tool in ("write", "edit") and req.warning == "OUTSIDE PROJECT" \
                and req.title == f"{req.tool.upper()} {self.sub.report.resolve()}":
            return "yes"
        # only what must ask reaches here (the one permission, danger.py): a file outside the copy, a secret, a
        # command that can't be undone. Nobody is there to say yes.
        self._trail(f"  refused: {req.title} ({req.warning or 'needs approval'})")
        return "no"

    def stats(self, s) -> None:
        # the child's own Stats already add every reply's usage: whole prompt (read + reused) plus the reply
        self.sub.tokens = s.prompt_n + s.cached_n + s.pred_n
        self.owner.changed()

    def notice(self, text: str, level: str = "info") -> None:
        self._trail(f"  {text[:160]}")

    def _trail(self, s: str) -> None:
        self.sub.trail.append(s)
        del self.sub.trail[:-40]


class Agents:
    """The subagents one chat's Agent started. Owned by that Agent (agent.agents); the agent tool calls start()."""

    def __init__(self, parent: Agent):
        self.parent = parent
        self.subs: dict[int, Sub] = {}
        self._slots: asyncio.Semaphore | None = None
        self._start_lock = asyncio.Lock()
        self._open = 0                 # runs between start() and their end: the fleet is done when this reaches 0
        self.batch: list[Sub] = []     # the agents of the current fleet, for its one Telegram ping
        self._noted = 0                # agent results queued as [jobs] notes that no turn has taken yet
        self._last_n = 0               # the highest agent number handed out here (see _number)

    @property
    def cfg(self) -> config.Subagents:
        return self.parent.cfg.subagents

    def slots(self) -> asyncio.Semaphore:
        if self._slots is None:
            self._slots = asyncio.Semaphore(max(1, self.cfg.max))
        return self._slots

    def changed(self) -> None:
        fn = getattr(self.parent.hooks, "agents_changed", None)
        if fn:
            try:
                fn()
            except Exception as e:
                problems.warn(f"The agent strip could not update: {e}", "agents_changed")

    def shown(self) -> list[Sub]:
        """The agents on the strip, oldest first: the live ones and those that ended less than STRIP_KEEP_S ago.
        An older one is still in subs (/agent N and the drawer chip open it); it just has no line."""
        self._reap()
        now = time.monotonic()
        return [s for s in sorted(self.subs.values(), key=lambda s: s.n) if s.state != "merged"
                and (s.state in LIVE or not s.ended or now - s.ended < STRIP_KEEP_S)]

    def lines(self) -> list[tuple[str, str]]:
        """(state, line) for every subagent on the strip."""
        return [(s.state, line(s, self.strip_wait(s))) for s in self.shown()]

    def pool_info(self, sub: Sub) -> dict | None:
        return self.parent.client.line_info(sub.sid) if sub.sid else None

    def strip_wait(self, sub: Sub) -> str:
        """Strip text while a running agent waits in line: "in line on GPU1, 3rd · 12 min"."""
        i = self.pool_info(sub) if sub.state == "running" else None
        if not i or i["state"] != "waiting":
            return ""
        pl = i.get("place") or 0
        return f"in line on {i['seat'] or 'the pool'}, {'next' if pl <= 1 else _nth(pl)} · {_mins(i['now_s'])}"

    def status_text(self, job) -> str:
        """The pool line for a job that is an agent still running; "" for anything else."""
        if job is None or job.kind != "agent" or job.status != "running":
            return ""
        for sub in self.subs.values():
            if sub.job is job:
                if sub.state == "waiting":
                    return "Not started yet: waiting for a free place in the fleet (normal, not stuck)."
                return pool_text(self.pool_info(sub), self.working(sub))
        return ""

    def finished(self) -> bool:
        """A git_copy agent ended on its own (its branch may be merged by a command)."""
        return any(s.state in ENDED and s.git_copy for s in self.subs.values())

    def live(self) -> int:
        self._reap()
        return sum(1 for s in self.subs.values() if s.state in LIVE)

    def _reap(self) -> None:
        """A job stopped before its task ever ran (job stop right after start, a new chat) never reaches _go: mark it
        stopped here so it does not hold a place in the fleet for good."""
        for s in self.subs.values():
            if s.state in LIVE and s.job is not None and s.job.status != "running":
                s.state, s.ended = "stopped", time.monotonic()
                _report(s.child, s)
                self._end(s)
                self.changed()

    def reset(self) -> None:
        """A new or resumed chat: the old chat's agents leave the list (its jobs were just stopped, so the live ones
        are stopping now). Their worktrees and branches stay; /agents clean finds those by branch, as for any
        earlier run. Without this the old agents stayed on /agents and under the chat bar of a chat that never
        started them."""
        now = time.monotonic()
        for s in self.subs.values():
            if s.state in LIVE:
                s.state, s.ended = "stopped", now
            s.closed = True                # its end is not counted toward the next chat's fleet
            _let_go(s)                     # a waiting one never ran, so nothing else would let its worktree go
        self.subs.clear()
        self.batch, self._open, self._noted = [], 0, 0
        self.changed()

    def working(self, sub: Sub) -> float:
        """Seconds the seat has really worked on this agent (the pool's own count, else its request time), plus the
        time it sat waiting for its own background commands after its turn. A cloud seat's CLI works the whole time
        it runs, so that is wall time from its slot."""
        seat = self.parent.cfg.seats.get(sub.seat)
        if seat is not None and seat.provider != "local":
            sub.work_s = int((sub.ended or time.monotonic()) - sub.started) if sub.started else 0
            return sub.work_s
        sub.work_s = int(self.parent.client.working_secs(sub.sid) + sub.wait_s)
        return sub.work_s

    def wake_quiet(self) -> bool:
        """For the UI: True (once) when the turn that just ended was woken by subagent results. The fleet's one
        ping already covers it, so that turn sends no "done" ping of its own."""
        n, self._noted = self._noted, 0
        return n > 0

    # -- starting --------------------------------------------------------------------------------
    async def _number(self, repo: Path | None) -> int:
        """The next free N: past every agent/N branch and worktree folder, and past every number this chat has handed
        out, so a new run never reuses one. After /agents clean the list is empty again; without the last part agent 1
        came back, and with it the first agent 1's pool session: its working time and its place in line."""
        taken = set(self.subs) | {self._last_n}
        if repo is not None:
            _, refs = await git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/agent/")
            taken |= {int(r.rsplit("/", 1)[1]) for r in refs.splitlines() if r.rsplit("/", 1)[-1].isdigit()}
            wt = config.HOME / "worktrees"
            if wt.is_dir():
                pre = f"{repo.name}-agent-"
                taken |= {int(p.name[len(pre):]) for p in wt.iterdir() if p.name.startswith(pre) and p.name[len(pre):].isdigit()}
        self._last_n = max(taken, default=0) + 1
        return self._last_n

    async def launch(self, name: str, task: str, git_copy: bool = False) -> Result:
        """the user starts an agent themselves (a slash command): the same path as the agent tool, titled with their name for it.
        Its result still comes back to the brain as a [jobs] note."""
        return await self.start(task, " ".join(str(name or "").split())[:60] or "agent", git_copy, named=True)

    async def say(self, n: int, text: str) -> str:
        """the user types to a running agent (from its chat view): it reaches the model between its tool rounds.
        Returns a line to show them when it cannot be delivered."""
        s = self.subs.get(n)
        if s is None or s.child is None or s.state != "running":
            return f"agent {n} is not running, so it cannot hear you."
        s.child.inbox.append(text)
        return ""

    async def pick_seat(self, want: str = "") -> tuple[str, str] | str:
        """(seat id, a note for the tool result) for a new agent, or a refusal sentence. The seat asked for (the agent
        tool's `seat`), else config `subagents: seat`, else the free-card route (config.FREE: the pool puts it on any
        free card, else the shortest line), else the parent's own. Checked once, now: a pinned card that is off or
        down is swapped for the free-card route (the note says so). From then on the agent never changes seat."""
        seats = self.parent.cfg.seats
        free = config.FREE if config.FREE in seats else ""
        want = str(want or "").strip().lower()
        if want and want not in seats:
            return (f"Refused: there is no seat named {want}. Seats you can pick: "
                    f"{', '.join(s for s in seats if s != config.FREE)}. Leave seat out for any free card.")
        sid = want or self.cfg.seat or free or self.parent.seat_id
        from .engines.turn import RUNNERS
        if sid in seats and seats[sid].provider != "local":      # a cloud seat: its own CLI runs the whole job
            if seats[sid].provider not in RUNNERS:
                return (f"Refused: {seats[sid].label} is a {seats[sid].provider} model, and AUTOGOD cannot run "
                        f"{seats[sid].provider} agents yet. Leave seat out for any free card.")
            if self.parent.incognito:
                return (f"Refused: this chat is incognito, so its agents stay on local seats ({seats[sid].label} is a "
                        "cloud model). Leave seat out for any free card.")
            return sid, ""
        if sid not in seats:
            return (f"Refused: there is no seat named {sid} in the config, so no subagent can run. Tell the user "
                    "(subagents: seat: in ~/.autogod/config.yaml; leave it out to follow your own seat).")
        if await self._card_is_up(sid) is not False:
            return sid, ""
        if free and free != sid:
            return free, f"{sid} is off, so this agent takes any free card. "
        return f"Refused: {sid} is off and there is no free-card route ({config.FREE} seat) to use instead."

    async def _card_is_up(self, sid: str) -> bool | None:
        """Is the pool card behind this seat up? None = not a pinned card seat, or the pool does not say."""
        seat = self.parent.cfg.seats.get(sid)
        m = re.search(r"/card/([^/]+)/", (seat.url if seat else "") + "/")
        if seat is None or m is None:
            return None
        return await self.parent.client.card_up(seat, m.group(1))

    async def start(self, task: str, title: str, git_copy: bool = False, named: bool = False,
                    read_only: bool = False, priority: str = "normal", seat: str = "") -> Result:
        async with self._start_lock:
            head = f"AGENT {title}"
            picked = await self.pick_seat(seat)
            if isinstance(picked, str):
                return Result(picked, False, "BLOCKED", head)
            sid, seat_note = picked
            busy = self.live()
            if busy >= self.cfg.max:
                return Result(f"Refused: fleet full: {self.cfg.max} agents running or waiting; wait for one to finish or "
                              "stop one (job stop). Tell the user the fleet is full. Do not start it again until one ends.",
                              False, "BLOCKED", head)
            cwd = self.parent.cwd
            code, top = await git(cwd, "rev-parse", "--show-toplevel")
            repo = Path(top.splitlines()[-1].strip()) if code == 0 else None
            tree: Path | None = None
            branch = base = dirty = ""
            if git_copy:
                if repo is None:
                    return Result(f"Refused: {cwd} is not a git repository. A git copy is a git worktree, so it needs one. "
                                  "Start it without git_copy so it works in this folder, or tell the user it needs git "
                                  "init and a first commit.", False, "BLOCKED", head)
                code, base = await git(repo, "rev-parse", "HEAD")
                if code != 0:
                    return Result("Refused: this repository has no commits yet, so there is nothing to copy for a subagent. "
                                  "Commit first, or start it without git_copy.", False, "BLOCKED", head)
                base = base.strip()
                _, dirty = await git(cwd, "status", "--porcelain")
            n = await self._number(repo)
            if git_copy:
                tree, branch = config.HOME / "worktrees" / f"{repo.name}-agent-{n}", f"agent/{n}"
                tree.parent.mkdir(parents=True, exist_ok=True)
                code, out = await git(repo, "worktree", "add", str(tree), "-b", branch, base)
                if code != 0:
                    return Result(f"Error: could not make the subagent's worktree: {out[-400:]}", False, "FAILED", head)
            sub = Sub(n, title, task, repo, tree, branch, base, sid, git_copy=git_copy, cwd=tree or cwd, named=named,
                      sid=f"agent-{n}-{self.parent.session.path.stem}", read_only=read_only,
                      home=config.HOME / "jobs" / self.parent.session.path.stem,   # = Agent.jobs_dir()
                      priority=priority if priority in ("high", "low") else "normal")
            # a new run must not pick up an older report with the same number. Removed, not emptied: an empty file
            # made its first write of the report fail ("you have not read report.md yet"), gripe audit
            sub.report.unlink(missing_ok=True)
            if tree is not None:
                sub.live = _hold(tree)
            self.subs[n] = sub
            self.batch.append(sub)
            self._open += 1
            job = self.parent.jobs.start_task("agent", f"AGENT {n} {title}", self._run(sub))
            job.notify = not read_only     # in the background: its end is a [jobs] note
            job.why = f"agent {n}: {title}"
            sub.job = job
            where = (f"the pool ({sid}: the pool picks the card when it starts; its result names it)"
                     if sid == config.FREE else sid)
            if git_copy:
                text = (f"agent {n} started (job {job.id}) on {where}, branch {branch}. It works in its own copy at {tree}. "
                        f"Its result comes back as a [jobs] note; read it, then merge with: git merge {branch}")
            else:
                text = (f"agent {n} started (job {job.id}) on {where}. It works in this folder ({cwd}), no copy. Its result "
                        "comes back as a [jobs] note that lists the files it wrote or edited.")
            text = seat_note + text
            text += f" ({busy + 1} of {self.cfg.max} agents now running or waiting.)"
            if busy + 1 > 4:
                text += "\nMore than 4 on 2 cards: the extra ones mostly wait in line."
            if dirty.strip():
                k = len(dirty.splitlines())
                text += (f"\nNote: the main tree has {k} uncommitted change{'' if k == 1 else 's'}. They are NOT in the "
                         f"subagent's copy, which starts from the last commit ({base[:8]}). If it needs them, stop it "
                         "(job stop), commit, and start it again.")
            self.changed()
            return Result(text, True, "BACKGROUND", head, {"summary": f"agent {n}, job {job.id}", "n": n})

    async def set_priority(self, n: int, priority: str, head: str) -> Result:
        """job priority: a running or waiting agent's place in the pool's line. Its next request sends the new
        X-Autogod-Priority; the request it has waiting in line now is re-ranked by POST /pool/priority."""
        p = priority.strip().lower()
        if p not in ("high", "normal", "low"):
            return Result("Error: priority must be high, normal or low.", False, "FAILED", head)
        sub = self.subs.get(n)
        if sub is None or sub.state not in ("running", "waiting"):
            return Result(f"Error: no agent {n} running or waiting.", False, "FAILED", head)
        sub.priority = p
        if sub.child is not None:
            sub.child.gate_priority = p
        seat = self.parent.cfg.seats.get(sub.seat)
        if seat is not None:
            await self.parent.client.pool_priority(seat, sub.sid, p)
        self.changed()
        return Result(f"agent {n} is now {p} priority.", True, "OK", head)

    # -- running ---------------------------------------------------------------------------------
    def _child(self, sub: Sub) -> Agent:
        from .agent import Agent
        cfg = self.parent.cfg
        child = Agent(cfg, self.parent.client, SubHooks(self, sub), sub.cwd, sub.seat)
        child.gate_class = "agent"      # the gate lets people's own turns go first
        child.gate_session = sub.sid    # the pool parks its conversation under this, the same for every request
        child.gate_priority = sub.priority   # high / normal / low: its rank among agents in the pool's line
        child.tool_off = child.tools.off = READ_OFF if sub.read_only else OFF
        child.tools.agents = None
        child.extra_prompt = (HEADER_READ if sub.read_only else
                              f"Your report file: {sub.report}\n" + (HEADER if sub.git_copy else HEADER_SHARED))
        child.tools.strict = True            # read before editing, exact old text, refuse a file that changed
        child.tools.fetch_cap = WEB_CAP      # web pages come trimmed
        # its shell commands stay in its folder (plus its report folder and the temp folder): no cd out, no
        # git -C or output path pointing out, no git stash. Refused outright, since nobody can say yes.
        child.tools.fence = lambda cmd: danger.fence(cmd, sub.cwd or self.parent.cwd, (sub.dir,))
        child.tools.mcp = None
        child.tools.boss = self.parent.tools     # what they typed to the main chat is what its commands are judged by
        child.wake_ok = set(self.parent.wake_ok)
        child.jobs.log_dir = sub.dir   # its job numbers start at 1 too
        # its conversation is kept for debugging, in a folder of its own so /resume never lists or opens it
        d = config.SESSIONS / "agents"
        if not self.parent.incognito:
            d.mkdir(parents=True, exist_ok=True)
            config.make_private(d, True)
        if self.parent.session.doctor:      # a fix chat's agents keep its rule: no edits to AUTOGOD's own code
            child.session.meta["doctor"] = True
        child.session.incognito = self.parent.incognito   # an incognito chat's agents leave no conversation file either
        child.session.path = d / child.session.path.name
        child.session.meta.update(agent=sub.n, branch=sub.branch, repo=str(sub.repo or ""))
        child._snaps()
        inner = child.tools.after_change

        def changed(p: Path) -> None:      # what it wrote or edited, for a result that has no branch to diff
            if p == sub.report.resolve():
                return
            rel = os.path.relpath(p, sub.cwd) if sub.cwd and p.is_relative_to(sub.cwd) else str(p)
            if rel not in sub.touched:
                sub.touched.append(rel)
            inner(p)
        child.tools.after_change = changed
        child.session.set_title(f"agent {sub.n}: {sub.title}")   # a title already: no naming request
        sub.session = child.session.path
        sub.child = child
        return child

    async def _work(self, child: Agent, sub: Sub) -> None:
        if child.seat.provider != "local":
            # a cloud seat: its CLI never sees AUTOGOD's system prompt, so the subagent rules go first in the task.
            # Its own tools do the work (our fence, strict editing and web cap are not on them); nothing to wait on
            await child.turn(f"Working folder: {sub.cwd}\n{child.extra_prompt}\n\n# Your task\n{sub.task}")
            return
        await child.turn(sub.task)
        # a command it left running in the background: let it hear the end, within the same limits. The seat does no
        # work while it waits, so the wait is counted as working time here (Sub.wait_s) and the time limit ends it;
        # a command that never ends (a server started with wait: false) is given up on (Agent.quiet_cap).
        cap = self.cfg.max_working_minutes * 60

        def tick(secs: float) -> None:
            sub.wait_s += secs
            if cap and self.working(sub) >= cap:
                raise WorkLimit()
        for j in await child.wake_loop(child.quiet_cap, tick):
            child.hooks.notice(f"stopped waiting for job {j.id} ({j.title}): it sent no end, so it was stopped")
        from .learn import review_after       # its own look back, in its own chat and seat (never raises)
        await review_after(child)

    async def _run(self, sub: Sub) -> Result:
        """The job's body. When the last agent of the fleet is through, the fleet's one Telegram ping goes out."""
        try:
            return await self._go(sub)
        finally:
            self._end(sub)

    def _end(self, sub: Sub) -> None:
        _let_go(sub)
        if not sub.closed:
            sub.closed = True
            self._open -= 1
            if self._open <= 0:
                self._fleet_done()

    def _fleet_done(self) -> None:
        """One ping for the whole batch ("fleet done: 5 agents, 4 done, 1 failed"), none when they stopped them all."""
        batch, self.batch, self._open = self.batch, [], 0
        if not batch or all(s.state == "stopped" for s in batch):
            return
        tally = [f"{k} {w}" for w in ("done", "unfinished", "failed", "stopped")
                 if (k := sum(1 for s in batch if s.state == w))]
        tg = getattr(self.parent.hooks, "tg", None)
        if tg:
            tg(f"AUTOGOD fleet done: {len(batch)} agent{'' if len(batch) == 1 else 's'}, {', '.join(tally)}", True)

    async def _go(self, sub: Sub) -> Result:
        child: Agent | None = None
        try:
            async with self.slots():
                sub.state, sub.started = "running", time.monotonic()
                self.changed()
                try:
                    child = self._child(sub)
                    await self._work(child, sub)
                    sub.state = "done"
                except WorkLimit:
                    sub.state, sub.why = "unfinished", f"ran out of working time ({self.cfg.max_working_minutes:g} min)"
                except RoundLimit:
                    sub.state, sub.why = "unfinished", f"used all {self.cfg.max_rounds} rounds"
                except CardDown as e:
                    sub.state, sub.why = "failed", f"{e} It keeps its seat, so it stopped here."
                except SeatDown as e:
                    sub.state = "failed"
                    sub.why = str(e).split(" Pick another")[0].rstrip(".") + "; subagents use no other seat"
                except Exception as e:
                    sub.state, sub.why = "failed", " ".join(str(e).split())[:200] or type(e).__name__
                finally:
                    if child is not None:
                        child.jobs.stop_all()      # nothing it started outlives it
                        if child.seat.provider == "claude":   # nor its live claude process
                            from .engines.claude import close_live
                            close_live(child.session.path.stem)
        except asyncio.CancelledError:
            sub.state = "stopped"                  # job stop or a new chat, waiting or running: the worktree stays
            _report(child, sub)
            self.working(sub)
            raise
        finally:
            sub.ended, sub.now = time.monotonic(), ""
            self.changed()
        return await self._finish(child, sub)

    async def _finish(self, child: Agent | None, sub: Sub) -> Result:
        """Commit what is in the worktree (a git copy) and build the job's result: state, branch or files, its summary."""
        note, stat = "", ""
        if sub.tree is not None:
            ok, out = await _save(sub.tree, f"agent {sub.n}: {sub.title}" + ("" if sub.state == "done" else f" ({sub.state})"))
            if not ok:
                note = f"\nThe commit failed, so its changes are only in {sub.tree}: {out[-300:]}"
            _, names = await git(sub.tree, "diff", "--name-only", f"{sub.base}..HEAD")
            sub.files = len([x for x in names.splitlines() if x.strip()])
            _, stat = await git(sub.tree, "diff", "--stat", f"{sub.base}..HEAD")
        else:
            sub.files = len(sub.touched)         # nothing is committed for it: its note lists what it wrote or edited
        self.working(sub)
        final = _report(child, sub)
        checked = "unverified (no check ran)"
        for row in reversed(final.splitlines()):
            row = row.strip()
            if row.startswith(("verified:", "failed:")) and row.split(":", 1)[1].strip():
                checked = row.split(":", 1)[0]
                break
        kept = _progress(child, sub) if sub.state != "done" or not final else ""
        how = {"done": checked, "unfinished": f"unfinished, {checked}, it {sub.why}",
               "failed": f"failed, {checked}: {sub.why}", "stopped": f"stopped, {checked}"}[sub.state]
        top = f"agent {sub.n} ({sub.title}) {how}. {sub.work_s} s of working time, {tok(sub.tokens)}, {sub.rounds} rounds."
        card = self.parent.client.card_of(sub.sid)      # the card that answered its last request (X-Autogod-Card)
        top += f" It ran on seat {sub.seat}" + (f", card {card}." if card else ".")
        if sub.tree is None:
            if sub.files:
                top += (f" It wrote or edited {sub.files} file{'' if sub.files == 1 else 's'} in {sub.cwd}: "
                        f"{', '.join(sub.touched[:40])}. Nothing was committed.")
                if sub.state != "done":
                    top += " (check it first: the work is not finished)"
            else:
                top += f" It wrote or edited no files in {sub.cwd}."
            top += " (Only write and edit calls are listed; a file changed by a command is not.)"
        elif sub.files:
            top += f" Branch {sub.branch}, {sub.files} file{'' if sub.files == 1 else 's'} changed. Merge with: git merge {sub.branch}"
            if sub.state != "done":
                top += " (check it first: the work is not finished)"
        else:
            top += " No files changed, so there is nothing to merge."
        body = top + note
        body += "\n\nIts summary:\n" + (final[:SUMMARY_CHARS] or "(it wrote none)")
        if len(final) > SUMMARY_CHARS or (sub.report.is_file() and sub.report.stat().st_size > len(final.encode()) + 1):
            body += f"\nfull report: {sub.report}"
        if kept:
            body += f"\n\nIt ended early. Everything it found or did so far is saved at {kept}: read that before redoing its work."
        if sub.files:
            body += f"\n\nChanges ({sub.base[:8]}..{sub.branch}):\n{stat}"
        self._noted += 1
        self.changed()
        return Result(body, sub.state != "failed", "OK" if sub.state != "failed" else "FAILED", f"AGENT {sub.n}",
                      {"summary": line(sub)})

    # -- tidying ---------------------------------------------------------------------------------
    async def _merged(self, sub: Sub) -> bool:
        if sub.repo is None or not sub.branch:
            return False
        code, _ = await git(sub.repo, "merge-base", "--is-ancestor", sub.branch, "HEAD")
        return code == 0

    async def _drop(self, sub: Sub, merged: bool) -> str:
        """Remove the worktree; the branch goes only once it is merged (git branch -d refuses otherwise)."""
        if sub.tree is None:
            return ""                     # worked in the parent's folder: nothing to remove
        _let_go(sub)                      # ours to remove: our own hold on it goes first (Windows can't delete an open file)
        if sub.tree.exists():
            # stopped mid-work: keep what it did on the branch before the folder goes
            ok, out = await _save(sub.tree, f"agent {sub.n}: {sub.title} (saved at clean)")
            if ok and out == "committed":
                merged = False
            elif not ok:
                return f"agent {sub.n}: could not save its changes, so its worktree was kept: {out[-200:]}"
            await git(sub.repo, "worktree", "remove", "--force", str(sub.tree))
            try:
                _live_file(sub.tree).unlink(missing_ok=True)  # a marker a crashed run left behind
            except OSError:
                pass
        await git(sub.repo, "worktree", "prune")
        if merged and (await git(sub.repo, "branch", "-d", sub.branch))[0] == 0:
            return f"agent {sub.n}: merged, worktree and branch removed"
        return f"agent {sub.n}: worktree removed, branch {sub.branch} kept (not merged)"

    async def sweep(self) -> list[int]:
        """After a main-tree command: subagents whose branch is now merged lose their worktree and branch."""
        gone = []
        for s in list(self.subs.values()):
            # "done" is set before the finishing commit: until the job itself ends, the branch still equals its base
            # and would read as merged
            if s.job is not None and s.job.status == "running":
                continue
            if s.state in ENDED and s.git_copy and await self._merged(s):
                await self._drop(s, True)
                s.state = "merged"
                gone.append(s.n)
        if gone:
            self.changed()
        return gone

    async def clean(self) -> str:
        """/agents clean: every subagent that is not running loses its worktree; merged branches go too."""
        out = []
        for s in sorted(self.subs.values(), key=lambda s: s.n):
            if s.state in LIVE or s.state == "merged" or (s.job is not None and s.job.status == "running"):
                continue
            if msg := await self._drop(s, await self._merged(s)):
                out.append(msg)
            del self.subs[s.n]
        # worktrees left by an earlier run of this repo (under ~/.autogod/worktrees, on an agent/N branch)
        code, lst = await git(self.parent.cwd, "worktree", "list", "--porcelain")
        if code == 0:
            mine = {os.path.realpath(s.tree) for s in self.subs.values() if s.tree}     # still running: left alone
            wt = os.path.realpath(config.HOME / "worktrees")
            _, top = await git(self.parent.cwd, "rev-parse", "--show-toplevel")
            path = ""
            for row in lst.splitlines():
                if row.startswith("worktree "):
                    path = row[9:].strip()
                elif row.startswith("branch refs/heads/agent/") and path and os.path.realpath(path) not in mine \
                        and os.path.realpath(path).startswith(wt + os.sep):
                    b = row[len("branch refs/heads/"):]
                    num = b.rsplit("/", 1)[1]
                    if _in_use(Path(path)):       # another AUTOGOD window's agent is working in it right now
                        out.append(f"agent {num}: running in another AUTOGOD window, left alone")
                        continue
                    old = Sub(int(num) if num.isdigit() else 0, "earlier run", "", Path(top.strip()), Path(path), b, "", "")
                    out.append(await self._drop(old, await self._merged(old)))
        self.changed()
        return "\n".join(out) or "Nothing to clean: no finished subagents."

    def describe(self) -> str:
        """/agents: one line each, plus where each one works."""
        rows = []
        for s in sorted(self.subs.values(), key=lambda s: s.n):
            if s.state == "merged":
                continue
            self.working(s)
            usage = (f"{tok(s.tokens)} · " if s.state == "waiting" else "") + f"{s.work_s} s of working time"
            rows.append(line(s) + f" · {usage}"
                        + (f"\n    {s.tree}" if s.tree and s.tree.exists() else ""))
        return "\n".join(rows) or "No subagents yet. The brain starts them with its agent tool."


PROGRESS_TOOL_CHARS = 2000   # of each tool result in the progress file


def _report(child: Agent | None, sub: Sub) -> str:
    """Save its full final answer, or keep the report it wrote before it was cut off."""
    final = ""
    for m in reversed(child.session.messages if child else []):
        text = str(m.get("content") or "")
        if m.get("role") == "assistant" and not m.get("tool_calls") and text.strip() and text.strip() != "[interrupted]":
            final = text
            break
    # errors="replace": a report written through the shell on Windows can be UTF-16 or cp1252, and one bad byte here
    # raised out of the handback (the agent's whole result lost) or replaced the stop it was called from
    kept = sub.report.read_text(encoding="utf-8", errors="replace") if child is not None and sub.report.is_file() else ""
    if not final:
        final = kept
    whole = final
    if kept.strip() and kept.strip() not in final:     # the report it wrote as it went stays; its answer goes under it
        whole = kept.rstrip() + "\n\n## Final answer\n\n" + final
    sub.report.parent.mkdir(parents=True, exist_ok=True)
    sub.report.write_text(whole, encoding="utf-8", newline="")
    config.make_private(sub.report, False)
    return final


def _last_notes(child: Agent | None, n: int = 3) -> str:
    """Its last few progress lines, newest last, for a result that has no final answer."""
    said = [str(m.get("content") or "").strip() for m in (child.session.messages if child else [])
            if m.get("role") == "assistant"]
    said = [x for x in said if x and x != "[interrupted]"][-n:]
    out = "\n\n".join(said)
    return out[-SUMMARY_CHARS:] if len(out) > SUMMARY_CHARS else out


def _progress(child: Agent | None, sub: Sub) -> str:
    """A subagent that did not finish: write what it said and what its tools returned, in order, to
    ~/.autogod/jobs/<chat>/agent-N/progress.md so the main brain can pick up from it. The path, or "" when there was
    nothing or the write failed. Its full conversation is also in sessions/agents, but that is a JSON log."""
    if child is None:
        return ""
    lines = [f"# agent {sub.n}: {sub.title} ({sub.state}{': ' + sub.why if sub.why else ''})", "", "## Task", sub.task, ""]
    names: dict[str, str] = {}
    n = 0
    for m in child.session.messages:
        role = m.get("role")
        if role == "assistant":
            for tc in m.get("tool_calls") or []:
                name, args = qwenstyle.call(tc.get("function") or {})
                names[tc.get("id") or ""] = f"{name} {args[:200]}"
            t = str(m.get("content") or "").strip()
            if t:
                lines += ["## It said", t, ""]
                n += 1
        elif role == "tool":
            t = str(m.get("content") or "").strip()
            if len(t) > PROGRESS_TOOL_CHARS:
                t = t[:PROGRESS_TOOL_CHARS] + f"\n[... {len(t) - PROGRESS_TOOL_CHARS:,} more characters]"
            lines += [f"## Tool: {names.get(m.get('tool_call_id') or '', 'result')}", t, ""]
            n += 1
    if not n:
        return ""
    try:
        if child.incognito:      # an incognito chat's agents leave no progress note either
            return ""
        d = sub.dir
        d.mkdir(parents=True, exist_ok=True)
        f = d / "progress.md"
        f.write_text("\n".join(lines), encoding="utf-8")
        config.make_private(f, False)
        return str(f)
    except OSError:
        return ""


def _live_file(tree: Path) -> Path:
    return tree.parent / (tree.name + ".live")


def _try_lock(f) -> bool:
    """An exclusive lock on an open file, without waiting. It lasts while the handle is open, so it ends with the
    process, crash or not: no stale lock, no process id to look up."""
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(1 << 40)                       # one byte far past the end, as sessions._lock does
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (OSError, ImportError):
        return False


def _hold(tree: Path):
    """Mark a worktree as in use by this running AUTOGOD: the open, locked <worktree>.live file (None when it can't
    be had; the agent runs all the same). /agents clean in one window used to treat a running agent of another
    window as left over from an earlier run and removed the folder it was working in."""
    try:
        f = open(_live_file(tree), "a+b")
    except OSError:
        return None
    if _try_lock(f):
        return f
    f.close()
    return None


def _let_go(sub: Sub) -> None:
    """Its run is over: the worktree is no longer in use."""
    f, sub.live = sub.live, None
    if f is None:
        return
    try:
        f.close()
        if sub.tree is not None:
            _live_file(sub.tree).unlink(missing_ok=True)
    except OSError:
        pass


def _in_use(tree: Path) -> bool:
    """Whether a running AUTOGOD (another window) holds this worktree."""
    p = _live_file(tree)
    if not p.exists():
        return False
    try:
        f = open(p, "a+b")
    except OSError:
        return True                               # it can't even be opened: someone has it
    try:
        return not _try_lock(f)                   # ours for a moment = nobody had it; closing lets it go again
    finally:
        f.close()


async def _save(tree: Path, msg: str) -> tuple[bool, str]:
    """Commit what is in the worktree (minus build junk). (True, "committed"), (True, "") when there was nothing,
    (False, git's words) when the commit failed."""
    # Tracked files first, wherever they live: ADD leaves out every folder named build, dist, target, venv...,
    # which is right for new junk and wrong for a tracked source file in src/build/. Its change was never
    # committed, the result said "no files changed", and removing the worktree then deleted it.
    code, out = await git(tree, "add", "-u", "--", ".")
    if code == 0:
        code, out = await git(tree, *ADD)
    if code != 0:
        return False, out
    if (await git(tree, "diff", "--cached", "--quiet"))[0] == 0:
        return True, ""
    code, out = await git(tree, *(await _commit_args(tree)), "commit", "-q", "-m", msg)
    return (True, "committed") if code == 0 else (False, out)


async def _commit_args(tree: Path) -> list[str]:
    """No hooks on the helper's own commit (a post-commit push would publish every agent/N branch), and a stand-in
    name when git has none set, so the commit never fails for that."""
    args = ["-c", f"core.hooksPath={os.devnull}"]
    if (await git(tree, "config", "user.email"))[0] != 0:
        args += ["-c", "user.name=AUTOGOD", "-c", "user.email=autogod@localhost"]
    return args
