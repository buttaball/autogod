"""Plain terminal mode (`autogod-code --plain`): the same loop with no full-screen UI."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from . import config, mcp_link
from .agent import Agent, Stats
from .llm import Client, SeatDown
from .tools import Ask, Result, open_artifact

DIM, ACC, RST, BOLD = "\x1b[2m", "\x1b[38;2;185;217;236m", "\x1b[0m", "\x1b[1m"


class PlainHooks:
    def __init__(self):
        self.mode = ""

    def _w(self, s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    def step_start(self):
        self.mode = ""

    def reading(self, done, total):
        self._w(f"\r{DIM}reading prompt {done * 100 // total}% ({done:,} of {total:,} tokens){RST}\x1b[K")
        self.mode = "p"

    def reasoning(self, d):
        if self.mode != "r":
            self._w(f"\n{DIM}thinking: ")
            self.mode = "r"
        self._w(d)

    def text(self, d):
        if self.mode != "t":
            self._w(f"{RST}\n{ACC}AUTOGOD{RST} ")
            self.mode = "t"
        self._w(d)

    def step_end(self, msg):
        self._w(RST + "\n")

    def tool_start(self, name, args):
        self._w(f"{ACC}> {name}{RST} {DIM}{args[:200]}{RST}\n")
        return name

    def tool_end(self, h, r: Result):
        first = r.text.strip().splitlines()[0][:160] if r.text.strip() else ""
        self._w(f"  {r.head}: {BOLD}{r.status}{RST} {DIM}{first}{RST}\n")
        if why := open_artifact(r):
            self._w(f"  {why}\n")

    async def ask(self, req: Ask) -> str:
        warn = f"  !! {req.warning} !!\n" if req.warning else ""
        self._w(f"\n{BOLD}{req.title}{RST}\n{warn}{req.detail}\n")
        opts = "[y] approve  [n] deny" + ("  [a] allow for this session" if req.allow_session else "")
        while True:
            try:
                a = (await asyncio.to_thread(input, opts + " > ")).strip().lower()
            except EOFError:            # input closed (piped, or ctrl+d): nobody can say yes, so it's a no
                return "no"
            if a in ("y", "yes"):
                return "yes"
            if a in ("n", "no", ""):
                return "no"
            if a in ("a", "always") and req.allow_session:
                return "always"

    def stats(self, s: Stats):
        pass

    def notice(self, text, level="info"):
        self._w(f"{ACC}{text}{RST}\n")


def _say(s: str) -> None:
    sys.stdout.write(s + chr(10))
    sys.stdout.flush()


async def plain_ask(questions: list[dict]) -> list[dict]:
    """The ask tool without the card: numbered lines. Empty line = skip; the last number is other..."""
    out: list[dict[str, Any]] = []
    for n, q in enumerate(questions, 1):
        ops = q["options"]
        _say(f"\n{BOLD}[{q['tag']}] {n}/{len(questions)}  {q['question']}{RST}")
        for i, o in enumerate(ops, 1):
            _say(f"  {i}  {o['label']}{' (recommended)' if i == 1 else ''}\n     {DIM}{o['why']}{RST}")
        _say(f"  {len(ops) + 1}  other...")
        hint = f"number{', or several like 1,3' if q['multi'] else ''}; enter to skip"
        while True:
            raw = (await asyncio.to_thread(input, f"{hint} > ")).strip()
            if not raw:
                out.append({"skipped": True})
                break
            try:
                nums = [int(x) for x in raw.replace(" ", ",").split(",") if x] if q["multi"] else [int(raw)]
            except ValueError:
                continue
            if not nums or any(not 1 <= x <= len(ops) + 1 for x in nums):
                continue
            if len(ops) + 1 in nums:
                text = (await asyncio.to_thread(input, "your answer > ")).strip()
                if text:
                    out.append({"other": text})
                    break
                continue
            out.append({"picked": [ops[x - 1]["label"] for x in nums]})
            break
    return out


async def run_plain(incognito: bool = False) -> int:
    if os.name == "nt":
        os.system("")  # enable ANSI colours in the Windows console
    cfg = config.load()
    client = Client()
    hooks = PlainHooks()
    agent = Agent(cfg, client, hooks, Path.cwd())
    agent.tools.on_ask = plain_ask
    if incognito:
        agent.new_session(True)
    mcp = None
    if cfg.mcp_servers:                  # Chrome, the desktop...: started in the background, like the full-screen UI
        mcp = mcp_link.MCP(cfg.mcp_servers, config.HOME)
        agent.tools.mcp = mcp
        mcp.start()
    st = await client.probe(agent.seat)
    print(f"{ACC}AUTOGOD{RST} · {agent.seat.label} · {st.status} · {Path.cwd()}" + (" · INCOGNITO" if incognito else ""))
    print(f"{DIM}ctrl+c interrupts a turn; ctrl+c at the prompt or /quit exits{RST}")
    window = asyncio.ensure_future(agent.check_window())   # a too-small window is said now, not after the first message
    import signal
    loop = asyncio.get_running_loop()
    current: list = [None]

    def on_int(*_):
        t = current[0]
        if t is not None and not t.done():
            loop.call_soon_threadsafe(t.cancel)
        else:
            sys.stdout.write(RST + "\n")
            os._exit(0)  # the prompt thread is blocked in input(); session lines are already on disk

    signal.signal(signal.SIGINT, on_int)
    try:
        while True:
            try:
                line = (await asyncio.to_thread(input, "\n> ")).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line:
                continue
            if line in ("/quit", "/exit"):
                break
            if line in ("/new", "/clear"):
                agent.new_session()
                print("new session")
                continue
            if line == "/incognito":
                agent.new_session(True)
                print("INCOGNITO: new chat, nothing saved; gone when it closes")
                continue
            if line == "/compact":
                print(await agent.compact())
                continue
            agent.tools.mark_here()
            task = current[0] = asyncio.ensure_future(agent.turn(line))
            try:
                await task
            except asyncio.CancelledError:
                print(f"\n{DIM}interrupted{RST}")
            except SeatDown as e:
                print(f"{ACC}{e}{RST}")
            except Exception as e:  # network or server error: report, keep going
                print(f"{ACC}error: {e}{RST}")
            current[0] = None
            s = agent.stats
            if s.requests:
                print(f"{DIM}ctx {s.ctx_used:,}/{s.n_ctx:,} · first token {s.first_token_s:.2f}s · "
                      f"read {s.read_tps:.0f} tok/s · write {s.write_tps:.1f} tok/s"
                      + "".join(f" · {x}" for x in (s.cost_text, s.plan) if x) + RST)
    finally:
        window.cancel()
        if agent.incognito:
            sent = agent.forget_incognito()
            if sent:
                await asyncio.wait(sent, timeout=2.5)   # the pool's drop goes out before the client closes
        if mcp is not None:
            await mcp.stop()
        await client.close()
    return 0
