"""The model's tools, one t_<name> method each (read, list, grep, write, edit, bash, web, vault, agents, ...).

Every tool just runs unless a rule gives a reason to ask (danger.py: can't be undone, outside the project, a secret
file...); then it asks: approve, deny, or allow that reason for this session. Blocked paths are refused before anything else.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict, cast
from collections.abc import Awaitable, Callable

import httpx

from . import danger, mcp_link, guides, qwenstyle, recipes, search, toolrepair, vision, winjob
from . import home as smarthome   # the home tool (HOME below is the ~/.autogod folder)
from .config import HOME
from .jobs import Jobs, exit_code, kill, shell_args
from .grep_tool import GREP_CONTEXT_MAX, _is_binary, _rel, _rg_exe, grep
from .policy import Policy, code_root, norm, resolve, under
from .tools_edit import (PARSED, apply_exact, broken_char, edit_context, file_diff, keep_endings, near_line,
                         parse_note, save_bytes)

log = logging.getLogger("autogod.tools")


READ_LINES = 2000
READ_CHARS = 60_000
OUT_CHARS = 30_000
ARTIFACT_MAX = 400_000   # characters of one artifact page


def check_questions(qs) -> tuple[list[dict], str]:
    """Validate and normalise an ask call. Returns (questions, error); the error text goes back to the model."""
    if not isinstance(qs, list) or not 1 <= len(qs) <= 3:
        return [], "Error: ask takes 1 to 3 questions."
    out = []
    for i, q in enumerate(qs, 1):
        if not isinstance(q, dict) or not str(q.get("question", "")).strip():
            return [], f"Error: question {i} needs a question text."
        tag = str(q.get("tag", "")).strip()
        if not tag or len(tag) > 12:
            return [], f"Error: question {i} needs a tag of 1 to 12 characters."
        ops = q.get("options")
        if not isinstance(ops, list) or not 2 <= len(ops) <= 4:
            return [], f"Error: question {i} needs 2 to 4 options (other... is added for you)."
        fixed = []
        for o in ops:
            if not isinstance(o, dict) or not str(o.get("label", "")).strip():
                return [], f"Error: question {i}: every option needs a label and a why."
            fixed.append({"label": str(o["label"]).strip(), "why": str(o.get("why", "")).strip()})
        try:
            rec = int(q.get("recommended") or 0)
        except (TypeError, ValueError):
            rec = 0
        if not 0 <= rec < len(fixed):
            rec = 0
        pick = fixed.pop(rec)                  # the recommended one goes first
        fixed.insert(0, pick)
        out.append({"question": str(q["question"]).strip(), "tag": tag, "options": fixed, "multi": bool(q.get("multi"))})
    return out, ""


async def _no_ask(questions: list[dict]) -> list[dict]:
    return [{"skipped": True} for _ in questions]


@dataclass
class Ask:
    """An approval request shown to the user."""
    tool: str
    title: str            # e.g. "EDIT app.py"
    detail: str           # full command / preview
    warning: str = ""     # e.g. "OUTSIDE PROJECT"
    allow_session: bool = True
    why: str = ""         # what the call says it is for (shown under the title)


ASK_TIMEOUT = 60   # seconds an approval waits: no answer = not run, and the model works around it (Jack, 2026-11-12)
TG_ASK_TIMEOUT = 600   # ...but 10 minutes when the ask also reached his phone with 👍/👎 buttons (Jack, 2026-11-15)


def open_artifact(r: Result) -> str:
    """The terminal's half of an artifact: open its saved page in this machine's browser. Returns the line to show
    when it can't (no browser here, e.g. over SSH), "" when it opened or the result has no page."""
    page = r.extra.get("artifact") if r.ok else None
    if not page:
        return ""
    if os.environ.get("SSH_CONNECTION") or not webbrowser.open(Path(page["path"]).as_uri()):
        return f"No browser on this machine to show the page. It is saved at {page['path']}"
    return ""


def denied(d: str, text: str, head: str) -> Result:
    """A no. No answer at all (d == "timeout") tells the model to find another way, not to wait or ask again."""
    if d == "timeout":
        text = ("Not run: the user didn't answer in time. Don't ask for this again and don't wait. "
                "Find another way to do the job that doesn't need it, or skip it and say at the end what needs their OK.")
    elif d.startswith("no:") and d[3:].strip():      # he typed why on the card (Jack, 2026-11-18)
        text += (f' They said why: "{d[3:].strip()}". Follow that: change course the way they said, and do not ask '
                 "for the same thing again.")
    return Result(text, False, "DENIED", head)


@dataclass
class Result:
    text: str             # what goes back to the model
    ok: bool = True
    status: str = "OK"    # OK / FAILED / DENIED / BLOCKED
    head: str = ""        # card title, e.g. "EDIT app.py"
    extra: dict = field(default_factory=dict)


AskFn = Callable[[Ask], Awaitable[str]]   # returns "yes", "no" or "always"


def find_shell(pref: str = "") -> list[str]:
    if pref:
        return [pref, "-Command"] if "powershell" in pref.lower() or "pwsh" in pref.lower() else [pref, "-c"]
    if sys.platform.startswith("win"):
        for c in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
            if os.path.exists(c):
                return [c, "-c"]
        w = shutil.which("bash")
        if w and "system32" not in w.lower():  # System32\bash.exe is WSL, a different machine view
            return [w, "-c"]
        return ["powershell", "-NoProfile", "-Command"]
    return ["/bin/bash", "-c"] if os.path.exists("/bin/bash") else ["/bin/sh", "-c"]


# what a cut command output says next to the cut (Anthropic's tool-writing advice: a cut tells the model how to get
# the rest, not only that something is gone)
JOB_ACTIONS = ("status", "output", "wait", "stop", "priority")
CUT_HINT = "To see that part, send the output to a file and read it in slices, or filter it with grep, head or tail."


def _shape(fn) -> str:
    """A tool call's shape from the tool's own arguments, placeholders only (no sample wording for a local model to
    copy): the ones it needs, then the optional ones marked. Shown on an argument error."""
    names = fn.__code__.co_varnames[1:fn.__code__.co_argcount]
    need = names[:max(0, len(names) - len(fn.__defaults__ or ()))]
    parts = [f'"{a}": <{a}>' for a in need] + [f'"{a}"?: <{a}>' for a in names[len(need):]]
    return "{" + ", ".join(parts) + "}"


def _clip(s: str, n: int = OUT_CHARS, hint: str = "") -> str:
    """s cut from the middle to at most n characters, the cut marker included, so clipping twice changes nothing."""
    if len(s) <= n:
        return s
    cut, mark = len(s) - n, ""
    for _ in range(3):                  # the marker's own length moves the count; three passes settle the digits
        mark = f"\n\n[... {cut} characters cut from the middle.{' ' + hint if hint else ''} ...]\n\n"
        cut = len(s) - max(0, n - len(mark))
    keep = max(0, n - len(mark))
    h = keep * 2 // 3
    return s[:h] + mark + s[len(s) - (keep - h):]


# exit 1 from these means "nothing matched" or "the files differ", not a failure (Claude Code reads it the same way).
# A local model that sees FAILED on an empty grep tends to retry it or give up on the step.
NO_MATCH_EXIT = {"grep", "rg", "egrep", "fgrep", "find", "diff", "test", "["}
NO_MATCH_GIT = {"diff", "grep"}


