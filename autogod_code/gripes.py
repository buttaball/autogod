"""The gripe box: the model complains about the harness (the gripe tool), and the harness logs its own gripes (a tool
that failed or ran slow, a compaction trouble, a long wait in line). One JSON object per line in ~/.autogod/gripes.jsonl,
each with evidence the harness attaches. A write error never reaches the turn; an incognito chat writes nothing.

Gripes are shared across machines (Jack, 2026-11-15): the AUTOGOD core on the server keeps every machine's, and
each one carries its machine name. A gripe is written here first (that file is this machine's own copy), then a
background thread sends it to the core; one the core does not answer waits in gripes-outbox.jsonl and goes with the
next. The first contact uploads the gripes already in gripes.jsonl (the core skips any it has). /gripes shows the
core's list, or says "offline copy" when the core did not answer."""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime
from typing import TYPE_CHECKING

from . import __version__, config, problems, shared, site

if TYPE_CHECKING:
    from .agent import Agent

SLOW_TOOL_S = 60.0       # one tool call slower than this is a gripe
SLOW_WAIT_S = 60.0       # so is a wait in the pool's line
KEEP_CALLS = 5           # recent tool calls attached to a gripe
SHOW_LAST = 30           # /gripes lists this many


def path():
    return config.HOME / "gripes.jsonl"


def outbox():
    return config.HOME / "gripes-outbox.jsonl"      # gripes the core has not heard yet


def cache():
    return config.HOME / "gripes-shared.jsonl"      # the core's last list, for when it does not answer


def _on() -> bool:
    return path() == config.HOME / "gripes.jsonl" and shared.enabled()


class Trail:
    """Per Agent: its newest tool calls and how often each (tool, args) failed, for the evidence and the repeat rule."""

    def __init__(self) -> None:
        self.calls: deque[dict] = deque(maxlen=KEEP_CALLS)
        self.fails: dict[str, int] = {}
        self.waited = False      # a long wait in line was already logged for this request

    def add(self, name: str, args: str, ok: bool, secs: float, text: str) -> int:
        """Record one finished call; returns how many times this same call has now failed (0 when it worked)."""
        from .subagents import what      # lazy: subagents imports agent
        self.calls.append({"tool": name, "args": what(name, args), "ok": ok, "secs": round(secs, 1),
                           "error": "" if ok else " ".join(text.split())[:200]})
        key = name + "\0" + (args or "")
        if ok:
            self.fails.pop(key, None)
            return 0
        self.fails[key] = self.fails.get(key, 0) + 1
        return self.fails[key]


def evidence(agent: "Agent") -> dict:
    s = agent.stats
    st = agent.client.state.get(agent.seat_id)
    n_ctx = s.n_ctx or (st.n_ctx if st else 0)
    used = s.ctx_used or (agent.ctx_guess() if agent.session.messages else 0)
    sub = agent.gate_class == "agent"
    return {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "session": agent.gate_session or agent.session.path.stem,
            "subagent": agent.gate_session if sub else "",
            "seat": agent.seat_id, "version": __version__, "machine": config.machine_name(),
            "ctx_used": used, "ctx_window": n_ctx,
            "last_calls": list(agent.trail.calls)}


def log(agent: "Agent", text: str, source: str = "model") -> str:
    """Append one gripe. Never raises. Returns one short line saying what it captured ("" when nothing was written)."""
    try:
        if agent.incognito:
            return ""
        rec = {"source": source, "text": " ".join(str(text).split())[:500], **evidence(agent)}
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if _on():
            shared.outbox_add(outbox(), rec)
            kick()
        return captured(rec)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
        problems.warn(f"gripe log failed: {e}", "gripe log")       # the turn goes on, but the gripe is not lost quietly
        return ""


