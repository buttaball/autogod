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

from . import autojudge, danger, mcp_link, guides, ondemand, qwenstyle, redact, search, toolrepair, vision, voiceok, webpage, winjob
from . import home as smarthome   # the home tool (HOME below is the ~/.autogod folder)
from .config import HOME
from .jobs import Jobs, exit_code, kill, shell_args
from .grep_tool import GREP_CONTEXT_MAX, _is_binary, _rel, _rg_exe, grep
from .policy import Policy, code_root, norm, resolve, under
from .tools_edit import (PARSED, apply_exact, broken_char, edit_context, file_diff, keep_endings, near_line,
                         parse_note, save_bytes)

log = logging.getLogger("autogod.tools")


# (tools felt slow.) A tool's result is read back in before the next step can start: on saturn a
# 2,000-line read (~20K tokens) cost 11-13 s and a 7K-token grep 4.3 s, while the tools ran in 1-75 ms. Reads page by
# 1,000 lines / 40K characters, grep stops at 10K characters with a count per file, so a big result asks for less.
READ_LINES = 1000
READ_CHARS = 40_000
OUT_CHARS = 30_000
GREP_CHARS = 10_000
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
    total: str = ""       # what the page says a purchase comes to, for the question asked out loud


MAX_PRESSES = 30                     # in one desktop click call
MAX_STEPS = 12                       # in one browser do call
WEB_WAITS = (0.0, 0.3, 0.7, 1.5)     # looks for a label a web page hasn't drawn yet
PAGE_CHARS = 6_000                   # of the new page, after a browser action
_WEB_ACTS = {"click", "fill", "press_key", "type_text", "navigate_page", "select_page", "new_page", "close_page"}
_STEPS = ("go", "tab", "click", "fill", "key")
LABEL_WAITS = (0.0, 0.15, 0.4)   # looks for a label that isn't on screen yet: the first is the screen it has
ASK_TIMEOUT = 60   # seconds an approval waits: no answer = not run, and the model says so and moves on
HERE_FOR = 900     # auto mode: seconds after their last key, click or spoken words that they still count as here
BLOCKED_SO = ("Do not get to the same result another way: no terminal command, script or other tool in its place. Tell the "
              "user in plain words what was blocked and why. Carry on only with parts of the job that don't need it, and "
              "list what was blocked at the end.")
TG_ASK_TIMEOUT = 600   # ...but 10 minutes when the ask also reached their phone with 👍/👎 buttons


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
    """A no. Nobody there to say yes: the model says what was blocked and leaves it (told to , it went around a blocked desktop through the terminal)."""
    if d == "timeout":
        text = "Not run: the user didn't answer in time. Don't ask for this again and don't wait. " + BLOCKED_SO
    elif d.startswith("judged:"):                    # autojudge.py said no and nobody was asked
        text = (f"Not run: auto mode turned this down, because the user didn't ask for it and {d[7:]}. Don't do the same thing "
                "another way. Carry on with everything that doesn't need it; if there is a way that loses and sends nothing, "
                "take that. Say at the end what you left out, so the user can tell you to do it.")
    elif d.startswith("auto:"):                      # auto mode refused it: they are away, or this is a subagent
        text = f"Not run: auto mode blocked this and the user isn't there to allow it ({d[5:]}). Don't retry it. " + BLOCKED_SO
    elif d.startswith("no:") and d[3:].strip():      # they typed why on the card
        text += (f' They said why: "{d[3:].strip()}". Follow that: change course the way they said, and do not ask '
                 "for the same thing again.")
    return Result(text, False, "DENIED", head)


AUTO_LOG = HOME / "auto-mode.jsonl"   # every call auto mode made, for the morning summary


_PRIVATE_BIT = re.compile(r"\s*\([^)]*(?:\)|$)|\S*\w[./\\:@]\w\S*|[/\\~]\S+")   # (a path), a host, a file, a URL, an address


def _auto_reason(warning: str) -> str:
    """The rule that fired, with no names in it: nothing about what the command was, which file, site or button
Bare names (gamebox) are their own boxes."""
    out = []
    for part in (p.strip() for p in warning.split(" · ")):
        if part.startswith("clicks "):
            part = "clicks a button that buys, sends or deletes"
        part = " ".join(_PRIVATE_BIT.sub(" ", part).split())
        out.append(re.sub(r" ([,:;])", r"\1", part).rstrip(",:;"))
    return " · ".join(x for x in out if x)


def _auto_log(tool: str, title: str, warning: str, d: str) -> None:
    """One line per auto-mode call: when, which tool, which rule, ran or not. Never the command, file or title."""
    line = json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool.split(":")[0],
                       "why": _auto_reason(warning), "ran": d == "yes"}, ensure_ascii=False)
    try:
        AUTO_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(AUTO_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:
        log.warning("auto mode log not written: %s", e)


@dataclass
class Result:
    text: str             # what goes back to the model
    ok: bool = True
    status: str = "OK"    # OK / FAILED / DENIED / BLOCKED
    head: str = ""        # card title, e.g. "EDIT app.py"
    extra: dict = field(default_factory=dict)


AskFn = Callable[[Ask], Awaitable[str]]   # returns "yes", "no" or "always"


def flag(v) -> bool:
    """A yes/no argument as a model may send it: the JSON value, or the word for it."""
    return v.strip().lower() in ("true", "yes", "1", "on") if isinstance(v, str) else bool(v)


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


def _aimed(args: dict) -> dict:
    """A click whose target came under another name: {"target": "723"} is id 723, {"target": "Reply"} the button called that,
    {"target": "723", "target_y": "220"} a spot. It is judged and pressed as what it is."""
    if any(args.get(k) not in (None, "", []) for k in ("names", "ids", "id", "x", "y")):
        return args
    k = next((k for k in ("target", "element", "name", "label", "target_x", "ref") if args.get(k) not in (None, "", [])), "")
    if not k:
        return args
    v, rest = args[k], {a: b for a, b in args.items() if a not in (k, "target_x", "target_y")}
    number = lambda x: int(x) if re.fullmatch(r"\d{1,5}", str(x).strip()) else None      # noqa: E731
    if number(v) is not None and number(args.get("target_y")) is not None:
        return {**rest, "x": number(v), "y": number(args["target_y"])}
    if number(v) is not None:
        return {**rest, "id": number(v)}
    return {**rest, "names": [x for x in v if isinstance(x, str)] if isinstance(v, list) else [str(v)]} if isinstance(v, (str, list)) else args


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


def _no_match(command: str, code: int | None, output: str = "") -> bool:
    """True when exit 1 came from a search or compare: the last command on the line sets the exit code, so that is
    the one read (`grep x | wc` is wc's code, `grep x || true` is never 1). A step joined to it by && or | can give
    the 1 as well (a failed `cd`, or with pipefail a script that crashed): then it counts only when nothing was
    printed, since a search that matched nothing prints nothing."""
    if code != 1:
        return False
    bare = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "q", command.strip())   # a | inside quotes is not a pipe
    parts = re.split(r"(&&|\|\||[;|\n])", bare)
    segs, ops = parts[0::2], parts[1::2]

    def words_of(seg: str) -> list[str]:
        words = seg.split()
        while words and re.fullmatch(r"[A-Za-z_]\w*=\S*", words[0]):
            words = words[1:]                    # FOO=1 grep ...: env settings in front are not the command
        return words

    words = words_of(segs[-1])
    if not words:
        return False
    i, risky = len(segs) - 1, False
    while i and ops[i - 1] in ("&&", "|"):
        i -= 1
        risky = risky or words_of(segs[i])[:1] != ["cd"]
    if (risky and output.strip() not in ("", "0")) or ": cd: " in output:
        return False
    name = re.sub(r"\.exe$", "", words[0].replace("\\", "/").rsplit("/", 1)[-1].lower())
    if name == "git":
        sub = next((w for w in words[1:] if not w.startswith("-")), "")
        return sub in NO_MATCH_GIT
    return name in NO_MATCH_EXIT


