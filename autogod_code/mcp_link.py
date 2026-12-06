"""MCP servers as tools (Claude Code's plug-ins: Chrome, Gmail...). Opt-in: only the servers listed under mcp_servers in
config.yaml, and only the tools each lists (small local models pick tools worse from a long list):

    mcp_servers:
      chrome:
        command: ["cmd", "/c", "C:\\\\Users\\\\you\\\\bin\\\\chrome-mcp.cmd"]   # a stdio server (the same launcher Claude Code uses)
        tools: [list_pages, navigate_page, take_snapshot, click, fill]  # leave out = every tool it has
        trust: [take_snapshot, navigate_page]                           # run without asking

The browser and mail follow danger.py's rules: Chrome runs freely except a click on Buy / Send / Delete-style buttons,
typing into a password or card field, or an upload; Gmail asks only to send. Any other server's tool runs when the
server marks it read-only or the config trusts it, and asks otherwise. The model sees them as mcp__<server>__<tool>.

Each server is held open by its own task for the app's life (the SDK's contexts must close in the task that opened
them), started in the background: a slow server never holds up the chat, and its tools join once it's ready. The
server's stderr goes to ~/.autogod/mcp-<name>.log, never the screen. A picture that comes back (a screenshot) goes to
a seat that can see, held in memory only (vision.mem_ref); a seat that can't is told to use a text tool instead.
"""
from __future__ import annotations

import asyncio
import copy
import re
from pathlib import Path
from typing import Any

from . import danger

PREFIX = "mcp__"
START_TIMEOUT = 90          # seconds a server may take to start (npx may fetch the package first)
CALL_TIMEOUT = 120          # seconds one tool call may take
OUT_CHARS = 12_000   # what the model sees of one result: a browser page read at 30K chars filled a 131K context in a
                     # few steps (2026-11-07). The whole result is kept in a file it can read on from (save_full).


def tool_name(server: str, tool: str) -> str:
    return f"{PREFIX}{server}__{tool}"


def split_name(name: str) -> tuple[str, str]:
    """mcp__chrome__click -> ("chrome", "click")."""
    rest = name[len(PREFIX):]
    server, _, tool = rest.partition("__")
    return server, tool


def is_mcp(name: str) -> bool:
    return name.startswith(PREFIX)


def squeeze(text: str) -> str:
    """Page text without the padding: trailing spaces, runs of spaces and tabs, and runs of blank lines. A browser
    snapshot is often a third whitespace (indentation is kept, so code results survive), and every character of it is paid for in context."""
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", text)     # inside a line only: indentation is left alone
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def save_full(text: str, name: str) -> str:
    """Keep a result that was cut, whole, in ~/.autogod/out (private, the newest 50 kept). Its path, or "" on trouble."""
    import time

    from . import config
    try:
        d = config.HOME / "out"
        d.mkdir(parents=True, exist_ok=True)
        config.make_private(d, True)
        f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000:03d}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', name)[:60]}.txt"
        f.write_text(text, encoding="utf-8")
        config.make_private(f, False)
        for old in sorted(d.glob("*.txt"))[:-50]:
            old.unlink(missing_ok=True)
        return str(f)
    except OSError:
        return ""


class Server:
    def __init__(self, name: str, cfg: dict):
        self.name, self.cfg = name, cfg
        self.session: Any = None
        self.tools: list[Any] = []
        self.error = ""
        self.page = ""        # the newest browser snapshot (uid lines), so a click can be checked by its button's label
        self.ready = asyncio.Event()

    @property
    def state(self) -> str:
        return "up" if self.session is not None else ("failed" if self.error else "starting")


def warm() -> None:
    """Import the MCP SDK (the launch agreement starts this on its preload thread, so it is usually done by YES)."""
    import mcp  # noqa: F401
    import mcp.client.stdio  # noqa: F401


async def _roots(_ctx) -> Any:
    """The working folder is the server's root. Without one, chrome-devtools-mcp kept its file tools (screenshots,
    downloads) in the temp folder (a family member's PC, 2026-11-28)."""
    from mcp import types
    here = Path.cwd()
    return types.ListRootsResult(roots=[types.Root(uri=here.as_uri(), name=here.name or str(here))])