def _no_match(command: str, code: int | None) -> bool:
    """True when exit 1 came from a search or compare: the last command on the line sets the exit code, so that is
    the one read (`grep x | wc` is wc's code, `grep x || true` is never 1)."""
    if code != 1:
        return False
    words = re.split(r"&&|\|\||[;|\n]", command.strip())[-1].split()
    while words and re.fullmatch(r"[A-Za-z_]\w*=\S*", words[0]):
        words = words[1:]                    # FOO=1 grep ...: env settings in front are not the command
    if not words:
        return False
    name = re.sub(r"\.exe$", "", words[0].replace("\\", "/").rsplit("/", 1)[-1].lower())
    if name == "git":
        sub = next((w for w in words[1:] if not w.startswith("-")), "")
        return sub in NO_MATCH_GIT
    return name in NO_MATCH_EXIT


def _pdf_lines(p: Path) -> tuple[list[str], str]:
    """A PDF's text as lines, with a '--- page N ---' line before each page. (lines, error for the model)."""
    try:
        from pypdf import PdfReader
        pages = PdfReader(str(p)).pages
        lines: list[str] = []
        for n, page in enumerate(pages, 1):
            lines.append(f"--- page {n} ---")
            lines += (page.extract_text() or "").splitlines()
    except Exception as e:
        return [], f"Error: could not read {p.name} as a PDF ({type(e).__name__}: {e})."
    if not any(x.strip() and not x.startswith("--- page ") for x in lines):
        return [], f"{p.name} has no text layer; it's probably scanned."
    return lines, ""


class _ProcessOptions(TypedDict, total=False):
    creationflags: int
    start_new_session: bool


