"""The other agents they have open (Claude Code, Codex, AUTOGOD), run by voice.

A message from one Claude session to another arrives marked as not from the user, and can't answer anything for them. So what they
say is typed into the session's own terminal, the way they would. That needs a terminal another program can type in: sessions
started from here run inside tmux (its own server, no status bar, no keys of its own, so it looks like any terminal). One that
runs in the background is opened in tmux with `claude attach`. One in a plain terminal of theirs is typed into on the screen, by
the desktop (ui/lane.py).

Only their local model reads what is on these sessions' screens, and a prompt for one never holds anything read in another.
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from . import config

SOCK = "autogod"
KINDS = ("claude", "codex", "autogod")
CALLED = {"claude": "Claude", "codex": "Codex", "autogod": "AUTOGOD"}
SCREEN_LINES = 70
CONF = """set -g status off
set -g mouse on
set -g prefix None
set -g prefix2 None
set -sg escape-time 0
set -g history-limit 50000
set -g default-terminal "tmux-256color"
set -as terminal-features ",*:RGB:extkeys:clipboard:hyperlinks"
set -s extended-keys on
set -s set-clipboard on
set -g focus-events on
set -g allow-passthrough on
set -g set-titles on
set -g set-titles-string "#{pane_title}"
set -g window-size latest
set -g destroy-unattached off
"""


@dataclass
class Session:
    kind: str
    name: str
    state: str = ""            # working, waiting (it asks something), idle, "" when nobody can tell
    folder: str = ""
    pane: str = ""             # its tmux pane, "" when it isn't in one
    id: str = ""               # what `claude attach` takes
    log: str = ""              # its session id, for what it said last
    pid: int = 0
    root: int = 0              # the pane's own first process: a pane number is used again

    @property
    def called(self) -> str:
        return re.sub(r"\s+", " ", self.name).strip() or f"{CALLED[self.kind]} in {Path(self.folder).name}"


# -- finding them ---------------------------------------------------------------------------------------------------
async def _run(*argv: str, stdin: str | None = None, secs: float = 6.0) -> tuple[int, str]:
    try:
        p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(p.communicate(stdin.encode() if stdin is not None else None), secs)
    except asyncio.TimeoutError:
        p.kill()
        await p.wait()
        return 124, "it took too long"
    return p.returncode or 0, out.decode("utf-8", "replace")


async def tmux(*args: str, stdin: str | None = None) -> tuple[int, str]:
    return await _run("tmux", "-L", SOCK, *args, stdin=stdin)


def _above(pid: int) -> list[int]:
    """The processes over this one, nearest first."""
    out = []
    while pid > 1 and len(out) < 20:
        out.append(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


async def sessions() -> list[Session]:
    """Every agent session on this computer that something can be done with, not the one they talk through."""
    (c1, said), (c2, panes) = await asyncio.gather(_run("claude", "agents", "--json"), tmux(
        "list-panes", "-a", "-F", "#{pane_id}\t#{pane_pid}\t#{session_name}\t#{@kind}\t#{pane_current_path}\t#{pane_title}"))
    rows = [x.split("\t") for x in panes.splitlines() if x.count("\t") == 5] if not c2 else []
    by_pid = {int(r[1]): r for r in rows if r[1].isdigit()}
    mine, out, used = set(_above(os.getpid())), [], set()
    try:
        found = json.loads(said) if not c1 else []
    except ValueError:
        found = []
    for x in found if isinstance(found, list) else ():
        pid = int(x.get("pid") or 0)
        if not pid and x.get("state") in ("done", "stopped", "failed"):
            continue
        row = next((by_pid[p] for p in _above(pid) if p in by_pid), None) if pid else None
        if row and row[3] not in ("claude", ""):       # one that another agent started inside its own terminal
            continue
        if row:
            used.add(row[0])
        word = str(x.get("status") or x.get("state") or "")
        state = "waiting" if x.get("waitingFor") or word in ("waiting", "blocked", "needs_input") else "working" if word in ("busy", "working", "shell") else "idle" if word else ""
        out.append(Session("claude", str(x.get("name") or ""), state, str(x.get("cwd") or ""), row[0] if row else "",
                           str(x.get("id") or ""), str(x.get("sessionId") or ""), pid, int(row[1]) if row else 0))
    for r in rows:
        if r[0] not in used and r[3] in KINDS and int(r[1] or 0) not in mine:
            out.append(Session(r[3], r[2].replace("_", " "), "", r[4], r[0], pid=int(r[1] or 0), root=int(r[1] or 0)))
    return out


async def screen(s: Session, lines: int = SCREEN_LINES) -> str:
    """What stands in its terminal now, "" when it isn't in tmux."""
    if not s.pane:
        return ""
    code, out = await tmux("capture-pane", "-p", "-J", "-t", s.pane, "-S", f"-{lines}")
    return "" if code else re.sub(r"\n\s*\n+", "\n", "\n".join(x.rstrip() for x in out.splitlines())).strip()


def last_said(s: Session, most: int = 5000) -> str:
    """The end of the talk in a Claude session, from its own log. For their local model only."""
    if s.kind != "claude" or not re.fullmatch(r"[0-9a-f-]{36}", s.log):
        return ""
    path = next(iter((Path.home() / ".claude/projects").glob(f"*/{s.log}.jsonl")), None)
    if path is None:
        return ""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            rows = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    out: list[str] = []
    for line in reversed(rows):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") or {}
        if d.get("isSidechain") or m.get("role") not in ("user", "assistant"):
            continue
        c = m.get("content")
        text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or () if isinstance(x, dict) and x.get("type") == "text")
        if text.strip():
            out.append(f"{'THEM' if m['role'] == 'user' else 'AGENT'}: {text.strip()[:2500]}")
        if sum(map(len, out)) > most or len(out) > 7:
            break
    return "\n\n".join(reversed(out))[-most:]


