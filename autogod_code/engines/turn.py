"""One user turn on an engine seat (Claude, Codex): the CLI runs the whole loop with its own tools, AUTOGOD shows it.

The reply goes into the chat like any other, so a local seat can carry on after it, and the CLI's own session id is
kept on the chat so the next turn resumes it. When the chat moved on without this engine (a turn on Strata, a turn
on another engine), the next turn starts with a hand-off: the messages it missed, written out in full. Only the conversation goes, never
AUTOGOD's system prompt or memory files. Never a fallback: an engine that fails says so and nothing else runs."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import config, redact, usage
from ..catalog import clamp_effort
from ..prompt import project_notes, stamp
from . import EngineError
from .claude import claude_run
from .codex import codex_run

if TYPE_CHECKING:
    from ..agent import Agent

RUNNERS = {"claude": claude_run, "codex": codex_run}
COMPANY = {"claude": "Anthropic", "codex": "OpenAI", "gemini": "Google"}
INLINE_CHARS = 60_000        # the hand-off put in the prompt itself; older than that stays in the file it names
TOOL_CHARS = 2_000           # one tool result in the hand-off
# the CLIs' tools that can change files: a turn that used none leaves /undo pointing at the turn before it
CHANGERS = {"bash", "edit", "write", "multiedit", "notebookedit", "task", "agent", "powershell"}
HANDOFF = config.HOME / "handoff"


def cloud(seat) -> bool:
    return getattr(seat, "provider", "local") != "local"


class StepHooks:
    """The app's hooks, with the step ends the CLIs never send: the local loop closes every model step (step_end)
    before its tool cards, and the screen needs that to finish a reply bubble or mark it an update."""

    def __init__(self, agent: Agent) -> None:
        self.agent, self.h = agent, agent.hooks
        self.open, self.buf = False, []
        self.said: list[str] = []      # every step's text and tool names, kept in case the turn is cut off
        self.ran: list[str] = []

    def step_start(self) -> None:
        self._close()
        self.open, self.buf = True, []
        self.h.step_start()

    def text(self, delta: str) -> None:
        if not self.open:
            self.step_start()
        self.buf.append(delta)
        self.said.append(delta)
        self.h.text(delta)

    def reasoning(self, delta: str) -> None:
        if not self.open:
            self.step_start()
        self.h.reasoning(delta)

    def tool_start(self, name: str, args: str) -> Any:
        self._close({"id": "", "type": "function", "function": {"name": name, "arguments": args}})
        self.ran.append(name)
        return self.h.tool_start(name, args)

    def tool_end(self, handle: Any, result) -> None:
        self.h.tool_end(handle, result)

    def stats(self, s) -> None:
        st = self.agent.stats                      # the app reads agent.stats for the turn's token count
        for k in ("seat", "model", "ctx_used", "prompt_n", "cached_n", "pred_n"):
            if hasattr(s, k) and hasattr(st, k):
                setattr(st, k, getattr(s, k))
        for k in ("n_ctx", "plan"):                # set only when the engine knows them; a turn without them keeps the last
            if getattr(s, k, None):
                setattr(st, k, getattr(s, k))
        self.h.stats(st)

    def notice(self, text: str, level: str = "info") -> None:
        self.h.notice(text, level)

    def _close(self, call: dict | None = None) -> None:
        if not self.open:
            return
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(self.buf)}
        if call:
            msg["tool_calls"] = [call]
        self.open = False
        self.h.step_end(msg)

    def finish(self) -> None:
        self._close()


def _render(messages: list[dict], hide: bool = True) -> str:
    """The messages as plain text for another model: who said what, tool calls and their (cut) results."""
    out = []
    for m in messages:
        role = m.get("role")
        body = m.get("content") or ""
        if not isinstance(body, str):
            body = json.dumps(body, ensure_ascii=False)
        if role == "tool":
            if hide:                  # a local seat's tool output going to a cloud model: secrets stay here
                body, hid = redact.hide(body)
                body += redact.NOTE if hid else ""
            cut = body if len(body) <= TOOL_CHARS else body[:TOOL_CHARS] + f"\n[... {len(body) - TOOL_CHARS} more characters]"
            out.append(f"### tool result\n{cut}")
            continue
        calls = [f"- {(c.get('function') or {}).get('name', '?')} {(c.get('function') or {}).get('arguments', '')}"[:400]
                 for c in m.get("tool_calls") or []]
        if hide and role == "assistant":   # a key the local model read can be in a command it then ran, or in its own
            body = redact.hide(body)[0]    # words: hidden there too, not only in the tool result that showed it
            calls = [redact.hide(c)[0] for c in calls]
        head = {"user": "### user", "assistant": "### assistant"}.get(str(role), f"### {role}")
        out.append(head + ("\n" + body if body.strip() else "") + ("\ncalls:\n" + "\n".join(calls) if calls else ""))
    return "\n\n".join(out)


def handoff(agent: Agent, provider: str, missed: list[dict], text: str) -> str:
    """The prompt for an engine taking over: the missed conversation (all of it in a private file, the newest
    INLINE_CHARS in the prompt), then the new message."""
    record = _render(missed, bool(agent.cfg.hide_secrets))
    HANDOFF.mkdir(parents=True, exist_ok=True)
    config.make_private(HANDOFF, True)
    path = HANDOFF / f"{agent.session.path.stem}-{provider}-{int(time.time())}.md"
    path.write_text(record, encoding="utf-8", newline="\n")
    config.make_private(path, False)
    shown = record if len(record) <= INLINE_CHARS else "[... older part cut, see the file ...]\n\n" + record[-INLINE_CHARS:]
    return ("[handoff] This chat in AUTOGOD (the user's own terminal) went on without you: another model answered the "
            f"turns below. Read them, then answer the new message as the same conversation. The full record is "
            f"{path} if you need what was cut.\n\n<conversation>\n{shown}\n</conversation>\n\nThe new message:\n{text}")


OWN_NOTES = {"claude": "CLAUDE.md", "codex": "AGENTS.md"}    # the file each CLI already loads from its folder


def project_context(cwd, provider: str) -> str:
    """The folder's notes file (a project's context) for a CLI that would not read it by itself; "" when there is
    none or the CLI loads that very file."""
    f, notes = project_notes(Path(cwd))
    if not f or not notes or f.name == OWN_NOTES.get(provider):
        return ""
    return f"[Project context, from {f}. Follow it for this whole chat.]\n{notes}\n[End of project context]\n\n"


def unseen(sess, provider: str) -> list[dict]:
    """The chat's messages this provider has not been sent yet: everything when it has never had the chat (or the
    chat was compacted under it), else what came after its last turn. The privacy prompt asks before these go."""
    rec = sess.engines.get(provider) or {}
    sid, upto = str(rec.get("id") or ""), int(rec.get("upto") or 0)
    return sess.messages[(upto if sid and upto <= len(sess.messages) else 0):]


async def engine_turn(agent: Agent, text: str, attach: list[str] | None = None) -> None:
    seat = agent.seat
    provider = seat.provider
    if agent.incognito:
        raise EngineError(f"{seat.label} is a cloud model and this chat is incognito. Cloud models keep logs, so "
                          "incognito chats stay on local seats. Switch with /model, or start a normal chat.")
    run_fn = RUNNERS.get(provider)
    if run_fn is None:
        raise EngineError(f"{seat.label}: AUTOGOD cannot run {provider} chats yet. Pick another with /model.")
    if attach:                                 # the engine reads them with its own tools
        text += "\n\nAttached files (read them): " + ", ".join(attach)
    sess = agent.session
    sid = str((sess.engines.get(provider) or {}).get("id") or "")
    missed = unseen(sess, provider)
    prompt = handoff(agent, provider, missed, text) if missed else text
    if not sid:                                # its first turn in this chat: a project's context, which local seats
        prompt = project_context(agent.cwd, provider) + prompt     # get in their system prompt (web/panels/projects.py)
    sess.add({"role": "user", "content": f"{stamp()}\n{text}"})
    hooks = StepHooks(agent)
    effort = clamp_effort(seat.efforts, agent.cfg.effort) if seat.efforts else ""
    # codex keeps its own ~/.codex config; claude keeps one live process per chat (engines/claude.py). A chat gets
    # the fleet link (AUTOGOD's agent tool, agent_link.py); a subagent gets no MCP servers, as on a local seat
    extra: dict[str, Any] = {}
    if provider == "claude":
        sub = getattr(getattr(agent, "tools", None), "agents", None) is None    # a subagent: no agent tool, no nesting
        extra = {"mcp_servers": {} if sub else agent.cfg.mcp_servers, "chat": sess.path.stem,
                 "links": {} if sub else {"autogod": await agent.fleet_link()}}
    # /undo for a cloud turn: the same git snapshot a local turn takes before its first command. Without it /undo
    # after a Claude turn reverted the older local turn before it
    snaps = getattr(agent, "snaps", None)
    if snaps is not None:
        snaps.start_turn()
        await asyncio.to_thread(snaps.before_command, Path(agent.cwd))
    try:
        res = await run_fn(prompt, agent.cwd, hooks, seat.model, effort, sid,
                           bool(agent.cfg.bypass_permissions), seat=seat.label, **extra).run()
    except BaseException:
        hooks.finish()
        said = "".join(hooks.said).strip()     # Esc or a dead CLI: what they saw stays in the chat, as on a local seat
        if hooks.ran:
            said += f"\n(tools it had run: {', '.join(hooks.ran[-20:])})"
        if said:
            sess.add({"role": "assistant", "content": said.strip() + "\n[interrupted]"})
        raise
    finally:
        hooks.finish()
        if snaps is None:
            pass
        elif any(n.lower() in CHANGERS or n.startswith("mcp__") or "." in n for n in hooks.ran):
            await asyncio.to_thread(snaps.end_turn)
        else:
            snaps.turns.pop()
    sess.add({"role": "assistant", "content": res.text})
    spent = res.cost_usd
    if res.cost_total:
        # claude's total_cost_usd is a running total for its session, and a resumed session starts from what it
        # had spent before (the docs: "summing results double-counts"). Added whole every turn, the cost on the
        # chat bar and in the usage log grew as 1 + 2 + 3 turns. Only what is new since the last turn counts; a
        # total below the last one seen is a counter that started over.
        seen = float((sess.engines.get(provider) or {}).get("cost") or 0) if sid else 0.0
        spent = res.cost_usd - seen if res.cost_usd >= seen else res.cost_usd
    agent.stats.cost_usd += spent
    usage.add(seat.label, seat.model, res.input_tokens, res.cached_tokens, res.output_tokens, spent)
    agent._maybe_warn()
    sess.set_engine(provider, res.session_id, len(sess.messages), res.cost_usd if res.cost_total else None)
    if agent.inbox:                            # they wrote while it worked: the CLI can't take it mid-run, so next
        said, agent.inbox = "\n\n".join(agent.inbox), []
        if hasattr(agent.hooks, "inbox_taken"):
            agent.hooks.inbox_taken()
        await engine_turn(agent, said)

