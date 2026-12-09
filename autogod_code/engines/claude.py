"""The claude engine: `claude -p` with stream-json in and out, one live process per chat that takes turn after turn.

A fresh process per turn cost ~3.6 s before the model even started (the MCP servers boot every time; measured
2026-11-30 on the gaming PC with Chrome + Windows-MCP). A live one starts its next turn in ~0.2 s. It is started again with
`--resume` when the model, effort, permissions, MCP servers or folder change, after Esc or an error (the process is
killed), and when the chat's saved session is not the one it holds. Switching chats or leaving AUTOGOD stops it.

Jack chose "brain only, no connectors" (2026-11-18): a strict MCP config drops Claude Code's own connector tool lists
(a chat otherwise starts near 141K tokens) while CLAUDE.md still loads, because that is not an MCP thing. The config is
not empty any more: it holds the servers under mcp_servers in config.yaml, the same ones the local seats get (Chrome,
the desktop), so a Claude seat can drive them too (Jack, 2026-11-30: "it should be able to ALREADY do chrome control").
"""
from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from ..updater import NOWINDOW, _kill_tree
from . import (JUNK_KEEP, STDERR_KEEP, STDOUT_LIMIT, EngineError, EngineResult, Parser, clean_env, find_cli,
               short_args, with_hint)

EFFORTS = ("low", "medium", "high", "xhigh", "max")
INSTALL = "npm i -g @anthropic-ai/claude-code"
LIVE_MAX = 3                 # live processes kept at once (each holds its own MCP servers); the oldest goes first


def empty_mcp_config() -> Path:
    """A JSON file with no MCP servers, written once and reused."""
    path = Path(tempfile.gettempdir()) / "autogod-engines" / "claude-empty-mcp.json"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8", newline="")
    return path


def mcp_config(servers: dict | None, links: dict | None = None) -> Path:
    """The strict MCP config for a turn: config.yaml's mcp_servers in Claude Code's shape, rewritten every turn (a
    changed config.yaml counts on the next turn). No servers = the empty file. links = HTTP servers by name (the
    chat's fleet link, agent_link.py): their address holds a chat's token, so that file is named by its content and
    one chat never gets another's."""
    out = {}
    for name, c in (servers or {}).items():
        cmd = c.get("command")
        cmd = cmd.split() if isinstance(cmd, str) else [str(x) for x in cmd or []]
        if not cmd:
            raise EngineError(f"mcp_servers.{name} in config.yaml has no command.")
        out[name] = {"command": cmd[0], "args": cmd[1:], **({"env": c["env"]} if isinstance(c.get("env"), dict) else {})}
    for name, url in (links or {}).items():
        out[name] = {"type": "http", "url": url}
    if not out:
        return empty_mcp_config()
    body = json.dumps({"mcpServers": out})
    name = f"claude-mcp-{hashlib.sha1(body.encode()).hexdigest()[:12]}.json" if links else "claude-mcp.json"
    path = Path(tempfile.gettempdir()) / "autogod-engines" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="")
    return path


def build_argv(exe: str, model: str, effort: str, session_id: str = "", bypass: bool = False,
               mcp_config: Path | str | None = None) -> list[str]:
    """The command line. Messages are not on it: each goes in on stdin as one stream-json line."""
    if effort and effort not in EFFORTS:
        raise EngineError(f"claude effort must be one of {', '.join(EFFORTS)}, not {effort!r}.")
    argv = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--input-format", "stream-json"]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    if session_id:
        argv += ["--resume", session_id]
    argv += ["--permission-mode", "bypassPermissions" if bypass else "auto",
             "--strict-mcp-config", "--mcp-config", str(mcp_config or empty_mcp_config())]
    return argv


def claude_run(prompt: str, cwd: Path | str, hooks, model: str, effort: str, session_id: str = "",
               bypass: bool = False, seat: str = "claude", mcp_servers: dict | None = None, chat: str = "",
               links: dict | None = None) -> LiveTurn:
    argv = build_argv(find_cli("claude", INSTALL), model, effort, "", bypass, mcp_config(mcp_servers, links))
    parser = ClaudeParser(hooks=hooks, seat=seat, model=model)
    return LiveTurn(chat or str(cwd), argv, str(cwd), session_id, parser, prompt)