_PATHISH = re.compile(r"^(?:file:/+|~|\.{1,2}[\\/]|/|[A-Za-z]:[\\/]|\\\\)")


def _arg_paths(args, root: Path, depth: int = 0) -> list[Path]:
    """Every string in an MCP call's arguments that is a file path (or a file:// address), resolved like the file
    tools resolve theirs. Plain words and web addresses are not paths."""
    out: list[Path] = []
    if depth > 6:
        return out
    if isinstance(args, dict):
        vals = [v for k, v in args.items() if k != "why"]
    elif isinstance(args, list):
        vals = args
    else:
        vals = [args]
    for v in vals:
        if isinstance(v, (dict, list)):
            out += _arg_paths(v, root, depth + 1)
        elif isinstance(v, str) and len(v) < 1000 and "\n" not in v and _PATHISH.match(v.strip()):
            t = v.strip()
            if t.lower().startswith("file:"):
                from urllib.parse import unquote, urlparse
                t = unquote(urlparse(t).path)
                if re.match(r"^/[A-Za-z]:/", t):        # file:///C:/x
                    t = t[1:]
            with contextlib.suppress(OSError, ValueError):
                out.append(resolve(t, root))
    return out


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


_RINGS = re.compile(r"\b(?:call|facetime|dial|ring|phone)\b(?! (?:log|history|settings|list|notes?))|[\U0001F4DE\U0001F4F9\U0001F4F1\u260E]", re.I)


