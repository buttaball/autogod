"""Sessions: one append-only JSONL file per conversation in ~/.autogod/sessions.

Line types:
  {"type": "meta", ...}                      first line: when, where, which seat
  {"type": "msg", "msg": {...}}               one chat message, exactly as sent to the model
  {"type": "compact", "messages": [...]}      /compact: the conversation is replaced by these
  {"type": "title", "title": "..."}           the model's 3-4 word name for the conversation (last one wins)
  {"type": "engine", "provider", "id", "upto"}  a Claude / Codex seat's own session id and how far it has read
  {"type": "summary", "after": N, "text": "..."}   one-line tl;dr of the reply that ended at message N (display only)
  {"type": "recap", "after": N, "text": "..."}     the idle "where you left off" note (2-3 lines) written when N messages existed
  {"type": "mode", "mode": "plan"}            older files only: modes are gone, the record is skipped
The session file is the only place prompts, tool output or file contents are ever written.
visible(path) is the check for opening one by path.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import config
from .toolrepair import scrub

log = logging.getLogger(__name__)

VIEWER = {"name": "", "owner": True}


def visible(path: Path) -> bool:
    """May this session file be opened? Only files inside the sessions folder count."""
    try:
        return Path(os.path.realpath(path)).parent == Path(os.path.realpath(config.SESSIONS))
    except OSError:
        return False


_problems: list[str] = []        # what went wrong behind the scenes, shown once by the agent (take_problems)
_lock_warned = False


def take_problems() -> list[str]:
    """The warnings waiting to be shown to the user, once."""
    out = list(_problems)
    _problems.clear()
    return out


def _lock(fd: int, on: bool) -> None:
    """Hold (or drop) a cross-process lock on an open session file. A lock that can't be had never stops a message
    from being saved, but the save then goes ahead unlocked and that is logged and shown once."""
    global _lock_warned
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 1 << 40, os.SEEK_SET)           # one byte far past the end: nothing else reads there
            msvcrt.locking(fd, msvcrt.LK_LOCK if on else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX if on else fcntl.LOCK_UN)
    except (OSError, ImportError) as e:
        if on and not _lock_warned:
            _lock_warned = True
            log.warning("can't lock the session file, saving without the lock: %s", e)
            _problems.append(f"Can't lock the session file ({e}), so chats are saved without the lock. Two windows "
                             "on one chat could garble it.")


class Session:
    def __init__(self, path: Path, incognito: bool = False):
        self.path = path
        self.incognito = incognito       # in memory only: _append writes nothing, the path is just a name
        self.messages: list[dict] = []
        self.meta: dict = {}
        self.title = ""
        self.summaries: list[dict] = []   # {"after": message count, "text": ...}; never part of messages
        self.recaps: list[dict] = []      # {"after": message count, "text": lines joined by newlines}; likewise
        self.skipped = 0                  # lines load() could not use (a torn last line, a malformed record)
        self.engines: dict[str, dict] = {}   # provider -> {id, upto}: the CLI session this chat resumes (engines/turn.py)

    @classmethod
    def new(cls, cwd: Path, seat: str, incognito: bool = False, doctor: bool = False) -> Session:
        if not incognito:
            config.ensure_home()
        name = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2) + ".jsonl"
        s = cls(config.SESSIONS / name, incognito)
        s.meta = {"type": "meta", "created": time.time(), "cwd": str(cwd), "seat": seat}
        if doctor:
            s.meta["doctor"] = True
        return s

    @property
    def doctor(self) -> bool:
        """A fix chat (the FIX button on an error): it may change this machine's setup but never AUTOGOD's own code.
        Kept in the meta line, so a reopened fix chat stays one (load() reads that line back)."""
        return bool(self.meta.get("doctor"))

    def _append(self, rec: dict) -> None:
        if self.incognito:      # never touches the disk: the skip is here, so no path can write-then-delete
            return
        new = not self.path.exists()
        if new and rec.get("type") != "meta":
            self._write_line(self.meta)
        self._write_line(rec)
        if new:
            config.make_private(self.path, False)

    def _write_line(self, rec: dict) -> None:
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
        fd = os.open(self.path, flags, 0o600)
        with os.fdopen(fd, "a+b") as f:
            line = json.dumps(scrub(rec), ensure_ascii=False) + "\n"
            _lock(fd, True)                 # two terminals on one session: one at a time (Windows append isn't atomic)
            try:
                end = f.seek(0, os.SEEK_END)
                if end:                     # a torn last record (no newline) would swallow this one: end it first
                    f.seek(end - 1)
                    if f.read(1) != b"\n":
                        line = "\n" + line
                f.write(line.encode("utf-8"))
                f.flush()
            finally:
                _lock(fd, False)

    def add(self, msg: dict) -> None:
        msg = scrub(msg)        # a lone surrogate (half an emoji, a non-UTF-8 byte) cannot be saved or sent: U+FFFD
        self.messages.append(msg)
        self._append({"type": "msg", "msg": msg})

    def set_engine(self, provider: str, sid: str, upto: int, cost: float | None = None) -> None:
        """An engine seat's own session id, and how many messages it has seen (the rest is handed over next time).
        cost: the running total its CLI has reported for that session, when it reports one (engines/turn.py)."""
        rec: dict = {"id": sid, "upto": upto}
        if cost is not None:
            rec["cost"] = float(cost)
        self.engines[provider] = rec
        self._append({"type": "engine", "provider": provider, **rec})

    def set_title(self, title: str) -> None:
        self.title = title
        self._append({"type": "title", "title": title})

    def add_summary(self, text: str) -> None:
        """The tl;dr of the reply that just ended. Its own record, not a message: what the model sees stays
        byte-for-byte what it said, so the prompt cache is never disturbed."""
        rec = {"type": "summary", "after": len(self.messages), "text": text}
        self.summaries.append({"after": rec["after"], "text": text})
        self._append(rec)

    def add_recap(self, text: str) -> None:
        """The idle recap (where you left off). Its own record, like a summary: never part of the messages."""
        rec = {"type": "recap", "after": len(self.messages), "text": text}
        self.recaps.append({"after": rec["after"], "text": text})
        self._append(rec)

    def last_recap(self) -> dict | None:
        return self.recaps[-1] if self.recaps else None

    def replace(self, messages: list[dict]) -> None:
        self.messages = list(messages)
        self.summaries = []             # their message numbers no longer mean anything
        self.recaps = []
        self._append({"type": "compact", "messages": self.messages, "at": time.time()})
        for provider, rec in list(self.engines.items()):
            if rec.get("id"):           # `upto` counts messages of the old list: kept, a Claude or Codex seat was
                self.set_engine(provider, "", 0)    # never told the turns that moved under that number

    def truncate(self, n: int) -> None:
        """Rewind: keep only the first n messages. Saved as a compact record (load replaces the list), then the
        tl;dr and recap records that still apply are written again, since a compact record clears them."""
        self.messages = self.messages[:n]
        keep_s = [x for x in self.summaries if x["after"] <= n]
        keep_r = [x for x in self.recaps if x["after"] <= n]
        self.summaries, self.recaps = [], []
        self._append({"type": "compact", "messages": self.messages, "at": time.time()})
        for x in keep_s:
            self.summaries.append(x)
            self._append({"type": "summary", "after": x["after"], "text": x["text"]})
        for x in keep_r:
            self.recaps.append(x)
            self._append({"type": "recap", "after": x["after"], "text": x["text"]})
        for provider, rec in list(self.engines.items()):
            if int(rec.get("upto") or 0) > n:     # a Claude or Codex seat had turns that are gone now, and its CLI's
                self.set_engine(provider, "", 0)  # own session still holds them: its next turn starts a new one,
                                                  # handed the chat as it stands (engines/turn.py unseen)

    @classmethod
    def load(cls, path: Path) -> Session:
        s = cls(path)
        with open(path, encoding="utf-8", errors="replace") as f:     # one torn character must not lose the whole chat
            for line in f:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    s.skipped += 1          # a torn line: skipped, counted, and the caller says so
                    continue
                if not isinstance(r, dict):
                    s.skipped += 1
                    continue
                t = r.get("type")
                if t == "meta":
                    s.meta = r
                elif t == "msg":
                    if "msg" in r:
                        s.messages.append(r["msg"])
                    else:
                        s.skipped += 1
                elif t == "compact":
                    if isinstance(r.get("messages"), list):
                        s.messages = list(r["messages"])
                        s.summaries = []
                        s.recaps = []
                    else:                                       # a malformed one is skipped, the history stays
                        s.skipped += 1
                elif t == "summary":     # display only, like the title
                    try:
                        s.summaries.append({"after": int(r["after"]), "text": str(r.get("text") or "")})
                    except (KeyError, TypeError, ValueError):
                        s.skipped += 1
                elif t == "recap":       # likewise
                    try:
                        s.recaps.append({"after": int(r["after"]), "text": str(r.get("text") or "")})
                    except (KeyError, TypeError, ValueError):
                        s.skipped += 1
                elif t == "title":       # not a message: never part of what the model sees
                    s.title = str(r.get("title") or "")
                elif t == "engine":      # likewise: which CLI session to resume (last one wins)
                    try:
                        s.engines[str(r["provider"])] = {"id": str(r.get("id") or ""), "upto": int(r.get("upto") or 0),
                                                         **({"cost": float(r["cost"])} if "cost" in r else {})}
                    except (KeyError, TypeError, ValueError):
                        s.skipped += 1
        return s


_STAMP = re.compile(r"^\[(?:\w{3}) (\w{3} \d{1,2}, \d{4}, \d{1,2}:\d\d [AP]M)\]\n")


def user_turns(msgs: list[dict]) -> list[dict]:
    """What they typed, oldest first, for the rewind list: {"i": message index, "text", "ts" (epoch or 0),
    "old": True when the message is the compaction summary or older (rewinding there is not possible)}."""
    cut = -1                                   # index of the latest compaction summary
    for i, m in enumerate(msgs):
        if m.get("role") == "user" and str(m.get("content") or "").startswith("[Summary of the earlier conversation]"):
            cut = i
    out = []
    for i, m in enumerate(msgs):
        if m.get("role") != "user":
            continue
        c = str(m.get("content") or "")
        sm = _STAMP.match(c)
        if not sm:
            continue                           # nudges, go, summary: not typed by them
        body = strip_blocks(c[sm.end():])
        if not body or body.startswith(("[go]", "[self-review]")):
            continue
        try:
            ts = datetime.strptime(sm.group(1), "%b %d, %Y, %I:%M %p").timestamp()
        except ValueError:
            ts = 0.0
        out.append({"i": i, "text": body, "ts": ts, "old": i <= cut})
    return out


def unfinished(msgs: list[dict]) -> bool:
    """The chat ends mid-turn: esc, an error or a crash came before the model's final answer. The last thing is what they
    typed (no answer yet), a tool result, a tool call, or an answer cut off with [interrupted]. A shell note or a nudge
    as the last message is not their and does not count."""
    if not msgs:
        return False
    m = msgs[-1]
    role, c = m.get("role"), str(m.get("content") or "")
    if role == "user":
        return bool(_STAMP.match(c))
    if role == "tool":
        return True
    return role == "assistant" and (bool(m.get("tool_calls")) or c.rstrip().endswith("[interrupted]"))


@dataclass
class Summary:
    path: Path
    when: float
    title: str
    turns: int
    cwd: str
    seat: str = ""


# Blocks the agent puts in front of the user's text: a message sent mid-turn, and (old chats only) [effort: ...] from
# before efforts were removed and [mode: ...] from before modes were removed.
MIDTURN_TAG = "[sent while you were working]"
BLOCKS = ("[mode:", "[effort:", "[repo:", "[guides:", "[tools:", MIDTURN_TAG)   # [repo: gitrec.orient, [guides: guides.hint, [tools: ondemand.hint


def strip_blocks(text: str) -> str:
    """A stored user message without the blocks the agent put in front of it (the time stamp is already gone).
    For titles and for drawing a resumed conversation."""
    t = text.lstrip()
    while t.startswith(BLOCKS) and "\n\n" in t:
        t = t.split("\n\n", 1)[1].lstrip()
    return t


def _title(text: str) -> str:
    t = text.strip()
    if t.startswith("[") and "]" in t[:60]:
        t = t[t.index("]") + 1:].strip()
    t = strip_blocks(t)                            # the effort instruction is not the title
    t = t.split("\n\nAttached files:", 1)[0]       # attachments are not the title either
    return " ".join(t.split())[:70] or "(empty)"


def _strip_think(raw: str) -> str:
    t = re.split(r"</think>", raw or "", flags=re.I)[-1]          # a template that ate the opening tag
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S | re.I)
    return re.sub(r"<think>.*$", "", t, flags=re.S | re.I)        # cut off mid-thought: nothing usable


def clean_title(raw: str) -> str:
    """The model's reply as a conversation title: one line, no think tags, quotes or edge punctuation, 40 chars max.
    Empty when there is nothing usable (the caller then keeps the first-message heuristic)."""
    t = _strip_think(raw)
    t = next((ln for ln in t.splitlines() if ln.strip()), "")
    t = re.sub(r"^\s*title\s*[:=-]\s*", "", t, flags=re.I)
    t = re.sub(r"[\"`*#_\u201c\u201d\u2018\u2019]", "", t)
    t = " ".join(t.split()).strip(" .,:;!?-()[]{}<>'")
    if len(t) > 40:
        t = t[:41].rsplit(" ", 1)[0] if " " in t[:41] else t[:40]
    return t


SUMMARY_MAX, NEXT_MAX = 120, 160
_LABEL = re.compile(r"^[\s>*#_`\-\u2022]*(summary|tl;?dr|next(?:\s+message)?)[\s*_`]*(?::|=|[-\u2013\u2014](?=\s))[\s*_`]*(.*)$",
                    re.I)


def _tidy(v: str, cap: int, ellipsis: bool) -> str:
    """One label's text as a single plain line: no markdown, quotes or dashes the user would never type."""
    v = re.sub(r"[*_`#]+", "", v or "")
    v = v.replace("\u2014", ",").replace("\u2013", "-")
    v = " ".join(v.split()).strip(" \"'\u201c\u201d\u2018\u2019")
    if len(v) > cap:
        v = v[:cap + 1].rsplit(" ", 1)[0] if " " in v[:cap + 1] else v[:cap]
        v = v.rstrip(" ,;:-") + ("\u2026" if ellipsis else "")
    return v