def answered(said: str) -> bool:
    """The last word in it is the agent's."""
    who = re.findall(r"^(THEM|AGENT): ", said, re.M)
    return bool(who) and who[-1] == "AGENT"


_WORKS = re.compile(r"esc to interrupt|ctrl\+c to (?:stop|interrupt)|\bworking\b ?\(|^\s*[✻✽✢·✶] ?\w+(?:ing|…)|^\W*[\u2800-\u28ff]{4,} (?!(?:Done|Stopped|Failed)\b)\w", re.I | re.M)
_FOOT = re.compile(r"\b(?:enter to (?:confirm|select|submit)|enter continue|press enter to|esc to (?:cancel|exit)|esc (?:back|skip|cancel)|tab to (?:amend|toggle))\b|space to (?:select|toggle)", re.I)
_LIT = re.compile(r"^(\s*(?:[│┃|] ?)?)(?:❯|›|▸) ?(?=\S)")
_NTH = re.compile(r"^\s*(?:[│┃|] ?)?(?:❯|›|▸)?\s*(\d+)[.)] +(\S.*?)[\s│┃|]*$")
_RULE = re.compile(r"^[╭╰]?[─━]{12,}")          # its own lines start at the edge; one inside a command is moved in


class Question(NamedTuple):
    """What a session waits on: the words above the list, its rows, and which one is lit."""
    asks: str
    rows: tuple[str, ...]
    lit: int
    whole: bool = True         # its first line is on the screen

    def same(self, o: Question | None) -> bool:
        return o is not None and (self.asks, self.rows) == (o.asks, o.rows)


def _end(text: str) -> list[str]:
    rows = text.rstrip().splitlines()
    return rows[-90:]


def _box(rows: list[str]) -> tuple[int, int] | None:
    """The box to type in at the bottom of Claude Code: a line, the sign, what is typed, a line."""
    lines = [i for i, r in enumerate(rows) if _RULE.match(r)]
    if len(lines) < 2 or lines[-1] < len(rows) - 14:
        return None
    a, b = lines[-2], lines[-1]
    if any(_FOOT.search(r) for r in rows[b:]):         # "enter to confirm" under it: that is a question, whatever it looks like
        return None
    return (a, b) if b > a + 1 and re.match(r"\s*(?:│ )?[❯>](?:\s|$)", rows[a + 1]) else None


def question(text: str) -> Question | None:
    """The question it can't go on without. What a file or a web page printed further up is none: a box to type in under it says so."""
    rows = _end(text)
    if _box(rows):
        return None
    foot = next((i for i in range(len(rows) - 1, max(-1, len(rows) - 7), -1) if _FOOT.search(rows[i])), None)
    lit = next((i for i in range((foot if foot is not None else len(rows)) - 1, -1, -1) if _LIT.match(rows[i])), None)
    if lit is None or foot is None and not _NTH.match(rows[lit]):
        return None
    if _NTH.match(rows[lit]):                          # 1. 2. 3., whatever is written between them
        n, picked, first = int(_NTH.match(rows[lit])[1]), {}, lit
        want = n
        for i in range(lit, -1, -1):
            if (m := _NTH.match(rows[i])) and int(m[1]) == want:
                picked[want], first, want = m[2], i, want - 1
                if not want:
                    break
        if want:
            return None
        want = n + 1
        for r in rows[lit + 1:foot]:
            if (m := _NTH.match(r)) and int(m[1]) == want:
                picked[want], want = m[2], want + 1
        got, at = tuple(picked[k] for k in sorted(picked)), n - 1
    else:                                              # rows without numbers, under each other
        pad = _LIT.match(rows[lit]).end()
        ok = lambda r: len(r) > pad and not r[:pad].strip(" │┃|") and r[pad] != " " and not _FOOT.search(r)       # noqa: E731
        lo = hi = lit
        while lo > 0 and ok(rows[lo - 1]):
            lo -= 1
        while hi + 1 < len(rows) and ok(rows[hi + 1]):
            hi += 1
        got, at, first = tuple(rows[i][pad:].strip(" │┃|") for i in range(lo, hi + 1)), lit - lo, lo
    if len(got) < 2:
        return None
    top = next((i for i in range(first - 1, -1, -1) if _RULE.match(rows[i])), None)
    return Question(" ".join(" ".join(rows[(-1 if top is None else top) + 1:first]).split()), got, at, top is not None or first < 45)


_SIGNS = {"&&": " and then ", "||": " or else ", "|": " pipe ", ";": " then ", "*": " star ", "~": " home ", "/": " slash ", ">>": " added to ", ">": " into ", "$": " dollar ", "--": " dash dash ",
          "`": " backtick ", "\\": " backslash ", "&": " and ", "<": " from ", "_": " underscore ", "=": " equals ", "#": " hash ", "@": " at ", "→": " to "}
SAY_ALL = 320                  # characters: a longer question isn't read out whole, and they are told so


READ_IT = "Say read it, and you'll hear all of it."


