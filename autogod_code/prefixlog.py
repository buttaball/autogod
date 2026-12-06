"""Where a real turn's prompt stopped matching the one before it (work package A3, 2026-11-10).

The prompt cache only pays when every request starts with the one before it, byte for byte. Twice on 2026-11-10 a
96K session on the main brain reused only 8,846 tokens and re-read 87,369, with a prompt about 1,600 tokens SHORTER than the
turn before: something rewrote early history. To find what, every real request is fingerprinted as it goes on the
wire: one hash for the tool list and one per message (system prompt included, images as they are sent), compared
with the previous request of the same session, and ONE line goes to ~/.autogod/logs/prefix.log:

    2026-11-10 03:05:12 PM  session=20261110-140211-ab12  msgs=212  first_change=37  role=tool  len=4120->188
        imgs=1->0  prev_ctx=96210  vs=memory

first_change is the message index (0 = the system prompt), "tools" when the tool list changed, "cut" when the
shared part matches but the new list is shorter (a rewind), or "none". len and imgs are that message's size in
characters of its JSON and its picture count, before -> after. vs says what it was compared with: "memory" (the turn
before, this run) or "disk" (the last request of this session from an earlier run: a restart or /resume).

Never content: only lengths, roles, counts and hashes. The hashes are keyed with a random per-install key kept in
the state file (chmod 600), so even a one-word message can't be looked up from its hash. The state file holds the
newest few sessions' hash lists so a restart can be compared too. Jack's chats are private: nothing here reads a
session file.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from . import problems
from .config import HOME, make_private

KEEP_SESSIONS = 20     # sessions whose last fingerprint is kept on disk


def log_path() -> Path:
    return HOME / "logs" / "prefix.log"


def state_path() -> Path:
    return HOME / "cache" / "prefix.json"


def _imgs(m: dict) -> int:
    c = m.get("content")
    return sum(1 for p in c if isinstance(p, dict) and p.get("type") == "image_url") if isinstance(c, list) else 0


def fingerprint(body: dict, key: bytes) -> dict:
    """{"h": hashes, "n": JSON lengths, "r": roles, "i": picture counts}; item 0 is the tool list, item k+1 is
    message k of the request as sent."""
    items = [("tools", json.dumps(body.get("tools") or [], ensure_ascii=False), 0)]
    for m in body.get("messages") or []:
        items.append((str(m.get("role") or "?"), json.dumps(m, ensure_ascii=False), _imgs(m)))
    return {"h": [hashlib.blake2b(s.encode("utf-8", "replace"), digest_size=8, key=key).hexdigest() for _, s, _ in items],
            "n": [len(s) for _, s, _ in items], "r": [r for r, _, _ in items], "i": [i for _, _, i in items]}


def first_change(old: dict, new: dict) -> tuple[str, str, str, str]:
    """(where, role, "old->new" length, "old->new" pictures) of the first item that differs; where is "tools", a
    message index, "cut" or "none"."""
    for k, (a, b) in enumerate(zip(old["h"], new["h"])):
        if a != b:
            where = "tools" if k == 0 else str(k - 1)
            return (where, new["r"][k], f"{old['n'][k]}->{new['n'][k]}", f"{old['i'][k]}->{new['i'][k]}")
    if len(new["h"]) < len(old["h"]):
        k = len(new["h"])
        return "cut", old["r"][k], f"{old['n'][k]}->0", f"{old['i'][k]}->0"
    return "none", "", "", ""


def _load() -> dict:
    try:
        st = json.loads(state_path().read_text(encoding="utf-8"))
        if isinstance(st, dict) and isinstance(st.get("key"), str) and isinstance(st.get("sessions"), dict):
            return st
        why = "it has the wrong shape"
    except FileNotFoundError:
        why = ""                                   # first run
    except (OSError, ValueError) as e:
        why = str(e)
    if why:
        problems.warn(f"The prefix continuity check was reset: {state_path()} could not be used ({why}).", "prefixlog")
    return {"key": secrets.token_hex(16), "sessions": {}}


def _save(st: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    keep = sorted(st["sessions"].items(), key=lambda kv: kv[1].get("t", 0))[-KEEP_SESSIONS:]
    st["sessions"] = dict(keep)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    make_private(tmp, False)
    os.replace(tmp, p)


def record(session_id: str, body: dict, prev: dict | None, prev_ctx: int = 0) -> dict:
    """Fingerprint this request, compare with prev (this run's last one for the session) or else the one on disk,
    append the line, save. Returns the fingerprint for the caller to pass back next time. Called in a thread."""
    st = _load()
    fp = fingerprint(body, bytes.fromhex(st["key"]))
    vs, old = ("memory", prev) if prev else ("disk", st["sessions"].get(session_id))
    if old and all(k in old for k in "hnri"):
        where, role, size, pics = first_change(old, fp)
        tail = f"  first_change={where}" + (f"  role={role}  len={size}  imgs={pics}" if role else "")
    else:
        vs, tail = "none", "  first_change=first"           # nothing to compare with: this session's first request
    line = (f"{time.strftime('%Y-%m-%d %I:%M:%S %p')}  session={session_id}  msgs={len(fp['h']) - 1}{tail}"
            f"  prev_ctx={prev_ctx}  vs={vs}\n")
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    new = not log.exists()
    with open(log, "a", encoding="utf-8") as f:
        f.write(line)
    if new:
        make_private(log, False)
    st["sessions"][session_id] = {**fp, "t": time.time()}
    _save(st)
    return fp