class Tools:
    def __init__(self, policy: Policy, root: Path, ask: AskFn, bash_timeout: int = 1800, shell: str = ""):
        self.policy, self.root, self.ask = policy, root, ask
        self.allowed: set[str] = set()   # tools allowed for this session
        self.made: set[str] = set()      # files the write tool created this session (danger.py lets it delete them again)
        self.doctor: Callable[[], bool] = lambda: False   # a fix chat (Agent sets it): AUTOGOD's own code is read-only
        self.before_change: Callable[[Path], None] = lambda p: None   # snapshot hook for /undo
        self.after_change: Callable[[Path], None] = lambda p: None    # snapshot hook after tool edit
        self.before_command: Callable[[Path], None] | None = None   # /undo's git snapshot before a command (agent)
        self.todos: list[dict] = []
        self.on_todo: Callable[[list[dict]], None] = lambda steps: None   # the UI's live checklist

        self.recipe: recipes.Recipe | None = None   # the recipe on the scoreboard; while set, todo is locked
        self.stopped: recipes.Recipe | None = None  # the last one stopped, so recipe undo can still put it back
        self.bash_timeout = bash_timeout
        self.bg_after = 30               # config bg_after: seconds a waited command runs before it goes to the background
        self.jobs = Jobs(HOME / "jobs", lambda job: None)   # replaced by the Agent
        self.shell = find_shell(shell)
        self.bypass = lambda: False      # config bypass_permissions: when true, nothing asks (hard blocks still hold)
        self.web = False                 # config web_search: the open web is off until the user turns it on
        self.searxng_url = ""            # config searxng_url: use this SearXNG instead of DuckDuckGo
        self.brain_search_url = ""       # config brain_search_url: brain-embed on the server, searched before the vault
        self.vault_dir = Path("~/vault").expanduser()   # config vault_dir
        self.memory_dir: Path | None = None              # config memory_dir (personal guides live in its guides/)
        self.vision: Callable[[], bool] = lambda: False   # does the active seat accept images (set by the Agent)
        self.on_ask: Callable[[list[dict]], Awaitable[list[dict]]] = _no_ask   # the question card (set by the UI / plain mode)
        self.lead_why = ""               # qwen style: the text before the calls, the why of a call that sent none (agent sets it)
        self.cur_why = ""                # the why of the call being run (its approval and its job show it)
        self.repaired = False            # the last call's arguments were broken JSON that toolrepair fixed
        self.cur_job = None              # the newest bash job (its card shows the output live)
        self.mcp = None                  # mcp_link.MCP when config has mcp_servers (set by the UI)
        self.home: smarthome.Home | None = None   # the smart-home tool when config has a home: block (set by the Agent)
        self.mail = None                 # chatmail.Mailman: the message tool, live once the UI runs it (set by the Agent)
        self.on_gripe: Callable[[str], str | None] = lambda text: None   # the Agent files it with its evidence (gripes.log)
        self.on_learn: Callable[[str, str], None] = lambda name, desc: None   # a guide just written: the UI's quiet line
        self.learn = True                # config learn: off = nothing writes a guide by itself
        self.agents = None               # subagents.Agents: what the agent tool starts (set by the Agent)
        self.off: frozenset[str] = frozenset()   # tools this Agent may not use (a subagent: agent, ask)
        # a subagent's stricter editing (every edit's old text must match exactly once, the main session's too): an
        # existing file may be changed only after this Agent read it, and the file must not have changed since the
        # read. seen: path -> (size, mtime_ns, content hash) as of its newest read or change.
        self.strict = False
        # a subagent's fence on shell commands (danger.fence): "" = fine, else why it is refused. None = the main
        # session, which has no fence (what leaves the project asks, as before).
        self.fence: Callable[[str], str] | None = None
        self.seen: dict[str, tuple[int, int, str]] = {}
        self.fetch_cap = 0               # a subagent's web_fetch page size in characters (0 = the normal pages)

    async def run(self, name: str, args_json: str) -> Result:
        """One tool call. Whatever comes back is safe to store and send: a lone surrogate in the text (a non-UTF-8
        byte read from a file, half an emoji echoed from the arguments) becomes U+FFFD here, because one of them in a
        message cannot be written to the session file or sent to the server."""
        r = await self._run(name, args_json)
        r.text, r.head, r.extra = toolrepair.scrub(r.text), toolrepair.scrub(r.head), toolrepair.scrub(r.extra)
        return r

    async def _run(self, name: str, args_json: str) -> Result:
        self.repaired = False
        try:
            try:
                args = json.loads(args_json or "{}")
            except ValueError:            # cut-off, fenced or unbalanced JSON: fix it when it can be fixed
                fixed = toolrepair.repair_json(args_json)
                if fixed is None:
                    raise
                args, self.repaired = json.loads(fixed), True
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except (ValueError, json.JSONDecodeError) as e:
            fn = getattr(self, "t_" + qwenstyle.to_internal(name, {})[0], None)
            return Result(f"Error: bad arguments ({e}). Send a JSON object" + (f" shaped like {_shape(fn)}" if fn else "")
                          + ".", False, "FAILED", name.upper())
        name, args = qwenstyle.to_internal(name, args)      # Qwen Code's names and parameters work in both styles
        self.cur_why = " ".join(str(args.get("why") or self.lead_why).split())[:160]
        if name in self.off:          # never sent in its tool list, but a model can still name it
            return Result(f"Refused: {name} is not available to a subagent. Decide for yourself, do the work here, and "
                          "list any assumptions in your final summary.", False, "BLOCKED", name.upper())
        if mcp_link.is_mcp(name):
            return await self._mcp(name, args)
        fn = getattr(self, "t_" + name, None)
        if fn is None:
            return Result(f"Error: no tool named {name}. Tools: read, list, grep, write, edit, artifact, bash, todo, recipe, web_search, web_fetch, vault_search, guide, job, map, gripe, agent, ask"
                          + (", look" if self.vision() else "") + (", home" if self.home is not None else "")
                          + (", message" if self.mail is not None and self.mail.on() else "") + ".",
                          False, "FAILED", name.upper())
        names = fn.__code__.co_varnames[1:fn.__code__.co_argcount]
        unknown = [k for k in args if k not in names and k not in ("why", "description")]
        if name == "job" and args.get("action") not in JOB_ACTIONS:
            unknown = []              # a made-up action (job start) gets the job tool's own pointer to bash, not an argument list
        if unknown:                   # why and description are the user's note and Qwen's name for it; to_internal renamed the rest
            return Result(f"Error: unknown argument(s) {', '.join(unknown)} for {name}. Arguments it takes: "
                          f"{', '.join(names)}. Shape: {_shape(fn)}.", False, "FAILED", name.upper())
        for k in names:     # a text argument sent as an object or a list (a JSON file's content, a command as argv)
            if fn.__annotations__.get(k) == "str" and isinstance(args.get(k), (dict, list)):
                kind = "an object" if isinstance(args[k], dict) else "a list"
                return Result(f"Error: {name}: {k} must be one string of text, you sent {kind}. Send it again with "
                              f"{k} as a single JSON string. Shape: {_shape(fn)}.", False, "FAILED", name.upper())
        try:
            return await fn(**{k: v for k, v in args.items() if k in names})
        except (TypeError, ValueError) as e:
            need = [n for n in names[:max(0, len(names) - len(fn.__defaults__ or ()))] if n not in args]
            if need:
                sent = ", ".join(k for k in args if k != "why") or "nothing"
                return Result(f"Error: {name} needs {', '.join(need)} (you sent: {sent}). Arguments it takes: "
                              f"{', '.join(names)}. Shape: {_shape(fn)}.", False, "FAILED", name.upper())
            return Result(f"Error: {e}", False, "FAILED", name.upper())
        except OSError as e:
            return Result(f"Error: {e.strerror or e}", False, "FAILED", name.upper())
        except Exception as e:        # anything else (an argument of a shape the tool did not expect): the model gets an
            log.exception("tool %s failed on its arguments", name)      # error it can act on, the turn goes on
            return Result(f"Error: {name} could not run with these arguments ({type(e).__name__}: {e}). Check each "
                          f"argument's type. Shape: {_shape(fn)}.", False, "FAILED", name.upper())

    def _note_read(self, p: Path) -> None:
        """Strict mode: remember the file as it is now (after this Agent read or wrote it)."""
        if self.strict:
            try:
                raw = p.read_bytes()
                st = p.stat()
            except OSError:
                return
            self.seen[str(p)] = (st.st_size, st.st_mtime_ns, hashlib.sha1(raw).hexdigest())

    def _stale(self, p: Path, rel: str, verb: str) -> str:
        """Strict mode: why this Agent may not change the existing file yet, in words it can act on; "" when it may."""
        was = self.seen.get(str(p))
        if was is None:
            return f"Refused: you have not read {rel} yet. Read it with the read tool first, then {verb} it."
        try:
            st = p.stat()
            if (st.st_size, st.st_mtime_ns) == was[:2] or hashlib.sha1(p.read_bytes()).hexdigest() == was[2]:
                return ""
        except OSError:
            return ""
        return f"Refused: {rel} changed since you read it (another agent or a command edited it). Read it again, then {verb} it."

    async def _mcp(self, name: str, args: dict) -> Result:
        """An MCP server's tool: runs unless mcp_link.needs_ok gives a reason to ask."""
        server, tool = mcp_link.split_name(name)
        head = f"{server.upper()} {tool}"
        if self.mcp is None:
            return Result("Error: no MCP servers are running.", False, "FAILED", head)
        if why := self.mcp.unavailable(name):          # say it can't run before asking him to approve it
            return Result(why, False, "FAILED", head)
        if why := self.mcp.needs_ok(server, tool, args):
            shown = json.dumps({k: v for k, v in args.items() if k != "why"}, ensure_ascii=False, indent=1)[:2000]
            d = await self._approve(f"mcp:{server}", head, shown, why)
            if d != "yes":
                return denied(d, f"Denied: the user did not approve {server} {tool}.", head)
        text, ok, pics = await self.mcp.call(name, args, self.vision())
        return Result(text, ok, "OK" if ok else "FAILED", head, {"images": pics} if pics else {})

    def _blocked(self, head: str, p: Path, dir_only=False) -> Result | None:
        if (self.policy.blocked_dir(p) if dir_only else self.policy.blocked_file(p)):
            return Result(f"Refused: {self.policy.why_blocked(p)}. Do not try again.", False, "BLOCKED", head)
        return None

    def _code_blocked(self, head: str, p: Path) -> Result | None:
        """A fix chat's hard block (Jack, 2026-11-30: the fixer changes THAT machine's setup, never AUTOGOD's code): write
        and edit refuse a path inside policy.code_root(). Bash is NOT covered: a command can reach a path no check
        can see (the same limit as command_blocked), so there the rule is in the fix prompt only."""
        if self.doctor() and under(p, code_root()):
            return Result("Refused: this is a fix chat, and a fix chat cannot change AUTOGOD's own code. Fix this "
                          "machine's setup instead (config, seats, paths, installs). If the cause is a bug in "
                          "AUTOGOD's code, explain it and file it with the gripe tool.", False, "BLOCKED", head)
        return None

    async def _approve(self, tool: str, title: str, detail: str, warning: str = "", sessionable=False) -> str:
        """The one permission: nothing asks unless a rule gave a reason (danger.py, outside the project, a secret).
        "always" lets that same reason through for the rest of the session."""
        if not warning or self.bypass():
            return "yes"
        key = f"{tool}:{warning}"
        if sessionable and key in self.allowed:
            return "yes"
        d = await self.ask(Ask(tool, title, detail, warning, sessionable, self.cur_why))
        if d == "always":
            self.allowed.add(key)
            return "yes"
        return d

    # -- read ----------------------------------------------------------------------------------
    async def t_read(self, path: str, offset: int = 1, limit: int = READ_LINES) -> Result:
        p = resolve(path, self.root)
        head = f"READ {_rel(p, self.root)}"
        if r := self._blocked(head, p):
            return r
        if not p.is_file():
            return Result(f"Error: {p} is not a file." + (" It is a folder; use list." if p.is_dir() else ""), False, "FAILED", head)
        if self.policy.is_secret(p):
            d = await self._approve("read-secret", head, str(p),
                                    "SECRET FILE: this may hold keys or passwords; its contents go to the model", False)
            if d != "yes":
                return denied(d, "Denied: the user did not allow reading this secret file.", head)
        pdf = p.suffix.lower() == ".pdf"
        if pdf:
            lines_in, err = await asyncio.to_thread(_pdf_lines, p)
            if err:
                return Result(err, False, "FAILED", head)
        elif _is_binary(p):
            return Result(f"Error: {p.name} is a binary file.", False, "FAILED", head)
        offset, limit = max(1, int(offset or 1)), max(1, min(int(limit or READ_LINES), 5000))
        out: list[str] = []
        total, size = 0, 0
        with contextlib.ExitStack() as stack:
            f = iter(lines_in) if pdf else stack.enter_context(open(p, encoding="utf-8", errors="replace"))
            for i, line in enumerate(f, 1):
                total = i
                if i < offset or len(out) >= limit or size >= READ_CHARS:
                    continue
                s = f"{i:>6}\t{line.rstrip(chr(10)).rstrip(chr(13))}"
                if len(s) + 1 > READ_CHARS - size:
                    s = s[:max(0, READ_CHARS - size - 1)]
                out.append(s)
                size += len(s) + 1
        body = "\n".join(out) or "(empty file)" if total else "(empty file)"
        if size >= READ_CHARS:
            body += "\n[character limit reached; narrow the read]"
        shown = f"lines {offset}-{offset + len(out) - 1} of {total}" if out else f"{total} lines"
        if out and offset + len(out) - 1 < total:
            body += f"\n[{shown}; read more with offset]"
        if not pdf:
            self._note_read(p)
        return Result(body, True, "OK", head, {"summary": shown})

    # -- look ----------------------------------------------------------------------------------
    async def image(self, path: str, head: str) -> tuple[dict | None, Result | None]:
        """Open an image for the model. (reference, None) when allowed, else (None, the refusal to hand back).
        The one place images are let through; policy.image_refusal decides. read/grep/write/edit/bash never do."""
        if not self.vision():
            return None, Result("Refused: the active server can't see images (its config has no vision: true). "
                                "Do not try again.", False, "BLOCKED", head)
        p, why, blocked = vision.check(self.policy, path, self.root)
        if p is None:
            return None, (Result(f"Refused: {why}. Do not try again.", False, "BLOCKED", head) if blocked
                          else Result(f"Error: {why}", False, "FAILED", head))
        if self.policy.is_secret(p):
            d = await self._approve("read-secret", head, str(p),
                                    "SECRET FILE: this may show keys or passwords; the picture goes to the model", False)
            if d != "yes":
                return None, denied(d, "Denied: the user did not allow looking at this secret-looking file.", head)
        try:
            return vision.make_ref(p, self.root), None
        except vision.ImageError as e:
            return None, Result(f"Error: {e}", False, "FAILED", head)

    async def t_look(self, path: str) -> Result:
        head = f"LOOK {_rel(resolve(path, self.root), self.root)}"
        ref, err = await self.image(path, head)
        if err:
            return err
        ref = cast(dict, ref)
        note = f"{ref['w']}x{ref['h']}, {_size(ref['bytes'])}"
        return Result(f"Looking at {ref['path']} ({note}). The picture is attached to this result.", True, "OK", head,
                      {"summary": note, "images": [ref]})

    # -- list ----------------------------------------------------------------------------------
    async def t_list(self, path: str = ".") -> Result:
        p = resolve(path, self.root)
        head = f"LIST {_rel(p, self.root) or '.'}"
        if r := self._blocked(head, p, dir_only=True):
            return r
        if not p.is_dir():
            return Result(f"Error: {p} is not a folder.", False, "FAILED", head)
        dirs, files = [], []
        with os.scandir(p) as it:
            for e in it:
                ep = Path(e.path)
                try:
                    if e.is_dir():
                        if not self.policy.blocked_dir(ep):
                            dirs.append(e.name + "/")
                    elif not self.policy.blocked_file(ep):
                        files.append((e.name, e.stat().st_size))
                except OSError:
                    continue
        dirs.sort(key=str.lower)
        files.sort(key=lambda x: x[0].lower())
        lines = dirs + [f"{n}  ({_size(s)})" for n, s in files]
        cut = len(lines) > 500
        lines = lines[:500]
        body = f"{p}\n" + ("\n".join(lines) if lines else "(empty)") + ("\n[first 500 entries]" if cut else "")
        return Result(body, True, "OK", head, {"summary": f"{len(dirs)} folders, {len(files)} files"})

    async def t_map(self, path: str = ".", glob: str = "") -> Result:
        p = resolve(path, self.root)
        head = f"MAP {_rel(p, self.root) or '.'}"
        if r := self._blocked(head, p, dir_only=p.is_dir()):
            return r
        if not p.exists():
            return Result(f"Error: {p} does not exist.", False, "FAILED", head)
        from .repomap import build
        text = await asyncio.to_thread(build, self.root, p, str(glob or ""), self.policy.blocked_dir, self.policy.blocked_file)
        return Result(text, True, "OK", head)

    # -- grep ----------------------------------------------------------------------------------
    async def t_grep(self, pattern: str, path: str = ".", glob: str = "", names: bool = False,
                     ignore_case: bool = False, before: int = 0, after: int = 0, context: int = 0) -> Result:
        p = resolve(path, self.root)
        head = f"GREP {pattern}"
        if r := self._blocked(head, p, dir_only=True):
            return r
        try:
            rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as e:
            return Result(f"Error: bad regex ({e}).", False, "FAILED", head)
        try:
            c = max(0, min(int(context or 0), GREP_CONTEXT_MAX))
            ctx = (max(0, min(int(before), GREP_CONTEXT_MAX)) if before else c,
                   max(0, min(int(after), GREP_CONTEXT_MAX)) if after else c)
        except (TypeError, ValueError):
            return Result("Error: before, after and context must be numbers of lines.", False, "FAILED", head)
        return await asyncio.to_thread(self._grep, rx, p, glob, bool(names), head, ctx)

    def _grep(self, rx, p: Path, glob: str, names: bool, head: str, ctx: tuple[int, int] = (0, 0)) -> Result:
        body, count = grep(self.policy, self.root, _rg_exe(), rx, p, glob, names, ctx, OUT_CHARS)
        return Result(body, True, "OK", head, {"summary": f"{count} matches"})

    # -- web_search / vault_search ---------------------------------------------------------------
    async def t_web_search(self, query: str, results: int = 4) -> Result:
        head = f"WEB {query[:60]}"
        if not self.web:
            return Result("Web search is off. Tell the user to set web_search: true in ~/.autogod/config.yaml.",
                          False, "BLOCKED", head)
        text = await search.web(query, results, self.searxng_url)
        n = len(re.findall(r"^\d+\. ", text, re.M))
        return Result(text, True, "OK", head, {"summary": f"{n} results"})

    async def t_web_fetch(self, url: str, start: int = 0, focus: str = "", part: int = 0) -> Result:
        head = f"FETCH {url[:80]}"
        if not self.web:
            return Result("The web is off. Tell the user to set web_search: true in ~/.autogod/config.yaml.",
                          False, "BLOCKED", head)
        text, summary = await search.fetch(url, start, str(focus or ""), part, self.fetch_cap)
        ok = not text.startswith(("Fetch failed", "Only http", "The page answered"))
        return Result(text, ok, "OK" if ok else "FAILED", head, {"summary": summary})

    async def t_vault_search(self, query: str, results: int = 6) -> Result:
        head = f"VAULT {query[:60]}"
        brain = asyncio.create_task(search.brain(query, self.brain_search_url, self.memory_dir / "notes", results)) \
            if self.brain_search_url and self.memory_dir else None
        try:      # the scan stops itself after VAULT_SECS; this is the backstop for a read that blocks (cloud-synced file)
            text = await asyncio.wait_for(asyncio.to_thread(
                search.vault, query, self.vault_dir, results,
                lambda p: self.policy.blocked_file(p) or self.policy.is_secret(p), search.VAULT_SECS,
                (id(self.policy), tuple(self.policy.blocked), tuple(self.policy.secret))), search.VAULT_SECS + 10)
        except asyncio.TimeoutError:
            text = "Error: vault search timed out; the vault folder is not answering."
        found, down = "", ""
        if brain:
            try:
                found = await brain
            except RuntimeError as e:
                down = str(e)
        if found:              # the brain is current; the old vault is history: brain first
            text = f"From the brain (current notes, trust these first):\n{found}\n\nFrom the old vault (history):\n{text}"
        elif text.startswith("Error:"):
            return Result((down + "\n" if down else "") + text + " Try again with other keywords, or skip it.",
                          False, "FAILED", head)
        if down:               # what follows is the old vault only: say so at the top
            text = f"{down}. These are old-vault results only.\n\n{text}"
        n = len(re.findall(r"^\S.*\.md$", text, re.M))
        return Result(text, True, "OK", head, {"summary": f"{n} notes"})

    async def t_ask(self, questions=None) -> Result:
        qs, err = check_questions(questions)
        if err:
            return Result(err, False, "FAILED", "ASK")
        answers = await self.on_ask(qs)
        lines: list[str] = []
        for q, a in zip(qs, answers):
            if a.get("skipped"):
                lines.append(f"{q['tag']}: skipped")
            elif a.get("other") is not None:
                lines.append(f"{q['tag']}: other: {a['other']}")
            else:
                lines.append(f"{q['tag']}: " + ", ".join(a.get("picked") or []))
        if answers and all(a.get("interrupted") for a in answers):
            return Result("interrupted", False, "FAILED", "ASK")
        if all(a.get("skipped") for a in answers):
            lines.append("The user skipped, use your best call.")
        return Result(chr(10).join(lines), True, "OK", "ASK " + " / ".join(q["tag"] for q in qs))

    async def t_guide(self, name: str, page: str = "", action: str = "", description: str = "",
                      body: str = "") -> Result:
        action = str(action).strip().lower()
        if action in ("save", "patch"):
            head = f"GUIDE {action.upper()} {name[:40]}"
            if not self.learn:
                return Result("Refused: config learn is off, so nothing writes guides by itself. Tell the user.",
                              False, "BLOCKED", head)
            ok, what = await asyncio.to_thread(guides.save if action == "save" else guides.patch,
                                              name, description, body, self.memory_dir)
            if not ok:
                return Result(f"Refused: {what}", False, "FAILED", head, {"summary": what[:80]})
            desc = guides.learned_description(what)
            self.on_learn(what, desc)
            return Result(f"Saved learned guide {what} ({desc}). It is in the guide list from now on, in "
                          "~/.autogod/guides/learned/. The user puts it back with /guides undo.",
                          True, "OK", head, {"summary": desc[:60]})
        head = f"GUIDE {name[:40]}" + (f" {page[:30]}" if page else "")
        ok, text = await asyncio.to_thread(guides.load, self.memory_dir, name, page, self.policy.blocked_file)
        if ok and not page and recipes.is_recipe(text):
            text += "\n\n" + self._board_recipe(name.strip().lower(), text)
        return Result(text, ok, "OK" if ok else "FAILED", head, {"summary": f"{len(text)} chars" if ok else "not found"})

    # -- recipe --------------------------------------------------------------------------------
    def _board_recipe(self, name: str, text: str) -> str:
        """A recipe was opened: its steps go on the scoreboard, locked. Returns the note for the model."""
        if self.recipe and self.recipe.approved and not self.recipe.finished():
            return (f"[Recipe {self.recipe.name} is still running. Finish it, or recipe stop, before opening "
                    f"another.]")
        r, why = recipes.parse(name, text)
        if r is None:
            return f"[{why} Tell the user; don't try to install it by hand.]"
        self.recipe = r
        self._show_recipe()
        return (f"[This is a recipe; its {len(r.steps)} steps are on the scoreboard, locked. Tell the user in a "
                f"line or two what it adds and what it needs, and ask if they want it. If they say yes, call recipe "
                f"with action start and name {name}. Never run its steps with bash yourself.]")

    def _show_recipe(self) -> None:
        self.todos = self.recipe.board() if self.recipe else []
        self.on_todo(self.todos)

    async def t_recipe(self, action: str, name: str = "") -> Result:
        action = str(action).strip().lower()
        r = self.recipe
        head = f"RECIPE {action} {r.name if r else name}".strip()
        if action == "start":
            name = (name or (r.name if r else "")).strip().lower()
            if not r or r.name != name:
                p = guides.find(self.memory_dir, self.policy.blocked_file).get(name)
                text = guides._read(p, self.policy.blocked_file) if p else ""
                if not recipes.is_recipe(text):
                    return Result(f"Error: no recipe named {name!r}. Recipes are guides marked kind: recipe.",
                                  False, "FAILED", head)
                if r and r.approved and not r.finished():
                    return Result(f"Error: recipe {r.name} is still running. recipe stop first.", False, "FAILED", head)
                r, why = recipes.parse(name, text)
                if r is None:
                    return Result(f"Error: {why}", False, "FAILED", head)
                self.recipe = r
                self._show_recipe()
            if r.approved:
                return Result("Already approved. Use recipe next.", True, "OK", head)
            cmds = "\n".join([c for c in [r.done_if] if c] + [c for s in r.steps for c in (s.do, s.check, s.undo) if c])
            if self.policy.command_blocked(cmds):
                self.recipe = None
                self._show_recipe()
                return Result("Refused: this recipe touches a private, blocked folder.", False, "BLOCKED", head)
            # Installing always asks, and never "for this session".
            d = await self.ask(Ask("recipe", f"INSTALL {r.name}", r.plan_text(), "INSTALLS SOFTWARE", False))
            if d not in ("yes", "always"):
                self.recipe = None
                self._show_recipe()
                return denied(d, "Denied: the user did not want this installed. Nothing ran.", head)
            r.approved = True
            if r.done_if and (await self._sh(r.done_if))[0]:
                for step in r.steps:
                    step.status = "done"
                self._show_recipe()
                self.recipe = None
                return Result(f"{r.name} already works on this machine, so nothing was installed. Tell the user.",
                              True, "OK", head)
            return Result(f"Approved. {len(r.steps)} steps. Call recipe next to run step 1.", True, "OK", head)
        if action == "undo" and not r:
            r = self.stopped
        if not r:
            return Result("Error: no recipe is on the scoreboard. Open one with the guide tool.", False, "FAILED", head)
        if action in ("next", "check"):
            if not r.approved:
                return Result("Error: not approved yet. Call recipe start first.", False, "FAILED", head)
            curr = r.current()
            if curr is None:
                return Result("All steps are done.", True, "OK", head)
            n = r.steps.index(curr) + 1
            curr.status = "in_progress"
            self._show_recipe()
            ok, out = await self._sh(curr.check)
            if ok:                                   # already there: tick it without running anything
                return self._ticked(r, curr, n, "Its check already passed, so nothing ran.", head)
            if action == "next" and curr.do:
                curr.ran = True
                ok, out = await self._sh(curr.do, 600)
                if not ok:
                    return Result(f"Step {n} ({curr.text}) failed. It stays open.\n\n{out}\n\nFix the cause (ask the "
                                  f"user if you're unsure), then recipe check, or recipe stop.", False, "FAILED", head)
                ok, out = await self._sh(curr.check)
                if ok:
                    return self._ticked(r, curr, n, "", head)
            return Result(f"Step {n} ({curr.text}): the check failed, so it stays open.\n\n{out}\n\nFix the cause, then "
                          f"recipe check, or recipe stop.", False, "FAILED", head)
        if action == "stop":
            self.recipe, self.stopped = None, r
            undo = r.undo_text()
            done = sum(s.status == "done" for s in r.steps)
            for s in r.steps:
                if s.status == "in_progress":
                    s.status = "pending"
            self.todos = r.board()
            self.on_todo(self.todos)                 # what ran stays on the board, nothing hidden
            return Result(f"Stopped {r.name} at {done}/{len(r.steps)}. "
                          + (f"These ran (tell the user, they can recipe undo):\n{undo}" if undo else "Nothing ran."),
                          True, "OK", head)
        if action == "undo":
            ran = [s for s in reversed(r.steps) if s.ran and s.undo]
            if not ran:
                return Result("Nothing to undo.", True, "OK", head)
            d = await self.ask(Ask("recipe", f"UNDO {r.name}", "\n".join(s.undo for s in ran), "", False))
            if d not in ("yes", "always"):
                return denied(d, "Denied: the user did not approve the undo.", head)
            results = []
            for s in ran:
                ok, o = await self._sh(s.undo, 600)
                results.append(f"{'ok' if ok else 'FAILED'}: {s.text}" + ("" if ok else f"\n{o}"))
                if ok:
                    s.ran, s.status = False, "pending"
            self._show_recipe()
            return Result("\n".join(results), all(o.startswith("ok") for o in results), "OK", head)
        return Result("Error: action must be start, next, check, stop or undo.", False, "FAILED", head)

    def _ticked(self, r: recipes.Recipe, s: recipes.Step, n: int, note: str, head: str) -> Result:
        s.status = "done"
        self._show_recipe()
        if r.finished():
            self.recipe = None                       # unlocks the todo tool; the board stays
            return Result(f"Step {n} done. {note} All {len(r.steps)} steps passed: {r.name} is installed. Tell the "
                          f"user what they can do now.".replace("  ", " "), True, "OK", head)
        return Result(f"Step {n} done. {note} Call recipe next for step {n + 1} "
                      f"({r.steps[n].text}).".replace("  ", " "), True, "OK", head)

    async def _sh(self, command: str, timeout: int = 120) -> tuple[bool, str]:
        """Run a recipe command in the home folder: (exit 0, output). Approval was given up front."""
        pkg = str(Path(__file__).resolve().parent.parent)      # so `{python} -m autogod_code...` works from home
        env = dict(os.environ, PYTHONPATH=pkg + os.pathsep + os.environ.get("PYTHONPATH", ""))
        code, text = await self._exec(command, timeout, Path.home(), env)
        return code == 0, (_clip(text, 6000) or "(no output)") + f"\n[exit code {code}]"

    # -- write ---------------------------------------------------------------------------------
    async def t_write(self, path: str, content: str) -> Result:
        p = resolve(path, self.root)
        rel = _rel(p, self.root)
        head = f"WRITE {rel}"
        if r := self._blocked(head, p):
            return r
        if r := self._code_blocked(head, p):
            return r
        if p.is_dir():
            return Result(f"Error: {p} is a folder.", False, "FAILED", head)
        warn = "OUTSIDE PROJECT" if self.policy.outside(p) else ""
        if self.policy.is_secret(p):
            warn = (warn + " · " if warn else "") + "SECRET FILE"
        if ".git" in (x.lower() for x in p.parts):    # hooks and config run programs on the next git command
            warn = (warn + " · " if warn else "") + "GIT HOOKS/CONFIG"
        if self.strict and p.is_file() and (why := self._stale(p, rel, "overwrite")):
            return Result(why, False, "FAILED", head)
        if bad := broken_char(content):
            return Result(f"Error: {rel} was not written: {bad}", False, "FAILED", head)
        verb = "overwrite" if p.exists() else "create"
        lines = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
        preview = f"{verb} {p} ({lines} lines)\n\n" + _clip(content, 4000)
        d = await self._approve("write", head, preview, warn)
        if d != "yes":
            return denied(d, "Denied: the user did not approve this write.", head)
        if verb == "overwrite" and "\r" not in content:      # a CRLF file stays CRLF when its new text came with \n
            with contextlib.suppress(OSError), open(p, "rb") as f:
                was = f.read(1 << 20)
                if was.count(b"\r\n") and was.count(b"\r\n") == was.count(b"\n"):
                    content = content.replace("\n", "\r\n")
        data = content.encode("utf-8")
        old = None                                   # what it held, only when parse_note will look at it
        if verb == "overwrite" and p.suffix.lower() in PARSED:
            with contextlib.suppress(OSError):
                old = p.read_bytes().decode("utf-8", errors="replace")
        if verb == "create":
            self.made.add(norm(p))
        self.before_change(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        save_bytes(p, data)
        self._note_read(p)
        self.after_change(p)
        return Result(f"Wrote {p} ({lines} lines).{parse_note(p, rel, old, content)}", True, "OK", head, {"summary": f"{'overwritten' if verb == 'overwrite' else 'created'}, {lines} lines"})

    # -- artifact ------------------------------------------------------------------------------
    async def t_artifact(self, title: str, html: str) -> Result:
        """A page for the user (Jack, 2026-11-30): saved under HOME/artifacts; the app draws it in the chat, the
        terminal opens it in the browser (both read Result.extra["artifact"])."""
        title = " ".join(str(title).split())[:80] or "page"
        head = f"PAGE {title}"
        if not html.strip():
            return Result("Error: html is empty. Send the whole page.", False, "FAILED", head)
        if len(html) > ARTIFACT_MAX:
            return Result(f"Error: the page is {len(html):,} characters; the most is {ARTIFACT_MAX:,}. Make it smaller.",
                          False, "FAILED", head)
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "page"
        p = HOME / "artifacts" / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html, encoding="utf-8", newline="")
        return Result(f"Showed the page \"{title}\" to the user (saved at {p}). To change it, call artifact again with "
                      "the whole new page.", True, "OK", head,
                      {"summary": f"{len(html):,} characters", "artifact": {"title": title, "html": html, "path": str(p)}})

    # -- edit ----------------------------------------------------------------------------------
    async def t_edit(self, path: str, old_string: str = "", new_string: str = "", replace_all: bool = False,
                     edits: list | None = None) -> Result:
        p = resolve(path, self.root)
        rel = _rel(p, self.root)
        head = f"EDIT {rel}"
        if r := self._blocked(head, p):
            return r
        if r := self._code_blocked(head, p):
            return r
        if not p.is_file():
            return Result(f"Error: {p} does not exist. Use write to create it.", False, "FAILED", head)
        multi = edits is not None
        if multi and not (isinstance(edits, list) and edits):
            return Result(f"Error: {rel}: edits must be a list of {{old_string, new_string}}.", False, "FAILED", head)
        if not multi and old_string == new_string:
            return Result(f"Error: {rel}: old_string and new_string are the same.", False, "FAILED", head)
        sent = ([(e.get("old_string"), e.get("new_string")) for e in edits if isinstance(e, dict)] if multi
                else [(old_string, new_string)])
        for i, pair in enumerate(sent, 1):           # half an emoji in the new text used to empty the file on the way out
            for label, v in zip(("old_string", "new_string"), pair):
                if isinstance(v, str) and (bad := broken_char(v)):
                    which = f"edit {i} {label}" if multi else label
                    return Result(f"Error: {rel} was not changed: in {which} {bad}", False, "FAILED", head)
        raw = p.read_bytes()
        if b"\0" in raw[:4096]:
            return Result(f"Error: {rel} is a binary file.", False, "FAILED", head)
        if self.strict and (why := self._stale(p, rel, "edit")):
            return Result(why, False, "FAILED", head)
        text = raw.decode("utf-8", errors="surrogateescape")
        crlf = text.count("\r\n")
        mixed = bool(crlf) and text.count("\n") > crlf       # CRLF and LF lines in one file: each keeps its own
        body = text.replace("\r\n", "\n")
        failed = ""
        if multi:                                    # in memory, in order; each edit that matches is applied, each miss reported
            out, pairs, bad = body, [], []
            for i, e in enumerate(edits, 1):
                if not isinstance(e, dict) or not isinstance(e.get("old_string"), str) or not isinstance(e.get("new_string"), str):
                    bad.append(f"edit {i}: needs old_string and new_string.")
                    continue
                o, n = e["old_string"].replace("\r\n", "\n"), e["new_string"].replace("\r\n", "\n")
                if o == n:
                    bad.append(f"edit {i}: old_string and new_string are the same.")
                    continue
                res, note = apply_exact(out, o, n, bool(e.get("replace_all")))
                if res is None:
                    bad.append(f"edit {i}: {note.removeprefix('Error: ')}{near_line(out, o, note)}")
                    continue
                out = res
                pairs.append((o, n))
            if bad:
                failed = (f"\n{len(bad)} of {len(edits)} edits NOT applied in {rel} (the others were; do not repeat them):\n"
                          + "\n".join(bad))
            if not pairs:
                return Result(f"Error: no edit was applied in {rel}. Nothing was changed.\n" + "\n".join(bad),
                              False, "FAILED", head)
            how = f" ({len(pairs)} of {len(edits)} edits)" if bad else f" ({len(pairs)} edits)"
        else:
            old, new = old_string.replace("\r\n", "\n"), new_string.replace("\r\n", "\n")
            out, how = apply_exact(body, old, new, bool(replace_all))
            if out is None:
                return Result(f"Error editing {rel}: {how.removeprefix('Error: ')}{near_line(body, old, how)}", False, "FAILED", head)
        disk = keep_endings(text, out) if mixed else out.replace("\n", "\r\n") if crlf else out
        try:                                         # everything that can fail is done before the file is opened
            data = disk.encode("utf-8", errors="surrogateescape")
        except UnicodeEncodeError as e:
            return Result(f"Error: {rel} was not changed: the new text cannot be written as UTF-8 ({e.reason}).",
                          False, "FAILED", head)
        preview, added, removed = file_diff(toolrepair.scrub(body), toolrepair.scrub(out))
        warn = "OUTSIDE PROJECT" if self.policy.outside(p) else ""
        if self.policy.is_secret(p):
            warn = (warn + " · " if warn else "") + "SECRET FILE"
        if ".git" in (x.lower() for x in p.parts):    # hooks and config run programs on the next git command
            warn = (warn + " · " if warn else "") + "GIT HOOKS/CONFIG"
        d = await self._approve("edit", head, f"{p}\n\n" + preview, warn)
        if d != "yes":
            return denied(d, "Denied: the user did not approve this edit.", head)
        if self.strict and p.read_bytes() != raw:
            return Result(f"Refused: {rel} changed during approval. Read it again, then edit it.", False, "FAILED", head)
        self.before_change(p)
        shown = toolrepair.scrub(edit_context(body, out)) + parse_note(p, rel, body, out)
        save_bytes(p, data)
        self._note_read(p)
        self.after_change(p)
        return Result(f"Edited {p}{how}.{shown}{failed}", True, "OK", head, {"summary": f"+{added} -{removed}", "diff": preview})

    # -- bash ----------------------------------------------------------------------------------
    async def t_todo(self, steps: list = None, todos: list = None) -> Result:
        steps = steps if steps is not None else todos      # "todos" and "content" are what other tools call them
        clean = []
        for s in steps if isinstance(steps, list) else []:
            txt = str(s.get("text") or s.get("content") or "").strip() if isinstance(s, dict) else ""
            if txt:
                st = str(s.get("status", "pending"))
                clean.append({"text": txt[:200],
                              "status": st if st in ("pending", "in_progress", "done") else "pending"})
        if not clean:
            return Result("Error: send steps as a list of {text, status}, for example "
                          "steps=[{\"text\": \"read the code\", \"status\": \"in_progress\"}].", False, "FAILED", "TODO")
        if self.recipe and self.recipe.approved:
            return Result(f"Error: recipe {self.recipe.name} is on the scoreboard and its steps are locked. Use the "
                          f"recipe tool (next / check / stop).", False, "FAILED", "TODO")
        self.recipe = None                           # a recipe that was only shown, never started, gives way
        self.todos = clean
        self.on_todo(clean)
        done = sum(1 for s in clean if s["status"] == "done")
        return Result(f"Plan updated: {done}/{len(clean)} done.", True, "OK", "TODO",
                      {"summary": f"{done}/{len(clean)} done"})

    async def t_bash(self, command: str, timeout: int = 0, wait: bool = True) -> Result:
        head = f"RUN {command.strip().splitlines()[0][:120] if command.strip() else ''}"
        hit = self.policy.command_blocked(command)
        if hit:
            return Result("Refused: that command touches a private, blocked folder. Do not try again.", False, "BLOCKED", head)
        if self.fence is not None and (why := self.fence(command)):     # a subagent: kept inside its own folder
            return Result(f"Refused: {why}. You work only inside {self.root}. Do not try again; do it inside your "
                          "folder, or say in your summary that it needs doing.", False, "BLOCKED", head)
        d = await self._approve("bash", head, f"in {self.root}\n\n{command}", danger.command(command, self.root, self.policy, self.made), True)
        if d != "yes":
            return denied(d, "Denied: the user did not approve this command.", head)
        if self.before_command is not None:
            await asyncio.to_thread(self.before_command, self.root)
        try:
            t = max(1, min(int(timeout or self.bg_after), 600))
        except (TypeError, ValueError):
            return Result("Error: timeout must be a number of seconds.", False, "FAILED", head)
        # bash_timeout is the hard cap on a waited command (even after it moves to the background); a longer
        # timeout the model asked for raises it. wait=False jobs are meant to live on (servers), so no cap.
        cap = 0 if wait is False or self.bash_timeout <= 0 else max(int(self.bash_timeout), t)
        try:
            job = await self.jobs.start_bash(command, self.root, self.shell, cap)
        except RuntimeError as e:
            return Result(f"Error: {e}", False, "FAILED", head)
        job.why = self.cur_why
        self.cur_job = job                   # the screen reads its output into the open card while it runs
        if wait is False:
            job.notify = True
            return Result(f"Started job {job.id} in the background: {command.strip()}. You will get a [jobs] note "
                          "when it ends (exit code + last lines). Meanwhile: job output / wait / stop.",
                          True, "BACKGROUND", head, {"summary": f"job {job.id}"})
        try:
            done = await self.jobs.wait(job, t)
        except asyncio.CancelledError:
            await self.jobs.stop(job)        # Esc: the user stopped waiting, so the command goes too
            raise
        if not done:
            job.notify = True
            return Result(f"Still running after {t} s, so it moved to the background as job {job.id} (not stopped). "
                          f"Output so far:\n{self.jobs.output(job, 20)}\nYou will get a [jobs] note when it ends.",
                          True, "BACKGROUND", head, {"summary": f"job {job.id}"})
        body = _clip(self.jobs.output(job, 10**6).replace("(no output yet)", ""), hint=CUT_HINT) or "(no output)"
        code = job.code
        quiet = not job.capped and _no_match(command, code)
        body += f"\n[exit code {code}" + (": nothing matched or the files differ, not an error]" if quiet else "]")
        if job.capped:
            body += f"\nStopped: the command ran longer than {job.capped} s (bash_timeout) and was killed."
        return Result(body, code == 0 or quiet, "OK" if code == 0 else "OK (no match)" if quiet else f"FAILED (exit {code})",
                      head, {"summary": f"killed after {job.capped} s" if job.capped else f"exit {code}"})

    def _jl(self, job) -> str:
        """jobs.line plus, for a running agent, one line saying where it is in the pool."""
        extra = self.agents.status_text(job) if self.agents is not None else ""
        return self.jobs.line(job) + (f"\n{extra}" if extra else "")

    async def t_job(self, action: str, id: int = 0, seconds: int = 60, lines: int = 40, agent: int = 0,
                    priority: str = "") -> Result:
        head = f"JOB {action}" + (f" {id}" if id else "")
        if action == "priority":
            head = f"AGENT {agent} priority {priority}"
            if self.agents is None:
                return Result("Error: subagents are not available here.", False, "FAILED", head)
            return await self.agents.set_priority(int(agent or 0), str(priority or ""), head)
        if action == "status":
            rows = [self._jl(j) for j in self.jobs._jobs.values()]
            return Result("\n".join(rows) or "No jobs yet.", True, "OK", head)
        if action not in JOB_ACTIONS:
            return Result(f"Error: job has no action {action!r}. Actions: status, output, wait, stop, priority. To start "
                          "a command in the background use bash with wait false; to start a helper use agent.",
                          False, "FAILED", head)
        job = self.jobs.get(int(id or 0))
        if job is None:
            return Result(f"Error: no job {id}. Jobs:\n{self.jobs.summary() or '(none)'}", False, "FAILED", head)
        if action == "output":
            return Result(f"{self.jobs.line(job)}\n{self.jobs.output(job, int(lines or 40))}", True, "OK", head)
        if action == "wait":
            s = max(1, min(int(seconds or 60), 600))
            if await self.jobs.wait(job, s):
                return Result(f"{self.jobs.line(job)}\n{self.jobs.output(job, int(lines or 40))}", True, "OK", head)
            return Result(f"Still running after {s} s.\n{self.jobs.line(job)}\n{self.jobs.output(job, 20)}",
                          True, "OK", head)
        if action == "stop":
            await self.jobs.stop(job)
            return Result(f"Stopped. {self.jobs.line(job)}", True, "OK", head)
        return Result("Error: action must be status, output, wait, stop or priority.", False, "FAILED", head)

    async def t_gripe(self, text: str) -> Result:
        """The model complains about the harness: filed at once with evidence, nothing asked, nothing to wait for."""
        got = self.on_gripe(str(text))
        return Result(got if isinstance(got, str) and got else "Noted.", True, "OK", "GRIPE")

    async def t_home(self, action: str, target: str = "", value: str = "") -> Result:
        """Lights, plugs and scenes through the Alexa account (home.py). No approval: it is a light switch."""
        head = f"HOME {action} {target}".strip()[:80]
        if self.home is None:
            return Result("The home tool is off on this machine (no home: block in ~/.autogod/config.yaml).",
                          False, "BLOCKED", head)
        try:
            text = await self.home.run(str(action), str(target or ""), str(value or ""))
        except smarthome.HomeError as e:
            return Result(str(e), False, "FAILED", head)
        except httpx.HTTPError as e:
            return Result(f"Could not reach Alexa ({type(e).__name__}). Try again in a moment.", False, "FAILED", head)
        return Result(text, True, "OK", head, {"summary": text.splitlines()[0][:80] if text else ""})

    async def t_message(self, action: str, to: str = "", text: str = "") -> Result:
        """Another AUTOGOD session, on any machine, through the core (chatmail.py). No approval: it is a chat message."""
        head = f"MESSAGE {action} {to}".strip()[:80]
        if self.mail is None or not self.mail.on():
            return Result("The message tool is off in this chat (incognito, or not a window's own chat).",
                          False, "BLOCKED", head)
        if action == "list":
            text = await asyncio.to_thread(self.mail.list_text)
            return Result(text, True, "OK", head, {"summary": text.splitlines()[0][:80]})
        if action != "send":
            return Result("action must be list or send.", False, "FAILED", head)
        ok, said = await asyncio.to_thread(self.mail.send, to, text)
        return Result(said, ok, "OK" if ok else "FAILED", head, {"summary": said.splitlines()[0][:80]})

    async def t_agent(self, task: str = "", title: str = "", git_copy: bool = False, priority: str = "normal",
                      seat: str = "") -> Result:
        title = " ".join(str(title or "").split())[:60] or "subagent"
        head = f"AGENT {title}"
        if self.agents is None:
            return Result("Error: subagents are not available here.", False, "FAILED", head)
        if not str(task or "").strip():
            return Result("Error: agent needs a task: full instructions for a model that has not seen this chat.",
                          False, "FAILED", head)
        prio = str(priority or "normal").strip().lower()
        return await self.agents.start(str(task).strip(), title, git_copy is True or str(git_copy).lower() == "true",
                                       priority=prio if prio in ("high", "low") else "normal", seat=str(seat or ""))

    async def _exec(self, command: str, t: int, cwd: Path, env: dict | None = None) -> tuple[int | None, str]:
        """Run one command in the shell: (exit code, output); code None = timed out and stopped."""
        kw: _ProcessOptions = {}
        if sys.platform.startswith("win"):
            kw["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                   | winjob.suspended_flag())
        else:
            kw["start_new_session"] = True
        argv, env = shell_args(self.shell, command, env)
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kw)
        winjob.adopt(proc)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), t)
            winjob.release(proc)
            return exit_code(self.shell, proc.returncode), out.decode("utf-8", errors="replace").replace("\r\n", "\n")
        except asyncio.TimeoutError:
            kill(proc)
            return None, f"timed out after {t} s and was stopped"
        except asyncio.CancelledError:
            kill(proc)
            raise


def _size(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"
