"""Where the time goes, from typing `autogod` to the first word of an answer (Jack, 2026-11-15: "add logs to every
factor ... so we can see what's holding us down").

Two timelines, each a list of (step, seconds since its first mark) plus a few facts:
  launch  python up -> agreement shown -> agreed (Jack's own time) -> app loaded -> ready to type
  turn    enter -> request built -> sent -> waiting in line / card loading -> line done (the pool's answer opens)
          -> reading the prompt -> first token; facts: seat, card, tokens read vs reused from cache, read speed
A finished timeline is one JSON line in ~/.autogod/timing.jsonl; /timing shows the newest of each as a table.
Only the first model call of a turn is timed (that is the time to first token); a turn's owner (the chat's own Agent)
is the only one that marks it, so subagents and automations running beside it never mix in.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

LOG = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod")) / "timing.jsonl"
KEEP = 500                                 # lines kept in the log

_open: dict[str, dict] = {}                # kind -> {"t0", "steps", "facts", "owner"}


def start(kind: str, first: str, owner: object = None, at: float | None = None) -> None:
    """Begin a timeline (a new one replaces an unfinished one of the same kind)."""
    t = time.perf_counter() if at is None else at
    _open[kind] = {"t0": t, "steps": [(first, 0.0)], "facts": {}, "owner": owner}


def mark(kind: str, step: str, owner: object = None, once: bool = True) -> None:
    """Stamp a step now. Ignored with no open timeline of that kind, from another owner, or (once) when already there."""
    tl = _open.get(kind)
    if tl is None or (tl["owner"] is not None and owner is not tl["owner"]):
        return
    if once and any(s == step for s, _ in tl["steps"]):
        return
    tl["steps"].append((step, time.perf_counter() - tl["t0"]))


def fact(kind: str, owner: object = None, **facts) -> None:
    tl = _open.get(kind)
    if tl is not None and (tl["owner"] is None or owner is tl["owner"]):
        tl["facts"].update({k: v for k, v in facts.items() if v not in (None, "")})


def is_open(kind: str, owner: object = None) -> bool:
    tl = _open.get(kind)
    return tl is not None and (tl["owner"] is None or owner is tl["owner"])


def finish(kind: str, owner: object = None) -> dict | None:
    """Close the timeline and append it to the log. Returns the record."""
    tl = _open.get(kind)
    if tl is None or (tl["owner"] is not None and owner is not tl["owner"]):
        return None
    del _open[kind]
    rec = {"kind": kind, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "steps": [[s, round(t, 3)] for s, t in tl["steps"]], "facts": tl["facts"]}
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if LOG.stat().st_size > KEEP * 2000:          # trim now and then, not every line
            lines = LOG.read_text(encoding="utf-8").splitlines()[-KEEP:]
            LOG.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    except OSError:
        pass
    return rec


def newest(kind: str) -> dict | None:
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("kind") == kind:
            return rec
    return None


def process_age() -> float | None:
    """Seconds since this process was created (Windows): how long Python took before AUTOGOD's first line ran."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        ft = [wintypes.FILETIME() for _ in range(4)]
        k = ctypes.windll.kernel32
        if not k.GetProcessTimes(k.GetCurrentProcess(), *[ctypes.byref(f) for f in ft]):
            return None
        created = ((ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime) / 1e7 - 11644473600   # 1601 -> 1970 epoch
        return max(0.0, time.time() - created)
    except Exception:
        return None


HUMAN = {"agreed", "enter"}                # steps that end on a person's own time, shown apart from the machine's


def table(rec: dict) -> str:
    """One timeline as aligned lines: each step, how long it took, and when it landed."""
    out, prev, human = [], 0.0, 0.0
    steps = rec.get("steps") or []
    for name, t in steps:
        took = t - prev
        if name in HUMAN:
            human += took
        out.append(f"  {name:<22} {('(you) ' if name in HUMAN else '') + f'+{took:.2f} s':>14}   at {t:.2f} s")
        prev = t
    total = steps[-1][1] if steps else 0.0
    head = f"{rec.get('kind', '').upper()}  {rec.get('at', '')}   total {total:.2f} s"
    if human:
        head += f", machine {total - human:.2f} s"
    facts = rec.get("facts") or {}
    tail = ["  " + " · ".join(f"{k} {v}" for k, v in facts.items())] if facts else []
    return "\n".join([head, *out, *tail])