def verbal(text: str) -> str:
    """A command as it is, for the ear: "rm -rf build/*" spoken without its star is another command."""
    text = re.sub(r"[\u2500-\u257f⏺●]+", " ", text)
    text = re.sub(r"!(?==)|(?<![\w!])!(?=[\s(\w])", " not ", text)
    text = re.sub(r"(?<!\w)-(?=\w)", " dash ", re.sub(r"(?<=\w)\.(?=\w)", " dot ", re.sub(r"(?<!\w)--(?=\w)", " dash dash ", text)))
    text = re.sub(r"(?<!\w)\.\.?(?!\w)", lambda m: " dot" * len(m[0]) + " ", re.sub(r"(?<=[\w)'\"])\.(?=\s|$)", " STOP ", text))
    text = re.sub(r"&&|\|\||>>|[|;*~/>$`\\&<_=#@→]", lambda m: _SIGNS[m[0]], text)
    return " ".join(text.replace(" STOP", ".").split())


def ask_line(name: str, q: Question, folder: str = "", all_of_it: bool = False) -> list[str]:
    """The question as they hear it, in pieces for the voice: every word of it, so that their yes is to that and not to somebody's
    summary of it. A long one is read when they say so, and until then it hasn't been asked."""
    asks = " ".join(re.sub(r"[\u2500-\u257f]+", " ", q.asks).split())
    if len(folder) > 1:                                # its own folder, by what it is and not letter by letter
        asks = re.sub(re.escape(folder) + r"(?![\w.-])", "its folder", asks)
    asks = re.sub(re.escape(str(Path.home())) + r"(?![\w.-])", "~", asks)
    yesno = any(re.match(r"yes\b", r, re.I) for r in q.rows) and any(re.match(r"no\b", r, re.I) for r in q.rows)
    out = [f"{name} asks."]
    if len(asks) > SAY_ALL and not all_of_it:
        if core := re.findall(r"(?<!\S)[A-Z][^.?!:/$`\"']{5,90}\?(?=\s|$)", asks):      # not "Folder access its folder Note: You're in a subdirectory"
            return [f"{name} has a long question. It comes down to: {verbal(core[-1])}", READ_IT]
        return [f"{name} has a long question. It starts with {verbal(asks[:90].rsplit(' ', 1)[0])}.", READ_IT]
    said = verbal(asks)
    out += [said if said.endswith((".", "?", "!")) else said + "."]
    if yesno:
        return [*out, "Yes or no?"]
    rows = [verbal(r).rstrip(".") for r in q.rows[:5]]
    return [*out, f"{', '.join(rows[:-1])}, or {rows[-1]}?"]


def state_of(text: str) -> str:
    """How it stands, by its terminal."""
    if question(text):
        return "waiting"
    end = "\n".join(_end(text)[-24:])
    return "waiting" if any(_FOOT.search(r) for r in _end(text)[-4:]) and not _box(_end(text)) else "working" if _WORKS.search(end) else "idle"


_MENU = re.compile(r"\besc (?:closes|cancels)\b|\benter (?:picks|runs|uses|opens|or click)\b", re.I)


def may_type(kind: str, text: str) -> bool:
    """There is a box for their words, and nothing it waits on."""
    if question(text) or state_of(text) == "waiting":
        return False
    rows = _end(text)
    if kind == "claude":
        return _box(rows) is not None
    if kind == "codex":
        return any(re.match(r"\s*(?:│ )?›(?:\s|$)", r) and not _NTH.match(r) for r in rows[-12:])
    return _bar(rows) is not None and not any(_MENU.search(r) for r in rows)


def _bar(rows: list[str]) -> int | None:
    """The row of AUTOGOD's own box: at the bottom, and only one of it (a list to pick from marks its row the same way)."""
    at = [i for i, r in enumerate(rows) if "▶ " in r + " "]
    return at[0] if len(at) == 1 and at[0] >= len(rows) - 8 else None


_SGR = re.compile(r"\x1b\[([\d;:]*)m|\x1b[\[\]()][^a-zA-Z\x07]*[a-zA-Z\x07]")


def _bright(line: str) -> tuple[str, str]:
    """A line with its colours: the words they typed, and the ones it only suggests, which are dim."""
    lit, dim, faint, grey, at = "", "", False, False, 0
    for m in [*_SGR.finditer(line), None]:
        part = line[at:m.start() if m else len(line)]
        if faint or grey:
            dim += part
        else:
            lit += part
        if m is None:
            break
        at = m.end()
        if m[1] is None:
            continue
        codes = re.sub(r"(?<!\d)([34]8)[;:](?:5[;:]\d*|2[;:]\d*[;:]\d*[;:]\d*)", r"\1", m[1])      # a colour's own numbers are no codes
        for code in re.split(r"[;:]", codes):
            if code in ("", "0"):
                faint = grey = False
            elif code in ("2", "22"):
                faint = code == "2"
            elif re.fullmatch(r"3\d|9\d", code):
                grey = code == "90"
    return lit, dim


def draft(kind: str, colours: str) -> str:
    """What stands in its box and isn't sent: words of their own that are not to be sent along with others."""
    raw = colours.rstrip().splitlines()[-90:]
    rows = [_SGR.sub("", r) for r in raw]
    if kind == "claude":
        box = _box(rows)
        part = raw[box[0] + 1:box[1]] if box else []
    else:
        sign = "›" if kind == "codex" else "▶ "
        i = next((i for i in range(len(rows) - 1, -1, -1) if sign in rows[i]), None)
        part = [] if i is None else raw[i:i + 1]
        if kind == "autogod" and i is not None and "┃" in rows[i]:       # the smoke drifts by on both sides of the box, and was read as words of theirs
            part = []
            for r in raw[i:]:
                if r.count("┃") < 2:
                    break
                part.append(r.split("┃", 1)[1].rsplit("┃", 1)[0])
        if kind == "codex":
            for r in raw[i + 1:] if i is not None else []:      # it goes on under it until an empty line
                if not _SGR.sub("", r).strip():
                    break
                part.append(r)
    lit, dim = "", ""
    for r in part:
        a, b = _bright(r)
        lit, dim = lit + " " + a, dim + " " + b
    lit = " ".join(re.sub(r"^\W*[❯›▶>]|[│┃▌▐█]", " ", lit).split())
    return "" if len(lit) < 2 and dim.strip() else lit    # the cursor stands on the first letter of what it suggests


