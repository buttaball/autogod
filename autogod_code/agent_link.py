"""The fleet for a Claude seat: AUTOGOD's own agent tool, served to the `claude` CLI as an MCP server on 127.0.0.1.

A Claude seat runs the real CLI with its own tools, so it never had the agent tool the local seats use (Jack,
2026-12-07: "we already have a fucking subagent feature i just need claude to be able to use it too, to orchestrate
my local and anthropic, openai models"). One small HTTP server per chat (per Agent), started on its first Claude turn
and kept while AUTOGOD runs. The path holds a random token, so another program on the machine can't drive it.
The tools call the chat's own Agents, so an agent started here is the same as one the local brain starts: the tray,
/agents, the one fleet ping, the [jobs] note that wakes the chat when it ends.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from typing import TYPE_CHECKING

from .engines import EngineError
from .tool_schemas import MESSAGE_SCHEMA

if TYPE_CHECKING:
    from .agent import Agent

WAIT_DEFAULT = 240           # agent_wait's default seconds: short of any client timeout, call it again for more
START_S = 10                 # how long the server may take to come up

COSTS = {"local": "free (your own GPUs)", "claude": "Claude subscription usage", "codex": "ChatGPT subscription usage"}

INSTRUCTIONS = (
    "AUTOGOD's fleet: hand jobs to subagents on the user's own GPU seats (free) or on cloud seats (Claude, GPT; they "
    "spend subscription usage). Cheapest first: local seats for reading, searching, summarising, drafting, bulk or "
    "mechanical edits and test runs; a cloud seat only for the parts that need judgment. Call seats first to see "
    "what is up.")


class AgentLink:
    def __init__(self, agent: Agent):
        self.agent = agent
        self.token = secrets.token_urlsafe(24)
        self.url = ""
        self._server = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> str:
        """The server's address, starting it the first time. Fails loud: a Claude seat without its fleet says so."""
        async with self._lock:
            if self.url and self._task is not None and not self._task.done():
                return self.url
            import uvicorn
            path = f"/{self.token}/mcp"
            app = self._build().streamable_http_app(streamable_http_path=path, stateless_http=True, json_response=True)
            server = _quiet(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, log_level="critical",
                                            access_log=False, lifespan="on"))
            self._task = asyncio.create_task(server.serve())
            loop = asyncio.get_running_loop()
            end = loop.time() + START_S
            while not server.started:
                if self._task.done() or loop.time() > end:
                    err = self._task.exception() if self._task.done() and not self._task.cancelled() else None
                    server.should_exit = True
                    raise EngineError("Could not start the fleet link for this Claude chat (the local MCP server "
                                      f"that gives Claude the agent tool){f': {err}' if err else ''}.")
                await asyncio.sleep(0.02)
            port = server.servers[0].sockets[0].getsockname()[1]
            self._server, self.url = server, f"http://127.0.0.1:{port}{path}"
            return self.url

    def close(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        self.url = ""

    def _build(self):
        from mcp.server.mcpserver import MCPServer
        # MCPServer() calls logging.basicConfig with a stderr handler: under the full-screen app any library's log
        # line would print over the screen. Put the root logger back the way it was and keep the SDK quiet.
        root = logging.getLogger()
        handlers, level = root.handlers[:], root.level
        try:
            mcp = MCPServer("autogod", instructions=INSTRUCTIONS, log_level="CRITICAL")
        finally:
            root.handlers[:], root.level = handlers, level
        logging.getLogger("mcp").setLevel(logging.CRITICAL)
        agent = self.agent

        @mcp.tool(description=(
            "Every seat a subagent can run on: id, model, what it costs, and whether its card is up. Local seats are "
            "free; claude and codex seats spend subscription usage. Also how many agents are running now."))
        async def seats() -> str:
            from .engines.turn import RUNNERS
            from . import config
            rows = []
            for sid, s in agent.cfg.seats.items():
                if s.provider != "local" and s.provider not in RUNNERS:
                    continue                       # no runner (gemini): a subagent can't run there
                up = await agent.agents._card_is_up(sid) if s.provider == "local" else None
                state = {True: "up", False: "OFF"}.get(up, "")
                kind = "any free local card (the default)" if sid == config.FREE else (s.model or "local model")
                rows.append(f"{sid}: {s.label} · {kind} · {COSTS.get(s.provider, s.provider)}"
                            + (f" · {state}" if state else ""))
            live = agent.agents.live()
            rows.append(f"{live} of {agent.agents.cfg.max} agents running or waiting now.")
            return "\n".join(rows)

        @mcp.tool(name="agent", description=(
            "Hand a job to a subagent. It starts in the background at once and returns its number. task = full "
            "instructions for a fresh model that has seen none of this chat: the goal, the files, what done looks "
            "like and how to check it. title = 3 to 6 words. seat = a seat id from the seats tool; leave it empty for "
            "any free local card (free, the default). Pin a cloud seat (opus, sonnet, gpt-sol, ...) only for parts "
            "that need judgment. git_copy = true gives it its own git worktree and branch agent/N to merge after "
            "(default: it works in this folder). priority = high (you are waiting on it), normal, low. Its result "
            "comes back as a [jobs] message after your turn ends, or call agent_wait to block for it now. Up to 8 at "
            "once; split a big job into independent parts and start them together."))
        async def agent_start(task: str, title: str, seat: str = "", git_copy: bool = False,
                              priority: str = "normal") -> str:
            return (await agent.tools.t_agent(task, title, git_copy, priority, seat)).text

        @mcp.tool(description=(
            f"Wait for subagent n to finish and return its result (its summary, files changed, report path). Waits at "
            f"most timeout_s seconds (default {WAIT_DEFAULT}); if it is still running, says so: call again. A result "
            "taken here does not come back again as a [jobs] message."))
        async def agent_wait(n: int, timeout_s: int = WAIT_DEFAULT) -> str:
            sub = agent.agents.subs.get(int(n))
            if sub is None or sub.job is None:
                return f"Error: there is no agent {n} in this chat. agents lists them."
            job = sub.job
            if job._task is not None and not job._task.done():
                await asyncio.wait({job._task}, timeout=max(1, min(int(timeout_s or WAIT_DEFAULT), 3600)))
            if job.status == "running":
                return f"agent {n} is still {sub.state}. Call agent_wait again, or end your turn and its result comes back as a [jobs] message."
            head = f"job {job.id} ("
            notes = [e for e in agent.events if e.startswith(head)]
            agent.events[:] = [e for e in agent.events if not e.startswith(head)]   # taken here: no wake turn for it
            return notes[0] if notes else str(getattr(job.result, "text", "") or f"agent {n} ended ({job.status}).")

        @mcp.tool(description="This chat's subagents: one line each, with state and working time.")
        async def agents() -> str:
            return agent.agents.describe()

        @mcp.tool(name="message", description=MESSAGE_SCHEMA["function"]["description"] + (
            " action = list or send; to = a session id from list, or words from its title; text = the whole message "
            "(it can't see this chat)."))
        async def message(action: str, to: str = "", text: str = "") -> str:
            return (await agent.tools.t_message(action, to, text)).text

        return mcp


def _quiet(cfg):
    """uvicorn's Server without its signal handlers: it runs inside AUTOGOD's own loop, and Ctrl+C is the app's."""
    import uvicorn

    class Quiet(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield
    return Quiet(cfg)