def parse_prediction(raw: str) -> tuple[str, str]:
    """The model's reply to the predict prompt as (summary, next). Either may be "" when it is missing.
    Labels may be any case, bold, bulleted or quoted; with no labels at all, two short lines are summary
    then next and a single line is taken as the summary. Anything longer without labels is garbage."""
    lines = [ln.strip() for ln in _strip_think(raw).splitlines() if ln.strip()]
    got: dict[str, str] = {}
    cur = ""
    for ln in lines:
        m = _LABEL.match(ln)
        if m:
            key = "next" if m.group(1).lower().startswith("next") else "summary"
            cur = key
            if key not in got:
                got[key] = m.group(2).strip()
        elif cur and not got.get(cur):
            got[cur] = ln                    # the label sat alone on its line; the text is on the next one
        else:
            cur = ""
    if not got and 1 <= len(lines) <= 2:
        got = {"summary": lines[0], **({"next": lines[1]} if len(lines) == 2 else {})}
    return _tidy(got.get("summary", ""), SUMMARY_MAX, True), _tidy(got.get("next", ""), NEXT_MAX, False)


RECAP_LINES, RECAP_TITLE, RECAP_LINE_MAX = 3, "where you left off", 70
_RECAP_LABEL = re.compile(r"^[\s>*#_`\-\u2022\d.)]*(?:recap|summary|tl;?dr|where (?:you|we) left off|status)"
                          r"[\s*_`]*(?::|=)[\s*_`]*", re.I)