# -- doing it -------------------------------------------------------------------------------------------------------
def conf() -> Path:
    p = config.HOME / "crew-tmux.conf"
    if not p.is_file() or p.read_text() != CONF:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(CONF)
    return p


RUNS = {"claude": re.compile(r"claude|node"), "codex": re.compile(r"codex|node"), "autogod": re.compile(r"python[\d.]*|autogod")}


@contextlib.asynccontextmanager
async def pane_of(s: Session):
    """Its pane, "" when there is none to type in. A Claude session in the background gets one for the moment: closing it leaves the
    session itself running."""
    if s.pane or not s.id or s.kind != "claude":
        yield s.pane
        return
    pane, name = "", f"attach-{re.sub(r'[^a-zA-Z0-9]', '', s.id)[:12]}-{time.monotonic_ns()}"
    try:
        code, out = await _run("tmux", "-L", SOCK, "-f", str(conf()), "new-session", "-d", "-P", "-F", "#{pane_id}", "-x", "160", "-y", "50",
                               "-s", name, "claude", "attach", s.id)
        pane = "" if code else out.strip().splitlines()[-1]
        for _ in range(60 if pane else 0):
            await asyncio.sleep(0.2)
            got = await _shot(pane)
            if may_type("claude", got) or question(got):
                await asyncio.sleep(0.3)               # what it draws first may be an old picture of it
                break
        yield pane
    finally:
        await asyncio.shield(tmux("kill-session", "-t", f"={name}"))      # by its name: it may be up without having said so yet


LEFT: dict[str, str] = {}      # words of ours that stayed in a box: they are not theirs, and go before the next ones


async def _shot(pane: str, colours: bool = False) -> str:
    code, out = await tmux("capture-pane", "-p", *(["-e"] if colours else ["-J"]), "-t", pane)
    return "" if code else out


async def _alive(s: Session, pane: str) -> bool:
    """The program in that pane is still the agent: not a shell it left behind, not an editor over it, not another pane by now."""
    code, out = await tmux("display-message", "-p", "-t", pane, "#{pane_pid}\t#{pane_current_command}\t#{pane_dead}\t#{pane_in_mode}")
    got = out.strip().split("\t")
    if code or len(got) != 4 or got[2] == "1":
        return False
    if s.pane and s.root and got[0] != str(s.root):
        return False
    if got[3] == "1":                                  # they had scrolled up in it: back to the end, or the keys go to the scrolling
        await tmux("send-keys", "-t", pane, "-X", "cancel")
    return bool(RUNS[s.kind].fullmatch(got[1]))


def clean(text: str) -> str:
    """Only what a keyboard could type, and never a command of the program it goes to: / ! # at the start are its own."""
    text = "".join(c for c in text.replace("\r\n", "\n").replace("\r", "\n") if c == "\n" or c.isprintable())
    text = re.sub(r"\A[\s/!#@&]+", "", text).strip()
    return "" if text.lower() in ("exit", "quit", "q", ":q") else text


async def send(s: Session, text: str) -> str:
    """Typed into it and sent. "" when it is in, else why not."""
    if not (text := clean(text)):
        return "there was nothing to send"
    async with pane_of(s) as pane:
        if not pane:
            return PLAIN
        if not await _alive(s, pane):
            return "it isn't running there any more"
        now = await _shot(pane)
        if not may_type(s.kind, now):
            return "it is waiting for your answer to something first" if state_of(now) == "waiting" else "I can't see its box to type in"
        if had := draft(s.kind, await _shot(pane, True)):
            ours = LEFT.pop(pane, "")
            if ours and "".join(ours.split()) == "".join(had.split()):      # all of ours and nothing of theirs
                for _ in range(ours.count("\n") * 2 + 2):
                    await tmux("send-keys", "-t", pane, "C-u")
                await asyncio.sleep(0.3)
                had = draft(s.kind, await _shot(pane, True))
            if had:
                return "something is half typed in its box, and I won't send that along"
        name = f"say{os.getpid()}"
        code, why = await tmux("load-buffer", "-b", name, "-", stdin=text)
        if code or (await tmux("paste-buffer", "-p", "-d", "-b", name, "-t", pane))[0]:
            return why.strip()[:120] or "its terminal is gone"
        for go in range(2):
            await asyncio.sleep(0.35)
            now = await _shot(pane)                    # a question may have come up since: that enter would have been a yes
            if not may_type(s.kind, now) or not await _alive(s, pane):
                LEFT[pane] = text
                return "it asked something just as I was typing, so I didn't press enter"
            if go and not _in_box(now, text):
                return ""
            await tmux("send-keys", "-t", pane, "Enter")
            for _ in range(10):                        # is it gone from the box?
                await asyncio.sleep(0.25)
                if not _in_box(await _shot(pane), text):
                    return ""
        LEFT[pane] = text
        return "it stayed in the box and didn't go"