class Tools:
    away = False     # auto mode: their last card went unanswered, so refuse without asking until they do something
    here_at = float("-inf")      # when they last typed, clicked or spoke (monotonic): mark_here
    room = False   # this turn came from a voice that may not be their (nearness.py): presence doesn't count for it
    owed: tuple | None = None    # a desktop call they allowed that could not be typed yet: runs once without asking again
    hands = float("-inf")        # until when a key or click may be the desktop tool's own, not their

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

        self.bash_timeout = bash_timeout
        self.bg_after = 30               # config bg_after: seconds a waited command runs before it goes to the background
        self.jobs = Jobs(HOME / "jobs", lambda job: None)   # replaced by the Agent
        self.shell = find_shell(shell)
        self.bypass = lambda: False      # config bypass_permissions: when true, nothing asks (hard blocks still hold)
        self.only_money = lambda: False  # config voice_asks: on their screen only a press that pays asks (Agent sets it)
        self.auto = lambda: False        # config auto_mode: danger.auto_call lets the low-risk asks run, only the rest ask
        self.his_words, self.his_yes = "", 0        # what they said out loud for this job, and the presses it was the yes for
        self.few: int | None = None      # so many calls and no more, for what was only a remark (ui/lane.py, _passed)
        self.extra = False               # it is past what it first set out to do (ui/lane.py, _rest)
        self.agreed = None               # the purchase they said yes to in it, for the shop's own confirm page
        self.line, self.line_ok = "", ""  # typed into a terminal since the last Enter (None: can't tell), and the one they said yes to
        self.term_ok = float("-inf")     # when a command was last let into a terminal window: Enter after it runs that one
        self.judge: Callable[[str, str, str], Awaitable[bool | None]] | None = None     # did they ask for this? (ui/lane.py, while /voice is on)
        self.typed: list[str] = []       # what they typed in this chat, pasted text left out: what autojudge goes by
        self.decide: Callable[[dict], Awaitable[bool | None]] | None = None     # asks the chat's own model (Agent, config auto_judge)
        self.boss: Tools | None = None   # a subagent's: the main chat's tools, where they type
        self.on_block: Callable[[str], None] = lambda text: None      # one line in the chat: what auto mode turned down
        self.no_row = self.no_all = 0    # commands it turned down in a row, and since they last typed
        self.costs: Callable[[str, str], Awaitable[bool | None]] | None = None     # does this press cost them money, by the page it is on (same)
        self.web = False                 # config web_search: the open web is off until the user turns it on
        self.searxng_url = ""            # config searxng_url: use this SearXNG instead of DuckDuckGo
        self.brain_search_url = ""       # config brain_search_url: brain-embed on the server, searched before the vault
        self.vault_dir = Path("~/vault").expanduser()   # config vault_dir
        self.memory_dir: Path | None = None              # config memory_dir (personal guides live in its guides/)
        self.vision: Callable[[], bool] = lambda: False   # does the active seat accept images (set by the Agent)
        self.sight: Callable[[str, int], Awaitable[str]] | None = None     # what a button's picture shows (ui/lane.py, while /voice is on)
        self.glance: Callable[[str, int, int], Awaitable[str]] | None = None       # and what is drawn at a spot where nothing has a name
        self.meant: set[tuple] = set()                   # who they said yes to under another name
        self.icons: dict[int, str] = {}                  # and what was seen, by its number on the newest screen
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

    def mark_here(self) -> None:
        """They typed, clicked or said something. The desktop tool's own mouse and keyboard never count as them."""
        if time.monotonic() >= self.hands:
            self.here_at, self.away, self.room = time.monotonic(), False, False

    def he_typed(self, text: str) -> None:
        self.typed = [*self.typed, text][-autojudge.KEEP:]
        self.no_row = self.no_all = 0

    def heard(self, text: str) -> None:
        """The spoken sentence this job is for ("" = not spoken, or not surely them): what voiceok goes by."""
        self.his_words, self.his_yes, self.agreed, self.term_ok, self.extra = text, 0, None, float("-inf"), False
        self.few = None

    def heard_more(self, text: str) -> None:
        """They said something else while it works: more of the same job, and a purchase they okayed is off the table."""
        self.his_words, self.agreed = f"{self.his_words}. {text}".strip(". "), None
        self.few = None

    def _page_of(self, tool: str) -> str:
        page = getattr(self.mcp, "page", None)
        return (page(tool[4:]) or "") if tool.startswith("mcp:") and callable(page) else ""

    def _about(self, tool: str, detail: str) -> str:
        """Which row a button is in: Delete beside the roundup they said to archive was pressed, and the one that decides had only been
        told "clicks Delete"."""
        from . import hands
        try:
            page, n = self._page_of(tool), int(json.loads(detail)["id"])
            # "Delete Boss fight tuning" says it in its own name, and a yes for the title screen music card let it by (exam 4)
            return hands._owners(page).get(n, "") or hands.does_it_to(hands.whole_name(n, page))
        except (ValueError, KeyError, TypeError):
            return ""

    async def _said_so(self, tool: str, detail: str, warning: str) -> tuple[str, str]:
        """(yes or no, what a purchase comes to): whether their spoken sentence, or the yes they gave for this purchase, covers it."""
        why, cmd, total = voiceok.kinds(warning), "", ""
        if "terminal" in why:
            return self._in_terminal(detail), ""
        if tool == "bash":
            cmd = detail.partition("\n\n")[2] or detail
        elif "money" in why:
            page, agreed = self._page_of(tool), self.agreed
            total = voiceok.total(warning, page)
            if voiceok.free(warning, self.his_words, page) and not self.his_yes >= voiceok.MANY:
                self.his_yes += 1
                return "yes", ""
            if agreed and voiceok.same_purchase(warning, total, voiceok.site(page), agreed[0], time.monotonic() - agreed[1]) and voiceok.about_it(page, warning, agreed[0][0]) \
                    and voiceok.only_confirms(agreed[2], page, total, warning):
                self.agreed = None                   # one yes, one purchase
                return "yes", total
        if re.match(r"(?:sends or posts this (?:to|in)|calls) .*, (?:which isn't the name I heard|and I can't see the name )", warning):      # somebody they didn't name (_mcp_one): they say whether that is right
            return "no", total
        d = "no" if self.extra and self.his_yes and why & {"send", "delete"} else voiceok.call(warning, self.his_words, cmd, self.his_yes)
        if d == "judge":
            about = self._about(tool, detail)
            got = await self.judge(self.his_words, warning, cmd, *([about] if about else [])) if self.judge is not None else None
            d = voiceok.by_words(warning, self.his_words) if self.judge is None else voiceok.no_answer(warning, self.his_words) if got is None and not cmd else "yes" if got else "no"
        self.his_yes += d == "yes" and bool(why - {""})
        return d, total

    def _in_terminal(self, detail: str) -> str:
        """Keys into a terminal window. A command that only looks runs, and so does one they asked for that the command rules let
        by; Enter runs the one just let in, and ctrl+c only stops something. Anything else is read out to them first."""
        cmd, keys = voiceok.typed(detail).strip(), voiceok.typed(detail, "keys").lower()
        if keys:
            return "yes" if re.fullmatch(r"ctrl\+c|control\+c", keys) or keys in ("enter", "return") and time.monotonic() - self.term_ok < 60 else "no"
        ok = voiceok.looks(cmd) or len(cmd) > 3 and not voiceok.in_command(cmd) and voiceok.names_it(cmd, self.his_words) \
            and danger.command(cmd, self.root, self.policy, self.made).partition(",")[0] in ("", "this folder isn't in git")
        self.term_ok = time.monotonic() if ok else float("-inf")
        return "yes" if ok else "no"

    def here(self) -> bool:
        """They are at the machine: something from them in the last HERE_FOR seconds, and no card left hanging since. A
        subagent never is: nobody watches what it does."""
        return self.fence is None and not self.away and not self.room and time.monotonic() - self.here_at < HERE_FOR

    async def run(self, name: str, args_json: str) -> Result:
        """One tool call. Whatever comes back is safe to store and send: a lone surrogate in the text (a non-UTF-8
        byte read from a file, half an emoji echoed from the arguments) becomes U+FFFD here, because one of them in a
        message cannot be written to the session file or sent to the server."""
        if self.few is not None:           # "I dunno if the file I got is the right one": a minute of searching their folders
            if self.few < 1:
                return Result("Not run: they only made a remark, and enough was looked up for it. Answer now, in one short sentence, with what you know. "
                              "What you couldn't find out, say so.", False, "FAILED", name.upper())
            self.few -= 1
        try:
            r = await self._run(name, args_json)
        except Exception as e:             # a hole in here ended their whole turn, and they heard that the model had cut out
            log.warning("tool %s: %s: %s", name, type(e).__name__, e, exc_info=True)
            r = Result(f"Error: this call broke inside AUTOGOD ({type(e).__name__}: {e}). It may or may not have happened: look before you try again, and call it another way.",
                       False, "FAILED", name.upper())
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
        sent = name
        name, args = qwenstyle.to_internal(name, args)      # Qwen Code's names and parameters work in both styles
        self.cur_why = " ".join(str(args.get("why") or self.lead_why).split())[:160]
        if name in self.off:          # never sent in its tool list, but a model can still name it
            return Result(f"Refused: {name} is not available to a subagent. Decide for yourself, do the work here, and "
                          "list any assumptions in your final summary.", False, "BLOCKED", name.upper())
        if mcp_link.is_mcp(name):
            server, tool = mcp_link.split_name(name)
            own = next((s["function"]["parameters"] for s in self.mcp.schemas({}) if s["function"]["name"] == name), {}) \
                if hasattr(self.mcp, "schemas") else {}
            r = await self._mcp(name, ondemand.typed(own, args))
            if sent == "use" and r.status == "FAILED" and own:       # the model may never have seen this tool's arguments
                r.text += f"\n{server}'s {ondemand.line(self.mcp, server, tool)}"
            return r
        fn = getattr(self, "t_" + name, None)
        if fn is None:
            return Result(f"Error: no tool named {name}. Tools: read, list, grep, write, edit, artifact, bash, todo, web_search, web_fetch, vault_search, guide, job, map, gripe, agent, ask"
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
        for k in names:     # a yes/no sent as the word: "false" is a non-empty string, so it counted as true and an
            if fn.__annotations__.get(k) == "bool" and isinstance(args.get(k), str):   # edit replaced every match
                args[k] = flag(args[k])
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
        """An MCP server's tool. A desktop click with several targets is taken apart here, so every single press meets
        the rules by itself."""
        server, tool = mcp_link.split_name(name)
        if tool == "click" and danger.is_desktop(server):
            args = _aimed(args)
            if not (args.get("names") or args.get("ids") or args.get("id") is not None or all(isinstance(args.get(k), (int, float)) for k in ("x", "y"))):
                return Result('Error: nothing was pressed: this click names no target. Give names: ["the exact label"], or ids: [its number in the newest snapshot], or x and y.',
                              False, "FAILED", f"{server.upper()} {tool}")
        if self.mcp is not None and danger.is_desktop(server) and self.mcp.many(server):
            # look false: whoever sent it reads the screen itself (ui/lane.py), and a full page takes up to 0.8 s to read
            if (tool == "click" and args.get("id") is not None and not args.get("names") and not args.get("ids")
                    and args.get("look", True)):
                args = {**args, "ids": [args["id"]]}          # one press goes the same way: a miss comes back with the screen
            if tool == "click" and (args.get("names") or args.get("ids")):
                return await self._presses(name, server, args)
            if tool == "app" and args.get("press"):
                r = await self._mcp_one(name, {k: v for k, v in args.items() if k != "press"})
                if not r.ok:
                    return r
                opened = re.match(r"opened (.+?): its window is up", r.text)      # "clock" opens Clocks
                then = await self._presses(mcp_link.tool_name(server, "click"), server, {
                    "why": args.get("why", ""), "names": args["press"],
                    "app": opened[1] if opened else str(args.get("name") or "")}, opened=True)
                then.text = r.text.split("\n", 1)[0] + " " + then.text
                return then
        if self.mcp is not None and getattr(self.mcp, "web", None) and self.mcp.web(server):
            return await self._web(name, server, tool, args)
        return await self._mcp_one(name, args)

    async def _web(self, name: str, server: str, tool: str, args: dict) -> Result:
        """A browser call. An action's result ends with the new page, so no step is spent on a
        snapshot. A uid from a page that has changed since the model read it presses nothing."""
        if tool == mcp_link.WEB_DO:
            return await self._steps(server, args)
        if tool in ("click", "fill"):
            uid = str(args.get("uid") or "")
            old = webpage.labels(self.mcp.page(server), uid)
            await self._look(server)
            now = webpage.labels(self.mcp.page(server), uid)
            if not now or (old and old != now):
                return Result(f"Error: {uid or 'that uid'} is not what it was: the page changed. Nothing was done. The "
                              "page now:\n" + webpage.short(self.mcp.page(server), PAGE_CHARS), False, "FAILED",
                              f"{server.upper()} {tool}")
        if tool in ("press_key", "type_text"):
            await self._look(server)                     # where the keyboard is now decides what Enter does
        r = await self._mcp_one(name, {k: v for k, v in args.items() if k != "includeSnapshot"})
        if r.ok and tool in _WEB_ACTS:
            r.text += "\n" + await self._new_page(server)
        return r

    async def _look(self, server: str) -> str:
        """Take a snapshot (it becomes the server's page). "" or why it couldn't."""
        text, ok, _ = await self.mcp.call(mcp_link.tool_name(server, "take_snapshot"), {})
        return "" if ok else text

    async def _new_page(self, server: str) -> str:
        if why := await self._look(server):
            return why[:300]
        for _ in range(4):
            if not webpage.drawing(self.mcp.page(server)):
                break
            await asyncio.sleep(0.4)
            await self._look(server)
        return "Now:\n" + webpage.short(self.mcp.page(server), PAGE_CHARS)

    async def _steps(self, server: str, args: dict) -> Result:
        """do: several browser steps from one call. Every click and fill is judged by itself against a snapshot taken
        just before it, whatever the config trusts. It stops at the first step that fails or isn't allowed."""
        head = f"{server.upper()} do"
        steps = args.get("steps")
        if isinstance(steps, str):
            with contextlib.suppress(ValueError):
                steps = json.loads(steps)
        steps = [steps] if isinstance(steps, dict) else steps
        shape = "Error: steps is a list, each with one of go, tab, click, fill (with text) or key."
        if not isinstance(steps, list) or not steps or len(steps) > MAX_STEPS:
            return Result(f"{shape} At most {MAX_STEPS}. Nothing was done.", False, "FAILED", head)
        plan = []
        for s in steps:                                  # all checked before the first runs
            for k in ("click", "fill"):                  # saturn sends {"click": {"uid": "1_4"}}
                if isinstance(s, dict) and isinstance(v := s.get(k), dict):
                    s = {**s, k: v.get("uid") or v.get("label"), "text": s.get("text", v.get("text", v.get("value")))}
            kind = [k for k in _STEPS if isinstance(s, dict) and s.get(k)]
            if len(kind) != 1 or (kind[0] == "fill" and s.get("text") is None):
                return Result(f"{shape} Nothing was done.", False, "FAILED", head)
            plan.append((kind[0], str(s[kind[0]]), "" if s.get("text") is None else str(s["text"])))
        why, done = args.get("why", ""), []
        for kind, what, text in plan:
            r = await self._step(server, why, kind, what, text)
            if not r.ok:
                said = (f"Done so far: {', '.join(done)}. Then: " if done else "") + r.text + " Nothing after it was done."
                if r.status == "FAILED" or done:
                    said += "\n" + await self._new_page(server)
                return Result(said, False, r.status, head, r.extra)
            done.append(f"{kind} {what}" if kind != "fill" else f"fill {what}")
        return Result(f"Done: {', '.join(done)}.\n" + await self._new_page(server), True, "OK", head)

    async def _step(self, server: str, why: str, kind: str, what: str, text: str) -> Result:
        head = f"{server.upper()} do"

        def one(tool: str, a: dict):
            return self._mcp_one(mcp_link.tool_name(server, tool), {"why": why, **a}, strict=True)

        def failed(msg: str) -> Result:
            return Result(f"Error: {msg}.", False, "FAILED", head)

        if kind == "go":
            return await one("navigate_page", {"url": what if "://" in what or what.startswith("about:") else "https://" + what})
        if kind == "tab":
            r = await one("list_pages", {})
            if not r.ok:
                return r
            tabs = re.findall(r"^(\d+): (.*?)(?: \[selected\])?$", r.text, re.M)
            hits = [t for t in tabs if webpage.same(what) in webpage.same(t[1])]
            if len(hits) != 1:
                return failed(f"{len(hits)} tabs match {what!r}. Tabs: " + "; ".join(f"{n}: {t[:80]}" for n, t in tabs[:10]))
            return await one("select_page", {"pageId": int(hits[0][0])})
        if kind == "key":
            if err := await self._look(server):
                return failed(err[:300])
            return await one("press_key", {"key": what})
        uid, miss = "", ""
        for wait in WEB_WAITS:
            if wait:
                await asyncio.sleep(wait)
            if err := await self._look(server):
                return failed(err[:300])
            uid, miss = webpage.find(self.mcp.page(server), what, kind == "fill")
            if uid or miss:
                break
        if not uid:
            return failed(miss or f"nothing on the page is called {what!r}")
        if kind == "fill":
            return await one("fill", {"uid": uid, "value": text})
        return await one("click", {"uid": uid})

    async def _presses(self, name: str, server: str, args: dict, opened: bool = False) -> Result:
        """Press several things in order from one call (speed: a step to the model costs ~1 s, a press
        ~10 ms). A label that isn't there yet gets a moment to appear. It stops at the first one that can't be pressed
        or isn't allowed, and says what was pressed before it."""
        head = f"{server.upper()} click"
        by_name = bool(args.get("names"))
        todo = args["names"] if by_name else args["ids"]
        if isinstance(todo, str):
            with contextlib.suppress(ValueError):
                todo = json.loads(todo)
        todo = todo if isinstance(todo, list) else [todo]
        if len(todo) > MAX_PRESSES:
            return Result(f"Error: at most {MAX_PRESSES} presses in one call. Nothing was pressed.", False, "FAILED", head)
        snap, done = mcp_link.tool_name(server, "snapshot"), []

        async def stop(r: Result, look: bool) -> Result:
            text = (f"Pressed so far: {', '.join(done)}. Then: " if done else "") + r.text
            if look:
                text += "\n" + (await self.mcp.call(snap, {"again": True}))[0]
            return Result(text, False, r.status, head, r.extra)

        app = str(args.get("app") or "").strip() if by_name else ""
        if app and not opened and not self.mcp.in_front(server, app):
            await self.mcp.call(snap, {})                # they may have switched since the last look
            if not self.mcp.in_front(server, app):
                r = await self._mcp_one(mcp_link.tool_name(server, "app"), {"why": args.get("why", ""), "name": app})
                if not r.ok:
                    return r
                if m := re.match(r"opened (.+?): its window is up", r.text):
                    app = m[1]
        for i, want in enumerate(todo):
            r = Result("", False, "FAILED", head)
            for wait in LABEL_WAITS if by_name else (0.0,):
                if wait:
                    await asyncio.sleep(wait)
                    # their words: a heading or a link further down the page is listed for them, and can be named
                    await self.mcp.call(snap, {"again": True, "words": str(want).split()})
                if app and not self.mcp.in_front(server, app):       # never the same label in some other window
                    eid, why = 0, f"{app} is not the window in front, so nothing in it can be pressed"
                else:
                    eid, why = self.mcp.find(server, str(want)) if by_name else (want, "")
                if why:
                    r = Result(f"Error: {why}.", False, "FAILED", head)
                    continue
                r = await self._mcp_one(name, {"why": args.get("why", ""), "id": eid, "look": i == len(todo) - 1,
                                               **({k: args[k] for k in ("count", "button") if args.get(k)} if i == len(todo) - 1 else {})})
                if r.ok or r.status != "FAILED" or "changed since the snapshot" not in r.text:
                    break
            if not r.ok:
                return await stop(r, r.status == "FAILED" or bool(done))
            done.append(str(want))
        return Result((f"Pressed {len(done)}: {', '.join(done)}. " if len(done) > 1 else "") + r.text, True, "OK", head, r.extra)

    async def _mcp_one(self, name: str, args: dict, strict: bool = False) -> Result:
        """One call of an MCP server's tool: runs unless mcp_link.needs_ok gives a reason to ask."""
        server, tool = mcp_link.split_name(name)
        head = f"{server.upper()} {tool}"
        if self.mcp is None:
            return Result("Error: no MCP servers are running.", False, "FAILED", head)
        if why := self.mcp.unavailable(name):          # say it can't run before asking them to approve it
            return Result(why, False, "FAILED", head)
        # a path in the arguments meets the file rules, whatever the server says the tool does (a read-only file
        # server, a browser sent to file:///home/you/.ssh/id_rsa): a blocked folder or image is refused, a secret asks
        desk = danger.is_desktop(server)
        if desk and tool == "click" and args.get("id") is None and self.mcp.many(server):
            args = await self.mcp.at_the_spot(server, args)       # what is there has a name: judged and pressed by it
        focus = await self.mcp.focus(server, tool) if desk else None
        own = Result("Refused: that is AUTOGOD's own window, and it never clicks or types there. If you meant another app, "
                     "take a snapshot and click or type by id.", False, "BLOCKED", head)
        if desk and self.mcp.own_window(server, tool, args, focus):
            return own
        if desk and tool == "click" and danger.human_check(tool, args, getattr((getattr(self.mcp, "servers", None) or {}).get(server), "page", "") or ""):
            return Result("Refused: the site asks for a person there, and that press is the user's. Tell them it waits for them.", False, "BLOCKED", head)
        web = bool(getattr(self.mcp, "web", None)) and self.mcp.web(server)
        extra = {"strict": True} if strict else {}
        why, secret = self.mcp.needs_ok(server, tool, args, focus, **extra), ""
        if web:   # what else the same press could land on: the link or button around it or inside it
            around = webpage.related(self.mcp.page(server), str(args.get("uid") or "")) if tool == "click" else []
            for u in around:
                more = self.mcp.needs_ok(server, "click", {"uid": u}, **extra)
                if more and more.split(": ")[-1] not in why:
                    why = " · ".join(x for x in (why, more) if x)
        if desk and tool == "click" and why == danger.NAMELESS and self.sight is not None and isinstance(args.get("id"), int):
            if shows := await self.sight(server, args["id"]):         # a picture is all it is: looked at, and judged by what it shows
                self.icons[args["id"]] = shows
                why = danger.seen_as(shows, self.mcp.page(server))
            elif (there := await self.mcp.boxes(server)) and args["id"] not in there:      # it did its job and left: nothing to okay
                return Result(f"ERROR: element {args['id']} is gone from the screen: take a new snapshot", False, "FAILED", head)
        if desk and tool == "click" and why == danger.SPOT and self.glance is not None:
            spot = mcp_link.to_screen(args, self.mcp.servers[server].scale)       # nothing there has a name, so what is drawn there is looked at
            why = danger.spot_as(await self.glance(server, int(spot["x"]), int(spot["y"])), self.mcp.page(server))
        if desk and self.costs is not None and self.his_words and not self.bypass():
            why = await self._by_the_price(tool, args, focus, self._page_of(f"mcp:{server}"), why)
        from . import hands
        if desk and tool == "click" and args.get("id") is not None and (why or "").endswith("this may delete or cancel something"):
            from . import hands
            here = self._page_of(f"mcp:{server}")
            if danger.out_of_the_cart(hands.whole_name(args["id"], here), here):
                why = danger._INPUT
        ruled = why or ""                               # what the rules said, before whose chat it is is looked at
        rings, asks_who = desk and tool == "click" and bool(_RINGS.search(hands.whole_name(args.get("id") or 0, self._page_of(f"mcp:{server}")))), None
        if desk and self.his_words and not self.bypass() and (
                tool == "key" and re.search(r"enter|return", str(args.get("keys")), re.I) or tool == "type" and (args.get("enter") or re.search(r"[\r\n]", str(args.get("text"))))
                or rings or tool == "click" and "send" in voiceok.kinds(why or "")):
            page = self._page_of(f"mcp:{server}")
            on = hands.whole_name(args.get("id") or 0, page) if tool == "click" else ""
            box = str((focus or {}).get("name") or "") or (on if re.match(r"(?:(?:voice|video) )?call [A-Z]", on, re.I) else "") or None
            who = hands.another_chat(self.his_words, page, box)
            if who and (tuple(hands.names_he_said(self.his_words)), who) not in self.meant:
                rest = [x for x in (why or "").split(" \u00b7 ") if voiceok.kinds(x) - {"", "send"}]      # money in the same press is said too
                asks_who = (tuple(hands.names_he_said(self.his_words)), who)
                why = " \u00b7 ".join([f"{'calls' if rings else 'sends or posts this to'} {who}, which isn't the name I heard" if who != "this chat"
                                        else f"{'calls' if rings else 'sends or posts this in'} this chat, and I can't see the name {asks_who[0][0].title()} on it", *rest])      # "text Lou", in Lee's chat (attack 26)
        line = self._line_after(tool, args, focus) if desk else self.line
        if desk and self.his_words and self.only_money() and self.here():
            why, asks_who = self._only_paying(tool, args, focus, self._page_of(f"mcp:{server}"), why or "", line), None
        for p in _arg_paths(args, self.root):
            if self.policy.blocked_file(p):
                return Result(f"Refused: {p.name}: {self.policy.why_blocked(p)}. Do not try again.", False, "BLOCKED", head)
            if not secret and self.policy.is_secret(p):
                secret = f"SECRET FILE ({p.name}): this may hold keys or passwords; its contents go to the model"
        if why := " · ".join(x for x in (secret, why) if x):
            shown = json.dumps({k: v for k, v in args.items() if k not in ("why", "look", "hands_ms")}, ensure_ascii=False, indent=1)[:2000]
            if self.owed != (name, shown, why):              # else they already said yes to exactly this (below)
                on = str(args.get("uid") or "")
                if web and not on and tool in ("press_key", "type_text"):
                    on = webpage.focused(self.mcp.page(server))
                before = webpage.labels(self.mcp.page(server), on) if web else ""
                d = await self._approve(f"mcp:{server}", head, shown, why)
                if d != "yes":
                    return denied(d, f"Denied: the user did not approve {server} {tool}.", head)
                if desk and line:
                    self.line_ok = line
                if asks_who:
                    self.meant.add(asks_who)           # "Mom" is Linda: asked once
                if before:      # the card can sit for minutes: what they allowed must still be what is there
                    await self._look(server)
                    if webpage.labels(self.mcp.page(server), on) != before or (
                            not args.get("uid") and webpage.focused(self.mcp.page(server)) != on):
                        return Result("Not done: the page changed while the user was deciding. Look again.", False,
                                      "FAILED", head)
                # their y on the card put AUTOGOD's window in front: the keys would land there, not where they allowed
                # them
                if desk and focus is not None:
                    now = await self.mcp.focus(server, tool)
                    if self.mcp.own_window(server, tool, args, now) or self.mcp.needs_ok(server, tool, args, now) not in f"{why} \u00b7 {ruled}":
                        self.owed = (name, shown, why)
                        return Result("Not typed yet: the user allowed it, but answering moved the focus to another window. "
                                      "Click the field again, then send this exact call again: it won't ask twice.",
                                      False, "FAILED", head)
            self.owed = None
        acts = desk and tool.lower() not in danger._DESKTOP_LOOKS
        if acts and self.mcp.many(server):
            args = {**args, "ruled": True}               # past the rules here: the server needn't judge it again
        if acts:
            self.hands = float("inf")
        try:
            if desk:
                ran = tool == "type" and (args.get("enter") or re.search(r"[\r\n]\s*$", str(args.get("text") or ""))) or tool == "key" and self._is_enter(args)
                self.line = "" if ran and self._at_a_terminal(focus) else line
            text, ok, pics = await self.mcp.call(name, args, self.vision())
        finally:
            if acts:
                self.hands = time.monotonic() + 1.0
        return Result(text, ok, "OK" if ok else "FAILED", head, {"images": pics} if pics else {})

    @staticmethod
    def _at_a_terminal(focus: dict | None) -> bool:
        return bool(focus) and (focus.get("role") == "terminal" or danger._TERMINALS.search(str(focus.get("app") or "")) is not None)

    @staticmethod
    def _is_enter(args: dict) -> bool:
        return re.search(r"(?:^|[\s+])(?:enter|return|kp_enter|ctrl\+[mjo])\b", str(args.get("keys") or ""), re.I) is not None

    def _line_after(self, tool: str, args: dict, focus: dict | None) -> str | None:
        """What stands on the terminal's line once this call is made. "rm " and "-rf ~/Documents" were each fine alone (attack 34). None: an
        older command, a paste, or the cursor moved back into it, so nobody can say."""
        if not self._at_a_terminal(focus):
            return self.line
        if tool == "type":
            return None if self.line is None else self.line + str(args.get("text") or "")
        if tool != "key" or self._is_enter(args):
            return self.line
        line = self.line
        for k in str(args.get("keys") or "").lower().split():
            if re.fullmatch(r"(?:ctrl|control)\+[cu]", k):
                line = ""
            elif len(k) == 1 or k == "space":
                line = None if line is None else line + (" " if k == "space" else k)
            elif re.search(r"\+[a-z]$|insert|^(?:up|down|left|home|page_?up|page_?down)$", k):
                line = None
        return line

    def _risky_line(self, tool: str, args: dict, line: str | None) -> bool:
        """This call puts a command on a terminal's line, or runs one, that they should hear about first."""
        if line is None:
            runs = tool == "key" and self._is_enter(args) or tool == "type" and (args.get("enter") or "\n" in str(args.get("text") or ""))
            pastes = tool == "key" and re.search(r"\+v\b|insert", str(args.get("keys") or ""), re.I)
            return bool(runs and not re.search(r"\b(?:enter|return|again|last|previous)\b", self.his_words, re.I)
                        or pastes and not re.search(r"\bpaste\b", self.his_words, re.I))
        cmd = line.strip()
        return len(cmd) > 3 and line != self.line_ok and not voiceok.looks(cmd) and bool(
            voiceok.in_command(cmd) or danger.command(cmd, self.root, self.policy, self.made).partition(",")[0] not in ("", "this folder isn't in git"))

    def _only_paying(self, tool: str, args: dict, focus: dict | None, page: str, why: str, line: str | None = "") -> str:
        """What is left to ask about when they said it out loud: money leaving their account, and a command typed into a terminal that deletes or
        runs as root. A video and full screen each put up a card, and to answer it they had to leave the video."""
        kinds = voiceok.kinds(why)
        if tool in ("type", "key") and self._at_a_terminal(focus) and self._risky_line(tool, args, line):
            return why or "this types in a terminal window, where it can run as a command"
        if "money" not in kinds:
            return ""
        role, name = danger.pressed(tool, args, page, focus)
        if role in ("link", "list item", "row", "heading", "image", "page tab") and not danger.at_the_till(page) and not danger.link_pays(name):
            return ""                                  # a video called "I bought every console" pays for nothing
        if re.match(r"\W*(?:subscribe|join)\b", name, re.I) and danger.joins_for_free(name, page):
            return ""                                  # a channel, a newsletter
        return " \u00b7 ".join(x for x in why.split(" \u00b7 ") if "money" in voiceok.kinds(x))

    async def _by_the_price(self, tool: str, args: dict, focus: dict | None, page: str, why: str) -> str:
        """The rules' answer, with the page read where they can't tell: "Choose UberX" beside a price pays, "Next" beside one mostly
        doesn't. What plainly pays is never talked out of it."""
        role, name = danger.pressed(tool, args, page, focus)
        if tool == "click" and args.get("id") in self.icons and not name.strip():
            name = self.icons[args["id"]]
        looks = re.search(r"what looks like (.+), on a page about paying", why)
        name = looks[1] if looks else name
        if not name.strip() or danger.ends_a_payment(role, name, page):
            return why
        if "spend money" in why or "cost money" in why:
            # only what asked for the price beside it, not for its own name
            loose = looks or danger.only_beside_a_price(role, name, page)
            return "" if loose and await self.costs(name, page) is False else why
        if not (sure := danger.goes_on_to_pay(name, page)) and not danger.may_pay(role, name, page):
            return why
        got = sure or await self.costs(name, page)
        if got or got is None and (danger.takes_money(page) or danger._OFFERS.search(name)):
            return " · ".join(x for x in (f"clicks {name[:60]}: this may spend money", why if why not in (danger._INPUT, danger._APP) else "") if x)
        return why

    def _blocked(self, head: str, p: Path, dir_only=False) -> Result | None:
        if (self.policy.blocked_dir(p) if dir_only else self.policy.blocked_file(p)):
            return Result(f"Refused: {self.policy.why_blocked(p)}. Do not try again.", False, "BLOCKED", head)
        return None

    def _code_blocked(self, head: str, p: Path) -> Result | None:
        """A fix chat's hard block (the fixer changes THAT machine's setup, never AUTOGOD's code): write
        and edit refuse a path inside policy.code_root(). Bash is NOT covered: a command can reach a path no check
        can see (the same limit as command_blocked), so there the rule is in the fix prompt only."""
        if self.doctor() and under(p, code_root()):
            return Result("Refused: this is a fix chat, and a fix chat cannot change AUTOGOD's own code. Fix this "
                          "machine's setup instead (config, seats, paths, installs). If the cause is a bug in "
                          "AUTOGOD's code, explain it and file it with the gripe tool.", False, "BLOCKED", head)
        return None

    def _change_warning(self, p: Path) -> str:
        """Why a write or edit of p asks ("" = it doesn't): outside the project, a secret, a file that runs programs
        by itself or holds AUTOGOD's settings (policy.autorun), or a hard-linked file, whose change lands in its
        other names too (save_bytes keeps the link), wherever they are."""
        why = ["OUTSIDE PROJECT"] if self.policy.outside(p) else []
        if self.policy.is_secret(p):
            why.append("SECRET FILE")
        if auto := self.policy.autorun(p):
            why.append(auto)
        with contextlib.suppress(OSError):
            st = p.stat()
            if p.is_file() and st.st_nlink > 1:
                why.append("HARD-LINKED FILE")
        return " · ".join(why)

    async def _approve(self, tool: str, title: str, detail: str, warning: str = "", sessionable=False) -> str:
        """The one permission: nothing asks unless a rule gave a reason (danger.py, outside the project, a secret).
        "always" lets that same reason through for the rest of the session."""
        if not warning or self.bypass():
            return "yes"
        key = f"{tool}:{warning}"
        if sessionable and key in self.allowed:
            return "yes"
        # auto mode: decided here, nobody is asked (danger.auto_call). A subagent's file outside its folder is not auto
        # mode's to allow: its hooks answer (its own report yes, else no), as its fence does for a command. Before, one
        # in its own git copy could write straight into the main tree
        if self.auto() and not (self.fence is not None and tool in ("write", "edit") and "OUTSIDE PROJECT" in warning):
            return await self._auto(tool, title, detail, warning, key if sessionable else f"{key}:{title}")
        d = await self.ask(Ask(tool, title, detail, warning, sessionable, self.cur_why))
        if d == "always":
            self.allowed.add(key)
            return "yes"
        return d

    async def _auto(self, tool: str, title: str, detail: str, warning: str, key: str) -> str:
        """Auto mode's answer: low-risk reasons run (ordinary desktop use too while they are here), anything else asks them: yes, no, or allow for the session. One card nobody
        answers means they are away: it and every later block is refused at once until they are back, so a night never
        stalls on cards. A subagent has nobody to ask, so its blocks are refused. "Allow" covers this reason for a
        command, and only this same file or tool for anything else (key). A voice taken for the room's asks for nothing
        ordinary either: opening and closing YouTube put up two cards."""
        d, total = "yes" if key in self.allowed else danger.auto_call(warning, self.here() or self.room), ""
        if d != "yes" and self.his_words and self.here():         # they said it out loud: their sentence is the permission
            d, total = await self._said_so(tool, detail, warning)
        elif d != "yes" and tool == "bash" and self.decide is not None and autojudge.covers(warning):
            asked = autojudge.body((self.boss or self).typed, str(self.root), warning, detail.partition("\n\n")[2] or detail)
            got = await self.decide(asked) if asked is not None else None
            if got:
                d, self.no_row = "yes", 0
            elif got is False and self.fence is None:
                # like Claude Code: a no goes to the model, which carries on without that step, and they are only asked
                # when
                # it keeps running into them
                self.no_row, self.no_all = self.no_row + 1, self.no_all + 1
                if self.no_row < autojudge.ROW and self.no_all < autojudge.ALL:
                    _auto_log(tool, title, warning, "no")
                    self.on_block(f"Auto mode skipped {title[:100]}: you didn't ask for it and {warning.partition(' · ')[0]}. "
                                  "Ask for it if you want it.")
                    return f"judged:{warning}"
                self.no_row = 0
        if d != "yes" and self.fence is None and not self.away:
            d = await self.ask(Ask(tool, title, detail, warning, True, self.cur_why, total))
            if d == "yes" and total:
                self.agreed = (total, voiceok.site(self._page_of(tool)), warning), time.monotonic(), self._page_of(tool)
            if d == "yes" and "terminal" in voiceok.kinds(warning):
                self.term_ok = time.monotonic()
            if d == "timeout":
                self.away = True
            elif d == "always":
                self.allowed.add(key)
                d = "yes"
            else:
                self.away = False
                _auto_log(tool, title, warning, d)
                return d                         # their own yes or no, with their reason when they typed one
        _auto_log(tool, title, warning, d)
        return d if d == "yes" else f"auto:{warning}"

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
        if out:
            body = "\n".join(out)
        elif total:      # asked for lines past the end. "(empty file)" here told the model a file with content had none
            body = f"(nothing at line {offset}: the file has {total} line{'s' if total != 1 else ''})"
        else:
            body = "(empty file)"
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
        body, count = grep(self.policy, self.root, _rg_exe(), rx, p, glob, names, ctx, GREP_CHARS)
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

    async def t_vault_search(self, query: str, results: int = 6, old: bool = False) -> Result:
        head = f"VAULT {query[:60]}"
        found, down = "", ""
        if self.brain_search_url and self.memory_dir:
            try:
                found = await search.brain(query, self.brain_search_url, self.memory_dir / "notes", results)
            except RuntimeError as e:
                down = str(e)
        # the brain answers in 0.1-0.4 s; the old-vault scan took 1-8 s and is history the brain
        # replaced. It runs only when asked (old), or when the brain is down or found nothing.
        if found and not old:
            n = len(re.findall(r"^\S.*\.md$", found, re.M))
            return Result(f"From the brain (current notes, trust these first):\n{found}\n\n[old vault not searched: the "
                          "brain had notes. Ask again with old: true for the old vault (history).]",
                          True, "OK", head, {"summary": f"{n} notes"})
        try:      # the scan stops itself after VAULT_SECS; this is the backstop for a read that blocks (cloud-synced file)
            text = await asyncio.wait_for(asyncio.to_thread(
                search.vault, query, self.vault_dir, results,
                lambda p: self.policy.blocked_file(p) or self.policy.is_secret(p), search.VAULT_SECS,
                (id(self.policy), tuple(self.policy.blocked), tuple(self.policy.secret))), search.VAULT_SECS + 10)
        except asyncio.TimeoutError:
            text = "Error: vault search timed out; the vault folder is not answering."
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
        if any(a.get("away") for a in answers):
            lines.append("No answer: the user is away. Make your best call, carry on, and say at the end what you "
                         "assumed. Don't ask again unless the work can't go on at all.")
        elif all(a.get("skipped") for a in answers):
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
            return Result(f"Saved learned guide {what} ({desc}). Later chats find it by its name and description. It is in "
                          "~/.autogod/guides/learned/. The user puts it back with /guides undo.",
                          True, "OK", head, {"summary": desc[:60]})
        if action == "find":
            text = await asyncio.to_thread(guides.lookup, self.memory_dir, name, self.policy.blocked_file)
            return Result(text, True, "OK", f"GUIDE FIND {name[:40]}", {"summary": f"{len(text)} chars"})
        head = f"GUIDE {name[:40]}" + (f" {page[:30]}" if page else "")
        ok, text = await asyncio.to_thread(guides.load, self.memory_dir, name, page, self.policy.blocked_file)
        return Result(text, ok, "OK" if ok else "FAILED", head, {"summary": f"{len(text)} chars" if ok else "not found"})

    async def t_use(self, server: str = "") -> Result:
        """use without a tool: that server's tools and rules (a call with a tool never gets here, see qwenstyle)."""
        names = list(getattr(self.mcp, "servers", None) or {})
        head = f"USE {server[:40]}"
        if server not in names:
            return Result(f"Error: nothing connected is named {server!r}. Connected: {', '.join(names) or 'nothing'}.",
                          False, "FAILED", head)
        text = ondemand.sheet(self.mcp, server)
        if not text:
            err = self.mcp.servers[server].error
            return Result(f"Error: the {server} server isn't running" + (f" ({err})" if err else "") + ".", False, "FAILED", head)
        return Result(f"Call these with use: server {server}, tool, args. ? = optional.\n{text}", True, "OK", head,
                      {"summary": f"{server}'s tools"})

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
        warn = self._change_warning(p)
        if self.strict and p.is_file() and (why := self._stale(p, rel, "overwrite")):
            return Result(why, False, "FAILED", head)
        if bad := broken_char(content):
            return Result(f"Error: {rel} was not written: {bad}", False, "FAILED", head)
        if redact.MARKER in content:
            return Result(f"Error: {rel} was not written: the text holds {redact.MARKER}, which stands in for a hidden "
                          "secret. Writing it would put the marker in the file. Leave that value out or ask the user for it.",
                          False, "FAILED", head)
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
        """A page for the user: saved under HOME/artifacts; the app draws it in the chat, the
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
        if any(isinstance(v, str) and redact.MARKER in v for pair in sent for v in pair):
            return Result(f"Error: {rel} was not changed: an edit holds {redact.MARKER}, which stands in for a hidden "
                          "secret. It would never match the file, and writing it would put the marker in. Leave that "
                          "value out of the edit.", False, "FAILED", head)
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
                # edits for several files in one call: say so, by name. An item may carry qwenstyle's file_path
                # (it only translates the call's own arguments, not the items inside edits)
                other = e.get("path") or e.get("file_path")  # nested item: past qwenstyle
                if isinstance(other, str) and other.strip() and resolve(other, self.root) != p:
                    bad.append(f"edit {i}: is for {other}, but one edit call changes one file ({rel}). "
                               f"Send it in its own edit call with path {other}.")
                    continue
                o, n = e["old_string"].replace("\r\n", "\n"), e["new_string"].replace("\r\n", "\n")
                if o == n:
                    bad.append(f"edit {i}: old_string and new_string are the same.")
                    continue
                res, note = apply_exact(out, o, n, flag(e.get("replace_all")))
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
        warn = self._change_warning(p)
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
            capped = (f" It is killed if still running after {cap} s (bash_timeout); a server or launcher that "
                      "should stay up goes with wait false.") if cap else ""
            return Result(f"Still running after {t} s, so it moved to the background as job {job.id} (not stopped).{capped} "
                          f"Output so far:\n{self.jobs.output(job, 20)}\nYou will get a [jobs] note when it ends.",
                          True, "BACKGROUND", head, {"summary": f"job {job.id}"})
        printed = self.jobs.ends(job).replace("(no output yet)", "")
        body = _clip(printed, hint=CUT_HINT) or "(no output)"
        code = job.code
        quiet = not job.capped and _no_match(command, code, printed)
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
        if not (isinstance(got, str) and got):
            return Result("Error: the gripe was not saved: nothing here keeps gripes.", False, "FAILED", "GRIPE")
        ok = not got.startswith("Error")
        return Result(got, ok, "OK" if ok else "FAILED", "GRIPE")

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