class LiveClaude:
    """One `claude -p` process that stays up between turns."""

    def __init__(self, argv: list[str], cwd: str, session_id: str):
        self.argv, self.cwd, self.session_id = argv, cwd, session_id
        self.proc = None
        self.stderr = ""
        self.err_task = None
        self.busy = False            # mid-turn: never the one closed to make room

    def fits(self, argv: list[str], cwd: str, session_id: str) -> bool:
        return (self.proc is not None and self.proc.returncode is None and argv == self.argv and cwd == self.cwd
                and session_id == self.session_id)

    async def start(self) -> None:
        argv = self.argv + (["--resume", self.session_id] if self.session_id else [])
        try:
            # ANTHROPIC_API_KEY in the environment would make claude bill the API account instead of the subscription
            self.proc = await asyncio.create_subprocess_exec(
                *argv, cwd=self.cwd, env=clean_env(("ANTHROPIC_API_KEY",)), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=STDOUT_LIMIT,
                creationflags=NOWINDOW if os.name == "nt" else 0, start_new_session=os.name != "nt")
        except OSError as e:
            raise EngineError(f"Could not start claude ({argv[0]}): {e}") from e
        self.err_task = asyncio.ensure_future(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        while True:
            chunk = await self.proc.stderr.read(4096)
            if not chunk:
                return
            self.stderr = (self.stderr + chunk.decode("utf-8", errors="replace"))[-STDERR_KEEP:]

    async def turn(self, prompt: str, parser: Parser) -> EngineResult:
        line = json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False)
        try:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                                        # it already quit; the read below says why
        while True:
            raw = await self.proc.stdout.readline()
            if not raw:                                 # it quit before the turn's result
                try:
                    code = await asyncio.wait_for(self.proc.wait(), 5)
                except asyncio.TimeoutError:
                    code = None
                if self.err_task is not None:
                    await asyncio.wait([self.err_task], timeout=2)
                raise EngineError(self._why(parser, f"claude exited with code {code} before it answered."))
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except ValueError:
                parser.junk = (parser.junk + [text])[-JUNK_KEEP:]
                continue
            if not isinstance(event, dict):
                continue
            parser.feed(event)
            if event.get("type") == "result":
                try:
                    return parser.finish()
                except EngineError as e:
                    raise EngineError(self._why(parser, str(e))) from None

    def _why(self, parser: Parser, head: str) -> str:
        parts = [head]
        if self.stderr.strip():
            parts.append(f"stderr: {self.stderr.strip()}")
        if parser.junk:
            parts.append("output that was not JSON: " + " | ".join(parser.junk[-5:]))
        return with_hint("claude", "\n".join(parts), "claude /login")

    def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            _kill_tree(self.proc)
        if self.err_task is not None and not self.err_task.done():
            self.err_task.cancel()


LIVE: dict[str, LiveClaude] = {}     # chat -> its live process, oldest first


class LiveTurn:
    """One turn on the chat's live process, started (or started again) as needed. run() returns the EngineResult;
    cancelling it kills the process, and the next turn starts a new one that resumes the session."""

    def __init__(self, chat: str, argv: list[str], cwd: str, session_id: str, parser: Parser, prompt: str):
        self.chat, self.argv, self.cwd, self.session_id = chat, argv, cwd, session_id
        self.parser, self.prompt = parser, prompt

    async def run(self) -> EngineResult:
        live = LIVE.pop(self.chat, None)
        if live is not None and not live.fits(self.argv, self.cwd, self.session_id):
            live.close()
            live = None
        if live is None:
            live = LiveClaude(self.argv, self.cwd, self.session_id)
            await live.start()
        LIVE[self.chat] = live                          # newest last, so the oldest is the one dropped
        while len(LIVE) > LIVE_MAX:
            # the oldest one not in a turn: a Claude chat waiting on its Claude subagents must not be cut off. All
            # busy = more than LIVE_MAX for a while; each subagent's process is closed when it ends (subagents.py)
            idle = next((c for c, lv in LIVE.items() if c != self.chat and not lv.busy), None)
            if idle is None:
                break
            close_live(idle)
        live.busy = True
        try:
            res = await live.turn(self.prompt, self.parser)
        except BaseException:
            close_live(self.chat)                       # Esc, a crash, a bad result: never reuse a process mid-state
            raise
        finally:
            live.busy = False
        live.session_id = res.session_id
        return res


def close_live(chat: str) -> None:
    """Stop a chat's live process, if it has one."""
    live = LIVE.pop(chat, None)
    if live is not None:
        live.close()


@atexit.register
def close_all() -> None:
    for chat in list(LIVE):
        close_live(chat)