def _in_box(shown: str, text: str) -> bool:
    """The box still holds their words."""
    rows = _end(shown)
    at = _box(rows)
    if at is None:
        last = next((i for i in range(len(rows) - 1, -1, -1) if re.match(r"\s*(?:│ )?(?:❯|›|>|▶)", rows[i]) or "▶ " in rows[i]), None)
        at = (last - 1, min(len(rows), last + 8)) if last is not None else (0, 0)
    box = " ".join(" ".join(rows[at[0] + 1:at[1]]).split())
    return "[Pasted text" in box or " ".join(text.split())[:24] in box


async def asked(s: Session) -> Question | None:
    async with pane_of(s) as pane:
        return question(await _shot(pane)) if pane else None


async def choose(s: Session, seen: Question, which: int) -> str:
    """Takes row `which` of the question they were told about, and of no other: the next one may look the same and mean something else."""
    async with pane_of(s) as pane:
        if not pane:
            return PLAIN
        now = question(await _shot(pane)) if await _alive(s, pane) else None
        if not 0 <= which < len(seen.rows) or not seen.same(now):
            return "it asks something else by now"
        if not now.whole:
            return "the question is longer than I can see, so that one is yours"
        for _ in range(abs(which - now.lit)):
            await tmux("send-keys", "-t", pane, "Down" if which > now.lit else "Up")
            await asyncio.sleep(0.08)
        await asyncio.sleep(0.15)
        now = question(await _shot(pane))
        if not seen.same(now) or now.lit != which:
            return "it changed before I could answer it"
        await tmux("send-keys", "-t", pane, "Enter")
        return ""


async def stop(s: Session) -> str:
    """Esc: what it is doing now ends, the session stays."""
    async with pane_of(s) as pane:
        if not pane:
            return PLAIN
        if not await _alive(s, pane):
            return "it isn't running there any more"
        if question(await _shot(pane)):
            return "it is waiting for your answer to something first"
        await tmux("send-keys", "-t", pane, "Escape")
        await asyncio.sleep(0.4)
        return ""


PLAIN = "it's in a terminal of its own that I can't type in safely"


_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "allow", "approve", "accept", "trust", "proceed", "continue", "ahead", "bet", "absolutely", "definitely", "alright"}
_WITH = {"go", "for", "it", "do", "let", "that", "the", "one", "tell", "him", "them", "please", "and", "fine", "good", "cool", "this", "folder", "say", "said", "to", "first", "just",
         "session", "agent", "claude", "codex", "autogod", "s", "thats", "its", "i", "a", "yo", "oh", "uh", "um", "with", "can", "you", "answer", "press", "pick", "command", "run", "right", "so", "me", "thing", "now", "then"}
_LASTING = re.compile(r"\b(?:always|don'?t ask|all|every\w*|session|from now on|remember|auto\w*|bypass\w*|permanent\w*|skip\w*|never)\b", re.I)
_FOREVER = re.compile(r"\b(?:always|from now on|every time|(?:don'?t|do not|never|stop) ask(?:ing)?(?: me)?(?: again)?|(?:the )?whole session|auto mode|bypass)\b", re.I)
_NOT = re.compile(r"\b(?:no|nah|nope|not|never|don'?t|do not|\w+n'?t|deny|reject|cancel|refuse|wait|hold on|stop)\b", re.I)


def picks(said: str, row: str, name: str = "") -> bool:
    """Their own words chose this row. The model may only find it, never decide it. A yes is one when there is nothing else in it: "ok
    what does it want" and "I'm not sure" have one in them as well."""
    t, r = " ".join(re.findall(r"[a-z0-9']+", said.lower().replace("’", "'"))), row.lower().replace("’", "'")
    forever = _FOREVER.search(t)
    if re.search(r"\b(?:you sure|(?:can|could|should|would|are|is) (?:you|i|we|it|that|this)|do (?:you|i|we))\b", t):
        return False                                   # asking, not answering
    if _LASTING.search(r) and not re.match(r"no\b", r):
        if not forever:
            return False
        t = " ".join(_FOREVER.sub(" ", t).split())
        if _NOT.search(t):
            return False
        return bool(set(t.split()) & _YES or re.search(r"\b(?:do it|go for it|allow)\b", t) or re.search(r"\balways\b", said.lower()) and len(said.split()) < 4) and not set(re.findall(r"[a-z]+", t)) - _YES - _WITH - {"allow"} - set(re.findall(r"[a-z]+", name.lower()))
    if re.match(r"(?:yes|allow|approve|accept|trust|proceed|continue)\b", r):
        own = set(re.findall(r"[a-z]+", name.lower()))
        w = set(re.findall(r"[a-z]+", t))
        return not _NOT.search(t) and not w - _YES - _WITH - own and bool(w & _YES or re.search(r"\b(?:do it|go for it|let (?:it|him|them)|first one)\b", t))
    if re.match(r"(?:no|deny|reject|cancel|don'?t|exit)\b", r):
        return bool(re.search(r"\b(?:no|nah|nope|don'?t|do not|deny|reject|cancel|refuse|never|stop|exit)\b", t))
    if bool(_NOT.search(t)) != bool(_NOT.search(r)) or re.search(r"\b(?:what|why|which|how|who)\b", t):
        return False
    nth = {"first": 1, "second": 2, "third": 3, "fourth": 4, "one": 1, "two": 2, "three": 3, "four": 4, "last": 0}
    return bool({w[:6] for w in words(row)} & {w[:6] for w in words(said)}) or any(re.search(rf"\b(?:number|option|the) {k}\b", t) for k in nth)


