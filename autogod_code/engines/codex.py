"""The codex engine: `codex exec --json`, one process per turn, `codex exec resume <thread>` for the next turn."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import EngineError, EngineResult, EngineRun, Parser, find_cli

EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")   # ~/.codex/models_cache.json supported_reasoning_levels, 2026-11-18
INSTALL = "npm i -g @openai/codex"


def build_argv(exe: str, model: str, effort: str, session_id: str = "", bypass: bool = False) -> list[str]:
    """The command line. The prompt is "-" so codex reads it from stdin; stdin is closed after it, so codex never waits."""
    if effort and effort not in EFFORTS:
        raise EngineError(f"codex effort must be one of {', '.join(EFFORTS)}, not {effort!r}.")
    argv = [exe, "exec"]
    if session_id:
        argv += ["resume", session_id]      # resume takes the same flags, but not -s, so the sandbox goes in as -c below
    argv += ["--json", "--skip-git-repo-check"]
    if model:
        argv += ["-m", model]
    if effort:
        argv += ["-c", f'model_reasoning_effort="{effort}"']
    if bypass:
        argv += ["--dangerously-bypass-approvals-and-sandbox"]
    else:
        # edits allowed inside the folder, and "never" ask: nobody is there to answer, so an ask would hang the turn
        argv += ["-c", 'sandbox_mode="workspace-write"', "-c", 'approval_policy="never"']
    argv += ["-"]
    return argv


def codex_run(prompt: str, cwd: Path | str, hooks, model: str, effort: str, session_id: str = "",
              bypass: bool = False, seat: str = "codex") -> EngineRun:
    argv = build_argv(find_cli("codex", INSTALL), model, effort, session_id, bypass)
    parser = CodexParser(hooks=hooks, seat=seat, model=model)
    return EngineRun("codex", argv, parser, prompt, cwd, login_cmd="codex login")


def _unwrap(cmd: str) -> str:
    """codex runs everything as `powershell.exe -Command '...'` (or bash -lc "..."); the card should show the inner part."""
    m = re.search(r"(?:-Command|-lc|-c)[ \t]+(.*)$", cmd, re.S)
    inner = m.group(1).strip() if m else cmd
    if len(inner) > 1 and inner[0] in "'\"" and inner[-1] == inner[0]:
        inner = inner[1:-1]
    return inner


def _clip(v, n: int = 80) -> str:
    return " ".join(str(v).split())[:n]


class CodexParser(Parser):
    def setup(self) -> None:
        self.open: dict[str, tuple] = {}      # item id -> (handle, head)
        self.texts: list[str] = []
        self.done: dict | None = None         # the turn.completed event
        self.failed = ""                      # turn.failed message
        self.last_error = ""
        self.requests = 0

    def feed(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "thread.started":
            self.session_id = ev.get("thread_id") or self.session_id
        elif kind == "turn.started":
            self.requests += 1
            self.hooks.step_start()
        elif kind in ("item.started", "item.updated", "item.completed"):
            self._item(kind, ev.get("item") or {})
        elif kind == "turn.completed":
            self.done = ev
            u = ev.get("usage") or {}
            cached = u.get("cached_input_tokens", 0)
            # input_tokens includes the cached part; show the two apart like claude does
            self.stats(0, max(u.get("input_tokens", 0) - cached, 0), cached, u.get("output_tokens", 0), self.requests)
        elif kind == "turn.failed":
            self.failed = ((ev.get("error") or {}).get("message")) or "the turn failed"
        elif kind == "error":
            # can be a passing retry notice ("Reconnecting..."), so it only counts if the turn then fails or never finishes
            self.last_error = ev.get("message") or self.last_error
            self.hooks.notice(f"codex: {self.last_error}", "warn")

    def _item(self, kind: str, it: dict) -> None:
        t, iid = it.get("type"), it.get("id", "")
        if t == "agent_message":
            if kind == "item.completed" and it.get("text"):
                self.texts.append(it["text"])
                self.hooks.text(it["text"] if len(self.texts) == 1 else "\n\n" + it["text"])
            return
        if t == "reasoning":
            if kind == "item.completed" and it.get("text"):
                self.hooks.reasoning(it["text"])
            return
        if t == "error":
            self.hooks.notice(f"codex: {it.get('message', 'error')}", "warn")
            return
        card = self._card(t, it)
        if card is None or kind == "item.updated":
            return
        name, args, head = card
        if kind == "item.started":
            self.open[iid] = (self.hooks.tool_start(name, json.dumps(args)), head)
        else:
            handle, _ = self.open.pop(iid, (None, head))
            if handle is None:                 # some item types only arrive finished
                handle = self.hooks.tool_start(name, json.dumps(args))
            self._end(handle, head, t, it)

    def _card(self, t: str, it: dict):
        """(tool name, args, card title) for the item types that are tool work, else None."""
        if t == "command_execution":
            cmd = it.get("command", "")
            return "bash", {"command": cmd}, f"bash {_clip(_unwrap(cmd))}"
        if t == "file_change":
            ch = it.get("changes") or []
            names = ", ".join(Path(c.get("path", "")).name for c in ch[:3]) + (" ..." if len(ch) > 3 else "")
            return "edit", {"changes": ch}, f"edit {names}".strip()
        if t == "mcp_tool_call":
            name = f"{it.get('server', '')}.{it.get('tool', '')}"
            return name, it.get("arguments") or {}, f"{name} {_clip(it.get('arguments') or '')}".strip()
        if t == "web_search":
            return "web_search", {"query": it.get("query", "")}, f"web_search {_clip(it.get('query', ''))}".strip()
        if t == "todo_list":
            return "todo", {"items": it.get("items") or []}, "todo"
        return None

    def _end(self, handle, head: str, t: str, it: dict) -> None:
        from ..tools import Result
        status = it.get("status", "completed")
        if t == "command_execution":
            code = it.get("exit_code")
            ok = code in (0, None) and status != "failed"
            text = it.get("aggregated_output", "")
            if code not in (0, None):
                text = f"{text}\n(exit code {code})".strip()
        elif t == "file_change":
            ok = status != "failed"
            text = "\n".join(f"{c.get('kind', 'change')}: {c.get('path', '')}" for c in it.get("changes") or [])
        elif t == "mcp_tool_call":
            ok = status != "failed" and not it.get("error")
            res = it.get("result") or it.get("error") or ""
            text = res if isinstance(res, str) else json.dumps(res)
        elif t == "todo_list":
            ok = True
            text = "\n".join(f"[{'x' if i.get('completed') else ' '}] {i.get('text', '')}" for i in it.get("items") or [])
        else:
            ok, text = status != "failed", ""
        self.hooks.tool_end(handle, Result(text, ok=ok, status="OK" if ok else "FAILED", head=head))

    def finish(self) -> EngineResult:
        if self.failed:
            raise EngineError(f"codex turn failed: {self.failed}")
        if self.done is None:
            why = f" Last error: {self.last_error}" if self.last_error else ""
            raise EngineError(f"codex ended without finishing the turn.{why}")
        u = self.done.get("usage") or {}
        cached = u.get("cached_input_tokens", 0)
        return EngineResult(session_id=self.session_id, text=self.texts[-1] if self.texts else "",
                            input_tokens=max(u.get("input_tokens", 0) - cached, 0), cached_tokens=cached,
                            output_tokens=u.get("output_tokens", 0), requests=self.requests)
