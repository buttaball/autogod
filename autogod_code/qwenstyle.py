"""Qwen-style tool shape, behind the config switch `tool_style: qwen` (the default; classic = nothing here runs).
Names and parameters follow Qwen Code (Apache-2.0, github.com/QwenLM/qwen-code, packages/core/src/tools); the code and
the prompt section are written fresh. Incoming calls are translated back to the internal names in BOTH modes."""
from __future__ import annotations

import copy
import json

# internal tool -> (Qwen Code name, {internal param: Qwen param}). Tools not here (AUTOGOD-only, or the same in both) keep theirs.
TOOLS = {
    "read": ("read_file", {"path": "file_path"}),
    "list": ("list_directory", {}),
    "grep": ("grep_search", {}),
    "write": ("write_file", {"path": "file_path"}),
    "edit": ("edit", {"path": "file_path"}),
    "bash": ("run_shell_command", {}),
    "todo": ("todo_write", {}),
    "web_fetch": ("web_fetch", {"focus": "prompt"}),
}
TO_INTERNAL = {q: i for i, (q, _) in TOOLS.items()}
STEP_STATUS = {"completed": "done", "complete": "done"}

WHY_Q = {"type": "string", "description": "Optional: a few plain words for the user on what this call is for. Leave "
         "it out when the sentence you wrote before the call already says it."}
TODO_PROPS = {"todos": {"type": "array", "items": {"type": "object", "properties": {
    "content": {"type": "string"},
    "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]},
    "id": {"type": "string"}}, "required": ["content", "status"]}}}
BG_PROP = {"type": "boolean", "description": "true = start it in the background and keep going; you get a [jobs] note "
           "when it ends. Default false: wait for it"}


MS_FROM = 5000      # a bash timeout this big or bigger is milliseconds (5 s); 601 to 4999 is seconds, over the cap


def internal_name(name: str) -> str:
    return TO_INTERNAL.get(name, name)


def _used(args: dict) -> tuple[str, dict]:
    """use {server, tool, args} -> the server's real tool and its own arguments. Without a tool it stays use: that call
    asks for the list. Arguments sent beside args instead of in it count too."""
    server, tool = str(args.get("server") or "").strip(), str(args.get("tool") or "").strip()
    if tool.startswith("mcp__"):
        server, _, tool = tool[5:].partition("__")
    elif server and tool.startswith(server + "."):
        tool = tool[len(server) + 1:]
    if not server or not tool:
        return "use", args
    own = args.get("args")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = None
    rest = {k: v for k, v in args.items() if k not in ("server", "tool", "args")}
    return f"mcp__{server}__{tool}", {**rest, **(own if isinstance(own, dict) else {})}


