"""Token usage: one line per model reply in ~/.autogod/usage.jsonl, for HOME's TOKENS and TOP MODELS (Jack, 2026-11-18:
"putting some graphs on the home screen, like your token usage"). AUTOGOD kept no token counts before this; the
graphs fill from the day it started writing.

A line: {"t": unix time, "seat": "MAIN", "model": what the seat says it serves, "read": prompt tokens read new,
"reused": prompt tokens taken from the cache, "out": tokens written, and for cloud seats "cost_usd": what
that reply would cost at API list price (a plan does not charge it)}. Every agent writes (chats, subagents,
automations); a failed write is said once (problems), never raised into a turn.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config, problems

KEEP_DAYS = 120          # lines older than this are dropped when the file is trimmed
TRIM_AT = 20000          # trim once it grows past this many lines


def path() -> Path:
    return config.HOME / "usage.jsonl"


def add(seat: str, model: str, read: int, reused: int, out: int, cost_usd: float = 0.0) -> None:
    if not (read or out):
        return
    p = path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps({"t": round(time.time()), "seat": seat, "model": model, "read": int(read),
                                "reused": int(reused), "out": int(out),
                                **({"cost_usd": round(cost_usd, 4)} if cost_usd else {})}) + "\n")
        problems.forget("usage-write")
    except OSError as e:
        problems.warn(f"token usage isn't being saved ({p}): {e}", kind="usage-write")


@dataclass
class Week:
    days: list[date] = field(default_factory=list)                 # the last 7, oldest first
    per_day: list[int] = field(default_factory=list)               # read + written, one per day
    read: int = 0
    out: int = 0
    models: list[tuple[str, int]] = field(default_factory=list)    # (model, read + written), most first
    since: date | None = None                                      # the first day anything was logged
    bad_lines: int = 0


def nice_model(model: str, seat: str) -> str:
    """What the seat said, made readable: a file name loses its folder and .gguf; nothing at all falls back to the
    seat's name."""
    m = (model or "").replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".gguf")
    return m or seat or "?"


def week(today: date | None = None) -> Week:
    """The last 7 days, from the file. Raises OSError when it can't be read (not when it isn't there yet)."""
    today = today or date.today()
    w = Week(days=[today - timedelta(days=6 - i) for i in range(7)])
    w.per_day = [0] * 7
    models: dict[str, int] = {}
    first = today - timedelta(days=6)
    try:
        lines = path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return w
    for ln in lines:
        try:
            r = json.loads(ln)
            d = datetime.fromtimestamp(r["t"]).date()
            n_read, n_out = int(r.get("read") or 0), int(r.get("out") or 0)
        except (ValueError, KeyError, TypeError):
            w.bad_lines += 1
            continue
        if w.since is None or d < w.since:
            w.since = d
        if d < first or d > today:
            continue
        w.per_day[(d - first).days] += n_read + n_out
        w.read += n_read
        w.out += n_out
        key = nice_model(str(r.get("model") or ""), str(r.get("seat") or ""))
        models[key] = models.get(key, 0) + n_read + n_out
    w.models = sorted(models.items(), key=lambda kv: -kv[1])
    if len(lines) > TRIM_AT:
        _trim(lines)
    return w


def _trim(lines: list[str]) -> None:
    cut = time.time() - KEEP_DAYS * 86400
    keep = []
    for ln in lines:
        try:
            if json.loads(ln)["t"] >= cut:
                keep.append(ln)
        except (ValueError, KeyError, TypeError):
            continue
    p = path()
    tmp = p.with_suffix(".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write("\n".join(keep) + ("\n" if keep else ""))
        tmp.replace(p)
    except OSError as e:
        problems.warn(f"couldn't trim {p}: {e}", kind="usage-trim")


def short(n: int) -> str:
    """1234 -> 1.2k, 1234567 -> 1.2M."""
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)
