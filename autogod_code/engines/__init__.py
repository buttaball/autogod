"""Engine seats: an official CLI (claude, codex) runs the whole agent loop and its own tools; AUTOGOD only shows it.

An EngineRun starts the CLI as a subprocess in the chat's folder, reads its JSONL output line by line, and hands each
event to a Parser (one per CLI, in claude.py and codex.py). The parser turns events into calls on the same hooks the
local agent loop uses (step_start, text, reasoning, tool_start, tool_end, stats, notice), so the screen needs nothing new.

Failing loud is the rule here: a CLI that is missing, not logged in, or exits badly raises EngineError with the problem
and the fix. Nothing falls back to another engine.
"""
from __future__ import annotations

import asyncio
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..updater import NOWINDOW, _kill_tree

STDOUT_LIMIT = 32 * 1024 * 1024   # one JSONL line can hold a whole file read, so the default 64 KB reader limit is too small
JUNK_KEEP = 20                    # lines that were not JSON, kept so an error message can show them
STDERR_KEEP = 4000                # chars of stderr kept for an error message


class EngineError(RuntimeError):
    """The engine could not do the turn. The message says what went wrong and how to fix it."""


@dataclass
class EngineResult:
    session_id: str = ""      # pass back next turn to continue the same conversation
    text: str = ""            # the final answer
    input_tokens: int = 0     # prompt tokens that were not served from the cache
    cached_tokens: int = 0    # prompt tokens read from the cache
    output_tokens: int = 0
    cost_usd: float = 0.0     # only when the CLI reports one (claude does, and it is the list price, not what the plan charges)
    cost_total: bool = False  # cost_usd is the CLI session's running total, not this turn's cost (claude: engines/turn.py)
    requests: int = 0


@dataclass
class Parser:
    """Base for the two CLI parsers. feed() takes one decoded JSON event; finish() returns the result or raises."""
    hooks: Any
    seat: str = ""
    model: str = ""
    session_id: str = ""
    junk: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.setup()

    def setup(self) -> None:
        """Each parser starts its own bookkeeping here."""

    def feed(self, event: dict) -> None:
        raise NotImplementedError

    def finish(self) -> EngineResult:
        raise NotImplementedError

    def stats(self, ctx_used: int, prompt_n: int, cached_n: int, pred_n: int, requests: int,
              n_ctx: int = 0, plan: str = "") -> None:
        from ..agent import Stats      # late: agent.py will import this package, so a top-level import would loop
        self.hooks.stats(Stats(seat=self.seat, model=self.model, ctx_used=ctx_used, prompt_n=prompt_n,
                               cached_n=cached_n, pred_n=pred_n, requests=requests, n_ctx=n_ctx, plan=plan))


def find_cli(name: str, install: str) -> str:
    """The full path of a CLI, or an error that says how to install it. On Windows npm installs a .cmd shim."""
    path = shutil.which(name)
    if not path:
        raise EngineError(f"The {name} CLI was not found on PATH. Install it ({install}) and open a new terminal.")
    return path


def clean_env(drop: tuple[str, ...]) -> dict[str, str]:
    """The environment for the child, minus keys that would make it bill an API account instead of the subscription."""
    return {k: v for k, v in os.environ.items() if k not in drop}


def with_hint(name: str, text: str, login_cmd: str) -> str:
    """Add the fix when the text reads like a login problem."""
    low = text.lower()
    if any(w in low for w in ("not logged in", "please run /login", "log in", "login", "401", "unauthorized", "authenticat")):
        return f"{text}\nFix: run `{login_cmd}` in a terminal to sign {name} in, then try again."
    return text


class EngineRun:
    """One CLI call. run() returns the EngineResult; cancelling the task kills the CLI and everything it started."""

    def __init__(self, name: str, argv: list[str], parser: Parser, prompt: str, cwd: Path | str,
                 env: dict[str, str] | None = None, login_cmd: str = ""):
        self.name = name
        self.argv = argv
        self.parser = parser
        self.prompt = prompt          # sent on stdin: a long or quoted prompt cannot be mangled by the Windows command line
        self.cwd = str(cwd)
        self.env = env
        self.login_cmd = login_cmd or f"{name} login"
        self.stderr = ""

    async def run(self) -> EngineResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.argv, cwd=self.cwd, env=self.env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=STDOUT_LIMIT,
                creationflags=NOWINDOW if os.name == "nt" else 0, start_new_session=os.name != "nt")
        except OSError as e:
            raise EngineError(f"Could not start {self.name} ({self.argv[0]}): {e}") from e
        err_task = asyncio.ensure_future(self._drain_stderr(proc))
        try:
            await self._send_prompt(proc)
            await self._read_events(proc)
            code = await proc.wait()
            await err_task
        finally:
            if proc.returncode is None:       # cancelled (Esc) or failed mid-way: stop the whole tree, not just the shim
                _kill_tree(proc)
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except (asyncio.TimeoutError, asyncio.CancelledError, OSError):
                    pass
            if not err_task.done():
                err_task.cancel()
        if code != 0:
            raise EngineError(self._why(f"{self.name} exited with code {code}."))
        try:
            return self.parser.finish()
        except EngineError as e:
            raise EngineError(self._why(str(e))) from None

    async def _send_prompt(self, proc) -> None:
        try:
            proc.stdin.write(self.prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()        # closing it is what stops codex waiting for more input
        except (BrokenPipeError, ConnectionResetError):
            pass                      # the CLI quit before reading; its exit code and stderr tell why

    async def _read_events(self, proc) -> None:
        import json
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                self.parser.junk = (self.parser.junk + [line])[-JUNK_KEEP:]
                continue
            if isinstance(event, dict):
                self.parser.feed(event)

    async def _drain_stderr(self, proc) -> None:
        data = await proc.stderr.read()
        self.stderr = data.decode("utf-8", errors="replace")[-STDERR_KEEP:]

    def _why(self, head: str) -> str:
        parts = [head]
        if self.stderr.strip():
            parts.append(f"stderr: {self.stderr.strip()}")
        if self.parser.junk:
            parts.append("output that was not JSON: " + " | ".join(self.parser.junk[-5:]))
        return with_hint(self.name, "\n".join(parts), self.login_cmd)


def short_args(name: str, args: dict) -> str:
    """The one argument worth showing on a tool card: a file name, a command, a pattern."""
    for key in ("file_path", "path", "notebook_path"):
        if isinstance(args.get(key), str) and args[key]:
            # split on both slashes by hand: a C:\work\note.txt path can reach a Linux host (a chat or recording
            # from the Windows box), and Path().name there would return the whole string
            return args[key].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or args[key]
    for key in ("command", "pattern", "query", "url", "description", "prompt"):
        if isinstance(args.get(key), str) and args[key]:
            return " ".join(args[key].split())[:80]
    return ""