def _tool_text(content) -> str:
    """A tool_result's content is a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


# Jack, 2026-11-30: "majority use 1M token context models, so assume that". The context meter's size for a Claude seat
# until the CLI's result event names the real one (modelUsage.<model>.contextWindow), which is then used from then on.
CLAUDE_CONTEXT_WINDOW = 1_000_000
_real_window: dict[str, int] = {}          # seat label -> the window the CLI last reported


class ClaudeParser(Parser):
    def setup(self) -> None:
        self.plan = ""
        self.open: dict[str, tuple] = {}       # tool_use_id -> (handle, head)
        self.streamed: set[str] = set()        # message ids whose text already went out as deltas
        self.msg_id = ""
        self.last_text = ""
        self.final: dict | None = None
        self.tot_in = self.tot_cached = self.tot_out = self.requests = 0
        self.ctx = 0

    def feed(self, ev: dict) -> None:
        kind = ev.get("type")
        if ev.get("parent_tool_use_id"):        # a sub-agent's own steps: its parent tool card stands for them
            return
        if kind == "system" and ev.get("subtype") == "init":
            self.session_id = ev.get("session_id") or self.session_id
        elif kind == "stream_event":
            self._stream(ev.get("event") or {})
        elif kind == "assistant":
            self._assistant(ev.get("message") or {})
        elif kind == "user":
            self._user(ev.get("message") or {})
        elif kind == "rate_limit_event":
            self._rate_limit(ev.get("rate_limit_info") or {})
        elif kind == "result":
            self.final = ev
            self.session_id = ev.get("session_id") or self.session_id
            wins = [int(m.get("contextWindow") or 0) for m in (ev.get("modelUsage") or {}).values() if isinstance(m, dict)]
            if any(wins):
                _real_window[self.seat] = max(wins)

    def _stream(self, e: dict) -> None:
        t = e.get("type")
        if t == "message_start":
            self.msg_id = (e.get("message") or {}).get("id", "")
            self.hooks.step_start()
        elif t == "content_block_delta":
            d = e.get("delta") or {}
            if d.get("type") == "text_delta" and d.get("text"):
                self.streamed.add(self.msg_id)
                self.hooks.text(d["text"])
            elif d.get("type") == "thinking_delta" and d.get("thinking"):
                self.hooks.reasoning(d["thinking"])
        elif t == "message_delta":
            u = e.get("usage") or {}
            fresh = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            cached = u.get("cache_read_input_tokens", 0)
            self.requests += 1
            self.tot_in += fresh
            self.tot_cached += cached
            self.tot_out += u.get("output_tokens", 0)
            self.ctx = fresh + cached
            self.stats(self.ctx, self.tot_in, self.tot_cached, self.tot_out, self.requests,
                       _real_window.get(self.seat, CLAUDE_CONTEXT_WINDOW), self.plan)

    def _assistant(self, msg: dict) -> None:
        for b in msg.get("content") or []:
            if b.get("type") == "text":
                self.last_text = b.get("text", "")
                if msg.get("id") not in self.streamed and self.last_text:     # partial messages were off or skipped it
                    self.hooks.text(self.last_text)
            elif b.get("type") == "tool_use":
                args = b.get("input") or {}
                head = f"{b.get('name', 'tool')} {short_args(b.get('name', ''), args)}".strip()
                handle = self.hooks.tool_start(b.get("name", "tool"), json.dumps(args))
                self.open[b.get("id", "")] = (handle, head, time.monotonic())

    def _user(self, msg: dict) -> None:
        from ..tools import Result
        content = msg.get("content")
        if not isinstance(content, list):
            return
        for b in content:
            if b.get("type") != "tool_result":
                continue
            handle, head, _ = self.open.pop(b.get("tool_use_id", ""), (None, "", 0))
            if handle is None:
                continue
            bad = bool(b.get("is_error"))
            self.hooks.tool_end(handle, Result(_tool_text(b.get("content")), ok=not bad,
                                               status="FAILED" if bad else "OK", head=head))

    def _rate_limit(self, info: dict) -> None:
        status = info.get("status", "")
        at = time.strftime("%I:%M %p", time.localtime(info["resetsAt"])).lstrip("0") if info.get("resetsAt") else ""
        window = str(info.get("rateLimitType", "")).replace("_", " ")
        word = "ok" if status == "allowed" else status.replace("_", " ")
        self.plan = f"plan: {word}" + (f", {window}" if window else "") + (f" resets {at}" if at else "")
        self.stats(self.ctx, self.tot_in, self.tot_cached, self.tot_out, self.requests,
                   _real_window.get(self.seat, CLAUDE_CONTEXT_WINDOW), self.plan)
        if status == "allowed":
            return
        when = f" Resets at {at}." if at else ""
        level = "warn" if status == "allowed_warning" else "error"
        self.hooks.notice(f"Claude plan limit ({window}): {status.replace('_', ' ')}.{when}", level)

    def finish(self) -> EngineResult:
        r = self.final
        if r is None:
            raise EngineError("claude ended without a result. It may have crashed or been stopped.")
        if r.get("is_error"):
            raise EngineError(f"claude reported an error: {r.get('result') or r.get('subtype') or 'unknown'}")
        u = r.get("usage") or {}
        return EngineResult(
            session_id=self.session_id, text=r.get("result") or self.last_text,
            input_tokens=u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0),
            cached_tokens=u.get("cache_read_input_tokens", 0), output_tokens=u.get("output_tokens", 0),
            cost_usd=float(r.get("total_cost_usd") or 0), requests=self.requests or int(r.get("num_turns") or 0))