def parse_recap(raw: str) -> list[str]:
    """The model's reply to the recap prompt as up to RECAP_LINES short plain lines (what we were doing, where it
    stands, the next step). Think tags, markdown, bullets, numbers and leading labels are stripped, dashes the user
    would never type become commas, each line is cut at a word to RECAP_LINE_MAX with an ellipsis. [] when nothing
    usable is left."""
    out: list[str] = []
    for ln in _strip_think(raw).splitlines():
        ln = re.sub(r"^[\s>*#_`\-\u2022]*(?:\d+[.)]\s+)?", "", ln)
        ln = _RECAP_LABEL.sub("", ln)
        ln = re.sub(r"\s*\u2014\s*", ", ", ln)      # a long dash reads as a comma (_tidy would leave " ,")
        ln = _tidy(ln, RECAP_LINE_MAX, True)
        if len(ln) < 3 or ln.lower().rstrip(".:") == RECAP_TITLE:
            continue
        out.append(ln)
        if len(out) == RECAP_LINES:
            break
    return out


MEMORY_LINES, MEMORY_LINE_MAX = 3, 120
_KEEP = re.compile(r"^[\s>*#_`\-\u2022\d.)]*keep[\s*_`]*:[\s*_`]*", re.I)


def parse_memory(raw: str) -> list[str]:
    """The model's reply to the memory prompt as up to MEMORY_LINES lines worth keeping. Only lines that start
    with KEEP: count; anything else (NONE, chatter, a think block) gives []. Plain text, cut at a word."""
    out: list[str] = []
    for ln in _strip_think(raw).splitlines():
        if not _KEEP.match(ln):
            continue
        ln = _tidy(re.sub(r"\s*\u2014\s*", ", ", _KEEP.sub("", ln)), MEMORY_LINE_MAX, False)
        if len(ln) >= 8 and ln.lower() not in (x.lower() for x in out):
            out.append(ln)
        if len(out) == MEMORY_LINES:
            break
    return out