class MCP:
    def __init__(self, servers: dict[str, dict], log_dir: Path):
        self.servers = {n: Server(n, c) for n, c in (servers or {}).items() if isinstance(c, dict)}
        self.log_dir = log_dir
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    # -- life ----------------------------------------------------------------------------------------------------------
    def start(self) -> None:
        for s in self.servers.values():
            self.tasks.append(asyncio.create_task(self._hold(s)))

    async def _hold(self, s: Server) -> None:
        try:
            await asyncio.to_thread(warm)            # the SDK takes ~1 s to import: on the loop it froze the first draw
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            cmd = s.cfg.get("command")
            cmd = cmd.split() if isinstance(cmd, str) else list(cmd or [])
            if not cmd:
                raise ValueError("no command in its config")
            self.log_dir.mkdir(parents=True, exist_ok=True)
            params = StdioServerParameters(command=str(cmd[0]), args=[str(x) for x in cmd[1:]],
                                           env=s.cfg.get("env") if isinstance(s.cfg.get("env"), dict) else None)
            with open(self.log_dir / f"mcp-{s.name}.log", "a", encoding="utf-8") as err:
                async with stdio_client(params, errlog=err) as (r, w),                         ClientSession(r, w, list_roots_callback=_roots) as session:
                    await asyncio.wait_for(session.initialize(), START_TIMEOUT)
                    listed = (await asyncio.wait_for(session.list_tools(), START_TIMEOUT)).tools
                    allow = s.cfg.get("tools")
                    s.tools = [t for t in listed if not allow or t.name in allow]
                    s.session = session
                    s.ready.set()
                    await self.stop_event.wait()
        except Exception as e:                       # a server that won't start must never take the app down
            while isinstance(e, BaseExceptionGroup) and e.exceptions:   # the SDK's task groups wrap the real error
                e = e.exceptions[0]
            s.error = (f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)[:300]
        finally:
            s.session = None
            s.ready.set()

    async def stop(self) -> None:
        self.stop_event.set()
        for t in self.tasks:
            try:
                await asyncio.wait_for(t, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                t.cancel()

    async def wait_ready(self, secs: float) -> None:
        """Give starting servers up to secs to come up (a slow one is simply left out until it does)."""
        pending = [s.ready.wait() for s in self.servers.values() if not s.ready.is_set()]
        if pending:
            try:
                await asyncio.wait_for(asyncio.gather(*pending), secs)
            except asyncio.TimeoutError:
                pass

    # -- the model's side -------------------------------------------------------------------------------------------------
    def schemas(self, why: dict) -> list[dict]:
        """Every ready server's allowed tools as function schemas, each with the why every call carries."""
        out = []
        for s in self.servers.values():
            if s.session is None:
                continue
            for t in s.tools:
                params = copy.deepcopy(t.input_schema or {"type": "object", "properties": {}})
                params.pop("$schema", None)
                params["properties"] = {"why": why, **(params.get("properties") or {})}
                params["required"] = ["why", *(params.get("required") or [])]
                desc = re.sub(r"\s+", " ", t.description or t.name).strip()[:600]
                out.append({"type": "function", "function": {
                    "name": tool_name(s.name, t.name), "description": f"[{s.name}] {desc}", "parameters": params}})
        return out

    def unavailable(self, name: str) -> str:
        """Why this call can't run right now ("" when it can): checked before anyone is asked to approve it."""
        server, tool = split_name(name)
        s = self.servers.get(server)
        if s is None or s.session is None:
            why = f" ({s.error})" if s is not None and s.error else ""
            return f"Error: the {server} server isn't running{why}."
        if not any(t.name == tool for t in s.tools):
            return f"Error: {server} has no tool named {tool} (or it's not enabled in the config)."
        return ""

    def needs_ok(self, server: str, tool: str, args: dict | None = None) -> str:
        """Why this call asks first ("" = run it). The browser and mail follow danger.py's rules; a server those rules
        don't know asks unless it marks the tool read-only or the config trusts it."""
        s = self.servers.get(server)
        if s is None:
            return f"acts outside AUTOGOD: {server}"
        if tool in (s.cfg.get("trust") or []):
            return ""
        if (why := danger.mcp(server, tool, args or {}, s.page)) is not None:
            return why
        t = next((x for x in s.tools if x.name == tool), None)
        ro = bool(t is not None and t.annotations is not None and t.annotations.read_only_hint)
        return "" if ro else f"acts outside AUTOGOD: {server} (a server the rules don't know yet)"

    async def call(self, name: str, args: dict, see: bool = False) -> tuple[str, bool, list[dict]]:
        """(text for the model, ok, picture references). see = the seat takes images. Never raises."""
        if why := self.unavailable(name):
            return why, False, []
        server, tool = split_name(name)
        s = self.servers[server]
        try:
            res = await asyncio.wait_for(s.session.call_tool(tool, {k: v for k, v in args.items() if k != "why"}),
                                         CALL_TIMEOUT)
        except asyncio.TimeoutError:
            return f"Error: {server} didn't answer {tool} within {CALL_TIMEOUT} s.", False, []
        except Exception as e:
            return f"Error: {server} {tool} failed: {type(e).__name__}: {e}"[:600], False, []
        parts, pics = [], []
        for c in res.content or []:
            text = getattr(c, "text", None)
            if text is not None:
                parts.append(text)
            elif getattr(c, "type", "") == "image":
                if not see:
                    parts.append("[an image came back, but this brain can't see images: use a text tool like take_snapshot]")
                    continue
                try:
                    import base64

                    from . import vision
                    ref = vision.mem_ref(base64.b64decode(c.data), getattr(c, "mime_type", "") or "image/png", tool)
                    pics.append(ref)
                    parts.append(f"[{ref['w']}x{ref['h']} picture attached]")
                except Exception as e:
                    parts.append(f"[an image came back but couldn't be prepared: {type(e).__name__}]")
            else:
                parts.append(f"[{getattr(c, 'type', 'content')} content]")
        if "uid=" in (whole := "\n".join(parts)):
            s.page = whole
        text = squeeze(whole) or "(no output)"
        if len(text) > OUT_CHARS:
            where = save_full(text, f"{server}-{tool}")
            text = text[:OUT_CHARS] + (f"\n[... {len(text) - OUT_CHARS:,} more characters cut. The whole result is "
                                       f"saved at {where}: read it with offset to see the rest, or grep it.]"
                                       if where else f"\n[... {len(text) - OUT_CHARS:,} more characters cut]")
        return text, not bool(res.is_error), pics

    def status(self) -> str:
        """One line per server for /mcp."""
        if not self.servers:
            return "No MCP servers are set up (mcp_servers in ~/.autogod/config.yaml)."
        return "\n".join(f"{s.name}: {s.state}" + (f", {len(s.tools)} tools" if s.session is not None else "")
                         + (f" ({s.error})" if s.error else "") for s in self.servers.values())