def start_argv(kind: str, name: str, folder: str, prompt: str = "", model: str = "") -> list[str]:
    """What the new terminal runs."""
    if kind == "claude":
        run = ["claude", "-n", name, *(["--model", model] if model in ("opus", "sonnet", "haiku", "fable") else [])]
    elif kind == "codex":
        run = ["codex", "-c", "check_for_update_on_startup=false"]        # it opened on "Update available", and their words had nowhere to go
    else:
        from . import spawn
        run = spawn.app_command()
    if prompt and kind != "autogod":
        run += ["--", clean(prompt)]
    run = [x[:-1] + "\\;" if x.endswith(";") else x for x in run]        # tmux ends its own command at that sign
    tag = re.sub(r"[^\w -]", "", name).strip().replace(" ", "_")[:40] or kind
    return ["tmux", "-L", SOCK, "-f", str(conf()), "new-session", "-s", tag, "-c", folder, *run, ";", "set-option", "@kind", kind,
            ";", "set-option", "destroy-unattached", "on"]    # its window closed by hand: it ends, and no other one


def start(kind: str, name: str, folder: str, prompt: str = "", model: str = "") -> str:
    """A new session of that kind in a window of its own. "" when the window was started, else why not."""
    from . import spawn
    if kind not in KINDS or not Path(folder).is_dir():
        return "that folder isn't there" if kind in KINDS else "I don't know that kind"
    if not shutil.which("tmux") or kind != "autogod" and not shutil.which(kind):
        return f"{'tmux' if not shutil.which('tmux') else CALLED[kind]} isn't installed here"
    term = spawn._linux_terminal()
    if term is None:
        return "I found no terminal to open"
    try:
        subprocess.Popen(spawn.LINUX[term](folder, start_argv(kind, name, folder, prompt, model)), cwd=folder, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError as e:
        return str(e)
    return ""


def start_unseen(kind: str, name: str, folder: str, prompt: str = "", model: str = "") -> bool:
    """The same session with no window, for when the terminal didn't open one: it can still be talked to."""
    a = start_argv(kind, name, folder, prompt, model)
    a = a[:len(a) - 1 - a[::-1].index(";")]            # without a window "destroy-unattached" would end it at once
    i = a.index("new-session")
    try:
        return subprocess.run([*a[:i + 1], "-d", "-x", "160", "-y", "48", *a[i + 1:]], cwd=folder, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def folders() -> list[str]:
    """Where a new one may start: their projects."""
    root = Path.home() / "Projects"
    try:
        return sorted(str(p) for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))[:80]
    except OSError:
        return []


# -- what they mean --------------------------------------------------------------------------------------------------
_WHO = r"(?:sessions?|agents?|claudes?|cloud code|claude code|codex|code ?x|autogods?|auto god|terminals?|chats?|windows?|ones?|guys?)"
_ANY = re.compile(rf"\b(?:sessions?|agents?|claudes?|cloud code|codex|code ?x|autogods?|auto god|(?:new|another|an?) (?:sonnet|opus|haiku|fable))\b", re.I)
_TELLS = re.compile(r"\b(?:tell|ask|have|get|prompt|message|let|remind|send|answer|reply to|say to|check (?:on|in)|stop|pause|interrupt|kill|start|open|launch|spin up|fire up|make|new|"
                    r"what(?:'s| is| are| did)|how(?:'s| is| are)|is|are|did|any(?:one|thing|body)?|which|who|status|list|read)\b", re.I)
_IT = re.compile(r"^\W*(?:(?:and|also|oh|ok|okay|yo|now|then|wait|actually)\b[\s,]*)*(?:tell|ask|have|get|let|remind) (?:it|him|her|them|that one|the same one)\b"
                 r"|^\W*(?:(?:and|so|ok|okay|yo|well)\b[\s,]*)*(?:did (?:it|that) (?:work|go|finish|do)|is (?:it|that one) (?:done|finished|still|ready|stuck)|what(?:'s| is) it (?:doing|saying|asking|up to|stuck)|what did it (?:say|do|find|answer|come up)|how(?:'s| is) it (?:going|doing|coming))\b", re.I)
_SMALL = frozenset("the a an and or to of in on for with my our new session claude codex autogod agent work job test stuff thing this that code app".split())


def words(x: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", x.lower()) if w not in _SMALL}


def names_one(said: str, rows: list[Session]) -> bool:
    """A name of one of them is in their sentence, or most of it."""
    his = {w[:6] for w in words(said)}
    return any((w := words(s.name)) and (len(hit := {x[:6] for x in w} & his) >= min(2, len(w)) or any(len(x) > 5 for x in hit)) for s in rows)


def fits(said: str, s: Session) -> bool:
    """Something in their sentence sounds like this session's name, folder or kind. "Tell the banana session to quit" stopped the only
    one there was."""
    his = re.findall(r"[a-z0-9]{2,}", said.lower())
    his += [a + b for a, b in zip(his, his[1:])]
    theirs = (words(s.name) or set(re.findall(r"[a-z0-9]{3,}", s.name.lower()))) | words(Path(s.folder).name if s.folder else "")
    name = re.findall(r"[a-z0-9]+", s.name.lower())
    theirs |= {a + b for a, b in zip(name, name[1:])}
    return any(difflib.SequenceMatcher(None, a, b).ratio() > 0.74 for a in his for b in theirs if len(a) > 2 and abs(len(a) - len(b)) < 4)


_EVERY = re.compile(r"\b(?:all|each|every|both|every one) (?:of (?:them|those|these|you|my|the)|(?:my |the |those |\w+ )?(?:sessions?|agents?|ones?|claudes?|codex(?:es)?|autogods?|chats?))\b|"
                    r"^\W*(?:\w+ ){0,2}(?:them|you) (?:all|both)\b|\b(?:everyone|everybody|both|all of them)\b", re.I)


def _score(said: str, s: Session) -> int:
    """How many words of its name they said, or of its folder when none of the name."""
    his = re.findall(r"[a-z0-9]{2,}", said.lower())
    his += [x + y for x, y in zip(his, his[1:])]

    def got(theirs: list[str]) -> int:
        return sum(any(difflib.SequenceMatcher(None, a, w).ratio() > 0.74 for a in his) for w in theirs)
    return 2 * got([w for w in re.findall(r"[a-z0-9]{3,}", s.name.lower()) if w not in ("the", "and", "for")]) or got(list(words(Path(s.folder).name)) if s.folder else [])


def sure(said: str, to: list[Session], rows: list[Session], last: str = "") -> bool:
    """These are the ones they meant, by name or by pointing, and no other fits as well. A kind alone will do when there is one of it."""
    if len(to) > 1:                                    # "every" has to be of them, and not of what they are to do
        head = re.split(r"\b(?:to|that|if|about)\b", said, maxsplit=1)[0]
        return bool(_EVERY.search(head)) or all(fits(head, s) for s in to)
    s = to[0]
    named = [m for m in re.findall(r"\b(?:the|my|that) ((?:[\w'-]+ ){1,4}?)(?:session|one|agent|chat|terminal|window|claude|codex|autogod)\b", said, re.I)
             if words(m) - {"other", "last", "same", "first", "second", "only", "third"}]
    if named and not any(fits(m, s) for m in named):   # they named one, and it isn't this
        return False
    if fits(said, s):
        return not any(x.called != s.called and _score(said, x) >= max(1, _score(said, s)) for x in rows)
    if last and s.called == last and re.search(r"\b(?:it|him|her|them|that one|this one|the (?:last|same) one)\b", said, re.I):
        return True
    return len([x for x in rows if x.kind == s.kind]) == 1 and bool(re.search({"claude": r"claude|cloud", "codex": r"code ?x", "autogod": r"auto ?god"}[s.kind], said, re.I)) or len(rows) == 1


def maybe(said: str, rows: list[Session], last: str = "") -> bool:
    """This sentence may be about their sessions: their local model decides then. No is certain, and costs nothing."""
    if not _TELLS.search(said) or re.search(r"\bclaude\.ai\b|\bopenai\.com\b", said, re.I):
        return False
    if rows and re.search(r"\b(?:all|each|every one|both) of (?:them|those|my)\b", said, re.I) and re.search(r"\b(?:tell|ask|have|get|stop|are|let)\b", said, re.I):
        return True
    if (m := re.search(r"\bthe ((?:[\w'-]+ ){1,3})(?:one|chat)\b", said, re.I)) and any(fits(m[1], s) for s in rows):
        return True
    return bool(_ANY.search(said)) or bool(last and _IT.match(said)) or bool(rows) and names_one(said, rows) and bool(
        re.match(r"\W*(?:\w+[\s,]+){0,4}?(?:tell|ask|have|get|prompt|message|let|remind|send|answer|check|stop|what|how|is|did)\b", said, re.I))


PICK = {"type": "json_schema", "json_schema": {"name": "crew", "strict": True, "schema": {"type": "object", "additionalProperties": False, "properties": {
    "do": {"type": "string", "enum": ["send", "answer", "start", "read", "list", "stop", "none"]},
    "to": {"type": "array", "maxItems": 12, "items": {"type": "integer"}},
    "kind": {"type": "string", "enum": ["claude", "codex", "autogod", ""]},
    "folder": {"type": "string", "maxLength": 60}, "name": {"type": "string", "maxLength": 40}, "model": {"type": "string", "enum": ["", "opus", "sonnet", "haiku", "fable"]}},
    "required": ["do", "to", "kind", "folder", "name", "model"]}}}

CHOOSE = """The user talks out loud to their computer. Several coding agents (Claude Code, Codex, AUTOGOD) run on it in their own terminals. You decide what one spoken sentence asks for. It came through speech recognition: names may be misheard or shortened, so match a session by sound and by what it is about.

do:
- send: something is to be passed on to one or more running sessions: a task, an idea, a correction, a question for that agent.
- answer: a session is waiting on a question of its own, and the user answers it.
- start: a new session is to be opened. kind is which program (claude unless they name another), folder is the one of the listed folders that fits, name is two to four words for what it is for, model only when they name one.
- read: they want to know what a session is doing, whether it is finished or what it said.
- list: they ask about all of them.
- stop: a session is to stop what it is doing.
- none: the sentence is not about these sessions. Talk about Claude or Codex as a product, a website, an app on the screen or a file is none.

to holds the numbers of the sessions meant. With "it" or "that one" it is the last one used. When no session fits, to is empty. Fill what doesn't apply with "" or []."""

WRITE = """The user talks out loud to their computer, and you write what goes to one of their coding agents. You get what they said, and what that agent's session shows, so you know what they point at.

Write the message they would have typed with a minute of time and a good keyboard:
- Everything they want is in it: every wish, limit, name, number and reason they gave, in a clear order. Rambling, repeats and the words that only address you are out.
- Nothing is in it that they didn't say or that the session doesn't show. No steps, files, technologies, tests or requirements of your own. What they left open stays open, said as open.
- Use the session only to call things by their right names where the user pointed at them.
- The agent itself reads it: it is spoken to directly, and its own session is never named.
- It is in the user's own voice, as "I", direct and plain. As short as it can be with all of that in it. No greeting, no sign-off.

message: that text. missing: empty when there is something to pass on. When they said to pass something on and never said what it is, message is empty and missing is a short spoken question for it."""

WROTE = {"type": "json_schema", "json_schema": {"name": "message", "strict": True, "schema": {"type": "object", "additionalProperties": False,
         "properties": {"message": {"type": "string"}, "missing": {"type": "string"}}, "required": ["message", "missing"]}}}

TELL = """The user can't see this coding agent's terminal and asked how it stands. Answer out loud, in one or two short sentences of plain words. When it finished, say the result itself: the answer it found, the thing it made, the number, and not that it answered. When it works, say on what. When it waits, say what it asks. That it is finished, idle or ready for more is never said. Names of files, code, numbers of versions and paths only when they are the answer. Say only what the text shows. Begin with the result itself, never with who made it: no "the agent", no "it wrote". No lead-in, no symbols, no list."""

ANSWER = {"type": "json_schema", "json_schema": {"name": "row", "strict": True, "schema": {"type": "object", "additionalProperties": False,
          "properties": {"row": {"type": "integer"}}, "required": ["row"]}}}

ROW = """A coding agent waits on a question with a list of answers. The user answered out loud. row is the number of the answer they gave, or 0 when their words don't clearly pick one of them. An answer that also allows it for later or for everything is only theirs when they said so."""


def listing(rows: list[Session], last: str = "") -> str:
    out = []
    for i, s in enumerate(rows, 1):
        out.append(f"{i}. {s.called} ({CALLED[s.kind]}, in {Path(s.folder).name or 'home'}{', ' + s.state if s.state else ''}{', the last one used' if last and s.called == last else ''})")
    return "\n".join(out) or "None is running."


def pick_body(said: str, rows: list[Session], last: str = "", before: str = "") -> list[dict]:
    return [{"role": "system", "content": CHOOSE}, {"role": "user", "content":
            f"Sessions:\n{listing(rows, last)}\n\nFolders:\n" + "\n".join(Path(x).name for x in folders()) + (f"\n\nJust before: {before}" if before else "") + f"\n\nThey said: \"{said}\""}]


def write_body(said: str, s: Session | None, shows: str) -> list[dict]:
    return [{"role": "system", "content": WRITE}, {"role": "user", "content":
            (f"The session \"{s.called}\" ({CALLED[s.kind]}) shows:\n\n{shows[-6000:]}\n\n" if s and shows else "The session was opened for this a moment ago, in the right project and with the right model: that part is done and not in the message.\n\n") + f"They said: \"{said}\""}]


def tell_body(s: Session, shows: str, said: str = "") -> list[dict]:
    return [{"role": "system", "content": TELL}, {"role": "user", "content": f"The session \"{s.called}\" ({s.state or 'state unknown'}):\n\n{shows[-7000:]}\n\n" + (f"They asked: \"{said}\"" if said else "It finished the last thing they sent it a moment ago. Say the result of that last one.")}]


def row_body(said: str, q: Question) -> list[dict]:
    return [{"role": "system", "content": ROW}, {"role": "user", "content": f"Question: {q.asks[-1500:]}\n\nAnswers:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(q.rows, 1)) + f"\n\nThey said: \"{said}\""}]


_NO_NEWS = set("it its it's is now currently the agent session idle and waiting ready for your next new more further prompt prompts instruction instructions message messages task tasks nothing "
               "pending at standing by a to continue has finished done complete completed work".split())


def result(said: str) -> str:
    """What came of it and nothing around it: no "the agent wrote", no "it is now idle"."""
    said = re.sub(r"[*_`#]+", "", " ".join(said.split()))
    parts = re.split(r"(?:(?<=[.!?])|(?<=[.!?][\"”]))\s+(?=[A-Z\"“])", said)
    said = " ".join(x for i, x in enumerate(parts) if len(parts) == 1 or set(re.findall(r"[\w']+", x.lower().replace("’", "'"))) - _NO_NEWS)
    return re.sub(r"^(?:the (?:agent|session)|it) (?:has |just )?(?:wrote|answered|replied|said)\b[^:.\"]{0,60}: (?=[\"“A-Z])", "", said, flags=re.I).strip()


def read_json(answer: str | None) -> dict:
    m = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", str(answer or ""), flags=re.S), re.S)
    try:
        x = json.loads(m[0]) if m else {}
    except ValueError:
        return {}
    return x if isinstance(x, dict) else {}


_LEAD = re.compile(r"^\W*(?:(?:yo|hey|ok|okay|alright|so|and|also|oh|now|bro|please|can you|could you|go|autogod)\b[\s,]*)*(?:tell|ask|prompt|message|remind)\b", re.I)


def message(written: str, said: str) -> str:
    """What is typed in: the written one, and their own words under it, so nothing they said can get lost on the way."""
    written, said = written.strip(), " ".join(said.split())
    if not written or len(re.findall(r"\w+", said)) < 9:
        return written or said
    return f"{written}\n\n(I said this out loud, word for word: \"{said}\")"


def folder_for(name: str) -> str:
    """The project folder it picked, or home."""
    name = name.strip().rstrip("/")
    return next((x for x in folders() if Path(x).name.lower() == Path(name).name.lower()), str(Path.home()) if not name else "")