def append_memory(path: Path, line: str) -> None:
    """Add one accepted line to the end of MEMORY.md as a bullet, on its own line. Makes the file if it is missing.
    In the shared brain (memory_dir has an inbox/), MEMORY.md is generated by the keeper, so the line goes to
    this machine's inbox file instead and the keeper files it."""
    if path.name == "MEMORY.md" and (path.parent / "inbox").is_dir():
        path = path.parent / "inbox" / f"autogod-{config.machine_name().lower()}.md"
        line = f"{time.strftime('%Y-%m-%d')} {line.strip()}"
    try:
        with open(path, encoding="utf-8", newline="") as f:      # newline="": the file's own line ends, as they are
            old = f.read()
    except FileNotFoundError:
        old = ""
    except (OSError, ValueError) as e:
        raise OSError(f"can't read {path}: {e}") from e
    path.parent.mkdir(parents=True, exist_ok=True)
    # The file keeps the line ends it has; a new one gets LF on every machine. Text mode on Windows wrote CRLF into
    # a brain that is synced to Linux, and into LF files, leaving them mixed.
    nl = "\r\n" if "\r\n" in old else "\n"
    gap = "" if not old or old.endswith("\n") else nl
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(gap + "- " + line.strip() + nl)


def summary(p: Path) -> Summary | None:
    """One session file as a list row, or None when it is unreadable or has no user turn yet."""
    first, stored, turns, cwd, seat = "", "", 0, "", ""
    try:
        # errors="replace", as load() opens it: one torn character (a crash mid-write) made the row read "can't
        # read this chat" in the list, for a chat that opens fine
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"role": "user"' not in line and '"type": "meta"' not in line and '"type": "title"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(r, dict):
                    continue
                if r.get("type") == "meta":
                    cwd, seat = r.get("cwd", ""), r.get("seat", "")
                elif r.get("type") == "msg" and isinstance(r.get("msg"), dict) and r["msg"].get("role") == "user":
                    turns += 1
                    if not first:
                        first = _title(str(r["msg"].get("content") or ""))
                elif r.get("type") == "title":
                    stored = str(r.get("title") or "") or stored
        when = p.stat().st_mtime
    except (OSError, ValueError) as e:      # shown in the list as what it is, not dropped from it
        return Summary(p, 0.0, f"(can't read this chat: {e})", 1, "", "")
    return Summary(p, when, stored or first, turns, cwd, seat) if turns else None