def captured(rec: dict) -> str:
    """What the model is told a gripe caught: its last calls, the seat, how full the context is."""
    n = len(rec.get("last_calls") or [])
    bits = [f"your last {n} call{'s' if n != 1 else ''}" if n else "no calls yet", f"seat {rec.get('seat') or '-'}"]
    used, win = rec.get("ctx_used") or 0, rec.get("ctx_window") or 0
    if win:
        bits.append(f"ctx {used // 1000}K/{win // 1000}K")
    return "Noted with " + ", ".join(bits) + "."


def read_all() -> list[dict]:
    return shared.outbox_read(path())


def _key(d: dict) -> str:
    return "\0".join(str(d.get(k) or "") for k in ("time", "source", "text", "session", "machine"))


def _mine(d: dict) -> dict:
    return d if d.get("machine") else {**d, "machine": config.machine_name()}


_busy = False


def flush() -> bool:
    """Send what waits: the first time, every gripe in gripes.jsonl; then the outbox, 100 at a time. True when the core
    has them all. The core skips a gripe it already has, so sending twice is harmless."""
    if not _on():
        return False
    if not shared.state().get("gripes_migrated"):
        rows = [_mine(d) for d in read_all()]
        for i in range(0, len(rows), 100):
            r = shared.call("POST", "/gripes", {"records": rows[i:i + 100], "who": config.machine_name()})
            if r is None or not r.get("ok"):
                return False
        shared.set_state(gripes_migrated=True)
    while True:
        with shared.lock():
            rows = shared.outbox_read(outbox())
        if not rows:
            return True
        batch = rows[:100]
        r = shared.call("POST", "/gripes", {"records": batch, "who": config.machine_name()})
        if r is None or not r.get("ok"):
            return False
        gone = {_key(d) for d in batch}
        with shared.lock():
            shared.outbox_write(outbox(), [d for d in shared.outbox_read(outbox()) if _key(d) not in gone])


def kick() -> None:
    """flush() on a background thread: a gripe is filed inside a turn and must never wait for the network."""
    global _busy
    if _busy or not _on():
        return
    _busy = True

    def go():
        global _busy
        try:
            flush()
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
            problems.warn(f"gripe send failed: {e}", "gripe send")
        finally:
            _busy = False

    threading.Thread(target=go, daemon=True, name="gripes-send").start()


def _merged() -> list[dict]:
    """This machine's offline view: the core's last list (cached), this machine's own gripes, and the unsent ones."""
    seen, rows = set(), []
    for d in [*shared.outbox_read(cache()), *map(_mine, read_all()), *shared.outbox_read(outbox())]:
        k = _key(_mine(d))
        if k not in seen:
            seen.add(k)
            rows.append(_mine(d))
    return sorted(rows, key=lambda d: str(d.get("time") or ""))


def show() -> str:
    """The /gripes text: the last SHOW_LAST, newest last, one line each, plus the total. From the core when it answers
    (every machine's gripes), otherwise this machine's offline copy, and it says so."""
    where, total = "", 0
    rows: list[dict] = []
    if _on():
        shared.forget_down()
        flush()
        r = shared.call("GET", "/gripes", params={"n": SHOW_LAST})
        if r is not None and r.get("ok"):
            rows, total, where = list(r.get("rows") or []), int(r.get("total") or 0), f"shared on {site.CORE_NAME}"
            shared.outbox_write(cache(), rows)
        else:
            rows = _merged()
            total, where = len(rows), f"offline copy, {site.CORE_NAME} did not answer"
    else:
        rows = read_all()
        total, where = len(rows), f"in {path()}"
    if not rows:
        return "No gripes yet."
    lines = []
    for d in rows[-SHOW_LAST:]:
        t = str(d.get("time") or "")[5:16].replace("T", " ")
        who = ("auto" if d.get("source") == "auto" else "model") + (f" {d['subagent']}" if d.get("subagent") else "")
        lines.append(f"{t}  {d.get('machine') or '-'}  {who}  {d.get('seat') or '-'}  {d.get('text', '')}")
    return f"{total} gripes {where} (showing the last {len(lines)}):\n" + "\n".join(lines)