def to_internal(name: str, args: dict) -> tuple[str, dict]:
    """A call as the model sent it (either name set) -> the internal tool name and arguments. Never raises."""
    name = internal_name(name)
    args = dict(args)
    if name == "use":
        return _used(args)
    for i, q in TOOLS.get(name, ("", {}))[1].items():
        if q in args and i not in args:
            args[i] = args.pop(q)
    if name == "bash":
        if "is_background" in args:
            bg = args.pop("is_background")
            args.setdefault("wait", not (bg is True or str(bg).lower() == "true"))
        if args.get("description") and not args.get("why"):
            args["why"] = args["description"]        # Qwen's "what this command is for" is our why
        args.pop("description", None)
        t = args.get("timeout")
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 600:
            # Qwen sends milliseconds; ours are seconds, max 600. Only a value that is a whole second or more as
            # milliseconds AND too big to be seconds worth asking for is read as milliseconds. 900 used to become 0
            # (900 // 1000), which bash read as "no timeout given": it is 900 seconds, and bash caps it at 600.
            args["timeout"] = max(1, int(t // 1000)) if t >= MS_FROM else 600
    elif name == "todo" and "todos" in args and "steps" not in args:
        try:
            args["steps"] = [{"text": str(t.get("content") or t.get("text") or ""),
                              "status": STEP_STATUS.get(t.get("status"), t.get("status") or "pending")}
                             for t in args.pop("todos")]
        except (AttributeError, TypeError):
            pass
    return name, args


def call(fn: dict) -> tuple[str, str]:
    """The one door for reading a call: a function block as the model sent it (and as the saved chat keeps it) -> the
    internal name and the internal arguments as JSON. Everything that looks at a call's name or arguments (screen,
    ledger, learning, trails) goes through here, so Qwen's names never leak past it. Arguments that do not parse come
    back as sent. Never raises."""
    fn = fn if isinstance(fn, dict) else {}
    name = str(fn.get("name") or "")
    raw = fn.get("arguments")
    try:
        a = json.loads(raw) if isinstance(raw, str) else (raw if raw is not None else {})
    except ValueError:
        return internal_name(name), str(raw or "")
    if not isinstance(a, dict):
        return internal_name(name), raw if isinstance(raw, str) else json.dumps(a, ensure_ascii=False)
    name, a = to_internal(name, a)
    return name, json.dumps(a, ensure_ascii=False)


def shape(tools: list[dict]) -> list[dict]:
    """The tool list in the Qwen Code shape: its names and parameters, why optional and last. A copy; the input stays."""
    out = copy.deepcopy(tools)
    for s in out:
        f = s["function"]
        name = f["name"]
        ren = TOOLS.get(name, (name, {}))[1]
        f["name"] = TOOLS.get(name, (name,))[0]
        p = f["parameters"]
        props = p.get("properties") or {}
        why = props.pop("why", None)
        if name == "bash":
            props = {("is_background" if k == "wait" else k): (BG_PROP if k == "wait" else v) for k, v in props.items()}
        if name == "todo":
            props = dict(TODO_PROPS)
            f["description"] = f["description"].replace("finished steps done", "finished steps completed")
        p["properties"] = {ren.get(k, k): v for k, v in props.items()}
        req = ["todos"] if name == "todo" else [ren.get(k, k) for k in p.get("required", []) if k != "why"]
        p.pop("required", None)
        if req:
            p["required"] = req
        if why is not None:
            p["properties"]["why"] = WHY_Q
    return out


def lead_why(text: str) -> str:
    """The first line of the assistant's text written before its calls, trimmed to 160 characters: the why of a call
    that sent none."""
    for line in (text or "").splitlines():
        if line.strip():
            return " ".join(line.split())[:160]
    return ""


def with_why(args_json: str, why: str) -> str:
    """The call's arguments with a why put in when it has none (for the screen and the phone; the saved chat keeps the
    call as the model sent it)."""
    if not why:
        return args_json
    try:
        a = json.loads(args_json or "{}")
    except ValueError:
        return args_json
    if not isinstance(a, dict) or a.get("why") or a.get("description"):
        return args_json
    return json.dumps({**a, "why": why}, ensure_ascii=False)


RULES = """\
# Tool use
Tools are named read_file, list_directory, grep_search, write_file, edit, run_shell_command, todo_write, web_search, web_fetch. Where the rules above say read, list, grep, write, edit, bash or todo, they mean these. Paths go in file_path.
- Read a file before you change it. old_string is the exact text from that read, with enough lines around it to match one place.
- grep_search before guessing where code lives. Independent calls can go in one reply.
- Write one plain sentence of what you are about to do before a call, never after it.
- Call tools only in this format:
<tool_call>
<function=read_file>
<parameter=file_path>
app/main.py
</parameter>
<parameter=limit>
80
</parameter>
</function>
</tool_call>
<tool_call>
<function=edit>
<parameter=file_path>
app/main.py
</parameter>
<parameter=old_string>
retries = 1
</parameter>
<parameter=new_string>
retries = 3
</parameter>
</function>
</tool_call>
"""