def recent(limit: int = 40) -> list[Summary]:
    """The newest sessions."""
    config.ensure_home()
    files_with_mtime: list[tuple[float, Path]] = []
    for p in config.SESSIONS.glob("*.jsonl"):
        try:
            files_with_mtime.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files_with_mtime.sort(key=lambda item: item[0], reverse=True)
    out: list[Summary] = []
    for _, p in files_with_mtime:
        s = summary(p)
        if s:
            out.append(s)
            if len(out) >= limit:
                break
    return out


def search(query: str, limit: int = 40, scan: int = 400) -> list[Summary]:
    """The newest conversations whose title or text has every word of the query (any case), newest first."""
    # the file is JSON text: a backslash or a quote in a message is written escaped (C:\\Users, \"), so a word
    # with one in it (a Windows path) never matched. Each word counts as found in either spelling.
    words = [(w, json.dumps(w, ensure_ascii=False)[1:-1]) for w in query.lower().split() if w]
    config.ensure_home()
    files = []
    for p in config.SESSIONS.glob("*.jsonl"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    out: list[Summary] = []
    for _, p in sorted(files, key=lambda x: x[0], reverse=True)[:scan]:
        try:
            text = p.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if words and not all(w in text or esc in text for w, esc in words):
            continue
        s = summary(p)
        if s:
            out.append(s)
            if len(out) >= limit:
                break
    return out


def when(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    h = d.strftime("%I").lstrip("0") or "12"
    today = datetime.now().date()
    day = "today" if d.date() == today else d.strftime("%b ") + str(d.day)
    return f"{day} {h}:{d.strftime('%M')} {d.strftime('%p').lower()}"
